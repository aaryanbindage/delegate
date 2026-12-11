"""HTTP client for a delegate server, shared by the CLI and the desktop app."""
import base64
import json
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from .config import client_config


class DelegateError(Exception):
    pass


class Client:
    def __init__(self, cfg=None):
        self.cfg = cfg or client_config()
        if not self.cfg.get("server") or not self.cfg.get("token"):
            raise DelegateError("not connected. Run `delegate serve` on your strongest machine, then "
                                "`delegate connect <token>` here (or use the Delegate app).")
        self.base = self.cfg["server"].rstrip("/")

    def req(self, method, path, body=None, headers=None, raw=False, timeout=30):
        h = {"Authorization": f"Bearer {self.cfg['token']}"}
        h.update(headers or {})
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        r = urllib.request.Request(self.base + path, data=body, method=method, headers=h)
        try:
            resp = urllib.request.urlopen(r, timeout=timeout)
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read()).get("error")
            except Exception:
                msg = e.reason
            raise DelegateError(f"server said {e.code}: {msg}")
        except (urllib.error.URLError, OSError) as e:
            raise DelegateError(f"can't reach {self.base}: {getattr(e, 'reason', e)}")
        if raw:
            return resp
        with resp:
            return json.loads(resp.read() or b"null")


def submit(cl, root, meta, upload=True, progress=None):
    """Queue a job. With upload, ships `root` (git-tracked files) to the server first."""
    if not upload:
        return cl.req("POST", "/api/jobs", meta)
    from .bundle import make_bundle
    root = Path(root).resolve()
    if not root.is_dir():
        raise DelegateError(f"not a folder: {root}")
    with tempfile.TemporaryDirectory() as td:
        tar = Path(td) / "bundle.tar.gz"
        files = make_bundle(root, tar)
        size = tar.stat().st_size
        if progress:
            progress(f"packed {len(files)} files ({size / 1024:.0f} KB) from {root}")
        hdr = base64.urlsafe_b64encode(json.dumps(meta).encode()).decode()
        with open(tar, "rb") as f:
            return cl.req("POST", "/api/jobs", body=f, timeout=600, headers={
                "X-Delegate-Job": hdr, "Content-Type": "application/gzip",
                "Content-Length": str(size)})
