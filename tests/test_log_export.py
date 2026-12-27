import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import wave

from mix_revision.log_export import export_conversation_log
from mix_revision.orchestration import Session
from mix_revision.project import create_project


class InspectAdapter:
    provider = "fake"
    model = "test-model"
    api_key = "private-test-key"

    def __init__(self, project_id):
        self.project_id = project_id
        self.calls = 0

    def complete(self, history, tools):
        self.calls += 1
        if self.calls == 1:
            return [{"type": "function_call", "call_id": "inspect", "name": "inspect_project",
                     "arguments": json.dumps({"project_id": self.project_id})}]
        return [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Ready."}]}]


class LogExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "voice.wav"
        with wave.open(str(self.source), "wb") as output:
            output.setnchannels(1); output.setsampwidth(2); output.setframerate(1000)
            output.writeframes(struct.pack("<h", 123) * 30)
        self.folder = self.root / "project"
        self.project = create_project(self.folder, [self.source], alignment_confirmed=True, no_protected_regions=True)

    def test_complete_ordered_export_and_no_overwrite(self):
        session = Session(self.folder, InspectAdapter(self.project["project_id"]))
        session.grant_provider_consent()
        session.user_message("Inspect the voice.", display_text="Inspect the voice.")
        self.assertTrue(session.run()["ok"])
        expected = session.events()
        session_id = session.session_id
        session.close()
        target = self.root / "conversation.json"
        original_audio = self.source.read_bytes()
        export_conversation_log(self.folder, session_id, target)
        doc = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual((doc["format"], doc["schema_version"]), ("mix-revision-conversation-log", 1))
        self.assertEqual(doc["metadata"]["provider"], "fake")
        self.assertEqual(doc["metadata"]["model"], "test-model")
        self.assertEqual([{k: e[k] for k in ("sequence", "id", "timestamp", "kind", "data")} for e in doc["events"]], expected)
        self.assertIn("function_call_output", [e["item"].get("type") for e in doc["events"] if e["item"]])
        self.assertNotIn("private-test-key", target.read_text(encoding="utf-8"))
        before = target.read_bytes()
        with self.assertRaises(ValueError): export_conversation_log(self.folder, session_id, target)
        with self.assertRaises(ValueError): export_conversation_log(self.folder, session_id, self.source)
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(self.source.read_bytes(), original_audio)
        self.assertEqual(list(self.root.glob(".mix-log-*.tmp")), [])

    def test_invalid_or_wrong_project_session_is_rejected(self):
        session = Session(self.folder, InspectAdapter(self.project["project_id"]))
        session_id = session.session_id
        session.close()
        other = self.root / "other"
        create_project(other, [self.source], alignment_confirmed=True, no_protected_regions=True)
        target = self.root / "log.json"
        for folder, identifier in ((self.folder, "../unsafe"), (other, session_id)):
            with self.subTest(folder=folder), self.assertRaises(ValueError):
                export_conversation_log(folder, identifier, target)
        self.assertFalse(target.exists())

    def test_export_only_selected_conversation_and_remove_failed_staging(self):
        ids = []
        for text in ("first private message", "second private message"):
            session = Session(self.folder, InspectAdapter(self.project["project_id"]))
            session.user_message(text)
            ids.append(session.session_id)
            session.close()
        target = self.root / "selected.json"
        export_conversation_log(self.folder, ids[0], target)
        content = target.read_text(encoding="utf-8")
        self.assertIn("first private message", content)
        self.assertNotIn("second private message", content)
        failed = self.root / "failed.json"
        with patch("mix_revision.log_export._publish_manifest", side_effect=OSError("storage failure")):
            with self.assertRaises(ValueError): export_conversation_log(self.folder, ids[1], failed)
        self.assertFalse(failed.exists())
        self.assertEqual(list(self.root.glob(".mix-log-*.tmp")), [])

    def test_export_offline_verification_session(self):
        class LocalAdapter:
            provider, model = "local", "verification-only"
            def complete(self, history, tools): raise AssertionError("No provider call expected")
        session = Session(self.folder, LocalAdapter(), local_only=True)
        session.verify_from_ui("not-a-render")
        session_id = session.session_id
        session.close()
        target = self.root / "offline.json"
        export_conversation_log(self.folder, session_id, target, category="local-verifications")
        doc = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(doc["category"], "local-verifications")
        self.assertEqual([e["kind"] for e in doc["events"]][-2:], ["user_tool_call", "user_tool_result"])


if __name__ == "__main__":
    unittest.main()
