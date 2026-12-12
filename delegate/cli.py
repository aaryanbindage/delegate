"""delegate — send heavy tasks from any device to the queue on your most powerful machine."""
import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

from . import __version__
from .client import Client, DelegateError, submit
from .config import client_config, save_client_config

FINAL = {"succeeded", "failed", "cancelled", "timeout", "error"}
COLORS = {"succeeded": "32", "failed": "31", "running": "36", "queued": "33",
          "cancelled": "90", "timeout": "31", "error": "31"}


def c(text, code):
    return f"\x1b[{code}m{text}\x1b[0m" if sys.stdout.isatty() else text


def die(msg, code=2):
    print(f"delegate: {msg}", file=sys.stderr)
    sys.exit(code)


def fmt_age(ts):
    if not ts:
        return "-"
    s = time.time() - ts
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= n:
            return f"{int(s // n)}{unit} ago"
    return f"{int(s)}s ago"


def fmt_dur(job):
    if not job.get("started"):
        return "-"
    end = job.get("finished") or time.time()
    return f"{end - job['started']:.1f}s"


# ---------- commands ----------

def cmd_serve(a):
    from .server import serve
    serve(a.host, a.port, a.slots, a.no_bench, tailscale_only=a.tailscale)


def cmd_connect(a):
    cfg = client_config()
    url, token = a.url, a.token
    if token is None:  # `delegate connect <token>` == `delegate connect auto <token>`
        url, token = "auto", url
    a.token = token
    if url == "auto":
        url = _discover_one(a.port)
    cfg.update({"server": url.rstrip("/"), "token": a.token})
    if a.name:
        cfg["device"] = a.name
    cl = Client(cfg)
    health = cl.req("GET", "/api/health")
    cl.req("GET", "/api/jobs?limit=1")  # verifies the token
    save_client_config(cfg)
    print(f"connected to '{health['server']}' as device '{cfg['device']}'")
    if not a.no_bench:
        _report_bench(cl, cfg)
        print("run `delegate machines` to compare your devices")


def _discover_one(port):
    from . import tailscale
    found = tailscale.discover(port)
    if found is None:
        die("Tailscale isn't installed or isn't running here. Run `delegate setup`, or pass the server URL.")
    if not found:
        die(f"no delegate server answered on port {port} anywhere on your tailnet. "
            "Is `delegate serve` running?")
    if len(found) > 1:
        die("several servers found; pick one:\n" + "\n".join(
            f"  delegate connect {f['url']} <token>   ({f['server']})" for f in found))
    print(f"found '{found[0]['server']}' on your tailnet at {found[0]['url']}")
    return found[0]["url"]


def cmd_setup(a):
    from . import bench, tailscale
    print(c("delegate setup", "1"))
    print("\n1) Tailscale lets your devices reach each other from anywhere.")
    ts_ok = a.no_tailscale is False and tailscale.ensure(ask=not a.yes)
    me = tailscale.self_node() if ts_ok else None
    print(f"   {'connected as ' + (me['dns'] or me['ip']) if me else 'skipped: LAN only'}")

    role = a.role
    if not role:
        print("\n2) Is this your most powerful machine (it runs the jobs), or a device that sends jobs?")
        found = tailscale.discover() if ts_ok else None
        if found:
            print(f"   A server already exists on your tailnet: {found[0]['server']} ({found[0]['url']})")
        default = "device" if found else "server"
        ans = input(f"   server/device [{default}]: ").strip().lower() if sys.stdin.isatty() else ""
        role = "server" if (ans or default).startswith("s") else "device"

    if role == "server":
        print("\n3) Starting the server. Leave this running (or set it up as a login item / service).")
        from .server import serve
        serve(port=a.port, slots=a.slots, tailscale_only=ts_ok and not a.lan)
        return
    token = a.token or (input("\n3) Paste the token printed by `delegate serve` on the server: ").strip()
                        if sys.stdin.isatty() else None)
    if not token:
        die("a token is required for a device; rerun with --token")
    ns = argparse.Namespace(url=a.url or ("auto" if ts_ok else None), token=token, name=None,
                            port=a.port, no_bench=False)
    if not ns.url:
        die("Tailscale isn't set up; pass --url http://<server>:7979")
    cmd_connect(ns)
    print(c("\nAll set. Try: delegate run -- echo hello from the big machine", "32"))


