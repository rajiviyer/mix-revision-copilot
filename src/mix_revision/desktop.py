"""Standalone Tk desktop for the first mix-revision workflow."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import queue
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .desktop_logic import resolved_edit
from .llm import OpenAIResponsesAdapter, ProviderError
from .log_export import export_conversation_log
from .orchestration import Session
from .playback import AudioPlayer, export_verified_preview, load_verified_pair
from .project import _inspect_wav, create_project
from .tools import ProjectTools, seconds_to_frame


BG = "#10151e"
PANEL = "#192331"
FIELD = "#263344"
TEXT = "#edf3f8"
MUTED = "#aabacc"
ACCENT = "#7cdec4"
SURFACE = "#111c28"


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
        screen_width, screen_height = self.winfo_screenwidth(), self.winfo_screenheight()
        width = max(600, min(1440, screen_width - 80))
        height = max(500, min(900, screen_height - 100))
        self.geometry(f"{width}x{height}")
        self.minsize(min(1100, width), min(700, height))
        self.configure(bg=BG)
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mix-worker")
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
        self._pending_tool_calls = {}
        self._activity_fraction = 0.62
        self._scroll_pages = {}
        self._compact_layout = False
        self._workspace_divider_initialized = False
        self._build_style()
        self._build_ui()
        self.bind("<Configure>", self._adapt_window, add="+")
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
        style.configure("TButton", padding=(12, 8), background=FIELD, foreground=TEXT, borderwidth=0,
                        relief="flat", focusthickness=1, focuscolor=ACCENT)
        style.map("TButton", background=[("active", "#35485d"), ("disabled", "#1b2630")])
        style.configure("Accent.TButton", padding=(14, 9), background=ACCENT, foreground="#10251f", borderwidth=0,
                        relief="flat", font=("Segoe UI", 10, "bold"))
        style.map("Accent.TButton", background=[("active", "#9aeccf"), ("disabled", "#435e58")])
        style.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(0, 0, 0, 8))
        style.configure("TNotebook.Tab", background=PANEL, foreground=MUTED, padding=(18, 10), borderwidth=0,
                        lightcolor=PANEL, darkcolor=PANEL, bordercolor=PANEL, focuscolor=PANEL)
        style.map("TNotebook.Tab", background=[("selected", FIELD), ("active", "#2d3b4c")],
                  foreground=[("selected", TEXT), ("active", TEXT)])
        style.configure("TCheckbutton", background=BG, foreground=TEXT)
        style.map("TCheckbutton", background=[("active", BG)])
        style.configure("TEntry", fieldbackground=FIELD, foreground=TEXT, insertcolor=TEXT,
                        bordercolor=FIELD, lightcolor=FIELD, darkcolor=FIELD, padding=5)
        style.map("TEntry", fieldbackground=[("readonly", FIELD)], foreground=[("readonly", TEXT)])
        style.configure("TCombobox", fieldbackground=FIELD, foreground=TEXT, arrowcolor=ACCENT,
                        bordercolor=FIELD, lightcolor=FIELD, darkcolor=FIELD, padding=5)
        style.map("TCombobox", fieldbackground=[("readonly", FIELD)], foreground=[("readonly", TEXT)],
                  selectbackground=[("readonly", FIELD)], selectforeground=[("readonly", TEXT)])
        style.configure("TRadiobutton", background=BG, foreground=TEXT)
        style.map("TRadiobutton", background=[("active", BG)])
        self.option_add("*TCombobox*Listbox.background", FIELD)
        self.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.option_add("*TCombobox*Listbox.selectBackground", "#3b5968")
        self.option_add("*TCombobox*Listbox.selectForeground", TEXT)

    def _build_ui(self):
        header = ttk.Frame(self, padding=(24, 16, 24, 12))
        header.pack(fill="x")
        brand = ttk.Frame(header); brand.pack(side="left")
        ttk.Label(brand, text="◈  MIX REVISION", style="Brand.TLabel").pack(anchor="w")
        ttk.Label(brand, text="COPILOT  /  YOUR MIX WORKSPACE", style="Muted.TLabel", font=("Segoe UI", 8)).pack(anchor="w")
        self.project_status = tk.StringVar(value="No project open")
        ttk.Label(header, textvariable=self.project_status, style="Muted.TLabel").pack(side="right")

        body = ttk.Panedwindow(self, orient="horizontal")
        self.workspace_split = body
        body.bind("<Map>", self._initialize_workspace_divider, add="+")
        body.pack(fill="both", expand=True, padx=20, pady=(0, 16))
        left = ttk.Frame(body)
        right = ttk.Frame(body, style="Card.TFrame", padding=16)
        self._copilot_panel = right
        body.add(left, weight=3)
        body.add(right, weight=2)
        self.tabs = ttk.Notebook(left)
        self.tabs.pack(fill="both", expand=True, padx=(0, 12))
        self.setup_page = ttk.Frame(self.tabs)
        self.edit_page = ttk.Frame(self.tabs)
        self.compare_page = ttk.Frame(self.tabs)
        self.setup_tab = self._scrolling_page(self.setup_page)
        self.edit_tab = self._scrolling_page(self.edit_page)
        self.compare_tab = self._scrolling_page(self.compare_page)
        self.tabs.add(self.setup_page, text="01  Project")
        self.tabs.add(self.edit_page, text="02  Revision")
        self.tabs.add(self.compare_page, text="03  Compare")
        self._build_setup()
        self._build_edit()
        self._build_compare()
        self.bind_all("<MouseWheel>", self._scroll_workflow, add="+")
        self.bind_all("<Button-4>", self._scroll_workflow, add="+")
        self.bind_all("<Button-5>", self._scroll_workflow, add="+")

        header_row = ttk.Frame(right, style="Card.TFrame"); header_row.pack(fill="x")
        self._copilot_header = header_row
        ttk.Label(header_row, text="COPILOT", style="Card.TLabel", font=("Segoe UI", 11, "bold")).pack(side="left")
        export_button = ttk.Menubutton(header_row, text="Export log ▾")
        export_menu = tk.Menu(export_button, tearoff=False)
        export_menu.add_command(label="Selected conversation…", command=self._export_log)
        export_menu.add_command(label="Offline verification…", command=lambda: self._export_log("local-verifications"))
        export_button.configure(menu=export_menu); export_button.pack(side="right")
        self._copilot_hint = ttk.Label(right, text="Describe your revision and review the suggestion", style="CardMuted.TLabel")
        self._copilot_hint.pack(anchor="w", pady=(3, 10))
        self.conversation_split = tk.PanedWindow(right, orient="vertical", bg=PANEL, borderwidth=0,
                                                 sashwidth=9, sashrelief="flat", showhandle=True,
                                                 handlesize=8, handlepad=4)
        self.conversation_split.bind("<Configure>", self._activity_split_resized, add="+")
        chat_frame = ttk.Frame(self.conversation_split, style="Card.TFrame")
        self.conversation_split.add(chat_frame, minsize=50, stretch="always")
        self.chat = tk.Text(chat_frame, bg=SURFACE, fg=TEXT, relief="flat", wrap="word", padx=16, pady=14,
                            font=("Segoe UI", 10), state="disabled")
        self.chat.tag_configure("you", foreground=ACCENT, font=("Segoe UI", 9, "bold"))
        self.chat.tag_configure("copilot", foreground="#b9caff", font=("Segoe UI", 9, "bold"))
        self.chat.tag_configure("activity", foreground=MUTED, font=("Segoe UI", 9))
        chat_scroll = ttk.Scrollbar(chat_frame, command=self.chat.yview)
        self.chat.configure(yscrollcommand=chat_scroll.set)
        self.chat.pack(side="left", fill="both", expand=True); chat_scroll.pack(side="right", fill="y")
        # Reserve the composer first so the resizable split takes only the remaining space.
        composer = ttk.Frame(right, style="Card.TFrame")
        composer.pack(side="bottom", fill="x")
        ttk.Label(composer, text="YOUR MESSAGE  ·  Ctrl+Enter to send", style="CardMuted.TLabel", font=("Segoe UI", 8, "bold")).pack(anchor="w", pady=(10, 4))
        self.prompt = tk.Text(composer, height=3, bg=FIELD, fg=TEXT, insertbackground=TEXT, relief="flat",
                              wrap="word", padx=8, pady=8, font=("Segoe UI", 10))
        self.prompt.pack(fill="x")
        self.prompt.insert("1.0", "Make the vocal quieter in the selected section.")
        self.prompt.bind("<Control-Return>", lambda event: (self._ask(), "break")[1])
        controls = ttk.Frame(composer, style="Card.TFrame"); controls.pack(fill="x", pady=(7, 6))
        self.send_button = ttk.Button(controls, text="Send request / answer", style="Accent.TButton", command=self._ask)
        self.send_button.pack(side="left")
        self.activity_button = ttk.Button(controls, text="Show agent activity ▾", command=self._toggle_activity)
        self.activity_button.pack(side="right")
        right.bind("<Configure>", self._adapt_copilot_width, add="+")
        self.activity_frame = ttk.Frame(self.conversation_split, style="Card.TFrame")
        activity_header = ttk.Frame(self.activity_frame, style="Card.TFrame"); activity_header.pack(fill="x", pady=(2, 5))
        ttk.Label(activity_header, text="AGENT ACTIVITY", style="Card.TLabel", font=("Segoe UI", 9, "bold")).pack(side="left")
        ttk.Label(activity_header, text="Drag divider to resize", style="CardMuted.TLabel", font=("Segoe UI", 8)).pack(side="right")
        activity_text = ttk.Frame(self.activity_frame, style="Card.TFrame"); activity_text.pack(fill="both", expand=True)
        self.trace = tk.Text(activity_text, height=10, bg=SURFACE, fg=TEXT, insertbackground=TEXT, relief="flat",
                             wrap="word", padx=10, pady=8, font=("Consolas", 9), state="disabled")
        scroll = ttk.Scrollbar(activity_text, command=self.trace.yview)
        self.trace.configure(yscrollcommand=scroll.set)
        self.trace.pack(side="left", fill="both", expand=True); scroll.pack(side="right", fill="y")
        self.conversation_split.pack(side="top", fill="both", expand=True)
        self._activity_visible = False
        self.status = tk.StringVar(value="Create or open a project to begin.")
        ttk.Label(self, textvariable=self.status, style="Muted.TLabel", padding=(24, 0, 24, 12)).pack(fill="x")

    def _scrolling_page(self, page):
        canvas = tk.Canvas(page, bg=BG, highlightthickness=0, borderwidth=0)
        scroll = ttk.Scrollbar(page, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        content = ttk.Frame(canvas, padding=(16, 12, 16, 18))
        self._scroll_pages[content] = canvas
        window = canvas.create_window(0, 0, anchor="nw", window=content)
        content.bind("<Configure>", lambda event: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))
        return content

    def _initialize_workspace_divider(self, event):
        if event.widget is self.workspace_split and not self._workspace_divider_initialized:
            self.after_idle(self._place_workspace_divider)

    def _place_workspace_divider(self):
        if not self._workspace_divider_initialized and self.workspace_split.winfo_width() > 100:
            self.workspace_split.sashpos(0, round(self.workspace_split.winfo_width() * 0.52))
            self._workspace_divider_initialized = True

    def _adapt_window(self, event):
        if event.widget is not self:
            return
        compact = event.height < 620
        if compact == self._compact_layout:
            return
        self._compact_layout = compact
        self.prompt.configure(height=2 if compact else 3, pady=5 if compact else 8)
        if compact:
            self._copilot_hint.pack_forget()
        else:
            self._copilot_hint.pack(anchor="w", pady=(3, 10), after=self._copilot_header)
        if self._activity_visible:
            self.after_idle(self._place_activity_divider)

    def _adapt_copilot_width(self, event):
        self.send_button.configure(text="Send" if event.width < 400 else "Send request / answer")
        self._update_activity_button(event.width)

    def _update_activity_button(self, width):
        action = "Hide" if self._activity_visible else "Show"
        arrow = "▴" if self._activity_visible else "▾"
        label = "activity" if width < 400 else "agent activity"
        self.activity_button.configure(text=f"{action} {label} {arrow}")

    def _wrapping_confirmation(self, parent, text, variable, **pack_options):
        check = tk.Checkbutton(parent, text=text, variable=variable, bg=BG, fg=TEXT,
                               activebackground=BG, activeforeground=TEXT, selectcolor=FIELD,
                               highlightthickness=0, font=("Segoe UI", 10), anchor="w", justify="left")
        check.pack(fill="x", **pack_options)
        check.bind("<Configure>", lambda event: check.configure(wraplength=max(40, event.width - 38)))
        return check

    @staticmethod
    def _wrap_label(label):
        label.bind("<Configure>", lambda event: label.configure(wraplength=max(40, event.width - 2)), add="+")

    def _scroll_workflow(self, event):
        # Let text, lists and interactive controls keep their own wheel behavior.
        if isinstance(event.widget, (tk.Text, tk.Listbox, ttk.Combobox, ttk.Scale, ttk.Scrollbar)):
            return
        widget = event.widget
        while widget is not None:
            if widget in self._scroll_pages:
                if getattr(event, "num", None) in (4, 5):
                    steps = -1 if event.num == 4 else 1
                else:
                    delta = getattr(event, "delta", 0)
                    if not delta: return
                    steps = -max(1, abs(delta) // 120) if delta > 0 else max(1, abs(delta) // 120)
                self._scroll_pages[widget].yview_scroll(steps, "units")
                return "break"
            widget = getattr(widget, "master", None)

    def _build_setup(self):
        frame = self.setup_tab
        ttk.Label(frame, text="Set up your project", style="Heading.TLabel").pack(anchor="w")
        note = ttk.Label(frame, text="Original WAV files remain in place. All stems must start at the same frame.", style="Muted.TLabel")
        note.pack(fill="x", pady=(4, 14)); self._wrap_label(note)
        self.open_project_button = ttk.Button(frame, text="Open existing project", command=self._open_project)
        self.open_project_button.pack(anchor="w")
        self.choose_stems_button = ttk.Button(frame, text="Select stems…", command=self._choose_stems)
        self.choose_stems_button.pack(anchor="w", pady=(6, 0))
        self.stem_summary = tk.StringVar(value="No stems selected")
        summary = ttk.Label(frame, textvariable=self.stem_summary, style="Muted.TLabel")
        summary.pack(fill="x", pady=(12, 8)); self._wrap_label(summary)

        self.project_location_button = ttk.Button(frame, text="Project location…", command=self._choose_parent)
        self.project_location_button.pack(anchor="w", pady=(4, 2))
        self.parent_var = tk.StringVar(); self.parent_entry = ttk.Entry(frame, textvariable=self.parent_var, state="readonly", width=10)
        self.parent_entry.pack(fill="x")
        ttk.Label(frame, text="Project name").pack(anchor="w", pady=(8, 2))
        self.name_var = tk.StringVar(value="My mix revision")
        self.name_entry = ttk.Entry(frame, textvariable=self.name_var, width=10); self.name_entry.pack(fill="x")
        self.aligned = tk.BooleanVar()
        self.alignment_check = self._wrapping_confirmation(frame, "I confirm every stem begins at the same timeline frame zero",
                                                            self.aligned, pady=(10, 8))

        ttk.Separator(frame).pack(fill="x", pady=8)
        ttk.Label(frame, text="Protected regions", font=("Segoe UI", 12, "bold")).pack(anchor="w")
        note = ttk.Label(frame, text="Define regions before creating the project. Edits cannot overlap them.", style="Muted.TLabel")
        note.pack(fill="x", pady=(2, 8)); self._wrap_label(note)
        protect = ttk.Frame(frame); protect.pack(fill="x")
        self.region_scope = tk.StringVar(value="All stems")
        self.region_combo = ttk.Combobox(protect, textvariable=self.region_scope, state="readonly", values=["All stems"])
        self.region_combo.pack(fill="x", pady=(0, 6))
        protect_times = ttk.Frame(protect); protect_times.pack(fill="x")
        ttk.Label(protect_times, text="From seconds").grid(row=0, column=0, sticky="w", pady=3)
        self.region_start = tk.StringVar(value="0")
        self.region_start_entry = ttk.Entry(protect_times, textvariable=self.region_start, width=6)
        self.region_start_entry.grid(row=0, column=1, sticky="ew", padx=(8, 0), pady=3)
        ttk.Label(protect_times, text="To seconds").grid(row=1, column=0, sticky="w", pady=3)
        self.region_end = tk.StringVar(value="1")
        self.region_end_entry = ttk.Entry(protect_times, textvariable=self.region_end, width=6)
        self.region_end_entry.grid(row=1, column=1, sticky="ew", padx=(8, 0), pady=3)
        protect_times.columnconfigure(1, weight=1)
        self.add_region_button = ttk.Button(protect, text="Add region", command=self._add_region)
        self.add_region_button.pack(anchor="w", pady=(6, 0))
        self.region_list = tk.Listbox(frame, height=4, bg=FIELD, fg=TEXT, selectbackground="#436854", relief="flat", font=("Segoe UI", 10))
        self.region_list.pack(fill="x", pady=8)
        row = ttk.Frame(frame); row.pack(fill="x")
        ttk.Button(row, text="Remove selected", command=self._remove_region).pack(side="left")
        self.no_protection = tk.BooleanVar()
        self.no_protection_check = self._wrapping_confirmation(frame, "I confirm there are no protected regions",
                                                                self.no_protection, pady=(6, 0))
        self.create_project_button = ttk.Button(frame, text="Create project", style="Accent.TButton", command=self._create_project)
        self.create_project_button.pack(anchor="w", pady=18)
        ttk.Button(frame, text="Change protection…", command=self._copy_protection).pack(anchor="w", pady=(0, 8))
        self.loaded_summary = tk.StringVar(value="")
        summary = ttk.Label(frame, textvariable=self.loaded_summary, style="Muted.TLabel")
        summary.pack(fill="x"); self._wrap_label(summary)

    def _build_edit(self):
        frame = self.edit_tab
        ttk.Label(frame, text="Describe the revision", style="Heading.TLabel").pack(anchor="w")
        note = ttk.Label(frame, text="Send a request, answer any questions, then review the proposed settings.", style="Muted.TLabel")
        note.pack(fill="x", pady=(4, 14)); self._wrap_label(note)
        creds = ttk.Frame(frame, style="Card.TFrame", padding=12); creds.pack(fill="x", pady=(0, 16))
        ttk.Label(creds, text="MODEL CONNECTION", style="Card.TLabel", font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(0, 8))
        ttk.Label(creds, text="OpenAI API key", style="Card.TLabel").pack(anchor="w")
        self.api_key = tk.StringVar(); self.api_key_entry = ttk.Entry(creds, textvariable=self.api_key, show="•", width=10)
        self.api_key_entry.pack(fill="x", pady=(3, 8))
        ttk.Label(creds, text="Model", style="Card.TLabel").pack(anchor="w")
        self.model = tk.StringVar(value="gpt-4.1-mini"); self.model_entry = ttk.Entry(creds, textvariable=self.model, width=10)
        self.model_entry.pack(fill="x", pady=(3, 8))
        ttk.Label(creds, text="Conversation", style="Card.TLabel").pack(anchor="w")
        self.conversation = tk.StringVar(value="New conversation")
        self.conversation_combo = ttk.Combobox(creds, textvariable=self.conversation, state="readonly", width=10, values=["New conversation"])
        self.conversation_combo.pack(fill="x", pady=(3, 8))
        self.connect_button = ttk.Button(creds, text="Connect", command=self._connect)
        self.connect_button.pack(anchor="w")
        self.connection_label = tk.StringVar(value="Not connected")
        connection = ttk.Label(creds, textvariable=self.connection_label, style="CardMuted.TLabel")
        connection.pack(fill="x", pady=(8, 0)); self._wrap_label(connection)
        ttk.Button(creds, text="Disconnect", command=self._disconnect).pack(anchor="w", pady=(5, 0))

        ttk.Label(frame, text="EDIT SETTINGS", style="Muted.TLabel", font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(2, 8))
        form = ttk.Frame(frame); form.pack(fill="x")
        ttk.Label(form, text="Stem").grid(row=0, column=0, sticky="w", pady=6)
        self.edit_stem = tk.StringVar()
        self.edit_stem_combo = ttk.Combobox(form, textvariable=self.edit_stem, state="readonly", width=10)
        self.edit_stem_combo.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        ttk.Label(form, text="From seconds").grid(row=2, column=0, sticky="w", pady=6)
        self.edit_start = tk.StringVar(value="0"); self.edit_start_entry = ttk.Entry(form, textvariable=self.edit_start, width=6)
        self.edit_start_entry.grid(row=2, column=1, sticky="ew", padx=(8, 0), pady=6)
        ttk.Label(form, text="To seconds").grid(row=3, column=0, sticky="w", pady=6)
        self.edit_end = tk.StringVar(value="1"); self.edit_end_entry = ttk.Entry(form, textvariable=self.edit_end, width=6)
        self.edit_end_entry.grid(row=3, column=1, sticky="ew", padx=(8, 0), pady=6)
        ttk.Label(form, text="Gain (dB)").grid(row=4, column=0, sticky="w", pady=6)
        self.edit_gain = tk.StringVar(value="-2"); self.edit_gain_entry = ttk.Entry(form, textvariable=self.edit_gain, width=6)
        self.edit_gain_entry.grid(row=4, column=1, sticky="ew", padx=(8, 0), pady=6)
        form.columnconfigure(1, weight=1)
        row = ttk.Frame(frame); row.pack(fill="x", pady=16)
        self.render_button = ttk.Button(row, text="Review & render", style="Accent.TButton", command=self._review_render)
        self.render_button.pack(side="left")
        note = ttk.Label(frame, text="Review these settings before rendering. Saved chat does not restore old settings. The agent cannot hear your audio.", style="Muted.TLabel")
        note.pack(fill="x"); self._wrap_label(note)

    def _build_compare(self):
        frame = self.compare_tab
        ttk.Label(frame, text="Verify & compare", style="Heading.TLabel").pack(anchor="w")
        note = ttk.Label(frame, text="One transport keeps reference and preview at the same position.", style="Muted.TLabel")
        note.pack(fill="x", pady=(4, 16)); self._wrap_label(note)
        ttk.Label(frame, text="Render").pack(anchor="w")
        self.render_var = tk.StringVar()
        self.render_combo = ttk.Combobox(frame, textvariable=self.render_var, state="readonly", width=10)
        self.render_combo.pack(fill="x", pady=(4, 8))
        self.render_combo.bind("<<ComboboxSelected>>", self._render_selected)
        self.verify_button = ttk.Button(frame, text="Verify selected", command=self._verify_selected)
        self.verify_button.pack(anchor="w")
        self.verify_status = tk.StringVar(value="UNVERIFIED  ·  Select a render and run verification")
        verify_label = ttk.Label(frame, textvariable=self.verify_status, foreground=ACCENT, font=("Segoe UI", 11, "bold"))
        verify_label.pack(fill="x", pady=(18, 8)); self._wrap_label(verify_label)
        checks_frame = ttk.Frame(frame); checks_frame.pack(fill="both", expand=True)
        self.checks = tk.Text(checks_frame, height=12, bg=FIELD, fg=TEXT, relief="flat", wrap="word", padx=10, pady=10, font=("Consolas", 9), state="disabled")
        checks_scroll = ttk.Scrollbar(checks_frame, command=self.checks.yview)
        self.checks.configure(yscrollcommand=checks_scroll.set)
        self.checks.pack(side="left", fill="both", expand=True)
        checks_scroll.pack(side="right", fill="y")
        ttk.Separator(frame).pack(fill="x", pady=14)
        self.load_comparison_button = ttk.Button(frame, text="Load verified comparison", command=self._load_comparison)
        self.load_comparison_button.pack(anchor="w")
        transport = ttk.Frame(frame); transport.pack(fill="x", pady=(8, 0))
        self.play_button = ttk.Button(transport, text="Play", command=self._play)
        self.play_button.pack(side="left")
        self.pause_button = ttk.Button(transport, text="Pause", command=self._pause)
        self.pause_button.pack(side="left", padx=(8, 0))
        self.choice = tk.StringVar(value="reference")
        versions = ttk.Frame(frame); versions.pack(fill="x", pady=(8, 0))
        self.before_button = ttk.Radiobutton(versions, text="Before", variable=self.choice, value="reference", command=self._switch)
        self.before_button.pack(side="left")
        self.after_button = ttk.Radiobutton(versions, text="After", variable=self.choice, value="preview", command=self._switch)
        self.after_button.pack(side="left", padx=(12, 0))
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

    def _chat_line(self, speaker, text, tag):
        self.chat.configure(state="normal")
        self.chat.insert("end", speaker + "\n", tag)
        self.chat.insert("end", text + "\n\n")
        self.chat.see("end"); self.chat.configure(state="disabled")

    def _toggle_activity(self):
        self._activity_visible = not self._activity_visible
        if self._activity_visible:
            self.conversation_split.add(self.activity_frame, minsize=105, height=230, stretch="always")
            self.after_idle(self._place_activity_divider)
        else:
            height = self.conversation_split.winfo_height()
            if height > 20:
                fraction = self.conversation_split.sash_coord(0)[1] / height
                if 0.1 <= fraction <= 0.9:
                    self._activity_fraction = fraction
            self.conversation_split.forget(self.activity_frame)
        self._update_activity_button(self._copilot_panel.winfo_width())

    def _place_activity_divider(self):
        if self._activity_visible and self.conversation_split.winfo_exists():
            height = self.conversation_split.winfo_height()
            if height > 100:
                # Reserve readable trace space first on short windows; allow chat to shrink.
                chat_min = min(50, max(20, height - 120))
                desired = max(chat_min, min(round(height * self._activity_fraction), height - 115))
                self.conversation_split.sash_place(0, 0, desired)

    def _activity_split_resized(self, event):
        if event.widget is self.conversation_split and self._activity_visible:
            self.after_idle(self._ensure_activity_space)

    def _ensure_activity_space(self):
        if self._activity_visible and self.conversation_split.winfo_exists():
            height = self.conversation_split.winfo_height()
            if height > 120 and self.conversation_split.sash_coord(0)[1] > height - 115:
                self.conversation_split.sash_place(0, 0, max(20, height - 115))

    def _clear_conversation_views(self):
        self._pending_tool_calls.clear()
        for widget in (self.trace, self.chat):
            widget.configure(state="normal"); widget.delete("1.0", "end"); widget.configure(state="disabled")

    def _export_log(self, category="conversations"):
        if self.busy:
            messagebox.showinfo("Please wait", "An operation is already running.", parent=self); return
        if not self.project_dir:
            messagebox.showerror("Export log", "Open a project first.", parent=self); return
        session_id = self.conversation.get()
        if category == "local-verifications":
            folder = self.project_dir / "local-verifications"
            if not folder.is_dir():
                messagebox.showerror("Export log", "This project has no offline verification logs.", parent=self); return
            source = filedialog.askopenfilename(title="Choose an offline verification log", initialdir=str(folder),
                                               filetypes=[("Verification log", "*.sqlite3")], parent=self)
            if not source: return
            try:
                path = Path(source)
                if path.parent.resolve(strict=True) != folder.resolve(strict=True) or path.suffix != ".sqlite3":
                    raise ValueError("Choose a verification log from this project.")
                session_id = path.stem
            except (OSError, ValueError) as exc:
                messagebox.showerror("Export log", str(exc), parent=self); return
        elif session_id == "New conversation":
            messagebox.showerror("Export log", "Select a saved conversation in the Revision tab first.", parent=self); return
        if not messagebox.askyesno("Export conversation log",
                "The log includes the selected session and full tool activity. It may contain private messages, filenames and other sensitive information. Review it before sharing; content is not automatically redacted. Other sessions are not included.\n\nContinue?", parent=self):
            return
        destination = filedialog.asksaveasfilename(title="Export conversation log", defaultextension=".json",
                    filetypes=[("JSON log", "*.json")], confirmoverwrite=False, parent=self)
        if not destination: return
        root = self.project_dir
        self._work("Exporting the conversation log…",
                   lambda: export_conversation_log(root, session_id, destination, category=category),
                   lambda _: self.status.set("Log exported. Review its contents before sharing."))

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
            if frame >= self.player.buffer.frames:
                self._pause()
        self._poll_id = self.after(100, self._poll)

    @staticmethod
    def _clock(seconds):
        minutes, seconds = divmod(int(seconds), 60)
        return f"{minutes}:{seconds:02d}"

    def _event(self, event):
        kind, data = event["kind"], event["data"]
        if kind in ("system", "provider_item"):
            return
        self._trace(kind.replace("_", " ").upper(), data)
        if kind == "user" and not data.get("host_generated"):
            message = data.get("display_text", data.get("text", ""))
            # Older sessions stored application-added instructions in the same field.
            if "display_text" not in data:
                for marker in ("\nApplication context: active project_id is ", "\nThe application resolved the requested edit to these exact parameters: "):
                    message = message.split(marker, 1)[0]
            if message: self._chat_line("YOU", message, "you")
        elif kind == "assistant":
            content = data.get("content", [])
            if isinstance(content, str): content = [{"type": "output_text", "text": content}]
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") in ("output_text", "text") and isinstance(part.get("text"), str):
                        self._chat_line("COPILOT", part["text"], "copilot")
        elif kind == "user_confirmation":
            self._chat_line("ACTIVITY", "You confirmed the exact edit.", "activity")
        elif kind in ("tool_call", "user_tool_call"):
            labels = {"inspect_project": "Checking the project…", "propose_gain_edit": "Preparing an edit proposal…",
                      "render_gain_preview": "Rendering the preview…", "verify_preview": "Checking the preview…"}
            name = data.get("name")
            if kind == "tool_call" and isinstance(data.get("call_id"), str):
                self._pending_tool_calls[data["call_id"]] = name
            if name in labels: self._chat_line("ACTIVITY", labels[name], "activity")
        elif kind in ("tool_result", "user_tool_result"):
            result = data.get("result", {})
            name = (self._pending_tool_calls.pop(data.get("call_id"), None)
                    if kind == "tool_result" else data.get("name"))
            if isinstance(result, dict) and not result.get("ok", False):
                detail = result.get("error", {})
                if isinstance(detail, dict):
                    self._chat_line("ACTIVITY", str(detail.get("message", "An action could not be completed.")), "activity")
            elif name == "verify_preview" and isinstance(result, dict):
                report = result.get("data")
                render_id = (data.get("arguments", {}).get("render_id", "") if kind == "user_tool_result"
                             else report.get("render_id", "") if isinstance(report, dict) else "")
                label = f" for render {render_id}" if isinstance(render_id, str) and render_id else ""
                passed = isinstance(report, dict) and report.get("status") == "passed"
                self._chat_line("ACTIVITY", f"Preview checks passed{label}." if passed
                                else f"Preview checks did not pass{label}. See agent activity for details.", "activity")
        elif kind == "automatic_verification_result":
            verification = data.get("data", {})
            passed = verification.get("ok") and verification.get("data", {}).get("status") == "passed"
            self._chat_line("ACTIVITY", "Preview checks passed." if passed else "Preview checks did not pass. See agent activity for details.", "activity")
        elif kind == "error":
            error = data.get("error", {})
            self._chat_line("ACTIVITY", str(error.get("message", "The request could not be completed.")), "activity")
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
        self._clear_conversation_views()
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
            self._clear_conversation_views()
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
            args = resolved_edit(self.project, self.project["stems"][index]["id"], self.edit_start.get(), self.edit_end.get(), self.edit_gain.get())
            detail = (f"Stem: {self.edit_stem.get()}\nFrom: {self.edit_start.get()} s → frame {args['start_frame']}\n"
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
            self.session.user_message("The application resolved the requested edit to these exact parameters: " + json.dumps(args) + ". Use render_gain_preview with exactly these parameters after confirmation.", host_generated=True)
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
        root, project = self.project_dir, self.project
        form_state = (self.edit_stem_combo.current(), self.edit_start.get(), self.edit_end.get(), self.edit_gain.get())
        def run():
            context = ("\nApplication context: active project_id is " + json.dumps(project["project_id"]) +
                       ". Inspect the project before proposing a regional gain edit with propose_gain_edit. "
                       "Ask if stem or time range is unclear. You cannot hear audio or identify song sections. "
                       "Present any suggested gain as a suggestion for user review; never render without confirmation.")
            self.session.user_message(prompt + context, display_text=prompt)
            return self.session.run()
        def done(result):
            proposal_applied = False
            refresh = True
            if result.get("proposal"):
                try:
                    if self.project_dir != root or self.project != project or ProjectTools(root)._project()[0] != project:
                        raise ValueError("Project changed. Reopen it and request a new proposal.")
                    if form_state != (self.edit_stem_combo.current(), self.edit_start.get(), self.edit_end.get(), self.edit_gain.get()):
                        raise ValueError("Edit settings changed while the agent was working. Send your request again.")
                    proposal = result["proposal"]
                    edit = proposal["edit"]
                    checked = resolved_edit(project, edit["stem_id"], proposal["start_seconds"],
                                            proposal["end_seconds"], str(edit["gain_db"]))
                    if edit != checked:
                        raise ValueError("Proposal no longer matches the project. Request it again.")
                    index = next(i for i, stem in enumerate(project["stems"]) if stem["id"] == edit["stem_id"])
                    self.edit_stem_combo.current(index)
                    self.edit_start.set(proposal["start_seconds"]); self.edit_end.set(proposal["end_seconds"])
                    self.edit_gain.set(str(edit["gain_db"]))
                    proposal_applied = True
                except OSError:
                    result = {"ok": False, "error": {"message": "The project is unavailable.", "remedy": "Reopen the project and request the edit again."}}
                    refresh = False
                except (ValueError, KeyError, TypeError, StopIteration) as exc:
                    result = {"ok": False, "error": {"message": str(exc), "remedy": ""}}
            self._run_done(result, proposal_applied=proposal_applied, refresh=refresh)
        self._work("Asking the model…", run, done)
        self.prompt.delete("1.0", "end")

    def _run_done(self, result, *, proposal_applied=False, refresh=True):
        self._render_generation = None
        if not result.get("ok"):
            extra = " A proposal is available to review." if proposal_applied else ""
            if result.get("proposal_discarded"):
                extra = " A later proposal failed; check the trace and try again."
            self.status.set(result["error"]["message"] + " " + result["error"]["remedy"] + extra)
        elif result.get("proposal_discarded"):
            self.status.set("A later proposal failed, so the earlier one was discarded. Check the trace and try again.")
        else:
            self.status.set("Proposal ready. Check the settings and select Review & render." if proposal_applied
                            else "Model response complete. Read the trace for any questions or results.")
        if refresh: self._refresh_renders()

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
        self._set_checks(json.dumps(report.get("checks", {}), ensure_ascii=True, indent=2))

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
