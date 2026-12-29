"""home_cards.py - 桌面智能建议堆叠卡（此刻建议 ⇄ 外设电量全景）与可选独立电量卡。

继承桌面小组件基类，复用无极缩放、网格白框落位与统一右键菜单。
数据不足时不编造：建议只取真实应用，电量读不到显示「—」，有线显示「有线」。
"""

import os
import time
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, QRectF, QSize
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QGridLayout, QLabel, QMenu, QPushButton,
                               QToolButton, QWidget)

import usage_tracker
from desktop_widgets import (BaseDesktopWidgetWindow, MARGIN_SHADOW,
                             _get_widget_menu_qss, finish_widget_menu)
from icon_utils import get_app_icon_pixmap
from widgets import safe_launch_target

def _short_device_label(row: Dict) -> str:
    label = str(row.get("label") or "外设").strip()
    return label[:6] if len(label) > 6 else label

_SCENE_RULES: List[Tuple[str, set, set]] = [
    ("游戏",
     {"steam.exe", "wegame.exe", "yuanshen.exe", "starrail.exe",
      "mumuplayer.exe", "epicgameslauncher.exe", "battle.net.exe"},
     {"游戏", "加速"}),
    ("开发",
     {"code.exe", "cursor.exe", "windsurf.exe", "pycharm64.exe", "idea64.exe",
      "devenv.exe", "windowsterminal.exe", "antigravity.exe", "zcode.exe"},
     {"开发设计"}),
    ("办公",
     {"winword.exe", "excel.exe", "powerpnt.exe", "wps.exe",
      "obsidian.exe", "onenote.exe", "notion.exe"},
     {"工作办公"}),
    ("影音",
     {"qqmusic.exe", "cloudmusic.exe", "potplayermini64.exe",
      "vlc.exe", "bilibili.exe"},
     {"影音娱乐"}),
]


def _period_label(hour: int) -> str:
    if 5 <= hour < 9:
        return "清晨"
    if 9 <= hour < 12:
        return "上午"
    if 12 <= hour < 14:
        return "午间"
    if 14 <= hour < 18:
        return "下午"
    if 18 <= hour < 23:
        return "晚间"
    return "深夜"


def _running_process_names() -> set:
    try:
        import psutil
        return {(p.info.get("name") or "").lower()
                for p in psutil.process_iter(["name"])}
    except Exception:
        return set()


def detect_desktop_context(battery_rows: Optional[List[Dict]] = None,
                           now: Optional[float] = None,
                           proc_names: Optional[set] = None) -> Dict:
    """基于本地时段、活跃进程与外设状态的轻量情境感知，文案保持克制中性。"""
    ts = now if now is not None else time.time()
    period = _period_label(time.localtime(ts).tm_hour)
    procs = proc_names if proc_names is not None else _running_process_names()

    scene_tag = ""
    boost_categories = set()
    for sc_tag, targets, cats in _SCENE_RULES:
        if procs & targets:
            scene_tag = sc_tag
            boost_categories |= set(cats)
            break

    rows = list(battery_rows or [])
    audio_online = any(
        r.get("kind") == "耳机" and (r.get("percent") is not None or r.get("wired"))
        for r in rows
    )
    if audio_online:
        boost_categories.add("影音娱乐")

    parts = [period]
    if scene_tag:
        parts.append(scene_tag)
    if audio_online:
        parts.append("耳机已连")

    low_rows = [r for r in rows if r.get("low")]
    low_rows.sort(key=lambda r: r.get("percent") if r.get("percent") is not None else 999)
    return {
        "title": "常用推荐",
        "subtitle": " · ".join(parts),
        "scene_tag": scene_tag,
        "boost_categories": boost_categories,
        "audio_online": audio_online,
        "low_rows": low_rows,
    }


class GlassPanel(QWidget):
    """固定 Dock 用的纯圆角玻璃：填色 + 极淡内描边。"""

    def __init__(self, parent=None, radius: int = 26, tint: Optional[QColor] = None):
        super().__init__(parent)
        self.radius = radius
        self.tint = tint
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        font = QFont()
        font.setFamilies(["Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI"])
        self.setFont(font)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1),
                            self.radius, self.radius)
        painter.fillPath(path, self.tint or QColor(16, 19, 28, 215))
        painter.strokePath(path, QPen(QColor(255, 255, 255, 20), 0.6))