def cmd_discover(a):
    from . import tailscale
    found = tailscale.discover(a.port)
    if found is None:
        die("Tailscale isn't installed or isn't running on this device. Run `delegate setup`.")
    me = tailscale.self_node()
    print(f"this device on the tailnet: {me['dns'] or me['ip']}")
    if not found:
        return print(f"no delegate server found on port {a.port}")
    for f in found:
        print(f"  {f['server']:16} {f['url']}   (connect: delegate connect {f['url']} <token>)")


def _report_bench(cl, cfg):
    from . import bench
    print("benchmarking this device (a few seconds)...", flush=True)
    info = bench.report()
    info["name"] = cfg["device"]
    cl.req("POST", "/api/machines", info)
    return info


def cmd_bench(a):
    from . import bench
    info = bench.report()
    _print_machine_table([info])
    if a.report:
        cl = Client()
        info["name"] = cl.cfg["device"]
        cl.req("POST", "/api/machines", info)
        print("reported to server")


def _print_machine_table(ms):
    print(f"{'':2}{'DEVICE':16} {'CPU':28} {'CORES':>5} {'RAM':>7} {'1-CORE':>7} {'MULTI':>8}  GPU")
    for m in ms:
        mark = c("★ ", "33") if m.get("is_server") else "  "
        ram = f"{m.get('ram_gb')}G" if m.get("ram_gb") else "?"
        gpu = ", ".join(m.get("gpus") or []) or "-"
        print(f"{mark}{m['name'][:16]:16} {(m.get('cpu') or '?')[:28]:28} {m.get('cores') or '?':>5} "
              f"{ram:>7} {m.get('single_score') or '?':>7} {m.get('multi_score') or '?':>8}  {gpu[:40]}")


def cmd_machines(a):
    ms = Client().req("GET", "/api/machines")
    if not ms:
        return print("no machines reported yet")
    _print_machine_table(ms)
    print(c("\n★ = current queue server", "90"))
    best = ms[0]
    server = next((m for m in ms if m.get("is_server")), None)
    if server and best is not server and (best.get("multi_score") or 0) > 1.15 * (server.get("multi_score") or 0):
        print(c(f"\n'{best['name']}' benchmarks faster than the current server '{server['name']}'. "
                f"Consider running `delegate serve` there instead.", "33"))
    elif server:
        print(c(f"'{server['name']}' is your most powerful machine. Good pick.", "32"))


def cmd_live(a):
    """Share this machine's screen with your other devices (what the app's Live toggle does)."""
    from . import live
    cl = Client()
    cfg = cl.cfg
    if a.list:
        rows = cl.req("GET", "/api/live")
        if not rows:
            return print("no machines are sharing right now")
        for r in rows:
            print(f"  {r['name']:<28} {r['platform']:<8} {'view only' if r['view_only'] else 'control'}  {r['url']}")
        return
    try:
        host = live.LiveHost(cfg["token"], cfg.get("device"), view_only=a.view_only, port=a.port,
                             on_change=lambda: print("  viewers: " + (", ".join(
                                 v["name"] for v in host.viewer_list()) or "none"))).start()
    except live.LiveError as e:
        die(str(e))

    def announce(url):
        try:
            cl.req("POST", "/api/live", {"name": cfg.get("device"), "url": url, "platform": host.screen.platform,
                                         "view_only": host.view_only})
        except Exception as e:  # noqa: BLE001
            print(c(f"  couldn't reach the server ({e}); retrying", "33"))
    perms = live.mac_permissions()
    if perms and not perms["screen"]:
        print(c("  macOS hasn't granted Screen Recording to this terminal/app yet: viewers will see a blank desktop.", "33"))
    if perms and not perms["control"] and not a.view_only:
        print(c("  macOS hasn't granted Accessibility yet: viewers can watch but not control.", "33"))
    print(f"Delegate Live: sharing {cfg.get('device')} at {host.url}{' (view only)' if a.view_only else ''}")
    print("Open the Live tab in Delegate on another device to connect. Ctrl-C to stop.")
    try:
        while True:
            announce(host.url)
            time.sleep(25)
    except KeyboardInterrupt:
        pass
    finally:
        announce("")
        host.stop()


def cmd_mcp(a):
    from .mcp import serve
    serve()


