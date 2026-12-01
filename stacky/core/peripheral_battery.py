"""peripheral_battery.py - 外设电量快照：零常驻、零落盘、零第三方 Python 依赖。

双数据源：
1. PnP 属性 DEVPKEY_Device_BatteryLevel（纯 ctypes SetupAPI）— 系统已上报的蓝牙设备；
2. 可选外部探针 `--once` — 接收器类设备（路径由配置给出，缺失则静默跳过）。

两源按设备清单归并；读不到的设备保留条目并标「未上报」，绝不编造数值。
"""

import ctypes
import os
import re
import subprocess
import time
from ctypes import wintypes
from typing import Dict, List, Optional

from stacky.paths import ROOT

# 用户的外设清单。match 用于把探针输出的名称映射回具体设备。
DEVICES = [
    {"key": "earbuds_oppo", "label": "OPPO Enco Free4", "kind": "蓝牙耳机",
     "match": ("enco", "free4")},
    {"key": "headset_mchose", "label": "迈从 V9 Pro", "kind": "头戴耳机",
     "match": ("mchose", "v9"), "via": "probe"},
    {"key": "mouse_atk", "label": "ATK X1 大师版", "kind": "鼠标",
     "match": ("atk", "x1", "vxe"), "via": "probe"},
    {"key": "mouse_g502", "label": "罗技 G502 X 无线", "kind": "鼠标",
     "match": ("g502", "lightspeed", "logi"), "via": "probe"},
    {"key": "keyboard_akko", "label": "Akko 5075 V5 TMR", "kind": "键盘",
     "match": ("akko", "5075", "tmr"),
     # 厂商自定义 feature report：VID/PID、电量字节下标、report 长度（含 report id）。
     "feature": ("38ee", "0000", 2, 65)},
]

DEFAULT_PROBE = os.path.join(ROOT, "bin", "battery-probe.exe")
PROBE_TIMEOUT = 12  # 首次冷扫要枚举 USB HID，5 秒会漏设备

_LINE = re.compile(r"^\s*(\w+)\s+(.+?)\s+(\d{1,3})%\s+\[([^\]]+)\]", re.M)

# 无线设备休眠时探针会间歇漏读；进程内记住最后一次成功读数，不落盘。
_LAST_GOOD: Dict[str, Dict] = {}
_LAST_RETRY_AT = 0.0
RETRY_COOLDOWN = 300.0  # 单次探针约 7-8 秒，补读不跟着每次刷新重复跑


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]


class DEVPROPKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]


class SP_DEVINFO_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("ClassGuid", GUID),
                ("DevInst", wintypes.DWORD), ("Reserved", ctypes.c_void_p)]


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("InterfaceClassGuid", GUID),
                ("Flags", wintypes.DWORD), ("Reserved", ctypes.c_void_p)]


class SP_DEVICE_INTERFACE_DETAIL_DATA_W(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("DevicePath", wintypes.WCHAR * 1)]


# GUID_DEVINTERFACE_HID
_HID_INTERFACE_GUID = GUID(
    0x4D1E55B2, 0xF16F, 0x11CF,
    (ctypes.c_ubyte * 8)(0x88, 0xCB, 0x00, 0x11, 0x11, 0x00, 0x00, 0x30))


# fmtid 104EA319-6EE2-4701-BD47-8DDBF425BBE5, pid 2
# DEVPROP_TYPE_BYTE (0x3)，值为 0-100 的百分比。
_BATTERY_KEY = DEVPROPKEY(
    GUID(0x104EA319, 0x6EE2, 0x4701,
         (ctypes.c_ubyte * 8)(0xBD, 0x47, 0x8D, 0xDB, 0xF4, 0x25, 0xBB, 0xE5)), 2)


def _setupapi():
    api = ctypes.WinDLL("setupapi", use_last_error=True)
    # 第一个参数既能传 None（全部设备），也能传 HID 接口 GUID 指针。
    api.SetupDiGetClassDevsW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p,
                                        wintypes.HWND, wintypes.DWORD]
    api.SetupDiGetClassDevsW.restype = wintypes.HANDLE
    api.SetupDiEnumDeviceInterfaces.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(SP_DEVICE_INTERFACE_DATA)]
    api.SetupDiEnumDeviceInterfaces.restype = wintypes.BOOL
    api.SetupDiGetDeviceInterfaceDetailW.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA), ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    api.SetupDiGetDeviceInterfaceDetailW.restype = wintypes.BOOL
    api.SetupDiEnumDeviceInfo.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                          ctypes.POINTER(SP_DEVINFO_DATA)]
    api.SetupDiEnumDeviceInfo.restype = wintypes.BOOL
    api.SetupDiGetDevicePropertyW.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(SP_DEVINFO_DATA),
        ctypes.POINTER(DEVPROPKEY), ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.DWORD]
    api.SetupDiGetDevicePropertyW.restype = wintypes.BOOL
    api.SetupDiGetDeviceRegistryPropertyW.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(SP_DEVINFO_DATA), wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD)]
    api.SetupDiGetDeviceRegistryPropertyW.restype = wintypes.BOOL
    api.SetupDiDestroyDeviceInfoList.argtypes = [wintypes.HANDLE]
    api.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL
    return api


