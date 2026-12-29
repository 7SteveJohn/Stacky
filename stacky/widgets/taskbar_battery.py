"""taskbar_battery.py - 任务栏外设电量条（纯原创实现，复用 Stacky 统一视觉内核）。

- 视觉一致：与大文件夹、建议卡、展开抽屉共享 create_squircle_path / draw_liquid_glass
  与温润石墨炭灰 / 浅色云母 / 纯黑 OLED 三套主题色阶；
- 交互轻量：贴合 Windows 任务栏托盘区左侧，支持按住左右拖动微调并记忆偏移；
  左/右键点击弹出统一风格的设备勾选面板，随时选择哪些外设固定显示在任务栏；
- 系统友好：WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW 绝不抢占窗口焦点，
  全屏视频/游戏或任务栏隐藏时自动隐身。
"""

import ctypes
import os
import time
from ctypes import wintypes
from typing import Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, QRectF, QPointF, QPoint, QSize, QTimer, Signal, QEvent
from PySide6.QtGui import (
    QPainter, QColor, QPen, QFont, QFontMetrics, QLinearGradient, QPainterPath,
)
from PySide6.QtWidgets import QWidget, QApplication

from icon_utils import create_squircle_path, draw_liquid_glass

_UI_FAMILIES = ["Microsoft YaHei UI", "Segoe UI Variable Text", "Segoe UI"]