def cmd_run(a):
    cl = Client()
    cmd = a.command
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        die("give a command, e.g. `delegate run -- npm test`")
    cmd_str = cmd[0] if len(cmd) == 1 else " ".join(_shquote(x) for x in cmd)
    root = Path(a.dir).resolve()
    env = {}
    for kv in a.env or []:
        if "=" not in kv:
            die(f"--env expects KEY=VALUE, got {kv!r}")
        k, v = kv.split("=", 1)
        env[k] = v
    meta = {"cmd": cmd_str, "project": a.project or root.name, "device": cl.cfg["device"],
            "priority": a.priority, "timeout": a.timeout, "env": env,
            "artifacts": a.artifact or [], "fresh": a.fresh, "label": a.label}

    res = submit(cl, root, meta, upload=not a.no_upload,
                 progress=lambda m: print(c(m, "90"), flush=True))
    jid = res["id"]
    pos = res.get("position")
    print(c(f"queued job {jid}" + (f" (position {pos} in queue)" if pos and pos > 1 else ""), "1"),
          flush=True)
    if a.detach:
        print(f"  follow:  delegate logs -f {jid}")
        return
    sys.exit(_follow(cl, jid))


def _shquote(s):
    import shlex
    return shlex.quote(s) if os.name != "nt" else (f'"{s}"' if " " in s else s)


def _follow(cl, jid):
    off = 0
    last_pos = None
    try:
        while True:
            resp = cl.req("GET", f"/api/jobs/{jid}/log?offset={off}", raw=True)
            data = resp.read()
            status = resp.headers.get("X-Job-Status")
            pos = resp.headers.get("X-Position")
            code = resp.headers.get("X-Exit-Code")
            off = int(resp.headers.get("X-Next-Offset", off))
            if data:
                sys.stdout.buffer.write(data)
                sys.stdout.flush()
            if status == "queued" and pos and pos != last_pos:
                print(c(f"waiting in queue (position {pos})...", "90"), flush=True)
                last_pos = pos
            if status in FINAL and not data:
                col = COLORS.get(status, "0")
                print(c(f"\n● job {jid} {status}", col))
                return int(code) if code not in (None, "") else (0 if status == "succeeded" else 1)
            if not data:
                time.sleep(0.5)
    except KeyboardInterrupt:
        print(c(f"\ndetached — job {jid} keeps running on the server.", "33"))
        print(f"  follow: delegate logs -f {jid}    stop: delegate cancel {jid}")
        return 130


def cmd_ls(a):
    q = f"?limit={a.limit}" + (f"&status={a.status}" if a.status else "")
    jobs = Client().req("GET", "/api/jobs" + q)
    if not jobs:
        return print("queue is empty")
    print(f"{'ID':7} {'STATUS':10} {'PROJECT':16} {'FROM':12} {'AGE':>8} {'TIME':>8}  COMMAND")
    for j in jobs:
        st = c(f"{j['status']:10}", COLORS.get(j["status"], "0"))
        print(f"{j['id']:7} {st} {j['project'][:16]:16} {(j['device'] or '?')[:12]:12} "
              f"{fmt_age(j['created']):>8} {fmt_dur(j):>8}  {(j['label'] or j['cmd'])[:60]}")


def cmd_status(a):
    j = Client().req("GET", f"/api/jobs/{a.id}")
    for k in ("id", "status", "exit_code", "cmd", "project", "device", "priority", "timeout",
              "artifacts", "artifact_count", "note", "position"):
        if j.get(k) not in (None, "", [], 0) or k in ("status", "exit_code"):
            print(f"{k:15} {j[k]}")
    print(f"{'queued':15} {fmt_age(j['created'])}")
    print(f"{'duration':15} {fmt_dur(j)}")


def cmd_logs(a):
    cl = Client()
    if a.follow:
        sys.exit(_follow(cl, a.id))
    resp = cl.req("GET", f"/api/jobs/{a.id}/log?offset=0", raw=True)
    sys.stdout.buffer.write(resp.read())


def cmd_cancel(a):
    r = Client().req("POST", f"/api/jobs/{a.id}/cancel")
    was = r.get("was")
    if was == "queued":
        print(f"removed {a.id} from the queue")
    elif was == "running":
        print(f"stopping {a.id}...")
    else:
        print(f"{a.id} already {was}")