class _AppButton(QToolButton):
    """真实应用图标 + 名称；按推荐卡片独立的双击/单击设置启动，右键可排除推荐。"""

    def __init__(self, parent, on_dismiss=None, open_mode: str = "single",
                 get_open_mode=None):
        super().__init__(parent)
        self.path = ""
        self._raw_name = ""
        self._on_dismiss = on_dismiss
        self.open_mode = open_mode
        self._get_open_mode = get_open_mode
        self._last_launch_ts = 0.0
        self.setAutoRaise(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.set_light_mode(False)
        self.clicked.connect(self._on_clicked)

    def _resolve_open_mode(self) -> str:
        if callable(self._get_open_mode):
            try:
                mode = self._get_open_mode()
                if mode in ("single", "double"):
                    return mode
            except Exception:
                pass
        return self.open_mode if self.open_mode in ("single", "double") else "double"

    def set_light_mode(self, is_light: bool):
        if is_light:
            fg = "rgba(15,23,42,232)"
            hover = "rgba(15,23,42,16)"
        else:
            fg = "rgba(255,255,255,222)"
            hover = "rgba(255,255,255,18)"
        self.setStyleSheet(
            f"QToolButton {{ border:0; background:transparent; color:{fg};"
            " font-family:'Microsoft YaHei UI','Segoe UI';"
            " font-size:12px; padding:2px 2px; }}"
            f" QToolButton:hover {{ background:{hover}; border-radius:10px; }}")

    def set_item(self, item: Dict, icon: int = 44, max_text_w: int = 64):
        self.path = item.get("path", "")
        raw = item.get("name") or os.path.basename(self.path)
        self._raw_name = raw
        elided = self.fontMetrics().elidedText(
            raw, Qt.TextElideMode.ElideRight, max(44, int(max_text_w))
        )
        pix = get_app_icon_pixmap(self.path, item.get("name", ""), 64, "")
        self.setIcon(pix)
        self.setIconSize(QSize(icon, icon))
        self.setText(elided)
        self.setToolTip(raw)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)

    def _on_clicked(self):
        if self._resolve_open_mode() == "single":
            self._launch()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self._resolve_open_mode() == "double":
                self._launch()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _launch(self):
        if not self.path:
            return
        now = time.monotonic()
        if now - self._last_launch_ts < 0.35:
            return
        self._last_launch_ts = now
        safe_launch_target(self.path)

    def contextMenuEvent(self, event):
        if not self._on_dismiss or not self.path:
            return
        menu = QMenu(self)
        win = self.window()
        if win is not None and hasattr(win, "theme"):
            menu.setStyleSheet(_get_widget_menu_qss(getattr(win, "theme", "dark")))
        action = menu.addAction("不再推荐")
        if action and menu.exec(event.globalPos()) == action:
            self._on_dismiss(self.path)