def _tb_font(px: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    f = QFont()
    f.setFamilies(_UI_FAMILIES)
    f.setPixelSize(max(10, int(px)))
    f.setWeight(weight)
    f.setStyleStrategy(QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.PreferQuality)
    return f


def _theme_palette(theme: str, opacity: float = 0.90) -> Dict:
    t = (theme or "dark").strip().lower()
    op = max(0.35, min(1.0, float(opacity or 0.90)))
    if t == "light":
        return {
            "top": QColor(250, 251, 253, int(238 * op)),
            "bot": QColor(236, 239, 244, int(232 * op)),
            "popup_top": QColor(250, 251, 253, 248),
            "popup_bot": QColor(240, 243, 248, 246),
            "pri": QColor(15, 23, 42, 245),
            "sec": QColor(71, 85, 105, 220),
            "muted": QColor(100, 116, 139, 200),
            "glyph": QColor(51, 65, 85, 232),
            "accent": QColor("#2563eb"),
            "low_fg": QColor("#dc2626"),
            "low_bg": QColor(220, 38, 38, 26),
            "hover": QColor(15, 23, 42, 16),
            "divider": QColor(15, 23, 42, 22),
            "cb_border": QColor(15, 23, 42, 72),
        }
    if t in ("black", "oled"):
        return {
            "top": QColor(16, 16, 18, int(240 * op)),
            "bot": QColor(8, 8, 10, int(244 * op)),
            "popup_top": QColor(18, 18, 20, 250),
            "popup_bot": QColor(10, 10, 12, 250),
            "pri": QColor(246, 246, 248, 248),
            "sec": QColor(196, 196, 204, 215),
            "muted": QColor(148, 148, 156, 200),
            "glyph": QColor(218, 218, 224, 230),
            "accent": QColor("#5e9cf5"),
            "low_fg": QColor("#f87171"),
            "low_bg": QColor(248, 113, 113, 34),
            "hover": QColor(255, 255, 255, 18),
            "divider": QColor(255, 255, 255, 20),
            "cb_border": QColor(255, 255, 255, 72),
        }
    return {
        "top": QColor(36, 36, 39, int(238 * op)),
        "bot": QColor(28, 28, 31, int(242 * op)),
        "popup_top": QColor(36, 36, 39, 248),
        "popup_bot": QColor(28, 28, 31, 248),
        "pri": QColor(246, 246, 248, 248),
        "sec": QColor(200, 200, 208, 218),
        "muted": QColor(152, 152, 160, 200),
        "glyph": QColor(220, 220, 226, 232),
        "accent": QColor("#5e9cf5"),
        "low_fg": QColor("#f87171"),
        "low_bg": QColor(248, 113, 113, 34),
        "hover": QColor(255, 255, 255, 16),
        "divider": QColor(255, 255, 255, 20),
        "cb_border": QColor(255, 255, 255, 72),
    }


def draw_peripheral_glyph(p: QPainter, rect: QRectF, kind: str, color: QColor):
    """纯原创极简矢量外设线条图标：耳机 / 鼠标 / 键盘 / 手柄 / 电池。"""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(color, 1.4, Qt.PenStyle.SolidLine,
               Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    cx, cy = rect.center().x(), rect.center().y()
    k = (kind or "").strip()

    if "耳机" in k:
        p.drawArc(QRectF(cx - 5.2, cy - 5.2, 10.4, 9.8), 0 * 16, 180 * 16)
        p.drawRoundedRect(QRectF(cx - 6.2, cy - 0.5, 2.6, 4.9), 1.1, 1.1)
        p.drawRoundedRect(QRectF(cx + 3.6, cy - 0.5, 2.6, 4.9), 1.1, 1.1)
    elif "鼠标" in k:
        p.drawRoundedRect(QRectF(cx - 4.0, cy - 5.8, 8.0, 11.6), 3.8, 3.8)
        p.drawLine(QPointF(cx, cy - 3.4), QPointF(cx, cy - 1.1))
    elif "键盘" in k:
        p.drawRoundedRect(QRectF(cx - 6.2, cy - 4.0, 12.4, 8.0), 1.7, 1.7)
        for dx in (-3.2, 0.0, 3.2):
            p.drawPoint(QPointF(cx + dx, cy - 1.1))
        p.drawLine(QPointF(cx - 2.8, cy + 1.6), QPointF(cx + 2.8, cy + 1.6))
    elif "麦克风" in k or "mic" in k.lower():
        p.drawRoundedRect(QRectF(cx - 2.6, cy - 6.0, 5.2, 7.6), 2.5, 2.5)
        p.drawArc(QRectF(cx - 4.8, cy - 3.6, 9.6, 7.6), 180 * 16, 180 * 16)
        p.drawLine(QPointF(cx, cy + 4.0), QPointF(cx, cy + 6.0))
        p.drawLine(QPointF(cx - 2.4, cy + 6.0), QPointF(cx + 2.4, cy + 6.0))
    elif "手柄" in k:
        p.drawRoundedRect(QRectF(cx - 6.2, cy - 3.8, 12.4, 7.6), 3.2, 3.2)
        p.drawLine(QPointF(cx - 3.6, cy), QPointF(cx - 1.6, cy))
        p.drawLine(QPointF(cx - 2.6, cy - 1.0), QPointF(cx - 2.6, cy + 1.0))
        p.drawPoint(QPointF(cx + 2.6, cy - 0.8))
        p.drawPoint(QPointF(cx + 3.8, cy + 0.6))
    else:
        p.drawRoundedRect(QRectF(cx - 5.8, cy - 3.5, 10.0, 7.0), 1.5, 1.5)
        p.drawLine(QPointF(cx + 5.6, cy - 1.4), QPointF(cx + 5.6, cy + 1.4))
    p.restore()


# --- Win32 任务栏几何与全屏避让（纯微软公开 API）---

SAFE_FALLBACK_TRAY_W = 280


def _is_valid_taskbar_rect(tb_rect: Optional[Tuple[int, int, int, int]]) -> bool:
    if not tb_rect or len(tb_rect) != 4:
        return False
    tb_l, tb_t, tb_r, tb_b = tb_rect
    return (tb_r - tb_l >= 300) and (tb_b - tb_t >= 24)


def _is_valid_tray_rect(
    tb_rect: Tuple[int, int, int, int],
    tray_rect: Optional[Tuple[int, int, int, int]],
) -> bool:
    if not tray_rect or len(tray_rect) != 4:
        return False
    tb_l, tb_t, tb_r, tb_b = tb_rect
    tr_l, tr_t, tr_r, tr_b = tray_rect
    return (
        (tr_r - tr_l >= 60)
        and (tb_l + 100 < tr_l < tb_r - 60)
        and (tr_t >= tb_t - 4)
        and (tr_b <= tb_b + 4)
    )


def _compute_taskbar_bar_x(
    tb_rect: Optional[Tuple[int, int, int, int]],
    tray_rect: Optional[Tuple[int, int, int, int]],
    bar_w: int,
    right_margin: Optional[int],
    auto_right_margin: Optional[int] = None,
    first_valid_tray_ts: Optional[float] = None,
    now: Optional[float] = None,
) -> Tuple[Optional[int], Optional[int], Optional[float], int, bool]:
    """计算任务栏电量条的逻辑 X 坐标及防撞护栏（纯函数，便于单测）。

    返回: (x, new_auto_right_margin, new_first_valid_tray_ts, max_safe_right, tray_valid)
    当 tb_rect 非法时返回 (None, auto_right_margin, first_valid_tray_ts, 0, False)。
    """
    if not _is_valid_taskbar_rect(tb_rect):
        return None, auto_right_margin, first_valid_tray_ts, 0, False

    tb_l, tb_t, tb_r, tb_b = tb_rect
    bar_w = max(0, int(bar_w))
    tray_valid = _is_valid_tray_rect(tb_rect, tray_rect)

    raw_max_safe = (tray_rect[0] - 8) if tray_valid else (tb_r - SAFE_FALLBACK_TRAY_W)
    max_safe_right = max(tb_l + 8 + bar_w, int(raw_max_safe))

    new_auto = auto_right_margin
    new_first_ts = first_valid_tray_ts
    cur_ts = time.monotonic() if now is None else float(now)

    if right_margin is not None:
        desired_right = tb_r - int(right_margin)
        target_right = min(desired_right, max_safe_right)
    else:
        if tray_valid:
            tr_l = tray_rect[0]
            ideal_margin = max(8, tb_r - (tr_l - 20))
            if new_first_ts is None:
                new_first_ts = cur_ts
            if new_auto is None or (cur_ts - new_first_ts <= 20.0):
                new_auto = ideal_margin
            elif (new_auto - ideal_margin) > 80:
                new_auto = ideal_margin
        eff_margin = new_auto if new_auto is not None else SAFE_FALLBACK_TRAY_W
        target_right = min(tb_r - int(eff_margin), max_safe_right)

    min_x = tb_l + 8
    max_x = max(min_x, max_safe_right - bar_w)
    x = max(min_x, min(max_x, int(target_right - bar_w)))
    return x, new_auto, new_first_ts, max_safe_right, tray_valid


def _win32_taskbar_anchor() -> Tuple[Optional[Tuple[int, int, int, int]], Optional[Tuple[int, int, int, int]], bool]:
    """返回 (taskbar_rect, tray_rect, taskbar_visible)；物理像素。"""
    if os.name != "nt":
        return None, None, False
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW("Shell_TrayWnd", None)
        if not hwnd:
            return None, None, False
        visible = bool(user32.IsWindowVisible(hwnd))
        tb_rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(tb_rect)):
            return None, None, False
        tray_hwnd = user32.FindWindowExW(hwnd, None, "TrayNotifyWnd", None)
        tr_tuple = None
        if tray_hwnd:
            tr_rect = wintypes.RECT()
            if user32.GetWindowRect(tray_hwnd, ctypes.byref(tr_rect)):
                tr_tuple = (tr_rect.left, tr_rect.top, tr_rect.right, tr_rect.bottom)
        return (tb_rect.left, tb_rect.top, tb_rect.right, tb_rect.bottom), tr_tuple, visible
    except Exception:
        return None, None, False


def _is_foreground_fullscreen(tb_rect: Tuple[int, int, int, int]) -> bool:
    """检测前台窗口是否覆盖整个主屏幕（看全屏视频 / 全屏游戏时自动隐身）。"""
    if os.name != "nt":
        return False
    try:
        user32 = ctypes.windll.user32
        fg = user32.GetForegroundWindow()
        if not fg:
            return False
        cls_buf = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(fg, cls_buf, 64)
        cls_name = cls_buf.value
        if cls_name in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
            return False
        rc = wintypes.RECT()
        if not user32.GetWindowRect(fg, ctypes.byref(rc)):
            return False
        sw = user32.GetSystemMetrics(0)
        sh = user32.GetSystemMetrics(1)
        if sw <= 0 or sh <= 0:
            return False
        # 只要前台窗口完全包住屏幕（含任务栏区域），即视为全屏沉浸态
        return rc.left <= 0 and rc.top <= 0 and rc.right >= sw and rc.bottom >= sh
    except Exception:
        return False


def _apply_noactivate_toolwindow(hwnd: int):
    if os.name != "nt" or not hwnd:
        return
    try:
        user32 = ctypes.windll.user32
        GWL_EXSTYLE = -20
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_NOACTIVATE = 0x08000000
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
    except Exception:
        pass


def _ensure_above_taskbar(hwnd: int):
    """确保电量条 Z-order 始终浮在 Windows 任务栏上方，不被点任务栏压到底下。"""
    if os.name != "nt" or not hwnd:
        return
    try:
        user32 = ctypes.windll.user32
        HWND_TOPMOST = -1
        SWP_NOSIZE = 0x0001
        SWP_NOMOVE = 0x0002
        SWP_NOACTIVATE = 0x0010
        user32.SetWindowPos(
            wintypes.HWND(hwnd), wintypes.HWND(HWND_TOPMOST),
            0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )
    except Exception:
        pass


def _force_foreground(hwnd: int):
    """在非激活工具条弹出勾选面板时，显式激活面板确保每次点击 100% 稳定响应。"""
    if os.name != "nt" or not hwnd:
        return
    try:
        ctypes.windll.user32.SetForegroundWindow(wintypes.HWND(hwnd))
    except Exception:
        pass


class _DevicePickerPopup(QWidget):
    """与大文件夹/展开抽屉视觉完全一致的超椭圆设备勾选弹出面板。"""

    def __init__(
        self,
        rows: List[Dict],
        selected_keys: List[str],
        theme: str,
        opacity: float,
        locked: bool,
        on_toggle_key: Callable[[str], None],
        on_toggle_lock: Callable[[bool], None],
        on_refresh: Callable[[], None],
        on_hide_bar: Callable[[], None],
        parent=None,
    ):
        super().__init__(
            parent,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setMouseTracking(True)
        self._rows = list(rows or [])
        self._selected = set(selected_keys or [])
        self._all_mode = (len(self._selected) == 0)
        self._theme = theme
        self._opacity = opacity
        self._locked = bool(locked)
        self._on_toggle_key = on_toggle_key
        self._on_toggle_lock = on_toggle_lock
        self._on_refresh = on_refresh
        self._on_hide_bar = on_hide_bar
        self._hover_idx = -1
        self._hover_footer = ""  # "refresh" | "hide" | "lock" | ""
        self._opened_at = time.monotonic()

        self._w = 276
        row_count = max(1, len(self._rows))
        self._row_h = 32
        self._header_h = 34
        self._footer_h = 34
        self._h = self._header_h + row_count * self._row_h + self._footer_h + 12
        self.setFixedSize(self._w, self._h)

        # 三重自动关闭保障：监听失活 + 前台窗口轮询（点击桌面空白处/任务栏/其他窗口 120ms 内必关）
        self._fg_watch = QTimer(self)
        self._fg_watch.setInterval(120)
        self._fg_watch.timeout.connect(self._check_dismiss)
        self._fg_watch.start()

    def _check_dismiss(self):
        if time.monotonic() - self._opened_at < 0.25:
            return
        if os.name == "nt":
            try:
                fg = ctypes.windll.user32.GetForegroundWindow()
                if fg and int(fg) != int(self.winId()):
                    self.close()
                    return
            except Exception:
                pass
        if not self.isActiveWindow():
            self.close()

    def changeEvent(self, event):
        if event.type() == QEvent.Type.ActivationChange:
            if not self.isActiveWindow() and (time.monotonic() - self._opened_at >= 0.20):
                self.close()
        super().changeEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)

    def _is_checked(self, key: str) -> bool:
        return True if self._all_mode else (key in self._selected)

    def _row_rect(self, idx: int) -> QRectF:
        return QRectF(8, self._header_h + idx * self._row_h, self._w - 16, self._row_h - 2)

    def _lock_btn_rect(self) -> QRectF:
        return QRectF(self._w - 76, 8, 64, 22)

    def _footer_rects(self) -> Tuple[QRectF, QRectF]:
        fy = self._h - self._footer_h - 2
        half = (self._w - 20) / 2.0
        return QRectF(10, fy, half, self._footer_h - 4), QRectF(10 + half, fy, half, self._footer_h - 4)

    def mouseMoveEvent(self, event):
        pos = event.position()
        self._hover_idx = -1
        self._hover_footer = ""
        if self._lock_btn_rect().contains(pos):
            self._hover_footer = "lock"
        else:
            for i in range(len(self._rows)):
                if self._row_rect(i).contains(pos):
                    self._hover_idx = i
                    break
            if self._hover_idx < 0:
                r_ref, r_hide = self._footer_rects()
                if r_ref.contains(pos):
                    self._hover_footer = "refresh"
                elif r_hide.contains(pos):
                    self._hover_footer = "hide"
        self.setCursor(
            Qt.CursorShape.PointingHandCursor
            if (self._hover_idx >= 0 or self._hover_footer)
            else Qt.CursorShape.ArrowCursor
        )
        self.update()

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position()
        if self._lock_btn_rect().contains(pos):
            self._locked = not self._locked
            self._on_toggle_lock(self._locked)
            self.update()
            return
        for i, row in enumerate(self._rows):
            if self._row_rect(i).contains(pos):
                key = str(row.get("key") or "")
                if key:
                    if self._all_mode:
                        self._all_mode = False
                        self._selected = {str(r.get("key") or "") for r in self._rows if r.get("key")}
                    if key in self._selected:
                        self._selected.discard(key)
                    else:
                        self._selected.add(key)
                    self._on_toggle_key(key)
                    self.update()
                return
        r_ref, r_hide = self._footer_rects()
        if r_ref.contains(pos):
            self._on_refresh()
            self.close()
        elif r_hide.contains(pos):
            self._on_hide_bar()
            self.close()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        pal = _theme_palette(self._theme, self._opacity)
        rect = QRectF(1, 1, self._w - 2, self._h - 2)
        path = create_squircle_path(rect, 14.0)
        grad = QLinearGradient(0, rect.top(), 0, rect.bottom())
        grad.setColorAt(0.0, pal["popup_top"])
        grad.setColorAt(1.0, pal["popup_bot"])
        p.fillPath(path, grad)
        draw_liquid_glass(p, path, rect, 14.0, self._theme)

        # 标题 + 右侧「已固定 / 可拖动」位置锁胶囊
        p.setFont(_tb_font(11, QFont.Weight.Medium))
        p.setPen(pal["muted"])
        p.drawText(QRectF(14, 9, self._w - 96, 20),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   "任务栏显示外设")

        lock_r = self._lock_btn_rect()
        if self._locked:
            bg_c = QColor(59, 130, 246, 52 if self._hover_footer == "lock" else 36)
            bd_c = QColor(96, 165, 250, 140)
            fg_c = QColor("#60a5fa") if self._theme != "light" else QColor("#2563eb")
            lock_txt = "已固定"
        else:
            bg_c = pal["hover"] if self._hover_footer == "lock" else QColor(255, 255, 255, 12 if self._theme != "light" else 18)
            bd_c = pal["divider"]
            fg_c = pal["pri"] if self._hover_footer == "lock" else pal["muted"]
            lock_txt = "固定位置"
        p.setPen(QPen(bd_c, 0.9))
        p.setBrush(bg_c)
        p.drawRoundedRect(lock_r, 6.0, 6.0)
        p.setFont(_tb_font(10, QFont.Weight.Medium))
        p.setPen(fg_c)
        p.drawText(lock_r, Qt.AlignmentFlag.AlignCenter, lock_txt)

        if not self._rows:
            p.setFont(_tb_font(12, QFont.Weight.Normal))
            p.setPen(pal["muted"])
            p.drawText(QRectF(14, self._header_h, self._w - 28, self._row_h),
                       Qt.AlignmentFlag.AlignCenter, "暂未检测到无线外设")
        else:
            for i, row in enumerate(self._rows):
                rr = self._row_rect(i)
                if i == self._hover_idx:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(pal["hover"])
                    p.drawRoundedRect(rr, 7.0, 7.0)
                key = str(row.get("key") or "")
                checked = self._is_checked(key)
                cb = QRectF(rr.left() + 8, rr.center().y() - 7, 14, 14)
                if checked:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(pal["accent"])
                    p.drawRoundedRect(cb, 3.5, 3.5)
                    ck = QPen(QColor("#ffffff"), 1.6, Qt.PenStyle.SolidLine,
                              Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
                    p.setPen(ck)
                    p.drawLine(QPointF(cb.left() + 3.2, cb.center().y() + 0.3),
                               QPointF(cb.left() + 5.8, cb.bottom() - 3.4))
                    p.drawLine(QPointF(cb.left() + 5.8, cb.bottom() - 3.4),
                               QPointF(cb.right() - 2.9, cb.top() + 3.7))
                else:
                    p.setPen(QPen(pal["cb_border"], 1.1))
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.drawRoundedRect(cb, 3.5, 3.5)

                label = str(row.get("label") or "外设")
                pct = row.get("percent")
                low = bool(row.get("low"))
                pct_str = f"{int(pct)}%" if pct is not None else ("有线" if row.get("wired") else "—")

                p.setFont(_tb_font(12, QFont.Weight.Normal))
                p.setPen(pal["pri"] if checked else pal["muted"])
                fm = p.fontMetrics()
                name_w = int(rr.width() - 82)
                p.drawText(QRectF(cb.right() + 9, rr.top(), name_w, rr.height()),
                           Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                           fm.elidedText(label, Qt.TextElideMode.ElideRight, max(40, name_w)))

                p.setFont(_tb_font(12, QFont.Weight.DemiBold if low else QFont.Weight.Medium))
                p.setPen(pal["low_fg"] if low else pal["sec"])
                p.drawText(QRectF(rr.right() - 52, rr.top(), 44, rr.height()),
                           Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, pct_str)

        # 底部分割线与操作项
        div_y = self._h - self._footer_h - 4
        p.setPen(QPen(pal["divider"], 1.0))
        p.drawLine(QPointF(12, div_y), QPointF(self._w - 12, div_y))

        r_ref, r_hide = self._footer_rects()
        for tag, r_box, text, align in (
            ("refresh", r_ref, "立即刷新电量", Qt.AlignmentFlag.AlignLeft),
            ("hide", r_hide, "隐藏任务栏电量", Qt.AlignmentFlag.AlignRight),
        ):
            if self._hover_footer == tag:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(pal["hover"])
                p.drawRoundedRect(r_box, 6.0, 6.0)
            p.setFont(_tb_font(11, QFont.Weight.Normal))
            p.setPen(pal["pri"] if self._hover_footer == tag else pal["muted"])
            p.drawText(r_box.adjusted(6, 0, -6, 0), align | Qt.AlignmentFlag.AlignVCenter, text)


class TaskbarBatteryBar(QWidget):
    """嵌入 Windows 任务栏托盘区左侧的极简外设电量条（复用 Stacky 超椭圆磨砂风格）。"""

    selection_changed = Signal(list)
    right_margin_changed = Signal(int)
    offset_changed = Signal(int)
    lock_changed = Signal(bool)
    refresh_requested = Signal()
    hide_requested = Signal()

    BAR_H = 30
    SEG_PAD_X = 6

    def __init__(self, config_manager=None, parent=None):
        super().__init__(
            parent,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)

        self.config_manager = config_manager
        self.theme = "dark"
        self.opacity = 0.90
        self._rows: List[Dict] = []
        self._selected_keys: List[str] = []
        self._right_margin: Optional[int] = None
        self._auto_right_margin: Optional[int] = None
        self._first_valid_tray_ts: Optional[float] = None
        self._offset_x: int = 0
        self._locked: bool = False
        self._enabled = True
        self._drag_start_x = 0
        self._drag_orig_right_margin: int = SAFE_FALLBACK_TRAY_W
        self._drag_tb_rect: Optional[Tuple[int, int, int, int]] = None
        self._drag_tray_rect: Optional[Tuple[int, int, int, int]] = None
        self._last_tb_rect: Optional[Tuple[int, int, int, int]] = None
        self._last_tray_rect: Optional[Tuple[int, int, int, int]] = None
        self._dragging = False
        self._drag_moved = False
        self._hovered = False
        self._popup_closed_at = 0.0
        self._active_popup = None
        self._seg_rects: List[Tuple[QRectF, Dict]] = []

        self._load_prefs()

        self._sync_timer = QTimer(self)
        self._sync_timer.setInterval(1200)
        self._sync_timer.timeout.connect(self._reposition_on_taskbar)

    def _load_prefs(self):
        if self.config_manager is None:
            return
        self.theme = str(self.config_manager.get("theme", "dark") or "dark").lower()
        self.opacity = float(self.config_manager.get("opacity", 0.90) or 0.90)
        hc = self.config_manager.get_home_cards_config()
        keys = hc.get("taskbar_battery_keys")
        self._selected_keys = [str(k) for k in keys] if isinstance(keys, list) else []
        raw_rm = hc.get("taskbar_battery_right_margin")
        if raw_rm is not None and not isinstance(raw_rm, bool):
            try:
                val = int(raw_rm)
                self._right_margin = val if val >= 0 else None
            except Exception:
                self._right_margin = None
        else:
            self._right_margin = None
        # 首次迁移保护：若 taskbar_battery_right_margin 为 None，绝不叠加旧版被污染的 offset_x
        try:
            self._offset_x = int(hc.get("taskbar_battery_offset_x", 0) or 0)
        except Exception:
            self._offset_x = 0
        self._locked = bool(hc.get("taskbar_battery_locked", False))

    def set_theme(self, theme: str, opacity: Optional[float] = None):
        self.theme = (theme or "dark").strip().lower()
        if opacity is not None:
            self.opacity = float(opacity)
        self.update()

    def set_rows(self, rows: List[Dict]):
        self._rows = list(rows or [])
        self._recompute_size()
        self._reposition_on_taskbar()
        self.update()

    def _visible_rows(self) -> List[Dict]:
        valid = [r for r in self._rows if r.get("percent") is not None or r.get("wired")]
        if not valid:
            return []
        if not self._selected_keys:
            return valid[:4]
        picked = [r for r in valid if str(r.get("key") or "") in self._selected_keys]
        return picked[:5]

    def _recompute_size(self):
        vis = self._visible_rows()
        fm = QFontMetrics(_tb_font(12, QFont.Weight.DemiBold))
        if not vis:
            # 全部取消勾选或暂无外设时收缩成一个极轻 32px 小图标入口，方便随时再点开勾选
            self.setFixedSize(34, self.BAR_H)
            return
        total_w = self.SEG_PAD_X * 2
        for r in vis:
            pct = r.get("percent")
            txt = f"{int(pct)}%" if pct is not None else "有线"
            total_w += 22 + fm.horizontalAdvance(txt) + 12
        self.setFixedSize(max(64, int(total_w)), self.BAR_H)

    def start(self):
        self._enabled = True
        self._recompute_size()
        self._reposition_on_taskbar()
        if not self._sync_timer.isActive():
            self._sync_timer.start()

    def stop(self):
        self._enabled = False
        self._sync_timer.stop()
        self.hide()

    def _logical_anchor_rects(
        self,
    ) -> Tuple[Optional[Tuple[int, int, int, int]], Optional[Tuple[int, int, int, int]], bool]:
        app = QApplication.instance()
        tb_rect, tray_rect, tb_visible = _win32_taskbar_anchor()
        if not tb_rect:
            return None, None, False
        scr = app.primaryScreen() if app is not None else None
        dpr = max(1.0, float(scr.devicePixelRatio() if scr is not None else 1.0))
        tb_log = tuple(int(round(v / dpr)) for v in tb_rect)
        tr_log = tuple(int(round(v / dpr)) for v in tray_rect) if tray_rect else None
        return tb_log, tr_log, tb_visible

    def _reposition_on_taskbar(self):
        if not self._enabled or not self._rows:
            self.hide()
            return
        app = QApplication.instance()
        if app is not None and app.platformName() == "offscreen":
            return
        tb_rect_phys, tray_rect_phys, tb_visible = _win32_taskbar_anchor()
        if not tb_rect_phys or not tb_visible or _is_foreground_fullscreen(tb_rect_phys):
            if self.isVisible():
                self.hide()
            return
        scr = app.primaryScreen() if app is not None else None
        dpr = max(1.0, float(scr.devicePixelRatio() if scr is not None else 1.0))
        tb_log = tuple(int(round(v / dpr)) for v in tb_rect_phys)
        tr_log = tuple(int(round(v / dpr)) for v in tray_rect_phys) if tray_rect_phys else None

        x, new_auto, new_first_ts, _max_safe_right, _tray_valid = _compute_taskbar_bar_x(
            tb_rect=tb_log,
            tray_rect=tr_log,
            bar_w=self.width(),
            right_margin=self._right_margin,
            auto_right_margin=self._auto_right_margin,
            first_valid_tray_ts=self._first_valid_tray_ts,
        )
        if x is None:
            return

        self._last_tb_rect = tb_log
        self._last_tray_rect = tr_log
        self._auto_right_margin = new_auto
        self._first_valid_tray_ts = new_first_ts

        _tb_l, tb_t, _tb_r, tb_b = tb_log
        tb_h = max(32, tb_b - tb_t)
        y = tb_t + max(2, (tb_h - self.height()) // 2)
        if self.x() != x or self.y() != y:
            self.move(x, y)
        if not self.isVisible():
            self.show()
            _apply_noactivate_toolwindow(int(self.winId()))
        _ensure_above_taskbar(int(self.winId()))

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_moved = False
            self._drag_start_x = int(event.globalPosition().x())
            tb_log = self._last_tb_rect
            tr_log = self._last_tray_rect
            if tb_log is None or not _is_valid_taskbar_rect(tb_log):
                tb_log, tr_log, _ = self._logical_anchor_rects()
            self._drag_tb_rect = tb_log
            self._drag_tray_rect = tr_log
            if tb_log is not None and _is_valid_taskbar_rect(tb_log):
                tb_r = tb_log[2]
                self._drag_orig_right_margin = max(8, tb_r - (self.x() + self.width()))
            else:
                self._drag_orig_right_margin = SAFE_FALLBACK_TRAY_W
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            self._open_picker()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._dragging and not self._locked and (event.buttons() & Qt.MouseButton.LeftButton):
            dx = int(event.globalPosition().x()) - self._drag_start_x
            if abs(dx) >= 10:
                self._drag_moved = True
                tb_log = self._drag_tb_rect if _is_valid_taskbar_rect(self._drag_tb_rect) else self._last_tb_rect
                tr_log = self._drag_tray_rect if self._drag_tray_rect is not None else self._last_tray_rect
                if tb_log is not None and _is_valid_taskbar_rect(tb_log):
                    tb_l, _tb_t, tb_r, _tb_b = tb_log
                    tray_valid = _is_valid_tray_rect(tb_log, tr_log)
                    raw_max_safe = (tr_log[0] - 8) if tray_valid else (tb_r - SAFE_FALLBACK_TRAY_W)
                    max_safe_right = max(tb_l + 8 + self.width(), int(raw_max_safe))
                    new_margin = self._drag_orig_right_margin - dx
                    min_margin = max(8, tb_r - max_safe_right)
                    max_margin = max(min_margin, tb_r - (tb_l + 8 + self.width()))
                    self._right_margin = max(min_margin, min(max_margin, int(new_margin)))
                    self._reposition_on_taskbar()
            event.accept()
            return
        # 悬停具体外设段时动态更新完整设备名 Tooltip
        pos = event.position()
        drag_hint = "位置已固定（点击面板可解锁拖动）" if self._locked else "按住左右拖动微调"
        tip = f"点击选择要在任务栏显示的外设（{drag_hint}）"
        for rect, r in self._seg_rects:
            if rect.contains(pos):
                pct = r.get("percent")
                pct_s = f"{int(pct)}%" if pct is not None else ("有线供电" if r.get("wired") else "未上报")
                tip = f"{r.get('label', '外设')}：{pct_s}\n点击勾选要显示的外设 · {drag_hint}"
                break
        if self.toolTip() != tip:
            self.setToolTip(tip)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            if self._drag_moved and not self._locked and self._right_margin is not None:
                self.right_margin_changed.emit(int(self._right_margin))
            else:
                self._open_picker()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _set_locked(self, locked: bool):
        self._locked = bool(locked)
        self.lock_changed.emit(self._locked)

    def _toggle_device_key(self, key: str):
        all_keys = [str(r.get("key") or "") for r in self._rows if r.get("key")]
        if not self._selected_keys:
            cur = set(all_keys)
        else:
            cur = set(self._selected_keys)
        if key in cur:
            cur.discard(key)
        else:
            cur.add(key)
        # 若全部选满则保持明确列表（允许用户自由逐项取消，甚至全取消仅留小图标）
        self._selected_keys = sorted(cur)
        self.selection_changed.emit(list(self._selected_keys))
        self._recompute_size()
        self._reposition_on_taskbar()
        self.update()

    def _open_picker(self):
        # 若刚因点击本条而关闭了面板，短时间内不立即重开
        if time.monotonic() - getattr(self, "_popup_closed_at", 0.0) < 0.18:
            return
        old = getattr(self, "_active_popup", None)
        if old is not None:
            try:
                if old.isVisible():
                    old.close()
                    self._active_popup = None
                    return
            except RuntimeError:
                pass
            self._active_popup = None

        popup = _DevicePickerPopup(
            rows=self._rows,
            selected_keys=self._selected_keys,
            theme=self.theme,
            opacity=self.opacity,
            locked=self._locked,
            on_toggle_key=self._toggle_device_key,
            on_toggle_lock=self._set_locked,
            on_refresh=lambda: self.refresh_requested.emit(),
            on_hide_bar=lambda: self.hide_requested.emit(),
            parent=None,
        )
        def _on_popup_destroyed(*_):
            self._popup_closed_at = time.monotonic()
            self._active_popup = None
            self.update()
        popup.destroyed.connect(_on_popup_destroyed)

        g = self.mapToGlobal(QPoint(0, 0))
        scr = QApplication.primaryScreen().geometry()
        px = max(scr.left() + 8, min(scr.right() - popup.width() - 8, g.x() + self.width() - popup.width()))
        py = max(scr.top() + 8, g.y() - popup.height() - 8)
        popup.move(px, py)
        popup.show()
        popup.raise_()
        popup.activateWindow()
        _force_foreground(int(popup.winId()))
        self._active_popup = popup
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        pal = _theme_palette(self.theme, self.opacity)
        is_light = (self.theme == "light")

        # 默认透明无硬底框，彻底融入透明/浅色/深色 Windows 任务栏；
        # 仅在鼠标悬停或弹出勾选面板时浮现 Stacky 同源超椭圆轻磨砂微底。
        popup_open = False
        try:
            popup_open = bool(self._active_popup is not None and self._active_popup.isVisible())
        except RuntimeError:
            popup_open = False

        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        path = create_squircle_path(rect, 9.0)
        # 轻盈半透烟雾玻璃胶囊：在 TranslucentTB 全透明任务栏 + 浅色壁纸下依然清晰可读，
        # 同时保持与桌面大文件夹一致的柔和通透质感，告别生硬黑底。
        if is_light:
            fill_c = QColor(248, 250, 253, 198 if (self._hovered or popup_open) else 168)
            rim_c = QColor(15, 23, 42, 36 if (self._hovered or popup_open) else 24)
        else:
            fill_c = QColor(24, 24, 28, 168 if (self._hovered or popup_open) else 128)
            rim_c = QColor(255, 255, 255, 44 if (self._hovered or popup_open) else 26)
        p.fillPath(path, fill_c)
        p.strokePath(path, QPen(rim_c, 0.85))

        vis = self._visible_rows()
        self._seg_rects = []
        if not vis:
            draw_peripheral_glyph(p, QRectF((self.width() - 16) / 2.0, (self.height() - 16) / 2.0, 16, 16),
                                  "电源", pal["glyph"])
            return

        fm = QFontMetrics(_tb_font(12, QFont.Weight.DemiBold))
        x = float(self.SEG_PAD_X)
        for r in vis:
            pct = r.get("percent")
            low = bool(r.get("low"))
            txt = f"{int(pct)}%" if pct is not None else "有线"
            tw = fm.horizontalAdvance(txt)
            seg_w = 22.0 + tw + 10.0
            seg_r = QRectF(x, 3.0, seg_w, self.height() - 6.0)
            self._seg_rects.append((seg_r, r))

            if low:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(pal["low_bg"])
                p.drawRoundedRect(seg_r, 6.0, 6.0)

            fg_glyph = pal["low_fg"] if low else pal["glyph"]
            fg_text = pal["low_fg"] if low else pal["pri"]
            draw_peripheral_glyph(p, QRectF(x + 4.0, (self.height() - 16.0) / 2.0, 16.0, 16.0),
                                  str(r.get("kind") or ""), fg_glyph)
            p.setFont(_tb_font(12, QFont.Weight.DemiBold))
            p.setPen(fg_text)
            p.drawText(QRectF(x + 22.0, 0.0, tw + 6.0, self.height()),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, txt)
            x += seg_w + 2.0
