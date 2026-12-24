"""悬浮字幕窗口。

对应 Android 版的 OverlayHelper.kt:
字幕卡片可拖动到任意位置(位置自动记忆),带工具栏
A− / A+ 调字号、原文/译文切换、暂停/继续、大字模式、最小化成气泡、停止;
另有「鼠标穿透」——开启后点击直接落到下面的播放器上。

注意:Windows 上普通窗口无法覆盖「独占全屏」的播放器,
请把播放器切到「窗口化 / 无边框全屏」即可正常叠加。
"""

from __future__ import annotations

import ctypes
import tkinter as tk
from typing import Optional

from .winutil import set_click_through

CARD_BG = "#0E0E13"
CINEMA_BG = "#000000"
TOOL_FG = "#DDE5EE"
RAW_FG = "#B9C6D6"
ZH_FG = "#FFFFFF"
HINT_FG = "#8FA0B3"
ACCENT_BG = "#1E6FEB"

TOOLBAR_BUTTONS = ("A−", "A+", "原文/译文", "⏸", "大字", "气泡", "✕")


class SubtitleOverlay:
    """字幕卡片 / 影院大字幕 / 悬浮气泡 三种形态。"""

    def __init__(self, root: tk.Misc, config, commands) -> None:
        self.root = root
        self.config = config
        self.commands = commands

        self._card: Optional[tk.Toplevel] = None
        self._bubble: Optional[tk.Toplevel] = None
        self._cinema: Optional[tk.Toplevel] = None

        self._raw_label: Optional[tk.Label] = None
        self._hint_label: Optional[tk.Label] = None
        self._pause_label: Optional[tk.Label] = None
        self._cinema_label: Optional[tk.Label] = None
        self._cinema_raw_label: Optional[tk.Label] = None

        self._last_raw = ""
        self._last_translated = ""
        self._hint = ""
        self._paused = False
        self._visible = False

        self._drag_origin = (0, 0)
        self._window_origin = (0, 0)
        self._moved = False
        self._dragging = False

    # ------------------------------------------------------------ 显示控制

    @property
    def visible(self) -> bool:
        return self._visible

    def show(self) -> None:
        if self._visible:
            return
        self._visible = True
        self._attach_card()

    def hide(self) -> None:
        self._visible = False
        self._detach_card()
        self._detach_bubble()
        self._detach_cinema()

    def refresh(self) -> None:
        """设置变化后重新套用(字号/不透明度/穿透/显示模式)。"""
        if not self._visible:
            return
        self._apply_alpha()
        self._apply_font()
        self._apply_text()
        self._apply_click_through()
        self._relayout()

    def update_text(self, raw: str, translated: str) -> None:
        self._last_raw = raw or ""
        self._last_translated = translated or ""
        self._apply_text()
        self._relayout()

    def set_hint(self, message: Optional[str]) -> None:
        self._hint = message or ""
        if self._hint_label is not None:
            try:
                if self._hint:
                    self._hint_label.configure(text=self._hint)
                    self._hint_label.pack(fill="x", pady=(4, 0))
                else:
                    self._hint_label.pack_forget()
            except tk.TclError:
                pass
        self._relayout()

    def set_paused(self, paused: bool) -> None:
        self._paused = paused
        if self._pause_label is not None:
            try:
                self._pause_label.configure(text="▶" if paused else "⏸")
            except tk.TclError:
                pass

    # ------------------------------------------------------------ 影院 / 气泡

    def cinema_visible(self) -> bool:
        return self._cinema is not None

    def show_cinema(self) -> None:
        if self._cinema is not None:
            return
        self._save_card_position()
        self._detach_card()
        self._detach_bubble()
        self._attach_cinema()
        self._visible = True

    def hide_cinema(self) -> None:
        if self._cinema is None:
            return
        self._detach_cinema()
        self._attach_card()

    # ------------------------------------------------------------ 卡片

    def _font_family(self) -> str:
        family = self.config.get_str("font_family") or "Microsoft YaHei UI"
        return family

    def _new_window(self, bg: str, alpha_all: bool = True) -> tk.Toplevel:
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        try:
            win.attributes("-topmost", True)
        except tk.TclError:
            pass
        if alpha_all:
            win.attributes("-alpha", self._alpha())
        win.configure(bg=bg)
        return win

    def _alpha(self) -> float:
        return max(0.2, min(1.0, self.config.get_int("overlay_opacity", 20, 100) / 100.0))

    def _apply_alpha(self) -> None:
        alpha = self._alpha()
        for win in (self._card, self._cinema, self._bubble):
            if win is not None:
                try:
                    win.attributes("-alpha", alpha)
                except tk.TclError:
                    pass

    def _attach_card(self) -> None:
        if self._card is not None:
            return
        win = self._new_window(CARD_BG)
        self._card = win

        card = tk.Frame(win, bg=CARD_BG, padx=14, pady=6)
        card.pack(fill="both", expand=True)

        toolbar = tk.Frame(card, bg=CARD_BG)
        toolbar.pack(fill="x")
        for label in TOOLBAR_BUTTONS:
            item = tk.Label(
                toolbar,
                text=label,
                bg=CARD_BG,
                fg=TOOL_FG,
                font=(self._font_family(), 10),
                padx=6,
                pady=1,
                cursor="hand2",
            )
            item.pack(side="right")
            item.bind("<Button-1>", lambda _event, name=label: self._toolbar_click(name))
            if label == "⏸":
                self._pause_label = item

        self._raw_label = tk.Label(
            card,
            text="",
            bg=CARD_BG,
            fg=RAW_FG,
            font=(self._font_family(), 10),
            justify="left",
            anchor="w",
        )
        self._raw_label.pack(fill="x")

        self._zh_label = tk.Label(
            card,
            text="",
            bg=CARD_BG,
            fg=ZH_FG,
            font=(self._font_family(), self.config.get_int("overlay_font_size", 14, 48), "bold"),
            justify="left",
            anchor="w",
        )
        self._zh_label.pack(fill="x")

        self._hint_label = tk.Label(
            card, text="", bg=CARD_BG, fg=HINT_FG, font=(self._font_family(), 9), justify="left", anchor="w"
        )

        for widget in (win, card, self._raw_label, self._zh_label):
            widget.bind("<Button-1>", self._drag_start)
            widget.bind("<B1-Motion>", self._drag_move)
            widget.bind("<ButtonRelease-1>", self._drag_end)
        self._zh_label.bind("<Double-Button-1>", lambda _event: self.commands.on_toggle_cinema())

        self._apply_text()
        self._apply_click_through()
        self.set_hint(self._hint or None)
        self._relayout()

    def _detach_card(self) -> None:
        win, self._card = self._card, None
        self._raw_label = None
        self._zh_label = None
        self._hint_label = None
        self._pause_label = None
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass

    # ------------------------------------------------------------ 影院大字幕

    def _attach_cinema(self) -> None:
        if self._cinema is not None:
            return
        win = self._new_window(CINEMA_BG)
        self._cinema = win
        width = self.root.winfo_screenwidth()

        card = tk.Frame(win, bg=CINEMA_BG, padx=24, pady=8)
        card.pack(fill="both", expand=True)

        toolbar = tk.Frame(card, bg=CINEMA_BG)
        toolbar.pack(fill="x")
        for label in ("还原", "A+", "A−"):
            item = tk.Label(
                toolbar,
                text=label,
                bg=CINEMA_BG,
                fg=TOOL_FG,
                font=(self._font_family(), 10),
                padx=8,
                pady=1,
                cursor="hand2",
            )
            item.pack(side="right")
            item.bind("<Button-1>", lambda _event, name=label: self._toolbar_click(name))

        self._cinema_raw_label = tk.Label(
            card, text="", bg=CINEMA_BG, fg=RAW_FG, font=(self._font_family(), 12), justify="center"
        )
        self._cinema_raw_label.pack(fill="x")

        self._cinema_label = tk.Label(
            card,
            text="",
            bg=CINEMA_BG,
            fg=ZH_FG,
            font=(self._font_family(), self.config.get_int("cinema_font_size", 20, 96), "bold"),
            justify="center",
            wraplength=max(400, width - 80),
        )
        self._cinema_label.pack(fill="x")

        for widget in (win, card, self._cinema_label, self._cinema_raw_label):
            widget.bind("<Button-1>", self._drag_start)
            widget.bind("<B1-Motion>", self._drag_move)
            widget.bind("<ButtonRelease-1>", self._drag_end)

        self._apply_text()
        self._apply_click_through()
        self._relayout()

    def _detach_cinema(self) -> None:
        win, self._cinema = self._cinema, None
        self._cinema_label = None
        self._cinema_raw_label = None
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass

    # ------------------------------------------------------------ 气泡

    def minimize_to_bubble(self) -> None:
        x, y = self._current_position()
        self._detach_card()
        self._detach_cinema()
        if self._bubble is not None:
            return
        win = self._new_window(ACCENT_BG, alpha_all=False)
        self._bubble = win
        label = tk.Label(
            win,
            text="译",
            bg=ACCENT_BG,
            fg="#FFFFFF",
            font=(self._font_family(), 12, "bold"),
            width=4,
            height=2,
            cursor="hand2",
        )
        label.pack(fill="both", expand=True)
        for widget in (win, label):
            widget.bind("<Button-1>", self._drag_start)
            widget.bind("<B1-Motion>", self._drag_move)
            widget.bind("<ButtonRelease-1>", self._bubble_release)
        win.geometry(f"+{max(0, x)}+{max(0, y)}")

    def _bubble_release(self, _event) -> None:
        if self._moved:
            return
        self._detach_bubble()
        self._attach_card()

    def _detach_bubble(self) -> None:
        win, self._bubble = self._bubble, None
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass

    # ------------------------------------------------------------ 工具栏

    def _toolbar_click(self, label: str) -> None:
        if label == "A−":
            self.commands.on_font_delta(-2)
        elif label == "A+":
            self.commands.on_font_delta(2)
        elif label == "原文/译文":
            self.commands.on_cycle_display_mode()
        elif label == "⏸":
            self.commands.on_toggle_pause()
        elif label == "大字":
            self.commands.on_toggle_cinema()
        elif label == "气泡":
            self.minimize_to_bubble()
        elif label == "还原":
            self.commands.on_toggle_cinema()
        elif label == "✕":
            self.commands.on_stop()

    # ------------------------------------------------------------ 文本渲染

    def _display_texts(self) -> tuple:
        mode = self.config.display_mode()
        raw = self._last_raw
        zh = self._last_translated or raw
        if mode == 2:
            return "", raw
        if mode == 1:
            return "", zh
        return raw, zh

    def _apply_text(self) -> None:
        raw_text, zh_text = self._display_texts()
        if self._raw_label is not None:
            try:
                self._raw_label.configure(text=raw_text)
                if raw_text:
                    self._raw_label.pack(fill="x")
                else:
                    self._raw_label.pack_forget()
            except tk.TclError:
                pass
        if self._zh_label is not None:
            try:
                self._zh_label.configure(text=zh_text or "")
            except tk.TclError:
                pass
        if self._cinema_label is not None:
            try:
                mode = self.config.display_mode()
                if mode == 2:
                    main, sub = self._last_raw, ""
                elif mode == 1:
                    main, sub = self._last_translated or self._last_raw, ""
                else:
                    main, sub = self._last_translated or self._last_raw, self._last_raw
                self._cinema_label.configure(text=main)
                if self._cinema_raw_label is not None:
                    if sub and sub != main:
                        self._cinema_raw_label.configure(text=sub)
                        self._cinema_raw_label.pack(fill="x")
                    else:
                        self._cinema_raw_label.pack_forget()
            except tk.TclError:
                pass
        if self._hint_label is not None and (self._last_raw or self._last_translated):
            try:
                self._hint_label.pack_forget()
            except tk.TclError:
                pass

    def _apply_font(self) -> None:
        family = self._font_family()
        if self._zh_label is not None:
            try:
                self._zh_label.configure(font=(family, self.config.get_int("overlay_font_size", 14, 48), "bold"))
            except tk.TclError:
                pass
        if self._cinema_label is not None:
            try:
                self._cinema_label.configure(
                    font=(family, self.config.get_int("cinema_font_size", 20, 96), "bold")
                )
            except tk.TclError:
                pass

    def _apply_click_through(self) -> None:
        enabled = self.config.get_bool("overlay_click_through")
        for win in (self._card, self._cinema):
            if win is None:
                continue
            try:
                hwnd = win.winfo_id()
            except tk.TclError:
                continue
            set_click_through(hwnd, enabled)
            try:
                parent = ctypes.windll.user32.GetParent(hwnd)
                if parent:
                    set_click_through(parent, enabled)
            except Exception:
                pass

    # ------------------------------------------------------------ 布局与拖动

    def _relayout(self) -> None:
        if self._cinema is not None:
            self._layout_cinema()
        elif self._card is not None:
            self._layout_card()

    def _layout_card(self) -> None:
        win = self._card
        if win is None or self._dragging:
            return
        try:
            win.update_idletasks()
            screen_w = win.winfo_screenwidth()
            width = max(240, min(screen_w - 24, 900))
            for label in (self._raw_label, self._zh_label, self._hint_label):
                if label is not None:
                    label.configure(wraplength=width - 40)
            win.update_idletasks()
            height = max(30, win.winfo_reqheight())
            x, y = self._saved_position(screen_w, win.winfo_screenheight(), width, height)
            win.geometry(f"{width}x{height}+{x}+{y}")
        except tk.TclError:
            pass

    def _layout_cinema(self) -> None:
        win = self._cinema
        if win is None or self._dragging:
            return
        try:
            win.update_idletasks()
            screen_w = win.winfo_screenwidth()
            screen_h = win.winfo_screenheight()
            if self._cinema_label is not None:
                self._cinema_label.configure(wraplength=max(400, screen_w - 80))
            win.update_idletasks()
            height = max(40, win.winfo_reqheight())
            y = self.config.get("cinema_y")
            if not isinstance(y, int):
                y = screen_h - height - 60
            y = max(0, min(screen_h - height, y))
            win.geometry(f"{screen_w}x{height}+0+{y}")
        except tk.TclError:
            pass

    def _saved_position(self, screen_w: int, screen_h: int, width: int, height: int) -> tuple:
        x = self.config.get("overlay_x")
        y = self.config.get("overlay_y")
        if not isinstance(x, int) or not isinstance(y, int):
            return max(0, (screen_w - width) // 2), max(0, screen_h - height - 90)
        return max(0, min(screen_w - 60, x)), max(0, min(screen_h - 30, y))

    def _current_position(self) -> tuple:
        win = self._card or self._cinema or self._bubble
        if win is None:
            return 0, 0
        try:
            return win.winfo_x(), win.winfo_y()
        except tk.TclError:
            return 0, 0

    def _save_card_position(self) -> None:
        x, y = self._current_position()
        self.config.update({"overlay_x": int(x), "overlay_y": int(y)})

    def _drag_start(self, event) -> None:
        self._drag_origin = (event.x_root, event.y_root)
        self._window_origin = self._current_position()
        self._moved = False
        self._dragging = True

    def _drag_move(self, event) -> None:
        dx = event.x_root - self._drag_origin[0]
        dy = event.y_root - self._drag_origin[1]
        if not self._moved and abs(dx) + abs(dy) < 6:
            return
        self._moved = True
        win = self._card or self._cinema or self._bubble
        if win is None:
            return
        try:
            if self._cinema is not None:
                y = max(0, self._window_origin[1] + dy)
                win.geometry(f"+0+{y}")
                return
            x = max(0, self._window_origin[0] + dx)
            y = max(0, self._window_origin[1] + dy)
            win.geometry(f"+{x}+{y}")
        except tk.TclError:
            pass

    def _drag_end(self, _event) -> None:
        self._dragging = False
        if not self._moved:
            return
        x, y = self._current_position()
        if self._cinema is not None:
            self.config.set("cinema_y", int(y))
        else:
            self.config.update({"overlay_x": int(x), "overlay_y": int(y)})
