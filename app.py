"""Native file organizer. Preview and disk operations use an asynchronous worker."""
from __future__ import annotations

import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
from queue import Empty, Queue
import stat
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from demo_files import make_demo_folder
from organizer import Organizer

PAPER, CARD, RAIL = "#f3f1eb", "#fffefa", "#f8f6f1"
INK, MUTED, BORDER = "#27323a", "#5f666e", "#dfd9cd"
DARK, GOLD = "#26343b", "#ebbb67"
FONT = "Microsoft YaHei UI"
GROUPS = (
    ("文档", "PDF、表格与笔记", "#557784"), ("图片", "照片、截图与插图", "#6a805e"),
    ("音视频", "音频与视频文件", "#7d7399"), ("压缩包", "ZIP 等压缩文件", "#a37b49"),
    ("安装包", "Windows 安装程序", "#936b6b"),
)
STATUS = {"ready": "可整理", "conflict": "同名冲突", "skipped": "保留原处"}


def size_text(size):
    if size is None:
        return "—"
    for divisor, unit in ((1024 ** 3, "GB"), (1024 ** 2, "MB"), (1024, "KB")):
        if size >= divisor:
            return f"{size / divisor:.1f} {unit}"
    return f"{size} B"


class OrganizerApp:
    def __init__(self, window, state_dir=None):
        self.window = window
        self.engine = Organizer(state_dir=state_dir)
        self.selected_folder = None
        self.plan = None
        self.history = []
        self.last_report = None
        self.last_error = None
        self.busy = False
        self.operation = ""
        self.closing = False
        self.queue = Queue()
        self.stop = Event()
        self.path_var = tk.StringVar(window, "尚未选择文件夹")
        self.status_var = tk.StringVar(window, "选择一个文件夹，或试用示例文件。")
        self.detail = tk.StringVar(window, "预览时，文件保留在原位置。")
        self.history_label = tk.StringVar(window, "当前文件夹暂无整理记录")
        self.metrics = {key: tk.StringVar(window, "—") for key in STATUS}
        self.configure()
        self.build()
        self.render()
        window.protocol("WM_DELETE_WINDOW", self.close)
        for key, action in (("<Control-o>", self.choose_folder), ("<Control-r>", self.refresh),
                            ("<Control-z>", self.undo_latest), ("<Escape>", self.cancel)):
            window.bind(key, lambda _, callback=action: callback())

    def configure(self):
        window = self.window
        window.title("下载文件整理器")
        window.configure(background=PAPER)
        sw, sh = window.winfo_screenwidth(), window.winfo_screenheight()
        width, height = min(1100, max(760, sw - 100)), min(738, max(540, sh - 92))
        window.geometry(f"{width}x{height}+{max(0, (sw-width)//2)}+{max(0, (sh-height)//2-12)}")
        window.minsize(760, 545)
        icon = Path(__file__).resolve().parent / "assets" / "app.ico"
        if icon.is_file():
            try:
                window.iconbitmap(default=str(icon))
            except tk.TclError:
                pass
        s = ttk.Style(window)
        s.theme_use("clam")
        for name, background in (("Base", PAPER), ("Rail", RAIL), ("Card", CARD)):
            s.configure(name + ".TFrame", background=background)
            s.configure(name + ".TLabel", background=background, foreground=INK, font=(FONT, 10))
        s.configure("Card.TFrame", borderwidth=1, bordercolor=BORDER, relief="solid")
        s.configure("Sub.TLabel", background=CARD, foreground=MUTED, font=(FONT, 9))
        s.configure("Hint.TLabel", background=PAPER, foreground=MUTED, font=(FONT, 9))
        s.configure("RailSub.TLabel", background=RAIL, foreground=MUTED, font=(FONT, 9))
        s.configure("Title.TLabel", background=PAPER, foreground=INK, font=(FONT, 27, "bold"))
        s.configure("Path.TEntry", fieldbackground=CARD, foreground=INK, bordercolor=BORDER, padding=(8, 5))
        s.map("Path.TEntry", fieldbackground=[("readonly", CARD)])
        for name, background, foreground, active in (
            ("Primary", GOLD, "#36291a", "#f3cc83"),
            ("Secondary", CARD, INK, "#f1ecdf"),
            ("Ghost", PAPER, INK, "#eae5da"),
        ):
            style = name + ".TButton"
            s.configure(style, background=background, foreground=foreground, bordercolor=BORDER,
                        lightcolor=background, darkcolor=background, focuscolor="#8b6a3c",
                        padding=(10, 7), font=(FONT, 10, "bold"))
            s.map(style, background=[("disabled", "#eeebe4"), ("active", active)],
                  foreground=[("disabled", "#84847b")], bordercolor=[("focus", "#8b6a3c")])
        s.configure("Files.Treeview", background=CARD, fieldbackground=CARD, foreground=INK,
                    borderwidth=0, rowheight=32, font=(FONT, 10))
        s.configure("Files.Treeview.Heading", background="#ece8de", foreground="#50595c",
                    padding=(5, 6), relief="flat", borderwidth=0, font=(FONT, 9, "bold"))
        s.map("Files.Treeview", background=[("selected", "#f5e7c8")], foreground=[("selected", INK)])
        s.map("Files.Treeview.Heading", background=[("active", "#ece8de")])
        s.configure("Run.Horizontal.TProgressbar", troughcolor="#e9e4d8", background=GOLD, bordercolor=BORDER)

    def button(self, parent, text, command, style="Secondary"):
        button = ttk.Button(parent, text=text, command=command, style=style + ".TButton", takefocus=True)
        button.bind("<Return>", lambda _: button.invoke())
        return button

    def build(self):
        layout = ttk.Frame(self.window, style="Base.TFrame")
        layout.pack(fill="both", expand=True)
        layout.columnconfigure(1, weight=1)
        layout.rowconfigure(0, weight=1)
        self.build_rail(layout)
        body = ttk.Frame(layout, style="Base.TFrame", padding=(21, 21, 21, 13))
        body.grid(row=0, column=1, sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.rowconfigure(3, weight=1)
        self.build_header(body)
        self.build_metrics(body)
        self.build_table(body)
        self.build_bottom(body)

    def build_rail(self, parent):
        rail = ttk.Frame(parent, style="Rail.TFrame", padding=(13, 18, 13, 13), width=190)
        rail.grid(row=0, column=0, sticky="nsew")
        rail.pack_propagate(False)
        brand = tk.Frame(rail, background=DARK, padx=10, pady=11)
        brand.pack(fill="x")
        icon = tk.Canvas(brand, width=27, height=26, background=DARK, highlightthickness=0)
        icon.pack(side="left", padx=(0, 7))
        icon.create_polygon(2, 7, 12, 7, 15, 11, 25, 11, 25, 24, 2, 24, fill="#f8e5b8")
        icon.create_line(9, 17, 19, 17, fill=DARK, width=2)
        wordmark = tk.Frame(brand, background=DARK)
        wordmark.pack(side="left")
        tk.Label(wordmark, text="下载整理", background=DARK, foreground="#fff9ed",
                 font=(FONT, 12, "bold")).pack(anchor="w")
        tk.Label(wordmark, text="本机文件工具", background=DARK, foreground="#f8e5b8",
                 font=(FONT, 8)).pack(anchor="w")
        ttk.Label(rail, text="归类规则", style="Rail.TLabel", font=(FONT, 11, "bold")).pack(anchor="w", pady=(17, 3))
        ttk.Label(rail, text="按扩展名分到分类文件夹", style="RailSub.TLabel").pack(anchor="w")
        for label, example, color in GROUPS:
            item = ttk.Frame(rail, style="Rail.TFrame")
            item.pack(fill="x", pady=(8, 0))
            badge = tk.Canvas(item, background=RAIL, width=12, height=13, highlightthickness=0)
            badge.create_rectangle(1, 2, 11, 11, fill=color, outline="")
            badge.pack(side="left", anchor="n", padx=(0, 7), pady=(2, 0))
            ttk.Label(item, text=label, style="Rail.TLabel").pack(anchor="w")
            ttk.Label(item, text=example, style="RailSub.TLabel").pack(anchor="w")
        bottom = ttk.Frame(rail, style="Rail.TFrame")
        bottom.pack(side="bottom", fill="x")
        tk.Frame(bottom, height=1, background=BORDER).pack(fill="x", pady=(7, 9))
        self.history_button = self.button(bottom, "整理历史", self.show_history)
        self.history_button.pack(fill="x")
        ttk.Label(bottom, textvariable=self.history_label, style="RailSub.TLabel",
                  wraplength=155).pack(anchor="w", pady=(5, 0))

    def build_header(self, body):
        header = ttk.Frame(body, style="Base.TFrame")
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text="下载文件整理器", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        self.sample_button = self.button(header, "试用示例", self.open_example, "Ghost")
        self.sample_button.grid(row=0, column=1, sticky="e")
        ttk.Label(header, text="先看文件去向，确认后再整理。支持撤销每一批移动。",
                  style="Hint.TLabel").grid(row=1, column=0, columnspan=2, sticky="w", pady=(2, 11))
        toolbar = ttk.Frame(body, style="Card.TFrame", padding=(10, 8))
        toolbar.grid(row=1, column=0, sticky="ew", pady=(0, 9))
        toolbar.columnconfigure(0, weight=1)
        ttk.Label(toolbar, text="当前文件夹", style="Card.TLabel",
                  font=(FONT, 10, "bold")).grid(row=0, column=0, sticky="w")
        entry = ttk.Entry(toolbar, textvariable=self.path_var, state="readonly",
                          style="Path.TEntry", takefocus=True, width=22)
        entry.grid(row=1, column=0, sticky="ew", pady=(4, 0), padx=(0, 7))
        self.folder_button = self.button(toolbar, "选择文件夹", self.choose_folder)
        self.folder_button.grid(row=1, column=1, pady=(4, 0))
        self.preview_button = self.button(toolbar, "重新预览", self.refresh, "Ghost")
        self.preview_button.grid(row=1, column=2, padx=(6, 0), pady=(4, 0))

    def build_metrics(self, body):
        panel = ttk.Frame(body, style="Base.TFrame")
        panel.grid(row=2, column=0, sticky="ew", pady=(0, 9))
        for i, (key, tone) in enumerate(zip(STATUS, ("#335f4d", "#79531b", MUTED))):
            panel.columnconfigure(i, weight=1, uniform="metrics")
            card = ttk.Frame(panel, style="Card.TFrame", padding=(10, 6))
            card.grid(row=0, column=i, sticky="ew", padx=(0, 7 if i < 2 else 0))
            card.columnconfigure(0, weight=1)
            ttk.Label(card, text=STATUS[key], style="Sub.TLabel").grid(row=0, column=0, sticky="w")
            tk.Label(card, textvariable=self.metrics[key], background=CARD, foreground=tone,
                     font=("Segoe UI Semibold", 17)).grid(row=0, column=1, sticky="e")

    def build_table(self, body):
        panel = ttk.Frame(body, style="Card.TFrame", padding=(10, 9, 10, 5))
        panel.grid(row=3, column=0, sticky="nsew")
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(1, weight=1)
        ttk.Label(panel, text="预览明细", style="Card.TLabel", font=(FONT, 11, "bold")).grid(
            row=0, column=0, sticky="w", pady=(0, 7))
        holder = ttk.Frame(panel, style="Card.TFrame", borderwidth=0)
        holder.grid(row=1, column=0, sticky="nsew")
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        fields = (("name", "文件", 215, 106, "w"), ("destination", "预览去向", 238, 109, "w"),
                  ("size", "大小", 68, 55, "e"), ("status", "状态", 90, 77, "w"))
        self.tree = ttk.Treeview(holder, columns=[field[0] for field in fields], show="headings",
                                 style="Files.Treeview", height=4, selectmode="browse", takefocus=True)
        for key, title, width, minimum, anchor in fields:
            self.tree.heading(key, text=title, anchor=anchor)
            self.tree.column(key, width=width, minwidth=minimum, anchor=anchor, stretch=key in {"name", "destination"})
        for key, color in (("ready", "#315943"), ("conflict", "#79531b"), ("skipped", MUTED)):
            self.tree.tag_configure(key, foreground=color)
        self.tree.tag_configure("odd", background="#f8f7f3")
        ybar = ttk.Scrollbar(holder, command=self.tree.yview, orient="vertical")
        xbar = ttk.Scrollbar(holder, command=self.tree.xview, orient="horizontal")
        self.tree.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        ybar.grid(row=0, column=1, sticky="ns")
        xbar.grid(row=1, column=0, sticky="ew")
        self.tree.bind("<<TreeviewSelect>>", self.show_line)
        self.empty = ttk.Label(holder, text="先选择文件夹", style="Sub.TLabel", font=(FONT, 13, "bold"))
        self.detail_label = ttk.Label(panel, textvariable=self.detail, style="Sub.TLabel", wraplength=560)
        self.detail_label.grid(row=2, column=0, sticky="ew", pady=(5, 0))
        panel.bind("<Configure>", lambda event: self.detail_label.configure(wraplength=max(280, event.width-23)))
        self.row_data = {}
        self.displayed_plan = object()

    def build_bottom(self, body):
        footer = ttk.Frame(body, style="Base.TFrame")
        footer.grid(row=4, column=0, sticky="ew", pady=(8, 0))
        footer.columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(footer, style="Run.Horizontal.TProgressbar", mode="determinate")
        self.progress.grid(row=0, column=0, columnspan=4, sticky="ew", pady=(0, 6))
        label = ttk.Label(footer, textvariable=self.status_var, style="Hint.TLabel", wraplength=525, justify="left")
        label.grid(row=1, column=0, sticky="ew", padx=(0, 7))
        self.undo_button = self.button(footer, "撤销上一批", self.undo_latest)
        self.undo_button.grid(row=1, column=1, padx=(0, 6))
        self.organize_button = self.button(footer, "确认整理", self.apply_preview, "Primary")
        self.organize_button.grid(row=1, column=2)
        self.cancel_button = self.button(footer, "停止操作", self.cancel)
        self.cancel_button.grid(row=1, column=3)
        footer.bind("<Configure>", lambda event: label.configure(wraplength=max(145, event.width-275)))

    def last_undoable(self):
        return next((batch for batch in self.history if batch.undoable), None)

    def controls(self):
        chosen = self.selected_folder is not None
        for button, eligible in (
            (self.folder_button, True), (self.sample_button, True),
            (self.preview_button, chosen), (self.history_button, chosen),
            (self.organize_button, bool(self.plan and self.plan.movable_count)),
            (self.undo_button, self.last_undoable() is not None),
        ):
            button.configure(state="normal" if eligible and not self.busy else "disabled")
        if self.busy and self.operation in {"整理", "撤销"}:
            self.progress.grid()
            self.cancel_button.grid()
            self.cancel_button.configure(state="disabled" if self.stop.is_set() else "normal")
        else:
            self.progress.grid_remove()
            self.cancel_button.grid_remove()

    def render(self):
        attrs = ("movable_count", "conflict_count", "skipped_count")
        for var, attr in zip(self.metrics.values(), attrs):
            var.set(str(getattr(self.plan, attr)) if self.plan else "—")
        if self.plan is not self.displayed_plan:
            self.tree.delete(*self.tree.get_children())
            self.row_data.clear()
            if self.plan:
                for index, item in enumerate(self.plan.items):
                    row_id = str(index)
                    self.row_data[row_id] = item
                    destination = str(item.destination or "保留原处").replace("/", "\\")
                    tags = (item.status, "odd") if index % 2 else (item.status,)
                    self.tree.insert("", "end", iid=row_id, tags=tags, values=(
                        item.name, destination, size_text(item.size), STATUS.get(item.status, item.status),
                    ))
            self.displayed_plan = self.plan
        if self.row_data:
            self.empty.place_forget()
        else:
            self.empty.configure(text="没有可预览的文件" if self.selected_folder else "先选择文件夹")
            self.empty.place(relx=.5, rely=.56, anchor="center")
        pending = sum(batch.pending for batch in self.history)
        if pending:
            info = f"{pending} 项待核对，请打开整理历史"
        elif self.history:
            info = f"当前文件夹共 {len(self.history)} 批记录"
        else:
            info = "当前文件夹暂无整理记录"
        self.history_label.set(info)
        self.controls()

    def show_line(self, _event=None):
        keys = self.tree.selection()
        item = self.row_data.get(keys[0]) if keys else None
        if item:
            destination = str(item.destination or "保留原处").replace("/", "\\")
            self.detail.set(f"{item.name}  →  {destination}  ·  {item.reason or STATUS.get(item.status, item.status)}")

    def choose_folder(self):
        if self.busy:
            return
        initial = self.selected_folder or Path.home() / "Downloads"
        if not initial.is_dir():
            initial = Path.home()
        choice = filedialog.askdirectory(parent=self.window, title="选择要整理的文件夹",
                                         initialdir=str(initial), mustexist=True)
        if choice:
            self.load_folder(Path(choice))

    def open_example(self):
        if not self.busy:
            self.run_task("创建示例", lambda: self.load_preview(make_demo_folder()))

    def load_folder(self, path):
        if self.busy:
            return
        self.selected_folder = Path(path)
        self.path_var.set(str(self.selected_folder))
        self.plan = None
        self.history = []
        self.last_report = None
        self.render()
        self.refresh()

    def refresh(self):
        root = self.selected_folder
        if root is not None and not self.busy:
            self.run_task("扫描", lambda: self.load_preview(root))

    def load_preview(self, root, report=None):
        return self.engine.preview(root), self.engine.history(root), report

    def apply_preview(self, confirmed=False):
        plan = self.plan
        if self.busy or not plan or not plan.movable_count:
            return
        if not confirmed and not messagebox.askokcancel(
            "确认整理这批文件",
            f"将移动 {plan.movable_count} 个文件到当前文件夹下的分类目录。\n"
            "同名冲突和预览后发生变化的文件会跳过。\n\n"
            "完成后可从整理历史撤销这批操作。",
            parent=self.window, default="cancel",
        ):
            return

        def apply():
            result = self.engine.apply(plan, progress=self.report_progress, cancelled=self.stop.is_set)
            return self.load_preview(plan.root, result)

        self.run_task("整理", apply)

    def undo_latest(self, confirmed=False):
        batch = self.last_undoable()
        if batch:
            self.undo_batch(batch, confirmed=confirmed)

    def undo_batch(self, batch, *, confirmed=False):
        root = self.selected_folder
        if self.busy or root is None or not batch.undoable:
            return
        if not confirmed and not messagebox.askokcancel(
            "撤销这批整理",
            f"尝试恢复 {batch.undoable} 个文件到各自原来的位置。\n"
            "原位置如果已有新文件，将保留双方并记录冲突。",
            parent=self.window, default="cancel",
        ):
            return

        def undo():
            result = self.engine.undo(batch.run_id, progress=self.report_progress, cancelled=self.stop.is_set)
            return self.load_preview(root, result)

        self.run_task("撤销", undo)

    def report_progress(self, done, total):
        self.queue.put(("progress", (done, total)))

    def run_task(self, name, work):
        self.busy = True
        self.last_error = None
        self.operation = name
        self.stop.clear()
        self.status_var.set(f"正在{name}…")
        self.progress.configure(value=0, maximum=1)
        self.controls()

        def worker():
            try:
                self.queue.put(("success", work()))
            except Exception as error:
                self.queue.put(("error", error))

        Thread(target=worker, name="organizer-worker", daemon=True).start()
        self.window.after(25, self.drain)

    def drain(self):
        while True:
            try:
                kind, value = self.queue.get_nowait()
            except Empty:
                self.window.after(25, self.drain)
                return
            if kind == "progress":
                done, total = value
                self.progress.configure(value=done, maximum=max(total, 1))
                suffix = " · 正在停止" if self.stop.is_set() else ""
                self.status_var.set(f"{self.operation}  {done} / {total}{suffix}")
                continue
            self.busy = False
            if kind == "success":
                self.finish(value)
            else:
                self.last_error = value
                if self.operation in {"整理", "撤销", "扫描"}:
                    self.plan = None
                    self.history = []
                self.status_var.set(f"{self.operation}未完成。{str(value).strip() or type(value).__name__}")
                self.detail.set("重新预览可核对文件位置和整理历史。")
                self.render()
            if self.closing:
                self.window.destroy()
            return

    def finish(self, value):
        self.plan, self.history, report = value
        self.selected_folder = self.plan.root
        self.path_var.set(str(self.selected_folder))
        if report is None:
            count = len(self.plan.items)
            self.status_var.set(f"预览完成，共 {count} 个文件。" if count else "当前文件夹没有可预览的文件。")
            self.detail.set("选择一行可查看文件的完整去向。")
        else:
            self.last_report = report
            moved = self.operation == "整理"
            counts = [f"移入分类 {report.moved} 项" if moved else f"恢复原处 {report.restored} 项"]
            if report.skipped:
                counts.append(f"跳过 {report.skipped} 项")
            if report.failed:
                counts.append(f"失败 {report.failed} 项")
            if self.stop.is_set():
                counts.append("已停止")
            self.status_var.set(" · ".join(counts))
            issue = next((item for item in report.items if item.status not in {"moved", "restored"} and item.reason), None)
            self.detail.set(f"{issue.name} · {issue.reason}" if issue else "可在整理历史查看这批记录。")
        self.render()

    def cancel(self):
        if self.busy and self.operation in {"整理", "撤销"}:
            self.stop.set()
            self.status_var.set("正在停止，已完成的项目会写入整理历史。")
            self.controls()

    def close(self):
        if not self.busy:
            self.window.destroy()
        elif messagebox.askokcancel("停止并退出", "将等当前文件操作结束，再关闭应用。", parent=self.window):
            self.closing = True
            self.stop.set()
            self.controls()

    def show_history(self):
        if self.busy or not self.selected_folder:
            return
        dialog = tk.Toplevel(self.window)
        dialog.withdraw()
        dialog.title("整理历史")
        dialog.transient(self.window)
        dialog.configure(background=PAPER)
        dialog.minsize(430, 288)
        outer = ttk.Frame(dialog, style="Base.TFrame", padding=16)
        outer.pack(expand=True, fill="both")
        ttk.Label(outer, text="当前文件夹的整理历史", style="Title.TLabel",
                  font=(FONT, 16, "bold")).pack(anchor="w")
        ttk.Label(outer, text=str(self.selected_folder), style="Hint.TLabel",
                  wraplength=525).pack(anchor="w", pady=(2, 8))
        frame = ttk.Frame(outer, style="Base.TFrame")
        frame.pack(expand=True, fill="both")
        table = ttk.Treeview(frame, columns=("date", "moves", "undo", "pending"), show="headings",
                             height=6, selectmode="browse", style="Files.Treeview")
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=table.yview)
        table.configure(yscrollcommand=scrollbar.set)
        table.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        for col, title, width in (("date", "整理时间", 175), ("moves", "已移动", 72),
                                  ("undo", "已恢复", 72), ("pending", "待核对", 72)):
            table.heading(col, text=title, anchor="w")
            table.column(col, width=width, minwidth=58)
        index = {}
        for ordinal, batch in enumerate(self.history):
            key = str(ordinal)
            index[key] = batch
            table.insert("", "end", iid=key, values=(
                str(batch.created_at).replace("T", " ")[:19], batch.moved, batch.restored, batch.pending,
            ))
        note = tk.StringVar(dialog, "选择一批记录查看撤销状态。" if index else "暂无整理记录。")
        ttk.Label(outer, textvariable=note, style="Hint.TLabel").pack(anchor="w", pady=(8, 5))
        actions = ttk.Frame(outer, style="Base.TFrame")
        actions.pack(fill="x")
        self.button(actions, "关闭", dialog.destroy).pack(side="right")

        def selection():
            rows = table.selection()
            return index.get(rows[0]) if rows else None

        def undo_selected():
            batch = selection()
            if batch and batch.undoable:
                dialog.destroy()
                self.undo_batch(batch)

        undo = self.button(actions, "撤销选中批次", undo_selected, "Primary")
        undo.pack(side="right", padx=(0, 6))
        undo.configure(state="disabled")

        def refresh_note(_):
            batch = selection()
            undo.configure(state="normal" if batch and batch.undoable else "disabled")
            if batch:
                note.set("还有待核对项目，原位置或目标位置有变化。" if batch.pending else
                         ("可以撤销尚未恢复的项目。" if batch.undoable else "这批记录暂无可撤销的项目。"))

        table.bind("<<TreeviewSelect>>", refresh_note)
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        dialog.geometry("550x335")
        dialog.deiconify()
        dialog.grab_set()
        table.focus_set()


