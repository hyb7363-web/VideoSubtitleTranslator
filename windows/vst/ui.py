"""主界面。

对应 Android 版的 MainActivity.kt + SettingsDialog.kt。
Tkinter 单窗口 + 标签页:实时翻译 / 字幕库 / 设置 / 帮助。
后台流水线通过 EventBus 推送事件,界面用 after() 定时取走。
"""

from __future__ import annotations

import threading
import time
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox, ttk
from typing import Dict, List, Optional

from . import __version__, modelman
from .audio import AudioError, list_loopback_devices
from .config import PRESETS, Config
from .events import Diag, Error, EventBus, Final, Hint, Partial, Status
from .exporter import EXTENSIONS, FORMATS, export, suggest_filename, text as entry_text
from .history import History, HistoryFilter, SubtitleEntry
from .overlay import SubtitleOverlay
from .pipeline import Pipeline, PipelineError
from .translate import ENGINE_LABELS, TranslationService
from .winutil import keep_awake

PAGE_SIZE = 100
MAX_EXPORT_ROWS = 10000

LANG_CHOICES = (("en", "英语"), ("ja", "日语"), ("cn", "中文"))
LANG_LABEL = dict(LANG_CHOICES)
MODE_CHOICES = (("offline", "离线识别(免费、不联网)"), ("online", "在线识别(更准,需密钥)"))
DISPLAY_MODES = ("双语", "仅译文", "仅原文")


