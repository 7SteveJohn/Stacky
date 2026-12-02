"""battery_protocols.py - 原生外设电量协议扩展模块（纯 ctypes 原创实现，零子进程、零句柄泄漏）。

采用插件式 Provider 注册表架构，每个协议独立隔离、所有 Win32 HANDLE/EVENT 均由
try/finally 严格释放，彻底杜绝外部探针僵尸进程与内存泄漏。

内置通用协议：
1. BluetoothPnPProvider      — 所有标准蓝牙外设（严格校验 BluetoothAPIs.dll fConnected=True）
2. LogitechHidppProvider     — 罗技 Lightspeed / Bolt / Unifying 2.4G 鼠标与键盘（HID++ 2.0 四重帧校验）
3. SystemBatteryProvider     — Windows 笔记本 / UPS 本机电池（GetSystemPowerStatus）
"""

import ctypes
import os
import re
import time
from ctypes import wintypes
from typing import Callable, Dict, List, Optional

# ---------------------------------------------------------------------------
# Win32 结构体与基础句柄工具
# ---------------------------------------------------------------------------

class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]


class _DEVPROPKEY(ctypes.Structure):
    _fields_ = [("fmtid", _GUID), ("pid", wintypes.DWORD)]


class _SP_DEVINFO_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("ClassGuid", _GUID),
                ("DevInst", wintypes.DWORD), ("Reserved", ctypes.c_void_p)]


class _SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("InterfaceClassGuid", _GUID),
                ("Flags", wintypes.DWORD), ("Reserved", ctypes.c_void_p)]


class _SP_DEVICE_INTERFACE_DETAIL_DATA_W(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("DevicePath", wintypes.WCHAR * 1)]


class _OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_void_p),
        ("InternalHigh", ctypes.c_void_p),
        ("Offset", wintypes.DWORD),
        ("OffsetHigh", wintypes.DWORD),
        ("hEvent", wintypes.HANDLE),
    ]


class _HIDP_CAPS(ctypes.Structure):
    _fields_ = [
        ("Usage", wintypes.USHORT), ("UsagePage", wintypes.USHORT),
        ("InputReportByteLength", wintypes.USHORT), ("OutputReportByteLength", wintypes.USHORT),
        ("FeatureReportByteLength", wintypes.USHORT), ("Reserved", wintypes.USHORT * 17),
        ("NumberLinkCollectionNodes", wintypes.USHORT), ("NumberInputButtonCaps", wintypes.USHORT),
        ("NumberInputValueCaps", wintypes.USHORT), ("NumberInputDataIndices", wintypes.USHORT),
        ("NumberOutputButtonCaps", wintypes.USHORT), ("NumberOutputValueCaps", wintypes.USHORT),
        ("NumberOutputDataIndices", wintypes.USHORT), ("NumberFeatureButtonCaps", wintypes.USHORT),
        ("NumberFeatureValueCaps", wintypes.USHORT), ("NumberFeatureDataIndices", wintypes.USHORT),
    ]


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


class _SYSTEMTIME(ctypes.Structure):
    _fields_ = [("wYear", wintypes.WORD), ("wMonth", wintypes.WORD), ("wDayOfWeek", wintypes.WORD),
                ("wDay", wintypes.WORD), ("wHour", wintypes.WORD), ("wMinute", wintypes.WORD),
                ("wSecond", wintypes.WORD), ("wMilliseconds", wintypes.WORD)]


class _BLUETOOTH_DEVICE_SEARCH_PARAMS(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("fReturnAuthenticated", wintypes.BOOL),
                ("fReturnRemembered", wintypes.BOOL), ("fReturnUnknown", wintypes.BOOL),
                ("fReturnConnected", wintypes.BOOL), ("fIssueInquiry", wintypes.BOOL),
                ("cTimeoutMultiplier", ctypes.c_ubyte), ("hRadio", wintypes.HANDLE)]


class _BLUETOOTH_DEVICE_INFO(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("Address", ctypes.c_uint64),
                ("ulClassofDevice", wintypes.ULONG), ("fConnected", wintypes.BOOL),
                ("fRemembered", wintypes.BOOL), ("fAuthenticated", wintypes.BOOL),
                ("stLastSeen", _SYSTEMTIME), ("stLastUsed", _SYSTEMTIME),
                ("szName", wintypes.WCHAR * 248)]


_HID_INTERFACE_GUID = _GUID(
    0x4D1E55B2, 0xF16F, 0x11CF,
    (ctypes.c_ubyte * 8)(0x88, 0xCB, 0x00, 0x11, 0x11, 0x00, 0x00, 0x30))

_BATTERY_KEY = _DEVPROPKEY(
    _GUID(0x104EA319, 0x6EE2, 0x4701,
          (ctypes.c_ubyte * 8)(0xBD, 0x47, 0x8D, 0xDB, 0xF4, 0x25, 0xBB, 0xE5)), 2)

_NOISE_SUFFIX = re.compile(
    r"\s*(?:Hands-Free(?:\s*AG)?(?:\s*Audio)?|Avrcp\s*Transport|Stereo|LE\s*Audio|"
    r"Bluetooth\s*LE\s*Generic\s*Attribute\s*Service|HID-compliant\s+.*)$",
    re.I,
)


def clean_device_name(raw_name: str) -> str:
    name = (raw_name or "").strip()
    if not name:
        return "蓝牙外设"
    cleaned = _NOISE_SUFFIX.sub("", name).strip(" -·_")
    return cleaned or name


def normalize_device_key(name: str) -> str:
    low = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", (name or "").lower())
    return low or "unknown_device"