def read_pnp() -> List[Dict]:
    """读系统已上报电量的 PnP 设备；不写盘、不起子进程。"""
    if os.name != "nt":
        return []
    try:
        api = _setupapi()
        handle = api.SetupDiGetClassDevsW(None, None, None, 2 | 4)  # PRESENT | ALLCLASSES
        if not handle or handle == wintypes.HANDLE(-1).value:
            return []
        out = []
        info = SP_DEVINFO_DATA()
        info.cbSize = ctypes.sizeof(SP_DEVINFO_DATA)
        idx = 0
        while api.SetupDiEnumDeviceInfo(handle, idx, ctypes.byref(info)):
            buf = (ctypes.c_ubyte * 16)()
            prop_type = wintypes.DWORD()
            needed = wintypes.DWORD()
            if api.SetupDiGetDevicePropertyW(handle, ctypes.byref(info),
                                            ctypes.byref(_BATTERY_KEY),
                                            ctypes.byref(prop_type), buf, 16,
                                            ctypes.byref(needed), 0):
                name_buf = (ctypes.c_wchar * 256)()
                name_needed = wintypes.DWORD()
                api.SetupDiGetDeviceRegistryPropertyW(handle, ctypes.byref(info), 0,
                                                     None, name_buf, 512,
                                                     ctypes.byref(name_needed))
                size = min(needed.value or 1, 4)
                percent = int.from_bytes(bytes(buf[:size]), "little", signed=False)
                if 0 <= percent <= 100:
                    out.append({"name": name_buf.value or "蓝牙设备",
                                "percent": percent, "source": "pnp"})
            idx += 1
        api.SetupDiDestroyDeviceInfoList(handle)
        return out
    except Exception:
        return []


