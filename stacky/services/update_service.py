"""update_service.py - Stacky 应用内版本检测、提醒与更新包下载服务。

纯 Python 标准库 + Qt Signal 实现，零新增第三方依赖：
- 后台线程请求 GitHub Releases API 检查最新版本（离线/超时友好降级）
- 自动区分安装版（Setup-x64.exe）与便携版（Portable-x64.zip）
- 流式下载到 .part 临时文件并校验完整性，支持实时进度与随时取消
- 所有跨线程回调统一通过 Qt 信号切回主线程，绝不在工作线程触碰 UI
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import QObject, Signal

GITHUB_OWNER = "7SteveJohn"
GITHUB_REPO = "Stacky"
RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases"

_CHUNK_SIZE = 65536
_PROGRESS_INTERVAL = 0.12
_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_VER_RE = re.compile(
    r"^\s*[vV]?(\d+(?:\.\d+)*)(?:[-._ ]?(alpha|a|beta|b|rc|pre)[-._ ]?(\d*))?",
    re.IGNORECASE,
)


def parse_version(ver_str: str) -> Tuple[Tuple[int, ...], int, int]:
    """将版本号解析为可比较元组: (数字段元组, 阶段权重, 预发布序号)。

    阶段权重：正式版=3 > rc/pre=2 > beta/b=1 > alpha/a=0。
    """
    text = str(ver_str or "").strip()
    m = _VER_RE.match(text)
    if not m:
        return ((0,), 3, 0)
    nums = [int(seg) for seg in m.group(1).split(".") if seg != ""]
    if not nums:
        nums = [0]
    while len(nums) > 1 and nums[-1] == 0:
        nums.pop()
    tag = (m.group(2) or "").lower()
    pre_raw = m.group(3) or ""
    if not tag:
        return (tuple(nums), 3, 0)
    if tag in ("rc", "pre"):
        stage = 2
    elif tag in ("beta", "b"):
        stage = 1
    else:
        stage = 0
    pre_num = int(pre_raw) if pre_raw.isdigit() else 0
    return (tuple(nums), stage, pre_num)


def _normalize_version_nums(a: Tuple[int, ...], b: Tuple[int, ...]) -> Tuple[Tuple[int, ...], Tuple[int, ...]]:
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)), b + (0,) * (n - len(b))


def is_newer_version(latest: str, current: str) -> bool:
    """判断 latest 是否严格新于 current。"""
    l_nums, l_stage, l_pre = parse_version(latest)
    c_nums, c_stage, c_pre = parse_version(current)
    l_pad, c_pad = _normalize_version_nums(l_nums, c_nums)
    return (l_pad, l_stage, l_pre) > (c_pad, c_stage, c_pre)


def normalize_version_text(ver_str: str) -> str:
    return str(ver_str or "").strip().lstrip("vV").strip()


def is_portable_mode(exe_dir: Optional[str] = None) -> bool:
    """判断当前运行实例是否为便携版（存在 portable.flag）。"""
    if exe_dir is not None:
        return os.path.exists(os.path.join(exe_dir, "portable.flag"))
    if not getattr(sys, "frozen", False):
        return False
    cur_dir = os.path.dirname(os.path.abspath(sys.executable))
    return os.path.exists(os.path.join(cur_dir, "portable.flag"))


def _sanitize_filename(filename: str) -> str:
    base = os.path.basename(str(filename or "").strip())
    clean = _INVALID_FILENAME_CHARS.sub("_", base).strip(". ")
    return clean or "stacky-update.bin"


def select_release_asset(assets: List[Dict[str, Any]], portable: bool) -> Optional[Dict[str, Any]]:
    """按运行形态匹配最合适的 GitHub Release 下载资产。"""
    valid: List[Dict[str, Any]] = []
    for raw in assets or []:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip()
        url = str(raw.get("browser_download_url") or raw.get("download_url") or "").strip()
        if not name or not url or not url.lower().startswith("https://"):
            continue
        try:
            size = int(raw.get("size") or 0)
        except Exception:
            size = 0
        valid.append({"name": name, "download_url": url, "size": max(0, size)})

    if not valid:
        return None

    if portable:
        rules = (
            lambda n: n.endswith("-portable-x64.zip"),
            lambda n: "portable" in n and n.endswith(".zip"),
            lambda n: n.endswith(".zip"),
        )
    else:
        rules = (
            lambda n: n.endswith("-setup-x64.exe"),
            lambda n: "setup" in n and n.endswith(".exe"),
            lambda n: n.endswith(".exe"),
        )

    for pred in rules:
        for item in valid:
            if pred(item["name"].lower()):
                return item
    return None


def parse_github_release(payload: Dict[str, Any], current_version: str, portable: bool) -> Dict[str, Any]:
    """将 GitHub Releases API JSON 规范化为应用内更新描述字典。"""
    data = payload if isinstance(payload, dict) else {}
    raw_tag = str(data.get("tag_name") or "").strip()
    latest_ver = normalize_version_text(raw_tag)
    cur_ver = normalize_version_text(current_version)
    title = str(data.get("name") or "").strip() or (f"Stacky 灵叠 v{latest_ver}" if latest_ver else "Stacky 灵叠")
    body = str(data.get("body") or "").strip()
    html_url = str(data.get("html_url") or "").strip() or RELEASES_PAGE_URL
    published_at = str(data.get("published_at") or "").strip()
    asset = select_release_asset(data.get("assets") or [], portable=portable)
    has_update = bool(latest_ver) and is_newer_version(latest_ver, cur_ver)
    return {
        "ok": True,
        "error": "",
        "current_version": cur_ver,
        "latest_version": latest_ver,
        "tag_name": raw_tag,
        "has_update": has_update,
        "title": title,
        "body": body,
        "html_url": html_url,
        "published_at": published_at,
        "asset": asset,
        "portable": bool(portable),
    }


def _format_http_error(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        code = getattr(exc, "code", 0)
        if code == 404:
            return "暂未找到已发布的版本信息"
        if code == 403:
            return "请求过于频繁或被限流，请稍后再试或打开发布页查看"
        return f"检查更新失败（HTTP {code}）"
    if isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", None)
        if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower():
            return "连接 GitHub 超时，请检查网络或稍后重试"
        return "无法连接到 GitHub，请检查网络连接"
    if isinstance(exc, TimeoutError):
        return "连接超时，请检查网络或稍后重试"
    return f"更新请求失败：{exc}"


def launch_installer(installer_path: str) -> bool:
    """独立拉起已下载的安装程序，便于原位无损覆盖升级。"""
    path = str(installer_path or "").strip()
    if not path or not os.path.isfile(path) or not path.lower().endswith(".exe"):
        return False
    flags = 0
    if sys.platform == "win32":
        flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen([path], cwd=os.path.dirname(path) or None, creationflags=flags)
        return True
    except Exception:
        return False


def reveal_downloaded_file(file_path: str) -> bool:
    """在文件资源管理器中打开并定位已下载的更新包。"""
    path = os.path.normpath(str(file_path or "").strip())
    if not path or not os.path.exists(path):
        return False
    try:
        if sys.platform == "win32":
            subprocess.Popen(["explorer", f"/select,{path}"])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(path) or "."])
        return True
    except Exception:
        return False


def default_download_dir() -> str:
    d = os.path.join(tempfile.gettempdir(), "StackyUpdates")
    os.makedirs(d, exist_ok=True)
    return d


class UpdateService(QObject):
    """全局异步更新检测与流式下载服务。"""

    check_finished = Signal(dict)
    download_progress = Signal(int, int, float)  # downloaded, total, speed_bps
    download_finished = Signal(bool, str, str)   # ok, file_path, error

    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._lock = threading.Lock()
        self._checking = False
        self._downloading = False
        self._cancel_event = threading.Event()
        self.last_result: Optional[Dict[str, Any]] = None
        self.last_downloaded_path: str = ""
        self.last_downloaded_version: str = ""

    @property
    def is_checking(self) -> bool:
        with self._lock:
            return self._checking

    @property
    def is_downloading(self) -> bool:
        with self._lock:
            return self._downloading

    def check_async(
        self,
        current_version: str,
        manual: bool = False,
        portable: Optional[bool] = None,
        api_url: str = RELEASES_API_URL,
        timeout: float = 10.0,
    ) -> bool:
        with self._lock:
            if self._checking:
                return False
            self._checking = True

        eff_portable = is_portable_mode() if portable is None else bool(portable)
        cur_ver = normalize_version_text(current_version)

        def _worker():
            result: Dict[str, Any]
            try:
                req = urllib.request.Request(
                    api_url,
                    headers={
                        "User-Agent": f"Stacky/{cur_ver or '1.0'}",
                        "Accept": "application/vnd.github+json",
                    },
                )
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = resp.read()
                payload = json.loads(raw.decode("utf-8", errors="replace"))
                result = parse_github_release(payload, cur_ver, eff_portable)
            except Exception as exc:
                result = {
                    "ok": False,
                    "error": _format_http_error(exc),
                    "current_version": cur_ver,
                    "latest_version": "",
                    "has_update": False,
                    "title": "",
                    "body": "",
                    "html_url": RELEASES_PAGE_URL,
                    "published_at": "",
                    "asset": None,
                    "portable": eff_portable,
                }
            result["manual"] = bool(manual)
            result["checked_at"] = time.time()
            with self._lock:
                self._checking = False
                if result.get("ok") or self.last_result is None or manual:
                    self.last_result = dict(result)
            self.check_finished.emit(result)

        threading.Thread(target=_worker, daemon=True, name="StackyUpdateCheck").start()
        return True

    def cancel_download(self):
        self._cancel_event.set()

    def download_async(
        self,
        download_url: str,
        filename: str,
        expected_size: int = 0,
        dest_dir: Optional[str] = None,
        version: str = "",
        timeout: float = 20.0,
    ) -> bool:
        url = str(download_url or "").strip()
        if not url.lower().startswith("https://"):
            self.download_finished.emit(False, "", "下载地址无效（仅支持 HTTPS）")
            return False

        with self._lock:
            if self._downloading:
                return False
            self._downloading = True
            self._cancel_event.clear()

        safe_name = _sanitize_filename(filename)
        target_dir = dest_dir if dest_dir else default_download_dir()
        exp_size = max(0, int(expected_size or 0))
        ver_tag = normalize_version_text(version)

        def _worker():
            part_path = ""
            final_path = ""
            try:
                os.makedirs(target_dir, exist_ok=True)
                final_path = os.path.join(target_dir, safe_name)
                part_path = final_path + ".part"
                if os.path.exists(part_path):
                    try:
                        os.remove(part_path)
                    except OSError:
                        pass

                req = urllib.request.Request(
                    url,
                    headers={"User-Agent": "Stacky-Updater/1.0"},
                )
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    total = exp_size
                    if total <= 0:
                        headers = getattr(resp, "headers", None)
                        cl = headers.get("Content-Length") if headers is not None else None
                        if cl and str(cl).strip().isdigit():
                            total = int(str(cl).strip())

                    downloaded = 0
                    start_t = time.monotonic()
                    last_emit = 0.0
                    with open(part_path, "wb") as fp:
                        while True:
                            if self._cancel_event.is_set():
                                raise _DownloadCancelled()
                            chunk = resp.read(_CHUNK_SIZE)
                            if not chunk:
                                break
                            fp.write(chunk)
                            downloaded += len(chunk)
                            now = time.monotonic()
                            if now - last_emit >= _PROGRESS_INTERVAL:
                                elapsed = max(0.001, now - start_t)
                                self.download_progress.emit(downloaded, total, downloaded / elapsed)
                                last_emit = now
                        fp.flush()
                        os.fsync(fp.fileno())

                if downloaded <= 0:
                    raise IOError("下载文件为空")
                if exp_size > 0 and downloaded != exp_size:
                    raise IOError(f"文件大小校验不一致（已下载 {downloaded} 字节，预期 {exp_size} 字节）")

                elapsed = max(0.001, time.monotonic() - start_t)
                self.download_progress.emit(downloaded, total or downloaded, downloaded / elapsed)
                os.replace(part_path, final_path)
                part_path = ""
                with self._lock:
                    self.last_downloaded_path = final_path
                    self.last_downloaded_version = ver_tag
                    self._downloading = False
                self.download_finished.emit(True, final_path, "")
            except _DownloadCancelled:
                if part_path and os.path.exists(part_path):
                    try:
                        os.remove(part_path)
                    except OSError:
                        pass
                with self._lock:
                    self._downloading = False
                self.download_finished.emit(False, "", "已取消下载")
            except Exception as exc:
                if part_path and os.path.exists(part_path):
                    try:
                        os.remove(part_path)
                    except OSError:
                        pass
                with self._lock:
                    self._downloading = False
                msg = _format_http_error(exc) if isinstance(exc, (urllib.error.URLError, TimeoutError)) else f"下载失败：{exc}"
                self.download_finished.emit(False, "", msg)

        threading.Thread(target=_worker, daemon=True, name="StackyUpdateDownload").start()
        return True


class _DownloadCancelled(Exception):
    pass


_UPDATE_SERVICE_INSTANCE: Optional[UpdateService] = None


def get_update_service() -> UpdateService:
    global _UPDATE_SERVICE_INSTANCE
    if _UPDATE_SERVICE_INSTANCE is None:
        _UPDATE_SERVICE_INSTANCE = UpdateService()
    return _UPDATE_SERVICE_INSTANCE


sys.modules.setdefault("update_service", sys.modules[__name__])
sys.modules.setdefault("stacky.services.update_service", sys.modules[__name__])
