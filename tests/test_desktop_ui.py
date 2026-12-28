from contextlib import closing
import json
from pathlib import Path
import sqlite3
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mix_revision.orchestration import Session
from mix_revision.project import create_project
from mix_revision.render import render_gain_preview
try:
    import tkinter as tk
    from mix_revision.desktop import MixRevisionApp
except ImportError:
    tk = None


class FakeAdapter:
    provider = "fake"
    def __init__(self, *, api_key, model):
        self.model = model
        self.calls = 0
    def complete(self, history, tools):
        self.calls += 1
        if self.calls == 1:
            prefix = "The user confirmed this exact edit in the application: "
            confirmed = next(item["content"] for item in reversed(history)
                             if item.get("role") == "user" and item.get("content", "").startswith(prefix))
            return [{"type": "function_call", "call_id": "edit-1", "name": "render_gain_preview",
                     "arguments": confirmed[len(prefix):]}]
        return [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Preview ready."}]}]


class RevisionAdapter:
    provider = "fake"
    requests = []
    def __init__(self, *, api_key, model):
        self.model = model
        self.calls = 0
        RevisionAdapter.requests = []
    def complete(self, history, tools):
        self.calls += 1
        RevisionAdapter.requests.append(list(history))
        def call(name, args):
            return [{"type": "function_call", "call_id": f"call-{self.calls}", "name": name,
                     "arguments": json.dumps(args)}]
        def message(text):
            return [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}]
        if self.calls == 1:
            context = next(x["content"] for x in reversed(history) if x.get("role") == "user")
            project_id = json.loads(context.split("active project_id is ")[1].split(". Inspect")[0])
            return call("inspect_project", {"project_id": project_id})
        if self.calls == 2:
            return message("Which time range should I change?")
        if self.calls == 3:
            inspection = next(json.loads(x["output"])["data"] for x in history
                              if x.get("type") == "function_call_output" and json.loads(x["output"]).get("ok"))
            return call("propose_gain_edit", {"project_id": inspection["project_id"],
                        "stem_id": inspection["stems"][0]["id"], "start_seconds": "0.002",
                        "end_seconds": "0.015", "gain_db": -2})
        if self.calls == 4:
            return message("I suggest lowering the vocal by 2 dB. Please review the proposal.")
        if self.calls == 5:
            prefix = "The user confirmed this exact edit in the application: "
            confirmed = next(x["content"] for x in reversed(history)
                             if x.get("role") == "user" and x.get("content", "").startswith(prefix))
            return call("render_gain_preview", json.loads(confirmed[len(prefix):]))
        return message("Preview ready.")


