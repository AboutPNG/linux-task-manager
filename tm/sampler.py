"""System sampler: one background collector feeding every tab with the same snapshot.

`Sampler.sample()` (plain Python, runs on a worker thread) returns a snapshot dict:

snap = {
  "time": float (epoch), "interval": float seconds since previous sample (1.0 on first),
  "uptime": seconds, "boot_time": epoch,
  "static": STATIC (see static_info(); never changes),
  "cpu": {"total": %, "per_core": [%...], "user": %, "system": %, "iowait": %,
          "freq_mhz": current avg MHz, "freq_per_core": [MHz...], "load": (1, 5, 15),
          "ctx_switches_rate": /s, "interrupts_rate": /s, "temp": °C or None},
  "mem": {"total", "used" (= total - available, Windows "In use"), "available", "free", "cached",
          "buffers", "shared", "percent", "committed", "commit_limit", "dirty", "slab",
          "swap_total", "swap_used", "swap_free", "swap_percent", "swap_in_rate", "swap_out_rate"}  (bytes),
  "disks": [ {"name": "nvme0n1", "label": "Disk 0 (C:)"-style "Disk 0 (/, /home)", "index": 0,
              "model", "type": "SSD"/"HDD"/"NVMe SSD"/"USB", "capacity", "used", "free",
              "mounts": ["/", "/home"], "system_disk": bool, "swap": bool,
              "read_rate", "write_rate" (bytes/s), "active": % busy time, "response_ms": avg ms} ],
  "nets": [ {"name": "enp5s0", "kind": "Ethernet"/"Wi-Fi"/"VPN", "up": bool, "speed_mbps": int or 0,
             "sent_rate", "recv_rate" (bytes/s), "sent_total", "recv_total", "ipv4": [..], "ipv6": [..],
             "mac": str} ],
  "gpus": [ {"index", "name", "util": %, "mem_util": %, "mem_used", "mem_total" (bytes), "temp": °C,
             "power_w", "power_limit_w", "fan": % or None, "clock_mhz", "clock_max_mhz",
             "mem_clock_mhz", "enc_util", "dec_util", "driver", "pci_bus"} ],
  "procs": {pid: PROC},
  "counts": {"processes", "threads", "handles" (open file descriptors we can see), "users"},
}

PROC = {
  "pid", "ppid", "name", "exe" (may be ""), "cmdline" (list), "username", "uid", "status"
  ("running"/"sleeping"/"stopped"/"zombie"/"disk-sleep"/"idle"...), "nice", "threads",
  "create_time", "cpu_time" (user+system seconds), "cpu": % of whole machine (0-100, like Windows),
  "mem": private memory bytes (rss - shared, ~Windows "active private working set"),
  "rss", "vms", "shared", "disk_read_rate", "disk_write_rate", "disk_rate" (bytes/s; 0 when unreadable),
  "net_rate" (bytes/s TCP, own processes only), "gpu": % (max over GPUs), "gpu_mem" (bytes),
  "gpu_engine" ("GPU 0 - 3D" / "GPU 0 - Compute" / ""), "fds": int or None,
  "cgroup": str, "unit": "foo.service"/"app-...scope"/None, "service": systemd service name or None
  (e.g. "sshd.service", set for services only, not app scopes),
  "group": "app" | "background" | "system", "app_key": app id for apps (group key, e.g.
  "com.anthropic.Claude"; several cgroups of one app share it) or None,
  "app_name": display name for the app group or None, "app_icon": Icon= value or "",
  "description": human-friendly name, "kernel_thread": bool, "is_self": bool,
  "terminal": tty name or None,
}
"""
import atexit
import ctypes
import glob
import os
import re
import shutil
import socket
import threading
import time

import psutil

from .common import find_desktop_entry, read_desktop_file, run, xdg_data_dirs

NCPU = psutil.cpu_count() or 1
MY_UID = os.getuid()
MY_PID = os.getpid()


def _read(path, default=""):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


# --------------------------------------------------------------------------- static info

def static_info():
    """Facts that do not change while running (CPU model, caches, disk models, OS...)."""
    info = {"hostname": socket.gethostname(), "kernel": os.uname().release}
    osr = {}
    for line in _read("/etc/os-release").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            osr[k] = v.strip('"')
    info["os"] = osr.get("PRETTY_NAME", "Linux")

    model, flags, sockets = "", "", set()
    for line in _read("/proc/cpuinfo").splitlines():
        if line.startswith("model name") and not model:
            model = line.split(":", 1)[1].strip()
        elif line.startswith("flags") and not flags:
            flags = line.split(":", 1)[1]
        elif line.startswith("physical id"):
            sockets.add(line.split(":", 1)[1].strip())
    caches = {}
    seen_shared = set()
    for idx in glob.glob("/sys/devices/system/cpu/cpu*/cache/index*"):
        level = _read(idx + "/level")
        typ = _read(idx + "/type")
        shared = _read(idx + "/shared_cpu_list")
        size = _read(idx + "/size")
        key = (level, typ, shared)
        if not level or key in seen_shared:
            continue
        seen_shared.add(key)
        m = re.match(r"(\d+)([KMG]?)", size)
        if not m:
            continue
        n = int(m.group(1)) * {"": 1, "K": 1024, "M": 2**20, "G": 2**30}[m.group(2)]
        name = f"L{level}"
        caches[name] = caches.get(name, 0) + n
    nominal = _read("/sys/devices/system/cpu/cpu0/acpi_cppc/nominal_freq")  # AMD, MHz
    base = (str(int(nominal) * 1000) if nominal.isdigit() else "") or \
        _read("/sys/devices/system/cpu/cpu0/cpufreq/base_frequency") or \
        _read("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq")
    try:
        freq = psutil.cpu_freq()
        max_mhz = freq.max if freq else 0
    except Exception:  # noqa: BLE001
        max_mhz = 0
    virt = "svm" in flags.split() or "vmx" in flags.split()
    info["cpu"] = {
        "model": model or "CPU", "cores": psutil.cpu_count(logical=False) or NCPU,
        "threads": NCPU, "sockets": max(1, len(sockets)), "caches": caches,
        "base_mhz": (int(base) / 1000) if base.isdigit() else max_mhz, "max_mhz": max_mhz,
        "virtualization": ("Enabled" if os.path.exists("/dev/kvm") else "Capable") if virt else "Not capable",
    }
    info["mem_total"] = psutil.virtual_memory().total
    return info