def _setupapi():
    api = ctypes.WinDLL("setupapi", use_last_error=True)
    api.SetupDiGetClassDevsW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p,
                                        wintypes.HWND, wintypes.DWORD]
    api.SetupDiGetClassDevsW.restype = wintypes.HANDLE
    api.SetupDiEnumDeviceInterfaces.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(_SP_DEVICE_INTERFACE_DATA)]
    api.SetupDiEnumDeviceInterfaces.restype = wintypes.BOOL
    api.SetupDiGetDeviceInterfaceDetailW.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(_SP_DEVICE_INTERFACE_DATA), ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    api.SetupDiGetDeviceInterfaceDetailW.restype = wintypes.BOOL
    api.SetupDiEnumDeviceInfo.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                          ctypes.POINTER(_SP_DEVINFO_DATA)]
    api.SetupDiEnumDeviceInfo.restype = wintypes.BOOL
    api.SetupDiGetDevicePropertyW.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(_SP_DEVINFO_DATA),
        ctypes.POINTER(_DEVPROPKEY), ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.DWORD]
    api.SetupDiGetDevicePropertyW.restype = wintypes.BOOL
    api.SetupDiGetDeviceRegistryPropertyW.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(_SP_DEVINFO_DATA), wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD)]
    api.SetupDiGetDeviceRegistryPropertyW.restype = wintypes.BOOL
    api.SetupDiDestroyDeviceInfoList.argtypes = [wintypes.HANDLE]
    api.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL
    return api


# ---------------------------------------------------------------------------
# Provider 1: Windows 原生蓝牙 PnP（严格校验 fConnected=True）
# ---------------------------------------------------------------------------

def get_disconnected_bluetooth_keys() -> set:
    if os.name != "nt":
        return set()
    disconnected, connected = set(), set()
    try:
        bth = ctypes.WinDLL("BluetoothAPIs.dll", use_last_error=True)
        bth.BluetoothFindFirstDevice.argtypes = [
            ctypes.POINTER(_BLUETOOTH_DEVICE_SEARCH_PARAMS),
            ctypes.POINTER(_BLUETOOTH_DEVICE_INFO),
        ]
        bth.BluetoothFindFirstDevice.restype = wintypes.HANDLE
        bth.BluetoothFindNextDevice.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(_BLUETOOTH_DEVICE_INFO),
        ]
        bth.BluetoothFindNextDevice.restype = wintypes.BOOL
        bth.BluetoothFindDeviceClose.argtypes = [wintypes.HANDLE]
        bth.BluetoothFindDeviceClose.restype = wintypes.BOOL

        sp = _BLUETOOTH_DEVICE_SEARCH_PARAMS(
            dwSize=ctypes.sizeof(_BLUETOOTH_DEVICE_SEARCH_PARAMS),
            fReturnAuthenticated=True, fReturnRemembered=True, fReturnConnected=True,
        )
        di = _BLUETOOTH_DEVICE_INFO(dwSize=ctypes.sizeof(_BLUETOOTH_DEVICE_INFO))
        h = bth.BluetoothFindFirstDevice(ctypes.byref(sp), ctypes.byref(di))
        if h:
            try:
                while True:
                    norm = normalize_device_key(clean_device_name(di.szName))
                    if norm and norm != "unknown_device":
                        (connected if di.fConnected else disconnected).add(norm)
                    if not bth.BluetoothFindNextDevice(h, ctypes.byref(di)):
                        break
            finally:
                bth.BluetoothFindDeviceClose(h)
    except Exception:
        return set()
    return disconnected - connected


def read_bluetooth_pnp() -> List[Dict]:
    if os.name != "nt":
        return []
    out: List[Dict] = []
    disconnected_bt = get_disconnected_bluetooth_keys()
    try:
        api = _setupapi()
        handle = api.SetupDiGetClassDevsW(None, None, None, 2 | 4)
        if not handle or handle == wintypes.HANDLE(-1).value:
            return []
        try:
            info = _SP_DEVINFO_DATA(cbSize=ctypes.sizeof(_SP_DEVINFO_DATA))
            idx = 0
            while api.SetupDiEnumDeviceInfo(handle, idx, ctypes.byref(info)):
                idx += 1
                buf = (ctypes.c_ubyte * 16)()
                prop_type, needed = wintypes.DWORD(), wintypes.DWORD()
                if not api.SetupDiGetDevicePropertyW(
                    handle, ctypes.byref(info), ctypes.byref(_BATTERY_KEY),
                    ctypes.byref(prop_type), buf, 16, ctypes.byref(needed), 0
                ):
                    continue
                name_buf = (ctypes.c_wchar * 256)()
                name_needed = wintypes.DWORD()
                got = api.SetupDiGetDeviceRegistryPropertyW(
                    handle, ctypes.byref(info), 12, None, name_buf, 512, ctypes.byref(name_needed))
                raw_name = name_buf.value.strip() if got else ""
                if not raw_name:
                    api.SetupDiGetDeviceRegistryPropertyW(
                        handle, ctypes.byref(info), 0, None, name_buf, 512, ctypes.byref(name_needed))
                    raw_name = name_buf.value.strip()
                size = min(needed.value or 1, 4)
                pct = int.from_bytes(bytes(buf[:size]), "little", signed=False)
                if 0 <= pct <= 100:
                    norm = normalize_device_key(clean_device_name(raw_name))
                    if norm not in disconnected_bt:
                        out.append({"name": raw_name or "蓝牙外设", "percent": pct, "source": "pnp"})
        finally:
            api.SetupDiDestroyDeviceInfoList(handle)
    except Exception:
        pass
    return out


# ---------------------------------------------------------------------------
# Provider 2: 罗技 HID++ 2.0 原生 2.4G 读取（严格四重帧校验防 G HUB 串包）
# ---------------------------------------------------------------------------

