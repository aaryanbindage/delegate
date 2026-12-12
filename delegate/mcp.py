"""MCP server: lets Claude (or any MCP client) run heavy work on your most powerful machine.

    delegate mcp        # stdio transport; the client starts it

Pure standard library, so it runs straight from the plugin folder with no install.
"""
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

from . import __version__

PROTOCOL = "2025-06-18"
FINAL = {"succeeded", "failed", "cancelled", "timeout", "error"}
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

TOOLS = [
    {
        "name": "delegate_run",
        "description": (
            "Run a shell command (tests, builds, benchmarks, anything heavy) on the user's most powerful machine "
            "instead of this one. The project folder is synced there first (git-tracked files only; dependencies "
            "installed by earlier runs are kept), then the command runs in the Delegate queue. By default waits "
            "for it to finish and returns the exit code and the end of the output. Prefer this for slow or "
            "resource-hungry commands when the user has Delegate set up."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Shell command to run, e.g. 'npm test' or 'cargo build --release'"},
                "folder": {"type": "string", "description": "Project folder to ship (default: the current working directory)"},
                "project": {"type": "string", "description": "Workspace name on the server (default: folder name)"},
                "artifacts": {"type": "array", "items": {"type": "string"},
                              "description": "Globs of result files to keep for delegate_pull, e.g. ['coverage/**']"},
                "env": {"type": "object", "additionalProperties": {"type": "string"},
                        "description": "Extra environment variables for the command"},
                "wait": {"type": "boolean", "description": "Wait for the job to finish (default true)"},
                "max_wait_seconds": {"type": "number", "description": "Stop waiting after this long; the job keeps running (default 900)"},
                "timeout_seconds": {"type": "number", "description": "Kill the job if it runs longer than this"},
                "fresh": {"type": "boolean", "description": "Wipe the server workspace (installed dependencies) first"},
                "tail_lines": {"type": "integer", "description": "How many output lines to return (default 150)"},
            },
            "required": ["command"],
        },
    },
    {
        "name": "delegate_status",
        "description": "Status of a Delegate job (queued/running/succeeded/failed...), its exit code and the end of its output.",
        "inputSchema": {"type": "object", "properties": {
            "id": {"type": "string"}, "tail_lines": {"type": "integer", "description": "default 150"}},
            "required": ["id"]},
    },
    {
        "name": "delegate_wait",
        "description": "Wait for a running or queued Delegate job to finish, then return its result.",
        "inputSchema": {"type": "object", "properties": {
            "id": {"type": "string"}, "max_wait_seconds": {"type": "number", "description": "default 900"},
            "tail_lines": {"type": "integer"}}, "required": ["id"]},
    },
    {
        "name": "delegate_jobs",
        "description": "List recent jobs in the Delegate queue from all of the user's devices.",
        "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer", "description": "default 15"}}},
    },
    {
        "name": "delegate_cancel",
        "description": "Remove a queued Delegate job or stop a running one.",
        "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]},
    },
    {
        "name": "delegate_pull",
        "description": "Download a finished job's artifacts (files matching its artifact globs) into a local folder.",
        "inputSchema": {"type": "object", "properties": {
            "id": {"type": "string"}, "dest": {"type": "string", "description": "Folder to write into (default: cwd)"}},
            "required": ["id"]},
    },
    {
        "name": "delegate_machines",
        "description": "The user's machines ranked by benchmark, which one is the Delegate server, and which are sharing their screen with Delegate Live.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _client():
    from .client import Client
    return Client()


def _tail(text, n):
    lines = ANSI.sub("", text).rstrip("\n").splitlines()
    n = max(1, int(n or 150))
    cut = len(lines) - n
    return (f"[... {cut} earlier lines omitted ...]\n" if cut > 0 else "") + "\n".join(lines[-n:])


def _job_report(cl, jid, tail):
    job = cl.req("GET", f"/api/jobs/{jid}")
    resp = cl.req("GET", f"/api/jobs/{jid}/log?offset=0", raw=True)
    log = resp.read().decode("utf-8", "replace")
    head = f"job {job['id']}: {job['status']}"
    if job.get("exit_code") is not None:
        head += f" (exit code {job['exit_code']})"
    if job["status"] == "queued":
        pos = resp.headers.get("X-Position")
        head += f", position {pos} in the queue" if pos else ""
    if job.get("started"):
        head += f", ran {((job.get('finished') or time.time()) - job['started']):.1f}s"
    head += f"\ncommand: {job['cmd']}\nproject: {job['project']}"
    if job.get("artifact_count"):
        head += f"\nartifacts: {job['artifact_count']} file(s); use delegate_pull to download them"
    if job.get("note"):
        head += f"\nnote: {job['note']}"
    return head + "\n\n--- output ---\n" + (_tail(log, tail) if log.strip() else "(no output yet)")


def _wait(cl, jid, max_wait):
    end = time.time() + float(max_wait or 900)
    while time.time() < end:
        if cl.req("GET", f"/api/jobs/{jid}")["status"] in FINAL:
            return True
        time.sleep(1.0)
    return False


def call_tool(name, a):
    cl = _client()
    tail = a.get("tail_lines", 150)
    if name == "delegate_run":
        from .client import submit
        root = Path(a.get("folder") or os.getcwd()).expanduser().resolve()
        meta = {"cmd": a["command"], "project": a.get("project") or root.name, "device": cl.cfg["device"],
                "priority": 0, "timeout": a.get("timeout_seconds"), "env": a.get("env") or {},
                "artifacts": a.get("artifacts") or [], "fresh": bool(a.get("fresh")), "label": None}
        res = submit(cl, root, meta)
        jid = res["id"]
        if a.get("wait", True) is False:
            return f"queued job {jid} (position {res.get('position')}). Check it with delegate_status."
        done = _wait(cl, jid, a.get("max_wait_seconds"))
        out = _job_report(cl, jid, tail)
        return out if done else out + f"\n\n(still running; call delegate_wait with id {jid} to keep waiting)"
    if name == "delegate_status":
        return _job_report(cl, a["id"], tail)
    if name == "delegate_wait":
        done = _wait(cl, a["id"], a.get("max_wait_seconds"))
        out = _job_report(cl, a["id"], tail)
        return out if done else out + "\n\n(still running)"
    if name == "delegate_jobs":
        jobs = cl.req("GET", f"/api/jobs?limit={int(a.get('limit') or 15)}")
        if not jobs:
            return "The queue is empty."
        return "\n".join(f"{j['id']}  {j['status']:<9} {j['project']:<20} from {j.get('device') or '?':<14} {j['cmd']}"
                         for j in jobs)
    if name == "delegate_cancel":
        r = cl.req("POST", f"/api/jobs/{a['id']}/cancel")
        return f"job {a['id']}: was {r.get('was')}, now cancelled"
    if name == "delegate_pull":
        from .bundle import unpack_artifacts
        dest = Path(a.get("dest") or os.getcwd()).expanduser()
        resp = cl.req("GET", f"/api/jobs/{a['id']}/artifacts", raw=True, timeout=600)
        with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as f:
            f.write(resp.read())
            p = f.name
        try:
            n = unpack_artifacts(p, dest)
        finally:
            os.unlink(p)
        return f"pulled {n} file(s) into {dest.resolve()}"
    if name == "delegate_machines":
        ms = cl.req("GET", "/api/machines")
        try:
            live = {x["name"] for x in cl.req("GET", "/api/live")}
        except Exception:
            live = set()
        rows = [f"{'★ ' if m.get('is_server') else '  '}{m['name']}: {m.get('cpu') or '?'}, {m.get('cores') or '?'} cores, "
                f"{m.get('ram_gb') or '?'} GB RAM, score {m.get('multi_score') or '-'}"
                + (", sharing screen (Delegate Live)" if m["name"] in live else "") for m in ms]
        return ("\n".join(rows) or "no machines yet") + "\n★ = the Delegate server, where jobs run"
    raise KeyError(name)


def handle(msg):
    """One JSON-RPC message in, a response dict (or None for notifications) out."""
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if mid is None:
        return None  # notifications (initialized, cancelled, ...) need no reply

    def ok(result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    if method == "initialize":
        want = params.get("protocolVersion") or PROTOCOL
        return ok({"protocolVersion": want if want <= PROTOCOL else PROTOCOL,
                   "capabilities": {"tools": {}},
                   "serverInfo": {"name": "delegate", "title": "Delegate", "version": __version__},
                   "instructions": "Delegate runs heavy commands (tests, builds) on the user's most powerful "
                                   "machine. Use delegate_run for slow or resource-hungry commands."})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS})
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        if name not in {t["name"] for t in TOOLS}:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"unknown tool {name}"}}
        try:
            text, err = call_tool(name, args), False
        except Exception as e:  # DelegateError, missing setup, network: report to the model, not as a crash
            text, err = f"{type(e).__name__}: {e}", True
        return ok({"content": [{"type": "text", "text": text}], "isError": err})
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}


def serve(stdin=None, stdout=None):
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            resp = [r for r in map(handle, msg) if r] if isinstance(msg, list) else handle(msg)
        if resp:
            stdout.write(json.dumps(resp) + "\n")
            stdout.flush()