def cmd_pull(a):
    from .bundle import unpack_artifacts
    cl = Client()
    resp = cl.req("GET", f"/api/jobs/{a.id}/artifacts", raw=True, timeout=600)
    with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as f:
        f.write(resp.read())
        p = f.name
    try:
        n = unpack_artifacts(p, a.out)
    finally:
        os.unlink(p)
    print(f"pulled {n} file(s) into {Path(a.out).resolve()}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="delegate", description=__doc__)
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("setup", help="guided setup: installs Tailscale, then makes this a server or device")
    s.add_argument("--role", choices=["server", "device"])
    s.add_argument("--token", help="server token (device role)")
    s.add_argument("--url", help="server URL instead of Tailscale discovery (device role)")
    s.add_argument("--port", type=int, default=7979)
    s.add_argument("--slots", type=int, default=1)
    s.add_argument("--lan", action="store_true", help="server: also listen on the LAN, not just Tailscale")
    s.add_argument("--no-tailscale", action="store_true")
    s.add_argument("-y", "--yes", action="store_true", help="don't ask before installing Tailscale")
    s.set_defaults(fn=cmd_setup)

    s = sub.add_parser("serve", help="run the queue + worker (on your most powerful machine)")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=7979)
    s.add_argument("--slots", type=int, default=1, help="jobs to run at once (different projects)")
    s.add_argument("--no-bench", action="store_true")
    s.add_argument("--tailscale", action="store_true",
                   help="listen only on this machine's Tailscale address (reachable from your tailnet only)")
    s.set_defaults(fn=cmd_serve)

    s = sub.add_parser("connect", help="point this device at the server")
    s.add_argument("url", help="server URL, or 'auto' to find it on your Tailscale network")
    s.add_argument("token", nargs="?")
    s.add_argument("--name", help="device name (default: hostname)")
    s.add_argument("--port", type=int, default=7979, help="port to look for with 'auto'")
    s.add_argument("--no-bench", action="store_true")
    s.set_defaults(fn=cmd_connect)

    s = sub.add_parser("discover", help="find delegate servers on your Tailscale network")
    s.add_argument("--port", type=int, default=7979)
    s.set_defaults(fn=cmd_discover)

    s = sub.add_parser("bench", help="benchmark this device")
    s.add_argument("--report", action="store_true", help="also send the result to the server")
    s.set_defaults(fn=cmd_bench)

    s = sub.add_parser("machines", help="rank your devices; shows which is most powerful")
    s.set_defaults(fn=cmd_machines)

    s = sub.add_parser("live", help="share this screen with your other devices (Delegate Live)")
    s.add_argument("--view-only", action="store_true", help="let others watch but not control")
    s.add_argument("--port", type=int, default=None, help="port to listen on (default 7980)")
    s.add_argument("--list", action="store_true", help="list machines that are sharing right now")
    s.set_defaults(fn=cmd_live)

    s = sub.add_parser("mcp", help="MCP server (stdio) so Claude and other agents can queue jobs")
    s.set_defaults(fn=cmd_mcp)

    s = sub.add_parser("run", help="queue a command (ships the current folder)",
                       usage="delegate run [options] -- <command...>")
    s.add_argument("-d", "--detach", action="store_true", help="queue and return immediately")
    s.add_argument("-C", "--dir", default=".", help="folder to ship (default: current)")
    s.add_argument("-p", "--project", help="workspace name on the server (default: folder name)")
    s.add_argument("-a", "--artifact", action="append", metavar="GLOB",
                   help="files to bring back afterwards, e.g. -a 'coverage/**' (repeatable)")
    s.add_argument("-e", "--env", action="append", metavar="K=V")
    s.add_argument("-t", "--timeout", type=float, help="seconds before the job is killed")
    s.add_argument("--priority", type=int, default=0, help="higher runs sooner")
    s.add_argument("--fresh", action="store_true", help="wipe the server workspace first")
    s.add_argument("--no-upload", action="store_true", help="run in the existing server workspace")
    s.add_argument("--label")
    s.add_argument("command", nargs=argparse.REMAINDER)
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("ls", help="show the queue")
    s.add_argument("-n", "--limit", type=int, default=20)
    s.add_argument("-s", "--status")
    s.set_defaults(fn=cmd_ls)

    s = sub.add_parser("status", help="details of one job")
    s.add_argument("id")
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("logs", help="print a job's output")
    s.add_argument("id")
    s.add_argument("-f", "--follow", action="store_true")
    s.set_defaults(fn=cmd_logs)

    s = sub.add_parser("cancel", help="dequeue or stop a job")
    s.add_argument("id")
    s.set_defaults(fn=cmd_cancel)

    s = sub.add_parser("pull", help="download a job's artifacts")
    s.add_argument("id")
    s.add_argument("-o", "--out", default=".")
    s.set_defaults(fn=cmd_pull)

    a = p.parse_args(argv)
    try:
        a.fn(a)
    except DelegateError as e:
        die(str(e))


if __name__ == "__main__":
    main()