def _hidpp_txrx(kernel32, handle, out_len: int, in_len: int,
                payload: List[int], timeout_ms: int = 240) -> Optional[bytes]:
    buf_out = (ctypes.c_ubyte * out_len)()
    for i, b in enumerate(payload[:out_len]):
        buf_out[i] = b
    ev_w = kernel32.CreateEventW(None, True, False, None)
    if not ev_w:
        return None
    try:
        ov_w = _OVERLAPPED(hEvent=ev_w)
        written = wintypes.DWORD()
        ok = kernel32.WriteFile(handle, buf_out, out_len, ctypes.byref(written), ctypes.byref(ov_w))
        if not ok and ctypes.get_last_error() == 997:
            if kernel32.WaitForSingleObject(ev_w, timeout_ms) == 0:
                ok = kernel32.GetOverlappedResult(handle, ctypes.byref(ov_w), ctypes.byref(written), False)
            else:
                kernel32.CancelIo(handle)
    finally:
        kernel32.CloseHandle(ev_w)
    if not ok:
        return None

    deadline = time.perf_counter() + timeout_ms / 1000.0
    dev_idx, feat_idx, func_sw = payload[1], payload[2], payload[3]
    while time.perf_counter() < deadline:
        buf_in = (ctypes.c_ubyte * in_len)()
        ev_r = kernel32.CreateEventW(None, True, False, None)
        if not ev_r:
            break
        try:
            ov_r = _OVERLAPPED(hEvent=ev_r)
            got = wintypes.DWORD()
            ok_r = kernel32.ReadFile(handle, buf_in, in_len, ctypes.byref(got), ctypes.byref(ov_r))
            if not ok_r and ctypes.get_last_error() == 997:
                rem = max(20, int((deadline - time.perf_counter()) * 1000))
                if kernel32.WaitForSingleObject(ev_r, rem) == 0:
                    ok_r = kernel32.GetOverlappedResult(handle, ctypes.byref(ov_r), ctypes.byref(got), False)
                else:
                    kernel32.CancelIo(handle)
        finally:
            kernel32.CloseHandle(ev_r)
        if ok_r and got.value >= 7:
            resp = bytes(buf_in[:got.value])
            if resp[0] in (0x10, 0x11) and resp[1] == dev_idx:
                if resp[2] == 0x8F and resp[3] == feat_idx:
                    return None
                if resp[2] == feat_idx and resp[3] == func_sw:
                    return resp
    return None


def read_logitech_hidpp() -> List[Dict]:
    if os.name != "nt":
        return []
    out: List[Dict] = []
    try:
        api = _setupapi()
        hid = ctypes.WinDLL("hid", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        hid.HidD_GetProductString.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
        hid.HidD_GetProductString.restype = wintypes.BOOL
        hid.HidD_GetPreparsedData.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
        hid.HidD_GetPreparsedData.restype = wintypes.BOOL
        hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
        hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(_HIDP_CAPS)]
        hid.HidP_GetCaps.restype = wintypes.LONG

        kernel32.CreateFileW.argtypes = [
            ctypes.c_wchar_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
            wintypes.DWORD, wintypes.DWORD, wintypes.HWND]
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, ctypes.c_wchar_p]
        kernel32.CreateEventW.restype = wintypes.HANDLE
        kernel32.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                       ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(_OVERLAPPED)]
        kernel32.WriteFile.restype = wintypes.BOOL
        kernel32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                      ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(_OVERLAPPED)]
        kernel32.ReadFile.restype = wintypes.BOOL
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.GetOverlappedResult.argtypes = [wintypes.HANDLE, ctypes.POINTER(_OVERLAPPED),
                                                 ctypes.POINTER(wintypes.DWORD), wintypes.BOOL]
        kernel32.GetOverlappedResult.restype = wintypes.BOOL
        kernel32.CancelIo.argtypes = [wintypes.HANDLE]
        kernel32.CancelIo.restype = wintypes.BOOL

        devinfo = api.SetupDiGetClassDevsW(ctypes.byref(_HID_INTERFACE_GUID), None, None, 0x12)
        if not devinfo or devinfo == wintypes.HANDLE(-1).value:
            return []
        try:
            iface = _SP_DEVICE_INTERFACE_DATA(cbSize=ctypes.sizeof(_SP_DEVICE_INTERFACE_DATA))
            idx = 0
            while api.SetupDiEnumDeviceInterfaces(devinfo, None, ctypes.byref(_HID_INTERFACE_GUID),
                                                  idx, ctypes.byref(iface)):
                idx += 1
                buf = ctypes.create_unicode_buffer(512)
                needed = wintypes.DWORD()
                detail = ctypes.cast(buf, ctypes.POINTER(_SP_DEVICE_INTERFACE_DETAIL_DATA_W)).contents
                detail.cbSize = ctypes.sizeof(_SP_DEVICE_INTERFACE_DETAIL_DATA_W)
                if not api.SetupDiGetDeviceInterfaceDetailW(devinfo, ctypes.byref(iface),
                                                            buf, 1024, ctypes.byref(needed), None):
                    continue
                path = ctypes.wstring_at(ctypes.addressof(buf) + 4)
                if "vid_046d" not in path.lower():
                    continue
                h = kernel32.CreateFileW(path, 0xC0000000, 3, None, 3, 0x40000000, None)
                if not h or h == wintypes.HANDLE(-1).value:
                    continue
                try:
                    ppd = ctypes.c_void_p()
                    if not hid.HidD_GetPreparsedData(h, ctypes.byref(ppd)):
                        continue
                    caps = _HIDP_CAPS()
                    hid.HidP_GetCaps(ppd, ctypes.byref(caps))
                    hid.HidD_FreePreparsedData(ppd)
                    if caps.UsagePage != 0xFF00 or caps.OutputReportByteLength != 20 or caps.InputReportByteLength < 20:
                        continue
                    pbuf = (ctypes.c_wchar * 128)()
                    fallback_name = pbuf.value.strip() if hid.HidD_GetProductString(h, pbuf, 256) else "Logitech"
                    in_len = caps.InputReportByteLength

                    # 使用冷门 sw_id = 0x0B，与 G HUB / Windows 默认 sw_id 彻底错开防串包
                    for dev_idx in (1, 2, 0xFF):
                        pct = None
                        r = _hidpp_txrx(kernel32, h, 20, in_len, [0x11, dev_idx, 0x00, 0x0B, 0x10, 0x04, 0x00], 260)
                        if r is None:
                            # 设备未应答（休眠/空槽位），不回退探测旧特征，避免迟到帧串包
                            continue
                        if r[4] != 0:
                            rb = _hidpp_txrx(kernel32, h, 20, in_len, [0x11, dev_idx, r[4], 0x1B], 260)
                            # UnifiedBattery get_status: rb[4]=pct(1..100), rb[5]=level_mask, rb[6]=charging_status(0..6)
                            if rb and 1 <= rb[4] <= 100 and rb[5] in (0, 1, 2, 4, 8) and rb[6] <= 6:
                                pct = int(rb[4])
                        else:
                            # 仅当设备明确回复不支持 0x1004 (r[4]==0) 时，才探测旧版 BatteryStatus (0x1000)
                            r2 = _hidpp_txrx(kernel32, h, 20, in_len, [0x11, dev_idx, 0x00, 0x0B, 0x10, 0x00, 0x00], 180)
                            if r2 and r2[4] != 0:
                                rb2 = _hidpp_txrx(kernel32, h, 20, in_len, [0x11, dev_idx, r2[4], 0x0B], 180)
                                if rb2 and 1 <= rb2[4] <= 100 and rb2[6] <= 7:
                                    pct = int(rb2[4])
                        if pct is None:
                            continue

                        dev_name = fallback_name
                        rn = _hidpp_txrx(kernel32, h, 20, in_len, [0x11, dev_idx, 0x00, 0x0B, 0x00, 0x05, 0x00], 140)
                        if rn and rn[4] != 0:
                            nf = rn[4]
                            rl = _hidpp_txrx(kernel32, h, 20, in_len, [0x11, dev_idx, nf, 0x0B], 140)
                            if rl and 0 < rl[4] <= 64:
                                nlen = rl[4]
                                chars = bytearray()
                                while len(chars) < nlen:
                                    rc = _hidpp_txrx(kernel32, h, 20, in_len, [0x11, dev_idx, nf, 0x1B, len(chars)], 140)
                                    if not rc:
                                        break
                                    chars.extend(rc[4:4 + min(16, nlen - len(chars))])
                                decoded = chars.decode("utf-8", errors="ignore").strip("\x00 ")
                                if decoded:
                                    dev_name = decoded

                        out.append({"name": dev_name, "percent": pct, "source": "hidpp"})
                        if dev_idx == 0xFF:
                            break
                finally:
                    kernel32.CloseHandle(h)
        finally:
            api.SetupDiDestroyDeviceInfoList(devinfo)
    except Exception:
        pass
    return out


