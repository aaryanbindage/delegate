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
        return override if os.path.exists(override) else None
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


# ---------- install / login ----------

DOWNLOAD_PAGE = "https://tailscale.com/download"


def _yes(prompt, default=True):
    import sys
    if not sys.stdin.isatty():
        return False  # never install things unattended unless -y was given
    ans = input(f"{prompt} [{'Y/n' if default else 'y/N'}] ").strip().lower()
    return default if not ans else ans.startswith("y")


def _sh(cmd):
    print("  $ " + (cmd if isinstance(cmd, str) else " ".join(cmd)), flush=True)
    try:
        return subprocess.run(cmd, shell=isinstance(cmd, str)).returncode == 0
    except OSError as e:
        print(f"  failed: {e}")
        return False


def install():
    """Install Tailscale with the platform's normal installer. Returns True if a CLI is now present."""
    import platform
    system = platform.system()
    if system == "Darwin":
        if shutil.which("brew"):
            _sh(["brew", "install", "--cask", "tailscale-app"]) or _sh(["brew", "install", "--cask", "tailscale"])
        if not cli_path():
            print(f"Install the Tailscale app from {DOWNLOAD_PAGE}/mac (or the Mac App Store), then rerun.")
            _sh(["open", f"{DOWNLOAD_PAGE}/mac"])
            return False
        _sh(["open", "-a", "Tailscale"])  # starts the system extension/daemon
    elif system == "Linux":
        _sh("curl -fsSL https://tailscale.com/install.sh | sh")
    elif system == "Windows":
        if shutil.which("winget"):
            _sh(["winget", "install", "--id", "Tailscale.Tailscale", "-e",
                 "--accept-source-agreements", "--accept-package-agreements"])
        if not cli_path() and os.path.exists(r"C:\Program Files\Tailscale\tailscale.exe"):
            os.environ["DELEGATE_TAILSCALE"] = r"C:\Program Files\Tailscale\tailscale.exe"
    else:
        print(f"Don't know how to install Tailscale on {system}; see {DOWNLOAD_PAGE}")
    return cli_path() is not None


def login():
    """Bring Tailscale up; prints a login URL the first time."""
    import platform
    exe = cli_path()
    cmd = [exe, "up"]
    if platform.system() == "Linux" and os.geteuid() != 0 and shutil.which("sudo"):
        cmd = ["sudo"] + cmd
    _sh(cmd)
    return status() is not None


def ensure(ask=True):
    """Make sure Tailscale is installed and connected. Returns True when it's ready."""
    if status():
        return True
    if not cli_path():
        print("Tailscale isn't installed. Delegate uses it so your devices can reach the "
              "server from anywhere, without opening ports.")
        if ask and not _yes("Install Tailscale now?"):
            return False
        if not install():
            return False
        if status():
            return True
    print("Tailscale is installed but not connected.")
    if ask and not _yes("Log in to Tailscale now?"):
        return False
    return login()


def install_for_gui():
    """Non-interactive install path for the desktop app. Returns a dict the UI can show."""
    import platform
    import webbrowser
    system = platform.system()
    if system == "Darwin":
        if shutil.which("brew") and (_sh(["brew", "install", "--cask", "tailscale-app"])
                                     or _sh(["brew", "install", "--cask", "tailscale"])):
            _sh(["open", "-a", "Tailscale"])
            return {"ok": True, "message": "Tailscale installed. Log in using the Tailscale icon in the menu bar."}
        webbrowser.open(f"{DOWNLOAD_PAGE}/mac")
        return {"ok": False, "message": "Opened the Tailscale download page. Install it, log in, then come back."}
    if system == "Windows":
        if shutil.which("winget") and _sh(["winget", "install", "--id", "Tailscale.Tailscale", "-e",
                                           "--accept-source-agreements", "--accept-package-agreements"]):
            return {"ok": True, "message": "Tailscale installed. Log in from the Tailscale icon in the system tray."}
        webbrowser.open(f"{DOWNLOAD_PAGE}/windows")
        return {"ok": False, "message": "Opened the Tailscale download page. Install it, log in, then come back."}
    if system == "Linux":
        return {"ok": False, "command": "curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up",
                "message": "Installing Tailscale on Linux needs your password. Run this in a terminal:"}
    webbrowser.open(DOWNLOAD_PAGE)
    return {"ok": False, "message": "Opened the Tailscale download page."}


def open_app():
    """Bring up Tailscale's own UI so the user can log in."""
    import platform
    system = platform.system()
    if system == "Darwin":
        return _sh(["open", "-a", "Tailscale"])
    if system == "Windows":
        exe = r"C:\Program Files\Tailscale\tailscale-ipn.exe"
        if os.path.exists(exe):
            subprocess.Popen([exe])
            return True
    exe = cli_path()
    if exe:
        try:
            out = subprocess.run([exe, "up", "--timeout=2s"], capture_output=True, text=True, timeout=10)
            import re
            import webbrowser
            m = re.search(r"https://login\.tailscale\.com/\S+", out.stdout + out.stderr)
            if m:
                webbrowser.open(m.group(0))
                return True
        except (OSError, subprocess.TimeoutExpired):
            pass
    return False