@unittest.skipIf(tk is None, "Tk is unavailable")
class DesktopUITests(unittest.TestCase):
    def setUp(self):
        try:
            self.app = MixRevisionApp()
            self.app.withdraw()
        except tk.TclError as exc:
            self.skipTest(f"Desktop display unavailable: {exc}")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "voice.wav"
        with wave.open(str(self.source), "wb") as output:
            output.setnchannels(1); output.setsampwidth(2); output.setframerate(1000)
            output.writeframes(struct.pack("<h", 8192) * 30)
        self.errors = []
        self.error_patch = patch("mix_revision.desktop.messagebox.showerror", side_effect=lambda *a, **k: self.errors.append(a))
        self.error_patch.start()
        self.addCleanup(self.error_patch.stop)
        self.addCleanup(self.close_app)

    def close_app(self):
        self.app._close()
        self.app.executor.shutdown(wait=True)

    def wait_for(self, condition):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            self.app.update()
            if condition(): return
            time.sleep(0.01)
        self.fail("Desktop operation did not complete")

    def open_project_with_renders(self):
        folder = self.root / "existing"
        project = create_project(folder, [self.source], alignment_confirmed=True, no_protected_regions=True)
        renders = [render_gain_preview(folder, project_revision=project["revision_id"], stem_id=project["stems"][0]["id"],
                   start_frame=2, end_frame=15, gain_db=gain) for gain in (-20, -10)]
        self.app._project_ready((folder, project))
        self.wait_for(lambda: not self.app.busy and len(self.app.render_ids) == 2)
        self.app.render_var.set(renders[0]["render_id"]); self.app._render_selected()
        return folder, renders

    def test_local_verification_without_model_connection_is_recorded(self):
        folder, renders = self.open_project_with_renders()
        self.assertEqual(self.app.connection_label.get(), "Not connected")
        with patch("mix_revision.desktop.OpenAIResponsesAdapter", side_effect=AssertionError("Unexpected provider")), \
             patch("mix_revision.desktop.messagebox.askyesno", side_effect=AssertionError("Unexpected provider consent")):
            self.app._verify_selected()
            self.wait_for(lambda: not self.app.busy and self.app.report is not None)
        self.assertEqual(self.app.report["render_id"], renders[0]["render_id"])
        self.assertIn("USER TOOL RESULT", self.app.trace.get("1.0", "end"))
        self.assertIn(f"Preview checks passed for render {renders[0]['render_id']}.", self.app.chat.get("1.0", "end"))
        logs = list((folder / "local-verifications").glob("*.sqlite3"))
        self.assertEqual(len(logs), 1)
        with closing(sqlite3.connect(str(logs[0]))) as db:
            self.assertEqual(dict(db.execute("SELECT key, value FROM metadata"))["provider"], "local")
            kinds = [row[0] for row in db.execute("SELECT kind FROM events ORDER BY sequence")]
        self.assertEqual(kinds[-2:], ["user_tool_call", "user_tool_result"])
        exported = self.root / "offline-check.json"
        with patch("mix_revision.desktop.filedialog.askopenfilename", return_value=str(logs[0])), \
             patch("mix_revision.desktop.filedialog.asksaveasfilename", return_value=str(exported)), \
             patch("mix_revision.desktop.messagebox.askyesno", return_value=True):
            self.app._export_log("local-verifications")
            self.wait_for(lambda: not self.app.busy and exported.exists())
        self.assertEqual(json.loads(exported.read_text(encoding="utf-8"))["category"], "local-verifications")
        self.assertFalse((folder / "conversations").exists())
        self.assertEqual(self.errors, [])

    def test_busy_compare_actions_leave_playback_and_status_unchanged(self):
        _, renders = self.open_project_with_renders()
        class Player:
            def __init__(self): self.pauses = 0
            def pause(self): self.pauses += 1
        player = Player()
        report = {"render_id": renders[0]["render_id"]}
        self.app.player = player; self.app.report = report
        self.app.verify_status.set("VERIFIED COPY LOADED")
        self.app.busy = True
        with patch("mix_revision.desktop.messagebox.showinfo") as notice:
            self.app._verify_selected(); self.app._load_comparison()
        self.app.busy = False
        self.assertEqual(notice.call_count, 2)
        self.assertIs(self.app.player, player)
        self.assertIs(self.app.report, report)
        self.assertEqual(self.app.verify_status.get(), "VERIFIED COPY LOADED")
        self.assertEqual(player.pauses, 0)
        self.app.player = None

    def test_comparison_load_discarded_after_selection_changes(self):
        from mix_revision.playback import load_verified_pair
        _, renders = self.open_project_with_renders()
        self.app._verify_selected()
        self.wait_for(lambda: not self.app.busy and self.app.report is not None)
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def delayed(*args):
            started.set()
            if not release.wait(10): raise RuntimeError("Test load timed out")
            return load_verified_pair(*args)
        with patch("mix_revision.desktop.load_verified_pair", side_effect=delayed):
            self.app._load_comparison()
            self.assertTrue(started.wait(5))
            self.app.render_var.set(renders[1]["render_id"]); self.app._render_selected()
            self.app.render_var.set(renders[0]["render_id"]); self.app._render_selected()
            release.set()
            self.wait_for(lambda: not self.app.busy)
        self.assertIsNone(self.app.player)
        self.assertIsNone(self.app.report)
        self.assertIn("UNVERIFIED", self.app.verify_status.get())
        self.assertNotIn("VERIFIED COPY", self.app.verify_status.get())
        self.assertEqual(self.errors, [])

    def test_verification_result_does_not_replace_new_selection(self):
        _, renders = self.open_project_with_renders()
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        original = Session.verify_from_ui
        def delayed(session, render_id):
            result = original(session, render_id)
            started.set()
            if not release.wait(10): raise RuntimeError("Test verification timed out")
            return result
        with patch.object(Session, "verify_from_ui", autospec=True, side_effect=delayed):
            self.app._verify_selected()
            self.assertTrue(started.wait(5))
            self.app.render_var.set(renders[1]["render_id"]); self.app._render_selected()
            self.app.update()  # Process the old verification event while the operation is still running.
            release.set()
            self.wait_for(lambda: not self.app.busy)
        self.assertEqual(self.app.render_var.get(), renders[1]["render_id"])
        self.assertIsNone(self.app.report)
        self.assertIn("UNVERIFIED", self.app.verify_status.get())
        self.assertIn("USER TOOL RESULT", self.app.trace.get("1.0", "end"))
        self.assertIn(f"Preview checks passed for render {renders[0]['render_id']}.", self.app.chat.get("1.0", "end"))
        self.assertEqual(self.errors, [])

    def test_automatic_verification_does_not_replace_new_selection(self):
        _, renders = self.open_project_with_renders()
        self.app._render_generation = self.app._selection_version
        self.app.render_var.set(renders[1]["render_id"]); self.app._render_selected()
        report = {"render_id": renders[0]["render_id"], "status": "passed", "checks": {}}
        self.app._event({"kind": "automatic_verification_result", "data": {"data": {"ok": True, "data": report}}})
        self.assertEqual(self.app.render_var.get(), renders[1]["render_id"])
        self.assertIsNone(self.app.report)
        self.assertIn("UNVERIFIED", self.app.verify_status.get())
        self.assertIn("AUTOMATIC VERIFICATION RESULT", self.app.trace.get("1.0", "end"))

    def test_unsuccessful_manual_check_is_not_reported_as_passed(self):
        self.app._event({"kind": "user_tool_result", "data": {"name": "verify_preview",
                         "arguments": {"render_id": "example"},
                         "result": {"ok": True, "data": {"status": "failed"}}}})
        chat = self.app.chat.get("1.0", "end")
        self.assertIn("Preview checks did not pass for render example.", chat)
        self.assertNotIn("checks passed", chat)

    def test_activity_panel_has_space_and_resizable_divider(self):
        # Keep the test window outside the normal desktop while Tk computes layout.
        self.app.geometry("1200x760+3000+10")
        self.app.deiconify(); self.app.update()
        self.app._trace("TEST", {"example": "keep this"})
        self.app.prompt.delete("1.0", "end"); self.app.prompt.insert("1.0", "draft")
        self.app._toggle_activity(); self.app.update()
        self.assertGreaterEqual(self.app.trace.winfo_height(), 60)
        self.assertGreaterEqual(self.app.chat.winfo_height(), 50)
        self.assertTrue(self.app.prompt.winfo_ismapped())
        height = self.app.conversation_split.winfo_height()
        self.app.conversation_split.sash_place(0, 0, round(height * 0.45))
        self.app.update()
        moved = self.app.conversation_split.sash_coord(0)[1]
        self.app._toggle_activity(); self.app.update()
        self.assertFalse(self.app.activity_frame.winfo_ismapped())
        self.app._toggle_activity(); self.app.update()
        restored = self.app.conversation_split.sash_coord(0)[1] / self.app.conversation_split.winfo_height()
        self.assertLessEqual(abs(restored - moved / height), 0.04)
        self.assertIn("keep this", self.app.trace.get("1.0", "end"))
        self.assertEqual(self.app.prompt.get("1.0", "end").strip(), "draft")

    def test_composer_remains_visible_with_activity_in_short_windows(self):
        self.app.geometry("1100x700+3000+10")
        self.app.deiconify(); self.app.update()
        self.app._toggle_activity(); self.app.update()
        # Simulate the smaller minimum used when the display itself is small.
        self.app.minsize(600, 500)
        for width, height in ((1100, 700), (1280, 720), (720, 500), (1100, 700)):
            with self.subTest(width=width, height=height):
                self.app.geometry(f"{width}x{height}+3000+10")
                self.app.update()
                right = self.app.prompt.master.master
                bounds = (right.winfo_rootx(), right.winfo_rooty(),
                          right.winfo_rootx() + right.winfo_width(), right.winfo_rooty() + right.winfo_height())
                for widget in (self.app.prompt, self.app.send_button, self.app.activity_button):
                    self.assertTrue(widget.winfo_ismapped())
                    self.assertGreaterEqual(widget.winfo_rootx(), bounds[0])
                    self.assertGreaterEqual(widget.winfo_rooty(), bounds[1])
                    self.assertLessEqual(widget.winfo_rootx() + widget.winfo_width(), bounds[2])
                    self.assertLessEqual(widget.winfo_rooty() + widget.winfo_height(), bounds[3])
                self.assertGreaterEqual(self.app.chat.winfo_height(), 50)
                self.assertTrue(self.app.trace.winfo_ismapped())
                self.assertGreaterEqual(self.app.trace.winfo_height(), 60)

    def test_required_confirmations_wrap_in_narrow_project_pane(self):
        self.app.geometry("1100x700+3000+10")
        self.app.deiconify(); self.app.update()
        self.app.workspace_split.sashpos(0, 300)
        self.app.update()
        checks = ((self.app.alignment_check, "I confirm every stem begins at the same timeline frame zero"),
                  (self.app.no_protection_check, "I confirm there are no protected regions"))
        for check, expected in checks:
            with self.subTest(text=expected):
                self.assertEqual(check.cget("text"), expected)
                self.assertLessEqual(check.winfo_reqwidth(), check.winfo_width())
                self.assertLessEqual(check.winfo_reqheight(), check.winfo_height())
                self.assertLess(int(check.cget("wraplength")), check.winfo_width())
        self.app.aligned.set(False); self.app.alignment_check.invoke()
        self.app.no_protection.set(False); self.app.no_protection_check.invoke()
        self.assertTrue(self.app.aligned.get())
        self.assertTrue(self.app.no_protection.get())

    def test_activity_is_readable_when_starting_on_small_display(self):
        self.app.minsize(600, 500)
        self.app.geometry("720x500+3000+10")
        self.app.deiconify(); self.app.update()
        self.app._toggle_activity(); self.app.update()
        self.assertGreaterEqual(self.app.trace.winfo_height(), 60)
        self.assertGreaterEqual(self.app.chat.winfo_height(), 50)
        self.assertTrue(self.app.send_button.winfo_ismapped())
        self.assertTrue(self.app.activity_button.winfo_ismapped())
        self.assertLessEqual(self.app.alignment_check.winfo_reqwidth(), self.app.alignment_check.winfo_width())
        self.assertLessEqual(self.app.no_protection_check.winfo_reqwidth(), self.app.no_protection_check.winfo_width())

    def test_activity_button_fits_on_small_displays_and_after_resizing(self):
        self.app.minsize(600, 500)
        self.app.geometry("640x500+3000+10")
        self.app.deiconify(); self.app.update()
        for width in (640, 600, 1100, 600):
            self.app.geometry(f"{width}x500+3000+10"); self.app.update()
            for visible in (False, True):
                with self.subTest(width=width, visible=visible):
                    if self.app._activity_visible != visible:
                        self.app.activity_button.invoke(); self.app.update()
                    button = self.app.activity_button
                    controls = button.master
                    self.assertTrue(button.winfo_ismapped())
                    self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())
                    self.assertGreaterEqual(button.winfo_rootx(),
                                            self.app.send_button.winfo_rootx() + self.app.send_button.winfo_width())
                    self.assertLessEqual(button.winfo_rootx() + button.winfo_width(),
                                         controls.winfo_rootx() + controls.winfo_width())
                    self.assertTrue(button.cget("text").startswith("Hide" if visible else "Show"))
                    self.assertEqual(self.app.activity_frame.winfo_ismapped(), visible)
            self.app.activity_button.invoke(); self.app.update()

    def test_required_controls_fit_and_are_reachable_in_narrow_windows(self):
        self.app.minsize(600, 500)
        self.app.geometry("1100x700+3000+10")
        self.app.deiconify(); self.app.update()
        pages = (
            (self.app.setup_page, self.app.setup_tab,
             (self.app.open_project_button, self.app.choose_stems_button, self.app.project_location_button,
              self.app.parent_entry, self.app.name_entry, self.app.alignment_check, self.app.region_combo,
              self.app.region_start_entry, self.app.region_end_entry, self.app.add_region_button,
              self.app.no_protection_check, self.app.create_project_button)),
            (self.app.edit_page, self.app.edit_tab,
             (self.app.api_key_entry, self.app.model_entry, self.app.conversation_combo, self.app.connect_button,
              self.app.edit_stem_combo, self.app.edit_start_entry, self.app.edit_end_entry,
              self.app.edit_gain_entry, self.app.render_button)),
            (self.app.compare_page, self.app.compare_tab,
             (self.app.render_combo, self.app.verify_button, self.app.load_comparison_button,
              self.app.play_button, self.app.pause_button, self.app.before_button, self.app.after_button)),
        )
        for width, height in ((1100, 700), (944, 668), (720, 500)):
            self.app.geometry(f"{width}x{height}+3000+10"); self.app.update()
            for page, content, widgets in pages:
                self.app.tabs.select(page); self.app.update()
                canvas = self.app._scroll_pages[content]
                for widget in widgets:
                    with self.subTest(width=width, height=height, widget=str(widget)):
                        offset = widget.winfo_rooty() - content.winfo_rooty()
                        canvas.yview_moveto(max(0, offset / max(1, content.winfo_height())))
                        self.app.update()
                        self.assertTrue(widget.winfo_ismapped())
                        self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth())
                        self.assertGreaterEqual(widget.winfo_rootx(), canvas.winfo_rootx())
                        self.assertLessEqual(widget.winfo_rootx() + widget.winfo_width(),
                                             canvas.winfo_rootx() + canvas.winfo_width())
                        self.assertGreaterEqual(widget.winfo_rooty(), canvas.winfo_rooty())
                        self.assertLessEqual(widget.winfo_rooty() + widget.winfo_height(),
                                             canvas.winfo_rooty() + canvas.winfo_height())
            self.app.before_button.invoke(); self.assertEqual(self.app.choice.get(), "reference")
            self.app.after_button.invoke(); self.assertEqual(self.app.choice.get(), "preview")

    def test_workflow_page_scrolls_without_stealing_chat_wheel(self):
        from types import SimpleNamespace
        from tkinter import ttk
        self.app.geometry("1100x700+3000+10")
        self.app.deiconify(); self.app.update()
        canvas = self.app._scroll_pages[self.app.setup_tab]
        ttk.Label(self.app.setup_tab, text="\n" * 40).pack()
        self.app.update()
        self.assertLess(canvas.yview()[1], 1.0)
        self.app._scroll_workflow(SimpleNamespace(widget=self.app.setup_tab, delta=-120))
        self.assertGreater(canvas.yview()[0], 0.0)
        before = canvas.yview()
        self.app._scroll_workflow(SimpleNamespace(widget=self.app.chat, delta=-120))
        self.assertEqual(canvas.yview(), before)

    def test_readonly_combobox_remains_legible(self):
        from tkinter import ttk
        from mix_revision.desktop import FIELD, TEXT
        style = ttk.Style(self.app)
        self.assertEqual(style.lookup("TCombobox", "fieldbackground", ("readonly",)), FIELD)
        self.assertEqual(style.lookup("TCombobox", "foreground", ("readonly",)), TEXT)

    def test_agent_verification_result_in_live_and_resumed_chat(self):
        _, renders = self.open_project_with_renders()
        project_id = self.app.project["project_id"]
        render_id = renders[0]["render_id"]
        class VerifyAdapter:
            provider = "fake"
            def __init__(inner, *, api_key, model):
                inner.model = model
                inner.calls = 0
            def complete(inner, history, tools):
                inner.calls += 1
                if history[-1].get("type") == "function_call_output":
                    return [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Done."}]}]
                user = next(item["content"] for item in reversed(history) if item.get("role") == "user")
                selected = "invalid-render" if "invalid" in user else render_id
                return [{"type": "function_call", "call_id": f"verify-{inner.calls}", "name": "verify_preview",
                         "arguments": json.dumps({"project_id": project_id, "render_id": selected})}]
        self.app.api_key.set("test-key"); self.app.model.set("test-model")
        with patch("mix_revision.desktop.OpenAIResponsesAdapter", VerifyAdapter), \
             patch("mix_revision.desktop.messagebox.askyesno", return_value=True):
            self.app._connect()
            self.wait_for(lambda: not self.app.busy and self.app.connection_label.get().startswith("Connected"))
            self.app.prompt.delete("1.0", "end"); self.app.prompt.insert("1.0", "Check this preview")
            self.app._ask()
            expected = f"Preview checks passed for render {render_id}."
            self.wait_for(lambda: not self.app.busy and expected in self.app.chat.get("1.0", "end"))
            self.app.prompt.insert("1.0", "Check invalid render")
            self.app._ask()
            self.wait_for(lambda: not self.app.busy and "The selected render could not be opened." in self.app.chat.get("1.0", "end"))
            self.assertEqual(self.app.chat.get("1.0", "end").count(expected), 1)
            self.app._disconnect(); self.wait_for(lambda: not self.app.busy)
            self.app.api_key.set("test-key"); self.app._connect()
            self.wait_for(lambda: not self.app.busy and self.app.connection_label.get().startswith("Connected"))
        chat = self.app.chat.get("1.0", "end")
        self.assertEqual(chat.count(expected), 1)
        self.assertIn("The selected render could not be opened.", chat)
        self.assertIn("TOOL RESULT", self.app.trace.get("1.0", "end"))
        self.assertEqual(self.errors, [])

    def test_other_tool_results_are_not_reported_as_verification(self):
        self.app._event({"kind": "tool_call", "data": {"call_id": "inspect", "name": "inspect_project", "arguments": "{}"}})
        self.app._event({"kind": "tool_result", "data": {"call_id": "inspect", "result": {"ok": True, "data": {"status": "passed"}}}})
        self.assertNotIn("Preview checks passed", self.app.chat.get("1.0", "end"))

    def test_failed_comparison_load_does_not_leave_checking_status(self):
        _, _ = self.open_project_with_renders()
        self.app._verify_selected()
        self.wait_for(lambda: not self.app.busy and self.app.report is not None)
        with patch("mix_revision.desktop.load_verified_pair", side_effect=ValueError("Cannot load")):
            self.app._load_comparison()
            self.wait_for(lambda: not self.app.busy)
        self.assertIsNone(self.app.player)
        self.assertIsNone(self.app.report)
        self.assertIn("Could not load", self.app.verify_status.get())
        self.assertEqual(len(self.errors), 1)

    def test_project_confirmation_trace_verification_and_comparison(self):
        with patch("mix_revision.desktop.filedialog.askopenfilenames", return_value=(str(self.source),)):
            self.app._choose_stems()
        self.app.parent_var.set(str(self.root)); self.app.name_var.set("mix")
        self.app.aligned.set(True)
        self.app.region_start.set("0.020"); self.app.region_end.set("0.025"); self.app._add_region()
        self.app._create_project()
        self.wait_for(lambda: not self.app.busy and self.app.project is not None)
        self.assertEqual(len(self.app.project["protected_regions"]), 1)
        self.app.api_key.set("test-key"); self.app.model.set("test-model")
        with patch("mix_revision.desktop.OpenAIResponsesAdapter", FakeAdapter), \
             patch("mix_revision.desktop.messagebox.askyesno", return_value=True):
            self.app._connect()
            self.wait_for(lambda: not self.app.busy and self.app.connection_label.get().startswith("Connected"))
            self.app.edit_start.set("0.002"); self.app.edit_end.set("0.015"); self.app.edit_gain.set("-20")
            self.app._review_render()
            self.wait_for(lambda: not self.app.busy and self.app.report is not None and bool(self.app.render_ids))
        self.assertEqual(self.app.report["status"], "passed")
        self.assertIn("TOOL CALL", self.app.trace.get("1.0", "end"))
        self.assertIn("AUTOMATIC VERIFICATION RESULT", self.app.trace.get("1.0", "end"))
        self.app._verify_selected()
        self.wait_for(lambda: not self.app.busy and self.app.report is not None)
        self.assertIn("USER TOOL RESULT", self.app.trace.get("1.0", "end"))
        self.assertIn(f"Preview checks passed for render {self.app.report['render_id']}.", self.app.chat.get("1.0", "end"))
        self.app._load_comparison()
        self.wait_for(lambda: not self.app.busy and self.app.player is not None)
        self.assertIn("VERIFIED COPY", self.app.verify_status.get())
        self.assertEqual(self.app.player.buffer.frames, 30)
        original_project = self.app.project_dir
        original_manifest = (original_project / "project.json").read_bytes()
        self.app._copy_protection()
        self.assertEqual(len(self.app.regions), 1)
        self.app.region_list.selection_set(0); self.app._remove_region()
        self.app.no_protection.set(True); self.app.aligned.set(True)
        self.app._create_project()
        self.wait_for(lambda: not self.app.busy and self.app.project_dir != original_project)
        self.assertEqual(self.app.project["protected_regions"], [])
        self.assertEqual((original_project / "project.json").read_bytes(), original_manifest)
        self.assertEqual(self.errors, [])

    def test_natural_language_clarification_proposal_and_approval(self):
        folder = self.root / "natural"
        project = create_project(folder, [self.source], alignment_confirmed=True, no_protected_regions=True)
        self.app._project_ready((folder, project))
        self.wait_for(lambda: not self.app.busy)
        self.app.api_key.set("test-key"); self.app.model.set("test-model")
        with patch("mix_revision.desktop.OpenAIResponsesAdapter", RevisionAdapter), \
             patch("mix_revision.desktop.messagebox.askyesno", return_value=True):
            self.app._connect()
            self.wait_for(lambda: not self.app.busy and self.app.connection_label.get().startswith("Connected"))
            self.app.prompt.delete("1.0", "end"); self.app.prompt.insert("1.0", "Make the vocal quieter")
            self.app._ask()
            self.wait_for(lambda: not self.app.busy and "Which time range" in self.app.trace.get("1.0", "end"))
            self.assertFalse((folder / "renders").exists())
            self.app.prompt.delete("1.0", "end"); self.app.prompt.insert("1.0", "From 0.002 to 0.015 seconds")
            self.app._ask()
            self.wait_for(lambda: not self.app.busy and self.app.edit_end.get() == "0.015")
            self.assertEqual(self.app.edit_start.get(), "0.002")
            self.assertEqual(float(self.app.edit_gain.get()), -2)
            self.assertFalse((folder / "renders").exists())
            with patch("mix_revision.desktop.messagebox.askyesno", return_value=False):
                self.app._review_render()
            self.assertFalse((folder / "renders").exists())
            self.app._review_render()
            self.wait_for(lambda: not self.app.busy and self.app.report is not None)
        self.assertEqual(self.app.report["status"], "passed")
        self.assertIn("propose_gain_edit", self.app.trace.get("1.0", "end"))
        self.assertIn("AUTOMATIC VERIFICATION RESULT", self.app.trace.get("1.0", "end"))
        for old, new in zip(RevisionAdapter.requests, RevisionAdapter.requests[1:]):
            self.assertEqual(new[:len(old)], old)
        self.assertEqual(self.errors, [])

    def test_delayed_proposal_does_not_overwrite_changed_controls(self):
        folder = self.root / "delayed"
        project = create_project(folder, [self.source], alignment_confirmed=True, no_protected_regions=True)
        self.app._project_ready((folder, project))
        self.wait_for(lambda: not self.app.busy)
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        class DelayedAdapter(RevisionAdapter):
            def complete(inner, history, tools):
                if inner.calls == 2:
                    started.set()
                    if not release.wait(10): raise RuntimeError("Timed out")
                return super().complete(history, tools)
        self.app.api_key.set("test-key"); self.app.model.set("test-model")
        with patch("mix_revision.desktop.OpenAIResponsesAdapter", DelayedAdapter), \
             patch("mix_revision.desktop.messagebox.askyesno", return_value=True):
            self.app._connect()
            self.wait_for(lambda: not self.app.busy and self.app.connection_label.get().startswith("Connected"))
            self.app._ask()
            self.wait_for(lambda: not self.app.busy and "Which time range" in self.app.trace.get("1.0", "end"))
            self.app.prompt.insert("1.0", "From 0.002 to 0.015 seconds")
            self.app._ask()
            self.assertTrue(started.wait(5))
            self.app.edit_gain.set("-9")
            release.set()
            self.wait_for(lambda: not self.app.busy and "settings changed" in self.app.status.get())
        self.assertEqual(self.app.edit_gain.get(), "-9")
        self.assertFalse((folder / "renders").exists())

    def test_partial_proposal_is_reviewable_and_error_is_visible(self):
        folder = self.root / "partial"
        project = create_project(folder, [self.source], alignment_confirmed=True, no_protected_regions=True)
        self.app._project_ready((folder, project)); self.wait_for(lambda: not self.app.busy)
        from mix_revision.tools import ProjectTools
        proposal = ProjectTools(folder).invoke("propose_gain_edit", json.dumps({
            "project_id": project["project_id"], "stem_id": project["stems"][0]["id"],
            "start_seconds": "0.002", "end_seconds": "0.015", "gain_db": -2}))["data"]
        self.app.api_key.set("test-key"); self.app.model.set("test-model")
        with patch("mix_revision.desktop.OpenAIResponsesAdapter", FakeAdapter), \
             patch("mix_revision.desktop.messagebox.askyesno", return_value=True):
            self.app._connect()
            self.wait_for(lambda: not self.app.busy and self.app.connection_label.get().startswith("Connected"))
            with patch.object(Session, "run", return_value={"ok": False, "proposal": proposal,
                              "error": {"message": "The model call limit was reached.", "remedy": "Try again."}}):
                self.app._ask()
                self.wait_for(lambda: not self.app.busy and "call limit" in self.app.status.get())
        self.assertEqual(self.app.edit_end.get(), "0.015")
        self.assertIn("proposal is available", self.app.status.get())
        self.assertFalse((folder / "renders").exists())

    def test_missing_project_does_not_stop_desktop_updates(self):
        folder = self.root / "missing"
        project = create_project(folder, [self.source], alignment_confirmed=True, no_protected_regions=True)
        self.app._project_ready((folder, project)); self.wait_for(lambda: not self.app.busy)
        self.app.api_key.set("test-key"); self.app.model.set("test-model")
        with patch("mix_revision.desktop.OpenAIResponsesAdapter", FakeAdapter), \
             patch("mix_revision.desktop.messagebox.askyesno", return_value=True):
            self.app._connect()
            self.wait_for(lambda: not self.app.busy and self.app.connection_label.get().startswith("Connected"))
            # A nonempty proposal reaches the project check before its fields are read.
            with patch.object(Session, "run", return_value={"ok": True, "proposal": {"edit": {}}}), \
                 patch("mix_revision.desktop.ProjectTools", side_effect=FileNotFoundError("gone")):
                self.app._ask()
                self.wait_for(lambda: not self.app.busy and "project is unavailable" in self.app.status.get())
                observed = []
                self.app.after(150, lambda: observed.append(True))
                self.wait_for(lambda: bool(observed))
        self.assertEqual(self.errors, [])

    def test_render_completion_does_not_claim_unapplied_proposal(self):
        self.app._run_done({"ok": True, "proposal": {"edit": {}}}, refresh=False)
        self.assertNotIn("Proposal ready", self.app.status.get())
        self.app._run_done({"ok": True, "proposal_discarded": True}, refresh=False)
        self.assertIn("earlier one was discarded", self.app.status.get())

    def test_readable_chat_activity_resume_and_disconnected_export(self):
        folder = self.root / "chat"
        project = create_project(folder, [self.source], alignment_confirmed=True, no_protected_regions=True)
        self.app._project_ready((folder, project)); self.wait_for(lambda: not self.app.busy)
        self.app.api_key.set("test-key"); self.app.model.set("test-model")
        with patch("mix_revision.desktop.OpenAIResponsesAdapter", RevisionAdapter), \
             patch("mix_revision.desktop.messagebox.askyesno", return_value=True):
            self.app._connect()
            self.wait_for(lambda: not self.app.busy and self.app.connection_label.get().startswith("Connected"))
            session_id = self.app.conversation.get()
            self.app.prompt.delete("1.0", "end"); self.app.prompt.insert("1.0", "Make the vocal quieter")
            self.app._ask()
            self.wait_for(lambda: not self.app.busy and "Which time range" in self.app.chat.get("1.0", "end"))
            chat = self.app.chat.get("1.0", "end")
            self.assertIn("Make the vocal quieter", chat)
            self.assertIn("Checking the project", chat)
            self.assertNotIn("Application context", chat)
            self.assertNotIn('"call_id"', chat)
            self.assertIn("TOOL CALL", self.app.trace.get("1.0", "end"))
            self.assertFalse(self.app._activity_visible)
            self.app._toggle_activity(); self.assertTrue(self.app._activity_visible)
            self.app._toggle_activity(); self.assertFalse(self.app._activity_visible)
            self.app._disconnect(); self.wait_for(lambda: not self.app.busy)
            self.app.api_key.set("test-key")
            self.app._connect()
            self.wait_for(lambda: not self.app.busy and self.app.connection_label.get().startswith("Connected"))
            self.assertEqual(self.app.conversation.get(), session_id)
            self.assertIn("Which time range", self.app.chat.get("1.0", "end"))
            self.assertNotIn("Application context", self.app.chat.get("1.0", "end"))
            self.app._disconnect(); self.wait_for(lambda: not self.app.busy)
            target = self.root / "export.json"
            with patch("mix_revision.desktop.filedialog.asksaveasfilename", return_value=str(target)):
                self.app._export_log()
                self.wait_for(lambda: not self.app.busy and target.exists())
        document = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(document["metadata"]["session_id"], session_id)
        self.assertTrue(any(item["kind"] == "tool_call" for item in document["events"]))
        self.assertEqual(self.errors, [])

    def test_export_disclosure_cancellation_leaves_no_file(self):
        folder = self.root / "cancel"
        project = create_project(folder, [self.source], alignment_confirmed=True, no_protected_regions=True)
        self.app._project_ready((folder, project)); self.wait_for(lambda: not self.app.busy)
        self.app.conversation.set("a-saved-session")
        with patch("mix_revision.desktop.messagebox.askyesno", return_value=False) as disclosure, \
             patch("mix_revision.desktop.filedialog.asksaveasfilename") as chooser:
            self.app._export_log()
        self.assertIn("not automatically redacted", disclosure.call_args.args[1])
        chooser.assert_not_called()


if __name__ == "__main__":
    unittest.main()