# ---------------------------------------------------------------------------
# Provider 3: Akko 键盘原生只读 Feature Report（VID 0x38EE）
# ---------------------------------------------------------------------------

def read_akko_hid_feature() -> List[Dict]:
    """原生只读 Akko 2.4G 无线键盘（VID 0x38EE, PID 0x0000）Feature Report，零写操作。

    若检测到键盘正以有线模式连接（PID 0x0001），说明当前为有线供电，直接跳过以避免误读
    有线配置报文（00 87 01 ...）或 2.4G 接收器缓存的旧电量。
    """
    if os.name != "nt":
        return []
    out: List[Dict] = []
    try:
        api = _setupapi()
        hid = ctypes.WinDLL("hid", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        hid.HidD_GetFeature.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
        hid.HidD_GetFeature.restype = wintypes.BOOL
        hid.HidD_GetProductString.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
        hid.HidD_GetProductString.restype = wintypes.BOOL
        hid.HidD_GetPreparsedData.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
        hid.HidD_GetPreparsedData.restype = wintypes.BOOL
        hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
        hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(_HIDP_CAPS)]
        hid.HidP_GetCaps.restype = wintypes.LONG
        kernel32.CreateFileW.argtypes = [
            ctypes.c_wchar_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
            wintypes.DWORD, wintypes.DWORD, wintypes.HWND]
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

        devinfo = api.SetupDiGetClassDevsW(ctypes.byref(_HID_INTERFACE_GUID), None, None, 0x12)
        if not devinfo or devinfo == wintypes.HANDLE(-1).value:
            return []
        try:
            iface = _SP_DEVICE_INTERFACE_DATA(cbSize=ctypes.sizeof(_SP_DEVICE_INTERFACE_DATA))
            idx = 0
            akko_paths: List[str] = []
            wired_present = False
            while api.SetupDiEnumDeviceInterfaces(devinfo, None, ctypes.byref(_HID_INTERFACE_GUID),
                                                  idx, ctypes.byref(iface)):
                idx += 1
                buf = ctypes.create_unicode_buffer(512)
                needed = wintypes.DWORD()
                detail = ctypes.cast(buf, ctypes.POINTER(_SP_DEVICE_INTERFACE_DETAIL_DATA_W)).contents
                detail.cbSize = ctypes.sizeof(_SP_DEVICE_INTERFACE_DETAIL_DATA_W)
                if not api.SetupDiGetDeviceInterfaceDetailW(devinfo, ctypes.byref(iface),
                                                            buf, 1024, ctypes.byref(needed), None):
                    continue
                path = ctypes.wstring_at(ctypes.addressof(buf) + 4)
                pl = path.lower()
                if "vid_38ee" not in pl:
                    continue
                if "pid_0001" in pl:
                    wired_present = True
                elif "pid_0000" in pl:
                    akko_paths.append(path)

            if wired_present:
                return []

            seen_names = set()
            for path in akko_paths:
                h = kernel32.CreateFileW(path, 0xC0000000, 3, None, 3, 0x80, None)
                if not h or h == wintypes.HANDLE(-1).value:
                    continue
                try:
                    ppd = ctypes.c_void_p()
                    if not hid.HidD_GetPreparsedData(h, ctypes.byref(ppd)):
                        continue
                    caps = _HIDP_CAPS()
                    hid.HidP_GetCaps(ppd, ctypes.byref(caps))
                    hid.HidD_FreePreparsedData(ppd)
                    if caps.FeatureReportByteLength < 65:
                        continue
                    pbuf = (ctypes.c_wchar * 128)()
                    pname = pbuf.value.strip() if hid.HidD_GetProductString(h, pbuf, 256) else "Akko Keyboard"
                    if pname in seen_names:
                        continue
                    report = (ctypes.c_ubyte * caps.FeatureReportByteLength)()
                    if hid.HidD_GetFeature(h, report, caps.FeatureReportByteLength):
                        # 严格校验无线电量报文头：report[0]==0x00 且 report[1]==0x00
                        if report[0] == 0x00 and report[1] == 0x00:
                            val = int(report[2])
                            if 1 <= val <= 100:
                                seen_names.add(pname)
                                out.append({"name": pname, "percent": val, "wired": False,
                                            "kind": "键盘", "source": "hid"})
                finally:
                    kernel32.CloseHandle(h)
        finally:
            api.SetupDiDestroyDeviceInfoList(devinfo)
    except Exception:
        pass
    return out


