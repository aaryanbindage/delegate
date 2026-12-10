import json
import os
import socket
from pathlib import Path


def home():
    d = Path(os.environ.get("DELEGATE_HOME", Path.home() / ".delegate"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def client_config():
    f = home() / "client.json"
    cfg = json.loads(f.read_text()) if f.exists() else {}
    if os.environ.get("DELEGATE_SERVER"):
        cfg["server"] = os.environ["DELEGATE_SERVER"]
    if os.environ.get("DELEGATE_TOKEN"):
        cfg["token"] = os.environ["DELEGATE_TOKEN"]
    cfg.setdefault("device", socket.gethostname().split(".")[0])
    return cfg


def save_client_config(cfg):
    f = home() / "client.json"
    f.write_text(json.dumps(cfg, indent=2))
    try:
        os.chmod(f, 0o600)
    except OSError:
        pass
