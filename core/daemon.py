import os
import sys
import subprocess
import time
import urllib.request
from pathlib import Path

from .config import load_config, PID_FILE_PATH, PLUGIN_DIR


def is_server_running(host: str = "127.0.0.1", port: int = 3850, timeout: float = 1.0) -> bool:
    url = f"http://{host}:{port}/api/status"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "ObsidianMindPalaceCheck"})
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return response.status == 200
    except Exception:
        return False


def get_current_process_memory_mb() -> float:
    try:
        import psutil
        process = psutil.Process(os.getpid())
        return round(process.memory_info().rss / (1024 * 1024), 2)
    except Exception:
        pass

    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
            handle = ctypes.windll.kernel32.GetCurrentProcess()
            if ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                return round(counters.WorkingSetSize / (1024 * 1024), 2)
        except Exception:
            pass
    else:
        status_file = Path("/proc/self/status")
        if status_file.is_file():
            try:
                for line in status_file.read_text(encoding="utf-8", errors="replace").splitlines():
                    if line.startswith("VmRSS:"):
                        kb = float(line.split()[1])
                        return round(kb / 1024.0, 2)
            except Exception:
                pass
        try:
            import resource
            ru = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            # macOS reports ru_maxrss in bytes; Linux reports kilobytes
            divisor = (1024.0 * 1024.0) if sys.platform == "darwin" else 1024.0
            return round(ru / divisor, 2)
        except Exception:
            pass

    return 18.0


def ensure_server_running() -> bool:
    config = load_config()
    host = config.get("web_host", "127.0.0.1")
    port = config.get("web_port", 3850)

    if is_server_running(host, port):
        return True

    server_script = str(PLUGIN_DIR / "web" / "server.py")
    popen_kwargs = dict(
        cwd=str(PLUGIN_DIR),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if sys.platform == "win32":
        DETACHED_PROCESS = 0x00000008
        CREATE_NO_WINDOW = 0x08000000
        popen_kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NO_WINDOW
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen([sys.executable, server_script], **popen_kwargs)

    try:
        with open(PID_FILE_PATH, "w", encoding="utf-8") as f:
            f.write(str(proc.pid))
    except Exception:
        pass

    for _ in range(15):
        time.sleep(0.2)
        if is_server_running(host, port):
            return True
    return False