STATIC = static_info()

# --------------------------------------------------------------------------- cgroups / apps

_DESKTOP_EXEC_INDEX = None


def desktop_exec_index():
    """Map executable path/basename -> desktop entry dict, for app scopes named after a path."""
    global _DESKTOP_EXEC_INDEX
    if _DESKTOP_EXEC_INDEX is not None:
        return _DESKTOP_EXEC_INDEX
    idx = {}
    for d in reversed(xdg_data_dirs()):
        for p in glob.glob(os.path.join(d, "applications", "*.desktop")):
            e = read_desktop_file(p)
            ex = (e.get("Exec") or "").split()
            if not ex or e.get("NoDisplay", "").lower() == "true":
                continue
            prog = ex[0].strip('"')
            if prog == "env":  # Exec=env FOO=1 prog
                rest = [x for x in ex[1:] if "=" not in x]
                prog = rest[0] if rest else prog
            entry = {"name": e.get("Name") or os.path.basename(prog), "icon": e.get("Icon") or "",
                     "path": p, "exec": e.get("Exec", ""), "comment": e.get("Comment", "")}
            idx[prog] = entry
            idx.setdefault(os.path.basename(prog), entry)
    _DESKTOP_EXEC_INDEX = idx
    return idx


def _unescape(s):
    return re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), s)


_APP_CACHE = {}
_APP_CACHE_LIMIT = 512


def app_for_unit(unit):
    """'app-org.kde.dolphin@abc.service' -> {"id", "name", "icon"} (None if not an app unit)."""
    if not unit or not unit.startswith("app-"):
        return None
    base = unit[4:].rsplit(".", 1)[0]          # strip .scope/.service
    base = base.split("@", 1)[0]                # strip @instance
    base = re.sub(r"-\d+$", "", base)           # strip -PID (scopes)
    base = _unescape(base)
    if base.startswith("flatpak-"):
        base = base[8:]
    if base in _APP_CACHE:
        return _APP_CACHE[base]
    candidates = [base]
    if base.endswith("-autostart"):
        candidates.append(base[: -len("-autostart")])
    if "/" in base:  # scope named after a program path, e.g. /opt/zen-browser-bin/zen
        candidates.append(os.path.basename(base))
    entry = None
    for c in candidates:
        entry = find_desktop_entry(c)
        if entry:
            break
    if not entry:
        ix = desktop_exec_index()
        entry = ix.get(base) or ix.get(os.path.basename(base))
    if entry:
        res = {"id": base, "name": entry["name"], "icon": entry["icon"]}
    else:
        nice = os.path.basename(base) or base
        res = {"id": base, "name": nice[:1].upper() + nice[1:], "icon": ""}
    if len(_APP_CACHE) >= _APP_CACHE_LIMIT:
        _APP_CACHE.pop(next(iter(_APP_CACHE)))
    _APP_CACHE[base] = res
    return res


def parse_cgroup(pid):
    """-> (cgroup path, innermost unit name or None)."""
    cg = ""
    try:
        with open(f"/proc/{pid}/cgroup") as f:
            for line in f:
                if line.startswith("0::"):
                    cg = line.strip()[3:]
                    break
    except OSError:
        return "", None
    unit = None
    for part in reversed(cg.split("/")):
        if part.endswith((".service", ".scope")) and not part.startswith("user@"):
            unit = part
            break
    return cg, unit


# --------------------------------------------------------------------------- GPU (NVML + nvidia-smi fallback)

GPU_FIELDS = ["index", "name", "utilization.gpu", "utilization.memory", "memory.used", "memory.total",
              "temperature.gpu", "power.draw", "power.limit", "fan.speed", "clocks.gr", "clocks.max.gr",
              "clocks.mem", "utilization.encoder", "utilization.decoder", "driver_version", "pci.bus_id"]
HAVE_NVIDIA = shutil.which("nvidia-smi") is not None


class _NvmlPciInfo(ctypes.Structure):
    _fields_ = [("busIdLegacy", ctypes.c_char * 16), ("domain", ctypes.c_uint),
                ("bus", ctypes.c_uint), ("device", ctypes.c_uint),
                ("pciDeviceId", ctypes.c_uint), ("pciSubSystemId", ctypes.c_uint),
                ("busId", ctypes.c_char * 32)]