# ---------------------------------------------------------------------------
# Provider 4: ATK / VXE / VGN 通用 2.4G 鼠标原生协议（page=0xff02, 17B 帧）
# ---------------------------------------------------------------------------

_ATK_VIDS = ("vid_373b", "vid_3554")


def read_atk_vxe_hid() -> List[Dict]:
    """原生读取 ATK / VXE / VGN 2.4G 鼠标电量（17B 帧 cmd=0x04, checksum=0x49）。

    零外部进程、try/finally 严格释放所有句柄；通吃 ATK X1/F1/Z1、VXE R1 等同方案 2.4G 鼠标。
    """
    if os.name != "nt":
        return []
    out: List[Dict] = []
    try:
        api = _setupapi()
        hid = ctypes.WinDLL("hid", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        hid.HidD_GetProductString.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
        hid.HidD_GetProductString.restype = wintypes.BOOL
        hid.HidD_GetPreparsedData.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
        hid.HidD_GetPreparsedData.restype = wintypes.BOOL
        hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
        hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(_HIDP_CAPS)]
        hid.HidP_GetCaps.restype = wintypes.LONG
        kernel32.CreateFileW.argtypes = [
            ctypes.c_wchar_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
            wintypes.DWORD, wintypes.DWORD, wintypes.HWND]
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, ctypes.c_wchar_p]
        kernel32.CreateEventW.restype = wintypes.HANDLE
        kernel32.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                       ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(_OVERLAPPED)]
        kernel32.WriteFile.restype = wintypes.BOOL
        kernel32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                      ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(_OVERLAPPED)]
        kernel32.ReadFile.restype = wintypes.BOOL
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.GetOverlappedResult.argtypes = [wintypes.HANDLE, ctypes.POINTER(_OVERLAPPED),
                                                 ctypes.POINTER(wintypes.DWORD), wintypes.BOOL]
        kernel32.GetOverlappedResult.restype = wintypes.BOOL
        kernel32.CancelIo.argtypes = [wintypes.HANDLE]
        kernel32.CancelIo.restype = wintypes.BOOL

        devinfo = api.SetupDiGetClassDevsW(ctypes.byref(_HID_INTERFACE_GUID), None, None, 0x12)
        if not devinfo or devinfo == wintypes.HANDLE(-1).value:
            return []
        try:
            iface = _SP_DEVICE_INTERFACE_DATA(cbSize=ctypes.sizeof(_SP_DEVICE_INTERFACE_DATA))
            idx = 0
            while api.SetupDiEnumDeviceInterfaces(devinfo, None, ctypes.byref(_HID_INTERFACE_GUID),
                                                  idx, ctypes.byref(iface)):
                idx += 1
                buf = ctypes.create_unicode_buffer(512)
                needed = wintypes.DWORD()
                detail = ctypes.cast(buf, ctypes.POINTER(_SP_DEVICE_INTERFACE_DETAIL_DATA_W)).contents
                detail.cbSize = ctypes.sizeof(_SP_DEVICE_INTERFACE_DETAIL_DATA_W)
                if not api.SetupDiGetDeviceInterfaceDetailW(devinfo, ctypes.byref(iface),
                                                            buf, 1024, ctypes.byref(needed), None):
                    continue
                path = ctypes.wstring_at(ctypes.addressof(buf) + 4)
                pl = path.lower()
                if not any(v in pl for v in _ATK_VIDS):
                    continue
                h = kernel32.CreateFileW(path, 0xC0000000, 3, None, 3, 0x40000000, None)
                if not h or h == wintypes.HANDLE(-1).value:
                    continue
                try:
                    ppd = ctypes.c_void_p()
                    if not hid.HidD_GetPreparsedData(h, ctypes.byref(ppd)):
                        continue
                    caps = _HIDP_CAPS()
                    hid.HidP_GetCaps(ppd, ctypes.byref(caps))
                    hid.HidD_FreePreparsedData(ppd)
                    if caps.UsagePage != 0xFF02 or caps.OutputReportByteLength != 17 or caps.InputReportByteLength < 17:
                        continue
                    pbuf = (ctypes.c_wchar * 128)()
                    pname = pbuf.value.strip() if hid.HidD_GetProductString(h, pbuf, 256) else "ATK Mouse"

                    payload = [0x08, 0x04, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x49]
                    bo = (ctypes.c_ubyte * 17)(*payload)
                    ev_w = kernel32.CreateEventW(None, True, False, None)
                    if not ev_w:
                        continue
                    try:
                        ov_w = _OVERLAPPED(hEvent=ev_w)
                        w = wintypes.DWORD()
                        ok = kernel32.WriteFile(h, bo, 17, ctypes.byref(w), ctypes.byref(ov_w))
                        if not ok and ctypes.get_last_error() == 997:
                            if kernel32.WaitForSingleObject(ev_w, 220) == 0:
                                ok = kernel32.GetOverlappedResult(h, ctypes.byref(ov_w), ctypes.byref(w), False)
                            else:
                                kernel32.CancelIo(h)
                    finally:
                        kernel32.CloseHandle(ev_w)
                    if not ok:
                        continue

                    deadline = time.perf_counter() + 0.30
                    while time.perf_counter() < deadline:
                        bi = (ctypes.c_ubyte * caps.InputReportByteLength)()
                        ev_r = kernel32.CreateEventW(None, True, False, None)
                        if not ev_r:
                            break
                        try:
                            ov_r = _OVERLAPPED(hEvent=ev_r)
                            g = wintypes.DWORD()
                            okr = kernel32.ReadFile(h, bi, caps.InputReportByteLength, ctypes.byref(g), ctypes.byref(ov_r))
                            if not okr and ctypes.get_last_error() == 997:
                                rem = max(20, int((deadline - time.perf_counter()) * 1000))
                                if kernel32.WaitForSingleObject(ev_r, rem) == 0:
                                    okr = kernel32.GetOverlappedResult(h, ctypes.byref(ov_r), ctypes.byref(g), False)
                                else:
                                    kernel32.CancelIo(h)
                        finally:
                            kernel32.CloseHandle(ev_r)
                        if okr and g.value >= 17:
                            raw = bytes(bi[:17])
                            if raw[0] == 0x08 and raw[1] == 0x04 and 1 <= raw[6] <= 100:
                                out.append({
                                    "name": pname.replace(" Dongle", "").strip(),
                                    "percent": int(raw[6]),
                                    "kind": "鼠标",
                                    "source": "hid",
                                })
                                break
                finally:
                    kernel32.CloseHandle(h)
        finally:
            api.SetupDiDestroyDeviceInfoList(devinfo)
    except Exception:
        pass
    return out