class MainWindow:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.config = Config()
        self.bus = EventBus()
        self.history = History()

        self.pipeline = Pipeline(self.config, self.bus, self.history)
        self.overlay: Optional[SubtitleOverlay] = None

        self.filter = HistoryFilter()
        self.page = 0
        self.page_entries: List[SubtitleEntry] = []
        self.latest_raw = ""
        self.latest_translated = ""
        self.countdown_stamp = ""
        self._history_dirty = True
        self._history_refresh_at = 0.0
        self._model_cancel = threading.Event()
        self._model_busy = False

        self._build_ui()
        self._sync_ui_from_config()
        self._update_controls()
        self._refresh_models()
        self._refresh_history()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(80, self._pump_events)

    # ================================================================ 界面

    def _build_ui(self) -> None:
        self.root.title(f"实时视频字幕翻译(英/日 → 中) · Windows 版 v{__version__}")
        self.root.minsize(760, 620)
        geometry = self.config.get_str("window_geometry")
        self.root.geometry(geometry if geometry else "900x720")

        style = ttk.Style()
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        style.configure("Status.TLabel", font=("Microsoft YaHei UI", 10))
        style.configure("Big.TLabel", font=("Microsoft YaHei UI", 15, "bold"), foreground="#12314f")
        style.configure("Raw.TLabel", font=("Microsoft YaHei UI", 10), foreground="#5a6a7a")
        style.configure("Diag.TLabel", font=("Microsoft YaHei UI", 9), foreground="#6b7885")
        style.configure("Hint.TLabel", font=("Microsoft YaHei UI", 9), foreground="#8a949e")
        style.configure("Card.TFrame", relief="solid", borderwidth=1)

        outer = ttk.Frame(self.root, padding=(10, 8))
        outer.pack(fill="both", expand=True)

        notebook = ttk.Notebook(outer)
        notebook.pack(fill="both", expand=True)
        self._tab_live = ttk.Frame(notebook, padding=10)
        self._tab_history = ttk.Frame(notebook, padding=10)
        self._tab_settings = ttk.Frame(notebook, padding=10)
        self._tab_help = ttk.Frame(notebook, padding=10)
        notebook.add(self._tab_live, text="  实时翻译  ")
        notebook.add(self._tab_history, text="  字幕库  ")
        notebook.add(self._tab_settings, text="  设置  ")
        notebook.add(self._tab_help, text="  帮助  ")

        self._build_live_tab(self._tab_live)
        self._build_history_tab(self._tab_history)
        self._build_settings_tab(self._tab_settings)
        self._build_help_tab(self._tab_help)

    # ---------------------------------------------------------- 实时翻译页

    def _build_live_tab(self, parent: ttk.Frame) -> None:
        status_card = ttk.Frame(parent, style="Card.TFrame", padding=10)
        status_card.pack(fill="x")
        self.status_var = tk.StringVar(value="就绪。选择语言与识别方式后点「开始实时翻译」。")
        ttk.Label(status_card, textvariable=self.status_var, style="Status.TLabel", wraplength=820).pack(
            anchor="w"
        )
        self.diag_var = tk.StringVar(value="电平 — · 监听 0s · 字幕 0 · 翻译失败 0")
        ttk.Label(status_card, textvariable=self.diag_var, style="Diag.TLabel").pack(anchor="w", pady=(4, 0))

        # ---- 识别设置
        recognition = ttk.LabelFrame(parent, text="识别设置", padding=10)
        recognition.pack(fill="x", pady=(10, 0))

        row = ttk.Frame(recognition)
        row.pack(fill="x")
        ttk.Label(row, text="识别语言:").pack(side="left")
        self.lang_var = tk.StringVar(value="en")
        for code, label in LANG_CHOICES:
            ttk.Radiobutton(
                row, text=label, value=code, variable=self.lang_var, command=self._on_language_changed
            ).pack(side="left", padx=(8, 0))
        ttk.Label(row, text="      识别方式:").pack(side="left")
        self.mode_var = tk.StringVar(value="offline")
        for code, label in MODE_CHOICES:
            ttk.Radiobutton(
                row, text=label, value=code, variable=self.mode_var, command=self._on_mode_changed
            ).pack(side="left", padx=(8, 0))

        # 离线模型区
        self.offline_box = ttk.Frame(recognition)
        self.offline_box.pack(fill="x", pady=(8, 0))
        self.model_buttons: Dict[str, ttk.Button] = {}
        self.model_labels: Dict[str, ttk.Label] = {}
        for code, label in LANG_CHOICES:
            holder = ttk.Frame(self.offline_box)
            holder.pack(side="left", padx=(0, 10))
            button = ttk.Button(holder, text=f"下载{label}模型", command=lambda c=code: self._download_model(c))
            button.pack(side="left")
            state = ttk.Label(holder, text="", style="Hint.TLabel")
            state.pack(side="left", padx=(4, 0))
            self.model_buttons[code] = button
            self.model_labels[code] = state
        ttk.Button(self.offline_box, text="导入本地 ZIP…", command=self._import_model_dialog).pack(side="left")
        ttk.Button(self.offline_box, text="用项目自带模型", command=self._import_bundled_model).pack(
            side="left", padx=(6, 0)
        )
        self.progress = ttk.Progressbar(recognition, mode="determinate", maximum=100)
        self.progress.pack(fill="x", pady=(6, 0))

        # 在线接口区
        self.online_box = ttk.Frame(recognition)
        grid = self.online_box
        ttk.Label(grid, text="接口地址").grid(row=0, column=0, sticky="w", pady=3)
        self.base_url_var = tk.StringVar()
        ttk.Entry(grid, textvariable=self.base_url_var).grid(row=0, column=1, sticky="ew", pady=3)
        ttk.Button(grid, text="预设", width=6, command=self._choose_preset).grid(row=0, column=2, padx=(6, 0))
        ttk.Label(grid, text="模型名").grid(row=1, column=0, sticky="w", pady=3)
        self.model_var = tk.StringVar()
        ttk.Entry(grid, textvariable=self.model_var).grid(row=1, column=1, sticky="ew", pady=3)
        ttk.Label(grid, text="API Key").grid(row=2, column=0, sticky="w", pady=3)
        self.api_key_var = tk.StringVar()
        self.api_key_entry = ttk.Entry(grid, textvariable=self.api_key_var, show="•")
        self.api_key_entry.grid(row=2, column=1, sticky="ew", pady=3)
        self.key_visible = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            grid, text="显示", variable=self.key_visible, command=self._toggle_key_visible
        ).grid(row=2, column=2, padx=(6, 0))
        grid.columnconfigure(1, weight=1)

        # ---- 翻译设置
        translation = ttk.LabelFrame(parent, text="翻译设置", padding=10)
        translation.pack(fill="x", pady=(10, 0))
        line = ttk.Frame(translation)
        line.pack(fill="x")
        ttk.Label(line, text="翻译引擎:").pack(side="left")
        self.engine_var = tk.StringVar(value="auto")
        combo = ttk.Combobox(
            line,
            state="readonly",
            width=42,
            values=[ENGINE_LABELS[key] for key in ENGINE_LABELS],
        )
        combo.pack(side="left", padx=(6, 0))
        self.engine_combo = combo
        self._engine_keys = list(ENGINE_LABELS.keys())
        combo.bind("<<ComboboxSelected>>", self._on_engine_changed)

        line2 = ttk.Frame(translation)
        line2.pack(fill="x", pady=(6, 0))
        ttk.Label(line2, text="Google 接口地址").pack(side="left")
        self.translate_endpoint_var = tk.StringVar()
        ttk.Entry(line2, textvariable=self.translate_endpoint_var).pack(
            side="left", fill="x", expand=True, padx=(6, 0)
        )

        self.openai_box = ttk.Frame(translation)
        ttk.Label(self.openai_box, text="翻译接口").grid(row=0, column=0, sticky="w", pady=3)
        self.tr_base_var = tk.StringVar()
        ttk.Entry(self.openai_box, textvariable=self.tr_base_var).grid(row=0, column=1, sticky="ew", pady=3)
        ttk.Label(self.openai_box, text="翻译模型").grid(row=1, column=0, sticky="w", pady=3)
        self.tr_model_var = tk.StringVar()
        ttk.Entry(self.openai_box, textvariable=self.tr_model_var).grid(row=1, column=1, sticky="ew", pady=3)
        ttk.Label(self.openai_box, text="翻译密钥").grid(row=2, column=0, sticky="w", pady=3)
        self.tr_key_var = tk.StringVar()
        ttk.Entry(self.openai_box, textvariable=self.tr_key_var, show="•").grid(
            row=2, column=1, sticky="ew", pady=3
        )
        self.openai_box.columnconfigure(1, weight=1)

        # ---- 控制按钮
        actions = ttk.Frame(parent)
        actions.pack(fill="x", pady=(12, 0))
        self.start_button = ttk.Button(actions, text="开始实时翻译", command=self._toggle_pipeline, width=18)
        self.start_button.pack(side="left")
        self.pause_button = ttk.Button(actions, text="暂停", command=self._toggle_pause, width=10)
        self.pause_button.pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="个人设置", command=lambda: self._notebook_focus(2)).pack(
            side="left", padx=(8, 0)
        )
        self.overlay_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            actions, text="显示悬浮字幕", variable=self.overlay_var, command=self._on_overlay_toggle
        ).pack(side="left", padx=(16, 0))
        self.click_through_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            actions,
            text="鼠标穿透",
            variable=self.click_through_var,
            command=self._on_click_through_toggle,
        ).pack(side="left", padx=(10, 0))
        self.display_var = tk.StringVar(value=DISPLAY_MODES[0])
        combo_display = ttk.Combobox(
            actions, state="readonly", width=8, values=list(DISPLAY_MODES), textvariable=self.display_var
        )
        combo_display.pack(side="left", padx=(10, 0))
        combo_display.bind("<<ComboboxSelected>>", self._on_display_mode_changed)

        # ---- 当前字幕
        current = ttk.LabelFrame(parent, text="当前字幕", padding=10)
        current.pack(fill="both", expand=True, pady=(10, 0))
        self.current_raw_var = tk.StringVar(value="")
        ttk.Label(current, textvariable=self.current_raw_var, style="Raw.TLabel", wraplength=800).pack(
            anchor="w"
        )
        self.current_zh_var = tk.StringVar(value="(暂无字幕)")
        ttk.Label(
            current, textvariable=self.current_zh_var, style="Big.TLabel", wraplength=800, justify="left"
        ).pack(anchor="w", pady=(4, 0))
        ttk.Button(current, text="复制当前字幕", command=self._copy_current).pack(anchor="w", pady=(8, 0))

    # ---------------------------------------------------------- 字幕库页

    def _build_history_tab(self, parent: ttk.Frame) -> None:
        tools = ttk.Frame(parent)
        tools.pack(fill="x")
        ttk.Label(tools, text="搜索").pack(side="left")
        self.search_var = tk.StringVar()
        search = ttk.Entry(tools, textvariable=self.search_var, width=26)
        search.pack(side="left", padx=(6, 0))
        search.bind("<KeyRelease>", self._on_search_changed)
        self.session_button = ttk.Button(tools, text="全部会话", command=self._choose_session)
        self.session_button.pack(side="left", padx=(8, 0))
        self.favorite_button = ttk.Button(tools, text="全部字幕", command=self._toggle_favorite_filter)
        self.favorite_button.pack(side="left", padx=(6, 0))
        ttk.Button(tools, text="文本翻译…", command=self._open_text_translate).pack(side="right")

        tools2 = ttk.Frame(parent)
        tools2.pack(fill="x", pady=(8, 0))
        self.history_count_var = tk.StringVar(value="共 0 条")
        ttk.Label(tools2, textvariable=self.history_count_var).pack(side="left")
        ttk.Button(tools2, text="上一页", command=lambda: self._goto_page(-1)).pack(side="left", padx=(12, 0))
        ttk.Button(tools2, text="下一页", command=lambda: self._goto_page(1)).pack(side="left", padx=(4, 0))
        ttk.Button(tools2, text="导出…", command=self._export_dialog).pack(side="right")
        ttk.Button(tools2, text="删除筛选结果", command=self._clear_filtered).pack(side="right", padx=(0, 6))

        columns = ("time", "lang", "raw", "translated")
        ttk.Label(parent, text="双击一条字幕可收藏 / 编辑译文 / 复制 / 删除", style="Hint.TLabel").pack(
            side="bottom", anchor="w", pady=(6, 0)
        )
        table = ttk.Treeview(parent, columns=columns, show="headings", height=16)
        table.heading("time", text="时间")
        table.heading("lang", text="语言")
        table.heading("raw", text="原文")
        table.heading("translated", text="译文")
        table.column("time", width=130, anchor="w", stretch=False)
        table.column("lang", width=50, anchor="center", stretch=False)
        table.column("raw", width=330, anchor="w")
        table.column("translated", width=330, anchor="w")
        scroll = ttk.Scrollbar(parent, orient="vertical", command=table.yview)
        table.configure(yscrollcommand=scroll.set)
        table.pack(side="left", fill="both", expand=True, pady=(8, 0))
        scroll.pack(side="right", fill="y", pady=(8, 0))
        table.bind("<Double-1>", self._on_entry_activate)
        self.history_table = table
        ttk.Label(parent, text="双击一条字幕可收藏 / 编辑译文 / 复制 / 删除", style="Hint.TLabel").pack(
            side="bottom", anchor="w", pady=(6, 0)
        )

    # ---------------------------------------------------------- 设置页

    def _build_settings_tab(self, parent: ttk.Frame) -> None:
        canvas = tk.Canvas(parent, highlightthickness=0)
        scrollbar = ttk.Scrollbar(parent, orient="vertical", command=canvas.yview)
        body = ttk.Frame(canvas)
        body.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=body, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        self.setting_vars: Dict[str, tk.Variable] = {}

        def check(label: str, key: str, default: bool = False) -> None:
            var = tk.BooleanVar(value=default)
            self.setting_vars[key] = var
            ttk.Checkbutton(body, text=label, variable=var).pack(anchor="w", pady=2)

        def number(label: str, key: str, default: int, low: int, high: int, unit: str = "") -> None:
            line = ttk.Frame(body)
            line.pack(fill="x", pady=2)
            text = f"{label}({low}–{high}{unit})" if unit else f"{label}({low}–{high})"
            ttk.Label(line, text=text, width=46).pack(side="left")
            var = tk.StringVar(value=str(default))
            self.setting_vars[key] = var
            ttk.Entry(line, textvariable=var, width=10).pack(side="left")

        audio = ttk.LabelFrame(body, text="音频", padding=10)
        audio.pack(fill="x", pady=(0, 10))
        line = ttk.Frame(audio)
        line.pack(fill="x")
        ttk.Label(line, text="捕获设备(回环)").pack(side="left")
        self.device_combo = ttk.Combobox(line, state="readonly", width=52)
        self.device_combo.pack(side="left", padx=(6, 0))
        ttk.Button(line, text="重新扫描", command=self._reload_devices).pack(side="left", padx=(6, 0))
        self.device_map: Dict[str, Optional[int]] = {"系统默认输出设备": None}
        self.device_combo["values"] = list(self.device_map.keys())
        self.device_combo.current(0)
        number("声音门限 越小越灵敏", "sensitivity", 100, 30, 500)
        number("在线最长音频段", "segment_seconds", 8, 3, 20, " 秒")
        check("识别时阻止系统休眠", "keep_awake")

        behavior = ttk.LabelFrame(body, text="识别与翻译", padding=10)
        behavior.pack(fill="x", pady=(0, 10))
        inner = ttk.Frame(behavior)
        inner.pack(fill="x")
        check("仅识别原文(不调用翻译)", "original_only")
        check("离线翻译不可用时允许在线兜底(会上传文本)", "online_fallback")
        check("翻译半句预览(关掉可减少请求)", "partial_translate")

        timing = ttk.LabelFrame(body, text="运行", padding=10)
        timing.pack(fill="x", pady=(0, 10))
        number("定时停止 0 为不限时", "stop_minutes", 0, 0, 240, " 分钟")
        number("SRT/VTT 时间偏移", "export_offset_ms", 0, -600000, 600000, " 毫秒")

        look = ttk.LabelFrame(body, text="悬浮字幕外观", padding=10)
        look.pack(fill="x", pady=(0, 10))
        number("普通字幕字号", "overlay_font_size", 20, 12, 48)
        number("影院大字幕字号", "cinema_font_size", 34, 20, 96)
        number("背景不透明度", "overlay_opacity", 85, 20, 100, "%")
        font_line = ttk.Frame(look)
        font_line.pack(fill="x", pady=2)
        ttk.Label(font_line, text="字体", width=46).pack(side="left")
        self.font_var = tk.StringVar(value="Microsoft YaHei UI")
        self.setting_vars["font_family"] = self.font_var
        ttk.Entry(font_line, textvariable=self.font_var, width=24).pack(side="left")

        buttons = ttk.Frame(body)
        buttons.pack(fill="x", pady=(2, 12))
        ttk.Button(buttons, text="保存设置", command=self._save_settings).pack(side="left")
        ttk.Button(buttons, text="恢复默认", command=self._reset_settings).pack(side="left", padx=(8, 0))
        ttk.Label(
            body,
            text="识别 / 定时设置在下一次点「开始实时翻译」时生效;外观设置立即生效。",
            style="Hint.TLabel",
        ).pack(anchor="w")
        self._reload_devices(quiet=True)

    # ---------------------------------------------------------- 帮助页

    def _build_help_tab(self, parent: ttk.Frame) -> None:
        text = tk.Text(parent, wrap="word", relief="flat", padx=12, pady=10)
        text.pack(fill="both", expand=True)
        text.insert("1.0", HELP_TEXT)
        text.configure(state="disabled")

    # ================================================================ 配置同步

    def _sync_ui_from_config(self) -> None:
        cfg = self.config
        self.lang_var.set(cfg.language)
        self.mode_var.set("online" if cfg.online_asr else "offline")
        self.base_url_var.set(cfg.get_str("base_url"))
        self.model_var.set(cfg.get_str("model"))
        self.api_key_var.set(cfg.get_str("api_key"))
        self.translate_endpoint_var.set(cfg.get_str("translate_endpoint"))
        self.tr_base_var.set(cfg.get_str("translate_base_url"))
        self.tr_model_var.set(cfg.get_str("translate_model"))
        self.tr_key_var.set(cfg.get_str("translate_api_key"))
        engine = cfg.get_str("translate_engine")
        if engine in ENGINE_LABELS:
            self.engine_var.set(ENGINE_LABELS[engine])
        self.overlay_var.set(cfg.get_bool("overlay_enabled"))
        self.click_through_var.set(cfg.get_bool("overlay_click_through"))
        self.display_var.set(DISPLAY_MODES[cfg.display_mode()])

        for key, var in self.setting_vars.items():
            value = cfg.get(key)
            if isinstance(var, tk.BooleanVar):
                var.set(bool(value))
            else:
                var.set("" if value is None else str(value))
        self.font_var.set(cfg.get_str("font_family"))

        self.device_map = {"系统默认输出设备": None}
        for device in cfg_devices():
            self.device_map[device.label] = device.index
        self.device_combo["values"] = list(self.device_map.keys())
        selected = cfg.get("audio_device")
        for label, index in self.device_map.items():
            if index == selected:
                self.device_combo.set(label)
                break
        else:
            self.device_combo.current(0)

        self._on_mode_changed()
        self._on_engine_changed()

    def _collect_ui_to_config(self) -> None:
        self.config.update(
            {
                "language": self.lang_var.get(),
                "mode": self.mode_var.get(),
                "base_url": self.base_url_var.get().strip(),
                "model": self.model_var.get().strip(),
                "api_key": self.api_key_var.get().strip(),
                "translate_engine": self._current_engine_key(),
                "translate_endpoint": self.translate_endpoint_var.get().strip(),
                "translate_base_url": self.tr_base_var.get().strip(),
                "translate_model": self.tr_model_var.get().strip(),
                "translate_api_key": self.tr_key_var.get().strip(),
                "overlay_enabled": bool(self.overlay_var.get()),
                "overlay_click_through": bool(self.click_through_var.get()),
                "display_mode": DISPLAY_MODES.index(self.display_var.get())
                if self.display_var.get() in DISPLAY_MODES
                else 0,
            }
        )

    def _current_engine_key(self) -> str:
        label = self.engine_var.get()
        for key, value in ENGINE_LABELS.items():
            if value == label:
                return key
        return "auto"

    # ================================================================ 交互

    def _notebook_focus(self, index: int) -> None:
        for widget in self.root.winfo_children():
            for child in widget.winfo_children():
                if isinstance(child, ttk.Notebook):
                    child.select(index)
                    return

    def _on_language_changed(self) -> None:
        self.config.set("language", self.lang_var.get())
        self._refresh_models()

    def _on_mode_changed(self) -> None:
        online = self.mode_var.get() == "online"
        if online:
            self.offline_box.pack_forget()
            self.online_box.pack(fill="x", pady=(8, 0))
        else:
            self.online_box.pack_forget()
            self.offline_box.pack(fill="x", pady=(8, 0))

    def _on_engine_changed(self, _event=None) -> None:
        key = self._current_engine_key()
        if key == "openai":
            self.openai_box.pack(fill="x", pady=(6, 0))
        else:
            self.openai_box.pack_forget()

    def _toggle_key_visible(self) -> None:
        self.api_key_entry.configure(show="" if self.key_visible.get() else "•")

    def _choose_preset(self) -> None:
        names = [name for name, _url, _model in PRESETS]
        menu = tk.Menu(self.root, tearoff=0)
        for index, name in enumerate(names):
            menu.add_command(label=name, command=lambda i=index: self._apply_preset(i))
        menu.tk_popup(self.root.winfo_pointerx(), self.root.winfo_pointery())

    def _apply_preset(self, index: int) -> None:
        name, url, model = PRESETS[index]
        if self.base_url_var.get().strip().rstrip("/") != url:
            self.api_key_var.set("")
        self.base_url_var.set(url)
        self.model_var.set(model)
        self.status_var.set(f"已套用预设:{name},请填写该服务商的 API Key")
        self._collect_ui_to_config()

    def _on_display_mode_changed(self, _event=None) -> None:
        mode = DISPLAY_MODES.index(self.display_var.get()) if self.display_var.get() in DISPLAY_MODES else 0
        self.config.set("display_mode", mode)
        self._render_current()
        if self.overlay is not None:
            self.overlay.refresh()
        self._refresh_history()

    def _on_overlay_toggle(self) -> None:
        self.config.set("overlay_enabled", bool(self.overlay_var.get()))
        if self.overlay_var.get() and self.pipeline.is_running:
            self._ensure_overlay().show()
        elif not self.overlay_var.get() and self.overlay is not None:
            self.overlay.hide()

    def _on_click_through_toggle(self) -> None:
        self.config.set("overlay_click_through", bool(self.click_through_var.get()))
        if self.overlay is not None:
            self.overlay.refresh()

    # ================================================================ 流水线控制

    def _toggle_pipeline(self) -> None:
        if self.pipeline.is_active:
            self.pipeline.stop()
            if self.overlay is not None:
                self.overlay.hide()
            self._update_controls()
            self._refresh_history(force=True)
            return

        self._collect_ui_to_config()
        try:
            self.pipeline.start()
        except PipelineError as exc:
            messagebox.showwarning("无法开始", str(exc))
            self.status_var.set(str(exc))
            return
        self.status_var.set("正在准备…")
        self._update_controls()
        if self.overlay_var.get():
            overlay = self._ensure_overlay()
            overlay.set_hint("正在准备识别引擎…")
            overlay.show()

    def _toggle_pause(self) -> None:
        if not self.pipeline.is_active:
            return
        self.pipeline.toggle_pause()
        if self.overlay is not None:
            self.overlay.set_paused(self.pipeline.is_paused)
        self._update_controls()

    def _ensure_overlay(self) -> SubtitleOverlay:
        if self.overlay is None:
            self.overlay = SubtitleOverlay(self.root, self.config, self)
        return self.overlay

    # 悬浮字幕工具栏回调(与 Android 版 OverlayHelper.Commands 对应)

    def on_font_delta(self, delta: int) -> None:
        if self.overlay is not None and self.overlay.cinema_visible():
            self.config.set("cinema_font_size", self.config.get_int("cinema_font_size", 20, 96) + delta)
        else:
            self.config.set("overlay_font_size", self.config.get_int("overlay_font_size", 12, 48) + delta)
        if self.overlay is not None:
            self.overlay.refresh()
        self._sync_ui_from_config()

    def on_cycle_display_mode(self) -> None:
        mode = (self.config.display_mode() + 1) % 3
        self.config.set("display_mode", mode)
        self.display_var.set(DISPLAY_MODES[mode])
        self._render_current()
        if self.overlay is not None:
            self.overlay.refresh()

    def on_toggle_pause(self) -> None:
        self._toggle_pause()

    def on_toggle_cinema(self) -> None:
        overlay = self._ensure_overlay()
        if overlay.cinema_visible():
            overlay.hide_cinema()
        else:
            overlay.show_cinema()

    def on_stop(self) -> None:
        self.pipeline.stop()
        if self.overlay is not None:
            self.overlay.hide()
        self._update_controls()
        self._refresh_history(force=True)

    # ================================================================ 事件泵

    def _pump_events(self) -> None:
        overlay = self.overlay
        for event in self.bus.drain():
            if isinstance(event, Status):
                self.status_var.set(event.message)
                self._update_controls()
            elif isinstance(event, Partial):
                self.latest_raw, self.latest_translated = event.raw, event.translated
                self._render_current()
                if overlay is not None:
                    overlay.update_text(event.raw, event.translated)
            elif isinstance(event, Final):
                self.latest_raw, self.latest_translated = event.raw, event.translated
                self._render_current()
                if overlay is not None:
                    overlay.update_text(event.raw, event.translated)
                    overlay.set_hint(None)
                self._history_dirty = True
            elif isinstance(event, Hint):
                if overlay is not None:
                    overlay.set_hint(event.message)
            elif isinstance(event, Diag):
                self.diag_var.set(
                    f"电平 {event.level} · 监听 {event.captured_sec}s · 字幕 {event.finals} · "
                    f"翻译失败 {event.translate_fails}"
                )
            elif isinstance(event, Error):
                messagebox.showerror("出错了", event.message)

        if self._history_dirty and time.monotonic() - self._history_refresh_at > 1.0:
            self._refresh_history()
        self.root.after(80, self._pump_events)

    def _render_current(self) -> None:
        if not self.latest_raw and not self.latest_translated:
            self.current_raw_var.set("")
            self.current_zh_var.set("(暂无字幕)")
            return
        mode = self.config.display_mode()
        raw = self.latest_raw
        zh = self.latest_translated or raw
        self.current_raw_var.set("" if mode == 2 else (raw if mode == 0 else ""))
        self.current_zh_var.set(raw if mode == 2 else zh)

    def _update_controls(self) -> None:
        active = self.pipeline.is_active
        running = self.pipeline.is_running
        self.start_button.configure(text="停止翻译" if active else "开始实时翻译")
        self.pause_button.configure(
            state="normal" if running else "disabled",
            text="继续" if self.pipeline.is_paused else "暂停",
        )
        if self.overlay is not None:
            self.overlay.set_paused(self.pipeline.is_paused)
        state = "disabled" if active else "normal"
        for button in self.model_buttons.values():
            button.configure(state=state)
        keep_awake(active and self.config.get_bool("keep_awake"))

    # ================================================================ 模型

    def _refresh_models(self) -> None:
        for code, label in LANG_CHOICES:
            self.model_labels[code].configure(
                text="已就绪 ✓" if modelman.is_ready(code) else "未下载"
            )

    def _set_model_progress(self, percent: int) -> None:
        self.progress.configure(value=percent)

    def _download_model(self, lang: str) -> None:
        if self.pipeline.is_active or self._model_busy:
            return
        self._model_busy = True
        self._model_cancel.clear()
        label = modelman.info(lang).label
        self.status_var.set(f"正在下载{label}模型…")
        self.progress.configure(value=0)

        def work() -> None:
            try:
                modelman.download(
                    lang,
                    on_progress=lambda percent: self.root.after(0, self._set_model_progress, percent),
                    cancel=self._model_cancel,
                )
                self.root.after(0, lambda: self._model_finished(lang, None))
            except Exception as exc:  # noqa: BLE001
                self.root.after(0, lambda: self._model_finished(lang, exc))

        threading.Thread(target=work, name="vst-model-download", daemon=True).start()

    def _model_finished(self, lang: str, error: Optional[Exception]) -> None:
        self._model_busy = False
        self.progress.configure(value=0)
        if error is None:
            self.status_var.set(f"{modelman.info(lang).label}模型已就绪 ✓")
        else:
            self.status_var.set(f"模型操作失败:{error}")
            messagebox.showwarning("模型", str(error))
        self._refresh_models()

    def _import_model_dialog(self) -> None:
        if self.pipeline.is_active or self._model_busy:
            return
        path = filedialog.askopenfilename(
            title="选择该语言的 Vosk 模型 ZIP",
            filetypes=[("Vosk 模型", "*.zip"), ("全部文件", "*.*")],
        )
        if not path:
            return
        guessed = modelman.guess_lang_from_zip(path)
        lang = guessed or self.lang_var.get()
        if guessed is None:
            if not messagebox.askyesno(
                "确认语言",
                f"文件名看不出语言,按当前选择的「{LANG_LABEL.get(lang, lang)}」安装?",
            ):
                return
        self._import_model_path(lang, path)

    def _import_bundled_model(self) -> None:
        zips = modelman.bundled_zips()
        if not zips:
            messagebox.showinfo(
                "没有现成模型",
                "项目 models/ 目录下没有找到 ZIP。请先下载,或点「导入本地 ZIP…」。",
            )
            return
        menu = tk.Menu(self.root, tearoff=0)
        for path in zips:
            lang = modelman.guess_lang_from_zip(path) or self.lang_var.get()
            menu.add_command(
                label=f"{path.name}  → 按{LANG_LABEL.get(lang, lang)}安装",
                command=lambda p=path, l=lang: self._import_model_path(l, str(p)),
            )
        menu.tk_popup(self.root.winfo_pointerx(), self.root.winfo_pointery())

    def _import_model_path(self, lang: str, path: str) -> None:
        if self.pipeline.is_active or self._model_busy:
            return
        self._model_busy = True
        self.status_var.set(f"正在导入{modelman.info(lang).label}模型…")
        self.progress.configure(value=0)

        def work() -> None:
            try:
                modelman.import_zip(
                    lang, path, on_progress=lambda percent: self.root.after(0, self._set_model_progress, percent)
                )
                self.root.after(0, lambda: self._model_finished(lang, None))
            except Exception as exc:  # noqa: BLE001
                self.root.after(0, lambda: self._model_finished(lang, exc))

        threading.Thread(target=work, name="vst-model-import", daemon=True).start()

    # ================================================================ 字幕库

    def _refresh_history(self, force: bool = False) -> None:
        self._history_dirty = False
        self._history_refresh_at = time.monotonic()
        try:
            total = self.history.count(self.filter)
        except Exception:
            return
        pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        self.page = max(0, min(self.page, pages - 1))
        try:
            self.page_entries = self.history.query(self.filter, limit=PAGE_SIZE, offset=self.page * PAGE_SIZE)
        except Exception as exc:  # noqa: BLE001
            self.status_var.set(f"读取字幕库失败:{exc}")
            return
        self.history_count_var.set(f"共 {total} 条 · 第 {self.page + 1}/{pages} 页 · 每页最多 {PAGE_SIZE} 条")
        table = self.history_table
        table.delete(*table.get_children())
        mode = self.config.display_mode()
        for entry in self.page_entries:
            stamp = datetime.fromtimestamp(entry.at / 1000).strftime("%m-%d %H:%M:%S")
            raw_shown = entry.raw if mode != 1 else ""
            zh_shown = entry.raw if mode == 2 else (entry.translated or entry.raw)
            prefix = "★ " if entry.favorite else ""
            table.insert(
                "",
                "end",
                iid=str(entry.id),
                values=(f"{prefix}{stamp}", LANG_LABEL.get(entry.language, entry.language), raw_shown, zh_shown),
            )

    def _goto_page(self, delta: int) -> None:
        self.page = max(0, self.page + delta)
        self._refresh_history()

    def _on_search_changed(self, _event=None) -> None:
        self.filter = HistoryFilter(
            query=self.search_var.get(), session=self.filter.session, favorites=self.filter.favorites
        )
        self.page = 0
        self._refresh_history()

    def _toggle_favorite_filter(self) -> None:
        self.filter = HistoryFilter(
            query=self.filter.query, session=self.filter.session, favorites=not self.filter.favorites
        )
        self.favorite_button.configure(text="只看收藏 ★" if self.filter.favorites else "全部字幕")
        self.page = 0
        self._refresh_history()

    def _choose_session(self) -> None:
        sessions = self.history.sessions()
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="全部会话", command=lambda: self._set_session(None))
        for session in sessions:
            menu.add_command(label=session, command=lambda s=session: self._set_session(s))
        menu.tk_popup(self.root.winfo_pointerx(), self.root.winfo_pointery())

    def _set_session(self, session: Optional[str]) -> None:
        self.filter = HistoryFilter(
            query=self.filter.query, session=session, favorites=self.filter.favorites
        )
        self.session_button.configure(text=session or "全部会话")
        self.page = 0
        self._refresh_history()

    def _on_entry_activate(self, _event) -> None:
        selection = self.history_table.selection()
        if not selection:
            return
        entry_id = int(selection[0])
        entry = next((item for item in self.page_entries if item.id == entry_id), None)
        if entry is None:
            return
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(
            label="取消收藏" if entry.favorite else "收藏",
            command=lambda: self._entry_toggle_favorite(entry),
        )
        menu.add_command(label="编辑译文…", command=lambda: self._entry_edit(entry))
        menu.add_command(label="复制", command=lambda: self._copy(entry_text(entry, self.config.display_mode())))
        menu.add_separator()
        menu.add_command(label="删除这一条", command=lambda: self._entry_delete(entry))
        menu.tk_popup(self.root.winfo_pointerx(), self.root.winfo_pointery())

    def _entry_toggle_favorite(self, entry: SubtitleEntry) -> None:
        self.history.set_favorite(entry.id, not entry.favorite)
        self._refresh_history()

    def _entry_delete(self, entry: SubtitleEntry) -> None:
        if messagebox.askyesno("删除", "删除这一条字幕?"):
            self.history.delete(entry.id)
            self._refresh_history()

    def _entry_edit(self, entry: SubtitleEntry) -> None:
        dialog = tk.Toplevel(self.root)
        dialog.title("编辑译文")
        dialog.transient(self.root)
        dialog.grab_set()
        ttk.Label(dialog, text="原文").pack(anchor="w", padx=12, pady=(12, 0))
        tk.Message(dialog, text=entry.raw, width=460).pack(anchor="w", padx=12)
        ttk.Label(dialog, text="译文").pack(anchor="w", padx=12, pady=(8, 0))
        box = tk.Text(dialog, height=4, width=56, wrap="word")
        box.pack(fill="both", expand=True, padx=12)
        box.insert("1.0", entry.translated)

        def save() -> None:
            entry.translated = box.get("1.0", "end").strip()
            self.history.update(entry)
            dialog.destroy()
            self._refresh_history()

        line = ttk.Frame(dialog)
        line.pack(fill="x", padx=12, pady=10)
        ttk.Button(line, text="保存", command=save).pack(side="right")
        ttk.Button(line, text="取消", command=dialog.destroy).pack(side="right", padx=(0, 6))

    def _clear_filtered(self) -> None:
        if not messagebox.askyesno("删除", "会删除所有匹配的字幕(包含其它页),此操作无法撤销。继续?"):
            return
        count = self.history.clear(self.filter)
        self.page = 0
        self._refresh_history()
        self.status_var.set(f"已删除 {count} 条字幕")

    def _export_dialog(self) -> None:
        menu = tk.Menu(self.root, tearoff=0)
        for fmt in FORMATS:
            menu.add_command(label=fmt, command=lambda f=fmt: self._export(f))
        menu.tk_popup(self.root.winfo_pointerx(), self.root.winfo_pointery())

    def _export(self, fmt: str) -> None:
        if fmt in ("SRT", "VTT") and self.filter.session is None:
            messagebox.showinfo("请先选择会话", "时间轴导出需要先选定单个会话。")
            self._choose_session()
            return
        entries = self.history.query(self.filter, limit=MAX_EXPORT_ROWS + 1, ascending=True)
        if not entries:
            messagebox.showinfo("导出", "当前筛选结果为空。")
            return
        if len(entries) > MAX_EXPORT_ROWS:
            messagebox.showinfo("导出", f"结果超过 {MAX_EXPORT_ROWS} 条,请先选择会话或缩小搜索范围。")
            return
        try:
            content = export(
                entries, fmt, self.config.display_mode(), self.config.get_int("export_offset_ms", -600000, 600000)
            )
        except ValueError as exc:
            messagebox.showwarning("导出", str(exc))
            return
        default_name = suggest_filename(fmt, datetime.now().strftime("%Y%m%d_%H%M%S"))
        path = filedialog.asksaveasfilename(
            title="导出字幕",
            defaultextension=f".{EXTENSIONS.get(fmt, 'txt')}",
            initialfile=default_name,
            filetypes=[(fmt, f"*.{EXTENSIONS.get(fmt, 'txt')}"), ("全部文件", "*.*")],
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as handle:
                handle.write(content)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("导出失败", str(exc))
            return
        self.status_var.set(f"已导出 {len(entries)} 条到 {path}")

    # ================================================================ 文本翻译

    def _open_text_translate(self) -> None:
        dialog = tk.Toplevel(self.root)
        dialog.title(f"文本翻译 · {self.config.language_label()} → 中文")
        dialog.transient(self.root)
        dialog.geometry("640x420")
        ttk.Label(dialog, text="原文(最多 4000 字)").pack(anchor="w", padx=12, pady=(12, 0))
        source = tk.Text(dialog, height=7, wrap="word")
        source.pack(fill="x", padx=12)
        result_var = tk.StringVar(value="")
        ttk.Label(dialog, text="译文").pack(anchor="w", padx=12, pady=(8, 0))
        result = tk.Text(dialog, height=8, wrap="word", state="disabled")
        result.pack(fill="both", expand=True, padx=12)
        state = ttk.Label(dialog, textvariable=result_var, style="Hint.TLabel")
        state.pack(anchor="w", padx=12)

        def run() -> None:
            raw = source.get("1.0", "end").strip()
            if not raw or len(raw) > 4000:
                messagebox.showinfo("文本翻译", "请输入 1–4000 字。")
                return
            run_button.configure(state="disabled")
            result_var.set("正在翻译…")

            def work() -> None:
                service = TranslationService(
                    engine=self._current_engine_key(),
                    source_lang=self.lang_var.get(),
                    google_endpoint=self.translate_endpoint_var.get().strip(),
                    openai_base_url=self.tr_base_var.get().strip() or self.base_url_var.get().strip(),
                    openai_api_key=self.tr_key_var.get().strip() or self.api_key_var.get().strip(),
                    openai_model=self.tr_model_var.get().strip() or "gpt-4o-mini",
                    online_fallback=True,
                    notify=lambda _msg: None,
                )
                translated = service.translate(raw) or ""
                service.close()

                def finish() -> None:
                    result.configure(state="normal")
                    result.delete("1.0", "end")
                    result.insert("1.0", translated or "(未获得译文)")
                    result.configure(state="disabled")
                    run_button.configure(state="normal")
                    if translated:
                        result_var.set("完成,已存入字幕库")
                        self.history.add(
                            SubtitleEntry(
                                session="文本翻译 · " + datetime.now().strftime("%Y-%m-%d"),
                                at=int(time.time() * 1000),
                                elapsed_ms=0,
                                raw=raw,
                                translated=translated,
                                language=self.lang_var.get(),
                            )
                        )
                        self._refresh_history()
                    else:
                        result_var.set("翻译失败,请检查翻译引擎设置")

                self.root.after(0, finish)

            threading.Thread(target=work, name="vst-text-translate", daemon=True).start()

        line = ttk.Frame(dialog)
        line.pack(fill="x", padx=12, pady=10)
        run_button = ttk.Button(line, text="翻译并保存", command=run)
        run_button.pack(side="right")
        ttk.Button(
            line,
            text="复制译文",
            command=lambda: self._copy(result.get("1.0", "end").strip()),
        ).pack(side="right", padx=(0, 6))
        ttk.Button(line, text="关闭", command=dialog.destroy).pack(side="right", padx=(0, 6))

    # ================================================================ 设置页动作

    def _reload_devices(self, quiet: bool = False) -> None:
        try:
            devices = list_loopback_devices()
        except AudioError as exc:
            if not quiet:
                messagebox.showwarning("音频设备", str(exc))
            return
        self.device_map = {"系统默认输出设备": None}
        for device in devices:
            self.device_map[device.label] = device.index
        current = self.device_combo.get()
        self.device_combo["values"] = list(self.device_map.keys())
        if current in self.device_map:
            self.device_combo.set(current)
        else:
            self.device_combo.current(0)

    def _save_settings(self) -> None:
        values: Dict[str, object] = {}
        ranges = {
            "sensitivity": (30, 500),
            "segment_seconds": (3, 20),
            "stop_minutes": (0, 240),
            "overlay_font_size": (12, 48),
            "cinema_font_size": (20, 96),
            "overlay_opacity": (20, 100),
            "export_offset_ms": (-600000, 600000),
        }
        for key, (low, high) in ranges.items():
            var = self.setting_vars.get(key)
            try:
                number = int(str(var.get()).strip())
            except (TypeError, ValueError, AttributeError):
                messagebox.showinfo("设置", f"「{key}」需要填写 {low}–{high} 之间的整数。")
                return
            if not low <= number <= high:
                messagebox.showinfo("设置", f"「{key}」需要填写 {low}–{high} 之间的整数。")
                return
            values[key] = number
        for key in ("original_only", "online_fallback", "partial_translate", "keep_awake"):
            var = self.setting_vars.get(key)
            if isinstance(var, tk.BooleanVar):
                values[key] = bool(var.get())
        values["font_family"] = self.font_var.get().strip() or "Microsoft YaHei UI"
        values["audio_device"] = self.device_map.get(self.device_combo.get())
        self.config.update(values)
        if self.overlay is not None:
            self.overlay.refresh()
        self.status_var.set("设置已保存" + ("" if not self.pipeline.is_active else "(识别相关项下次开始时生效)"))

    def _reset_settings(self) -> None:
        from .config import DEFAULTS

        protected = {"api_key", "translate_api_key", "overlay_x", "overlay_y", "cinema_y", "window_geometry"}
        self.config.update(
            {key: value for key, value in DEFAULTS.items() if key not in protected}
        )
        self._sync_ui_from_config()
        if self.overlay is not None:
            self.overlay.refresh()
        self.status_var.set("已恢复默认设置(密钥与悬浮窗位置已保留)")

    # ================================================================ 杂项

    def _copy_current(self) -> None:
        mode = self.config.display_mode()
        entry = SubtitleEntry(
            session="",
            at=0,
            elapsed_ms=0,
            raw=self.latest_raw,
            translated=self.latest_translated,
            language=self.config.language,
        )
        self._copy(entry_text(entry, mode))

    def _copy(self, content: str) -> None:
        if not content.strip():
            self.status_var.set("暂无可复制内容")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(content)
        self.status_var.set("已复制到剪贴板")

    def _on_close(self) -> None:
        try:
            self.config.set("window_geometry", self.root.geometry(), save=False)
        except tk.TclError:
            pass
        self._collect_ui_to_config()
        self.config.save()
        self.pipeline.stop()
        keep_awake(False)
        if self.overlay is not None:
            self.overlay.hide()
        self.history.close()
        self.root.destroy()


def cfg_devices():
    from .audio import list_loopback_devices

    try:
        return list_loopback_devices()
    except Exception:
        return []


HELP_TEXT = """使用帮助

一、它做什么
    抓取系统正在播放的声音(WASAPI 回环),实时识别英/日语语音并翻译成中文,
    以一块置顶、半透明的悬浮字幕叠加在视频画面上。

二、离线识别(默认,免费、不联网)
    1. 选好「识别语言」→ 点「下载英语/日语模型」,或点「导入本地 ZIP…」;
       项目目录 models/ 里已经放了英语和日语的模型 ZIP,可直接点「用项目自带模型」。
    2. 点「开始实时翻译」,然后切到播放器播放视频即可。

三、在线识别(更准,不下载模型)
    1. 「识别方式」选「在线识别」;
    2. 填 API Key。可选项(均为 OpenAI 兼容接口):
       · Groq(默认)   https://api.groq.com/openai/v1   whisper-large-v3   在 console.groq.com 免费注册
       · OpenAI 官方   https://api.openai.com/v1        whisper-1          (付费)
       · 硅基流动       https://api.siliconflow.cn/v1    FunAudioLLM/SenseVoiceSmall
    3. 点「开始实时翻译」。

四、翻译
    · 自动:装了 argostranslate 就离线翻译,否则走 Google 公开接口(免费、无需密钥);
    · 在线 · Google:https://translate.googleapis.com/translate_a/single,
      中国大陆直连通常不通,可换成可用镜像地址;
    · 在线 · OpenAI 兼容:填接口地址、模型名、密钥;
    · 不翻译:只显示原文。

五、悬浮字幕
    · 按住卡片任意空白处可拖动,位置会记住;
    · 工具栏:A− / A+ 调字号、「原文/译文」切换显示模式、「⏸」暂停、
      「大字」切到影院模式(全屏宽底部大字)、「气泡」缩成小圆点、「✕」停止;
    · 双击字幕可快速切换影院模式;
    · 「鼠标穿透」打开后,点击会直接落到下面的播放器上(此时到主界面关闭即可)。

六、字幕库
    每次识别完成的字幕自动写入本机 SQLite 数据库,支持搜索、按会话筛选、只看收藏、
    分页浏览,双击条目可收藏 / 编辑译文 / 复制 / 删除;可导出 TXT / SRT / VTT / JSON。

七、已知限制
    1. 独占全屏(exclusive fullscreen)的播放器无法叠加悬浮窗,
       请把播放器切到窗口化或无边框全屏;
    2. 在线识别会把音频上传到所填接口的服务商,请注意隐私;
    3. 离线小模型在嘈杂多人、专业术语场景识别率有限,在线识别明显更准;
    4. 背景音乐可能夹杂误识别,能量过滤只能缓解;
    5. 延迟:离线约 1–3 秒;在线约 2–5 秒(受接口速度影响);
    6. Windows 无法像 Android 那样区分「哪个应用在播放」,所以会捕获系统全部输出声音。

八、常见问题
    Q 一直没有字幕?
      A ① 视频是否真的有声音;② 系统音量是否为 0;③ 「设置」里换一个回环设备;
        ④ 看诊断栏的「电平」——一直是 0 说明没抓到声音。
    Q 在线识别报 401/404?
      A 401 是 Key 不对;404 检查接口地址(要以 /v1 结尾,程序会自动拼 /audio/transcriptions)。
    Q 悬浮字幕看不见?
      A 确认勾选了「显示悬浮字幕」;若播放器是独占全屏,请改成窗口化。
"""


def run() -> None:
    from .winutil import set_dpi_awareness

    set_dpi_awareness()
    root = tk.Tk()
    MainWindow(root)
    root.mainloop()
