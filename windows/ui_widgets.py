# -*- coding: utf-8 -*-
"""DevEco2API Windows 端自绘 UI 组件（纯 Tkinter，零额外 GUI 运行时依赖）。

视觉语言对齐仓库里的 macOS SwiftUI 版：
- 浅灰分组背景 + 白色圆角卡片 + 淡边框
- 蓝色强调色的主按钮、细边框次按钮与链接按钮
- macOS 风格分段选择器、复选框、开关、圆角输入框
- 状态胶囊（圆点 + 文字 + 淡色底）

所有尺寸以 96 DPI 下的逻辑像素书写，由 :class:`Theme` 的 ``px()`` 统一按显示缩放
换算成物理像素，避免高 DPI 下控件和字号比例失调。
"""

from __future__ import annotations

import re
import sys
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk
from typing import Callable, Optional, Sequence

# ---------------------------------------------------------------------------
# 设计令牌（macOS 浅色外观）
# ---------------------------------------------------------------------------
COLORS = {
    "page_bg": "#F2F2F7",
    "card_bg": "#FFFFFF",
    "card_border": "#E3E3E8",
    "text": "#1D1D1F",
    "secondary": "#6E6E73",
    "tertiary": "#8E8E93",
    "accent": "#007AFF",
    "accent_hover": "#0A6EE6",
    "accent_pressed": "#005FCC",
    "accent_disabled": "#A6CFFF",
    "control_bg": "#FFFFFF",
    "control_border": "#D2D2D7",
    "control_hover": "#F5F5F7",
    "control_pressed": "#E9E9EE",
    "control_disabled_bg": "#F5F5F7",
    "control_disabled_fg": "#AEAEB2",
    "seg_track": "#E9E9ED",
    "seg_selected": "#FFFFFF",
    "seg_border": "#D1D1D6",
    "switch_off": "#D1D1D6",
    "switch_off_hover": "#C2C2C7",
    "check_border": "#C7C7CC",
    "focus": "#66B2FF",
    "select_bg": "#B3D9FF",
    "select_fg": "#000000",
    "green": "#1F8A3B",
    "green_bg": "#E3F5E8",
    "orange": "#B25000",
    "orange_bg": "#FFF0DE",
    "red": "#C7362F",
    "gray_bg": "#E9E9ED",
}

# Segoe Fluent Icons / Segoe MDL2 Assets 的常用字形
ICONS = {
    "link": "\uE71B",
    "person": "\uE77B",
    "settings": "\uE713",
    "terminal": "\uE756",
    "copy": "\uE8C8",
    "refresh": "\uE72C",
    "check": "\uE73E",
    "chevron_down": "\uE70D",
    "chevron_right": "\uE76C",
    "warning": "\uE7BA",
    "locked": "\uE72E",
    "delete": "\uE74D",
}


