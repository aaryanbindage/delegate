"""The queue server + worker. Run this on your most powerful machine."""
import hmac
import json
import os
import re
import secrets
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import bench
from .bundle import pack_artifacts, sync_workspace
from .config import home

FINAL = {"succeeded", "failed", "cancelled", "timeout", "error"}


def server_dir():
    d = home() / "server"
    for sub in ("uploads", "logs", "artifacts", "projects"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    return d


def load_or_create_token():
    f = server_dir() / "token"
    if f.exists():
        return f.read_text().strip()
    tok = secrets.token_urlsafe(24)
    f.write_text(tok)
    try:
        os.chmod(f, 0o600)
    except OSError:
        pass
    return tok


def _tilde(path):
    """~/... for paths under the home folder: shorter, and doesn't print the username into job logs."""
    try:
        return "~/" + Path(path).resolve().relative_to(Path.home().resolve()).as_posix()
    except ValueError:
        return str(path)


def safe_project(name):
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", name or "default").strip(".-")
    return name[:80] or "default"


class Store:
    COLS = ["id", "cmd", "project", "device", "status", "exit_code", "created", "started",
            "finished", "priority", "timeout", "env", "artifacts", "fresh", "has_upload",
            "label", "note", "cancel_requested", "artifact_count"]

    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY, cmd TEXT, project TEXT, device TEXT, status TEXT,
            exit_code INTEGER, created REAL, started REAL, finished REAL,
            priority INTEGER DEFAULT 0, timeout REAL, env TEXT, artifacts TEXT,
            fresh INTEGER DEFAULT 0, has_upload INTEGER DEFAULT 0, label TEXT, note TEXT,
            cancel_requested INTEGER DEFAULT 0, artifact_count INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS machines (name TEXT PRIMARY KEY, info TEXT, last_seen REAL, is_server INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS live (name TEXT PRIMARY KEY, url TEXT, platform TEXT, view_only INTEGER, seen REAL);
        """)
        # Jobs that were running when the server died can't be resumed.
        self.db.execute("UPDATE jobs SET status='error', note='server restarted mid-run', finished=? "
                        "WHERE status='running'", (time.time(),))
        self.db.commit()

    def _row(self, r):
        if r is None:
            return None
        d = dict(r)
        d["env"] = json.loads(d["env"] or "{}")
        d["artifacts"] = json.loads(d["artifacts"] or "[]")
        return d

    def create(self, job):
        with self.lock:
            while True:
                jid = secrets.token_hex(3)
                if not self.db.execute("SELECT 1 FROM jobs WHERE id=?", (jid,)).fetchone():
                    break
            self.db.execute(
                "INSERT INTO jobs (id, cmd, project, device, status, created, priority, timeout, env, "
                "artifacts, fresh, has_upload, label) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (jid, job["cmd"], job["project"], job.get("device", "?"), "queued", time.time(),
                 int(job.get("priority", 0)), job.get("timeout"), json.dumps(job.get("env", {})),
                 json.dumps(job.get("artifacts", [])), int(bool(job.get("fresh"))),
                 int(bool(job.get("has_upload"))), job.get("label")))
            self.db.commit()
            return jid

    def get(self, jid):
        with self.lock:
            return self._row(self.db.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone())

    def list(self, limit=50, status=None):
        q, args = "SELECT * FROM jobs", []
        if status:
            q += " WHERE status=?"
            args.append(status)
        q += " ORDER BY created DESC LIMIT ?"
        args.append(limit)
        with self.lock:
            return [self._row(r) for r in self.db.execute(q, args).fetchall()]

    def queue_position(self, jid):
        with self.lock:
            rows = self.db.execute("SELECT id FROM jobs WHERE status='queued' "
                                   "ORDER BY priority DESC, created ASC").fetchall()
        ids = [r[0] for r in rows]
        return ids.index(jid) + 1 if jid in ids else None

    def claim(self, busy_projects):
        with self.lock:
            rows = self.db.execute("SELECT * FROM jobs WHERE status='queued' "
                                   "ORDER BY priority DESC, created ASC").fetchall()
            for r in rows:
                if r["project"] in busy_projects:
                    continue
                self.db.execute("UPDATE jobs SET status='running', started=? WHERE id=?",
                                (time.time(), r["id"]))
                self.db.commit()
                return self._row(r)
        return None

    def update(self, jid, **fields):
        if not fields:
            return
        sets = ", ".join(f"{k}=?" for k in fields)
        with self.lock:
            self.db.execute(f"UPDATE jobs SET {sets} WHERE id=?", (*fields.values(), jid))
            self.db.commit()

    def cancel(self, jid):
        """Atomically cancel a queued job, or flag a running one. Returns the prior status."""
        with self.lock:
            cur = self.db.execute("UPDATE jobs SET status='cancelled', finished=? "
                                  "WHERE id=? AND status='queued'", (time.time(), jid))
            if cur.rowcount:
                self.db.commit()
                return "queued"
            self.db.execute("UPDATE jobs SET cancel_requested=1 WHERE id=? AND status='running'", (jid,))
            self.db.commit()
            r = self.db.execute("SELECT status FROM jobs WHERE id=?", (jid,)).fetchone()
            return r[0] if r else None

    def projects(self):
        with self.lock:
            return [r[0] for r in self.db.execute(
                "SELECT project FROM jobs GROUP BY project ORDER BY MAX(created) DESC").fetchall()]

    def upsert_machine(self, info, is_server=False):
        with self.lock:
            self.db.execute("INSERT INTO machines (name, info, last_seen, is_server) VALUES (?,?,?,?) "
                            "ON CONFLICT(name) DO UPDATE SET info=excluded.info, last_seen=excluded.last_seen, "
                            "is_server=CASE WHEN excluded.is_server=1 THEN 1 ELSE machines.is_server END",
                            (info["name"], json.dumps(info), time.time(), int(is_server)))
            if is_server:
                self.db.execute("UPDATE machines SET is_server=0 WHERE name<>?", (info["name"],))
            self.db.commit()

    def machines(self):
        with self.lock:
            rows = self.db.execute("SELECT * FROM machines").fetchall()
        out = []
        for r in rows:
            d = json.loads(r["info"])
            d["last_seen"] = r["last_seen"]
            d["is_server"] = bool(r["is_server"])
            out.append(d)
        return sorted(out, key=lambda m: m.get("multi_score") or 0, reverse=True)

    # Delegate Live: machines currently sharing their screen (they re-announce every ~25 s)
    def live_announce(self, name, url, platform, view_only):
        with self.lock:
            if url:
                self.db.execute("INSERT OR REPLACE INTO live (name, url, platform, view_only, seen) VALUES (?,?,?,?,?)",
                                (name, url, platform, int(bool(view_only)), time.time()))
            else:
                self.db.execute("DELETE FROM live WHERE name=?", (name,))
            self.db.commit()

    def live_list(self, max_age=75):
        with self.lock:
            rows = self.db.execute("SELECT * FROM live WHERE seen > ? ORDER BY name",
                                   (time.time() - max_age,)).fetchall()
        return [{"name": r["name"], "url": r["url"], "platform": r["platform"],
                 "view_only": bool(r["view_only"]), "seen": r["seen"]} for r in rows]


class Worker:
    def __init__(self, store, slots):
        self.store = store
        self.slots = slots
        self.dir = server_dir()
        self.cond = threading.Condition()
        self.busy = set()
        self.procs = {}
        self.stop = False

    def start(self):
        for i in range(self.slots):
            threading.Thread(target=self._loop, name=f"slot-{i}", daemon=True).start()

    def notify(self):
        with self.cond:
            self.cond.notify_all()

    def _loop(self):
        while not self.stop:
            with self.cond:
                job = self.store.claim(self.busy)
                if job:
                    self.busy.add(job["project"])
                else:
                    self.cond.wait(timeout=2)
                    continue
            try:
                self._run(job)
            except Exception as e:  # never let a slot die
                self.store.update(job["id"], status="error", note=str(e)[:500], finished=time.time())
            finally:
                with self.cond:
                    self.busy.discard(job["project"])
                    self.cond.notify_all()

    def _run(self, job):
        jid, project = job["id"], job["project"]
        ws = self.dir / "projects" / project
        manifest = self.dir / "projects" / f".{project}.manifest.json"
        log_path = self.dir / "logs" / f"{jid}.log"
        upload = self.dir / "uploads" / f"{jid}.tar.gz"
        with open(log_path, "ab", buffering=0) as log:
            def say(msg):
                log.write(f"\x1b[2m[delegate] {msg}\x1b[0m\n".encode())

            if job["fresh"] and ws.exists():
                shutil.rmtree(ws, ignore_errors=True)
                manifest.unlink(missing_ok=True)
                say("fresh workspace requested: wiped")
            ws.mkdir(parents=True, exist_ok=True)
            if upload.exists():
                n, removed = sync_workspace(ws, upload, manifest)
                upload.unlink(missing_ok=True)
                say(f"synced {n} files ({removed} removed) into {_tilde(ws)}")
            say(f"running on {socket.gethostname()}: {job['cmd']}")

            env = os.environ.copy()
            env.update({k: str(v) for k, v in (job["env"] or {}).items()})
            env["DELEGATE_JOB_ID"] = jid
            env["DELEGATE"] = "1"
            kwargs = {}
            if os.name == "nt":
                kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                kwargs["start_new_session"] = True
            t0 = time.time()
            proc = subprocess.Popen(job["cmd"], shell=True, cwd=ws, env=env, stdout=log,
                                    stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **kwargs)
            self.procs[jid] = proc
            status = None
            try:
                while proc.poll() is None:
                    time.sleep(0.25)
                    timeout = job["timeout"]
                    if timeout and time.time() - t0 > timeout:
                        status = "timeout"
                        self._kill(proc)
                    elif jid in self._cancel_flags():
                        status = "cancelled"
                        self._kill(proc)
            finally:
                self.procs.pop(jid, None)
            code = proc.returncode
            if status is None:
                status = "succeeded" if code == 0 else "failed"
            elapsed = time.time() - t0
            say(f"{status} (exit {code}) in {elapsed:.1f}s")

            count = 0
            if job["artifacts"]:
                count = pack_artifacts(ws, job["artifacts"], self.dir / "artifacts" / f"{jid}.tar.gz")
                say(f"collected {count} artifact(s)")
        self.store.update(jid, status=status, exit_code=code, finished=time.time(),
                          artifact_count=count)

    def _cancel_flags(self):
        with self.store.lock:
            return {r[0] for r in self.store.db.execute(
                "SELECT id FROM jobs WHERE status='running' AND cancel_requested=1").fetchall()}

    def _kill(self, proc):
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
            else:
                os.killpg(proc.pid, signal.SIGTERM)
                for _ in range(20):
                    if proc.poll() is not None:
                        return
                    time.sleep(0.25)
                os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass


def make_handler(store, worker, token, server_info):
    dashboard = (Path(__file__).parent / "dashboard.html").read_bytes()
    sdir = server_dir()

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, body=b"", ctype="application/json", headers=None):
            if isinstance(body, (dict, list)):
                body = json.dumps(body).encode()
            elif isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _auth(self):
            got = self.headers.get("Authorization", "")
            if got.startswith("Bearer ") and hmac.compare_digest(got[7:].encode(), token.encode()):
                return True
            self._send(401, {"error": "bad or missing token"})
            return False

        def _body_json(self):
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")

        def do_GET(self):
            u = urlparse(self.path)
            parts = [p for p in u.path.split("/") if p]
            qs = parse_qs(u.query)
            if not parts:
                return self._send(200, dashboard, "text/html; charset=utf-8")
            if parts == ["api", "health"]:
                return self._send(200, {"ok": True, "server": server_info["name"]})
            if not self._auth():
                return
            if parts == ["api", "jobs"]:
                return self._send(200, store.list(int(qs.get("limit", ["50"])[0]),
                                                  qs.get("status", [None])[0]))
            if parts == ["api", "projects"]:
                return self._send(200, store.projects())
            if parts == ["api", "machines"]:
                return self._send(200, store.machines())
            if parts == ["api", "live"]:
                return self._send(200, store.live_list())
            if len(parts) >= 3 and parts[:2] == ["api", "jobs"]:
                job = store.get(parts[2])
                if not job:
                    return self._send(404, {"error": "no such job"})
                if len(parts) == 3:
                    job["position"] = store.queue_position(job["id"])
                    return self._send(200, job)
                if parts[3] == "log":
                    off = int(qs.get("offset", ["0"])[0])
                    lp = sdir / "logs" / f"{job['id']}.log"
                    data = b""
                    if lp.exists():
                        with open(lp, "rb") as f:
                            f.seek(off)
                            data = f.read(1 << 20)
                    return self._send(200, data, "application/octet-stream", {
                        "X-Next-Offset": str(off + len(data)), "X-Job-Status": job["status"],
                        "X-Exit-Code": "" if job["exit_code"] is None else str(job["exit_code"]),
                        "X-Position": str(store.queue_position(job["id"]) or "")})
                if parts[3] == "artifacts":
                    ap = sdir / "artifacts" / f"{job['id']}.tar.gz"
                    if not ap.exists():
                        return self._send(404, {"error": "no artifacts for this job"})
                    return self._send(200, ap.read_bytes(), "application/gzip")
            self._send(404, {"error": "not found"})

        def do_POST(self):
            parts = [p for p in urlparse(self.path).path.split("/") if p]
            if not self._auth():
                return
            if parts == ["api", "jobs"]:
                ctype = self.headers.get("Content-Type", "")
                if ctype.startswith("application/json"):
                    meta, upload = self._body_json(), None
                else:
                    import base64
                    meta = json.loads(base64.urlsafe_b64decode(self.headers["X-Delegate-Job"]))
                    upload = int(self.headers.get("Content-Length") or 0)
                if not meta.get("cmd"):
                    return self._send(400, {"error": "cmd is required"})
                meta["project"] = safe_project(meta.get("project"))
                meta["has_upload"] = bool(upload)
                tmp = None
                if upload:
                    tmp = sdir / "uploads" / f"incoming-{secrets.token_hex(6)}"
                    remaining = upload
                    with open(tmp, "wb") as f:
                        while remaining > 0:
                            chunk = self.rfile.read(min(remaining, 1 << 20))
                            if not chunk:
                                break
                            f.write(chunk)
                            remaining -= len(chunk)
                    if remaining:
                        tmp.unlink(missing_ok=True)
                        return self._send(400, {"error": "upload truncated"})
                jid = store.create(meta)
                if tmp:
                    tmp.rename(sdir / "uploads" / f"{jid}.tar.gz")
                worker.notify()
                return self._send(201, {"id": jid, "position": store.queue_position(jid)})
            if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "cancel":
                job = store.get(parts[2])
                if not job:
                    return self._send(404, {"error": "no such job"})
                was = store.cancel(job["id"])
                if was == "queued":
                    (sdir / "uploads" / f"{job['id']}.tar.gz").unlink(missing_ok=True)
                return self._send(200, {"ok": True, "was": was})
            if parts == ["api", "machines"]:
                info = self._body_json()
                if not info.get("name"):
                    return self._send(400, {"error": "name required"})
                store.upsert_machine(info, is_server=False)
                return self._send(200, {"ok": True})
            if parts == ["api", "live"]:
                b = self._body_json()
                url = b.get("url") or ""
                if not b.get("name") or (url and not url.startswith("http://")):
                    return self._send(400, {"error": "name and http:// url required"})
                store.live_announce(str(b["name"])[:128], url[:256], str(b.get("platform") or "")[:32],
                                    b.get("view_only"))
                return self._send(200, {"ok": True})
            self._send(404, {"error": "not found"})

    return H


def lan_addresses():
    addrs = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        addrs.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        addrs.add(socket.gethostname().split(".")[0] + ".local")
    except OSError:
        pass
    return sorted(addrs)


class Running:
    """A started server: queue, worker and HTTP listener, all on background threads."""

    def __init__(self, httpd, worker, store, token, info, host, port, ts_addrs, tailscale_only):
        self.httpd, self.worker, self.store = httpd, worker, store
        self.token, self.info, self.host, self.port = token, info, host, port
        self.ts_addrs, self.tailscale_only = ts_addrs, tailscale_only
        self.thread = threading.Thread(target=httpd.serve_forever, name="http", daemon=True)

    @property
    def local_url(self):
        h = "127.0.0.1" if self.host in ("0.0.0.0", "::", "") else self.host
        return f"http://{h}:{self.port}"

    def connect_urls(self):
        urls = [f"http://{a}:{self.port}" for a in self.ts_addrs]
        if not self.tailscale_only:
            urls += [f"http://{a}:{self.port}" for a in lan_addresses() if a not in self.ts_addrs]
        return urls

    def stop(self):
        self.worker.stop = True
        self.httpd.shutdown()
        self.httpd.server_close()


class StartError(Exception):
    pass


def start(host="0.0.0.0", port=7979, slots=1, skip_bench=False, tailscale_only=False, log=print):
    from . import tailscale
    ts_status = tailscale.status()
    ts_addrs = tailscale.addresses(ts_status)
    if tailscale_only:
        me = tailscale.self_node(ts_status)
        if not me or not me["ip"]:
            raise StartError("Tailscale-only mode, but Tailscale isn't installed/running on this machine.")
        host = me["ip"]
    token = load_or_create_token()
    store = Store(server_dir() / "jobs.db")
    info = {"name": socket.gethostname().split(".")[0], "cores": os.cpu_count()}
    store.upsert_machine(info, is_server=True)
    if not skip_bench:
        # listen right away; the score shows up in `machines` a few seconds later
        def _bench():
            try:
                full = bench.report()
                full["name"] = info["name"]
                store.upsert_machine(full, is_server=True)
            except Exception as e:  # noqa
                log(f"benchmark failed: {e}")
        threading.Thread(target=_bench, name="bench", daemon=True).start()
    try:
        httpd = ThreadingHTTPServer((host, port), None)
    except OSError as e:
        raise StartError(f"can't listen on {host}:{port}: {e.strerror or e}")
    worker = Worker(store, slots)
    httpd.RequestHandlerClass = make_handler(store, worker, token, info)
    httpd.daemon_threads = True
    worker.start()
    run = Running(httpd, worker, store, token, info, host, port, ts_addrs, tailscale_only)
    run.thread.start()
    return run


def serve(host="0.0.0.0", port=7979, slots=1, skip_bench=False, tailscale_only=False):
    try:
        run = start(host, port, slots, skip_bench, tailscale_only,
                    log=lambda m: print(m, flush=True))
    except StartError as e:
        sys.exit(f"delegate: {e}")
    token, ts_addrs, info, host = run.token, run.ts_addrs, run.info, run.host
    print(f"\ndelegate server '{info['name']}' listening on {host}:{port} with {slots} slot(s)")
    print(f"workspaces: {server_dir() / 'projects'}\n")
    print("On each of your other devices, run one of:")
    if ts_addrs:
        print("  over Tailscale (works from anywhere on your tailnet):")
        print(f"    delegate connect {token}")
        for a in ts_addrs:
            print(f"    delegate connect http://{a}:{port} {token}")
    if not tailscale_only:
        if ts_addrs:
            print("  on the same local network:")
        for a in lan_addresses():
            if a not in ts_addrs:
                print(f"    delegate connect http://{a}:{port} {token}")
    if not ts_addrs:
        print("  (tip: run `delegate setup` to add Tailscale so devices can reach this from anywhere)")
    dash = (ts_addrs if tailscale_only else (ts_addrs or lan_addresses())) or ["localhost"]
    print(f"\nDashboard (any browser, incl. phone): http://{dash[0]}:{port}/")
    if tailscale_only:
        print("Bound to the Tailscale interface only: not reachable from your LAN or the internet.")
    print("Ctrl-C to stop.\n", flush=True)
    pidf = server_dir() / "pid"
    pidf.write_text(str(os.getpid()))
    try:
        while run.thread.is_alive():
            run.thread.join(1)
    except KeyboardInterrupt:
        print("\nstopping...")
    finally:
        pidf.unlink(missing_ok=True)
        run.stop()
        sys.exit(0)
