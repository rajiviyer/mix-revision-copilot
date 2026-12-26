"""Standalone Tk desktop for the first mix-revision workflow."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import queue
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .desktop_logic import resolved_edit, resolved_eq_edit
from .llm import OpenAIResponsesAdapter, ProviderError
from .orchestration import Session
from .playback import AudioPlayer, export_verified_preview, load_verified_pair
from .project import _inspect_wav, create_project
from .tools import ProjectTools, seconds_to_frame
from .waveform import waveform_peaks


BG = "#0d111b"
PANEL = "#151d2a"
FIELD = "#202a39"
TEXT = "#eef2f7"
MUTED = "#9aabbb"
ACCENT = "#86e5cc"


class _LocalVerificationAdapter:
    """Identifies a local audit session; it never makes model requests."""
    provider = "local"
    model = "verification-only"

    def complete(self, history, tools):
        raise ProviderError("LOCAL_ONLY", "This session cannot contact a model.", "Connect a model for conversation.")


class MixRevisionApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Mix Revision Copilot")
        self.geometry("1400x900")
        self.minsize(1100, 700)
        self.configure(bg=BG)
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mix-worker")
        self.wave_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="waveform")
        self.messages = queue.Queue()
        self.busy = False
        self.project_dir = None
        self.project = None
        self.session = None  # Accessed only on the worker thread.
        self.stems = []
        self.regions = []
        self.render_ids = []
        self.report = None
        self.player = None
        self.pending_report = None
        self._seeking = False
        self._selection_version = 0
        self._render_generation = None
        self._wave_generation = 0
        self._wave_data = None
        self._wave_drag = None
        self._wave_future = None
        self._build_style()
        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._close)
        self._poll_id = self.after(100, self._poll)

    def _build_style(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(".", background=BG, foreground=TEXT, fieldbackground=FIELD, font=("Segoe UI", 10))
        style.configure("TFrame", background=BG)
        style.configure("Card.TFrame", background=PANEL)
        style.configure("TLabel", background=BG, foreground=TEXT)
        style.configure("Card.TLabel", background=PANEL, foreground=TEXT)
        style.configure("Muted.TLabel", background=BG, foreground=MUTED)
        style.configure("CardMuted.TLabel", background=PANEL, foreground=MUTED)
        style.configure("Heading.TLabel", background=BG, foreground=TEXT, font=("Segoe UI", 17, "bold"))
        style.configure("Brand.TLabel", background=BG, foreground=ACCENT, font=("Segoe UI", 11, "bold"))
        style.configure("TButton", padding=(12, 7), background=FIELD, foreground=TEXT, borderwidth=0)
        style.map("TButton", background=[("active", "#314455"), ("disabled", "#1b2630")])
        style.configure("Accent.TButton", padding=(14, 8), background=ACCENT, foreground="#10251f", font=("Segoe UI", 10, "bold"))
        style.map("Accent.TButton", background=[("active", "#9aeccf"), ("disabled", "#435e58")])
        style.configure("TNotebook", background=BG, borderwidth=0)
        style.configure("TNotebook.Tab", background=PANEL, foreground=MUTED, padding=(18, 10), borderwidth=0)
        style.map("TNotebook.Tab", background=[("selected", FIELD)], foreground=[("selected", TEXT)])
        style.configure("TCheckbutton", background=BG, foreground=TEXT)
        style.map("TCheckbutton", background=[("active", BG)])
        style.configure("TEntry", fieldbackground=FIELD, foreground=TEXT, insertcolor=TEXT)
        style.configure("TCombobox", fieldbackground=FIELD, foreground=TEXT, arrowcolor=TEXT)

    def _build_ui(self):
        header = ttk.Frame(self, padding=(24, 18, 24, 12))
        header.pack(fill="x")
        brand = ttk.Frame(header); brand.pack(side="left")
        ttk.Label(brand, text="◈  MIX REVISION", style="Brand.TLabel").pack(anchor="w")
        ttk.Label(brand, text="COPILOT  /  YOUR SESSION WORKSPACE", style="Muted.TLabel", font=("Segoe UI", 8)).pack(anchor="w", pady=(2, 0))
        self.project_status = tk.StringVar(value="No project open")
        ttk.Label(header, textvariable=self.project_status, style="Muted.TLabel").pack(side="right")

        body = ttk.Panedwindow(self, orient="horizontal")
        body.pack(fill="both", expand=True, padx=20, pady=(0, 16))
        left = ttk.Frame(body)
        right = ttk.Frame(body, style="Card.TFrame", padding=16)
        body.add(left, weight=3)
        body.add(right, weight=2)
        self.tabs = ttk.Notebook(left)
        self.tabs.pack(fill="both", expand=True, padx=(0, 12))
        setup_page = ttk.Frame(self.tabs)
        edit_page = ttk.Frame(self.tabs)
        self.edit_page = edit_page
        self.setup_tab = self._scrolling_page(setup_page)
        self.edit_tab = self._scrolling_page(edit_page)
        self.compare_tab = ttk.Frame(self.tabs, padding=18)
        self.tabs.add(setup_page, text="01  Project")
        self.tabs.add(edit_page, text="02  Studio")
        self.tabs.add(self.compare_tab, text="03  Listen & verify")
        self._build_setup()
        self._build_edit()
        self._build_compare()

        ttk.Label(right, text="COPILOT  /  SESSION", style="Card.TLabel", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        ttk.Label(right, text="Your conversation and the actions behind it", style="CardMuted.TLabel").pack(anchor="w", pady=(3, 10))
        trace_frame = ttk.Frame(right, style="Card.TFrame")
        trace_frame.pack(fill="both", expand=True)
        self.trace = tk.Text(trace_frame, bg="#121a23", fg=TEXT, insertbackground=TEXT, relief="flat",
                             wrap="word", padx=12, pady=12, font=("Consolas", 9), state="disabled")
        scroll = ttk.Scrollbar(trace_frame, command=self.trace.yview)
        self.trace.configure(yscrollcommand=scroll.set)
        self.trace.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.status = tk.StringVar(value="Create or open a project to begin.")
        ttk.Label(self, textvariable=self.status, style="Muted.TLabel", padding=(24, 0, 24, 12)).pack(fill="x")

    def _scrolling_page(self, page):
        canvas = tk.Canvas(page, bg=BG, highlightthickness=0)
        scroll = ttk.Scrollbar(page, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        content = ttk.Frame(canvas, padding=18)
        window = canvas.create_window(0, 0, anchor="nw", window=content)
        content.bind("<Configure>", lambda event: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))
        return content

    def _build_setup(self):
        frame = self.setup_tab
        ttk.Label(frame, text="Set up your project", style="Heading.TLabel").pack(anchor="w")
        ttk.Label(frame, text="Original WAV files remain in place. All stems must start at the same frame.",
                  style="Muted.TLabel", wraplength=700).pack(anchor="w", pady=(4, 14))
        row = ttk.Frame(frame); row.pack(fill="x")
        ttk.Button(row, text="Open existing project", command=self._open_project).pack(side="left")
        ttk.Button(row, text="Select stems…", command=self._choose_stems).pack(side="left", padx=8)
        self.stem_summary = tk.StringVar(value="No stems selected")
        ttk.Label(frame, textvariable=self.stem_summary, style="Muted.TLabel", wraplength=710).pack(anchor="w", pady=(12, 8))

        dest = ttk.Frame(frame); dest.pack(fill="x", pady=4)
        ttk.Button(dest, text="Project location…", command=self._choose_parent).pack(side="left")
        self.parent_var = tk.StringVar(); ttk.Entry(dest, textvariable=self.parent_var, state="readonly").pack(side="left", fill="x", expand=True, padx=8)
        name = ttk.Frame(frame); name.pack(fill="x", pady=4)
        ttk.Label(name, text="Project name", width=16).pack(side="left")
        self.name_var = tk.StringVar(value="My mix revision")
        ttk.Entry(name, textvariable=self.name_var).pack(side="left", fill="x", expand=True)
        self.aligned = tk.BooleanVar()
        ttk.Checkbutton(frame, text="I confirm every stem begins at the same timeline frame zero", variable=self.aligned).pack(anchor="w", pady=(10, 8))

        ttk.Separator(frame).pack(fill="x", pady=8)
        ttk.Label(frame, text="Protected regions", font=("Segoe UI", 12, "bold")).pack(anchor="w")
        ttk.Label(frame, text="Define regions before creating the project. Edits cannot overlap them.", style="Muted.TLabel").pack(anchor="w", pady=(2, 8))
        protect = ttk.Frame(frame); protect.pack(fill="x")
        self.region_scope = tk.StringVar(value="All stems")
        self.region_combo = ttk.Combobox(protect, textvariable=self.region_scope, state="readonly", width=24, values=["All stems"])
        self.region_combo.pack(side="left")
        ttk.Label(protect, text="From").pack(side="left", padx=(10, 3))
        self.region_start = tk.StringVar(value="0")
        ttk.Entry(protect, textvariable=self.region_start, width=9).pack(side="left")
        ttk.Label(protect, text="to").pack(side="left", padx=4)
        self.region_end = tk.StringVar(value="1")
        ttk.Entry(protect, textvariable=self.region_end, width=9).pack(side="left")
        ttk.Label(protect, text="sec").pack(side="left", padx=3)
        ttk.Button(protect, text="Add", command=self._add_region).pack(side="left", padx=5)
        self.region_list = tk.Listbox(frame, height=4, bg=FIELD, fg=TEXT, selectbackground="#436854", relief="flat", font=("Segoe UI", 10))
        self.region_list.pack(fill="x", pady=8)
        row = ttk.Frame(frame); row.pack(fill="x")
        ttk.Button(row, text="Remove selected", command=self._remove_region).pack(side="left")
        self.no_protection = tk.BooleanVar()
        ttk.Checkbutton(row, text="I confirm there are no protected regions", variable=self.no_protection).pack(side="left", padx=12)
        ttk.Button(frame, text="Create project", style="Accent.TButton", command=self._create_project).pack(anchor="w", pady=18)
        ttk.Button(frame, text="Edit open project's protection in a new project…", command=self._copy_protection).pack(anchor="w", pady=(0, 8))
        self.loaded_summary = tk.StringVar(value="")
        ttk.Label(frame, textvariable=self.loaded_summary, style="Muted.TLabel", wraplength=710).pack(anchor="w")

    def _build_edit(self):
        frame = self.edit_tab
        ttk.Label(frame, text="Shape the moment", style="Heading.TLabel").pack(anchor="w")
        ttk.Label(frame, text="Choose a stem, select a section, and decide what it needs.", style="Muted.TLabel").pack(anchor="w", pady=(4, 10))
        track = ttk.Frame(frame); track.pack(fill="x")
        ttk.Label(track, text="SELECTED STEM", style="Muted.TLabel", font=("Segoe UI", 8, "bold")).pack(anchor="w")
        self.edit_stem = tk.StringVar()
        self.edit_stem_combo = ttk.Combobox(track, textvariable=self.edit_stem, state="readonly")
        self.edit_stem_combo.pack(fill="x", pady=(5, 8))
        self.edit_stem_combo.bind("<<ComboboxSelected>>", self._request_waveform)
        wave_header = ttk.Frame(frame); wave_header.pack(fill="x")
        ttk.Label(wave_header, text="WAVEFORM", style="Muted.TLabel", font=("Segoe UI", 8, "bold")).pack(side="left")
        self.wave_status = tk.StringVar(value="Open a project to view a stem")
        ttk.Label(wave_header, textvariable=self.wave_status, style="Muted.TLabel", font=("Segoe UI", 8)).pack(side="right")
        self.wave_canvas = tk.Canvas(frame, height=112, bg="#111b27", highlightthickness=1,
                                     highlightbackground="#2c3a4b", cursor="crosshair")
        self.wave_canvas.pack(fill="x", pady=(5, 10))
        self.wave_canvas.bind("<Configure>", lambda event: self._draw_waveform())
        self.wave_canvas.bind("<ButtonPress-1>", self._wave_start)
        self.wave_canvas.bind("<B1-Motion>", self._wave_move)
        self.wave_canvas.bind("<ButtonRelease-1>", self._wave_end)
        self.edit_start = tk.StringVar(value="0"); self.edit_end = tk.StringVar(value="1")
        self.edit_gain = tk.StringVar(value="-2")
        self.edit_start.trace_add("write", lambda *args: self._draw_waveform())
        self.edit_end.trace_add("write", lambda *args: self._draw_waveform())
        form = ttk.Frame(frame); form.pack(fill="x")
        self.edit_form = form
        ttk.Label(form, text="EDIT", style="Muted.TLabel", font=("Segoe UI", 8, "bold")).grid(row=0, column=0, sticky="w")
        ttk.Label(form, text="FROM  /  SEC", style="Muted.TLabel", font=("Segoe UI", 8, "bold")).grid(row=0, column=1, sticky="w", padx=(10, 0))
        ttk.Label(form, text="TO  /  SEC", style="Muted.TLabel", font=("Segoe UI", 8, "bold")).grid(row=0, column=2, sticky="w", padx=(10, 0))
        ttk.Label(form, text="CHANGE  /  dB", style="Muted.TLabel", font=("Segoe UI", 8, "bold")).grid(row=0, column=3, sticky="w", padx=(10, 0))
        self.edit_mode = tk.StringVar(value="Volume")
        self.mode_combo = ttk.Combobox(form, textvariable=self.edit_mode, state="readonly", width=11, values=["Volume", "Tone / EQ"])
        self.mode_combo.grid(row=1, column=0, sticky="ew", pady=(5, 0))
        self.mode_combo.bind("<<ComboboxSelected>>", self._mode_changed)
        ttk.Entry(form, textvariable=self.edit_start, width=9).grid(row=1, column=1, sticky="ew", padx=(10, 0), pady=(5, 0))
        ttk.Entry(form, textvariable=self.edit_end, width=9).grid(row=1, column=2, sticky="ew", padx=(10, 0), pady=(5, 0))
        ttk.Entry(form, textvariable=self.edit_gain, width=9).grid(row=1, column=3, sticky="ew", padx=(10, 0), pady=(5, 0))
        self.eq_frequency = tk.StringVar(value="1000")
        self.eq_controls = ttk.Frame(frame)
        ttk.Label(self.eq_controls, text="CENTER FREQUENCY  /  Hz", style="Muted.TLabel", font=("Segoe UI", 8, "bold")).pack(side="left")
        ttk.Entry(self.eq_controls, textvariable=self.eq_frequency, width=10).pack(side="left", padx=10)
        ttk.Label(self.eq_controls, text="One bell band · Q 1 · ±12 dB", style="Muted.TLabel").pack(side="left")
        for col in range(4): form.columnconfigure(col, weight=1)
        ttk.Label(frame, text="MESSAGE TO COPILOT", style="Muted.TLabel", font=("Segoe UI", 8, "bold")).pack(anchor="w", pady=(12, 5))
        self.prompt = tk.Text(frame, height=2, bg=FIELD, fg=TEXT, insertbackground=TEXT, relief="flat", wrap="word", padx=8, pady=6, font=("Segoe UI", 10))
        self.prompt.pack(fill="x")
        self.prompt.insert("1.0", "Please apply this change and verify the preview.")
        row = ttk.Frame(frame); row.pack(fill="x", pady=(10, 12))
        self.render_button = ttk.Button(row, text="Review & render  →", style="Accent.TButton", command=self._review_render)
        self.render_button.pack(side="left")
        ttk.Button(row, text="Ask Copilot", command=self._ask).pack(side="left", padx=8)
        creds = ttk.Frame(frame, style="Card.TFrame", padding=10); creds.pack(fill="x")
        ttk.Label(creds, text="MODEL CONNECTION", style="Card.TLabel", font=("Segoe UI", 9, "bold")).grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 6))
        ttk.Label(creds, text="OpenAI API key", style="Card.TLabel").grid(row=1, column=0, sticky="w")
        self.api_key = tk.StringVar(); ttk.Entry(creds, textvariable=self.api_key, show="•", width=26).grid(row=1, column=1, sticky="ew", padx=8)
        ttk.Label(creds, text="Model", style="Card.TLabel").grid(row=1, column=2, sticky="w")
        self.model = tk.StringVar(value="gpt-4.1-mini"); ttk.Entry(creds, textvariable=self.model, width=17).grid(row=1, column=3, sticky="ew", padx=(8, 0))
        ttk.Label(creds, text="Conversation", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=(8, 0))
        self.conversation = tk.StringVar(value="New conversation")
        self.conversation_combo = ttk.Combobox(creds, textvariable=self.conversation, state="readonly", values=["New conversation"])
        self.conversation_combo.grid(row=2, column=1, columnspan=2, sticky="ew", padx=8, pady=(8, 0))
        ttk.Button(creds, text="Connect", command=self._connect).grid(row=2, column=3, sticky="e", pady=(8, 0))
        creds.columnconfigure(1, weight=1)
        self.connection_label = tk.StringVar(value="Not connected")
        ttk.Label(creds, textvariable=self.connection_label, style="CardMuted.TLabel").grid(row=3, column=0, columnspan=4, sticky="w", pady=(8, 0))
        ttk.Button(creds, text="Disconnect", command=self._disconnect).grid(row=4, column=0, sticky="w", pady=(5, 0))

    def _build_compare(self):
        frame = self.compare_tab
        ttk.Label(frame, text="Verify & compare", style="Heading.TLabel").pack(anchor="w")
        ttk.Label(frame, text="One transport keeps reference and preview at the same position.", style="Muted.TLabel").pack(anchor="w", pady=(4, 16))
        row = ttk.Frame(frame); row.pack(fill="x")
        ttk.Label(row, text="Render").pack(side="left")
        self.render_var = tk.StringVar()
        self.render_combo = ttk.Combobox(row, textvariable=self.render_var, state="readonly")
        self.render_combo.pack(side="left", fill="x", expand=True, padx=10)
        self.render_combo.bind("<<ComboboxSelected>>", self._render_selected)
        ttk.Button(row, text="Verify selected", command=self._verify_selected).pack(side="left")
        self.verify_status = tk.StringVar(value="UNVERIFIED  ·  Select a render and run verification")
        ttk.Label(frame, textvariable=self.verify_status, foreground=ACCENT, font=("Segoe UI", 11, "bold"), wraplength=700).pack(anchor="w", pady=(18, 8))
        ttk.Label(frame, text="EDITED STEM  /  SOURCE WAVEFORM", style="Muted.TLabel", font=("Segoe UI", 8, "bold")).pack(anchor="w", pady=(0, 4))
        self.compare_wave = tk.Canvas(frame, height=65, bg="#111b27", highlightthickness=1, highlightbackground="#2c3a4b")
        self.compare_wave.pack(fill="x", pady=(0, 10))
        self.compare_wave.bind("<Configure>", lambda event: self._draw_waveform())
        self.compare_wave.bind("<Button-1>", self._wave_seek)
        checks_frame = ttk.Frame(frame); checks_frame.pack(fill="both", expand=True)
        self.checks = tk.Text(checks_frame, height=12, bg=FIELD, fg=TEXT, relief="flat", wrap="word", padx=10, pady=10, font=("Consolas", 9), state="disabled")
        checks_scroll = ttk.Scrollbar(checks_frame, command=self.checks.yview)
        self.checks.configure(yscrollcommand=checks_scroll.set)
        self.checks.pack(side="left", fill="both", expand=True)
        checks_scroll.pack(side="right", fill="y")
        ttk.Separator(frame).pack(fill="x", pady=14)
        row = ttk.Frame(frame); row.pack(fill="x")
        ttk.Button(row, text="Load verified comparison", command=self._load_comparison).pack(side="left")
        ttk.Button(row, text="Play", command=self._play).pack(side="left", padx=(12, 4))
        ttk.Button(row, text="Pause", command=self._pause).pack(side="left", padx=4)
        self.choice = tk.StringVar(value="reference")
        ttk.Radiobutton(row, text="Before", variable=self.choice, value="reference", command=self._switch).pack(side="left", padx=(14, 4))
        ttk.Radiobutton(row, text="After", variable=self.choice, value="preview", command=self._switch).pack(side="left", padx=4)
        self.position = tk.DoubleVar(value=0)
        self.slider = ttk.Scale(frame, from_=0, to=1, variable=self.position)
        self.slider.pack(fill="x", pady=(18, 3))
        self.slider.bind("<ButtonPress-1>", lambda event: setattr(self, "_seeking", True))
        self.slider.bind("<ButtonRelease-1>", self._seek)
        self.position_label = tk.StringVar(value="0:00 / 0:00")
        ttk.Label(frame, textvariable=self.position_label, style="Muted.TLabel").pack(anchor="e")
        ttk.Button(frame, text="Export verified preview…", command=self._export_preview).pack(anchor="w", pady=(8, 0))

    def _trace(self, title, data):
        if isinstance(data, (dict, list)):
            data = json.dumps(data, ensure_ascii=True, indent=2)
        self.trace.configure(state="normal")
        self.trace.insert("end", f"{title}\n{data}\n\n")
        self.trace.see("end"); self.trace.configure(state="disabled")

    def _work(self, description, function, done, failed=None):
        if self.busy:
            messagebox.showinfo("Please wait", "An operation is already running.", parent=self); return
        self.busy = True; self.status.set(description)
        def worker():
            try:
                self.messages.put(("done", done, function(), None, failed))
            except Exception as exc:
                self.messages.put(("done", done, None, str(exc), failed))
        self.executor.submit(worker)

    def _poll(self):
        try:
            while True:
                item = self.messages.get_nowait()
                if item[0] == "event":
                    self._event(item[1])
                elif item[0] == "waveform":
                    _, generation, value, failure = item
                    if generation == self._wave_generation:
                        self._wave_data = value
                        self.wave_status.set(failure or "Scaled to fit · drag to select · outlines show protection")
                        self._draw_waveform()
                elif item[0] == "done":
                    _, done, result, failure, failed = item
                    self.busy = False
                    if failure:
                        if failed: failed()
                        self.status.set("Something needs attention.")
                        messagebox.showerror("Mix Revision Copilot", failure, parent=self)
                    else:
                        done(result)
        except queue.Empty:
            pass
        if self.player:
            frame, _ = self.player.buffer.position()
            if not self._seeking:
                self.position.set(frame)
            rate = self.player.buffer.rate
            self.position_label.set(f"{self._clock(frame / rate)} / {self._clock(self.player.buffer.frames / rate)}")
            self._update_playhead(frame, self.player.buffer.frames)
            if frame >= self.player.buffer.frames:
                self._pause()
        self._poll_id = self.after(100, self._poll)

    @staticmethod
    def _clock(seconds):
        minutes, seconds = divmod(int(seconds), 60)
        return f"{minutes}:{seconds:02d}"

    def _mode_changed(self, _event=None):
        if self.edit_mode.get() == "Tone / EQ":
            self.eq_controls.pack(fill="x", after=self.edit_form, pady=(8, 0))
        else:
            self.eq_controls.pack_forget()

    def _request_waveform(self, _event=None):
        self._wave_generation += 1
        generation = self._wave_generation
        if self._wave_future:
            self._wave_future.cancel()
        self._wave_data = None
        self._draw_waveform()
        index = self.edit_stem_combo.current()
        if not self.project or not 0 <= index < len(self.project["stems"]):
            self.wave_status.set("Open a project to view a stem")
            return
        stem = dict(self.project["stems"][index])
        self.wave_status.set("Reading waveform…")
        def read():
            try:
                value = waveform_peaks(stem, cancelled=lambda: generation != self._wave_generation)
                self.messages.put(("waveform", generation, value, None))
            except Exception as exc:
                self.messages.put(("waveform", generation, None, str(exc)))
        self._wave_future = self.wave_executor.submit(read)

    def _draw_waveform(self):
        if not hasattr(self, "wave_canvas"):
            return
        for canvas in (self.wave_canvas, getattr(self, "compare_wave", None)):
            if canvas is None: continue
            canvas.delete("all")
            width, height = max(canvas.winfo_width(), 2), max(canvas.winfo_height(), 2)
            left, right = 12, max(13, width - 12)
            middle = (height - 16) / 2
            canvas.create_line(left, middle, right, middle, fill="#425264")
            if not self._wave_data:
                canvas.create_text(width / 2, middle, text="Waveform appears after you select a stem", fill=MUTED, font=("Segoe UI", 9))
                continue
            data = self._wave_data
            if canvas is getattr(self, "compare_wave", None) and self.report and self.report.get("edit", {}).get("stem_id") != data["stem_id"]:
                canvas.create_text(width / 2, middle, text="Select the edited stem in Studio to see its waveform", fill=MUTED, font=("Segoe UI", 9))
                continue
            frames, rate = data["frames"], data["sample_rate"]
            def x(frame): return left + (right - left) * max(0, min(frames, frame)) / frames
            if self.project:
                for region in self.project["protected_regions"]:
                    if region["stem_id"] in (None, data["stem_id"]):
                        canvas.create_rectangle(x(region["start_frame"]), 1, x(region["end_frame"]), height - 17,
                                                fill="#4b3435", outline="")
            try:
                if canvas is getattr(self, "compare_wave", None) and self.report:
                    start, end = self.report["edit"]["start_frame"], self.report["edit"]["end_frame"]
                else:
                    start, end = seconds_to_frame(self.edit_start.get(), rate), seconds_to_frame(self.edit_end.get(), rate)
                if start < end:
                    canvas.create_rectangle(x(start), 1, x(end), height - 17, fill="#214a46", outline="")
            except (ValueError, KeyError, TypeError):
                pass
            # Redraw protection over the selection so protected regions remain visible.
            if self.project:
                for region in self.project["protected_regions"]:
                    if region["stem_id"] in (None, data["stem_id"]):
                        canvas.create_rectangle(x(region["start_frame"]), 1, x(region["end_frame"]), height - 17,
                                                outline="#d39282", width=1)
            peaks = data["peaks"]
            scale = max((max(abs(a), abs(b)) for a, b in peaks), default=1.0) or 1.0
            amplitude = max(1, (height - 22) / 2 - 3)
            for i, (low, high) in enumerate(peaks):
                xpos = left + (right - left) * (i + 0.5) / len(peaks)
                canvas.create_line(xpos, middle - high / scale * amplitude, xpos, middle - low / scale * amplitude,
                                   fill="#8fd8c6")
            for fraction in (0, 0.25, 0.5, 0.75, 1):
                label = self._clock(frames * fraction / rate)
                canvas.create_text(left + (right - left) * fraction, height - 8, text=label,
                                   fill=MUTED, font=("Segoe UI", 7), anchor="center")
            canvas.create_line(left, 0, left, height - 17, fill="#f0c98d", width=2, tags="playhead")
        if self.player:
            frame, _ = self.player.buffer.position()
            self._update_playhead(frame, self.player.buffer.frames)

    def _update_playhead(self, frame, total):
        if not total: return
        for canvas in (self.wave_canvas, self.compare_wave):
            width, height = max(canvas.winfo_width(), 2), max(canvas.winfo_height(), 2)
            x = 12 + max(1, width - 24) * min(frame, total) / total
            canvas.coords("playhead", x, 0, x, height - 17)

    def _frame_at(self, canvas, xpos):
        if not self._wave_data: return None
        width = max(canvas.winfo_width() - 24, 1)
        return max(0, min(self._wave_data["frames"], round((xpos - 12) * self._wave_data["frames"] / width)))

    def _wave_start(self, event):
        self._wave_drag = self._frame_at(self.wave_canvas, event.x)

    def _wave_move(self, event):
        if self._wave_drag is None or not self._wave_data: return
        other = self._frame_at(self.wave_canvas, event.x)
        start, end = sorted((self._wave_drag, other))
        if start == end: return
        rate = Decimal(self._wave_data["sample_rate"])
        self.edit_start.set(str(Decimal(start) / rate))
        self.edit_end.set(str(Decimal(end) / rate))

    def _wave_end(self, event):
        self._wave_move(event)
        self._wave_drag = None

    def _wave_seek(self, event):
        if (self.player and self._wave_data and self.report and
                self.report.get("edit", {}).get("stem_id") == self._wave_data["stem_id"] and
                self.player.buffer.frames == self._wave_data["frames"]):
            frame = self._frame_at(self.compare_wave, event.x)
            self.player.buffer.seek(frame)
            self.position.set(frame)
            self._update_playhead(frame, self.player.buffer.frames)

    def _event(self, event):
        kind, data = event["kind"], event["data"]
        if kind in ("system", "provider_item"):
            return
        self._trace(kind.replace("_", " ").upper(), data)
        result = None
        if (kind == "automatic_verification_result" and self._render_generation is not None and
                self._render_generation == self._selection_version):
            result = data["data"]
        if result:
            report = result.get("data") if result.get("ok") else result.get("report")
            if isinstance(report, dict) and "checks" in report:
                self._show_report(report, result.get("ok", False))
            elif not result.get("ok"):
                self._pause(); self.player = None; self.report = None
                self.verify_status.set("UNVERIFIED  ·  " + result["error"]["message"])

    def _choose_parent(self):
        path = filedialog.askdirectory(title="Choose where to create the project", parent=self)
        if path: self.parent_var.set(path)

    def _choose_stems(self):
        paths = filedialog.askopenfilenames(title="Select aligned WAV stems", filetypes=[("WAV audio", "*.wav")], parent=self)
        if not paths: return
        self._set_stems(paths)

    def _set_stems(self, paths):
        try:
            infos = [_inspect_wav(Path(path)) for path in paths]
            if len({(i["sample_rate"], i["frame_count"]) for i in infos}) != 1:
                raise ValueError("All stems must have the same sample rate and frame count.")
        except Exception as exc:
            messagebox.showerror("Stems", str(exc), parent=self); return False
        self.stems = list(paths); self.regions = []; self.region_list.delete(0, "end")
        labels = ["All stems"] + [f"{i + 1}. {Path(path).name}" for i, path in enumerate(paths)]
        self.region_combo.configure(values=labels); self.region_scope.set("All stems")
        info = infos[0]
        self.stem_summary.set(f"{len(paths)} stem(s)  ·  {info['sample_rate']:,} Hz  ·  {info['frame_count'] / info['sample_rate']:.2f} seconds\n" + ", ".join(Path(path).name for path in paths))
        return True

    def _copy_protection(self):
        if not self.project or not self.project_dir:
            messagebox.showerror("Project", "Open a project first.", parent=self); return
        if not self._set_stems([stem["source_path"] for stem in self.project["stems"]]): return
        ids = [stem["id"] for stem in self.project["stems"]]
        labels = self.region_combo.cget("values")
        for region in self.project["protected_regions"]:
            index = None if region["stem_id"] is None else ids.index(region["stem_id"])
            self.regions.append({"stem_index": index, "start_frame": region["start_frame"], "end_frame": region["end_frame"]})
            scope = "All stems" if index is None else labels[index + 1]
            self.region_list.insert("end", f"{scope}   ·   frames {region['start_frame']}–{region['end_frame']} (end excluded)")
        self.parent_var.set(str(self.project_dir.parent))
        self.name_var.set(self.project_dir.name + " - new protection")
        self.aligned.set(False); self.no_protection.set(False)
        self.status.set("Adjust the protection, then create a new project. The existing project stays unchanged.")

    def _add_region(self):
        try:
            if not self.stems: raise ValueError("Select stems first.")
            info = _inspect_wav(Path(self.stems[0]))
            start = seconds_to_frame(self.region_start.get(), info["sample_rate"])
            end = seconds_to_frame(self.region_end.get(), info["sample_rate"])
            if not 0 <= start < end <= info["frame_count"]:
                raise ValueError("Choose a protected range inside the project.")
            selected = self.region_combo.current()
            if selected < 0: raise ValueError("Select a stem or all stems.")
            self.regions.append({"stem_index": None if selected == 0 else selected - 1, "start_frame": start, "end_frame": end})
            self.region_list.insert("end", f"{self.region_scope.get()}   ·   frames {start}–{end} (end excluded)")
            self.no_protection.set(False)
        except Exception as exc:
            messagebox.showerror("Protected region", str(exc), parent=self)

    def _remove_region(self):
        selection = self.region_list.curselection()
        if selection:
            index = selection[0]; self.region_list.delete(index); self.regions.pop(index)

    def _create_project(self):
        name, parent = self.name_var.get().strip(), self.parent_var.get()
        if not name or Path(name).name != name or name in (".", "..") or not parent:
            messagebox.showerror("Project", "Choose a location and a simple project name.", parent=self); return
        paths, regions = list(self.stems), list(self.regions)
        aligned, no_protection = self.aligned.get(), self.no_protection.get()
        destination = Path(parent) / name
        def create():
            project = create_project(destination, paths, alignment_confirmed=aligned,
                                     no_protected_regions=no_protection, protected_regions=regions)
            return destination, project
        self._work("Importing and checking the original stems…", create, self._project_ready)

    def _open_project(self):
        path = filedialog.askdirectory(title="Choose a Mix Revision project folder", parent=self)
        if not path: return
        def load():
            tools = ProjectTools(path)
            project, _ = tools._project()
            return Path(path), project
        self._work("Opening project…", load, self._project_ready)

    def _project_ready(self, result):
        self._selection_version += 1
        self._render_generation = None
        self._pause(); self.player = None; self.report = None
        self.project_dir, self.project = result
        self.project_status.set(self.project_dir.name)
        labels = [f"{i + 1}. {Path(stem['source_path']).name}" for i, stem in enumerate(self.project["stems"])]
        self.edit_stem_combo.configure(values=labels)
        if labels: self.edit_stem_combo.current(0)
        regions = self.project["protected_regions"]
        names = {stem["id"]: Path(stem["source_path"]).name for stem in self.project["stems"]}
        descriptions = [f"{names.get(region['stem_id'], 'All stems')}: frames {region['start_frame']}–{region['end_frame']}"
                        for region in regions[:4]]
        if len(regions) > 4: descriptions.append(f"and {len(regions) - 4} more")
        protection = "; ".join(descriptions) if descriptions else "None"
        self.loaded_summary.set(f"Open: {self.project_dir.name}  ·  {len(labels)} stem(s)\nProtected: {protection}\n"
                                "To change protection, create a new project from the original stems.")
        self.connection_label.set("Not connected"); self.verify_status.set("UNVERIFIED  ·  Select a render and run verification")
        self.api_key.set("")
        self.trace.configure(state="normal"); self.trace.delete("1.0", "end"); self.trace.configure(state="disabled")
        self._set_checks("")
        self.render_ids = []; self.render_var.set(""); self.render_combo.configure(values=[])
        self.conversation.set("New conversation")
        folder = self.project_dir / "conversations"
        sessions = sorted((p.stem for p in folder.glob("*.sqlite3")), reverse=True) if folder.is_dir() else []
        self.conversation_combo.configure(values=["New conversation"] + sessions)
        # Close an old session on its owning worker before accepting new work.
        def close_old():
            if self.session: self.session.close(); self.session = None
        self.executor.submit(close_old)
        self.status.set("Project ready. Connect a model to start a conversation.")
        self.tabs.select(self.edit_page)
        self._request_waveform()
        self._refresh_renders()

    def _connect(self):
        if self.busy:
            messagebox.showinfo("Please wait", "An operation is already running.", parent=self); return
        if not self.project_dir:
            messagebox.showerror("Project", "Create or open a project first.", parent=self); return
        key, model = self.api_key.get(), self.model.get().strip()
        if not key or not model:
            messagebox.showerror("Model", "Enter an API key and model name.", parent=self); return
        if not messagebox.askyesno("Provider data disclosure", "Conversation text, filenames, tool arguments and results will be sent to OpenAI. Audio files stay local. The API key is kept in memory.\n\nDo you consent to these requests?", parent=self):
            return
        self.connection_label.set("Not connected")
        root = self.project_dir
        chosen = self.conversation.get()
        def connect():
            if self.session: self.session.close(); self.session = None
            adapter = OpenAIResponsesAdapter(api_key=key, model=model)
            self.session = Session(root, adapter, session_id=None if chosen == "New conversation" else chosen,
                                   event_observer=lambda event: self.messages.put(("event", event)))
            self.session.grant_provider_consent()
            return self.session.session_id, self.session.events()
        def done(result):
            sid, events = result
            self.api_key.set("")
            sessions = list(self.conversation_combo.cget("values"))
            if sid not in sessions: sessions.append(sid)
            self.conversation_combo.configure(values=sessions)
            self.conversation.set(sid)
            self.connection_label.set(f"Connected to {model}  ·  conversation {sid[:8]}")
            self.trace.configure(state="normal"); self.trace.delete("1.0", "end"); self.trace.configure(state="disabled")
            for event in events: self._event(event)
            self.status.set("Connected. Review an edit or ask a question.")
        self._work("Opening conversation…", connect, done)

    def _disconnect(self):
        if self.busy:
            messagebox.showinfo("Please wait", "An operation is already running.", parent=self); return
        self.connection_label.set("Not connected")
        def disconnect():
            if self.session:
                self.session.revoke_provider_consent(); self.session.close(); self.session = None
        self._work("Disconnecting…", disconnect, lambda _: self.status.set("Disconnected. Connect again to grant provider consent."))

    def _require_ready(self):
        if not self.project or not self.project_dir:
            raise ValueError("Create or open a project first.")
        if not self.connection_label.get().startswith("Connected"):
            raise ValueError("Connect a model first.")

    def _review_render(self):
        try:
            if self.busy: raise ValueError("Wait for the current operation to finish.")
            self._require_ready()
            current, project_hash = ProjectTools(self.project_dir)._project()
            if current != self.project:
                raise ValueError("The project changed. Reopen it before reviewing this edit.")
            index = self.edit_stem_combo.current()
            if index < 0: raise ValueError("Select a stem.")
            stem_id = self.project["stems"][index]["id"]
            is_eq = self.edit_mode.get() == "Tone / EQ"
            if is_eq:
                args = resolved_eq_edit(self.project, stem_id, self.edit_start.get(), self.edit_end.get(),
                                        self.edit_gain.get(), self.eq_frequency.get())
            else:
                args = resolved_edit(self.project, stem_id, self.edit_start.get(), self.edit_end.get(), self.edit_gain.get())
            tool_name = "render_eq_preview" if is_eq else "render_gain_preview"
            prompt = self.prompt.get("1.0", "end").strip()
            if not prompt: raise ValueError("Describe the requested revision.")
            effect = f"Tone / EQ at {args['frequency_hz']:g} Hz, Q 1" if is_eq else "Volume"
            detail = (f"Edit: {effect}\nStem: {self.edit_stem.get()}\nFrom: {self.edit_start.get()} s → frame {args['start_frame']}\n"
                      f"To: {self.edit_end.get()} s → frame {args['end_frame']} (end excluded)\nGain: {args['gain_db']} dB\n\n"
                      "This range does not overlap a protected region. Render and verify this exact edit?")
            if not messagebox.askyesno("Confirm exact edit", detail, parent=self): return
        except Exception as exc:
            messagebox.showerror("Revision", str(exc), parent=self); return
        self._pause(); self.player = None; self.report = None
        self.verify_status.set("UNVERIFIED  ·  Waiting for the new render")
        self._set_checks("")
        self._render_generation = self._selection_version
        def run():
            self.session.user_message(prompt + "\nThe application resolved the requested edit to these exact parameters: " + json.dumps(args) + f". Use {tool_name} with exactly these parameters after confirmation.")
            self.session.confirm_edit(args, expected_project_sha256=project_hash)
            return self.session.run()
        self._work("Requesting the edit and verifying the preview…", run, self._run_done,
                   failed=lambda: setattr(self, "_render_generation", None))

    def _ask(self):
        try:
            if self.busy: raise ValueError("Wait for the current operation to finish.")
            self._require_ready()
            prompt = self.prompt.get("1.0", "end").strip()
            if not prompt: raise ValueError("Enter a message first.")
        except Exception as exc:
            messagebox.showerror("Conversation", str(exc), parent=self); return
        self._render_generation = None
        def run():
            self.session.user_message(prompt)
            return self.session.run()
        self._work("Asking the model…", run, self._run_done)

    def _run_done(self, result):
        self._render_generation = None
        if not result.get("ok"):
            self.status.set(result["error"]["message"] + " " + result["error"]["remedy"])
        else:
            self.status.set("Model response complete. Review the trace and verification checks.")
        self._refresh_renders()

    def _refresh_renders(self):
        if not self.project_dir: return
        previous_status = self.status.get()
        def inspect():
            tools = ProjectTools(self.project_dir)
            return tools._renders()
        def done(renders):
            self.render_ids = [item["render_id"] for item in renders]
            self.render_combo.configure(values=self.render_ids)
            if self.report and self.report.get("render_id") in self.render_ids:
                self.render_var.set(self.report["render_id"])
            elif self.render_ids and self.render_var.get() not in self.render_ids:
                self.render_var.set(self.render_ids[-1])
            self.status.set(previous_status)
        self._work("Refreshing renders…", inspect, done)

    def _render_selected(self, _event=None):
        self._selection_version += 1
        self._pause(); self.player = None; self.report = None
        self.verify_status.set("UNVERIFIED  ·  Verify this render before comparison")
        self._set_checks("")

    def _verify_selected(self):
        if self.busy:
            messagebox.showinfo("Please wait", "An operation is already running.", parent=self); return
        try:
            if not self.project or not self.project_dir:
                raise ValueError("Create or open a project first.")
            render_id = self.render_var.get()
            if render_id not in self.render_ids: raise ValueError("Select a render first.")
        except Exception as exc:
            messagebox.showerror("Verification", str(exc), parent=self); return
        root, version = self.project_dir, self._selection_version
        connected = self.connection_label.get().startswith("Connected")
        self._pause(); self.player = None; self.report = None
        self.verify_status.set("UNVERIFIED  ·  Checking…")
        def verify():
            if connected:
                return self.session.verify_from_ui(render_id)
            local = Session(root, _LocalVerificationAdapter(), local_only=True,
                            event_observer=lambda event: self.messages.put(("event", event)))
            try:
                return local.verify_from_ui(render_id)
            finally:
                local.close()
        def current():
            return self.project_dir == root and self._selection_version == version and self.render_var.get() == render_id
        def done(result):
            if not current():
                self.status.set("Verification finished for the previous selection. Select it to check again.")
                return
            report = result.get("data") if result.get("ok") else result.get("report")
            if isinstance(report, dict) and "checks" in report:
                self._show_report(report, result.get("ok", False))
            self._verification_done(result)
        def failed():
            if current(): self.verify_status.set("UNVERIFIED  ·  Verification could not complete")
        self._work("Checking preview constraints…", verify, done, failed=failed)

    def _verification_done(self, result):
        if not result.get("ok"):
            self.status.set(result["error"]["message"])
            if not result.get("report"): self.verify_status.set("UNVERIFIED  ·  " + result["error"]["message"])
        else:
            self.status.set("Verification complete. Load the comparison to recheck its bindings.")

    def _show_report(self, report, passed):
        self._pause(); self.player = None
        self.report = report if passed and report.get("status") == "passed" else None
        self.render_var.set(report.get("render_id", ""))
        self.verify_status.set("CHECKS PASSED  ·  Load comparison to check current files" if self.report else "UNVERIFIED  ·  Verification failed")
        lines = []
        for name, check in report.get("checks", {}).items():
            status = check.get("status", "unknown").upper()
            lines.append(f"{status:8}  {name.replace('_', ' ').title()}")
            if check.get("reason"): lines.append("             " + str(check["reason"]))
            if check.get("failed_frame_ranges"): lines.append("             Frames: " + str(check["failed_frame_ranges"]))
            if "max_deviation" in check: lines.append(f"             Maximum difference: {check['max_deviation']:.8g}")
            if name == "peaks":
                lines.append(f"             Before: {check.get('reference_max', 0):.4f}  ·  After: {check.get('preview_max', 0):.4f}")
        self._set_checks("\n".join(lines))
        self._draw_waveform()

    def _set_checks(self, value):
        self.checks.configure(state="normal"); self.checks.delete("1.0", "end"); self.checks.insert("1.0", value); self.checks.configure(state="disabled")

    def _load_comparison(self):
        if self.busy:
            messagebox.showinfo("Please wait", "An operation is already running.", parent=self); return
        if not self.report or self.report.get("render_id") != self.render_var.get():
            messagebox.showerror("Comparison", "Verify the selected render first.", parent=self); return
        root, report, version = self.project_dir, self.report, self._selection_version
        render_id = report["render_id"]
        self._pause(); self.player = None
        self.verify_status.set("UNVERIFIED  ·  Rechecking project and files…")
        def current():
            return (self.project_dir == root and self._selection_version == version and
                    self.render_var.get() == render_id and self.report is report)
        def done(buffer):
            if not current():
                self.status.set("Discarded comparison for the previous selection.")
                return
            self.player = AudioPlayer(buffer)
            self.choice.set("reference"); self.slider.configure(to=buffer.frames); self.position.set(0)
            self.verify_status.set("VERIFIED COPY LOADED  ·  Before / After share one position")
            self.status.set("Comparison ready. Playback uses the verified copies loaded into memory.")
        def failed():
            if current():
                self.report = None
                self.verify_status.set("UNVERIFIED  ·  Could not load comparison; verify again")
        self._work("Loading and rechecking both mixes…", lambda: load_verified_pair(root, report), done, failed=failed)

    def _play(self):
        if not self.player:
            messagebox.showerror("Playback", "Load a verified comparison first.", parent=self); return
        try:
            self.player.play(); self.status.set("Playing " + ("Before" if self.choice.get() == "reference" else "After"))
        except Exception as exc:
            messagebox.showerror("Playback", str(exc), parent=self)

    def _pause(self):
        if self.player:
            try: self.player.pause()
            except Exception as exc: self.status.set(f"Playback stopped: {exc}")

    def _switch(self):
        if self.player: self.player.buffer.select(self.choice.get())

    def _seek(self, _event=None):
        if self.player: self.player.buffer.seek(min(self.player.buffer.frames, max(0, round(self.position.get()))))
        self._seeking = False

    def _export_preview(self):
        if not self.report or self.report.get("render_id") != self.render_var.get():
            messagebox.showerror("Export", "Verify the selected render first.", parent=self); return
        destination = filedialog.asksaveasfilename(title="Export verified preview", defaultextension=".wav",
                                                   filetypes=[("WAV audio", "*.wav")], parent=self)
        if not destination: return
        root, report = self.project_dir, self.report
        self._work("Rechecking and exporting the preview…",
                   lambda: export_verified_preview(root, report, destination),
                   lambda _: self.status.set("Verified preview exported."))

    def _close(self):
        self.after_cancel(self._poll_id)
        self._wave_generation += 1
        self.wave_executor.shutdown(wait=False, cancel_futures=True)
        self._pause()
        def close_session():
            if self.session: self.session.close(); self.session = None
        self.executor.submit(close_session)
        self.executor.shutdown(wait=False)
        self.destroy()


def main():
    MixRevisionApp().mainloop()


if __name__ == "__main__":
    main()