class _BatteryBarRow(QWidget):
    """堆叠卡外设页单行：设备短名 + 彩色圆角电量条 + 右侧状态值。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._name = "—"
        self._percent: Optional[int] = None
        self._wired = False
        self._low = False
        self._light = False
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def set_light_mode(self, is_light: bool):
        if self._light != bool(is_light):
            self._light = bool(is_light)
            self.update()

    def set_data(self, row: Optional[Dict]):
        if not row:
            self._name = ""
            self._percent = None
            self._wired = False
            self._low = False
        else:
            self._name = (row.get("label") or _short_device_label(row)).strip()
            self._percent = row.get("percent")
            self._wired = bool(row.get("wired"))
            self._low = bool(row.get("low"))
        self.update()

    def paintEvent(self, event):
        if not self._name:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()

        name_w = min(132, max(92, int(w * 0.44)))
        val_w = min(48, max(38, int(w * 0.17)))
        bar_x = name_w + 8
        bar_w = max(36, w - name_w - val_w - 16)
        bar_h = 4
        bar_y = (h - bar_h) // 2

        font = self.font()
        font.setFamilies(["Microsoft YaHei UI", "Segoe UI"])
        font.setPixelSize(12)
        font.setHintingPreference(QFont.HintingPreference.PreferFullHinting)
        painter.setFont(font)

        # 左侧完整设备型号（超宽时优雅省略）
        is_light = self._light
        disp_name = painter.fontMetrics().elidedText(
            self._name, Qt.TextElideMode.ElideRight, name_w
        )
        if self._low:
            name_color = QColor("#dc2626") if is_light else QColor("#f87171")
        else:
            name_color = QColor(15, 23, 42, 228) if is_light else QColor(255, 255, 255, 218)
        painter.setPen(name_color)
        painter.drawText(QRectF(0, 0, name_w, h),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         disp_name)

        # 中间进度槽
        track = QPainterPath()
        track.addRoundedRect(QRectF(bar_x, bar_y, bar_w, bar_h), 2.0, 2.0)
        painter.fillPath(track, QColor(15, 23, 42, 22) if is_light else QColor(255, 255, 255, 20))

        if self._wired:
            fill_color = None
            ratio = 0.0
            val_text = "有线"
            val_color = QColor(51, 65, 85, 195) if is_light else QColor(255, 255, 255, 148)
        elif self._percent is None:
            fill_color = None
            ratio = 0.0
            val_text = "—"
            val_color = QColor(100, 116, 139, 140) if is_light else QColor(255, 255, 255, 86)
        else:
            pct = max(0, min(100, int(self._percent)))
            ratio = pct / 100.0
            if self._low:
                fill_color = QColor("#dc2626") if is_light else QColor("#e57373")
                val_color = QColor("#dc2626") if is_light else QColor("#f87171")
            elif pct <= 50:
                fill_color = QColor("#d97706") if is_light else QColor("#e5b567")
                val_color = QColor(30, 41, 59, 220) if is_light else QColor(255, 255, 255, 205)
            else:
                fill_color = QColor("#16a34a") if is_light else QColor("#67c587")
                val_color = QColor(30, 41, 59, 220) if is_light else QColor(255, 255, 255, 205)
            val_text = f"{pct}%"

        if fill_color is not None and ratio > 0:
            fw = max(6.0, bar_w * ratio)
            fill = QPainterPath()
            fill.addRoundedRect(QRectF(bar_x, bar_y, fw, bar_h), 2.0, 2.0)
            painter.fillPath(fill, fill_color)

        # 右侧数值/状态
        painter.setPen(val_color)
        painter.drawText(QRectF(w - val_w, 0, val_w, h),
                         Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                         val_text)
        painter.end()


class SceneSuggestionCard(BaseDesktopWidgetWindow):
    """双页智能堆叠建议卡：第 1 页动态情境应用推荐，第 2 页外设电量全景。

    支持鼠标滚轮上下翻页、右上角交互胶囊点击切换与低电量自动预警。
    """

    def __init__(self, items: List[Dict], limit: int = 8, width: int = 520,
                 height: int = 236, config_manager=None, manager=None, parent=None):
        super().__init__(card_w=width, card_h=height, parent=parent,
                         config_manager=config_manager)
        self.manager = manager
        self._items = items
        self._limit = limit
        self._icon = 44
        self._name_len = 7
        self._page = 0  # 0: 此刻建议, 1: 外设电量
        self._battery_rows: List[Dict] = []
        self._battery_loaded = False
        self._last_wheel_ts = 0.0
        self._context: Dict = detect_desktop_context([])

        cw = QWidget(self)
        self.content_widget = cw
        # 单行极简分段顶栏：纯文字「常用 / 外设」切换 + 右侧极轻状态
        self._tab_apps = QPushButton("常用", cw)
        self._tab_apps.setCursor(Qt.CursorShape.PointingHandCursor)
        self._tab_apps.clicked.connect(lambda: self.set_page(0))
        self.title = self._tab_apps

        self._tab_bat = QPushButton("外设", cw)
        self._tab_bat.setCursor(Qt.CursorShape.PointingHandCursor)
        self._tab_bat.clicked.connect(lambda: self.set_page(1))
        self.tag = self._tab_bat

        self.sub = QPushButton("", cw)
        self.sub.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sub.clicked.connect(self.toggle_page)

        # 第 1 页：2×4 应用矩阵容器
        self._apps_layer = QWidget(cw)
        self._apps_layer.setStyleSheet("background:transparent;")
        self.grid = QGridLayout(self._apps_layer)
        self.buttons = []
        for i in range(limit):
            button = _AppButton(
                self._apps_layer,
                on_dismiss=self._dismiss,
                open_mode="double",
                get_open_mode=self._get_open_mode,
            )
            self.grid.addWidget(button, i // 4, i % 4)
            self.buttons.append(button)
        self._apps_empty = QLabel("使用常用应用后将自动出现在这里", self._apps_layer)
        self._apps_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._apps_empty.setWordWrap(True)
        self._apps_empty.hide()

        # 第 2 页：5 台外设电量进度条容器
        self._battery_layer = QWidget(cw)
        self._battery_layer.setStyleSheet("background:transparent;")
        self._battery_bars: List[_BatteryBarRow] = []
        for _ in range(5):
            self._battery_bars.append(_BatteryBarRow(self._battery_layer))
        self._battery_empty = QLabel("未检测到蓝牙或无线外设", self._battery_layer)
        self._battery_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._battery_empty.hide()
        self._battery_layer.hide()

        # 右侧极细 2 点页码指示器
        self._dots: List[QPushButton] = []
        for idx in range(2):
            dot = QPushButton("", cw)
            dot.setCursor(Qt.CursorShape.PointingHandCursor)
            dot.clicked.connect(lambda _=False, p=idx: self.set_page(p))
            self._dots.append(dot)

        self._relayout()
        self.refresh()

    def _relayout(self):
        w, h = self.card_w, self.card_h
        self.content_widget.setGeometry(MARGIN_SHADOW, MARGIN_SHADOW, w, h)
        compact = w < 460
        pad_x = 18 if compact else 22
        right_rail = 12
        self._tab_apps.setGeometry(pad_x, 12, 40, 26)
        self._tab_bat.setGeometry(pad_x + 44, 12, 40, 26)
        sub_x = pad_x + 92
        self.sub.setGeometry(sub_x, 12, max(60, w - sub_x - pad_x), 26)

        body_top = 46
        body_w = max(120, w - right_rail)
        body_h = max(90, h - body_top - 12)
        self._apps_layer.setGeometry(0, body_top, body_w, body_h)
        self.grid.setContentsMargins(pad_x - 2, 4, max(8, pad_x - 4), 4)
        self.grid.setSpacing(6 if compact else 10)
        self._icon = 38 if compact else 44
        self._name_w = max(48, (body_w - pad_x * 2 - 18) // 4)
        if hasattr(self, "_apps_empty") and self._apps_empty is not None:
            self._apps_empty.setGeometry(pad_x, 0, max(80, body_w - pad_x * 2), body_h)
            is_light_a = (getattr(self, "theme", "dark") == "light")
            c_a = "rgba(15,23,42,0.48)" if is_light_a else "rgba(255,255,255,0.46)"
            self._apps_empty.setStyleSheet(
                f"color:{c_a};font-size:12px;font-family:'Microsoft YaHei UI','Segoe UI',sans-serif;background:transparent;"
            )

        self._battery_layer.setGeometry(pad_x, body_top + 4,
                                        max(120, w - pad_x * 2 - right_rail),
                                        max(86, body_h - 8))
        bw = self._battery_layer.width()
        bh = self._battery_layer.height()
        row_h = max(22, (bh - 6) // 5)
        for i, bar in enumerate(self._battery_bars):
            bar.setGeometry(0, i * row_h, bw, max(20, row_h - 2))
        if hasattr(self, "_battery_empty") and self._battery_empty is not None:
            self._battery_empty.setGeometry(0, 0, bw, bh)
            is_light_e = (getattr(self, "theme", "dark") == "light")
            c_e = "rgba(15,23,42,0.48)" if is_light_e else "rgba(255,255,255,0.46)"
            self._battery_empty.setStyleSheet(
                f"color:{c_e};font-size:12px;font-family:'Microsoft YaHei UI','Segoe UI',sans-serif;background:transparent;"
            )

        # 右侧极简 2 点指示器
        is_light = (getattr(self, "theme", "dark") == "light")
        dot_x = max(8, w - 9)
        mid_y = body_top + body_h // 2
        for i, dot in enumerate(self._dots):
            active = (i == self._page)
            dh = 12 if active else 5
            dy = (mid_y - 10) if i == 0 else (mid_y + 5)
            dot.setGeometry(dot_x, dy, 3, dh)
            if is_light:
                bg = "rgba(15,23,42,145)" if active else "rgba(15,23,42,46)"
            else:
                bg = "rgba(255,255,255,150)" if active else "rgba(255,255,255,48)"
            dot.setStyleSheet(
                f"QPushButton{{border:0;padding:0px;margin:0px;min-height:0px;min-width:0px;"
                f"border-radius:1px;background:{bg};}}")

    def _on_theme_changed(self):
        is_light = (getattr(self, "theme", "dark") == "light")
        for btn in self.buttons:
            btn.set_light_mode(is_light)
        for bar in self._battery_bars:
            bar.set_light_mode(is_light)
        self._update_header()
        self._relayout()

    def _update_header(self):
        ctx = self._context
        low_rows = ctx.get("low_rows") or []
        is_light = (getattr(self, "theme", "dark") == "light")
        if is_light:
            fg_act, fg_idle, fg_hover = "rgba(15,23,42,240)", "rgba(51,65,85,145)", "rgba(15,23,42,210)"
            fg_sub, fg_sub_h = "rgba(51,65,85,175)", "rgba(15,23,42,225)"
            fg_warn, fg_warn_h = "#dc2626", "#b91c1c"
        else:
            fg_act, fg_idle, fg_hover = "rgba(255,255,255,244)", "rgba(255,255,255,115)", "rgba(255,255,255,195)"
            fg_sub, fg_sub_h = "rgba(255,255,255,132)", "rgba(255,255,255,200)"
            fg_warn, fg_warn_h = "#f87171", "#fca5a5"
        tab_active = (
            f"QPushButton{{color:{fg_act};background:transparent;border:0;"
            "padding:0px;margin:0px;min-height:0px;text-align:left;"
            "font-family:'Microsoft YaHei UI','Segoe UI';font-size:14px;font-weight:600;}")
        tab_idle = (
            f"QPushButton{{color:{fg_idle};background:transparent;border:0;"
            "padding:0px;margin:0px;min-height:0px;text-align:left;"
            "font-family:'Microsoft YaHei UI','Segoe UI';font-size:13px;font-weight:400;}"
            f"QPushButton:hover{{color:{fg_hover};}}")
        sub_muted = (
            f"QPushButton{{color:{fg_sub};background:transparent;border:0;"
            "padding:0px;margin:0px;min-height:0px;text-align:right;"
            "font-family:'Microsoft YaHei UI','Segoe UI';font-size:12px;}"
            f"QPushButton:hover{{color:{fg_sub_h};}}")
        sub_warn = (
            f"QPushButton{{color:{fg_warn};background:transparent;border:0;"
            "padding:0px;margin:0px;min-height:0px;text-align:right;"
            "font-family:'Microsoft YaHei UI','Segoe UI';font-size:12px;font-weight:500;}"
            f"QPushButton:hover{{color:{fg_warn_h};}}")

        self._tab_apps.setStyleSheet(tab_active if self._page == 0 else tab_idle)
        self._tab_bat.setStyleSheet(tab_active if self._page == 1 else tab_idle)

        if self._page == 0:
            if low_rows:
                first = low_rows[0]
                short = _short_device_label(first)
                pct = first.get("percent")
                label = (f"● {short} {pct}%" if len(low_rows) == 1 and pct is not None
                         else f"● {len(low_rows)} 台低电")
                self.sub.setText(label)
                self.sub.setStyleSheet(sub_warn)
            else:
                self.sub.setText("近 7 天常用")
                self.sub.setStyleSheet(sub_muted)
        else:
            online = sum(1 for r in self._battery_rows
                         if r.get("percent") is not None or r.get("wired"))
            if low_rows:
                self.sub.setText(f"{online} 台在线 · {len(low_rows)} 台低电")
                self.sub.setStyleSheet(sub_warn)
            elif self._battery_rows:
                self.sub.setText(f"{online} 台在线")
                self.sub.setStyleSheet(sub_muted)
            elif getattr(self, "_battery_loaded", False):
                self.sub.setText("暂无外设")
                self.sub.setStyleSheet(sub_muted)
            else:
                self.sub.setText("读取中")
                self.sub.setStyleSheet(sub_muted)

    def set_page(self, page: int):
        target = 1 if int(page) else 0
        if target == self._page:
            return
        self._page = target
        self._apps_layer.setVisible(self._page == 0)
        self._battery_layer.setVisible(self._page == 1)
        self._update_header()
        self._relayout()
        self.update()

    def toggle_page(self):
        self.set_page(1 - self._page)

    def wheelEvent(self, event):
        dy = event.angleDelta().y()
        if dy == 0:
            super().wheelEvent(event)
            return
        now = time.monotonic()
        if now - self._last_wheel_ts < 0.18:
            event.accept()
            return
        self._last_wheel_ts = now
        self.set_page(1 if dy < 0 else 0)
        event.accept()

    def set_battery_rows(self, rows: List[Dict]):
        self._battery_loaded = True
        self._battery_rows = list(rows or [])
        has_rows = bool(self._battery_rows)
        for i, bar in enumerate(self._battery_bars):
            bar.setVisible(has_rows)
            bar.set_data(self._battery_rows[i] if i < len(self._battery_rows) else None)
        if hasattr(self, "_battery_empty") and self._battery_empty is not None:
            self._battery_empty.setVisible(not has_rows)
        self.refresh()

    def _apply_responsive_scale(self):
        # 建议卡自行管理清晰字号与排布，不走 248px 正方形缩放以免压糊 12px 字体。
        pass

    def on_card_resized(self):
        self._relayout()
        self.refresh()
        self._place_resize_grip()
        self.update()

    def _get_open_mode(self) -> str:
        if self.config_manager is not None:
            for getter_name in ("get_home_cards_open_mode", "resolve_home_cards_open_mode"):
                if hasattr(self.config_manager, getter_name):
                    try:
                        mode = getattr(self.config_manager, getter_name)()
                        if mode in ("single", "double"):
                            return mode
                    except Exception:
                        pass
        return "double"

    def _set_home_cards_open_mode(self, mode: str):
        if self.config_manager is not None and hasattr(self.config_manager, "set_home_cards_open_mode"):
            self.config_manager.set_home_cards_open_mode(mode)

    def _set_open_app_mode(self, mode: str):
        if self.config_manager is not None and hasattr(self.config_manager, "set_open_app_mode"):
            self.config_manager.set_open_app_mode(mode)
        if self.manager is not None:
            windows = getattr(self.manager, "windows", None)
            if isinstance(windows, dict):
                for win in list(windows.values()):
                    try:
                        if hasattr(win, "rebuild_grid"):
                            win.rebuild_grid()
                        drawer = getattr(win, "current_drawer", None)
                        if drawer is not None and not getattr(drawer, "is_closing", False):
                            if hasattr(drawer, "apply_open_app_mode"):
                                drawer.apply_open_app_mode(mode)
                    except Exception:
                        pass

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        menu.setStyleSheet(_get_widget_menu_qss(self.theme))
        act_toggle = menu.addAction("查看外设电量" if self._page == 0 else "返回此刻建议")
        act_refresh = menu.addAction("刷新推荐")
        act_bat = menu.addAction("立即刷新电量")

        open_mode_actions = {}
        if (
            self.config_manager is not None
            and hasattr(self.config_manager, "get_home_cards_open_mode")
            and hasattr(self.config_manager, "set_home_cards_open_mode")
        ):
            open_mode_menu = menu.addMenu("打开方式")
            open_mode_menu.setStyleSheet(menu.styleSheet())
            curr_hc_mode = self.config_manager.get_home_cards_open_mode()
            for m_k, m_name in (
                ("double", "双击打开"),
                ("single", "单击打开"),
            ):
                prefix = "● " if curr_hc_mode == m_k else "○ "
                act_m = open_mode_menu.addAction(f"{prefix}{m_name}")
                open_mode_actions[act_m] = m_k

        act_split = None
        if self.manager is not None and hasattr(self.manager, "set_standalone_battery_enabled"):
            cfg = self.config_manager.get_home_cards_config() if self.config_manager else {}
            act_split = menu.addAction("拆分独立电量卡")
            act_split.setCheckable(True)
            act_split.setChecked(bool(cfg.get("standalone_battery", False)))

        def _handle(act):
            if act is act_toggle:
                self.toggle_page()
            elif act is act_refresh:
                self.refresh()
            elif act is act_bat and self.manager is not None:
                self.manager._refresh_battery()
            elif act in open_mode_actions:
                self._set_home_cards_open_mode(open_mode_actions[act])
            elif act_split is not None and act is act_split and self.manager is not None:
                self.manager.set_standalone_battery_enabled(act_split.isChecked())

        finish_widget_menu(self, menu, event.globalPos(), "home_cards", _handle)

    def close_widget(self):
        if self.config_manager is not None:
            try:
                cfg = self.config_manager.get_home_cards_config()
                if cfg.get("enabled", True):
                    cfg["enabled"] = False
                    self.config_manager.set_home_cards_config(cfg)
            except Exception:
                pass
        if self.manager is not None and getattr(self.manager, "home_cards", None) is self:
            self.manager.home_cards = None
        super().close_widget()

    def _dismiss(self, path: str):
        usage_tracker.dismiss_recommend(path)
        self.refresh()

    def set_items(self, items: List[Dict]):
        self._items = items
        self.refresh()

    def refresh(self):
        self._context = detect_desktop_context(self._battery_rows)
        self._update_header()
        self._relayout()
        picks = usage_tracker.recommend_weekly(self._items, self._limit, require_exists=True)
        max_w = getattr(self, "_name_w", 64)
        has_picks = bool(picks)
        for i, button in enumerate(self.buttons):
            if i < len(picks):
                button.set_item(picks[i], self._icon, max_w)
                button.show()
            else:
                button.hide()
        if hasattr(self, "_apps_empty") and self._apps_empty is not None:
            self._apps_empty.setVisible(not has_picks)
            if not has_picks:
                self._apps_empty.raise_()


class BatteryPanel(BaseDesktopWidgetWindow):
    """右下角五台外设电量：自适应多列排版，低电量标红，有线显示「有线」。"""

    DEFAULT_W = 288
    DEFAULT_H = 96
    MIN_CARD_W = 264
    MIN_CARD_H = 92

    def __init__(self, width: int = DEFAULT_W, height: int = DEFAULT_H,
                 config_manager=None, manager=None, parent=None):
        eff_w = max(self.MIN_CARD_W, int(width))
        eff_h = max(self.MIN_CARD_H, int(height))
        super().__init__(card_w=eff_w, card_h=eff_h, parent=parent,
                         config_manager=config_manager)
        self._raw_radius = int(getattr(self, "radius", 26))
        self.manager = manager
        self._last_rows: List[Dict] = []
        self._cell_font_px = 11
        cw = QWidget(self)
        self.content_widget = cw
        self.title = QLabel("外设电量", cw)
        self.alert = QLabel("", cw)
        self.alert.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.cells = []
        for _ in range(5):
            cell = QLabel("—", cw)
            cell.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            self.cells.append(cell)
        self._clamp_radius()
        self._relayout()

    def _responsive_scale(self):
        return max(0.85, min(1.4, min(
            self.card_w / float(self.DEFAULT_W),
            self.card_h / float(self.DEFAULT_H),
        )))

    def _apply_responsive_scale(self):
        # 电量面板有独立的紧凑排布与字号逻辑，不走 248px 正方形微件的缩放逻辑。
        self._relayout()

    def _clamp_radius(self):
        raw = int(getattr(self, "_raw_radius", getattr(self, "radius", 26)))
        capped = min(raw, max(14, int(self.card_h * 0.24)))
        if capped != self.radius:
            self.radius = capped
            self._bg_cache = None
            self._bg_key = None

    def set_glass_params(self, radius: Optional[int] = None,
                         opacity: Optional[float] = None,
                         theme: Optional[str] = None):
        if radius is not None:
            self._raw_radius = int(radius)
            radius = min(self._raw_radius, max(14, int(self.card_h * 0.24)))
        super().set_glass_params(radius=radius, opacity=opacity, theme=theme)

    def _relayout(self):
        w, h = self.card_w, self.card_h
        self._clamp_radius()
        self.content_widget.setGeometry(MARGIN_SHADOW, MARGIN_SHADOW, w, h)
        scale = self._responsive_scale()
        title_px = max(11, min(14, int(round(12 * scale))))
        alert_px = max(10, min(13, int(round(10 * scale))))
        self._cell_font_px = max(10, min(14, int(round(11 * scale))))

        self.title.setStyleSheet(
            f"color:#dce8fa;font-size:{title_px}px;font-weight:600;background:transparent;")
        self.alert.setStyleSheet(
            f"color:#ff9a9a;font-size:{alert_px}px;font-weight:500;background:transparent;")

        pad_x = 14
        top_y = 8
        header_h = max(18, title_px + 6)
        alert_w = min(92, max(64, w // 3))
        self.title.setGeometry(pad_x, top_y, max(64, w - pad_x * 2 - alert_w - 4), header_h)
        self.alert.setGeometry(max(pad_x + 64, w - pad_x - alert_w), top_y, alert_w, header_h)

        grid_top = top_y + header_h + 4
        grid_w = max(120, w - pad_x * 2)
        grid_h = max(40, h - grid_top - 10)
        cols = 3 if grid_w >= 216 else 2
        rows = (len(self.cells) + cols - 1) // cols
        col_gap = 6
        row_gap = 4
        cell_w = max(40, (grid_w - col_gap * (cols - 1)) // cols)
        cell_h = max(16, (grid_h - row_gap * (rows - 1)) // rows)
        for i, cell in enumerate(self.cells):
            r, c = divmod(i, cols)
            x = pad_x + c * (cell_w + col_gap)
            y = grid_top + r * (cell_h + row_gap)
            cell.setGeometry(x, y, cell_w, cell_h)
        self._apply_cell_styles()

    def _apply_cell_styles(self):
        px = self._cell_font_px
        for i, cell in enumerate(self.cells):
            is_low = i < len(self._last_rows) and bool(self._last_rows[i].get("low"))
            color = "#fca5a5" if is_low else "rgba(255,255,255,220)"
            cell.setStyleSheet(
                f"color:{color};font-family:'Microsoft YaHei UI','Segoe UI';"
                f"font-size:{max(12, px)}px;background:transparent;")

    def on_card_resized(self):
        self._relayout()
        self._place_resize_grip()
        self.update()

    def close_widget(self):
        if self.config_manager is not None:
            try:
                cfg = self.config_manager.get_home_cards_config()
                if cfg.get("standalone_battery", False):
                    cfg["standalone_battery"] = False
                    self.config_manager.set_home_cards_config(cfg)
            except Exception:
                pass
        if self.manager is not None and getattr(self.manager, "battery_panel", None) is self:
            self.manager.battery_panel = None
        super().close_widget()

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        menu.setStyleSheet(_get_widget_menu_qss(self.theme))
        act_refresh = menu.addAction("立即刷新电量")
        finish_widget_menu(
            self, menu, event.globalPos(), "home_cards",
            lambda act: self.manager._refresh_battery()
            if act is act_refresh and self.manager is not None else None)

    def set_rows(self, rows: List[Dict]):
        self._last_rows = list(rows or [])
        low = sum(1 for r in self._last_rows if r.get("low"))
        self.alert.setText(f"{low} 台低电量" if low else "")
        for i, cell in enumerate(self.cells):
            if i >= len(self._last_rows):
                cell.setText("")
                continue
            row = self._last_rows[i]
            name = _short_device_label(row)
            pct = row.get("percent")
            if row.get("wired"):
                value = "有线"
            elif pct is None:
                value = "—"
            else:
                value = f'{pct}%'
            cell.setText(f"{name} {value}")
        self._apply_cell_styles()


class HomeDock(GlassPanel):
    """内置 Dock：外部 Dock 运行时自动收起，未运行时显示常用应用。"""

    def __init__(self, items: List[Dict], parent=None):
        super().__init__(parent, radius=28)
        self.setFixedSize(730, 58)
        drawer = QLabel("应用", self)
        drawer.setGeometry(10, 18, 34, 22)
        drawer.setStyleSheet("color:#9fb0c8;font-size:10px;background:transparent;")
        self.clock = QLabel("", self)
        self.clock.setGeometry(644, 18, 82, 22)
        self.clock.setStyleSheet("color:#cfe6ff;font-size:10px;background:transparent;")
        for i, item in enumerate(items[:10]):
            button = _AppButton(self)
            button.setGeometry(48 + i * 54, 4, 50, 50)
            button.set_item(item)
            button.setText("")
            button.setIconSize(QSize(40, 40))
        self.tick()

    def tick(self):
        self.clock.setText(time.strftime("%H:%M"))

    def set_external_dock(self, active: bool):
        self.setVisible(not active)
