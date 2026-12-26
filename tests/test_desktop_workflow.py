import hashlib
import json
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mix_revision.desktop_logic import resolved_edit
from mix_revision.playback import ABBuffer, AudioPlayer, PlaybackError, export_verified_preview, load_verified_pair
from mix_revision.project import ImportErrorDetail, create_project
from mix_revision.render import render_gain_preview
from mix_revision.orchestration import Session
from mix_revision.tools import ProjectTools
from mix_revision.verify import verify_preview


class DesktopWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.sources = []
        for name, value in (("voice.wav", 4096), ("other.wav", 2048)):
            path = self.root / name
            with wave.open(str(path), "wb") as output:
                output.setnchannels(1); output.setsampwidth(2); output.setframerate(1000)
                output.writeframes(struct.pack("<h", value) * 30)
            self.sources.append(path)
        self.directory = self.root / "project"

    def project(self, regions=None):
        regions = regions or []
        return create_project(self.directory, self.sources, alignment_confirmed=True,
                              no_protected_regions=not bool(regions), protected_regions=regions)

    def render(self, project):
        return render_gain_preview(self.directory, project_revision=project["revision_id"],
            stem_id=project["stems"][0]["id"], start_frame=2, end_frame=15, gain_db=-20)

    def test_protection_is_saved_at_import_and_enforced(self):
        project = self.project([{"stem_index": 0, "start_frame": 15, "end_frame": 20},
                                {"stem_index": None, "start_frame": 25, "end_frame": 30}])
        self.assertEqual(project["protected_regions"][0]["stem_id"], project["stems"][0]["id"])
        self.assertIsNone(project["protected_regions"][1]["stem_id"])
        original = [path.read_bytes() for path in self.sources]
        args = resolved_edit(project, project["stems"][0]["id"], "0.002", "0.015", "-20")
        self.assertEqual((args["start_frame"], args["end_frame"]), (2, 15))
        with self.assertRaisesRegex(ValueError, "overlaps a protected"):
            resolved_edit(project, project["stems"][0]["id"], "0.002", "0.016", "-20")
        self.assertEqual([path.read_bytes() for path in self.sources], original)

    def test_protection_decision_and_ranges_are_validated(self):
        with self.assertRaises(ImportErrorDetail):
            create_project(self.directory, self.sources, alignment_confirmed=True, no_protected_regions=False)
        for region in ({"stem_index": -1, "start_frame": 1, "end_frame": 10},
                       {"stem_index": None, "start_frame": 2, "end_frame": 31},
                       {"stem_index": 0, "start_frame": True, "end_frame": 10}):
            with self.subTest(region=region), self.assertRaises(ImportErrorDetail):
                create_project(self.directory, self.sources, alignment_confirmed=True,
                               no_protected_regions=False, protected_regions=[region])
        self.assertFalse(self.directory.exists())

    def test_edit_confirmation_is_bound_to_displayed_project(self):
        project = self.project()
        args = resolved_edit(project, project["stems"][0]["id"], "0.0015", "0.015", "-2")
        self.assertEqual(args["start_frame"], 2)
        tools = ProjectTools(self.directory)
        _, confirmed_hash = tools._project()
        project["protected_regions"] = [{"stem_id": None, "start_frame": 20, "end_frame": 21}]
        (self.directory / "project.json").write_text(json.dumps(project), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Project changed"):
            tools.confirm(args, expected_project_sha256=confirmed_hash)
        self.assertEqual(tools.invoke("render_gain_preview", json.dumps(args))["error"]["code"], "CONFIRMATION_REQUIRED")

    def test_single_cursor_switch_seek_and_output_device(self):
        before = b"".join(struct.pack("<ff", i, -i) for i in range(5))
        after = b"".join(struct.pack("<ff", i + 10, -i - 10) for i in range(5))
        buffer = ABBuffer(before, after, 1000)
        self.assertEqual(buffer.pull(2), before[:16])
        buffer.select("preview")
        self.assertEqual(buffer.pull(2), after[16:32])
        self.assertEqual(buffer.position(), (4, "preview"))
        self.assertEqual(buffer.pull(3), after[32:40] + bytes(16))
        buffer.seek(1); buffer.select("reference")
        self.assertEqual(buffer.pull(1), before[8:16])
        class Stream:
            def __init__(self, **kwargs): self.kwargs = kwargs; self.started = self.stopped = self.closed = False
            def start(self): self.started = True
            def stop(self): self.stopped = True
            def close(self): self.closed = True
        fake = SimpleNamespace(RawOutputStream=Stream)
        with patch.dict(sys.modules, {"sounddevice": fake}):
            player = AudioPlayer(buffer); player.play(); stream = player._stream
            output = bytearray(8); stream.kwargs["callback"](output, 1, None, None)
            self.assertEqual(bytes(output), before[16:24])
            self.assertTrue(stream.kwargs["clip_off"]); self.assertTrue(stream.kwargs["dither_off"])
            player.pause(); self.assertTrue(stream.stopped); self.assertTrue(stream.closed)

    def test_load_and_export_require_current_verified_artifacts(self):
        project = self.project(); record = self.render(project)
        report = verify_preview(self.directory, record["render_id"])
        self.assertEqual(report["status"], "passed")
        buffer = load_verified_pair(self.directory, report)
        self.assertEqual(buffer.frames, 30)
        destination = self.root / "new-preview.wav"
        export_verified_preview(self.directory, report, destination)
        self.assertEqual(hashlib.sha256(destination.read_bytes()).hexdigest(), report["bindings"]["artifacts"]["preview.wav"])
        with self.assertRaises(PlaybackError):
            export_verified_preview(self.directory, report, self.sources[0])
        self.assertEqual(len(self.sources[0].read_bytes()), 104)
        self.sources[0].write_bytes(self.sources[0].read_bytes() + b"changed")
        with self.assertRaises(PlaybackError):
            load_verified_pair(self.directory, report)
        with self.assertRaises(PlaybackError):
            export_verified_preview(self.directory, report, self.root / "stale.wav")
        self.assertFalse((self.root / "stale.wav").exists())

    def test_user_requested_verification_is_recorded_and_replayed(self):
        project = self.project(); render = self.render(project)
        class Adapter:
            provider, model = "fake", "test"
            def complete(self, history, tools): return []
        events = []
        session = Session(self.directory, Adapter(), event_observer=events.append)
        self.addCleanup(session.close)
        result = session.verify_from_ui(render["render_id"])
        self.assertTrue(result["ok"])
        self.assertEqual([e["kind"] for e in events[-2:]], ["user_tool_call", "user_tool_result"])
        last = session._history()[-1]
        self.assertEqual(last["role"], "developer")
        self.assertIn(render["render_id"], last["content"])
        self.assertIn("verify_preview", last["content"])


if __name__ == "__main__":
    unittest.main()
