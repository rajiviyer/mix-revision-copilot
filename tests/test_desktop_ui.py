import json
from pathlib import Path
import struct
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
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


if __name__ == "__main__":
    unittest.main()