def rounded_points(x1: float, y1: float, x2: float, y2: float, radius: float) -> list[float]:
    """生成 Tk smooth polygon 用的圆角矩形控制点。"""
    r = max(0.0, min(radius, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    return [
        x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
        x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
        x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
    ]


def draw_round_rect(canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float, radius: float, **kwargs):
    kwargs.setdefault("smooth", True)
    kwargs.setdefault("splinesteps", 24)
    return canvas.create_polygon(rounded_points(x1, y1, x2, y2, radius), **kwargs)


def update_round_rect(canvas: tk.Canvas, item: int, x1: float, y1: float, x2: float, y2: float, radius: float) -> None:
    canvas.coords(item, *rounded_points(x1, y1, x2, y2, radius))


_TOKEN_RE = re.compile(r"[A-Za-z0-9_.*+/%-]+|\s+|.")


def wrap_text_to_width(text: str, font: tkfont.Font, max_width: int) -> str:
    """把文本按像素宽度折行；英文单词/模型名尽量不拆开，超长 token 才按字符拆。"""
    if max_width <= 1 or not text:
        return text
    reflowed: list[str] = []
    for paragraph in text.split("\n"):
        tokens = _TOKEN_RE.findall(paragraph)
        line = ""
        for token in tokens:
            if font.measure(line + token) <= max_width:
                line += token
                continue
            if line.strip():
                reflowed.append(line.rstrip())
                line = ""
            token = token.lstrip() if token.isspace() else token
            if not token:
                continue
            while font.measure(token) > max_width and len(token) > 1:
                cut = len(token) - 1
                while cut > 1 and font.measure(token[:cut]) > max_width:
                    cut -= 1
                reflowed.append(token[:cut])
                token = token[cut:]
            line = token
        reflowed.append(line.rstrip())
    return "\n".join(reflowed)


class Theme:
    """字体、图标族与逻辑像素换算。"""

    def __init__(self, root: tk.Misc, scale: float) -> None:
        self.scale = max(1.0, float(scale))
        families = set(tkfont.families(root))
        ui_family = "Microsoft YaHei UI" if "Microsoft YaHei UI" in families else "Segoe UI"
        if sys.platform == "darwin":
            ui_family = "PingFang SC"
        mono_family = "Consolas" if "Consolas" in families else "Courier New"
        if "Segoe Fluent Icons" in families:
            icon_family = "Segoe Fluent Icons"
        elif "Segoe MDL2 Assets" in families:
            icon_family = "Segoe MDL2 Assets"
        else:
            icon_family = ""
        self.icon_family = icon_family
        self.mono_family = mono_family

        def font(family: str, size: int, weight: str = "normal") -> tkfont.Font:
            return tkfont.Font(root=root, family=family, size=size, weight=weight)

        self.fonts: dict[str, tkfont.Font] = {
            "title": font(ui_family, 20, "bold"),
            "section": font(ui_family, 11, "bold"),
            "body": font(ui_family, 10),
            "body_bold": font(ui_family, 10, "bold"),
            "button": font(ui_family, 9),
            "button_bold": font(ui_family, 9, "bold"),
            "caption": font(ui_family, 9),
            "caption2": font(ui_family, 8),
            "badge": font(ui_family, 9, "bold"),
            "mono": font(mono_family, 10),
            "mono_small": font(mono_family, 9),
            "icon": font(icon_family or ui_family, 11),
            "icon_button": font(icon_family or ui_family, 9),
        }
        self.c = COLORS

    def px(self, value: float) -> int:
        return max(1, int(round(value * self.scale)))

    def icon(self, name: str) -> str:
        if not self.icon_family:
            return ""
        return ICONS.get(name, "")


# ---------------------------------------------------------------------------
# 基础控件
# ---------------------------------------------------------------------------
class UIButton(tk.Canvas):
    """macOS 风格按钮：``bordered``（白底描边）/ ``prominent``（蓝底白字）/ ``link``（无底蓝字）。"""

    def __init__(
        self,
        master: tk.Misc,
        theme: Theme,
        text: str,
        command: Optional[Callable[[], None]] = None,
        *,
        style: str = "bordered",
        icon: Optional[str] = None,
        min_width: int = 0,
        bg: str = COLORS["card_bg"],
        pad_x: Optional[float] = None,
    ) -> None:
        self.theme = theme
        self._text = text
        self._command = command
        self._style = style
        self._icon = icon
        self._min_width = min_width
        self._bg = bg
        self._font = theme.fonts["button"]
        self._icon_font = theme.fonts["icon_button"]
        self._pad_x = theme.px(pad_x if pad_x is not None else (12 if style != "link" else 6))
        self._height = theme.px(30 if style != "link" else 26)
        self._enabled = True
        self._hover = False
        self._pressed = False
        self._focused = False
        width = self._natural_width()
        super().__init__(
            master,
            width=width,
            height=self._height,
            bg=bg,
            highlightthickness=0,
            bd=0,
            takefocus=1,
            cursor="hand2",
        )
        self._bind_events()
        self._redraw()

    # -- 尺寸/绘制 ------------------------------------------------------
    def _natural_width(self) -> int:
        theme = self.theme
        icon_glyph = theme.icon(self._icon) if self._icon else ""
        icon_w = self._icon_font.measure(icon_glyph) if icon_glyph else 0
        gap = theme.px(5) if icon_glyph else 0
        text_w = self._font.measure(self._text)
        return max(theme.px(self._min_width), 2 * self._pad_x + icon_w + gap + text_w, theme.px(24))

    def _bind_events(self) -> None:
        self.bind("<Button-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<FocusIn>", self._on_focus_in)
        self.bind("<FocusOut>", self._on_focus_out)
        self.bind("<KeyPress-space>", self._on_key)
        self.bind("<KeyPress-Return>", self._on_key)

    def _redraw(self) -> None:
        try:
            self.delete("all")
        except tk.TclError:
            return
        theme = self.theme
        c = theme.c
        w = int(self.winfo_width()) if self.winfo_width() > 1 else int(self.cget("width"))
        h = int(self.winfo_height()) if self.winfo_height() > 1 else self._height
        if self._style == "link":
            if not self._enabled:
                fg = c["control_disabled_fg"]
            elif self._pressed:
                fg = c["accent_pressed"]
            elif self._hover:
                fg = c["accent_hover"]
            else:
                fg = c["accent"]
            draw_round_rect(
                self, 1, 1, w - 1, h - 1, theme.px(5),
                fill=self._bg, outline=c["focus"] if self._focused else self._bg, width=theme.px(1),
            )
        elif self._style == "prominent":
            if not self._enabled:
                fill = c["accent_disabled"]
                fg = "#FFFFFF"
            elif self._pressed:
                fill = c["accent_pressed"]
                fg = "#FFFFFF"
            elif self._hover:
                fill = c["accent_hover"]
                fg = "#FFFFFF"
            else:
                fill = c["accent"]
                fg = "#FFFFFF"
            draw_round_rect(self, 1, 1, w - 1, h - 1, theme.px(7), fill=fill, outline=fill, width=1)
            if self._focused:
                draw_round_rect(self, 1, 1, w - 1, h - 1, theme.px(7), fill="", outline=c["focus"], width=theme.px(1.5))
        else:  # bordered
            if not self._enabled:
                fill = c["control_disabled_bg"]
                outline = c["card_border"]
                fg = c["control_disabled_fg"]
            elif self._pressed:
                fill = c["control_pressed"]
                outline = c["control_border"]
                fg = c["text"]
            elif self._hover:
                fill = c["control_hover"]
                outline = c["control_border"]
                fg = c["text"]
            else:
                fill = c["control_bg"]
                outline = c["control_border"]
                fg = c["text"]
            draw_round_rect(self, 1, 1, w - 1, h - 1, theme.px(7), fill=fill, outline=outline, width=theme.px(1))
            if self._focused:
                draw_round_rect(self, 1, 1, w - 1, h - 1, theme.px(7), fill="", outline=c["focus"], width=theme.px(1.5))

        icon_glyph = theme.icon(self._icon) if self._icon else ""
        icon_w = self._icon_font.measure(icon_glyph) if icon_glyph else 0
        gap = theme.px(5) if icon_glyph else 0
        text_w = self._font.measure(self._text)
        total = icon_w + gap + text_w
        x = max(0.0, (w - total) / 2.0)
        cy = h / 2.0
        if icon_glyph:
            self.create_text(
                x + icon_w / 2.0, cy, text=icon_glyph, font=self._icon_font, fill=fg, anchor="center",
            )
            x += icon_w + gap
        self.create_text(x, cy, text=self._text, font=self._font, fill=fg, anchor="w")

    # -- 事件 -----------------------------------------------------------
    def _on_press(self, _event: tk.Event):
        if not self._enabled:
            return "break"
        try:
            self.focus_set()
        except tk.TclError:
            pass
        self._pressed = True
        self._redraw()
        return "break"

    def _on_release(self, event: tk.Event):
        was = self._pressed
        self._pressed = False
        self._redraw()
        if was and self._enabled:
            w = max(1, self.winfo_width())
            h = max(1, self.winfo_height())
            if 0 <= getattr(event, "x", 0) <= w and 0 <= getattr(event, "y", 0) <= h:
                self.invoke()
        return "break"

    def _on_enter(self, _event: tk.Event):
        if self._enabled:
            self._hover = True
            self._redraw()

    def _on_leave(self, _event: tk.Event):
        self._hover = False
        self._pressed = False
        self._redraw()

    def _on_focus_in(self, _event: tk.Event):
        self._focused = True
        self._redraw()

    def _on_focus_out(self, _event: tk.Event):
        self._focused = False
        self._redraw()

    def _on_key(self, _event: tk.Event):
        self.invoke()
        return "break"

    # -- 公共 API -------------------------------------------------------
    def invoke(self) -> None:
        if self._enabled and self._command is not None:
            self._command()

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        if not self._enabled:
            self._hover = False
            self._pressed = False
        try:
            self.configure(cursor="hand2" if self._enabled else "arrow")
        except tk.TclError:
            pass
        self._redraw()

    def set_text(self, text: str) -> None:
        if text == self._text:
            return
        self._text = text
        self.configure(width=self._natural_width())
        self._redraw()

    def set_icon(self, icon: Optional[str]) -> None:
        self._icon = icon
        self.configure(width=self._natural_width())
        self._redraw()

    @property
    def enabled(self) -> bool:
        return self._enabled


class StatusBadge(tk.Canvas):
    """圆点 + 文本的胶囊状态标记（macOS 端 header 的胶囊样式）。"""

    def __init__(self, master: tk.Misc, theme: Theme, *, bg: str = COLORS["page_bg"]) -> None:
        self.theme = theme
        self._text = ""
        self._fg = theme.c["secondary"]
        self._pill = theme.c["gray_bg"]
        super().__init__(
            master,
            width=theme.px(60),
            height=theme.px(22),
            bg=bg,
            highlightthickness=0,
            bd=0,
        )
        self.set("已停止", theme.c["secondary"], theme.c["gray_bg"])

    def set(self, text: str, fg: str, bg: Optional[str] = None) -> None:
        theme = self.theme
        self._text = text
        self._fg = fg
        if bg:
            self._pill = bg
        font = theme.fonts["badge"]
        height = theme.px(22)
        width = 2 * theme.px(9) + theme.px(6) + theme.px(5) + font.measure(text)
        self.configure(width=width, height=height)
        try:
            self.delete("all")
            draw_round_rect(
                self, 1, 1, width - 1, height - 1, height / 2.0,
                fill=self._pill, outline=self._pill, width=1,
            )
            dot = theme.px(6)
            cy = height / 2.0
            x = theme.px(9)
            self.create_oval(x, cy - dot / 2.0, x + dot, cy + dot / 2.0, fill=fg, outline=fg)
            self.create_text(
                x + dot + theme.px(5), cy, text=text, font=font, fill=fg, anchor="w",
            )
        except tk.TclError:
            pass


class SegmentedControl(tk.Canvas):
    """macOS 分段选择器。空间不足时自动改用短标签，保证小窗口下不会溢出。"""

    def __init__(
        self,
        master: tk.Misc,
        theme: Theme,
        options: Sequence[tuple[str, str, str]],
        variable: tk.StringVar,
        command: Optional[Callable[[], None]] = None,
        *,
        bg: str = COLORS["card_bg"],
    ) -> None:
        """options: [(value, title, short_title), ...]"""
        self.theme = theme
        self._items = list(options)
        self._variable = variable
        self._command = command
        self._hover_index = -1
        self._focused = False
        self._compact = False
        self._available = 10 ** 6
        self._height = theme.px(28)
        super().__init__(
            master,
            width=theme.px(120),
            height=self._height,
            bg=bg,
            highlightthickness=0,
            bd=0,
            takefocus=1,
            cursor="hand2",
        )
        self._bind_events()
        variable.trace_add("write", self._on_variable_changed)
        self._relayout()

    def _bind_events(self) -> None:
        self.bind("<Button-1>", self._on_click)
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", self._on_leave)
        self.bind("<FocusIn>", self._on_focus_in)
        self.bind("<FocusOut>", self._on_focus_out)
        self.bind("<KeyPress-Left>", lambda _e: self._step(-1))
        self.bind("<KeyPress-Right>", lambda _e: self._step(1))
        self.bind("<KeyPress-space>", lambda _e: self._on_click(SimpleMouse(0, 0)))

    def _labels(self) -> list[str]:
        return [opt[2] if self._compact else opt[1] for opt in self._items]

    def _metrics(self) -> tuple[int, int]:
        theme = self.theme
        font = theme.fonts["button"]
        pad = theme.px(9 if self._compact else 14)
        seg_w = max(font.measure(label) for label in self._labels()) + 2 * pad
        total_w = seg_w * len(self._items) + theme.px(4)
        return int(total_w), int(seg_w)

    def normal_width(self) -> int:
        """使用完整标题时的自然总宽度（物理像素）。"""
        theme = self.theme
        font = theme.fonts["button"]
        seg_w = max(font.measure(opt[1]) for opt in self._items) + 2 * theme.px(14)
        return int(seg_w * len(self._items) + theme.px(4))

    def compact_width(self) -> int:
        """使用短标题时的自然总宽度（物理像素）。"""
        theme = self.theme
        font = theme.fonts["button"]
        seg_w = max(font.measure(opt[2]) for opt in self._items) + 2 * theme.px(9)
        return int(seg_w * len(self._items) + theme.px(4))

    def _relayout(self) -> None:
        self._compact = self.normal_width() > self._available
        total_w, _ = self._metrics()
        self.configure(width=total_w, height=self._height)
        self._redraw()

    def _redraw(self) -> None:
        theme = self.theme
        c = theme.c
        try:
            self.delete("all")
        except tk.TclError:
            return
        total_w, seg_w = self._metrics()
        h = self._height
        selected = self._variable.get()
        draw_round_rect(self, 1, 1, total_w - 1, h - 1, theme.px(7), fill=c["seg_track"], outline=c["seg_track"], width=1)
        font = theme.fonts["button"]
        for i, (value, _title, _short) in enumerate(self._items):
            x0 = theme.px(2) + i * seg_w
            x1 = x0 + seg_w
            is_selected = value == selected
            if is_selected:
                draw_round_rect(
                    self, x0, theme.px(2), x1, h - theme.px(2), theme.px(5),
                    fill=c["seg_selected"], outline=c["seg_border"], width=max(1, theme.px(0.5)),
                )
            label = self._labels()[i]
            self.create_text(
                (x0 + x1) / 2.0, h / 2.0, text=label, font=font,
                fill=c["text"] if is_selected else c["secondary"], anchor="center",
            )
            if i == self._hover_index and not is_selected:
                self.create_text(
                    (x0 + x1) / 2.0, h / 2.0, text=label, font=font, fill=c["text"], anchor="center",
                )
        if self._focused:
            draw_round_rect(self, 1, 1, total_w - 1, h - 1, theme.px(7), fill="", outline=c["focus"], width=theme.px(1.5))

    def _index_at(self, x: float) -> int:
        _total_w, seg_w = self._metrics()
        if seg_w <= 0:
            return -1
        idx = int((x - self.theme.px(2)) // seg_w)
        return idx if 0 <= idx < len(self._items) else -1

    def _select_index(self, idx: int) -> None:
        if not (0 <= idx < len(self._items)):
            return
        value = self._items[idx][0]
        if self._variable.get() != value:
            self._variable.set(value)
        if self._command is not None:
            self._command()

    def _on_click(self, event: tk.Event):
        if getattr(event, "num", 1) != 1:
            return "break"
        try:
            self.focus_set()
        except tk.TclError:
            pass
        idx = self._index_at(getattr(event, "x", 0))
        if idx >= 0:
            self._select_index(idx)
        return "break"

    def _on_motion(self, event: tk.Event):
        idx = self._index_at(getattr(event, "x", 0))
        if idx != self._hover_index:
            self._hover_index = idx
            self._redraw()

    def _on_leave(self, _event: tk.Event):
        if self._hover_index != -1:
            self._hover_index = -1
            self._redraw()

    def _on_focus_in(self, _event: tk.Event):
        self._focused = True
        self._redraw()

    def _on_focus_out(self, _event: tk.Event):
        self._focused = False
        self._redraw()

    def _step(self, delta: int):
        values = [opt[0] for opt in self._items]
        try:
            current = values.index(self._variable.get())
        except ValueError:
            current = 0
        self._select_index((current + delta) % len(values))
        return "break"

    def _on_variable_changed(self, *_args) -> None:
        self._redraw()

    def set_available_width(self, width_px: int) -> None:
        """由响应式布局调用：告诉分段控件最多能占用多少物理像素宽度。"""
        width_px = max(1, int(width_px))
        if width_px == self._available:
            return
        self._available = width_px
        self._relayout()


class SimpleMouse:
    """空格键触发选择时用的最小事件替身。"""

    def __init__(self, x: float, y: float) -> None:
        self.x = x
        self.y = y
        self.num = 1


class Switch(tk.Canvas):
    """macOS 风格开关（header 右上角的服务启停开关）。"""

    def __init__(
        self,
        master: tk.Misc,
        theme: Theme,
        variable: tk.BooleanVar,
        command: Optional[Callable[[], None]] = None,
        *,
        bg: str = COLORS["page_bg"],
    ) -> None:
        self.theme = theme
        self._variable = variable
        self._command = command
        self._bg = bg
        self._hover = False
        self._focused = False
        self._pad = theme.px(3)
        self._track_w = theme.px(44)
        self._track_h = theme.px(25)
        super().__init__(
            master,
            width=self._track_w + 2 * self._pad,
            height=self._track_h + 2 * self._pad,
            bg=bg,
            highlightthickness=0,
            bd=0,
            takefocus=1,
            cursor="hand2",
        )
        variable.trace_add("write", self._on_variable_changed)
        self.bind("<Button-1>", self._on_click)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<FocusIn>", self._on_focus_in)
        self.bind("<FocusOut>", self._on_focus_out)
        self.bind("<KeyPress-space>", self._on_key)
        self.bind("<KeyPress-Return>", self._on_key)
        self._redraw()

    def _redraw(self) -> None:
        theme = self.theme
        c = theme.c
        try:
            self.delete("all")
        except tk.TclError:
            return
        p = self._pad
        x1 = p
        y1 = p
        x2 = p + self._track_w
        y2 = p + self._track_h
        on = bool(self._variable.get())
        if on:
            track = c["accent_hover"] if self._hover else c["accent"]
        else:
            track = c["switch_off_hover"] if self._hover else c["switch_off"]
        draw_round_rect(self, x1, y1, x2, y2, self._track_h / 2.0, fill=track, outline=track, width=1)
        knob_d = theme.px(21)
        margin = (self._track_h - knob_d) / 2.0
        if on:
            kx = x2 - margin - knob_d
        else:
            kx = x1 + margin
        ky = y1 + margin
        # 轻微投影让白色滑块从轨道上浮起来
        self.create_oval(kx, ky + theme.px(1), kx + knob_d, ky + knob_d + theme.px(1), fill="#C7C7CC", outline="")
        self.create_oval(kx, ky, kx + knob_d, ky + knob_d, fill="#FFFFFF", outline="#FFFFFF")
        if self._focused:
            draw_round_rect(
                self, x1 - theme.px(1), y1 - theme.px(1), x2 + theme.px(1), y2 + theme.px(1),
                self._track_h / 2.0 + theme.px(1), fill="", outline=c["focus"], width=theme.px(1.5),
            )

    def _toggle(self) -> None:
        self._variable.set(not bool(self._variable.get()))
        if self._command is not None:
            self._command()

    def _on_click(self, _event: tk.Event):
        try:
            self.focus_set()
        except tk.TclError:
            pass
        self._toggle()
        return "break"

    def _on_key(self, _event: tk.Event):
        self._toggle()
        return "break"

    def _on_enter(self, _event: tk.Event):
        self._hover = True
        self._redraw()

    def _on_leave(self, _event: tk.Event):
        self._hover = False
        self._redraw()

    def _on_focus_in(self, _event: tk.Event):
        self._focused = True
        self._redraw()

    def _on_focus_out(self, _event: tk.Event):
        self._focused = False
        self._redraw()

    def _on_variable_changed(self, *_args) -> None:
        self._redraw()


class CheckBox(tk.Canvas):
    """macOS 风格复选框（蓝色圆角方块 + 白色对勾），支持按可用宽度自动折行。"""

    def __init__(
        self,
        master: tk.Misc,
        theme: Theme,
        text: str,
        variable: tk.BooleanVar,
        command: Optional[Callable[[], None]] = None,
        *,
        bg: str = COLORS["card_bg"],
    ) -> None:
        self.theme = theme
        self._text = text
        self._variable = variable
        self._command = command
        self._bg = bg
        self._font = theme.fonts["body"]
        self._box = theme.px(17)
        self._gap = theme.px(8)
        self._hover = False
        self._focused = False
        self._wrapped = text
        self._linespace = self._font.metrics("linespace")
        self._avail: Optional[int] = None
        super().__init__(
            master,
            width=theme.px(100),
            height=max(self._box, self._linespace),
            bg=bg,
            highlightthickness=0,
            bd=0,
            takefocus=1,
            cursor="hand2",
        )
        variable.trace_add("write", self._on_variable_changed)
        self.bind("<Button-1>", self._on_click)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<FocusIn>", self._on_focus_in)
        self.bind("<FocusOut>", self._on_focus_out)
        self.bind("<KeyPress-space>", self._on_key)
        self.bind("<KeyPress-Return>", self._on_key)
        # 初始按整段文字自然宽度展示；布局阶段会立即用 set_available_width 重新折行
        self._reflow(max(1, self._font.measure(text)))

    def _reflow(self, text_width: int) -> None:
        theme = self.theme
        available = max(theme.px(40), int(text_width) - self._box - self._gap)
        self._avail = available
        wrapped = wrap_text_to_width(self._text, self._font, available)
        self._wrapped = wrapped
        lines = wrapped.split("\n") if wrapped else [""]
        line_h = self._font.metrics("linespace")
        text_w = max((self._font.measure(line) for line in lines), default=0)
        height = max(self._box, len(lines) * line_h) + theme.px(2)
        width = self._box + self._gap + text_w
        self.configure(width=width, height=height)
        self._redraw()

    def set_available_width(self, width_px: int) -> None:
        """按整行可用物理像素宽度重新折行（响应式布局在视口宽度变化时调用）。"""
        text_width = max(1, int(width_px))
        if text_width == self._avail:
            return
        self._reflow(text_width)

    def _redraw(self) -> None:
        theme = self.theme
        c = theme.c
        try:
            self.delete("all")
        except tk.TclError:
            return
        checked = bool(self._variable.get())
        line_h = self._font.metrics("linespace")
        box = self._box
        y0 = max(0, (line_h - box) // 2)
        if checked:
            fill, outline = c["accent"], c["accent"]
            if self._hover:
                fill = c["accent_hover"]
                outline = c["accent_hover"]
        else:
            fill = c["control_bg"]
            outline = c["accent"] if self._hover else c["check_border"]
        draw_round_rect(self, 1, y0, box + 1, y0 + box, max(2, theme.px(4)), fill=fill, outline=outline, width=theme.px(1))
        if checked:
            self.create_line(
                box * 0.26 + 1, y0 + box * 0.52,
                box * 0.44 + 1, y0 + box * 0.70,
                box * 0.76 + 1, y0 + box * 0.31,
                fill="#FFFFFF", width=max(1, theme.px(1.8)), capstyle=tk.ROUND, joinstyle=tk.ROUND,
            )
        self.create_text(
            box + self._gap, 0, text=self._wrapped, font=self._font,
            fill=c["text"], anchor="nw", justify=tk.LEFT,
        )
        if self._focused:
            self.create_rectangle(0, 0, box + 1, y0 + box + 1, outline=c["focus"], width=theme.px(1))

    def _on_click(self, _event: tk.Event):
        try:
            self.focus_set()
        except tk.TclError:
            pass
        self._variable.set(not bool(self._variable.get()))
        if self._command is not None:
            self._command()
        return "break"

    def _on_key(self, _event: tk.Event):
        self._variable.set(not bool(self._variable.get()))
        if self._command is not None:
            self._command()
        return "break"

    def _on_enter(self, _event: tk.Event):
        self._hover = True
        self._redraw()

    def _on_leave(self, _event: tk.Event):
        self._hover = False
        self._redraw()

    def _on_focus_in(self, _event: tk.Event):
        self._focused = True
        self._redraw()

    def _on_focus_out(self, _event: tk.Event):
        self._focused = False
        self._redraw()

    def _on_variable_changed(self, *_args) -> None:
        self._redraw()


class LineEdit(tk.Canvas):
    """圆角输入框：外层自绘圆角背景/边框，内嵌真实 tk.Entry（保留输入法、选区、复制粘贴）。"""

    def __init__(
        self,
        master: tk.Misc,
        theme: Theme,
        textvariable: tk.Variable,
        *,
        bg: str = COLORS["card_bg"],
        font_key: str = "mono",
        readonly: bool = False,
        justify: str = "left",
        height: float = 32,
        width: float = 60,
    ) -> None:
        self.theme = theme
        self._bg = bg
        self._readonly = readonly
        self._focused = False
        self._pad_x = theme.px(9)
        self._height_px = theme.px(height)
        super().__init__(
            master,
            width=theme.px(width),
            height=self._height_px,
            bg=bg,
            highlightthickness=0,
            bd=0,
        )
        c = COLORS
        kwargs = dict(
            textvariable=textvariable,
            font=theme.fonts[font_key],
            relief="flat",
            bd=0,
            highlightthickness=0,
            bg=c["control_bg"],
            fg=c["text"],
            insertbackground=c["text"],
            selectbackground=c["select_bg"],
            selectforeground=c["select_fg"],
            justify=justify,
            width=1,
        )
        if readonly:
            kwargs["readonlybackground"] = c["control_bg"]
            kwargs["fg"] = c["text"]
        self.entry = tk.Entry(self, **kwargs)
        if readonly:
            self.entry.configure(state="readonly")
        self._rect: Optional[int] = None
        self._win = self.create_window(0, 0, window=self.entry, anchor="nw")
        self.entry_req_h = max(theme.px(20), int(self.entry.winfo_reqheight()))
        self.bind("<Configure>", self._on_configure)
        self.entry.bind("<FocusIn>", self._on_focus_in, add="+")
        self.entry.bind("<FocusOut>", self._on_focus_out, add="+")
        self.entry.bind("<Button-1>", lambda _e: None, add="+")
        self.configure(cursor="xterm" if not readonly else "arrow")
        self._layout()

    def _on_configure(self, _event: Optional[tk.Event] = None) -> None:
        self._layout()

    def _layout(self) -> None:
        try:
            w = int(self.winfo_width())
            h = int(self.winfo_height())
        except tk.TclError:
            return
        if w <= 1 or h <= 1:
            w = int(self.cget("width"))
            h = self._height_px
        theme = self.theme
        c = theme.c
        r = theme.px(6)
        if self._rect is None:
            self._rect = draw_round_rect(self, 1, 1, w - 1, h - 1, r, fill=c["control_bg"], outline=c["control_border"], width=theme.px(1))
        else:
            update_round_rect(self, self._rect, 1, 1, w - 1, h - 1, r)
        focused = self._focused
        self.itemconfigure(
            self._rect,
            fill=c["control_bg"],
            outline=(c["accent"] if focused else c["control_border"]),
            width=(theme.px(1.5) if focused else theme.px(1)),
        )
        inner_w = max(1, w - 2 * self._pad_x)
        entry_h = self.entry_req_h
        # 垂直居中；同时给圆角留出足够的上下内边距，避免输入框的直角盖住圆角
        inner_h = max(entry_h, h - 2 * theme.px(4))
        self.coords(self._win, self._pad_x, (h - entry_h) // 2)
        self.itemconfigure(self._win, width=inner_w, height=entry_h)

    def _on_focus_in(self, _event: tk.Event) -> None:
        self._focused = True
        self._layout()

    def _on_focus_out(self, _event: tk.Event) -> None:
        self._focused = False
        self._layout()

    def focus_input(self) -> None:
        self.entry.focus_set()

    def set_readonly(self, readonly: bool) -> None:
        self._readonly = readonly
        self.entry.configure(state="readonly" if readonly else "normal")


class Card(tk.Canvas):
    """白色圆角卡片容器：实际内容放在 ``card.body`` 里，卡片高度自动贴合内容。"""

    def __init__(
        self,
        master: tk.Misc,
        theme: Theme,
        *,
        bg: str = COLORS["page_bg"],
        card_bg: str = COLORS["card_bg"],
        border: str = COLORS["card_border"],
        radius: float = 12,
        padding: float = 12,
    ) -> None:
        self.theme = theme
        self._bg = bg
        self._card_bg = card_bg
        self._border = border
        self._radius = theme.px(radius)
        self._pad = theme.px(padding)
        super().__init__(master, width=1, height=1, bg=bg, highlightthickness=0, bd=0)
        self.body = tk.Frame(self, bg=card_bg)
        self._win = self.create_window(self._pad, self._pad, window=self.body, anchor="nw")
        self._rect: Optional[int] = None
        self.bind("<Configure>", self._on_configure)
        self.body.bind("<Configure>", self._on_body_configure, add="+")

    def _on_configure(self, _event: Optional[tk.Event] = None) -> None:
        try:
            w = int(self.winfo_width())
            req_h = int(self.body.winfo_reqheight())
        except tk.TclError:
            return
        if w <= 1:
            return
        inner_w = max(1, w - 2 * self._pad)
        self.itemconfigure(self._win, width=inner_w)
        target_h = max(1, req_h + 2 * self._pad)
        try:
            current = int(self.cget("height"))
        except (tk.TclError, ValueError):
            current = -1
        if current != target_h:
            self.configure(height=target_h)
        try:
            h = max(int(self.winfo_height()), target_h)
        except tk.TclError:
            h = target_h
        if self._rect is None:
            self._rect = draw_round_rect(
                self, 1, 1, w - 1, h - 1, self._radius,
                fill=self._card_bg, outline=self._border, width=self.theme.px(1),
            )
            self.tag_lower(self._rect)
        else:
            update_round_rect(self, self._rect, 1, 1, w - 1, h - 1, self._radius)
        self.tag_lower(self._rect)

    def _on_body_configure(self, _event: Optional[tk.Event] = None) -> None:
        try:
            req_h = int(self.body.winfo_reqheight())
        except tk.TclError:
            return
        target = max(1, req_h + 2 * self._pad)
        try:
            current = int(self.cget("height"))
        except (tk.TclError, ValueError):
            current = -1
        if current != target:
            self.configure(height=target)
        self._on_configure()


class LogView(tk.Canvas):
    """圆角日志面板：内嵌真实 tk.Text（保留选择、复制、滚动）+ 细滚动条。"""

    def __init__(
        self,
        master: tk.Misc,
        theme: Theme,
        *,
        bg: str = COLORS["page_bg"],
        height: float = 150,
    ) -> None:
        self.theme = theme
        self._bg = bg
        self._pad = theme.px(5)
        self._height_px = theme.px(height)
        super().__init__(
            master,
            width=theme.px(200),
            height=self._height_px,
            bg=bg,
            highlightthickness=0,
            bd=0,
        )
        c = COLORS
        self.inner = tk.Frame(self, bg=c["card_bg"])
        self.text = tk.Text(
            self.inner,
            height=7,
            width=1,
            font=theme.fonts["mono_small"],
            bg=c["card_bg"],
            fg=c["text"],
            relief="flat",
            bd=0,
            highlightthickness=0,
            wrap=tk.WORD,
            undo=False,
            padx=theme.px(8),
            pady=theme.px(6),
            selectbackground=c["select_bg"],
            selectforeground=c["select_fg"],
            state=tk.DISABLED,
        )
        self.scrollbar = ttk.Scrollbar(
            self.inner, orient=tk.VERTICAL, command=self.text.yview, style="SlimLog.Vertical.TScrollbar",
        )
        self.text.configure(yscrollcommand=self.scrollbar.set)
        self.text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self._rect: Optional[int] = None
        self._win = self.create_window(self._pad, self._pad, window=self.inner, anchor="nw")
        self.bind("<Configure>", self._on_configure)

    def _on_configure(self, _event: Optional[tk.Event] = None) -> None:
        try:
            w = int(self.winfo_width())
            h = int(self.winfo_height())
        except tk.TclError:
            return
        if w <= 1 or h <= 1:
            w, h = int(self.cget("width")), self._height_px
        theme = self.theme
        c = theme.c
        r = theme.px(8)
        if self._rect is None:
            self._rect = draw_round_rect(
                self, 1, 1, w - 1, h - 1, r, fill=c["card_bg"], outline=c["control_border"], width=theme.px(1),
            )
        else:
            update_round_rect(self, self._rect, 1, 1, w - 1, h - 1, r)
        self.tag_lower(self._rect)
        inner_w = max(1, w - 2 * self._pad)
        inner_h = max(1, h - 2 * self._pad)
        self.coords(self._win, self._pad, self._pad)
        self.itemconfigure(self._win, width=inner_w, height=inner_h)