def read_hid_feature(vid: str, pid: str, value_index: int = 2,
                     report_len: int = 65) -> Optional[int]:
    """读指定 USB HID 设备的厂商 feature report，取其中的电量字节。

    部分键盘/接收器不用标准 Battery Strength 字段，电量藏在 vendor page 的
    feature report 里。逐个接口尝试，只有读到 0-100 的值才返回，否则 None。
    """
    if os.name != "nt":
        return None
    try:
        api = _setupapi()
        hid = ctypes.WinDLL("hid", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        hid.HidD_GetFeature.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
        hid.HidD_GetFeature.restype = wintypes.BOOL
        kernel32.CreateFileW.argtypes = [
            ctypes.c_wchar_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
            wintypes.DWORD, wintypes.DWORD, wintypes.HWND]
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

        devinfo = api.SetupDiGetClassDevsW(ctypes.byref(_HID_INTERFACE_GUID),
                                          None, None, 0x12)
        if not devinfo or devinfo == wintypes.HANDLE(-1).value:
            return None
        iface = SP_DEVICE_INTERFACE_DATA()
        iface.cbSize = ctypes.sizeof(SP_DEVICE_INTERFACE_DATA)
        idx = 0
        result = None
        while api.SetupDiEnumDeviceInterfaces(devinfo, None,
                                              ctypes.byref(_HID_INTERFACE_GUID),
                                              idx, ctypes.byref(iface)):
            buf = ctypes.create_unicode_buffer(512)
            needed = wintypes.DWORD()
            detail = ctypes.cast(buf, ctypes.POINTER(SP_DEVICE_INTERFACE_DETAIL_DATA_W)).contents
            detail.cbSize = ctypes.sizeof(SP_DEVICE_INTERFACE_DETAIL_DATA_W)
            if api.SetupDiGetDeviceInterfaceDetailW(devinfo, ctypes.byref(iface),
                                                    buf, 1024, ctypes.byref(needed), None):
                path = ctypes.wstring_at(ctypes.addressof(buf) + 4).lower()
                if f"vid_{vid}" in path and f"pid_{pid}" in path:
                    handle = kernel32.CreateFileW(path, 0xC0000000, 3, None, 3, 0x80, None)
                    if handle and handle != wintypes.HANDLE(-1).value:
                        report = (ctypes.c_ubyte * report_len)()
                        if (hid.HidD_GetFeature(handle, report, report_len)
                                and value_index < report_len):
                            value = int(report[value_index])
                            if 0 <= value <= 100:
                                result = value
                        kernel32.CloseHandle(handle)
                        if result is not None:
                            break
            idx += 1
        api.SetupDiDestroyDeviceInfoList(devinfo)
        return result
    except Exception:
        return None


def read_probe(exe_path: Optional[str] = None) -> List[Dict]:
    """低频调用外部探针 `--once`；缺失/超时/无输出一律返回空。"""
    path = exe_path or DEFAULT_PROBE
    if not path or not os.path.isfile(path) or os.name != "nt":
        return []
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run([path, "--once"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace",
                             timeout=PROBE_TIMEOUT, creationflags=flags)
        text = (res.stdout or "") + "\n" + (res.stderr or "")
    except Exception:
        return []
    out = []
    seen = set()
    for kind, name, pct, source_id in _LINE.findall(text):
        if source_id in seen:
            continue
        seen.add(source_id)
        out.append({"name": name.strip(), "percent": int(pct),
                    "source": "probe", "kind": kind.strip()})
    return out


def _match_key(text: str) -> Optional[str]:
    low = (text or "").lower()
    for dev in DEVICES:
        if any(word in low for word in dev["match"]):
            return dev["key"]
    return None


def _apply_probe(rows: Dict[str, Dict], items: List[Dict]) -> None:
    for r in items:
        key = _match_key(r["name"])
        if key and rows[key]["percent"] is None:
            rows[key]["percent"] = r["percent"]
            rows[key]["source"] = r["source"]


def _probe_missing(rows: Dict[str, Dict]) -> bool:
    return any(rows[dev["key"]]["percent"] is None for dev in DEVICES
               if dev.get("via") == "probe")


def _finalize_rows(rows: Dict[str, Dict], low_threshold: int) -> List[Dict]:
    for key, row in rows.items():
        row["stale"] = False
        if row["percent"] is not None and row["percent"] > 0:
            _LAST_GOOD[key] = {"percent": row["percent"],
                               "source": row["source"], "at": time.time()}
        elif key in _LAST_GOOD:
            row["percent"] = _LAST_GOOD[key]["percent"]
            row["source"] = _LAST_GOOD[key]["source"]
            row["stale"] = True
        row["low"] = row["percent"] is not None and row["percent"] <= low_threshold
    return list(rows.values())


def _fill_fast_sources(rows: Dict[str, Dict]) -> None:
    """毫秒级快源：系统 PnP 电量 + 厂商 HID feature report。"""
    for r in read_pnp():
        key = _match_key(r["name"])
        if key and rows[key]["percent"] is None:
            rows[key]["percent"] = r["percent"]
            rows[key]["source"] = r["source"]

    for dev in DEVICES:
        spec = dev.get("feature")
        if not spec or rows[dev["key"]]["percent"] is not None:
            continue
        value = read_hid_feature(*spec)
        if value is None:
            continue
        if value == 0:
            # 有线供电时厂商 report 把电池字节置 0，这不是 0% 电量。
            rows[dev["key"]]["wired"] = True
        else:
            rows[dev["key"]]["percent"] = value
            rows[dev["key"]]["source"] = "hid"


def snapshot_fast(low_threshold: int = 20) -> List[Dict]:
    """仅读取毫秒级本地快源（PnP + HID feature），用于首屏秒出，不等待外部探针。"""
    rows = {dev["key"]: {"key": dev["key"], "label": dev["label"],
                         "kind": dev["kind"], "percent": None,
                         "source": None, "low": False, "wired": False}
            for dev in DEVICES}
    _fill_fast_sources(rows)
    return _finalize_rows(rows, low_threshold)


def snapshot(exe_path: Optional[str] = None,
             low_threshold: int = 20,
             retry_probe: bool = False) -> List[Dict]:
    """返回五台设备的电量状态；未上报的保留条目、percent=None。

    默认不做同步二次补扫（单次探针已需 6-8 秒，二次补扫会让等待翻倍到 15+ 秒）。
    """
    rows = {dev["key"]: {"key": dev["key"], "label": dev["label"],
                         "kind": dev["kind"], "percent": None,
                         "source": None, "low": False, "wired": False}
            for dev in DEVICES}

    first = read_probe(exe_path)
    _apply_probe(rows, first)
    global _LAST_RETRY_AT
    if retry_probe and first and _probe_missing(rows):
        now = time.time()
        if now - _LAST_RETRY_AT >= RETRY_COOLDOWN:
            _LAST_RETRY_AT = now
            _apply_probe(rows, read_probe(exe_path))

    _fill_fast_sources(rows)
    return _finalize_rows(rows, low_threshold)
