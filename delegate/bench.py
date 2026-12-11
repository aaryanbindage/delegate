"""Machine specs + a quick CPU benchmark, used to pick the most powerful machine."""
import hashlib
import os
import platform
import shutil
import socket
import subprocess
import time


def _run(cmd, timeout=3):
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return out.stdout.strip() if out.returncode == 0 else ""
    except Exception:
        return ""


def cpu_name():
    system = platform.system()
    if system == "Darwin":
        return _run(["sysctl", "-n", "machdep.cpu.brand_string"]) or platform.processor()
    if system == "Linux":
        try:
            with open("/proc/cpuinfo") as f:
                for line in f:
                    if line.lower().startswith("model name"):
                        return line.split(":", 1)[1].strip()
        except OSError:
            pass
    return platform.processor() or platform.machine()


def ram_gb():
    system = platform.system()
    try:
        if system == "Darwin":
            return round(int(_run(["sysctl", "-n", "hw.memsize"])) / 1024**3, 1)
        if system == "Linux":
            with open("/proc/meminfo") as f:
                for line in f:
                    if line.startswith("MemTotal"):
                        return round(int(line.split()[1]) / 1024**2, 1)
        if system == "Windows":
            import ctypes

            class MEMSTAT(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]
            st = MEMSTAT()
            st.dwLength = ctypes.sizeof(MEMSTAT)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
            return round(st.ullTotalPhys / 1024**3, 1)
    except Exception:
        pass
    return None


def gpus():
    if shutil.which("nvidia-smi"):
        out = _run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"])
        if out:
            return [l.strip() for l in out.splitlines()]
    if platform.system() == "Darwin" and platform.machine() == "arm64":
        return [f"{cpu_name()} (integrated, unified memory)"]
    return []


_BLOCK = b"\x5a" * (1024 * 1024)  # >2 KiB so hashlib releases the GIL and threads scale across cores


def _spin(seconds, out, idx):
    end = time.perf_counter() + seconds
    h = hashlib.sha256()
    n = 0
    while time.perf_counter() < end:
        for _ in range(2):
            h.update(_BLOCK)
        n += 2
    out[idx] = n


def _measure(threads, seconds):
    import threading
    out = [0] * threads
    ts = [threading.Thread(target=_spin, args=(seconds, out, i)) for i in range(threads)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    return sum(out) * len(_BLOCK) / seconds / 1e6  # MB/s hashed


def score(seconds=1.5):
    """(single_core, multi_core) SHA-256 throughput in MB/s. Threads only: safe inside packaged apps."""
    single = _measure(1, seconds)
    multi = _measure(os.cpu_count() or 1, seconds)
    return round(single), round(multi)


def report(quick=False):
    single, multi = score(0.5 if quick else 1.5)
    return {
        "name": socket.gethostname().split(".")[0],
        "os": f"{platform.system()} {platform.release()}",
        "arch": platform.machine(),
        "cpu": cpu_name(),
        "cores": os.cpu_count(),
        "ram_gb": ram_gb(),
        "gpus": gpus(),
        "single_score": single,
        "multi_score": multi,
        "measured_at": time.time(),
    }
