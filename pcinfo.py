#!/usr/bin/env python3
"""
pcinfo - collect detailed hardware and software information about this PC.

Works on Windows, Linux and macOS. Uses only the Python standard library,
plus `psutil` if installed (recommended: pip install psutil) for richer
CPU / memory / disk / network / sensor data.

Usage:
    python pcinfo.py                 # print report to the terminal
    python pcinfo.py --html report.html
    python pcinfo.py --json report.json
    python pcinfo.py --no-software   # skip the (slow) installed-software scan
    python pcinfo.py --section cpu --section gpu

Some details (RAM module info, motherboard serials on Linux) need
administrator / root rights. The tool still runs without them.
"""

import argparse
import datetime as dt
import getpass
import html
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
import uuid

import sysconfig
import webbrowser


def _bundled_lib_dir():
    """Folder in ./lib holding a prebuilt psutil for this OS / CPU, if any."""
    plat, mach = sysconfig.get_platform().lower(), platform.machine().lower()
    if plat.startswith("win"):
        tag = "win32" if plat == "win32" else plat  # win-amd64 / win-arm64 / win32
    elif plat.startswith("macosx"):
        tag = "mac-arm64" if mach == "arm64" else "mac-x86_64"
    elif plat.startswith("linux"):
        tag = "linux-aarch64" if mach in ("aarch64", "arm64") else "linux-" + mach
    else:
        return None
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib", tag)
    return path if os.path.isdir(path) else None


try:
    import psutil  # optional; use installed copy first
except ImportError:
    _lib = _bundled_lib_dir()
    if _lib:
        sys.path.insert(0, _lib)
    try:
        import psutil
    except Exception:
        psutil = None

