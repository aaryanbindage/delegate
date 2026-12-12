"""Delegate desktop app (Windows / macOS / Linux).

The same binary is also the CLI: `Delegate serve`, `Delegate run -- ...` etc. With no
arguments it opens the app window. The window talks to a tiny API bound to 127.0.0.1
(guarded by a per-launch secret), which reuses the CLI's client/server code.
"""
import json
import multiprocessing
import os
import secrets
import socket
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__

ASSETS = Path(__file__).parent


def _fix_stdio(cli=False):
    """Windowed builds have no console: reattach to the terminal that launched us (CLI use on
    Windows), else send output to a log file instead of crashing on print()."""
    if cli and os.name == "nt" and getattr(sys, "frozen", False):
        import ctypes
        if ctypes.windll.kernel32.AttachConsole(-1):  # ATTACH_PARENT_PROCESS
            sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
            sys.stderr = sys.stdout
            try:
                sys.stdin = open("CONIN$", "r", encoding="utf-8")
            except OSError:
                pass
            return
    if sys.stdout is None or sys.stderr is None:
        from .config import home
        f = open(home() / "delegate.log", "a", buffering=1, encoding="utf-8")
        sys.stdout = sys.stdout or f
        sys.stderr = sys.stderr or f


class Api:
    def __init__(self):
        self.window = None
        self.local = None          # in-app server (server.Running)
        self.server_error = None
        self.server_starting = False
        self.ts_message = None
        self.bench_state = None
        self.live = None           # live.LiveHost while this machine shares its screen
        self.live_error = None
        self._live_beat = None

    # ---------- helpers ----------
    def _cfg(self):
        from .config import client_config
        return client_config()

    def _save(self, cfg):
        from .config import save_client_config
        save_client_config(cfg)

    def _client(self):
        from .client import Client
        return Client(self._cfg())

    def _health(self, url, timeout=1.5):
        import urllib.request
        try:
            with urllib.request.urlopen(url.rstrip("/") + "/api/health", timeout=timeout) as r:
                return json.loads(r.read())
        except Exception:
            return None

    def _local_server_url(self, tailscale_only):
        from . import tailscale
        if tailscale_only:
            me = tailscale.self_node()
            if me and me["ip"]:
                return f"http://{me['ip']}:7979"
        return "http://127.0.0.1:7979"

    # ---------- state ----------
    def state(self):
        from . import autostart, tailscale
        cfg = self._cfg()
        ts = tailscale.status()
        me = tailscale.self_node(ts) if ts else None
        out = {
            "version": __version__,
            "device": cfg.get("device"),
            "role": cfg.get("role"),
            "server": cfg.get("server"),
            "tailscale": {"installed": tailscale.cli_path() is not None, "running": bool(ts),
                          "name": (me["dns"] or me["ip"]) if me else None, "message": self.ts_message},
            "server_starting": self.server_starting,
            "server_error": self.server_error,
            "background": autostart.is_enabled(),
            "bench": self.bench_state,
            "platform": sys.platform,
            "live": self.live_state(),
        }
        if cfg.get("role") == "server":
            from .server import load_or_create_token
            out["token"] = load_or_create_token()
            if self.local:
                out["connect_urls"] = self.local.connect_urls()
            else:
                port = 7979
                out["connect_urls"] = [f"http://{a}:{port}" for a in tailscale.addresses(ts)]
        if cfg.get("server"):
            h = self._health(cfg["server"])
            out["online"] = bool(h)
            out["server_name"] = h and h.get("server")
        return out

    # ---------- tailscale ----------
    def tailscale_install(self):
        from . import tailscale
        res = tailscale.install_for_gui()
        self.ts_message = res.get("message")
        return res

    def tailscale_open(self):
        from . import tailscale
        return {"ok": tailscale.open_app()}

    # ---------- roles ----------
    def become_server(self, tailscale_only=True, background=False):
        from . import autostart, tailscale
        from .server import load_or_create_token
        if tailscale_only and not tailscale.status():
            return {"error": "Tailscale isn't connected. Connect it first, or turn off Tailscale-only."}
        token = load_or_create_token()
        url = self._local_server_url(tailscale_only)
        cfg = self._cfg()
        cfg.update({"role": "server", "server": url, "token": token, "tailscale_only": tailscale_only})
        self._save(cfg)
        if background:
            self.stop_local()
            args = ["serve"] + (["--tailscale"] if tailscale_only else [])
            if not autostart.enable(args):
                return {"error": "couldn't register the background service"}
            for _ in range(40):
                if self._health(url):
                    return {"ok": True}
                time.sleep(0.25)
            return {"error": "background server didn't start; see ~/.delegate/server.log"}
        autostart.disable()
        self.start_local()
        return {"ok": True}

    def start_local(self):
        if self.local or self.server_starting:
            return
        cfg = self._cfg()
        if self._health(cfg.get("server") or ""):  # something (e.g. the background service) is already serving
            return
        self.server_starting, self.server_error = True, None

        def go():
            from .server import StartError, start
            try:
                self.local = start(port=7979, tailscale_only=bool(cfg.get("tailscale_only")),
                                   log=lambda m: None)
                c2 = self._cfg()
                c2["server"] = self.local.local_url
                self._save(c2)
            except StartError as e:
                self.server_error = str(e)
            except Exception as e:  # noqa
                self.server_error = f"server failed: {e}"
            finally:
                self.server_starting = False
        threading.Thread(target=go, daemon=True).start()

    def stop_local(self):
        if self.local:
            self.local.stop()
            self.local = None

    def set_background(self, on):
        cfg = self._cfg()
        return self.become_server(bool(cfg.get("tailscale_only", True)), bool(on))

    def become_device(self, token, url=""):
        from . import tailscale
        from .client import Client, DelegateError
        token, url = (token or "").strip(), (url or "").strip()
        if not token:
            return {"error": "Paste the token shown on your server."}
        if not url:
            found = tailscale.discover()
            if found is None:
                return {"error": "Tailscale isn't running here, so the server can't be found automatically. "
                                 "Connect Tailscale or enter the server address."}
            if not found:
                return {"error": "No Delegate server found on your tailnet. Is it running on your big machine?"}
            url = found[0]["url"]
        if "://" not in url:
            url = "http://" + url
        if url.count(":") < 2:
            url += ":7979"
        cfg = self._cfg()
        cfg.update({"server": url.rstrip("/"), "token": token, "role": "device"})
        try:
            cl = Client(cfg)
            cl.req("GET", "/api/jobs?limit=1")
        except DelegateError as e:
            return {"error": str(e)}
        self.stop_local()
        self._save(cfg)
        self.benchmark()
        return {"ok": True, "server": url}

    def reset(self):
        from . import autostart
        if self.live:
            self._announce(False)
            self._live_stop()
        self.stop_local()
        if autostart.is_enabled():
            autostart.disable()
        cfg = self._cfg()
        for k in ("role", "server", "token", "tailscale_only", "live"):
            cfg.pop(k, None)
        self._save(cfg)
        return {"ok": True}

    def benchmark(self):
        if self.bench_state == "running":
            return {"ok": True}
        self.bench_state = "running"

        def go():
            from . import bench
            try:
                info = bench.report()
                cfg = self._cfg()
                info["name"] = cfg.get("device") or info["name"]
                self._client().req("POST", "/api/machines", info)
                self.bench_state = "done"
            except Exception as e:  # noqa
                self.bench_state = f"failed: {e}"
        threading.Thread(target=go, daemon=True).start()
        return {"ok": True}

    # ---------- Delegate Live ----------
    def _announce(self, on=True):
        cfg = self._cfg()
        if not (cfg.get("server") and cfg.get("token")):
            return
        body = {"name": cfg.get("device"), "url": self.live.url if (on and self.live) else "",
                "platform": self.live.screen.platform if self.live else sys.platform,
                "view_only": bool(self.live and self.live.view_only)}
        try:
            self._client().req("POST", "/api/live", body)
        except Exception:
            pass

    def _beat(self):
        while self.live:
            self._announce(True)
            for _ in range(25):
                if not self.live:
                    return
                time.sleep(1)

    def live_set(self, on, view_only=False):
        cfg = self._cfg()
        cfg["live"] = {"on": bool(on), "view_only": bool(view_only)}
        self._save(cfg)
        self._live_stop()
        self.live_error = None
        if not on:
            self._announce(False)
            return {"ok": True}
        return self._live_start()

    def _live_start(self):
        from . import live
        cfg = self._cfg()
        lc = cfg.get("live") or {}
        try:
            self.live = live.LiveHost(cfg.get("token") or "", cfg.get("device"),
                                      view_only=bool(lc.get("view_only"))).start()
        except live.LiveError as e:
            self.live_error = str(e)
            return {"error": str(e)}
        except Exception as e:  # noqa: BLE001
            self.live_error = f"Live failed to start: {e}"
            return {"error": self.live_error}
        self._live_beat = threading.Thread(target=self._beat, daemon=True)
        self._live_beat.start()
        return {"ok": True}

    def _live_stop(self):
        if self.live:
            h, self.live = self.live, None
            h.stop()

    def live_state(self):
        from . import live
        lc = self._cfg().get("live") or {}
        return {"on": bool(lc.get("on")), "view_only": bool(lc.get("view_only")),
                "running": bool(self.live), "error": self.live_error,
                "viewers": self.live.viewer_list() if self.live else [],
                "permissions": live.mac_permissions()}

    def live_kick(self, id=None):
        if self.live:
            self.live.kick(id)
        return {"ok": True}

    def live_targets(self):
        return self._client().req("GET", "/api/live")

    def live_connect(self, name):
        from . import live
        cfg = self._cfg()
        targets = self.live_targets()
        t = next((x for x in targets if x["name"] == name), None) if isinstance(targets, list) else None
        if not t:
            return {"error": f"{name} isn't sharing its screen right now. Open Delegate there and turn on Live."}
        try:
            return live.open_session(t["url"], cfg.get("token") or "", cfg.get("device"))
        except live.LiveError as e:
            return {"error": str(e)}

    def live_permission(self, kind):
        from . import live
        live.mac_request("screen" if kind == "screen" else "control")
        return {"ok": True}

    def fullscreen(self):
        if self.window:
            self.window.toggle_fullscreen()
            return {"ok": True}
        return {"error": "no window"}

    # ---------- queue ----------
    def jobs(self, limit=60):
        return self._client().req("GET", f"/api/jobs?limit={int(limit)}")

    def machines(self):
        return self._client().req("GET", "/api/machines")

    def projects(self):
        return self._client().req("GET", "/api/projects")

    def log(self, id, offset=0):
        resp = self._client().req("GET", f"/api/jobs/{id}/log?offset={int(offset)}", raw=True)
        data = resp.read().decode("utf-8", "replace")
        return {"text": data, "next": int(resp.headers.get("X-Next-Offset", offset)),
                "status": resp.headers.get("X-Job-Status"), "exit": resp.headers.get("X-Exit-Code"),
                "position": resp.headers.get("X-Position")}

    def job(self, id):
        return self._client().req("GET", f"/api/jobs/{id}")

    def cancel(self, id):
        return self._client().req("POST", f"/api/jobs/{id}/cancel")

    def run(self, folder, cmd, project="", artifacts=None, priority=0, fresh=False, upload=True):
        from .client import submit
        cmd = (cmd or "").strip()
        if not cmd:
            return {"error": "Enter a command to run."}
        cfg = self._cfg()
        root = Path(folder).expanduser() if folder else None
        if upload and (not root or not root.is_dir()):
            return {"error": "Choose a project folder first."}
        meta = {"cmd": cmd, "project": project or (root.name if root else "default"),
                "device": cfg.get("device"), "priority": int(priority or 0),
                "artifacts": [a for a in (artifacts or []) if a], "fresh": bool(fresh)}
        return submit(self._client(), root, meta, upload=upload)

    def pull(self, id):
        from .bundle import unpack_artifacts
        dest = self.pick_folder("Save artifacts to")
        if not dest:
            return {"cancelled": True}
        resp = self._client().req("GET", f"/api/jobs/{id}/artifacts", raw=True, timeout=600)
        with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as f:
            f.write(resp.read())
            p = f.name
        try:
            n = unpack_artifacts(p, dest)
        finally:
            os.unlink(p)
        return {"count": n, "dest": dest}

    # ---------- desktop bits ----------
    def pick_folder(self, title="Choose project folder"):
        if not self.window:
            return None
        import webview
        kind = getattr(getattr(webview, "FileDialog", None), "FOLDER", None) or webview.FOLDER_DIALOG
        res = self.window.create_file_dialog(kind)
        if not res:
            return None
        return res[0] if isinstance(res, (list, tuple)) else res

    def open_url(self, url):
        if url.startswith(("http://", "https://")):
            webbrowser.open(url)
        return {"ok": True}

    def copy(self, text):
        """Clipboard fallback when the webview blocks navigator.clipboard."""
        import subprocess
        try:
            if sys.platform == "darwin":
                subprocess.run(["pbcopy"], input=text.encode(), check=True)
            elif os.name == "nt":
                subprocess.run(["clip"], input=text.encode("utf-16le"), check=True)
            else:
                for tool in (["wl-copy"], ["xclip", "-selection", "clipboard"]):
                    try:
                        subprocess.run(tool, input=text.encode(), check=True)
                        break
                    except (OSError, subprocess.CalledProcessError):
                        continue
            return {"ok": True}
        except Exception as e:  # noqa
            return {"error": str(e)}

    def install_cli(self):
        """Put a `delegate` command on PATH that points at this app."""
        from .autostart import self_command
        cmd = self_command()
        if os.name == "nt":
            d = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Microsoft" / "WindowsApps"
            target = d / "delegate.cmd"
            exe = " ".join(f'"{c}"' for c in cmd)
            # `start /wait` makes cmd wait for the windowed exe and keeps its exit code
            target.write_text(f'@echo off\r\nstart "" /b /wait {exe} %*\r\nexit /b %errorlevel%\r\n')
        else:
            d = Path.home() / ".local" / "bin"
            d.mkdir(parents=True, exist_ok=True)
            target = d / "delegate"
            import shlex
            target.write_text("#!/bin/sh\nexec " + " ".join(shlex.quote(c) for c in cmd) + ' "$@"\n')
            target.chmod(0o755)
        on_path = str(d) in os.environ.get("PATH", "").split(os.pathsep)
        return {"ok": True, "path": str(target), "on_path": on_path}