def enable_dpi():
    if os.name == "nt":
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except (AttributeError, OSError):
                pass


def hash_files(folder):
    result = {}
    for directory, subdirs, names in os.walk(folder, followlinks=False):
        parent = Path(directory)
        attributes = stat.FILE_ATTRIBUTE_REPARSE_POINT
        subdirs[:] = [name for name in subdirs if not (parent / name).is_symlink()
                      and not (getattr((parent / name).lstat(), "st_file_attributes", 0) & attributes)]
        for name in names:
            path = parent / name
            status = path.lstat()
            if stat.S_ISREG(status.st_mode) and not (getattr(status, "st_file_attributes", 0) & attributes):
                with path.open("rb") as stream:
                    result[path.relative_to(folder).as_posix()] = file_digest(stream, "sha256").hexdigest()
    return result


def await_gui(app):
    end = monotonic() + 30
    while app.busy:
        if monotonic() >= end:
            raise RuntimeError("等待窗口操作超时")
        app.window.update()
        sleep(.015)
    if app.last_error:
        raise app.last_error


def run_self_test(args):
    """Run the real Tk event loop and disk lifecycle in isolated fixtures."""
    data = {"gui_created": False, "window_withdrawn": False}
    root = None
    try:
        with TemporaryDirectory(prefix="download-organizer-check-") as target:
            scratch = Path(target)
            folder = args.folder if args.folder else make_demo_folder(scratch)
            db = args.state_dir if args.state_dir else scratch / "journal"
            before = hash_files(folder)
            root = tk.Tk()
            data["gui_created"] = True
            root.withdraw()
            data["window_withdrawn"] = root.state() == "withdrawn"
            app = OrganizerApp(root, state_dir=db)
            app.load_folder(folder)
            await_gui(app)
            plan = app.plan
            if hash_files(folder) != before:
                raise RuntimeError("扫描改变了测试目录")
            if not plan or not plan.movable_count:
                raise RuntimeError("测试目录没有可以整理的文件")
            data["preview"] = {"ready": plan.movable_count, "conflict": plan.conflict_count,
                               "skipped": plan.skipped_count}
            data["tree_rows"] = len(app.tree.get_children())
            app.apply_preview(confirmed=True)
            await_gui(app)
            result = app.last_report
            data["apply"] = {"moved": result.moved, "skipped": result.skipped, "failed": result.failed}
            if result.moved != plan.movable_count or result.failed:
                raise RuntimeError("实际整理数量与预览不一致")
            app.undo_latest(confirmed=True)
            await_gui(app)
            result = app.last_report
            data["undo"] = {"restored": result.restored, "skipped": result.skipped, "failed": result.failed}
            data["hashes_before"] = before
            data["hashes_after"] = hash_files(folder)
            if result.restored != plan.movable_count or data["hashes_after"] != before:
                raise RuntimeError("撤销后，测试文件的位置或内容变化")
            data["ok"] = True
    except Exception as error:
        data["ok"] = False
        data["error"] = f"{type(error).__name__}: {error}"
    finally:
        if root is not None:
            root.destroy()
    args.self_test.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if data["ok"] else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="下载文件整理器")
    parser.add_argument("--folder", type=Path, help="打开后预览的目录")
    parser.add_argument("--state-dir", type=Path, help="历史记录保存目录")
    parser.add_argument("--self-test", type=Path, help="测试隔离样例目录中的整理和撤销，写入 JSON")
    args = parser.parse_args(argv)
    enable_dpi()
    if args.self_test:
        return run_self_test(args)
    window = tk.Tk()
    app = OrganizerApp(window, state_dir=args.state_dir)
    if args.folder:
        window.after_idle(lambda: app.load_folder(args.folder))
    window.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
