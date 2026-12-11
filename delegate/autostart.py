"""Run the delegate server in the background at login (launchd / systemd / Windows Run key)."""
import os
import platform
import shlex
import subprocess
import sys
from pathlib import Path

from .config import home

LABEL = "com.delegate.server"
SYSTEM = platform.system()


def self_command():
    """How to invoke delegate's CLI from outside: the app binary itself when frozen."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, "-m", "delegate"]


def _mac_plist():
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def _linux_unit():
    return Path.home() / ".config" / "systemd" / "user" / "delegate.service"


def _run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None


def enable(args):
    """Install + start a login item running `delegate <args>`."""
    cmd = self_command() + list(args)
    log = home() / "server.log"
    env_home = os.environ.get("DELEGATE_HOME")
    if SYSTEM == "Darwin":
        from xml.sax.saxutils import escape
        p = _mac_plist()
        p.parent.mkdir(parents=True, exist_ok=True)
        argv = "".join(f"<string>{escape(a)}</string>" for a in cmd)
        envxml = (f"<key>EnvironmentVariables</key><dict><key>DELEGATE_HOME</key>"
                  f"<string>{escape(env_home)}</string></dict>") if env_home else ""
        p.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>{LABEL}</string>
<key>ProgramArguments</key><array>{argv}</array>
<key>RunAtLoad</key><true/>
<key>KeepAlive</key><true/>
<key>StandardOutPath</key><string>{escape(str(log))}</string>
<key>StandardErrorPath</key><string>{escape(str(log))}</string>
{envxml}
</dict></plist>
""")
        uid = os.getuid()
        _run(["launchctl", "bootout", f"gui/{uid}/{LABEL}"])
        r = _run(["launchctl", "bootstrap", f"gui/{uid}", str(p)])
        return r is not None and r.returncode == 0
    if SYSTEM == "Linux":
        u = _linux_unit()
        u.parent.mkdir(parents=True, exist_ok=True)
        envline = f"Environment=DELEGATE_HOME={env_home}\n" if env_home else ""
        u.write_text(f"""[Unit]
Description=delegate job server
After=network-online.target

[Service]
ExecStart={shlex.join(cmd)}
Restart=on-failure
{envline}StandardOutput=append:{log}
StandardError=append:{log}

[Install]
WantedBy=default.target
""")
        _run(["systemctl", "--user", "daemon-reload"])
        r = _run(["systemctl", "--user", "enable", "--now", "delegate.service"])
        return r is not None and r.returncode == 0
    if SYSTEM == "Windows":
        import winreg
        line = subprocess.list2cmdline(cmd)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "DelegateServer", 0, winreg.REG_SZ, line)
        flags = 0x00000008 | 0x08000000  # DETACHED_PROCESS | CREATE_NO_WINDOW
        subprocess.Popen(cmd, creationflags=flags, close_fds=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    return False


def disable():
    if SYSTEM == "Darwin":
        _run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"])
        _mac_plist().unlink(missing_ok=True)
    elif SYSTEM == "Linux":
        _run(["systemctl", "--user", "disable", "--now", "delegate.service"])
        _linux_unit().unlink(missing_ok=True)
    elif SYSTEM == "Windows":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Run", 0,
                                winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, "DelegateServer")
        except OSError:
            pass
        pid = _pid()
        if pid:
            _run(["taskkill", "/F", "/PID", str(pid)])


def _pid():
    f = home() / "server" / "pid"
    try:
        return int(f.read_text().strip())
    except (OSError, ValueError):
        return None


def is_enabled():
    if SYSTEM == "Darwin":
        return _mac_plist().exists()
    if SYSTEM == "Linux":
        return _linux_unit().exists()
    if SYSTEM == "Windows":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
                winreg.QueryValueEx(k, "DelegateServer")
            return True
        except OSError:
            return False
    return False