# ---------------------------------------------------------------------------
# Provider 5: 无线麦克风（VID 0x3547, page=0xff90, rid=85）
# ---------------------------------------------------------------------------

def read_hollyland_lark_hid() -> List[Dict]:
    """原生读取兼容无线麦克风发射端在线与电量（零外部进程）。"""
    if os.name != "nt":
        return []
    out: List[Dict] = []
    try:
        api = _setupapi()
        hid = ctypes.WinDLL("hid", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        hid.HidD_GetProductString.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
        hid.HidD_GetProductString.restype = wintypes.BOOL
        hid.HidD_GetPreparsedData.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
        hid.HidD_GetPreparsedData.restype = wintypes.BOOL
        hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
        hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(_HIDP_CAPS)]
        hid.HidP_GetCaps.restype = wintypes.LONG
        kernel32.CreateFileW.argtypes = [
            ctypes.c_wchar_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
            wintypes.DWORD, wintypes.DWORD, wintypes.HWND]
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, ctypes.c_wchar_p]
        kernel32.CreateEventW.restype = wintypes.HANDLE
        kernel32.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                       ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(_OVERLAPPED)]
        kernel32.WriteFile.restype = wintypes.BOOL
        kernel32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                      ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(_OVERLAPPED)]
        kernel32.ReadFile.restype = wintypes.BOOL
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.GetOverlappedResult.argtypes = [wintypes.HANDLE, ctypes.POINTER(_OVERLAPPED),
                                                 ctypes.POINTER(wintypes.DWORD), wintypes.BOOL]
        kernel32.GetOverlappedResult.restype = wintypes.BOOL
        kernel32.CancelIo.argtypes = [wintypes.HANDLE]
        kernel32.CancelIo.restype = wintypes.BOOL

        devinfo = api.SetupDiGetClassDevsW(ctypes.byref(_HID_INTERFACE_GUID), None, None, 0x12)
        if not devinfo or devinfo == wintypes.HANDLE(-1).value:
            return []
        try:
            iface = _SP_DEVICE_INTERFACE_DATA(cbSize=ctypes.sizeof(_SP_DEVICE_INTERFACE_DATA))
            idx = 0
            while api.SetupDiEnumDeviceInterfaces(devinfo, None, ctypes.byref(_HID_INTERFACE_GUID),
                                                  idx, ctypes.byref(iface)):
                idx += 1
                buf = ctypes.create_unicode_buffer(512)
                needed = wintypes.DWORD()
                detail = ctypes.cast(buf, ctypes.POINTER(_SP_DEVICE_INTERFACE_DETAIL_DATA_W)).contents
                detail.cbSize = ctypes.sizeof(_SP_DEVICE_INTERFACE_DETAIL_DATA_W)
                if not api.SetupDiGetDeviceInterfaceDetailW(devinfo, ctypes.byref(iface),
                                                            buf, 1024, ctypes.byref(needed), None):
                    continue
                path = ctypes.wstring_at(ctypes.addressof(buf) + 4)
                if "vid_3547" not in path.lower():
                    continue
                h = kernel32.CreateFileW(path, 0xC0000000, 3, None, 3, 0x40000000, None)
                if not h or h == wintypes.HANDLE(-1).value:
                    continue
                try:
                    ppd = ctypes.c_void_p()
                    if not hid.HidD_GetPreparsedData(h, ctypes.byref(ppd)):
                        continue
                    caps = _HIDP_CAPS()
                    hid.HidP_GetCaps(ppd, ctypes.byref(caps))
                    hid.HidD_FreePreparsedData(ppd)
                    if caps.UsagePage != 0xFF90 or caps.OutputReportByteLength != 64 or caps.InputReportByteLength < 20:
                        continue
                    pbuf = (ctypes.c_wchar * 128)()
                    pname = pbuf.value.strip() if hid.HidD_GetProductString(h, pbuf, 256) else "Wireless Microphone"

                    bo = (ctypes.c_ubyte * 64)()
                    bo[0] = 85  # 0x55
                    bo[1], bo[2], bo[3], bo[4] = 0xAA, 0xDD, 0x10, 0x40
                    ev_w = kernel32.CreateEventW(None, True, False, None)
                    if not ev_w:
                        continue
                    try:
                        ov_w = _OVERLAPPED(hEvent=ev_w)
                        w = wintypes.DWORD()
                        ok = kernel32.WriteFile(h, bo, 64, ctypes.byref(w), ctypes.byref(ov_w))
                        if not ok and ctypes.get_last_error() == 997:
                            if kernel32.WaitForSingleObject(ev_w, 220) == 0:
                                ok = kernel32.GetOverlappedResult(h, ctypes.byref(ov_w), ctypes.byref(w), False)
                            else:
                                kernel32.CancelIo(h)
                    finally:
                        kernel32.CloseHandle(ev_w)
                    if not ok:
                        continue

                    deadline = time.perf_counter() + 0.30
                    while time.perf_counter() < deadline:
                        bi = (ctypes.c_ubyte * caps.InputReportByteLength)()
                        ev_r = kernel32.CreateEventW(None, True, False, None)
                        if not ev_r:
                            break
                        try:
                            ov_r = _OVERLAPPED(hEvent=ev_r)
                            g = wintypes.DWORD()
                            okr = kernel32.ReadFile(h, bi, caps.InputReportByteLength, ctypes.byref(g), ctypes.byref(ov_r))
                            if not okr and ctypes.get_last_error() == 997:
                                rem = max(20, int((deadline - time.perf_counter()) * 1000))
                                if kernel32.WaitForSingleObject(ev_r, rem) == 0:
                                    okr = kernel32.GetOverlappedResult(h, ctypes.byref(ov_r), ctypes.byref(g), False)
                                else:
                                    kernel32.CancelIo(h)
                        finally:
                            kernel32.CloseHandle(ev_r)
                        if okr and g.value >= 16:
                            raw = bytes(bi[:16])
                            if raw[0] == 85 and raw[1] == 0xBB and raw[2] == 0xDD:
                                # raw[7]/raw[8] 分别为 TX1/TX2 在线标志（1=已连接, 0=离线）
                                # raw[9]/raw[10] 分别为 TX1/TX2 精确电量百分比（1..100）
                                base_name = pname or "Wireless Microphone"
                                base_key = normalize_device_key(clean_device_name(base_name))
                                tx_states = [
                                    (1, raw[7] != 0, int(raw[9])),
                                    (2, raw[8] != 0, int(raw[10])),
                                ]
                                active = [
                                    (slot, pct) for slot, online, pct in tx_states
                                    if online and 1 <= pct <= 100
                                ]
                                any_online = any(online for _, online, _ in tx_states)
                                if len(active) == 1:
                                    slot, pct = active[0]
                                    out.append({
                                        "key": base_key,
                                        "name": f"{base_name} (TX{slot})",
                                        "percent": pct,
                                        "kind": "麦克风",
                                        "source": "hid",
                                        "evict_keys": [f"{base_key}tx1", f"{base_key}tx2"],
                                    })
                                elif len(active) >= 2:
                                    out.append({
                                        "key": base_key,
                                        "name": f"{base_name} (TX{active[0][0]})",
                                        "percent": active[0][1],
                                        "kind": "麦克风",
                                        "source": "hid",
                                    })
                                    out.append({
                                        "key": f"{base_key}tx{active[1][0]}",
                                        "name": f"{base_name} (TX{active[1][0]})",
                                        "percent": active[1][1],
                                        "kind": "麦克风",
                                        "source": "hid",
                                    })
                                elif not any_online:
                                    # 接收器在线且明确回报全部发射端离线，立即清除旧缓存避免残留
                                    out.append({
                                        "offline": True,
                                        "evict_keys": [base_key, f"{base_key}tx1", f"{base_key}tx2"],
                                    })
                                break
                finally:
                    kernel32.CloseHandle(h)
        finally:
            api.SetupDiDestroyDeviceInfoList(devinfo)
    except Exception:
        pass
    return out