OS = platform.system()  # 'Windows', 'Linux', 'Darwin'
IS_WIN, IS_LINUX, IS_MAC = OS == "Windows", OS == "Linux", OS == "Darwin"


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def run(cmd, timeout=30):
    """Run a command, return stdout text ('' on any failure)."""
    try:
        kw = {}
        if IS_WIN:
            kw["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                             errors="replace", shell=isinstance(cmd, str), **kw)
        return out.stdout.strip()
    except Exception:
        return ""


def have(prog):
    return shutil.which(prog) is not None


def read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except Exception:
        return ""


def as_list(x):
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


_PS_DATE = re.compile(r"^/Date\((-?\d+)(?:[+-]\d{4})?\)/$")


def fix_dates(obj):
    """PowerShell 5 writes dates as /Date(1700000000000)/ - turn them into readable dates."""
    if isinstance(obj, dict):
        return {k: fix_dates(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [fix_dates(v) for v in obj]
    if isinstance(obj, str):
        m = _PS_DATE.match(obj.strip())
        if m:
            try:
                d = dt.datetime.fromtimestamp(int(m.group(1)) / 1000)
                return d.strftime("%Y-%m-%d") if d.time() == dt.time(0) else d.strftime("%Y-%m-%d %H:%M:%S")
            except (OverflowError, OSError, ValueError):
                return obj
    return obj


def ymd(s):
    """'20240115' -> '2024-01-15' (registry install dates)."""
    s = str(s or "").strip()
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if re.fullmatch(r"(19|20)\d{6}", s) else (s or None)


def parse_date(s):
    """Best-effort parse of the date strings this tool produces / reads."""
    if not s:
        return None
    s = str(s).strip()
    m = _PS_DATE.match(s)
    if m:
        try:
            return dt.datetime.fromtimestamp(int(m.group(1)) / 1000)
        except (OverflowError, OSError, ValueError):
            return None
    tries = [(s, "%Y-%m-%d %H:%M:%S"), (s[:10], "%Y-%m-%d"), (s[:10], "%m/%d/%Y"), (s[:8], "%Y%m%d")]
    for text, fmt in tries:
        try:
            return dt.datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def ps(script, timeout=60):
    """Run PowerShell and parse JSON output (Windows only)."""
    exe = "powershell" if have("powershell") else "pwsh"
    out = run([exe, "-NoProfile", "-NonInteractive", "-Command",
               script + " | ConvertTo-Json -Depth 4 -Compress"], timeout)
    try:
        return as_list(fix_dates(json.loads(out))) if out else []
    except json.JSONDecodeError:
        return []


def reg_get(path, name, hive=None):
    """Read one registry value (64-bit view, even from 32-bit Python). Windows only."""
    import winreg
    hive = winreg.HKEY_LOCAL_MACHINE if hive is None else hive
    try:
        with winreg.OpenKey(hive, path, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return None


LICENSE_STATUS = {0: "Unlicensed", 1: "Licensed (activated)", 2: "Initial grace period",
                  3: "Additional grace period", 4: "Non-genuine grace period",
                  5: "Notification mode (not activated)", 6: "Extended grace period"}
WINDOWS_APP_ID = "55c92734-d682-4d71-983e-d6ec3f16059f"
OFFICE_APP_IDS = ("0ff1ce15-a989-479d-af46-f275c6370663", "59a52881-a989-479d-af46-f275c6370663")
_CACHE = {}


def spp_products():
    """All licensed products known to Windows' licensing service (Windows, Office ...)."""
    if "spp" not in _CACHE:
        fields = "Name,Description,ApplicationID,PartialProductKey,LicenseStatus,ProductKeyChannel,GracePeriodRemaining"
        rows = ps("Get-CimInstance SoftwareLicensingProduct -Filter \"PartialProductKey IS NOT NULL\" "
                  f"| Select-Object {fields}", 180)
        rows += ps("Get-CimInstance OfficeSoftwareProtectionProduct -Filter \"PartialProductKey IS NOT NULL\" "
                   "-ErrorAction SilentlyContinue | Select-Object Name,Description,ApplicationID,"
                   "PartialProductKey,LicenseStatus", 120)
        _CACHE["spp"] = rows
    return _CACHE["spp"]


def oa3_info():
    """OEM product key stored in the BIOS/UEFI firmware by the PC maker."""
    if "oa3" not in _CACHE:
        r = ps("Get-CimInstance SoftwareLicensingService | Select-Object OA3xOriginalProductKey,"
               "OA3xOriginalProductKeyDescription,KeyManagementServiceMachine,Version")
        _CACHE["oa3"] = r[0] if r else {}
    return _CACHE["oa3"]


def decode_product_key(data, offset=52):
    """Decode a Microsoft DigitalProductId blob into the 25-character product key."""
    if not isinstance(data, (bytes, bytearray)) or len(data) < offset + 15:
        return None
    chars = "BCDFGHJKMPQRTVWXY2346789"
    key = list(data[offset:offset + 15])
    is_new = (key[14] >> 3) & 1          # Windows 8+ format (contains an 'N')
    key[14] &= 0xF7
    out, last = "", 0
    for _ in range(25):
        cur = 0
        for j in range(14, -1, -1):
            cur = cur * 256 + key[j]
            key[j], cur = cur // 24, cur % 24
        out = chars[cur] + out
        last = cur
    if is_new:
        out = out[1:last + 1] + "N" + out[last + 1:]
    return "-".join(out[i:i + 5] for i in range(0, 25, 5))


def cim(cls, props):
    return ps(f"Get-CimInstance {cls} | Select-Object {','.join(props)}")


def gb(n):
    if n in (None, ""):
        return None
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if abs(n) < 1024 or unit == "PB":
            return f"{n:.2f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024


def clean(d):
    """Drop empty values from dicts/lists recursively."""
    if isinstance(d, dict):
        return {k: clean(v) for k, v in d.items()
                if v not in (None, "", [], {}) and clean(v) not in (None, "", [], {})}
    if isinstance(d, list):
        return [clean(v) for v in d if v not in (None, "", [], {})]
    if isinstance(d, str):
        return d.strip()
    return d


def safe(fn):
    """Decorator: a collector that crashes returns its error instead."""
    def wrap(*a, **kw):
        try:
            return fn(*a, **kw)
        except Exception as e:  # noqa: BLE001
            return {"error": f"{type(e).__name__}: {e}"}
    wrap.__name__ = fn.__name__
    return wrap


def is_admin():
    try:
        if IS_WIN:
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        return os.geteuid() == 0
    except Exception:
        return False


def mac_profiler(datatype):
    out = run(["system_profiler", datatype, "-json"], 60)
    try:
        return json.loads(out).get(datatype, [])
    except Exception:
        return []


# Status markers - the emoji make the status show as red / orange / green in the
# HTML report and are visible in the terminal and JSON too.
BAD_MARK, WARN_MARK, OK_MARK = "🔴", "🟠", "🟢"


def BAD(text=""):
    return f"{BAD_MARK} {text}".strip()


def WARN(text=""):
    return f"{WARN_MARK} {text}".strip()


def OK(text=""):
    return f"{OK_MARK} {text}".strip()


def status_of(text):
    """Return 'bad' / 'warn' / 'ok' / None for a value, from its status marker."""
    s = str(text)
    if BAD_MARK in s:
        return "bad"
    if WARN_MARK in s:
        return "warn"
    if OK_MARK in s:
        return "ok"
    return None


# --------------------------------------------------------------------------- #
# collectors
# --------------------------------------------------------------------------- #
@safe
def system_info():
    u = platform.uname()
    info = {
        "Hostname": socket.gethostname(),
        "Current user": getpass.getuser(),
        "Administrator / root": is_admin(),
        "OS": f"{u.system} {u.release}",
        "OS version": u.version,
        "Architecture": u.machine,
        "Python": f"{platform.python_version()} ({sys.executable})",
        "Timezone": time.tzname[time.daylight] if time.daylight else time.tzname[0],
        "Report time": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    if IS_WIN:
        osi = cim("Win32_OperatingSystem", ["Caption", "Version", "BuildNumber",
                  "OSArchitecture", "InstallDate", "LastBootUpTime", "RegisteredUser",
                  "SerialNumber", "WindowsDirectory", "Locale"])
        if osi:
            o = osi[0]
            info.update({"OS": o.get("Caption"), "OS version": o.get("Version"),
                         "Build": o.get("BuildNumber"), "OS architecture": o.get("OSArchitecture"),
                         "Install date": o.get("InstallDate"), "Registered user": o.get("RegisteredUser"),
                         "Product ID": o.get("SerialNumber"), "Windows dir": o.get("WindowsDirectory")})
        cs = cim("Win32_ComputerSystem", ["Manufacturer", "Model", "SystemType", "Domain",
                 "PartOfDomain", "Workgroup"])
        if cs:
            c = cs[0]
            info.update({"Manufacturer": c.get("Manufacturer"), "Model": c.get("Model"),
                         "Domain/Workgroup": c.get("Domain") if c.get("PartOfDomain") else c.get("Workgroup")})
        prod = ps("Get-CimInstance Win32_ComputerSystemProduct | Select-Object UUID,IdentifyingNumber")
        if prod:
            info["System UUID"] = prod[0].get("UUID")
            info["Serial number"] = prod[0].get("IdentifyingNumber")
        win = [p for p in spp_products() if str(p.get("ApplicationID", "")).lower() == WINDOWS_APP_ID]
        if win:
            info["Windows activation"] = LICENSE_STATUS.get(win[0].get("LicenseStatus"), "Unknown")
    elif IS_LINUX:
        osr = {}
        for line in read("/etc/os-release").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                osr[k] = v.strip('"')
        info["Distribution"] = osr.get("PRETTY_NAME")
        info["Kernel"] = u.release
        dmi = "/sys/class/dmi/id/"
        info["Manufacturer"] = read(dmi + "sys_vendor")
        info["Model"] = read(dmi + "product_name")
        info["Product version"] = read(dmi + "product_version")
        info["Serial number"] = read(dmi + "product_serial")  # root only
        info["System UUID"] = read(dmi + "product_uuid")      # root only
        info["Chassis"] = read(dmi + "chassis_type")
        info["Virtualization"] = run(["systemd-detect-virt"]) if have("systemd-detect-virt") else ""
        info["Desktop"] = os.environ.get("XDG_CURRENT_DESKTOP")
        info["Shell"] = os.environ.get("SHELL")
    elif IS_MAC:
        info["macOS"] = f"{platform.mac_ver()[0]} (build {run(['sw_vers', '-buildVersion'])})"
        hw = mac_profiler("SPHardwareDataType")
        if hw:
            h = hw[0]
            info.update({"Model": h.get("machine_name"), "Model identifier": h.get("machine_model"),
                         "Serial number": h.get("serial_number"),
                         "Hardware UUID": h.get("platform_UUID")})
    if psutil:
        boot = psutil.boot_time()
        info["Boot time"] = dt.datetime.fromtimestamp(boot).strftime("%Y-%m-%d %H:%M:%S")
        up = int(time.time() - boot)
        info["Uptime"] = f"{up // 86400}d {up % 86400 // 3600}h {up % 3600 // 60}m"
        info["Logged-in users"] = sorted({x.name for x in psutil.users()})
    return info


@safe
def cpu_info():
    info = {"Name": platform.processor(), "Architecture": platform.machine()}
    if IS_WIN:
        for c in cim("Win32_Processor", ["Name", "Manufacturer", "NumberOfCores",
                     "NumberOfLogicalProcessors", "MaxClockSpeed", "CurrentClockSpeed",
                     "L2CacheSize", "L3CacheSize", "SocketDesignation", "ProcessorId",
                     "VirtualizationFirmwareEnabled", "Description"]):
            info.update({"Name": c.get("Name"), "Vendor": c.get("Manufacturer"),
                         "Socket": c.get("SocketDesignation"), "Description": c.get("Description"),
                         "Max clock": f"{c.get('MaxClockSpeed')} MHz",
                         "L2 cache": gb((c.get("L2CacheSize") or 0) * 1024),
                         "L3 cache": gb((c.get("L3CacheSize") or 0) * 1024),
                         "Processor ID": c.get("ProcessorId"),
                         "Virtualization enabled in firmware": c.get("VirtualizationFirmwareEnabled")})
    elif IS_LINUX:
        cpuinfo = read("/proc/cpuinfo")
        def field(name):
            m = re.search(rf"^{name}\s*:\s*(.+)$", cpuinfo, re.M)
            return m.group(1) if m else None
        info["Name"] = field("model name") or field("Hardware") or info["Name"]
        info["Vendor"] = field("vendor_id")
        info["Microcode"] = field("microcode")
        flags = (field("flags") or field("Features") or "").split()
        info["Virtualization"] = "VT-x" if "vmx" in flags else "AMD-V" if "svm" in flags else None
        info["Instruction sets"] = " ".join(f for f in flags if f in (
            "sse", "sse2", "ssse3", "sse4_1", "sse4_2", "avx", "avx2", "avx512f", "aes",
            "sha_ni", "fma", "neon", "asimd"))
        if have("lscpu"):
            lscpu = dict(l.split(":", 1) for l in run(["lscpu"]).splitlines() if ":" in l)
            for k in ("Socket(s)", "Thread(s) per core", "L1d cache", "L1i cache", "L2 cache",
                      "L3 cache", "CPU max MHz", "CPU min MHz", "NUMA node(s)"):
                if k in lscpu:
                    info[k] = lscpu[k].strip()
    elif IS_MAC:
        sc = lambda k: run(["sysctl", "-n", k])
        info.update({"Name": sc("machdep.cpu.brand_string"),
                     "Performance cores": sc("hw.perflevel0.physicalcpu"),
                     "Efficiency cores": sc("hw.perflevel1.physicalcpu"),
                     "L2 cache": gb(sc("hw.l2cachesize") or None)})
    if psutil:
        info["Physical cores"] = psutil.cpu_count(logical=False)
        info["Logical processors"] = psutil.cpu_count(logical=True)
        f = psutil.cpu_freq()
        if f:
            info["Current frequency"] = f"{f.current:.0f} MHz"
            if f.max:
                info["Max frequency"] = f"{f.max:.0f} MHz"
        info["Usage (1s sample)"] = f"{psutil.cpu_percent(interval=1)} %"
        per = psutil.cpu_percent(percpu=True)
        info["Per-core usage %"] = " ".join(f"{p:.0f}" for p in per)
        try:
            info["Load average (1/5/15m)"] = " / ".join(f"{x:.2f}" for x in psutil.getloadavg())
        except Exception:
            pass
    else:
        info["Logical processors"] = os.cpu_count()
    return info


@safe
def memory_info():
    info = {}
    if psutil:
        vm, sw = psutil.virtual_memory(), psutil.swap_memory()
        info.update({"Total": gb(vm.total), "Available": gb(vm.available),
                     "Used": f"{gb(vm.used)} ({vm.percent}%)",
                     "Swap / page file total": gb(sw.total),
                     "Swap used": f"{gb(sw.used)} ({sw.percent}%)"})
    elif IS_LINUX:
        mi = dict(l.split(":", 1) for l in read("/proc/meminfo").splitlines())
        kb = lambda k: gb(int(mi[k].split()[0]) * 1024) if k in mi else None
        info.update({"Total": kb("MemTotal"), "Available": kb("MemAvailable"),
                     "Swap total": kb("SwapTotal"), "Swap free": kb("SwapFree")})
    modules = []
    if IS_WIN:
        ff = {8: "DIMM", 12: "SODIMM"}
        mt = {20: "DDR", 21: "DDR2", 24: "DDR3", 26: "DDR4", 34: "DDR5", 30: "LPDDR4", 35: "LPDDR5"}
        for m in cim("Win32_PhysicalMemory", ["BankLabel", "DeviceLocator", "Capacity",
                     "Speed", "ConfiguredClockSpeed", "Manufacturer", "PartNumber",
                     "SerialNumber", "FormFactor", "SMBIOSMemoryType"]):
            modules.append({"Slot": f"{m.get('DeviceLocator')} {m.get('BankLabel') or ''}",
                            "Size": gb(m.get("Capacity")),
                            "Type": mt.get(m.get("SMBIOSMemoryType"), m.get("SMBIOSMemoryType")),
                            "Form factor": ff.get(m.get("FormFactor"), m.get("FormFactor")),
                            "Speed": f"{m.get('Speed')} MT/s (configured {m.get('ConfiguredClockSpeed')})",
                            "Manufacturer": m.get("Manufacturer"), "Part number": m.get("PartNumber"),
                            "Serial": m.get("SerialNumber")})
        arr = cim("Win32_PhysicalMemoryArray", ["MaxCapacityEx", "MemoryDevices"])
        if arr:
            info["Max supported"] = gb((arr[0].get("MaxCapacityEx") or 0) * 1024)
            info["Total slots"] = arr[0].get("MemoryDevices")
    elif IS_LINUX and have("dmidecode"):
        out = run(["dmidecode", "-t", "memory"])  # needs root
        for block in out.split("\n\n"):
            if "Memory Device" not in block:
                continue
            kv = dict((k.strip(), v.strip()) for k, v in
                      (l.split(":", 1) for l in block.splitlines() if ":" in l))
            if kv.get("Size", "").startswith("No Module"):
                continue
            modules.append({"Slot": kv.get("Locator"), "Size": kv.get("Size"), "Type": kv.get("Type"),
                            "Form factor": kv.get("Form Factor"), "Speed": kv.get("Configured Memory Speed") or kv.get("Speed"),
                            "Manufacturer": kv.get("Manufacturer"), "Part number": kv.get("Part Number"),
                            "Serial": kv.get("Serial Number")})
        if not out:
            info["Note"] = "Run as root (sudo) to see individual RAM modules."
    elif IS_MAC:
        for m in mac_profiler("SPMemoryDataType"):
            info["Memory"] = m.get("SPMemoryDataType", m.get("dimm_type"))
            for d in m.get("_items", []):
                modules.append({"Slot": d.get("_name"), "Size": d.get("dimm_size"),
                                "Type": d.get("dimm_type"), "Speed": d.get("dimm_speed"),
                                "Manufacturer": d.get("dimm_manufacturer")})
            if "dimm_type" in m:
                info.update({"Type": m.get("dimm_type"), "Manufacturer": m.get("dimm_manufacturer")})
    if modules:
        info["Modules"] = modules
    return info


@safe
def board_info():
    info = {}
    if IS_WIN:
        b = cim("Win32_BaseBoard", ["Manufacturer", "Product", "Version", "SerialNumber"])
        if b:
            info.update({"Board manufacturer": b[0].get("Manufacturer"), "Board model": b[0].get("Product"),
                         "Board version": b[0].get("Version"), "Board serial": b[0].get("SerialNumber")})
        bi = cim("Win32_BIOS", ["Manufacturer", "SMBIOSBIOSVersion", "ReleaseDate", "SerialNumber",
                 "SMBIOSMajorVersion", "SMBIOSMinorVersion"])
        if bi:
            info.update({"BIOS vendor": bi[0].get("Manufacturer"), "BIOS version": bi[0].get("SMBIOSBIOSVersion"),
                         "BIOS date": bi[0].get("ReleaseDate"), "BIOS serial": bi[0].get("SerialNumber"),
                         "SMBIOS": f"{bi[0].get('SMBIOSMajorVersion')}.{bi[0].get('SMBIOSMinorVersion')}"})
        fw = run(["powershell", "-NoProfile", "-Command", "$env:firmware_type"])
        info["Firmware type"] = fw
        sb = run(["powershell", "-NoProfile", "-Command", "try{Confirm-SecureBootUEFI}catch{'Unknown'}"])
        info["Secure Boot"] = sb
        tpm = ps("Get-CimInstance -Namespace root/cimv2/security/microsofttpm Win32_Tpm | "
                 "Select-Object SpecVersion,IsEnabled_InitialValue,ManufacturerIdTxt")
        if tpm:
            info["TPM"] = f"{tpm[0].get('ManufacturerIdTxt')} spec {tpm[0].get('SpecVersion')}"
    elif IS_LINUX:
        d = "/sys/class/dmi/id/"
        info.update({"Board manufacturer": read(d + "board_vendor"), "Board model": read(d + "board_name"),
                     "Board version": read(d + "board_version"), "Board serial": read(d + "board_serial"),
                     "BIOS vendor": read(d + "bios_vendor"), "BIOS version": read(d + "bios_version"),
                     "BIOS date": read(d + "bios_date"),
                     "Firmware type": "UEFI" if os.path.isdir("/sys/firmware/efi") else "Legacy BIOS"})
        sb = run("mokutil --sb-state 2>/dev/null") if have("mokutil") else ""
        info["Secure Boot"] = sb
        if os.path.isdir("/sys/class/tpm/tpm0"):
            info["TPM"] = "TPM " + (read("/sys/class/tpm/tpm0/tpm_version_major") or "present")
    elif IS_MAC:
        hw = mac_profiler("SPHardwareDataType")
        if hw:
            info.update({"Boot ROM / firmware": hw[0].get("boot_rom_version"),
                         "SMC version": hw[0].get("SMC_version_system"),
                         "Chip": hw[0].get("chip_type")})
    return info


@safe
def gpu_info():
    gpus = []
    if IS_WIN:
        for g in cim("Win32_VideoController", ["Name", "AdapterCompatibility", "AdapterRAM",
                     "DriverVersion", "DriverDate", "VideoProcessor", "CurrentHorizontalResolution",
                     "CurrentVerticalResolution", "CurrentRefreshRate", "Status", "PNPDeviceID"]):
            gpus.append({"Name": g.get("Name"), "Vendor": g.get("AdapterCompatibility"),
                         "VRAM (WMI, max 4GB)": gb(g.get("AdapterRAM")),
                         "Driver version": g.get("DriverVersion"), "Driver date": g.get("DriverDate"),
                         "Processor": g.get("VideoProcessor"),
                         "Resolution": (f"{g.get('CurrentHorizontalResolution')}x{g.get('CurrentVerticalResolution')}"
                                        f" @ {g.get('CurrentRefreshRate')} Hz") if g.get("CurrentHorizontalResolution") else None,
                         "Status": g.get("Status"), "PNP ID": g.get("PNPDeviceID")})
        # Accurate VRAM (>4GB) from the registry
        vram = ps("Get-ItemProperty 'HKLM:\\SYSTEM\\ControlSet001\\Control\\Class\\{4d36e968-e325-11ce-bfc1-08002be10318}\\0*' "
                  "-ErrorAction SilentlyContinue | Select-Object DriverDesc,'HardwareInformation.qwMemorySize'")
        for v in vram:
            for g in gpus:
                if g["Name"] == v.get("DriverDesc") and v.get("HardwareInformation.qwMemorySize"):
                    g["VRAM"] = gb(v["HardwareInformation.qwMemorySize"])
    elif IS_LINUX and have("lspci"):
        for line in run(["lspci", "-mm"]).splitlines():
            if re.search(r'"(VGA compatible controller|3D controller|Display controller)"', line):
                parts = re.findall(r'"([^"]*)"', line)
                gpus.append({"Name": f"{parts[1]} {parts[2]}", "Type": parts[0],
                             "Slot": line.split()[0]})
        for g in gpus:
            drv = run(f"lspci -k -s {g['Slot']} | grep 'Kernel driver'")
            g["Kernel driver"] = drv.split(":", 1)[-1].strip() if drv else None
    elif IS_MAC:
        for g in mac_profiler("SPDisplaysDataType"):
            gpus.append({"Name": g.get("sppci_model"), "Vendor": g.get("spdisplays_vendor"),
                         "VRAM": g.get("spdisplays_vram") or g.get("spdisplays_vram_shared"),
                         "Cores": g.get("sppci_cores"), "Metal": g.get("spdisplays_mtlgpufamilysupport"),
                         "Displays": [d.get("_name") + " " + str(d.get("_spdisplays_resolution", ""))
                                      for d in g.get("spdisplays_ndrvs", [])]})
    if have("nvidia-smi"):
        out = run(["nvidia-smi", "--query-gpu=name,memory.total,memory.used,driver_version,"
                   "temperature.gpu,utilization.gpu,power.draw,pcie.link.gen.current",
                   "--format=csv,noheader"])
        for line in out.splitlines():
            p = [x.strip() for x in line.split(",")]
            if len(p) >= 8:
                gpus.append({"Name": p[0] + " (nvidia-smi)", "VRAM": p[1], "VRAM used": p[2],
                             "Driver version": p[3], "Temperature": f"{p[4]} C",
                             "Utilization": p[5], "Power draw": p[6], "PCIe gen": p[7]})
    return gpus


@safe
def display_info():
    mons = []
    if IS_WIN:
        for m in ps("Get-CimInstance -Namespace root/wmi WmiMonitorID -ErrorAction SilentlyContinue | "
                    "Select-Object ManufacturerName,UserFriendlyName,SerialNumberID,YearOfManufacture"):
            dec = lambda a: "".join(chr(c) for c in (a or []) if c)
            mons.append({"Name": dec(m.get("UserFriendlyName")), "Manufacturer": dec(m.get("ManufacturerName")),
                         "Serial": dec(m.get("SerialNumberID")), "Year": m.get("YearOfManufacture")})
    elif IS_LINUX:
        if have("xrandr") and os.environ.get("DISPLAY"):
            for line in run(["xrandr", "--query"]).splitlines():
                if " connected" in line:
                    mons.append({"Output": line})
        else:
            import glob
            for p in glob.glob("/sys/class/drm/*/status"):
                if read(p) == "connected":
                    mons.append({"Connector": p.split("/")[-2]})
    return mons


PCIE_GEN = {"2.5": "Gen 1 (2.5 GT/s)", "5": "Gen 2 (5 GT/s)", "5.0": "Gen 2 (5 GT/s)",
            "8": "Gen 3 (8 GT/s)", "8.0": "Gen 3 (8 GT/s)", "16": "Gen 4 (16 GT/s)", "16.0": "Gen 4 (16 GT/s)",
            "32": "Gen 5 (32 GT/s)", "32.0": "Gen 5 (32 GT/s)", "64": "Gen 6 (64 GT/s)", "64.0": "Gen 6 (64 GT/s)"}
PCIE_GEN_CODE = {1: "Gen 1 (2.5 GT/s)", 2: "Gen 2 (5 GT/s)", 3: "Gen 3 (8 GT/s)",
                 4: "Gen 4 (16 GT/s)", 5: "Gen 5 (32 GT/s)", 6: "Gen 6 (64 GT/s)"}


def _pcie_from_gts(text):
    """'8.0 GT/s PCIe' -> 'Gen 3 (8 GT/s)'."""
    m = re.search(r"([\d.]+)\s*GT/s", str(text))
    if not m:
        return None
    return PCIE_GEN.get(m.group(1), PCIE_GEN.get(m.group(1).rstrip("0").rstrip("."), f"{m.group(1)} GT/s"))


def _linux_disk_link(dev):
    """Bus generation for a Linux disk: PCIe gen for NVMe, SATA speed for SATA."""
    base = os.path.basename(dev)
    m = re.match(r"(nvme\d+)", base)
    if m:
        d = f"/sys/class/nvme/{m.group(1)}/device"
        cur, mx = read(d + "/current_link_speed"), read(d + "/max_link_speed")
        cw, mw = read(d + "/current_link_width"), read(d + "/max_link_width")
        g = _pcie_from_gts(cur)
        if g:
            s = f"PCIe {g}" + (f" x{cw}" if cw else "")
            if mx and _pcie_from_gts(mx) != g:
                s += f"  (max: {_pcie_from_gts(mx)}" + (f" x{mw}" if mw else "") + ")"
            return s
    if have("smartctl"):
        m2 = re.search(r"SATA Version is:\s*(.+)", run(["smartctl", "-i", dev]))
        if m2:
            return m2.group(1).strip()
    # SATA negotiated speed from sysfs ata link
    try:
        import glob
        host = os.path.realpath(f"/sys/block/{base}/device")
        for sp in glob.glob("/sys/class/ata_link/*/sata_spd"):
            if os.path.dirname(os.path.realpath(sp)).split("/")[-1] in host:
                v = read(sp)
                if v:
                    return f"SATA {v}"
    except Exception:
        pass
    return None


@safe
def storage_info():
    info = {"Physical disks": [], "Partitions / volumes": []}
    if IS_WIN:
        for d in ps("Get-PhysicalDisk | Select-Object DeviceId,FriendlyName,MediaType,BusType,Size,"
                    "HealthStatus,SerialNumber,FirmwareVersion,SpindleSpeed,AllocatedSize"):
            mt = {3: "HDD", 4: "SSD", 5: "SCM"}.get(d.get("MediaType"), d.get("MediaType"))
            bt = {7: "USB", 8: "RAID", 9: "iSCSI", 11: "SATA", 12: "SAS", 17: "NVMe", 3: "ATA",
                  10: "SAS", 13: "SD", 14: "MMC"}.get(d.get("BusType"), d.get("BusType"))
            hs = {0: "Healthy", 1: "Warning", 2: "Unhealthy"}.get(d.get("HealthStatus"), d.get("HealthStatus"))
            info["Physical disks"].append({"Model": d.get("FriendlyName"), "Type": mt, "Bus / interface": bt,
                                           "Size": gb(d.get("Size")), "Health": hs,
                                           "Serial": d.get("SerialNumber"), "Firmware": d.get("FirmwareVersion"),
                                           "_id": str(d.get("DeviceId"))})
        # PCIe link generation of NVMe controllers (what "Gen 3 / Gen 4" refers to)
        ctrls = ps(r"""Get-PnpDevice -PresentOnly -Class SCSIAdapter,HDC -ErrorAction SilentlyContinue |
            Where-Object { $_.InstanceId -like 'PCI\*' } | ForEach-Object { $d=$_;
            function Pp($k){ try{ (Get-PnpDeviceProperty -InstanceId $d.InstanceId -KeyName $k -ErrorAction Stop).Data }catch{ $null } }
            [pscustomobject]@{ Name=$d.FriendlyName;
              MaxSpeed = Pp '{3AB22E31-8264-4B4E-9AF5-A8D2D8E33E62} 9';
              MaxWidth = Pp '{3AB22E31-8264-4B4E-9AF5-A8D2D8E33E62} 10';
              CurSpeed = Pp '{3AB22E31-8264-4B4E-9AF5-A8D2D8E33E62} 11';
              CurWidth = Pp '{3AB22E31-8264-4B4E-9AF5-A8D2D8E33E62} 12' } }""", 60)
        links = []
        for c in ctrls:
            cur = PCIE_GEN_CODE.get(c.get("CurSpeed"))
            mx = PCIE_GEN_CODE.get(c.get("MaxSpeed"))
            if not cur and not mx:
                continue
            txt = f"PCIe {cur or mx}" + (f" x{c.get('CurWidth')}" if c.get("CurWidth") else "")
            if mx and cur and mx != cur:
                txt += f"  (max: {mx} x{c.get('MaxWidth')})"
            links.append({"Controller": c.get("Name"), "Link": txt})
        if links:
            info["NVMe / PCIe link generation"] = links
            # if there's exactly one NVMe disk and one controller, label the disk too
            nvme = [d for d in info["Physical disks"] if d.get("Bus / interface") == "NVMe"]
            if len(nvme) == 1 and len(links) == 1:
                nvme[0]["Interface generation"] = links[0]["Link"]
        bl = ps("Get-BitLockerVolume -ErrorAction SilentlyContinue | Select-Object MountPoint,ProtectionStatus")
        if bl:
            info["BitLocker"] = {b.get("MountPoint"): ("On" if b.get("ProtectionStatus") == 1 else "Off") for b in bl}
    elif IS_LINUX and have("lsblk"):
        try:
            data = json.loads(run(["lsblk", "-J", "-b", "-d", "-o",
                                   "NAME,MODEL,SIZE,ROTA,TRAN,SERIAL,REV,TYPE,VENDOR"]))
            for d in data.get("blockdevices", []):
                if d.get("type") != "disk":
                    continue
                dev = "/dev/" + d["name"]
                entry = {
                    "Device": dev, "Model": (d.get("vendor") or "").strip() + " " + (d.get("model") or ""),
                    "Type": "HDD" if d.get("rota") in (True, "1", 1) else "SSD",
                    "Bus / interface": d.get("tran"), "Interface generation": _linux_disk_link(dev),
                    "Size": gb(d.get("size")), "Serial": d.get("serial"), "Firmware": d.get("rev")}
                info["Physical disks"].append(entry)
        except Exception:
            pass
        if have("smartctl") and is_admin():
            for d in info["Physical disks"]:
                h = run(["smartctl", "-H", d["Device"]])
                m = re.search(r"(overall-health.*|SMART Health Status.*)", h)
                if m:
                    d["SMART"] = m.group(1).split(":", 1)[-1].strip()
    elif IS_LINUX:
        pass
    elif IS_MAC:
        for ctrl in mac_profiler("SPNVMeDataType") + mac_profiler("SPSerialATADataType"):
            link = ctrl.get("spnvme_pci_width") or ctrl.get("_name")
            for d in ctrl.get("_items", []):
                info["Physical disks"].append({"Model": d.get("device_model") or d.get("_name"),
                                               "Size": d.get("size"), "Serial": d.get("device_serial"),
                                               "Interface generation": d.get("spnvme_link_speed") or link,
                                               "SMART": d.get("smart_status"), "TRIM": d.get("spnvme_trim_support")})
    for d in info["Physical disks"]:
        d.pop("_id", None)
    if psutil:
        for p in psutil.disk_partitions(all=False):
            if IS_LINUX and (p.fstype in ("squashfs", "overlay", "tmpfs") or p.mountpoint.startswith("/snap")):
                continue
            entry = {"Device": p.device, "Mount": p.mountpoint, "Filesystem": p.fstype}
            try:
                u = psutil.disk_usage(p.mountpoint)
                entry.update({"Size": gb(u.total), "Used": f"{gb(u.used)} ({u.percent}%)", "Free": gb(u.free)})
            except Exception:
                pass
            info["Partitions / volumes"].append(entry)
    else:
        roots = [f"{c}:\\" for c in "CDEFGHIJ" if os.path.exists(f"{c}:\\")] if IS_WIN else ["/"]
        for r in roots:
            u = shutil.disk_usage(r)
            info["Partitions / volumes"].append({"Mount": r, "Size": gb(u.total), "Used": gb(u.used), "Free": gb(u.free)})
    return info


@safe
def network_info():
    info = {"Hostname": socket.gethostname(), "Interfaces": []}
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))  # no packets sent; picks the outbound interface
        info["Primary local IP"] = s.getsockname()[0]
        s.close()
    except Exception:
        pass
    if psutil:
        stats, io = psutil.net_if_stats(), psutil.net_io_counters(pernic=True)
        for name, addrs in psutil.net_if_addrs().items():
            e = {"Name": name, "IPv4": [], "IPv6": []}
            for a in addrs:
                if a.family == socket.AF_INET:
                    e["IPv4"].append(f"{a.address}/{a.netmask}")
                elif a.family == socket.AF_INET6:
                    e["IPv6"].append(a.address.split("%")[0])
                elif a.family == psutil.AF_LINK:
                    e["MAC"] = a.address
            st = stats.get(name)
            if st:
                e["Up"] = st.isup
                e["Speed"] = f"{st.speed} Mbps" if st.speed else None
                e["MTU"] = st.mtu
            if name in io:
                e["Sent / received"] = f"{gb(io[name].bytes_sent)} / {gb(io[name].bytes_recv)}"
            info["Interfaces"].append(e)
    else:
        info["MAC (primary)"] = ":".join(f"{(uuid.getnode() >> i) & 0xff:02x}" for i in range(40, -1, -8))
    if IS_WIN:
        info["Adapters"] = [{"Name": a.get("Name"), "Description": a.get("InterfaceDescription"),
                             "Status": a.get("Status"), "Link speed": a.get("LinkSpeed"),
                             "Driver": f"{a.get('DriverProvider')} {a.get('DriverVersion')}"}
                            for a in ps("Get-NetAdapter | Select-Object Name,InterfaceDescription,Status,"
                                        "LinkSpeed,DriverVersion,DriverProvider")]
        info["DNS servers"] = sorted({s for a in ps("Get-DnsClientServerAddress -AddressFamily IPv4 | "
                                                     "Select-Object -ExpandProperty ServerAddresses") for s in [a] if isinstance(s, str)})
        wifi = run(["netsh", "wlan", "show", "interfaces"])
        m = re.search(r"^\s*SSID\s*:\s*(.+)$", wifi, re.M)
        if m:
            info["Wi-Fi SSID"] = m.group(1)
        gw = ps("Get-NetRoute -DestinationPrefix 0.0.0.0/0 | Select-Object -ExpandProperty NextHop")
        info["Default gateway"] = [g for g in gw if isinstance(g, str)]
    elif IS_LINUX:
        info["DNS servers"] = re.findall(r"^nameserver\s+(\S+)", read("/etc/resolv.conf"), re.M)
        if have("ip"):
            m = re.search(r"default via (\S+)", run(["ip", "route"]))
            info["Default gateway"] = m.group(1) if m else None
        if have("iwgetid"):
            info["Wi-Fi SSID"] = run(["iwgetid", "-r"])
    elif IS_MAC:
        m = re.search(r"gateway:\s*(\S+)", run(["route", "-n", "get", "default"]))
        info["Default gateway"] = m.group(1) if m else None
        info["DNS servers"] = sorted(set(re.findall(r"nameserver\[\d+\]\s*:\s*(\S+)", run(["scutil", "--dns"]))))
    return info


@safe
def wifi_info():
    """Every saved Wi-Fi network and its password (your own PC; needs admin on Windows)."""
    nets = []
    if IS_WIN:
        exe = shutil.which("netsh") or "netsh"
        out = run([exe, "wlan", "show", "profiles"])
        names = [m.group(1).strip() for ln in out.splitlines()
                 if "profile" in ln.lower() for m in [re.search(r":\s*(.+)$", ln)] if m]
        # drop header-ish matches
        names = [n for n in dict.fromkeys(names) if n and "policy" not in n.lower()]
        for n in names:
            d = run([exe, "wlan", "show", "profile", f"name={n}", "key=clear"])
            key = re.search(r"Key Content\s*:\s*(.+)", d)
            auth = re.search(r"Authentication\s*:\s*(.+)", d)
            ciph = re.search(r"Cipher\s*:\s*(.+)", d)
            conn = re.search(r"Connection mode\s*:\s*(.+)", d)
            nets.append({"Wi-Fi name (SSID)": n,
                         "Password": (key.group(1).strip() if key else "(open / not stored - no password)"),
                         "Security": (auth.group(1).strip() if auth else None),
                         "Cipher": (ciph.group(1).strip() if ciph else None),
                         "Auto-connect": ("Yes" if conn and "auto" in conn.group(1).lower() else "No") if conn else None})
        if not names:
            nets = [{"Note": "No saved Wi-Fi networks found, or Wi-Fi is not available on this PC."}]
    elif IS_LINUX:
        import glob
        files = glob.glob("/etc/NetworkManager/system-connections/*")
        readable = False
        for fp in files:
            txt = read(fp)
            if not txt:
                continue
            readable = True
            ssid = re.search(r"^ssid=(.+)", txt, re.M)
            psk = re.search(r"^psk=(.+)", txt, re.M)
            keymgmt = re.search(r"^key-mgmt=(.+)", txt, re.M)
            if ssid:
                nets.append({"Wi-Fi name (SSID)": ssid.group(1).strip(),
                             "Password": psk.group(1).strip() if psk else "(open or enterprise - no stored password)",
                             "Security": keymgmt.group(1).strip() if keymgmt else None})
        # wpa_supplicant fallback
        for fp in glob.glob("/etc/wpa_supplicant/*.conf"):
            txt = read(fp)
            for blk in re.findall(r"network=\{(.+?)\}", txt, re.S):
                s = re.search(r'ssid="(.*?)"', blk)
                p = re.search(r'psk="(.*?)"', blk)
                if s:
                    nets.append({"Wi-Fi name (SSID)": s.group(1), "Password": p.group(1) if p else "(no password)"})
        if not files and not nets:
            nets = [{"Note": "No NetworkManager Wi-Fi profiles found."}]
        elif files and not readable:
            nets = [{"Note": "Saved Wi-Fi passwords need root. Re-run with: sudo bash Run-Linux.sh"}]
    elif IS_MAC:
        iface = "en0"
        m = re.search(r"Wi-Fi.*?Device: (en\d+)", run(["networksetup", "-listallhardwareports"]), re.S)
        if m:
            iface = m.group(1)
        pref = run(["networksetup", "-listpreferredwirelessnetworks", iface])
        for line in pref.splitlines()[1:]:
            ssid = line.strip()
            if not ssid:
                continue
            pw = run(["security", "find-generic-password", "-ga", ssid, "-w"])  # may prompt for keychain
            nets.append({"Wi-Fi name (SSID)": ssid,
                         "Password": pw if pw and "could not" not in pw.lower() else "(locked in Keychain - approve the prompt)"})
        if not nets:
            nets = [{"Note": "No preferred Wi-Fi networks found."}]
    return {"Saved networks": nets,
            "Privacy note": "This list shows real Wi-Fi passwords saved on this PC. Keep the report private."}


@safe
def audio_usb_info():
    info = {}
    if IS_WIN:
        info["Sound devices"] = [d.get("Name") for d in cim("Win32_SoundDevice", ["Name"])]
        info["USB / PnP devices (present)"] = sorted({d.get("FriendlyName") for d in ps(
            "Get-PnpDevice -PresentOnly -Class USB,HIDClass,Bluetooth,Camera,Image,Media,Keyboard,Mouse "
            "-ErrorAction SilentlyContinue | Select-Object FriendlyName") if d.get("FriendlyName")})
    elif IS_LINUX:
        if have("aplay"):
            info["Sound devices"] = [l for l in run(["aplay", "-l"]).splitlines() if l.startswith("card")]
        if have("lsusb"):
            info["USB devices"] = [l.split(" ", 6)[-1] for l in run(["lsusb"]).splitlines()]
        if have("lspci"):
            info["PCI devices"] = run(["lspci"]).splitlines()
    elif IS_MAC:
        info["Sound devices"] = [i.get("_name") for a in mac_profiler("SPAudioDataType") for i in a.get("_items", [])]
        def walk(items, out):
            for i in items:
                out.append(i.get("_name"))
                walk(i.get("_items", []), out)
        usb = []
        walk(mac_profiler("SPUSBDataType"), usb)
        info["USB devices"] = usb
    return info


@safe
def power_sensors_info():
    info = {}
    if psutil:
        b = psutil.sensors_battery() if hasattr(psutil, "sensors_battery") else None
        if b:
            left = "unlimited" if b.secsleft == psutil.POWER_TIME_UNLIMITED else (
                "unknown" if b.secsleft < 0 else f"{b.secsleft // 3600}h {b.secsleft % 3600 // 60}m")
            info["Battery"] = {"Charge": f"{b.percent:.0f}%", "Plugged in": b.power_plugged, "Time left": left}
        if hasattr(psutil, "sensors_temperatures"):
            temps = {}
            for chip, entries in (psutil.sensors_temperatures() or {}).items():
                for t in entries:
                    temps[f"{chip} {t.label}".strip()] = f"{t.current:.0f} C"
            info["Temperatures"] = temps
        if hasattr(psutil, "sensors_fans"):
            info["Fans"] = {f"{c} {f.label}".strip(): f"{f.current} RPM"
                            for c, es in (psutil.sensors_fans() or {}).items() for f in es}
    if IS_WIN:
        b = info.setdefault("Battery", {})
        chem = {1: "Other", 2: "Unknown", 3: "Lead Acid", 4: "Nickel Cadmium (NiCd)",
                5: "Nickel Metal Hydride (NiMH)", 6: "Lithium-ion (Li-ion)", 7: "Zinc air",
                8: "Lithium Polymer (Li-poly)"}
        bat = cim("Win32_Battery", ["Name", "DeviceID", "Chemistry", "DesignVoltage",
                  "EstimatedChargeRemaining", "EstimatedRunTime", "BatteryStatus"])
        if bat:
            w = bat[0]
            st = {1: "Discharging", 2: "On AC power", 3: "Fully charged", 4: "Low", 5: "Critical",
                  6: "Charging", 7: "Charging (high)", 8: "Charging (low)", 9: "Charging (critical)",
                  11: "Partially charged"}.get(w.get("BatteryStatus"))
            b["Model"] = w.get("Name")
            b["Chemistry"] = chem.get(w.get("Chemistry"), w.get("Chemistry"))
            b["Status"] = st
            if w.get("DesignVoltage"):
                b["Design voltage"] = f"{int(w['DesignVoltage']) / 1000:.2f} V"
            if w.get("EstimatedRunTime") and w["EstimatedRunTime"] < 71582:
                b["Estimated run time"] = f"{w['EstimatedRunTime'] // 60}h {w['EstimatedRunTime'] % 60}m"
        stat = ps("Get-CimInstance -Namespace root/wmi BatteryStatus -ErrorAction SilentlyContinue | "
                  "Select-Object RemainingCapacity,Voltage,ChargeRate,DischargeRate")
        full = ps("Get-CimInstance -Namespace root/wmi BatteryFullChargedCapacity -ErrorAction SilentlyContinue "
                  "| Select-Object FullChargedCapacity")
        sd = ps("Get-CimInstance -Namespace root/wmi BatteryStaticData -ErrorAction SilentlyContinue | "
                "Select-Object DesignedCapacity,ManufactureName,SerialNumber,Chemistry,ManufactureDate")
        cyc = ps("Get-CimInstance -Namespace root/wmi BatteryCycleCount -ErrorAction SilentlyContinue "
                 "| Select-Object CycleCount")
        design = sd[0].get("DesignedCapacity") if sd else None
        fullcap = full[0].get("FullChargedCapacity") if full else None
        if sd:
            b["Manufacturer"] = sd[0].get("ManufactureName")
            b["Serial"] = sd[0].get("SerialNumber")
        if design:
            b["Design capacity"] = f"{design} mWh"
        if fullcap:
            b["Full charge capacity"] = f"{fullcap} mWh"
        if design and fullcap:
            b["Health (wear level)"] = f"{fullcap / design * 100:.0f}% of original ({100 - fullcap / design * 100:.0f}% worn)"
        if cyc and cyc[0].get("CycleCount"):
            b["Charge cycles"] = cyc[0]["CycleCount"]
        if stat:
            s = stat[0]
            if s.get("RemainingCapacity"):
                b["Remaining capacity"] = f"{s['RemainingCapacity']} mWh"
            if s.get("Voltage"):
                b["Current voltage"] = f"{int(s['Voltage']) / 1000:.2f} V"
            rate = s.get("ChargeRate") or -(s.get("DischargeRate") or 0)
            if rate:
                b["Current power flow"] = f"{rate / 1000:+.2f} W ({'charging' if rate > 0 else 'discharging'})"
        info["Power plan"] = re.sub(r"\s+", " ", run("powercfg /getactivescheme")).replace(
            "Power Scheme GUID:", "").strip()
        if not b:
            info["Battery"] = "No battery (desktop PC) or not detected."
    elif IS_LINUX:
        import glob
        tech_bats = glob.glob("/sys/class/power_supply/BAT*") + glob.glob("/sys/class/power_supply/*/type")
        done = set()
        for bp in glob.glob("/sys/class/power_supply/*"):
            if read(bp + "/type") != "Battery" or bp in done:
                continue
            done.add(bp)
            full = read(bp + "/energy_full") or read(bp + "/charge_full")
            design = read(bp + "/energy_full_design") or read(bp + "/charge_full_design")
            now = read(bp + "/energy_now") or read(bp + "/charge_now")
            unit = "µWh" if os.path.exists(bp + "/energy_full") else "µAh"
            bi = info.setdefault("Battery", {})
            bi["Model"] = (read(bp + "/manufacturer") + " " + read(bp + "/model_name")).strip()
            bi["Serial"] = read(bp + "/serial_number")
            bi["Technology"] = read(bp + "/technology")
            bi["Status"] = read(bp + "/status")
            bi["Charge now"] = read(bp + "/capacity") and f"{read(bp + '/capacity')}%"
            bi["Cycle count"] = read(bp + "/cycle_count")
            if design:
                bi["Design capacity"] = f"{int(design):,} {unit}"
            if full:
                bi["Full charge capacity"] = f"{int(full):,} {unit}"
            if full and design and int(design):
                bi["Health (wear level)"] = f"{int(full) / int(design) * 100:.0f}% of original"
            v = read(bp + "/voltage_now")
            if v:
                bi["Current voltage"] = f"{int(v) / 1e6:.2f} V"
            p = read(bp + "/power_now")
            if p:
                bi["Current power draw"] = f"{int(p) / 1e6:.2f} W"
    elif IS_MAC:
        for p in mac_profiler("SPPowerDataType"):
            if p.get("_name") == "spbattery_information":
                h = p.get("sppower_battery_health_info", {})
                c = p.get("sppower_battery_charge_info", {})
                m = p.get("sppower_battery_model_info", {})
                info.setdefault("Battery", {}).update({
                    "Manufacturer": m.get("sppower_battery_manufacturer"),
                    "Serial": m.get("sppower_battery_serial_number"),
                    "Charge cycles": h.get("sppower_battery_cycle_count"),
                    "Condition": h.get("sppower_battery_health"),
                    "Health (max capacity)": h.get("sppower_battery_health_maximum_capacity"),
                    "Charge now": c.get("sppower_battery_state_of_charge") and
                    f"{c.get('sppower_battery_state_of_charge')}%",
                    "Fully charged": c.get("sppower_battery_fully_charged"),
                    "Charging": c.get("sppower_battery_is_charging")})
    return info


@safe
def software_info(full=True):
    info = {}
    # Recent OS updates (security products live in the Antivirus & Security section)
    if IS_WIN:
        hf = ps("Get-HotFix | Sort-Object InstalledOn -Descending | Select-Object -First 15 HotFixID,Description,"
                "@{n='InstalledOn';e={$_.InstalledOn.ToString('yyyy-MM-dd')}}")
        info["Recent Windows updates"] = [f"{h.get('HotFixID')} {h.get('Description')} {h.get('InstalledOn') or ''}" for h in hf]

    # Runtimes / dev tools
    tools = {"python3": "--version", "python": "--version", "node": "--version", "java": "-version",
             "git": "--version", "docker": "--version", "go": "version", "rustc": "--version",
             "dotnet": "--version", "gcc": "--version", "pwsh": "--version", "code": "--version"}
    found = {}
    for t, flag in tools.items():
        if have(t):
            try:
                r = subprocess.run([t, flag], capture_output=True, text=True, timeout=10, errors="replace")
                txt = [l for l in (r.stdout + "\n" + r.stderr).splitlines()
                       if l.strip() and not l.startswith("Picked up")]
                ver = next((l for l in txt if re.search(r"\d+\.\d+", l)), txt[0] if txt else "installed")
                found[t] = ver.strip()[:120]
            except Exception:
                found[t] = "installed"
    info["Runtimes & dev tools"] = found

    # Top processes
    if psutil:
        procs = []
        for p in psutil.process_iter(["pid", "name", "memory_info", "username"]):
            try:
                procs.append((p.info["memory_info"].rss if p.info["memory_info"] else 0, p.info))
            except Exception:
                pass
        procs.sort(key=lambda x: x[0], reverse=True)
        info["Process count"] = len(procs)
        info["Top 15 processes by memory"] = [f"{i['name']} (PID {i['pid']}) - {gb(rss)}" for rss, i in procs[:15]]

    # Startup items
    if IS_WIN:
        info["Startup programs"] = [f"{s.get('Name')}: {s.get('Command')}" for s in
                                    cim("Win32_StartupCommand", ["Name", "Command"])]
        info["Running services"] = len(ps("Get-Service | Where-Object Status -eq 'Running' | Select-Object Name"))
    elif IS_LINUX and have("systemctl"):
        out = run(["systemctl", "list-units", "--type=service", "--state=running", "--no-legend", "--plain"])
        info["Running services"] = [l.split()[0] for l in out.splitlines() if l.strip()]

    if not full:
        return info

    # Installed applications
    apps = []
    if IS_WIN:
        import winreg
        keys = [(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
                (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall")]
        seen = set()
        for hive, path in keys:
            try:
                root = winreg.OpenKey(hive, path, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY)
            except OSError:
                continue
            for i in range(winreg.QueryInfoKey(root)[0]):
                try:
                    sub = winreg.OpenKey(root, winreg.EnumKey(root, i))
                    get = lambda n: winreg.QueryValueEx(sub, n)[0] if n else None
                    def val(n):
                        try:
                            return get(n)
                        except OSError:
                            return None
                    name = val("DisplayName")
                    if not name or val("SystemComponent") == 1 or (name, val("DisplayVersion")) in seen:
                        continue
                    seen.add((name, val("DisplayVersion")))
                    apps.append({"Name": name, "Version": val("DisplayVersion"),
                                 "Publisher": val("Publisher"), "Installed": ymd(val("InstallDate"))})
                except OSError:
                    continue
        drivers = ps("Get-CimInstance Win32_PnPSignedDriver | Where-Object DeviceName | "
                     "Select-Object DeviceName,DriverVersion,DriverProviderName", timeout=120)
        info["Drivers"] = sorted({f"{d.get('DeviceName')} - {d.get('DriverProviderName')} {d.get('DriverVersion')}"
                                  for d in drivers})
    elif IS_LINUX:
        if have("dpkg-query"):
            for l in run(["dpkg-query", "-W", "-f=${Package}\t${Version}\n"], 120).splitlines():
                n, _, v = l.partition("\t")
                apps.append({"Name": n, "Version": v, "Source": "dpkg"})
        elif have("rpm"):
            for l in run(["rpm", "-qa", "--qf", "%{NAME}\t%{VERSION}-%{RELEASE}\n"], 120).splitlines():
                n, _, v = l.partition("\t")
                apps.append({"Name": n, "Version": v, "Source": "rpm"})
        elif have("pacman"):
            for l in run(["pacman", "-Q"], 120).splitlines():
                n, _, v = l.partition(" ")
                apps.append({"Name": n, "Version": v, "Source": "pacman"})
        if have("flatpak"):
            for l in run(["flatpak", "list", "--app", "--columns=name,version"]).splitlines():
                n, _, v = l.partition("\t")
                apps.append({"Name": n, "Version": v, "Source": "flatpak"})
        if have("snap"):
            for l in run(["snap", "list"]).splitlines()[1:]:
                p = l.split()
                if len(p) >= 2:
                    apps.append({"Name": p[0], "Version": p[1], "Source": "snap"})
        info["Loaded kernel modules"] = len(read("/proc/modules").splitlines())
    elif IS_MAC:
        for a in mac_profiler("SPApplicationsDataType"):
            apps.append({"Name": a.get("_name"), "Version": a.get("version"),
                         "Source": a.get("obtained_from"), "Path": a.get("path")})
        if have("brew"):
            info["Homebrew packages"] = run(["brew", "list", "--versions"], 60).splitlines()
    apps.sort(key=lambda a: (a.get("Name") or "").lower())
    info["Installed applications count"] = len(apps)
    info["Installed applications"] = apps
    return info


# --------------------------------------------------------------------------- #
# licenses & product keys
# --------------------------------------------------------------------------- #
GENERIC_KEYS = {  # Microsoft's public default keys - mean "digital license", not a purchased key
    "YTMG3-N6DKC-DKB77-7M9GH-8HVX7": "Home", "4CPRK-NM3K3-X6XXQ-RXX86-WXCHW": "Home N",
    "BT79Q-G7N6G-PGBYW-4YWX6-6F4BT": "Home Single Language", "VK7JG-NPHTM-C97JM-9MPGT-3V66T": "Pro",
    "2B87N-8KFHP-DKV6R-Y2C8J-PKCKT": "Pro N", "DXG7C-N36C4-C4HTG-X4T3X-2YV77": "Pro for Workstations",
    "YNMGQ-8RYV3-4PGQ3-C8XTP-7CFBY": "Education", "XGVPP-NMH47-7TTHJ-W3FW7-8HV2C": "Enterprise",
}


def describe_key(k):
    if not k:
        return None
    if k.startswith("BBBBB-BBBBB"):
        return "(not stored on this PC - digital license or volume activation)"
    if k in GENERIC_KEYS:
        return f"{k}  (generic {GENERIC_KEYS[k]} key - this PC uses a digital license)"
    return k


def _registry_key_scan(time_limit=25):
    """Look through the registry for values that look like license keys / serials of other software."""
    import winreg
    name_re = re.compile(r"^(product ?key|cd[ _]?key|serial|serial ?number|serial ?no|licen[cs]e ?key|"
                         r"licen[cs]e ?code|reg(istration)? ?(key|code)|activation ?(key|code)|unlock ?code)$", re.I)
    skip_re = re.compile(r"^(classes|clients|policies|wow6432node|microsoft\\(windows|windows nt|cryptography|"
                         r"windows defender|windowsruntime|speech|input|ime|wbem|tracing))(\\|$)", re.I)
    found, seen, t0 = [], set(), time.time()

    def walk(hive, path, rel, view, depth):
        if time.time() - t0 > time_limit or depth > 5 or (rel and skip_re.match(rel)):
            return
        try:
            k = winreg.OpenKey(hive, path, 0, winreg.KEY_READ | view)
        except OSError:
            return
        subs = []
        with k:
            nsub, nval, _ = winreg.QueryInfoKey(k)
            for i in range(nval):
                try:
                    n, v, _t = winreg.EnumValue(k, i)
                except OSError:
                    continue
                val = None
                if name_re.match(n) and isinstance(v, str):
                    v = v.strip()
                    if (5 <= len(v) <= 64 and re.search(r"\d", v) and "\\" not in v and "/" not in v
                            and not re.fullmatch(r"\{?[0-9a-fA-F-]{36}\}?", v)):
                        val = v
                elif n.lower() == "digitalproductid" and isinstance(v, bytes):
                    off = 808 if "\\14.0\\" in rel else 52
                    d = decode_product_key(v, off)
                    if d and not d.startswith("BBBBB"):
                        val = d
                if val and (rel, val) not in seen:
                    seen.add((rel, val))
                    found.append({"Where (registry)": rel, "Value name": n, "Key / serial": val})
            for i in range(nsub):
                try:
                    subs.append(winreg.EnumKey(k, i))
                except OSError:
                    pass
        for s in subs:
            walk(hive, path + "\\" + s, f"{rel}\\{s}" if rel else s, view, depth + 1)

    walk(winreg.HKEY_LOCAL_MACHINE, "SOFTWARE", "", winreg.KEY_WOW64_64KEY, 0)
    walk(winreg.HKEY_LOCAL_MACHINE, "SOFTWARE", "", winreg.KEY_WOW64_32KEY, 0)
    walk(winreg.HKEY_CURRENT_USER, "Software", "", 0, 0)
    return found


def _hardware_serials(report):
    out = []
    def add(component, serial):
        if serial and str(serial).strip() and str(serial).strip() not in ("0", "00:00:00:00:00:00"):
            out.append({"Component": component, "Serial / ID": str(serial).strip()})
    s = report.get("System & Operating System", {})
    add("Computer serial number", s.get("Serial number"))
    add("System UUID", s.get("System UUID") or s.get("Hardware UUID"))
    b = report.get("Motherboard, BIOS & Security Chip", {})
    add(f"Motherboard ({b.get('Board model', '')})".replace(" ()", ""), b.get("Board serial"))
    add("BIOS serial", b.get("BIOS serial"))
    for m in report.get("Memory (RAM)", {}).get("Modules", []):
        add(f"RAM {m.get('Slot', '')} {m.get('Size', '')}", m.get("Serial"))
    for d in report.get("Storage", {}).get("Physical disks", []):
        add(f"Disk {d.get('Model', d.get('Device', ''))}", d.get("Serial"))
    for m in report.get("Monitors", []) if isinstance(report.get("Monitors"), list) else []:
        add(f"Monitor {m.get('Name', '')}", m.get("Serial"))
    for i in report.get("Network", {}).get("Interfaces", []):
        add(f"Network MAC {i.get('Name', '')}", i.get("MAC"))
    return out


@safe
def licenses_info(report):
    info = {}
    if IS_WIN:
        nt = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
        oa3 = oa3_info()
        prods = spp_products()
        win = [p for p in prods if str(p.get("ApplicationID", "")).lower() == WINDOWS_APP_ID]
        w = win[0] if win else {}
        build = reg_get(nt, "CurrentBuild") or ""
        edition = reg_get(nt, "ProductName") or ""
        if build.isdigit() and int(build) >= 22000:
            edition = edition.replace("Windows 10", "Windows 11")
        info["Windows"] = {
            "Edition": edition,
            "Installed product key": describe_key(decode_product_key(reg_get(nt, "DigitalProductId"))),
            "Backup product key (registry)": describe_key(reg_get(
                nt + r"\SoftwareProtectionPlatform", "BackupProductKeyDefault")),
            "OEM key in BIOS/UEFI (from PC maker)": oa3.get("OA3xOriginalProductKey") or "None (no key in firmware)",
            "OEM key edition": oa3.get("OA3xOriginalProductKeyDescription"),
            "Partial key in use (last 5)": w.get("PartialProductKey"),
            "License type / channel": w.get("ProductKeyChannel") or w.get("Description"),
            "License name": w.get("Name"),
            "Activation status": LICENSE_STATUS.get(w.get("LicenseStatus"), w.get("LicenseStatus")),
            "Product ID": reg_get(nt, "ProductId"),
            "KMS server": oa3.get("KeyManagementServiceMachine"),
            "Registered owner": reg_get(nt, "RegisteredOwner"),
            "Registered organization": reg_get(nt, "RegisteredOrganization"),
        }

        # ---- Microsoft Office ----
        office = []
        for p in prods:
            if str(p.get("ApplicationID", "")).lower() in OFFICE_APP_IDS:
                office.append({"Product": p.get("Name"), "Partial key (last 5)": p.get("PartialProductKey"),
                               "License type": p.get("ProductKeyChannel") or p.get("Description"),
                               "Status": LICENSE_STATUS.get(p.get("LicenseStatus"), p.get("LicenseStatus"))})
        import winreg
        for ver, year in (("16.0", "2016/2019/2021/2024/365"), ("15.0", "2013"), ("14.0", "2010"),
                          ("12.0", "2007"), ("11.0", "2003")):
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                path = rf"SOFTWARE\Microsoft\Office\{ver}\Registration"
                try:
                    root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ | view)
                except OSError:
                    continue
                with root:
                    for i in range(winreg.QueryInfoKey(root)[0]):
                        try:
                            with winreg.OpenKey(root, winreg.EnumKey(root, i)) as sub:
                                def v(n):
                                    try:
                                        return winreg.QueryValueEx(sub, n)[0]
                                    except OSError:
                                        return None
                                key = decode_product_key(v("DigitalProductID"), 808 if ver == "14.0" else 52)
                                if key and not key.startswith("BBBBB"):
                                    office.append({"Product": v("ProductName") or v("ConvertToEdition") or f"Office {year}",
                                                   "Full product key": key, "Source": "registry"})
                        except OSError:
                            continue
        c2r = r"SOFTWARE\Microsoft\Office\ClickToRun\Configuration"
        rel_ids = reg_get(c2r, "ProductReleaseIds")
        if rel_ids:
            office.append({"Product": f"Click-to-Run: {rel_ids}", "Version": reg_get(c2r, "VersionToReport"),
                           "Platform": reg_get(c2r, "Platform"),
                           "License type": "Microsoft 365 subscription (signed-in account, no key)"
                           if "O365" in rel_ids else "Click-to-Run"})
        info["Microsoft Office"] = office or "Office not found"
        info["Office note"] = ("Office 2013 and newer keep only the LAST 5 characters of the key on the PC; "
                               "the full key is on your purchase card / email or Microsoft account page. "
                               "Microsoft 365 uses your account instead of a key.") if office else None

        # ---- other Microsoft licensing products (Visio, Project, ESU ...) ----
        other = [{"Product": p.get("Name"), "Partial key (last 5)": p.get("PartialProductKey"),
                  "Status": LICENSE_STATUS.get(p.get("LicenseStatus"), p.get("LicenseStatus"))}
                 for p in prods if str(p.get("ApplicationID", "")).lower() not in (WINDOWS_APP_ID,) + OFFICE_APP_IDS]
        info["Other Microsoft licenses"] = other
        info["Other software keys found in registry"] = _registry_key_scan()
    elif IS_LINUX:
        msdm = "/sys/firmware/acpi/tables/MSDM"
        try:
            with open(msdm, "rb") as f:
                data = f.read()
            info["Windows OEM key in BIOS/UEFI"] = data[56:85].decode("ascii", "replace")
        except PermissionError:
            info["Windows OEM key in BIOS/UEFI"] = "Run with sudo to read it"
        except OSError:
            info["Windows OEM key in BIOS/UEFI"] = "None (no Windows key in firmware)"
    elif IS_MAC:
        info["Note"] = "macOS and Apple apps don't use product keys; licenses are tied to the Apple ID."
    info["Hardware serial numbers"] = _hardware_serials(report)
    return info


# --------------------------------------------------------------------------- #
# refurbished / previously-used check
# --------------------------------------------------------------------------- #
PLACEHOLDER_SERIALS = {"to be filled by o.e.m.", "default string", "system serial number", "0123456789",
                       "123456789", "none", "not specified", "not applicable", "invalid", "chassis serial number",
                       "base board serial number", "00000000", "serial", "o.e.m."}
REFURB_WORDS = re.compile(r"refurb|renewed|recertif|recondition|pre-?owned|\bMAR\b|second ?hand", re.I)


@safe
def refurb_info(report):
    checks, score = [], 0

    def add(check, result, points, meaning):
        nonlocal score
        score += points
        checks.append({"Check": check, "Result": str(result), "Sign of previous use": "YES" if points else "no",
                       "What it means": meaning})

    sysi = report.get("System & Operating System", {})
    board = report.get("Motherboard, BIOS & Security Chip", {})
    power = report.get("Battery, Power & Sensors", {})
    now = dt.datetime.now()
    if str(sysi.get("Virtualization", "")).lower() not in ("", "none"):
        add("Virtual machine", sysi.get("Virtualization"), 0,
            "This is a virtual machine, so the hardware checks below don't really apply.")

    # --- OS install date vs firmware date ---
    install = parse_date(sysi.get("Install date"))
    if not install and IS_WIN:
        ts = reg_get(r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "InstallDate")
        install = dt.datetime.fromtimestamp(ts) if isinstance(ts, int) and ts > 0 else None
    if not install and IS_LINUX:
        b = run(["stat", "-c", "%W", "/"])
        install = dt.datetime.fromtimestamp(int(b)) if b.isdigit() and int(b) > 0 else None
    bios = parse_date(board.get("BIOS date"))
    if install and bios:
        gap = (install - bios).days
        if gap > 365:
            add("OS install date vs. BIOS date", f"OS installed {install:%Y-%m-%d}, BIOS from {bios:%Y-%m-%d} "
                f"({gap // 365} yr {gap % 365 // 30} mo later)", 1,
                "The operating system was installed long after the PC was built. It was reset / reinstalled - "
                "normal if YOU did it, typical for refurbished PCs if you didn't.")
        else:
            add("OS install date vs. BIOS date", f"OS installed {install:%Y-%m-%d}, BIOS from {bios:%Y-%m-%d}", 0,
                "OS install date fits the age of the hardware.")
    if bios:
        age = (now - bios).days / 365
        add("Hardware age (BIOS release date)", f"about {age:.1f} years ({bios:%Y-%m-%d})", 0,
            "Roughly when this model / firmware was released. A PC sold as 'new' with very old firmware "
            "may have been in storage or used.")

    # --- disk usage hours ---
    disks = []
    if IS_WIN:
        disks = [{"Name": d.get("Name"), "Hours": d.get("PowerOnHours"), "Cycles": d.get("StartStopCycleCount"),
                  "Wear": d.get("Wear")} for d in ps(
            "Get-PhysicalDisk | ForEach-Object { $r = $_ | Get-StorageReliabilityCounter -ErrorAction "
            "SilentlyContinue; [pscustomobject]@{Name=$_.FriendlyName; PowerOnHours=$r.PowerOnHours; "
            "StartStopCycleCount=$r.StartStopCycleCount; Wear=$r.Wear} }")]
    if have("smartctl") and (IS_LINUX or IS_MAC):
        devs = [d.get("Device") for d in report.get("Storage", {}).get("Physical disks", []) if d.get("Device")]
        for dev in devs:
            out = run(["smartctl", "-A", dev])
            hrs = cyc = None
            for line in out.splitlines():
                p = line.split()
                if "Power_On_Hours" in line and len(p) >= 10:
                    hrs = re.match(r"\d+", p[9])
                    hrs = int(hrs.group()) if hrs else None
                elif "Power_Cycle_Count" in line and len(p) >= 10 and p[9].isdigit():
                    cyc = int(p[9])
                elif line.startswith("Power On Hours:"):
                    hrs = int(re.sub(r"\D", "", line.split(":", 1)[1]) or 0)
                elif line.startswith("Power Cycles:"):
                    cyc = int(re.sub(r"\D", "", line.split(":", 1)[1]) or 0)
            disks.append({"Name": dev, "Hours": hrs, "Cycles": cyc})
    got_hours = False
    for d in disks:
        hrs = d.get("Hours")
        if hrs in (None, ""):
            continue
        got_hours = True
        hrs = int(hrs)
        detail = f"{d['Name']}: {hrs:,} hours powered on (~{hrs / 24:.0f} days)"
        if d.get("Cycles"):
            detail += f", {d['Cycles']:,} power cycles"
        if d.get("Wear") not in (None, ""):
            detail += f", wear {d['Wear']}%"
        os_hours = (now - install).total_seconds() / 3600 if install else None
        if os_hours is not None and hrs > os_hours + 200:
            add("Disk usage", detail, 2,
                f"The disk ran ~{(hrs - os_hours):,.0f} hours BEFORE the current OS was installed. "
                "Strong sign it was used before (or the disk came from another PC).")
        elif hrs > 3000:
            add("Disk usage", detail, 1, "The disk has been used a lot. Fine for an old PC, suspicious for a 'new' one.")
        else:
            add("Disk usage", detail, 0, "Low usage - consistent with a new or lightly used disk.")
    if not got_hours:
        add("Disk usage", "Not available", 0,
            "Run as Administrator (Windows) / with sudo + smartmontools (Linux) to read disk power-on hours, "
            "one of the best indicators of previous use.")

    # --- battery ---
    bat = power.get("Battery", {}) if isinstance(power.get("Battery"), dict) else {}
    cycles = bat.get("Cycle count")
    if IS_WIN:
        c = ps("Get-CimInstance -Namespace root/wmi BatteryCycleCount -ErrorAction SilentlyContinue | "
               "Select-Object CycleCount")
        cycles = c[0].get("CycleCount") if c and c[0].get("CycleCount") else cycles
    health = bat.get("Health") or bat.get("Max capacity")
    hp = re.match(r"(\d+)", str(health or ""))
    if hp:
        h = int(hp.group(1))
        add("Battery health", health, 1 if h < 85 else 0,
            "Battery has lost noticeable capacity - it has been used for a long time." if h < 85
            else "Battery capacity is close to new.")
    if str(cycles).isdigit() and int(cycles) > 0:
        cyc = int(cycles)
        add("Battery charge cycles", cyc, 1 if cyc > 100 else 0,
            "Many charge cycles - the laptop has been used before." if cyc > 100 else "Few charge cycles.")

    # --- serial placeholders ---
    for label, val in (("Computer serial", sysi.get("Serial number")), ("Motherboard serial", board.get("Board serial"))):
        if val and str(val).strip().lower() in PLACEHOLDER_SERIALS:
            add(f"{label} is a placeholder", val, 1,
                "Brand PCs always have a real serial. A placeholder means a replaced motherboard, "
                "a custom-built PC, or a re-flashed BIOS.")

    if IS_WIN:
        nt = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
        oa3 = oa3_info()
        win = [p for p in spp_products() if str(p.get("ApplicationID", "")).lower() == WINDOWS_APP_ID]
        chan = str((win[0].get("ProductKeyChannel") or win[0].get("Description") or "") if win else "")
        if oa3.get("OA3xOriginalProductKey"):
            if chan and "oem" not in chan.lower():
                add("Windows license vs. factory key", f"Factory OEM key in BIOS, but Windows uses: {chan}", 1,
                    "Windows was reinstalled with a different license than the one the PC shipped with.")
            else:
                add("Windows license vs. factory key", f"Uses factory OEM license ({chan or 'OEM'})", 0,
                    "Windows still uses the license the PC maker shipped.")
        if re.search(r"volume|kms|gvlk|mak", chan, re.I):
            add("Corporate (volume) license", chan, 1,
                "Volume/KMS licenses are used by companies. Common on ex-office PCs sold as refurbished.")
        texts = {
            "Registered owner": reg_get(nt, "RegisteredOwner"),
            "Registered organization": reg_get(nt, "RegisteredOrganization"),
            "OEM info manufacturer": reg_get(r"SOFTWARE\Microsoft\Windows\CurrentVersion\OEMInformation", "Manufacturer"),
            "OEM info support URL": reg_get(r"SOFTWARE\Microsoft\Windows\CurrentVersion\OEMInformation", "SupportURL"),
            "Windows license name": " ".join(str(p.get("Description", "")) + " " + str(p.get("Name", "")) for p in win),
            "OS name": sysi.get("OS"),
        }
        hits = {k: v for k, v in texts.items() if v and REFURB_WORDS.search(str(v))}
        if hits:
            add("Refurbisher text found", "; ".join(f"{k}: {v}" for k, v in hits.items()), 2,
                "The system contains refurbisher branding / a Microsoft Authorized Refurbisher license.")
        else:
            add("Refurbisher text", "None found", 0, "No refurbisher name in Windows owner / OEM / license info.")
        oem_m = texts["OEM info manufacturer"]
        sys_m = sysi.get("Manufacturer") or ""
        if oem_m and sys_m and oem_m.split()[0].lower() not in sys_m.lower() and sys_m.split()[0].lower() not in oem_m.lower():
            add("OEM branding mismatch", f"Hardware: {sys_m}, Windows branding: {oem_m}", 1,
                "Windows support info was set by a different company than the PC maker (often the refurbisher).")
        # other user accounts / leftovers
        users_dir = os.path.join(os.environ.get("SystemDrive", "C:") + "\\", "Users")
        try:
            ignore = {"public", "default", "default user", "all users", "defaultapppool", "wdagutilityaccount",
                      getpass.getuser().lower()}
            others = [u for u in os.listdir(users_dir)
                      if u.lower() not in ignore and os.path.isdir(os.path.join(users_dir, u))
                      and not u.lower().startswith(("desktop.ini",))]
            add("Other user accounts on disk", ", ".join(others) or "None", 1 if others else 0,
                "Other people's profile folders exist on this PC." if others else "Only your account exists.")
        except OSError:
            pass
        old = os.path.isdir(os.path.join(os.environ.get("SystemDrive", "C:") + "\\", "Windows.old"))
        if old:
            add("Windows.old folder", "Present", 0, "Windows was upgraded or reinstalled over an older copy.")
        cs = ps("Get-CimInstance Win32_ComputerSystem | Select-Object PartOfDomain,Domain")
        enroll = []
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Enrollments", 0,
                                winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
                for i in range(winreg.QueryInfoKey(k)[0]):
                    upn = reg_get("SOFTWARE\\Microsoft\\Enrollments\\" + winreg.EnumKey(k, i), "UPN")
                    if upn:
                        enroll.append(upn)
        except OSError:
            pass
        if (cs and cs[0].get("PartOfDomain")) or enroll:
            add("Company management", f"Domain: {cs[0].get('Domain') if cs else ''} {' '.join(enroll)}".strip(), 1,
                "The PC is joined to a company domain / device management. Expected on a work PC; "
                "on a personal PC it's a leftover from a previous (business) owner.")
    if score == 0:
        verdict = "No signs of previous use found - looks new (or carefully reset)."
    elif score <= 2:
        verdict = "A few signs of previous use or reinstallation - check the details below."
    else:
        verdict = "Likely USED / REFURBISHED - several signs of previous use."
    return {"Verdict": verdict, "Signs found (points)": score, "Checks": checks,
            "Note": "No software can prove 100% whether a PC is refurbished. These are clues; disk power-on "
                    "hours, battery cycles and a mismatched Windows license are the strongest ones. "
                    "Run as Administrator for the most complete result."}


@safe
def antivirus_info():
    """Installed antivirus / security software, its status, and a security rating."""
    info = {}
    score, why, products = 100, [], []

    def cut(points, reason):
        nonlocal score
        score -= points
        why.append(reason)

    if IS_WIN:
        for a in ps("Get-CimInstance -Namespace root/SecurityCenter2 AntiVirusProduct "
                    "-ErrorAction SilentlyContinue | Select-Object displayName,productState,"
                    "pathToSignedProductExe,timestamp"):
            st = a.get("productState") or 0
            enabled = bool(st & 0x1000)            # middle byte 0x10 -> real-time protection on
            outdated = bool(st & 0x10)             # last byte 0x10 -> definitions out of date
            products.append({
                "Name": a.get("displayName"),
                "Real-time protection": OK("On") if enabled else BAD("OFF - not protecting"),
                "Virus definitions": (WARN("Out of date") if outdated else OK("Up to date")) if enabled else "-",
                "State code": f"0x{st:06x}"})
        names = " ".join((p.get("Name") or "").lower() for p in products)
        # Windows Defender detail
        d = ps("Get-MpComputerStatus -ErrorAction SilentlyContinue | Select-Object AMRunningMode,"
               "AntivirusEnabled,RealTimeProtectionEnabled,AntivirusSignatureVersion,"
               "AntivirusSignatureLastUpdated,QuickScanAge,FullScanAge,NISEnabled,"
               "BehaviorMonitorEnabled,IsTamperProtected,AntispywareEnabled")
        if d:
            m = d[0]
            age = m.get("QuickScanAge")
            sig_old = False
            sdate = parse_date(m.get("AntivirusSignatureLastUpdated"))
            if sdate:
                sig_old = (dt.datetime.now() - sdate).days > 7
            info["Windows Defender"] = {
                "Mode": m.get("AMRunningMode"),
                "Antivirus enabled": OK("Yes") if m.get("AntivirusEnabled") else WARN("No (another AV is active)"),
                "Real-time protection": OK("On") if m.get("RealTimeProtectionEnabled") else BAD("OFF"),
                "Tamper protection": OK("On") if m.get("IsTamperProtected") else WARN("Off"),
                "Signature version": m.get("AntivirusSignatureVersion"),
                "Signatures updated": (WARN(str(m.get("AntivirusSignatureLastUpdated")) + " - over a week old")
                                       if sig_old else OK(str(m.get("AntivirusSignatureLastUpdated")))),
                "Last quick scan": f"{age} day(s) ago" if age is not None else None}
        # Threats
        threats = ps("Get-MpThreatDetection -ErrorAction SilentlyContinue | Select-Object -First 20 "
                     "ThreatID,InitialDetectionTime,CurrentThreatExecutionStatusID")
        tnames = ps("Get-MpThreat -ErrorAction SilentlyContinue | Select-Object -First 20 ThreatName,SeverityID")
        if tnames:
            info["Threats detected (history)"] = [BAD(f"{t.get('ThreatName')} (severity {t.get('SeverityID')})")
                                                  for t in tnames]
            cut(10, "malware was detected on this PC in the past")
        else:
            info["Threats detected (history)"] = OK("None recorded")
        # Firewall
        fw = ps("Get-NetFirewallProfile | Select-Object Name,Enabled")
        fwd = {f.get("Name"): (OK("On") if f.get("Enabled") in (1, True) else BAD("OFF")) for f in fw}
        info["Firewall"] = fwd or "Unknown"
        if fw and not all(f.get("Enabled") in (1, True) for f in fw):
            cut(15, "Windows Firewall is OFF for at least one network profile")
        # scoring from products
        if not products:
            cut(45, "no antivirus product is registered with Windows")
        else:
            if not any(BAD_MARK not in p["Real-time protection"] for p in products):
                cut(40, "antivirus real-time protection is turned off")
            if any(WARN_MARK in str(p.get("Virus definitions")) for p in products):
                cut(20, "antivirus virus definitions are out of date")
        info["License / subscription"] = (
            "Windows Defender is free and built in to Windows - no licence needed. "
            "For a paid antivirus, the licence and expiry date are shown inside that antivirus's own app; "
            "Windows does not expose them to other programs, so they can't be listed here."
            if "defender" in names or not products else
            "The licence / expiry of a third-party antivirus is shown inside that antivirus's own app. "
            "Windows does not expose it to other programs, so it can't be listed here.")
    elif IS_LINUX:
        avs = [t for t in ("clamav", "clamscan", "freshclam", "sophos-av", "esets_daemon", "rkhunter", "chkrootkit")
               if have(t)]
        info["Antivirus tools installed"] = avs or "None (antivirus is uncommon and usually optional on Linux)"
        fw = []
        if have("ufw"):
            state = run(["ufw", "status"]).splitlines()[:1]
            on = "inactive" not in " ".join(state).lower()
            fw.append({"ufw": OK("active") if on else WARN("inactive")})
            if not on:
                cut(15, "the ufw firewall is inactive")
        if have("firewall-cmd"):
            fw.append({"firewalld": run(["firewall-cmd", "--state"])})
        info["Firewall"] = fw or "No ufw/firewalld detected"
        if have("getenforce"):
            se = run(["getenforce"])
            info["SELinux"] = OK(se) if se == "Enforcing" else WARN(se)
        app = run(["aa-status", "--enabled"]) if have("aa-status") else ""
        if have("aa-status"):
            info["AppArmor"] = OK("Enabled")
        if not avs:
            why.append("no on-demand antivirus installed (normal for Linux, but worth noting)")
    elif IS_MAC:
        state = run(["/usr/libexec/ApplicationFirewall/socketfilterfw", "--getglobalstate"])
        on = "enabled" in state.lower()
        info["Firewall"] = OK("On") if on else WARN("Off")
        if not on:
            cut(15, "the macOS firewall is off")
        fv = run(["fdesetup", "status"])
        info["FileVault disk encryption"] = OK(fv) if "On" in fv else WARN(fv)
        sip = run(["csrutil", "status"])
        info["System Integrity Protection"] = OK(sip) if "enabled" in sip.lower() else WARN(sip)
        info["Built-in protection"] = "macOS has built-in XProtect / Gatekeeper malware protection."

    if products:
        info["Antivirus products"] = products
    score = max(0, min(100, score))
    if score >= 85:
        rating = OK(f"Good - {score}/100")
    elif score >= 60:
        rating = WARN(f"Fair - {score}/100")
    else:
        rating = BAD(f"Poor - {score}/100")
    stars = "★" * round(score / 20) + "☆" * (5 - round(score / 20))
    out = {"Security rating": rating, "Stars": stars}
    if why:
        out["Why points were lost"] = why
    else:
        out["Why points were lost"] = OK("Nothing - this PC's protection looks fully set up.")
    out.update(info)
    return out


@safe
def health_info(report):
    """Check the collected data for hardware / software problems and flag them in red."""
    checks, problems, warnings = [], 0, 0

    def add(area, item, status, advice=""):
        nonlocal problems, warnings
        s = status_of(status)
        if s == "bad":
            problems += 1
        elif s == "warn":
            warnings += 1
        checks.append({"Area": area, "Check": item, "Status": status, "What to do": advice})

    # ---- disk space ----
    for p in report.get("Storage", {}).get("Partitions / volumes", []):
        used = p.get("Used", "")
        m = re.search(r"\((\d+(?:\.\d+)?)%\)", str(used))
        mount = p.get("Mount") or p.get("Device", "")
        if m:
            pct = float(m.group(1))
            if pct >= 95:
                add("Storage", f"Drive {mount} is {pct:.0f}% full", BAD(f"Almost full ({p.get('Free')} free)"),
                    "Free up space now - a nearly full drive slows the PC and can stop Windows updating.")
            elif pct >= 85:
                add("Storage", f"Drive {mount} is {pct:.0f}% full", WARN(f"Getting full ({p.get('Free')} free)"),
                    "Consider freeing up space soon.")
            else:
                add("Storage", f"Drive {mount} free space", OK(f"{p.get('Free')} free ({pct:.0f}% used)"))

    # ---- disk health / SMART ----
    for d in report.get("Storage", {}).get("Physical disks", []):
        label = d.get("Model") or d.get("Device") or "disk"
        h = str(d.get("Health", "")) + " " + str(d.get("SMART", ""))
        if h.strip():
            if re.search(r"unhealthy|fail|bad|warning|caution", h, re.I):
                add("Storage", f"Disk health: {label}", BAD(h.strip()),
                    "Back up your data immediately - this disk may be failing.")
            elif re.search(r"healthy|pass|ok", h, re.I):
                add("Storage", f"Disk health: {label}", OK(h.strip()))

    # ---- battery wear ----
    bat = report.get("Battery, Power & Sensors", {}).get("Battery", {})
    if isinstance(bat, dict):
        wear = bat.get("Health (wear level)") or bat.get("Health (max capacity)") or bat.get("Health")
        m = re.search(r"(\d+)\s*%", str(wear or ""))
        if m:
            h = int(m.group(1))
            if h < 60:
                add("Battery", "Battery wear", BAD(f"Only {h}% of original capacity"),
                    "The battery is badly worn - consider replacing it.")
            elif h < 80:
                add("Battery", "Battery wear", WARN(f"{h}% of original capacity"),
                    "The battery has aged noticeably.")
            else:
                add("Battery", "Battery wear", OK(f"{h}% of original capacity"))

    # ---- memory pressure ----
    mem = report.get("Memory (RAM)", {})
    m = re.search(r"\((\d+(?:\.\d+)?)%\)", str(mem.get("Used", "")))
    if m and float(m.group(1)) >= 90:
        add("Memory", "RAM usage", WARN(f"{m.group(1)}% used right now"),
            "Memory is nearly full - close some programs or add more RAM.")

    # ---- temperatures ----
    temps = report.get("Battery, Power & Sensors", {}).get("Temperatures", {})
    if isinstance(temps, dict):
        hot = []
        for name, val in temps.items():
            t = re.match(r"(\d+)", str(val))
            if t and int(t.group(1)) >= 90:
                hot.append(f"{name} {val}")
        if hot:
            add("Temperature", "Component temperature", BAD("; ".join(hot)),
                "Running very hot - check the fans and air vents for dust.")

    # ---- CPU usage snapshot ----
    cpu = report.get("Processor (CPU)", {})
    m = re.match(r"([\d.]+)", str(cpu.get("Usage (1s sample)", "")))
    # (informational only, not a problem)

    # ---- security / antivirus ----
    sec = report.get("Antivirus & Security", {})
    rating = sec.get("Security rating")
    if rating:
        add("Security", "Overall security rating", rating,
            "See the Antivirus & Security section for details." if status_of(rating) != "ok" else "")
    fw = sec.get("Firewall")
    if isinstance(fw, dict):
        for prof, state in fw.items():
            if status_of(state) == "bad":
                add("Security", f"Firewall ({prof})", BAD("Off"), "Turn the firewall back on.")

    # ---- Windows activation ----
    act = report.get("System & Operating System", {}).get("Windows activation")
    if act:
        low = str(act).lower()
        activated = ("licensed" in low or "activated" in low) and "not " not in low and "notification" not in low
        if activated:
            add("Windows", "Activation", OK(str(act)))
        else:
            add("Windows", "Activation", WARN(str(act)), "Windows is not fully activated.")

    # ---- device problems (Windows Device Manager yellow-bang) ----
    if IS_WIN:
        bad_dev = ps("Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | "
                     "Where-Object { $_.Status -ne 'OK' -and $_.Status -ne 'Unknown' -and $_.ConfigManagerErrorCode -ne 0 } "
                     "| Select-Object FriendlyName,Status,Class,ConfigManagerErrorCode")
        if bad_dev:
            for d in bad_dev[:30]:
                add("Device", d.get("FriendlyName") or d.get("Class"),
                    BAD(f"Problem (code {d.get('ConfigManagerErrorCode')}, status {d.get('Status')})"),
                    "This device has a driver/hardware problem (yellow mark in Device Manager).")
        else:
            add("Device", "All devices working", OK("No problem devices found"))
        # pending reboot
        import winreg
        pend = False
        for hv, pth in [(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending"),
                        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired")]:
            try:
                winreg.OpenKey(hv, pth).Close()
                pend = True
            except OSError:
                pass
        if pend:
            add("Windows", "Pending restart", WARN("A restart is needed to finish updates"), "Restart the PC.")
    elif IS_LINUX:
        if os.path.exists("/var/run/reboot-required"):
            add("System", "Pending restart", WARN("A restart is required (kernel/library update)"), "Reboot when convenient.")
        deg = [l for l in run(["systemctl", "--failed", "--no-legend", "--plain"]).splitlines() if l.strip()] \
            if have("systemctl") else []
        if deg:
            add("Services", "Failed system services", BAD(f"{len(deg)} failed: " + ", ".join(l.split()[0] for l in deg[:5])),
                "Some background services failed to start.")
        elif have("systemctl"):
            add("Services", "System services", OK("All services healthy"))

    if problems:
        verdict = BAD(f"{problems} problem(s) found" + (f" and {warnings} warning(s)" if warnings else "") +
                      " - see the red items below.")
    elif warnings:
        verdict = WARN(f"{warnings} warning(s) found - see the orange items below. No serious problems.")
    else:
        verdict = OK("No hardware or software problems detected. Everything looks healthy.")
    return {"Overall": verdict, "Problems": problems, "Warnings": warnings, "Checks": checks,
            "Note": "Red = problem to fix, orange = worth a look, green = fine. "
                    "Run as Administrator for the most complete check."}


SECTIONS = {
    "system": ("System & Operating System", system_info),
    "cpu": ("Processor (CPU)", cpu_info),
    "memory": ("Memory (RAM)", memory_info),
    "board": ("Motherboard, BIOS & Security Chip", board_info),
    "gpu": ("Graphics (GPU)", gpu_info),
    "display": ("Monitors", display_info),
    "storage": ("Storage", storage_info),
    "network": ("Network", network_info),
    "wifi": ("Saved Wi-Fi Networks & Passwords", wifi_info),
    "devices": ("Audio, USB & Other Devices", audio_usb_info),
    "power": ("Battery, Power & Sensors", power_sensors_info),
    "antivirus": ("Antivirus & Security", antivirus_info),
    "software": ("Software", software_info),
    "licenses": ("Licenses, Product Keys & Serial Numbers", licenses_info),
    "refurb": ("Refurbished / Used Check", refurb_info),
    "health": ("System Health Check (problems in red)", health_info),
}
NEEDS_REPORT = {"licenses", "refurb", "health"}


def collect(selected, full_software=True, verbose=True):
    report = {}
    for key, (title, fn) in SECTIONS.items():
        if selected and key not in selected:
            continue
        if verbose:
            print(f"  collecting {title} ...", file=sys.stderr)
        if key == "software":
            data = fn(full_software)
        elif key in NEEDS_REPORT:
            data = fn(report)
        else:
            data = fn()
        report[title] = clean(data)
    # put the summary sections first so they're easy to find
    order = [SECTIONS[k][0] for k in ("health", "refurb", "antivirus", "licenses") if SECTIONS[k][0] in report]
    return {**{t: report[t] for t in order}, **{t: v for t, v in report.items() if t not in order}}


# --------------------------------------------------------------------------- #
# output
# --------------------------------------------------------------------------- #
def fmt_val(v):
    if isinstance(v, bool):
        return "Yes" if v else "No"
    return str(v)


def print_text(report, max_list=40):
    width = shutil.get_terminal_size((100, 20)).columns
    color = sys.stdout.isatty()
    ansi = {"bad": "\033[91m", "warn": "\033[93m", "ok": "\033[92m"}

    def col(v):
        s = fmt_val(v)
        st = status_of(v)
        return f"{ansi[st]}{s}\033[0m" if color and st else s

    def emit(obj, indent=0):
        pad = "  " * indent
        if isinstance(obj, dict):
            for k, v in obj.items():
                if isinstance(v, (dict, list)):
                    print(f"{pad}{k}:")
                    emit(v, indent + 1)
                else:
                    print(f"{pad}{k:<28} {col(v)}")
        elif isinstance(obj, list):
            for i, item in enumerate(obj):
                if i >= max_list:
                    print(f"{pad}... and {len(obj) - max_list} more (use --html or --json for the full list)")
                    break
                if isinstance(item, dict):
                    if (all(not isinstance(x, (dict, list)) for x in item.values()) and len(item) <= 4
                            and len(" | ".join(map(str, item.values()))) <= 110):
                        print(f"{pad}- " + " | ".join(col(x) for x in item.values()))
                    else:
                        print(f"{pad}-")
                        emit(item, indent + 1)
                else:
                    print(f"{pad}- {col(item)}")
        else:
            print(f"{pad}{col(obj)}")
    for title, data in report.items():
        print("\n" + "=" * min(width, 80))
        print(f" {title}")
        print("=" * min(width, 80))
        emit(data if data else "(no data)")


def to_html(report):
    cls = {"bad": "bad", "warn": "warn", "ok": "ok"}
    def e(s):
        txt = html.escape(fmt_val(s))
        st = status_of(s)
        return f"<span class='{cls[st]}'>{txt}</span>" if st else txt
    def render(obj):
        if isinstance(obj, dict):
            rows = "".join(f"<tr class='{cls.get(status_of(v),'')}'><th>{html.escape(fmt_val(k))}</th>"
                           f"<td>{render(v)}</td></tr>" for k, v in obj.items())
            return f"<table class='kv'>{rows}</table>"
        if isinstance(obj, list):
            if obj and all(isinstance(x, dict) for x in obj):
                cols = []
                for x in obj:
                    cols += [c for c in x if c not in cols]
                head = "".join(f"<th>{html.escape(str(c))}</th>" for c in cols)
                body = ""
                for x in obj:
                    rst = next((s for s in ("bad", "warn") if any(status_of(v) == s for v in x.values())), "")
                    body += f"<tr class='{cls.get(rst,'')}'>" + "".join(
                        f"<td>{render(x.get(c, ''))}</td>" for c in cols) + "</tr>"
                filt = "<input class='filter' placeholder='Filter...' oninput='f(this)'>" if len(obj) > 15 else ""
                return f"{filt}<table class='grid'><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"
            return "<ul>" + "".join(f"<li>{render(x)}</li>" for x in obj) + "</ul>"
        return e(obj)
    def section_class(d):
        blob = json.dumps(d, default=str, ensure_ascii=False)
        return "has-bad" if BAD_MARK in blob else "has-warn" if WARN_MARK in blob else ""
    host = report.get("System & Operating System", {}).get("Hostname", socket.gethostname())
    nav = "".join(f"<a class='{section_class(d)}' href='#s{i}'>{html.escape(t)}</a>"
                  for i, (t, d) in enumerate(report.items()))
    secs = "".join(f"<section id='s{i}' class='{section_class(d)}'><h2>{html.escape(t)}</h2>"
                   f"{render(d) if d else '<p>(no data)</p>'}</section>"
                   for i, (t, d) in enumerate(report.items()))
    return f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>PC Report - {html.escape(host)}</title><style>
:root{{--bg:#f6f7f9;--card:#fff;--fg:#1d2330;--mut:#5b6474;--line:#e3e6eb;--acc:#2563eb}}
@media (prefers-color-scheme:dark){{:root{{--bg:#12151b;--card:#1b2029;--fg:#e6e9ef;--mut:#9aa3b2;--line:#2b3240;--acc:#60a5fa}}}}
body{{margin:0;font:14px/1.45 system-ui,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--fg)}}
header{{padding:20px 16px 8px;max-width:1200px;margin:auto}} h1{{margin:0 0 4px;font-size:22px}}
header p{{margin:0;color:var(--mut)}}
nav{{position:sticky;top:0;background:var(--bg);padding:8px 16px;display:flex;gap:6px;flex-wrap:wrap;
max-width:1200px;margin:auto;border-bottom:1px solid var(--line);z-index:1}}
nav a{{color:var(--acc);text-decoration:none;padding:3px 8px;border:1px solid var(--line);border-radius:6px;font-size:13px}}
main{{max-width:1200px;margin:auto;padding:8px 16px 40px}}
section{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin:14px 0;overflow-x:auto}}
h2{{margin:0 0 10px;font-size:17px}} table{{border-collapse:collapse;width:100%}}
th,td{{text-align:left;vertical-align:top;padding:5px 8px;border-bottom:1px solid var(--line);word-break:break-word}}
.kv>tbody>tr>th{{width:230px;color:var(--mut);font-weight:500}} .grid th{{background:var(--bg);font-weight:600}}
td table{{margin:0}} ul{{margin:0;padding-left:18px}}
.filter{{margin:4px 0 8px;padding:6px 8px;width:260px;max-width:100%;border:1px solid var(--line);
border-radius:6px;background:var(--bg);color:var(--fg)}}
.bad{{color:#c0271b;font-weight:600}} .warn{{color:#a66300;font-weight:600}} .ok{{color:#1a7f37}}
@media (prefers-color-scheme:dark){{:root:not([data-theme=light]) .bad{{color:#ff6b5e}}
:root:not([data-theme=light]) .warn{{color:#f5b547}} :root:not([data-theme=light]) .ok{{color:#4ac46a}}}}
tr.bad>td,tr.bad>th{{background:rgba(192,39,27,.08)}} tr.warn>td,tr.warn>th{{background:rgba(166,99,0,.08)}}
section.has-bad{{border-left:4px solid #c0271b}} section.has-warn{{border-left:4px solid #a66300}}
nav a.has-bad{{border-color:#c0271b;color:#c0271b}} nav a.has-warn{{border-color:#a66300;color:#a66300}}
.hrow{{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap}}
.btn{{cursor:pointer;background:var(--acc);color:#fff;border:0;border-radius:7px;padding:9px 16px;
font-size:14px;font-weight:600;white-space:nowrap}} .btn:hover{{filter:brightness(1.08)}}
.printonly{{display:none}}
/* ---- A4 portrait print layout ---- */
@page{{size:A4 portrait;margin:12mm}}
@media print{{
  :root{{--bg:#fff;--card:#fff;--fg:#000;--mut:#333;--line:#bbb}}
  *{{-webkit-print-color-adjust:exact;print-color-adjust:exact}}
  html,body{{background:#fff;color:#000;font-size:10.5px}}
  .noprint{{display:none!important}} .printonly{{display:block;text-align:center;color:#666;font-size:9px;margin-top:8px}}
  header,main{{max-width:none;margin:0;padding:0}}
  h1{{font-size:18px}} h2{{font-size:13px;break-after:avoid}}
  section{{break-inside:avoid;border:1px solid #ccc;border-radius:6px;margin:0 0 8px;padding:8px 10px;overflow:visible}}
  section.has-bad{{border-left:4px solid #c0271b}} section.has-warn{{border-left:4px solid #a66300}}
  table{{width:100%}} tr,li{{break-inside:avoid}} thead{{display:table-header-group}}
  th,td{{padding:3px 6px}} .kv>tbody>tr>th{{width:34%}}
  .bad{{color:#c0271b!important}} .warn{{color:#a66300!important}} .ok{{color:#1a7f37!important}}
  a[href^="#"]{{color:#000;text-decoration:none}}
}}
</style></head><body>
<header><div class="hrow"><div><h1>PC Report: {html.escape(host)}</h1>
<p>Generated {dt.datetime.now():%Y-%m-%d %H:%M:%S} by pcinfo</p></div>
<button class="btn noprint" onclick="window.print()">🖨 Print / Save as PDF</button></div></header>
<nav class="noprint">{nav}</nav><main>{secs}</main>
<footer class="printonly">PC Report for {html.escape(host)} — generated {dt.datetime.now():%Y-%m-%d %H:%M} by pcinfo</footer>
<script>function f(i){{const q=i.value.toLowerCase();i.nextElementSibling.querySelectorAll('tbody tr')
.forEach(r=>r.style.display=r.textContent.toLowerCase().includes(q)?'':'none')}}</script>
</body></html>"""


def main():
    ap = argparse.ArgumentParser(description="Collect detailed PC hardware & software information.")
    ap.add_argument("--html", metavar="FILE", help="save an HTML report")
    ap.add_argument("--json", metavar="FILE", help="save a JSON report")
    ap.add_argument("--section", action="append", choices=list(SECTIONS),
                    help="only collect these sections (repeatable)")
    ap.add_argument("--no-software", action="store_true",
                    help="skip installed apps & drivers list (faster)")
    ap.add_argument("--quiet", action="store_true", help="don't print the report to the terminal")
    ap.add_argument("--open", action="store_true", help="open the HTML report in the browser when done")
    args = ap.parse_args()

    for stream in (sys.stdout, sys.stderr):  # never crash on odd characters in app names
        try:
            stream.reconfigure(errors="replace", encoding="utf-8")
        except Exception:
            pass
    if IS_WIN:  # turn on ANSI colours in the Windows console
        try:
            import ctypes
            h = ctypes.windll.kernel32.GetStdHandle(-11)
            mode = ctypes.c_uint32()
            ctypes.windll.kernel32.GetConsoleMode(h, ctypes.byref(mode))
            ctypes.windll.kernel32.SetConsoleMode(h, mode.value | 0x0004)
        except Exception:
            pass

    print(f"pcinfo - scanning {socket.gethostname()} ({OS})", file=sys.stderr)
    if not psutil:
        print("  tip: 'pip install psutil' adds CPU usage, disks, network, sensors and processes.", file=sys.stderr)
    if not is_admin():
        print("  tip: run as Administrator / sudo for RAM module, serial and SMART details.", file=sys.stderr)

    report = collect(args.section, full_software=not args.no_software)

    if not args.quiet:
        print_text(report)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, default=str)
        print(f"\nJSON report saved to {os.path.abspath(args.json)}", file=sys.stderr)
    if args.html:
        with open(args.html, "w", encoding="utf-8") as f:
            f.write(to_html(report))
        print(f"HTML report saved to {os.path.abspath(args.html)}", file=sys.stderr)
        if args.open:
            try:
                if IS_WIN:
                    os.startfile(os.path.abspath(args.html))
                else:
                    webbrowser.open("file://" + os.path.abspath(args.html))
            except Exception:
                pass


if __name__ == "__main__":
    main()