def _bridge(api):
    key = secrets.token_urlsafe(24)
    html = (ASSETS / "app.html").read_text(encoding="utf-8").replace("__DELEGATE_KEY__", key)
    blocked = {"window"}

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            b = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b)

        def _host_ok(self):
            # defeats DNS-rebinding: only answer requests addressed to our own loopback origin
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_address[1]}"

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, {"error": "forbidden"})
            if self.path in ("/", "/index.html"):
                return self._send(200, html.encode(), "text/html; charset=utf-8")
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self._host_ok() or self.headers.get("X-Key") != key:
                return self._send(403, {"error": "forbidden"})
            name = self.path.rsplit("/", 1)[-1]
            fn = getattr(api, name, None)
            if name.startswith("_") or name in blocked or not callable(fn):
                return self._send(404, {"error": f"no such call {name}"})
            n = int(self.headers.get("Content-Length") or 0)
            args = json.loads(self.rfile.read(n) or b"{}")
            try:
                res = fn(**args)
            except Exception as e:  # DelegateError and friends surface in the UI
                return self._send(200, {"error": str(e)})
            self._send(200, res if res is not None else {"ok": True})

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{httpd.server_address[1]}/"


def run_gui():
    api = Api()
    cfg = api._cfg()
    if cfg.get("role") == "server":
        api.start_local()
    if (cfg.get("live") or {}).get("on") and cfg.get("token"):
        threading.Thread(target=api._live_start, daemon=True).start()
    url = _bridge(api)
    if sys.platform.startswith("linux"):
        os.environ.setdefault("QT_API", "pyqt6")
    try:
        import webview
    except Exception:
        webview = None
    if webview is not None:
        try:
            api.window = webview.create_window("Delegate", url, width=1060, height=740,
                                               min_size=(760, 540), background_color="#0f1115")
            webview.start(gui="qt" if sys.platform.startswith("linux") else None)
            api._live_stop()
            api._announce(False)
            api.stop_local()
            return
        except Exception as e:  # no usable native webview: fall back to the browser
            print(f"native window unavailable ({e}); opening in your browser", file=sys.stderr)
    webbrowser.open(url)
    print(f"Delegate is running at {url}  (Ctrl-C to quit)")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        api._live_stop()
        api._announce(False)
        api.stop_local()


def main():
    multiprocessing.freeze_support()
    args = [a for a in sys.argv[1:] if not a.startswith("-psn_")]  # old macOS Finder launch arg
    cli = bool(args) and args[0] != "--gui"
    _fix_stdio(cli)
    if cli:
        from .cli import main as cli_main
        cli_main(args)
        return
    run_gui()


if __name__ == "__main__":
    main()