# ---------------------------------------------------------------------------
# Provider 6: C-Media 2.4G 无线耳机（VID 0x291D, page=0xff90）
# ---------------------------------------------------------------------------

def read_mchose_headset_hid() -> List[Dict]:
    """原生读取兼容 C-Media 2.4G 无线耳机电量（零外部进程、零句柄泄漏）。"""
    if os.name != "nt":
        return []
    out: List[Dict] = []
    try:
        api = _setupapi()
        hid = ctypes.WinDLL("hid", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        hid.HidD_GetProductString.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
        hid.HidD_GetProductString.restype = wintypes.BOOL
        hid.HidD_GetPreparsedData.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
        hid.HidD_GetPreparsedData.restype = wintypes.BOOL
        hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
        hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(_HIDP_CAPS)]
        hid.HidP_GetCaps.restype = wintypes.LONG
        kernel32.CreateFileW.argtypes = [
            ctypes.c_wchar_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
            wintypes.DWORD, wintypes.DWORD, wintypes.HWND]
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, ctypes.c_wchar_p]
        kernel32.CreateEventW.restype = wintypes.HANDLE
        kernel32.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                       ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(_OVERLAPPED)]
        kernel32.WriteFile.restype = wintypes.BOOL
        kernel32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                      ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(_OVERLAPPED)]
        kernel32.ReadFile.restype = wintypes.BOOL
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.GetOverlappedResult.argtypes = [wintypes.HANDLE, ctypes.POINTER(_OVERLAPPED),
                                                 ctypes.POINTER(wintypes.DWORD), wintypes.BOOL]
        kernel32.GetOverlappedResult.restype = wintypes.BOOL
        kernel32.CancelIo.argtypes = [wintypes.HANDLE]
        kernel32.CancelIo.restype = wintypes.BOOL

        devinfo = api.SetupDiGetClassDevsW(ctypes.byref(_HID_INTERFACE_GUID), None, None, 0x12)
        if not devinfo or devinfo == wintypes.HANDLE(-1).value:
            return []
        try:
            iface = _SP_DEVICE_INTERFACE_DATA(cbSize=ctypes.sizeof(_SP_DEVICE_INTERFACE_DATA))
            idx = 0
            while api.SetupDiEnumDeviceInterfaces(devinfo, None, ctypes.byref(_HID_INTERFACE_GUID),
                                                  idx, ctypes.byref(iface)):
                idx += 1
                buf = ctypes.create_unicode_buffer(512)
                needed = wintypes.DWORD()
                detail = ctypes.cast(buf, ctypes.POINTER(_SP_DEVICE_INTERFACE_DETAIL_DATA_W)).contents
                detail.cbSize = ctypes.sizeof(_SP_DEVICE_INTERFACE_DETAIL_DATA_W)
                if not api.SetupDiGetDeviceInterfaceDetailW(devinfo, ctypes.byref(iface),
                                                            buf, 1024, ctypes.byref(needed), None):
                    continue
                path = ctypes.wstring_at(ctypes.addressof(buf) + 4)
                if "vid_291d" not in path.lower():
                    continue
                h = kernel32.CreateFileW(path, 0xC0000000, 3, None, 3, 0x40000000, None)
                if not h or h == wintypes.HANDLE(-1).value:
                    continue
                try:
                    ppd = ctypes.c_void_p()
                    if not hid.HidD_GetPreparsedData(h, ctypes.byref(ppd)):
                        continue
                    caps = _HIDP_CAPS()
                    hid.HidP_GetCaps(ppd, ctypes.byref(caps))
                    hid.HidD_FreePreparsedData(ppd)
                    if caps.UsagePage != 0xFF90 or caps.OutputReportByteLength != 64 or caps.InputReportByteLength < 8:
                        continue
                    pbuf = (ctypes.c_wchar * 128)()
                    pname = pbuf.value.strip() if hid.HidD_GetProductString(h, pbuf, 256) else "Wireless Headset"

                    bo = (ctypes.c_ubyte * 64)()
                    bo[0], bo[1], bo[2] = 0x55, 0x65, 0x01
                    ev_w = kernel32.CreateEventW(None, True, False, None)
                    if not ev_w:
                        continue
                    try:
                        ov_w = _OVERLAPPED(hEvent=ev_w)
                        w = wintypes.DWORD()
                        ok = kernel32.WriteFile(h, bo, 64, ctypes.byref(w), ctypes.byref(ov_w))
                        if not ok and ctypes.get_last_error() == 997:
                            if kernel32.WaitForSingleObject(ev_w, 220) == 0:
                                ok = kernel32.GetOverlappedResult(h, ctypes.byref(ov_w), ctypes.byref(w), False)
                            else:
                                kernel32.CancelIo(h)
                    finally:
                        kernel32.CloseHandle(ev_w)
                    if not ok:
                        continue

                    deadline = time.perf_counter() + 0.30
                    while time.perf_counter() < deadline:
                        bi = (ctypes.c_ubyte * caps.InputReportByteLength)()
                        ev_r = kernel32.CreateEventW(None, True, False, None)
                        if not ev_r:
                            break
                        try:
                            ov_r = _OVERLAPPED(hEvent=ev_r)
                            g = wintypes.DWORD()
                            okr = kernel32.ReadFile(h, bi, caps.InputReportByteLength, ctypes.byref(g), ctypes.byref(ov_r))
                            if not okr and ctypes.get_last_error() == 997:
                                rem = max(20, int((deadline - time.perf_counter()) * 1000))
                                if kernel32.WaitForSingleObject(ev_r, rem) == 0:
                                    okr = kernel32.GetOverlappedResult(h, ctypes.byref(ov_r), ctypes.byref(g), False)
                                else:
                                    kernel32.CancelIo(h)
                        finally:
                            kernel32.CloseHandle(ev_r)
                        if okr and g.value >= 4:
                            raw = bytes(bi[:8])
                            if raw[0] == 0x55 and raw[1] == 0x65 and 1 <= raw[2] <= 100:
                                out.append({
                                    "name": pname,
                                    "percent": int(raw[2]),
                                    "kind": "耳机",
                                    "source": "hid",
                                })
                                break
                finally:
                    kernel32.CloseHandle(h)
        finally:
            api.SetupDiDestroyDeviceInfoList(devinfo)
    except Exception:
        pass
    return out


