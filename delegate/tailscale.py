"""Tailscale integration: find this machine's tailnet address and discover delegate servers on peers."""
import json
import os
import shutil
import subprocess
import urllib.request
from concurrent.futures import ThreadPoolExecutor

MAC_APP_CLI = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"


def cli_path():
    override = os.environ.get("DELEGATE_TAILSCALE")
    if override:
        return override
    found = shutil.which("tailscale")
    if found:
        return found
    if os.path.exists(MAC_APP_CLI):
        return MAC_APP_CLI
    return None


def status():
    """Parsed `tailscale status --json`, or None if Tailscale isn't installed or running."""
    exe = cli_path()
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    try:
        st = json.loads(out.stdout)
    except ValueError:
        return None
    if st.get("BackendState") not in (None, "Running"):
        return None
    return st


def _node(n):
    ips = n.get("TailscaleIPs") or []
    v4 = next((ip for ip in ips if ":" not in ip), ips[0] if ips else None)
    dns = (n.get("DNSName") or "").rstrip(".")
    return {"host": n.get("HostName") or dns.split(".")[0], "dns": dns or None, "ip": v4,
            "os": n.get("OS"), "online": n.get("Online", True)}


def self_node(st=None):
    st = st or status()
    return _node(st["Self"]) if st and st.get("Self") else None


def peers(st=None):
    st = st or status()
    if not st:
        return []
    return [_node(p) for p in (st.get("Peer") or {}).values()]


def addresses(st=None):
    """Ways other tailnet devices can reach this machine: MagicDNS name first, then IP."""
    me = self_node(st)
    if not me:
        return []
    return [a for a in (me["dns"], me["ip"]) if a]


def _probe(addr, port, timeout):
    url = f"http://{addr}:{port}"
    try:
        with urllib.request.urlopen(url + "/api/health", timeout=timeout) as r:
            data = json.loads(r.read())
        if data.get("ok"):
            return url, data.get("server")
    except Exception:
        pass
    return None


def discover(port=7979, timeout=1.5, include_self=True):
    """Probe every online tailnet device (and this one) for a delegate server."""
    st = status()
    if not st:
        return None
    nodes = [p for p in peers(st) if p["online"] and p["ip"]]
    me = self_node(st)
    if include_self and me and me["ip"]:
        nodes.append(me)
    found = []
    with ThreadPoolExecutor(max_workers=32) as ex:
        results = ex.map(lambda n: (n, _probe(n["ip"], port, timeout)), nodes)
        for node, hit in results:
            if hit:
                addr = node["dns"] or node["ip"]
                found.append({"url": f"http://{addr}:{port}", "ip_url": hit[0],
                              "server": hit[1], "host": node["host"]})
    return found