class _NvmlUtil(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class _NvmlMem(ctypes.Structure):
    _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


class _NvmlProcInfo(ctypes.Structure):
    _fields_ = [("pid", ctypes.c_uint), ("usedGpuMemory", ctypes.c_ulonglong),
                ("gpuInstanceId", ctypes.c_uint), ("computeInstanceId", ctypes.c_uint)]


class _NvmlProcUtil(ctypes.Structure):
    _fields_ = [("pid", ctypes.c_uint), ("timeStamp", ctypes.c_ulonglong),
                ("smUtil", ctypes.c_uint), ("memUtil", ctypes.c_uint),
                ("encUtil", ctypes.c_uint), ("decUtil", ctypes.c_uint)]


class _NvmlPoller:
    """In-process NVML poller (~5 ms for dual GPUs, 0 subprocesses). Falls back cleanly if absent."""
    NVML_ERR_INSUFFICIENT_SIZE = 7
    NVML_MEM_NA = (1 << 60)

    def __init__(self):
        self._lock = threading.Lock()
        self._lib = None
        self._failed = False
        self._handles = []
        self._static = []
        self._driver = ""
        self._last_ts = []

    def _init(self):
        if self._lib is not None:
            return True
        if self._failed:
            return False
        try:
            lib = ctypes.CDLL("libnvidia-ml.so.1")
            if lib.nvmlInit_v2() != 0:
                self._failed = True
                return False
            cnt = ctypes.c_uint(0)
            if lib.nvmlDeviceGetCount_v2(ctypes.byref(cnt)) != 0:
                lib.nvmlShutdown()
                self._failed = True
                return False
            drv = ctypes.create_string_buffer(80)
            driver = drv.value.decode(errors="replace") if lib.nvmlSystemGetDriverVersion(drv, 80) == 0 else ""
            handles, static = [], []
            for i in range(cnt.value):
                h = ctypes.c_void_p()
                if lib.nvmlDeviceGetHandleByIndex_v2(i, ctypes.byref(h)) != 0:
                    continue
                nbuf = ctypes.create_string_buffer(96)
                name = nbuf.value.decode(errors="replace") if lib.nvmlDeviceGetName(h, nbuf, 96) == 0 else f"GPU {i}"
                pci = _NvmlPciInfo()
                bus = pci.busId.decode(errors="replace") if lib.nvmlDeviceGetPciInfo_v3(h, ctypes.byref(pci)) == 0 else ""
                maxclk = ctypes.c_uint(0)
                max_mhz = float(maxclk.value) if lib.nvmlDeviceGetMaxClockInfo(h, 0, ctypes.byref(maxclk)) == 0 else None
                pl = ctypes.c_uint(0)
                pl_w = None
                if lib.nvmlDeviceGetEnforcedPowerLimit(h, ctypes.byref(pl)) == 0:
                    pl_w = pl.value / 1000.0
                elif hasattr(lib, "nvmlDeviceGetPowerManagementLimit") and \
                        lib.nvmlDeviceGetPowerManagementLimit(h, ctypes.byref(pl)) == 0:
                    pl_w = pl.value / 1000.0
                handles.append(h)
                static.append({"index": i, "name": name, "driver": driver, "pci_bus": bus,
                               "clock_max_mhz": max_mhz, "power_limit_w": pl_w})
            self._lib = lib
            self._driver = driver
            self._handles = handles
            self._static = static
            self._last_ts = [0] * len(handles)
            atexit.register(self.shutdown)
            return True
        except (OSError, AttributeError):
            self._failed = True
            return False

    def shutdown(self):
        with self._lock:
            lib = self._lib
            self._lib = None
            self._handles = []
            if lib is not None:
                try:
                    lib.nvmlShutdown()
                except Exception:  # noqa: BLE001
                    pass

    def _running_procs(self, fn_name, handle):
        fn = getattr(self._lib, fn_name, None)
        if fn is None:
            return []
        count = ctypes.c_uint(64)
        buf = (_NvmlProcInfo * count.value)()
        rc = fn(handle, ctypes.byref(count), buf)
        if rc == self.NVML_ERR_INSUFFICIENT_SIZE and count.value > 0:
            buf = (_NvmlProcInfo * count.value)()
            rc = fn(handle, ctypes.byref(count), buf)
        if rc != 0:
            return []
        return [(buf[k].pid, buf[k].usedGpuMemory) for k in range(count.value)]

    def _proc_util(self, idx, handle):
        fn = getattr(self._lib, "nvmlDeviceGetProcessUtilization", None)
        if fn is None:
            return {}
        count = ctypes.c_uint(0)
        ts = ctypes.c_ulonglong(self._last_ts[idx])
        rc = fn(handle, None, ctypes.byref(count), ts)
        if rc == self.NVML_ERR_INSUFFICIENT_SIZE and count.value > 0:
            buf = (_NvmlProcUtil * count.value)()
            rc = fn(handle, buf, ctypes.byref(count), ts)
        elif rc != 0:
            return {}
        else:
            return {}
        if rc != 0:
            return {}
        best = {}
        mx_ts = self._last_ts[idx]
        for k in range(count.value):
            p = buf[k]
            if p.timeStamp > mx_ts:
                mx_ts = p.timeStamp
            if p.pid:
                u = float(max(p.smUtil, p.encUtil, p.decUtil))
                if u > best.get(p.pid, -1.0):
                    best[p.pid] = u
        self._last_ts[idx] = mx_ts
        return best

    def sample(self):
        with self._lock:
            if not self._init():
                return None
            lib = self._lib
            gpus = []
            per_pid = {}
            for idx, (h, st) in enumerate(zip(self._handles, self._static)):
                u = _NvmlUtil()
                u_ok = lib.nvmlDeviceGetUtilizationRates(h, ctypes.byref(u)) == 0
                m = _NvmlMem()
                m_ok = lib.nvmlDeviceGetMemoryInfo(h, ctypes.byref(m)) == 0
                temp = ctypes.c_uint(0)
                t_ok = lib.nvmlDeviceGetTemperature(h, 0, ctypes.byref(temp)) == 0
                pw = ctypes.c_uint(0)
                pw_ok = lib.nvmlDeviceGetPowerUsage(h, ctypes.byref(pw)) == 0
                fan = ctypes.c_uint(0)
                fan_ok = lib.nvmlDeviceGetFanSpeed(h, ctypes.byref(fan)) == 0
                clk = ctypes.c_uint(0)
                clk_ok = lib.nvmlDeviceGetClockInfo(h, 0, ctypes.byref(clk)) == 0
                mclk = ctypes.c_uint(0)
                mclk_ok = lib.nvmlDeviceGetClockInfo(h, 2, ctypes.byref(mclk)) == 0
                enc, ep = ctypes.c_uint(0), ctypes.c_uint(0)
                enc_ok = lib.nvmlDeviceGetEncoderUtilization(h, ctypes.byref(enc), ctypes.byref(ep)) == 0
                dec, dp = ctypes.c_uint(0), ctypes.c_uint(0)
                dec_ok = lib.nvmlDeviceGetDecoderUtilization(h, ctypes.byref(dec), ctypes.byref(dp)) == 0
                mem_used = int(m.used) if m_ok else 0
                mem_total = int(m.total) if m_ok else 0
                gpus.append({
                    "index": st["index"], "name": st["name"],
                    "util": float(u.gpu) if u_ok else 0.0,
                    "mem_util": float(u.memory) if u_ok else 0.0,
                    "mem_used": mem_used, "mem_total": mem_total,
                    "temp": float(temp.value) if t_ok else None,
                    "power_w": (pw.value / 1000.0) if pw_ok else None,
                    "power_limit_w": st["power_limit_w"],
                    "fan": float(fan.value) if fan_ok else None,
                    "clock_mhz": float(clk.value) if clk_ok else None,
                    "clock_max_mhz": st["clock_max_mhz"],
                    "mem_clock_mhz": float(mclk.value) if mclk_ok else None,
                    "enc_util": float(enc.value) if enc_ok else 0.0,
                    "dec_util": float(dec.value) if dec_ok else 0.0,
                    "driver": st["driver"], "pci_bus": st["pci_bus"],
                })
                # Per-GPU processes: deduplicate pids appearing in both graphics and compute lists.
                gpu_procs = {}
                for pid, vram in self._running_procs("nvmlDeviceGetGraphicsRunningProcesses_v3", h):
                    if pid:
                        gpu_procs[pid] = [vram if vram < self.NVML_MEM_NA else 0, "3D"]
                for pid, vram in self._running_procs("nvmlDeviceGetComputeRunningProcesses_v3", h):
                    if pid:
                        mem = vram if vram < self.NVML_MEM_NA else 0
                        if pid in gpu_procs:
                            gpu_procs[pid][0] = max(gpu_procs[pid][0], mem)
                        else:
                            gpu_procs[pid] = [mem, "Compute"]
                putils = self._proc_util(idx, h)
                all_pids = set(gpu_procs) | set(putils)
                for pid in all_pids:
                    vram, kind = gpu_procs.get(pid, [0, "3D"])
                    sm = putils.get(pid, 0.0)
                    engine = f"GPU {st['index']} - {kind}"
                    cur = per_pid.setdefault(pid, {"gpu": 0.0, "gpu_mem": 0, "engine": engine})
                    if sm >= cur["gpu"]:
                        cur["gpu"], cur["engine"] = sm, engine
                    cur["gpu_mem"] += int(vram)
            return gpus, per_pid


_NVML = _NvmlPoller()


def _num(s, conv=float):
    try:
        return conv(s)
    except (TypeError, ValueError):
        return None


def gpu_sample():
    """-> (gpus list, per_pid dict pid -> {"gpu": %, "gpu_mem": bytes, "engine": str})."""
    res = _NVML.sample()
    if res is not None:
        return res
    if not HAVE_NVIDIA:
        return [], {}
    r = run(["nvidia-smi", "--query-gpu=" + ",".join(GPU_FIELDS), "--format=csv,noheader,nounits"], timeout=5)
    gpus = []
    if r.returncode == 0:
        for line in r.stdout.strip().splitlines():
            v = [x.strip() for x in line.split(",")]
            if len(v) < len(GPU_FIELDS):
                continue
            d = dict(zip(GPU_FIELDS, v))
            gpus.append({
                "index": _num(d["index"], int) or 0, "name": d["name"],
                "util": _num(d["utilization.gpu"]) or 0.0, "mem_util": _num(d["utilization.memory"]) or 0.0,
                "mem_used": int((_num(d["memory.used"]) or 0) * 2**20),
                "mem_total": int((_num(d["memory.total"]) or 0) * 2**20),
                "temp": _num(d["temperature.gpu"]), "power_w": _num(d["power.draw"]),
                "power_limit_w": _num(d["power.limit"]), "fan": _num(d["fan.speed"]),
                "clock_mhz": _num(d["clocks.gr"]), "clock_max_mhz": _num(d["clocks.max.gr"]),
                "mem_clock_mhz": _num(d["clocks.mem"]), "enc_util": _num(d["utilization.encoder"]) or 0.0,
                "dec_util": _num(d["utilization.decoder"]) or 0.0, "driver": d["driver_version"],
                "pci_bus": d["pci.bus_id"],
            })
    per_pid = {}
    if gpus:
        r = run(["nvidia-smi", "pmon", "-c", "1", "-s", "um"], timeout=5)
        cols = None
        for line in r.stdout.splitlines():
            if line.startswith("#"):
                if cols is None and "pid" in line:
                    cols = line.lstrip("#").split()
                continue
            parts = line.split()
            if not cols or len(parts) < 4:
                continue
            row = dict(zip(cols, parts))
            pid = _num(row.get("pid"), int)
            if not pid:
                continue
            sm = _num(row.get("sm")) or 0.0
            fb = (_num(row.get("fb")) or 0.0) * 2**20
            typ = row.get("type", "")
            engine = f"GPU {row.get('gpu', '0')} - " + ("3D" if "G" in typ else "Compute")
            cur = per_pid.setdefault(pid, {"gpu": 0.0, "gpu_mem": 0, "engine": engine})
            if sm >= cur["gpu"]:
                cur["gpu"], cur["engine"] = sm, engine
            cur["gpu_mem"] += int(fb)
    return gpus, per_pid


# --------------------------------------------------------------------------- per-process network (ss)

_SS_USERS = re.compile(r'\("([^"]*)",pid=(\d+),fd=\d+\)')
_SS_BYTES = re.compile(r"bytes_(?:acked|received):(\d+)")


def tcp_bytes_by_socket():
    """-> {(local, peer, pid): total bytes acked+received} for TCP sockets we can see."""
    if not shutil.which("ss"):
        return {}
    r = run(["ss", "-tinpH"], timeout=5)
    out, key_pids = {}, None
    for line in r.stdout.splitlines():
        if not line.startswith(("\t", " ")):
            parts = line.split()
            pids = [int(p) for _n, p in _SS_USERS.findall(line)]
            key_pids = [(parts[3], parts[4], p) for p in pids] if len(parts) >= 5 and pids else None
        elif key_pids:
            total = sum(int(x) for x in _SS_BYTES.findall(line))
            for k in key_pids:
                out[k] = total
            key_pids = None
    return out


# --------------------------------------------------------------------------- disks / network helpers

def _block_disks():
    disks = []
    for path in sorted(glob.glob("/sys/block/*")):
        name = os.path.basename(path)
        if re.match(r"(loop|ram|zram|dm-|sr|fd|md)", name):
            continue
        size = int(_read(path + "/size", "0") or 0) * 512
        if size <= 0:
            continue
        model = (_read(path + "/device/model") or _read(path + "/device/name") or name).strip()
        rot = _read(path + "/queue/rotational") == "1"
        removable = _read(path + "/removable") == "1"
        usb = "usb" in os.path.realpath(path)
        if name.startswith("nvme"):
            typ = "SSD (NVMe)"
        elif usb or removable:
            typ = "Removable"
        else:
            typ = "HDD" if rot else "SSD"
        parts = [os.path.basename(p) for p in glob.glob(path + f"/{name}*")]
        disks.append({"name": name, "model": model, "type": typ, "capacity": size, "parts": parts})
    return disks


def _part_to_disk_map(disks):
    m = {}
    for d in disks:
        m[d["name"]] = d["name"]
        for p in d["parts"]:
            m[p] = d["name"]
    # device-mapper (LUKS/LVM): /sys/block/dm-X/slaves/<part>
    for dm in glob.glob("/sys/block/dm-*"):
        for sl in glob.glob(dm + "/slaves/*"):
            s = os.path.basename(sl)
            if s in m:
                m[os.path.basename(dm)] = m[s]
                dmname = _read(dm + "/dm/name")
                if dmname:
                    m["mapper/" + dmname] = m[s]
    return m


def _net_kind(name):
    if os.path.isdir(f"/sys/class/net/{name}/wireless") or name.startswith("wl"):
        return "Wi-Fi"
    if re.match(r"(wg|tun|tap|ppp)", name) or "mullvad" in name or "vpn" in name:
        return "VPN"
    return "Ethernet"


def _interesting_nic(name, stats):
    if name == "lo":
        return False
    if os.path.exists(f"/sys/class/net/{name}/device"):
        return True
    return _net_kind(name) == "VPN" and stats is not None and stats.isup


# --------------------------------------------------------------------------- sampler

CRITICAL_UNITS = set()


class Sampler:
    def __init__(self):
        self.procs = {}          # pid -> psutil.Process (kept for cpu_percent deltas)
        self.static_cache = {}   # (pid, create_time) -> static per-process fields
        self.prev_io = {}        # pid -> (read_bytes, write_bytes)
        self.prev_sock = {}
        self.prev_t = None
        self.prev_disk = {}
        self.prev_net = {}
        self.prev_cpu_stats = None
        self.prev_swap = None
        self.disks = _block_disks()
        self.part_map = _part_to_disk_map(self.disks)
        self._slow_t = 0.0
        self._temp_t = 0.0
        self._cached_temp = None
        self._cached_disk_usage = {}
        self._cached_swap_disks = set()
        self._cached_swap_devs = []
        self._cached_addrs = {}
        psutil.cpu_percent(percpu=True)
        psutil.cpu_times_percent()

    # ---- processes
    def _static(self, p, pid, ctime):
        key = (pid, ctime)
        st = self.static_cache.get(key)
        if st is not None:
            return st
        try:
            cmdline = p.cmdline()
        except psutil.Error:
            cmdline = []
        try:
            exe = p.exe()
        except psutil.Error:
            exe = ""
        try:
            username = p.username()
        except (psutil.Error, KeyError):
            username = "?"
        try:
            uid = p.uids().real
        except psutil.Error:
            uid = -1
        try:
            terminal = p.terminal()
        except psutil.Error:
            terminal = None
        cg, unit = parse_cgroup(pid)
        st = {"cmdline": cmdline, "exe": exe, "username": username, "uid": uid, "cgroup": cg,
              "unit": unit, "terminal": terminal}
        self.static_cache[key] = st
        return st

    def _collect_procs(self, dt, gpu_pids, net_by_pid):
        out, seen = {}, set()
        threads = handles = 0
        for pid in psutil.pids():
            p = self.procs.get(pid)
            if p is None:
                try:
                    p = psutil.Process(pid)
                except psutil.Error:
                    continue
                self.procs[pid] = p
            try:
                with p.oneshot():
                    ctime = p.create_time()
                    name = p.name()
                    ppid = p.ppid()
                    status = p.status()
                    nice = p.nice()
                    nthreads = p.num_threads()
                    ct = p.cpu_times()
                    mi = p.memory_info()
                    cpu = p.cpu_percent(None) / NCPU
            except psutil.NoSuchProcess:
                self.procs.pop(pid, None)
                continue
            except psutil.Error:
                continue
            if p.create_time() != ctime:  # pid reused
                self.procs.pop(pid, None)
                continue
            seen.add(pid)
            st = self._static(p, pid, ctime)
            rr = wr = 0.0
            try:
                io = p.io_counters()
                prev = self.prev_io.get(pid)
                if prev and dt > 0:
                    rr = max(0, io.read_bytes - prev[0]) / dt
                    wr = max(0, io.write_bytes - prev[1]) / dt
                self.prev_io[pid] = (io.read_bytes, io.write_bytes)
            except psutil.Error:
                pass
            fds = None
            if st["uid"] == MY_UID:
                try:
                    fds = p.num_fds()
                    handles += fds
                except psutil.Error:
                    pass
            threads += nthreads
            kernel = pid == 2 or ppid == 2
            g = gpu_pids.get(pid, {})
            shared = getattr(mi, "shared", 0)
            out[pid] = {
                "pid": pid, "ppid": ppid, "name": name, "exe": st["exe"], "cmdline": st["cmdline"],
                "username": st["username"], "uid": st["uid"], "status": status, "nice": nice,
                "threads": nthreads, "create_time": ctime, "cpu_time": ct.user + ct.system,
                "cpu": cpu, "mem": max(0, mi.rss - shared), "rss": mi.rss, "vms": mi.vms, "shared": shared,
                "disk_read_rate": rr, "disk_write_rate": wr, "disk_rate": rr + wr,
                "net_rate": net_by_pid.get(pid, 0.0), "gpu": g.get("gpu", 0.0),
                "gpu_mem": g.get("gpu_mem", 0), "gpu_engine": g.get("engine", ""), "fds": fds,
                "cgroup": st["cgroup"], "unit": st["unit"], "kernel_thread": kernel,
                "is_self": pid == MY_PID, "terminal": st["terminal"],
            }
        for pid in list(self.procs):
            if pid not in seen:
                self.procs.pop(pid, None)
                self.prev_io.pop(pid, None)
        if len(self.static_cache) > 4 * max(64, len(out)):
            live = {(pid, d["create_time"]) for pid, d in out.items()}
            self.static_cache = {k: v for k, v in self.static_cache.items() if k in live}
        self._classify(out)
        return out, threads, handles

    @staticmethod
    def _classify(procs):
        for d in procs.values():
            unit, cg = d["unit"], d["cgroup"]
            d["service"] = None
            d["app_key"] = d["app_name"] = None
            d["app_icon"] = ""
            app = app_for_unit(unit) if unit and "/app.slice/" in cg else None
            if d["kernel_thread"] or d["uid"] != MY_UID:
                d["group"] = "system"
            elif app:
                d["group"] = "app"
                d["app_key"] = app["id"]
                d["app_name"] = app["name"]
                d["app_icon"] = app["icon"]
            else:
                d["group"] = "background"
            if unit and unit.endswith(".service") and not unit.startswith("app-"):
                d["service"] = unit
            d["description"] = d["name"]

    # ---- whole sample
    def sample(self):
        now = time.time()
        dt = (now - self.prev_t) if self.prev_t else 1.0
        dt = max(dt, 0.05)
        first = self.prev_t is None
        self.prev_t = now

        gpus, gpu_pids = gpu_sample()

        sock = tcp_bytes_by_socket()
        net_by_pid = {}
        for k, total in sock.items():
            prev = self.prev_sock.get(k)
            if prev is not None and total >= prev:
                net_by_pid[k[2]] = net_by_pid.get(k[2], 0.0) + (total - prev) / dt
        self.prev_sock = sock

        procs, threads, handles = self._collect_procs(dt, gpu_pids, net_by_pid)
        if first:  # cpu_percent of brand-new Process objects is 0 the first time
            for d in procs.values():
                d["cpu"] = 0.0

        # cpu
        per_core = psutil.cpu_percent(percpu=True)
        ctp = psutil.cpu_times_percent()
        try:
            freqs = psutil.cpu_freq(percpu=True) or []
        except Exception:  # noqa: BLE001
            freqs = []
        cs = psutil.cpu_stats()
        ctx_rate = intr_rate = 0.0
        if self.prev_cpu_stats:
            ctx_rate = max(0, cs.ctx_switches - self.prev_cpu_stats.ctx_switches) / dt
            intr_rate = max(0, cs.interrupts - self.prev_cpu_stats.interrupts) / dt
        self.prev_cpu_stats = cs
        temp = self._cached_temp
        if now - self._temp_t >= 2.0:
            self._temp_t = now
            temp = None
            try:
                temps = psutil.sensors_temperatures()
                for chip in ("k10temp", "coretemp", "zenpower", "cpu_thermal", "acpitz"):
                    for t in temps.get(chip, []):
                        if t.label in ("Tctl", "Tdie", "Package id 0", "") or chip == "cpu_thermal":
                            temp = t.current
                            break
                    if temp is not None:
                        break
            except Exception:  # noqa: BLE001
                pass
            self._cached_temp = temp
        cpu = {
            "total": sum(per_core) / len(per_core) if per_core else 0.0, "per_core": per_core,
            "user": ctp.user + getattr(ctp, "nice", 0), "system": ctp.system + getattr(ctp, "irq", 0)
            + getattr(ctp, "softirq", 0), "iowait": getattr(ctp, "iowait", 0.0),
            "freq_mhz": (sum(f.current for f in freqs) / len(freqs)) if freqs else 0.0,
            "freq_per_core": [f.current for f in freqs], "load": os.getloadavg(),
            "ctx_switches_rate": ctx_rate, "interrupts_rate": intr_rate, "temp": temp,
        }

        # memory
        vm, sw = psutil.virtual_memory(), psutil.swap_memory()
        meminfo = {}
        for line in _read("/proc/meminfo").splitlines():
            k, _, v = line.partition(":")
            parts = v.split()
            if parts:
                meminfo[k] = int(parts[0]) * (1024 if len(parts) > 1 else 1)
        sin = sout = 0.0
        if self.prev_swap:
            sin = max(0, sw.sin - self.prev_swap.sin) / dt
            sout = max(0, sw.sout - self.prev_swap.sout) / dt
        self.prev_swap = sw
        mem = {
            "total": vm.total, "used": vm.total - vm.available, "available": vm.available,
            "free": vm.free, "cached": getattr(vm, "cached", 0), "buffers": getattr(vm, "buffers", 0),
            "shared": getattr(vm, "shared", 0), "percent": 100.0 * (vm.total - vm.available) / vm.total,
            "committed": meminfo.get("Committed_AS", 0), "commit_limit": meminfo.get("CommitLimit", 0),
            "dirty": meminfo.get("Dirty", 0), "slab": meminfo.get("Slab", 0),
            "swap_total": sw.total, "swap_used": sw.used, "swap_free": sw.free, "swap_percent": sw.percent,
            "swap_in_rate": sin, "swap_out_rate": sout,
        }

        if now - self._slow_t >= 5.0:
            self._slow_t = now
            self._refresh_slow()
        disks = self._disks(dt)
        nets = self._nets(dt)
        mem["swap_devices"] = list(self._cached_swap_devs)
        boot = psutil.boot_time()
        try:
            nusers = len({u.name for u in psutil.users()})
        except Exception:  # noqa: BLE001
            nusers = 1
        return {
            "time": now, "interval": dt, "uptime": now - boot, "boot_time": boot, "static": STATIC,
            "cpu": cpu, "mem": mem, "disks": disks, "nets": nets, "gpus": gpus, "procs": procs,
            "counts": {"processes": len(procs), "threads": threads, "handles": handles, "users": nusers},
        }

    def _refresh_slow(self):
        """Refresh slow-changing metadata (block devices, mount usage, swap devices, IP addrs)."""
        self.disks = _block_disks()
        self.part_map = _part_to_disk_map(self.disks)
        usage, seen_dev = {}, set()
        try:
            parts = psutil.disk_partitions(all=False)
        except Exception:  # noqa: BLE001
            parts = []
        for pt in parts:
            dev = pt.device.replace("/dev/", "")
            disk = self.part_map.get(dev)
            if not disk:
                continue
            u = usage.setdefault(disk, {"mounts": [], "used": 0, "free": 0})
            if pt.mountpoint not in u["mounts"]:
                u["mounts"].append(pt.mountpoint)
            if dev in seen_dev:  # btrfs subvolumes: count each device once
                continue
            seen_dev.add(dev)
            try:
                du = psutil.disk_usage(pt.mountpoint)
                u["used"] += du.used
                u["free"] += du.free
            except OSError:
                pass
        self._cached_disk_usage = usage
        swap_disks, swap_devs = set(), []
        for line in _read("/proc/swaps").splitlines()[1:]:
            parts_sw = line.split()
            if not parts_sw:
                continue
            raw = parts_sw[0]
            swap_devs.append(os.path.basename(raw) if raw.startswith("/dev/") else raw)
            dev = raw.replace("/dev/", "")
            if dev in self.part_map:
                swap_disks.add(self.part_map[dev])
        self._cached_swap_disks = swap_disks
        self._cached_swap_devs = swap_devs
        try:
            self._cached_addrs = psutil.net_if_addrs()
        except Exception:  # noqa: BLE001
            self._cached_addrs = {}

    def _disks(self, dt):
        try:
            io = psutil.disk_io_counters(perdisk=True) or {}
        except Exception:  # noqa: BLE001
            io = {}
        usage = self._cached_disk_usage
        swap_disks = self._cached_swap_disks
        out = []
        live_names = set()
        for i, d in enumerate(self.disks):
            live_names.add(d["name"])
            c = io.get(d["name"])
            prev = self.prev_disk.get(d["name"])
            rr = wr = active = resp = 0.0
            if c and prev:
                rr = max(0, c.read_bytes - prev.read_bytes) / dt
                wr = max(0, c.write_bytes - prev.write_bytes) / dt
                busy = getattr(c, "busy_time", 0) - getattr(prev, "busy_time", 0)
                active = max(0.0, min(100.0, busy / (dt * 1000) * 100))
                ops = (c.read_count - prev.read_count) + (c.write_count - prev.write_count)
                tm = (c.read_time - prev.read_time) + (c.write_time - prev.write_time)
                resp = tm / ops if ops > 0 else 0.0
            if c:
                self.prev_disk[d["name"]] = c
            u = usage.get(d["name"], {"mounts": [], "used": 0, "free": 0})
            mounts = sorted(u["mounts"], key=lambda m: (m != "/", len(m)))
            shown = ", ".join(mounts[:3]) + ("…" if len(mounts) > 3 else "")
            out.append({
                "name": d["name"], "index": i, "label": f"Disk {i} ({shown})" if shown else f"Disk {i}",
                "model": d["model"], "type": d["type"], "capacity": d["capacity"], "used": u["used"],
                "free": u["free"], "mounts": mounts, "system_disk": "/" in mounts,
                "swap": d["name"] in swap_disks, "read_rate": rr, "write_rate": wr,
                "active": active, "response_ms": resp,
            })
        for stale in [k for k in self.prev_disk if k not in live_names]:
            self.prev_disk.pop(stale, None)
        return out

    def _nets(self, dt):
        try:
            io = psutil.net_io_counters(pernic=True)
            stats = psutil.net_if_stats()
        except Exception:  # noqa: BLE001
            return []
        addrs = self._cached_addrs
        out = []
        live_names = set()
        for name in sorted(io):
            st = stats.get(name)
            if not _interesting_nic(name, st):
                continue
            live_names.add(name)
            c, prev = io[name], self.prev_net.get(name)
            sr = rr = 0.0
            if prev:
                sr = max(0, c.bytes_sent - prev.bytes_sent) / dt
                rr = max(0, c.bytes_recv - prev.bytes_recv) / dt
            self.prev_net[name] = c
            v4, v6, mac = [], [], ""
            for a in addrs.get(name, []):
                if a.family == socket.AF_INET:
                    v4.append(a.address)
                elif a.family == socket.AF_INET6:
                    v6.append(a.address.split("%")[0])
                elif a.family == psutil.AF_LINK:
                    mac = a.address
            out.append({
                "name": name, "kind": _net_kind(name), "up": bool(st and st.isup),
                "speed_mbps": (st.speed if st else 0) or 0, "sent_rate": sr, "recv_rate": rr,
                "sent_total": c.bytes_sent, "recv_total": c.bytes_recv, "ipv4": v4, "ipv6": v6, "mac": mac,
            })
        for stale in [k for k in self.prev_net if k not in live_names]:
            self.prev_net.pop(stale, None)
        return out


# --------------------------------------------------------------------------- Qt controller

try:
    from PySide6.QtCore import QObject, QTimer, Signal

    from .common import run_task

    class SamplerController(QObject):
        """Owns the Sampler; emits snapshot(dict) on the GUI thread every interval.

        Tabs connect to `snapshot`. `last` holds the latest snapshot (None until the first one).
        """
        snapshot = Signal(object)

        def __init__(self, interval_ms=1000, parent=None):
            super().__init__(parent)
            self.sampler = Sampler()
            self.last = None
            self.busy = False
            self._stopped = False
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.refresh_now)
            self.set_interval(interval_ms)

        def stop(self):
            self._stopped = True
            self.timer.stop()

        def set_interval(self, ms):
            self.interval_ms = ms
            if ms and ms > 0 and not self._stopped:
                self.timer.start(ms)
            else:
                self.timer.stop()  # paused

        def refresh_now(self):
            if self.busy or self._stopped:
                return
            self.busy = True
            run_task(self.sampler.sample, done=self._done, failed=self._failed)

        def _done(self, snap):
            self.busy = False
            if self._stopped:
                return
            self.last = snap
            self.snapshot.emit(snap)

        def _failed(self, msg):
            self.busy = False
            if not self._stopped:
                print("sampler failed:", msg)
except ImportError:  # pragma: no cover - allows `python -c 'import tm.sampler'` without Qt
    pass


_desktop_exec_index = desktop_exec_index  # old private name