# ---------------------------------------------------------------------------
# Provider 7: Windows 原生本机电池（按需可选，默认不启用）
# ---------------------------------------------------------------------------

def read_system_battery() -> List[Dict]:
    if os.name != "nt":
        return []
    try:
        st = _SYSTEM_POWER_STATUS()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st)):
            return []
        if st.BatteryFlag & 128 or st.BatteryLifePercent > 100:
            return []
        return [{
            "name": "本机电池",
            "percent": int(st.BatteryLifePercent),
            "source": "system",
            "kind": "电源",
            "wired": bool(st.ACLineStatus == 1),
        }]
    except Exception:
        return []


# ---------------------------------------------------------------------------
# 可扩展协议注册表（后续新增 2.4G 厂商协议直接 register_provider 即可）
# ---------------------------------------------------------------------------

PROTOCOL_PROVIDERS: List[Callable[[], List[Dict]]] = [
    read_bluetooth_pnp,
    read_logitech_hidpp,
    read_akko_hid_feature,
    read_atk_vxe_hid,
    read_hollyland_lark_hid,
    read_mchose_headset_hid,
]

SUPPORTED_PROTOCOLS_HINT = (
    "支持：全品牌标准蓝牙外设 · 罗技 2.4G (HID++) · "
    "Akko / ATK / VXE / VGN / 迈从 / 猛犸等 2.4G 外设"
)


def register_provider(fn: Callable[[], List[Dict]]) -> None:
    if callable(fn) and fn not in PROTOCOL_PROVIDERS:
        PROTOCOL_PROVIDERS.append(fn)


def collect_all_native() -> List[Dict]:
    items: List[Dict] = []
    for provider in list(PROTOCOL_PROVIDERS):
        try:
            res = provider()
            if res:
                items.extend(res)
        except Exception:
            continue
    return items
