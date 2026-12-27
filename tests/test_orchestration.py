import copy
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mix_revision.llm import OpenAIResponsesAdapter, ProviderError
from mix_revision.orchestration import Session, SessionError
from mix_revision.project import create_project
from mix_revision.render import RenderError
from mix_revision.tools import ProjectTools, seconds_to_frame, validate_arguments


def call(call_id, name, args):
    return {"type": "function_call", "call_id": call_id, "name": name,
            "arguments": json.dumps(args), "id": "fc_" + call_id, "status": "completed"}


def message(text):
    return {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}


class FakeAdapter:
    provider, model = "fake", "test-model"
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
    def complete(self, history, tools):
        self.requests.append((copy.deepcopy(history), copy.deepcopy(tools)))
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class OrchestrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "voice.wav"
        with wave.open(str(self.source), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(1000)
            output.writeframes(struct.pack("<h", 8192) * 30)
        self.project_dir = self.root / "project"
        self.project = create_project(self.project_dir, [self.source], alignment_confirmed=True, no_protected_regions=True)
        self.edit = {"project_id": self.project["project_id"], "project_revision": self.project["revision_id"],
                     "stem_id": self.project["stems"][0]["id"], "start_frame": 2, "end_frame": 15, "gain_db": -20.0}

    def session(self, adapter, **kwargs):
        session = Session(self.project_dir, adapter, **kwargs)
        self.addCleanup(session.close)
        return session

    def test_full_history_confirmation_render_and_automatic_verification(self):
        adapter = FakeAdapter([
            [call("a", "inspect_project", {"project_id": self.project["project_id"]})],
            [call("b", "render_gain_preview", self.edit)],
            [message("Please confirm the edit.")],
            [call("c", "render_gain_preview", self.edit)],
            [message("The preview was verified.")],
        ])
        session = self.session(adapter)
        session.user_message("Lower the voice in this region.")
        self.assertEqual(session.run()["error"]["code"], "CONSENT_REQUIRED")
        self.assertEqual(adapter.requests, [])
        session.grant_provider_consent()
        self.assertTrue(session.run()["ok"])
        first_history = adapter.requests[0][0]
        self.assertEqual([x.get("role") for x in first_history], ["developer", "user"])
        second_history = adapter.requests[1][0]
        self.assertEqual(second_history[:len(first_history)], first_history)
        self.assertEqual(second_history[-1]["type"], "function_call_output")
        self.assertEqual(json.loads(adapter.requests[2][0][-1]["output"])["error"]["code"], "CONFIRMATION_REQUIRED")
        self.assertFalse((self.project_dir / "renders").exists())
        session.confirm_edit(self.edit)
        self.assertTrue(session.run()["ok"])
        history = adapter.requests[-1][0]
        self.assertEqual(history[:len(adapter.requests[2][0])], adapter.requests[2][0])
        result = json.loads(history[-1]["output"])
        self.assertTrue(result["ok"])
        self.assertEqual(result["data"]["verification"]["data"]["status"], "passed")
        self.assertEqual(result["data"]["verification_call"]["render_id"], result["data"]["render"]["render_id"])
        kinds = [e["kind"] for e in session.events()]
        self.assertIn("automatic_verification_call", kinds)
        self.assertIn("automatic_verification_result", kinds)
        self.assertIn("user_confirmation", kinds)
        self.assertEqual(len({e["id"] for e in session.events()}), len(session.events()))
        self.assertEqual(self.source.read_bytes()[44:], struct.pack("<h", 8192) * 30)
        self.assertNotIn(str(self.source), json.dumps(adapter.requests))

    def test_confirmation_is_exact_single_use_and_bound_to_project(self):
        tools = ProjectTools(self.project_dir)
        tools.confirm(self.edit)
        changed = dict(self.edit, gain_db=-19)
        self.assertEqual(tools.invoke("render_gain_preview", json.dumps(changed))["error"]["code"], "CONFIRMATION_REQUIRED")
        self.assertEqual(tools.invoke("render_gain_preview", json.dumps(self.edit))["error"]["code"], "CONFIRMATION_REQUIRED")
        tools.confirm(self.edit)
        result = tools.invoke("render_gain_preview", json.dumps(self.edit))
        self.assertTrue(result["ok"])
        self.assertEqual(tools.invoke("render_gain_preview", json.dumps(self.edit))["error"]["code"], "CONFIRMATION_REQUIRED")
        tools.confirm(self.edit)
        self.project["protected_regions"] = [{"stem_id": None, "start_frame": 2, "end_frame": 4}]
        (self.project_dir / "project.json").write_text(json.dumps(self.project), encoding="utf-8")
        self.assertEqual(tools.invoke("render_gain_preview", json.dumps(self.edit))["error"]["code"], "CONFIRMATION_REQUIRED")

    def test_confirmation_cannot_be_granted_by_model_and_new_message_invalidates(self):
        adapter = FakeAdapter([[call("a", "confirm_edit", self.edit)], [message("Done")]])
        session = self.session(adapter)
        session.grant_provider_consent()
        session.confirm_edit(self.edit)
        session.user_message("Actually, change my request.")
        self.assertTrue(session.run()["ok"])
        result = json.loads(adapter.requests[1][0][-1]["output"])
        self.assertEqual(result["error"]["code"], "INVALID_ARGUMENTS")
        self.assertEqual(session.tools.invoke("render_gain_preview", json.dumps(self.edit))["error"]["code"], "CONFIRMATION_REQUIRED")

    def test_proposal_validates_without_authorizing_render(self):
        tools = ProjectTools(self.project_dir)
        proposal = {"project_id": self.project["project_id"], "stem_id": self.edit["stem_id"],
                    "start_seconds": "0.002", "end_seconds": "0.015", "gain_db": -20}
        result = tools.invoke("propose_gain_edit", json.dumps(proposal))
        self.assertTrue(result["ok"])
        self.assertEqual(result["data"]["edit"], self.edit)
        self.assertEqual(tools.invoke("render_gain_preview", json.dumps(self.edit))["error"]["code"], "CONFIRMATION_REQUIRED")
        for changes in ({"stem_id": "unknown"}, {"start_seconds": "-1"}, {"end_seconds": "0.003"}, {"gain_db": 30}):
            result = tools.invoke("propose_gain_edit", json.dumps(dict(proposal, **changes)))
            self.assertEqual(result["error"]["code"], "INVALID_PROPOSAL")
            self.assertTrue(result["error"]["remedy"])
        self.project["protected_regions"] = [{"stem_id": None, "start_frame": 10, "end_frame": 20}]
        (self.project_dir / "project.json").write_text(json.dumps(self.project), encoding="utf-8")
        result = tools.invoke("propose_gain_edit", json.dumps(proposal))
        self.assertEqual(result["error"]["code"], "INVALID_PROPOSAL")
        self.assertIn("protected", result["error"]["message"])
        self.assertFalse((self.project_dir / "renders").exists())

    def test_failed_later_proposal_does_not_expose_obsolete_edit(self):
        args = {"project_id": self.project["project_id"], "stem_id": self.edit["stem_id"],
                "start_seconds": "0.002", "end_seconds": "0.015", "gain_db": -2}
        adapter = FakeAdapter([[call("good", "propose_gain_edit", args)],
                               [call("bad", "propose_gain_edit", dict(args, end_seconds="999"))],
                               [message("Please choose a valid range.")]])
        session = self.session(adapter); session.grant_provider_consent(); session.user_message("Change the vocal")
        result = session.run()
        self.assertTrue(result["ok"])
        self.assertTrue(result["proposal_discarded"])
        self.assertNotIn("proposal", result)
        self.assertEqual(json.loads(adapter.requests[-1][0][-1]["output"])["error"]["code"], "INVALID_PROPOSAL")

    def test_proposal_survives_model_and_tool_limits(self):
        args = {"project_id": self.project["project_id"], "stem_id": self.edit["stem_id"],
                "start_seconds": "0.002", "end_seconds": "0.015", "gain_db": -2}
        for limit in ("model", "tool"):
            with self.subTest(limit=limit):
                outputs = [[call("good", "propose_gain_edit", args)]]
                if limit == "tool": outputs.append([call("next", "inspect_project", {"project_id": self.project["project_id"]})])
                adapter = FakeAdapter(outputs)
                session = self.session(adapter, **({"max_model_calls": 1} if limit == "model" else {"max_tool_calls": 1}))
                session.grant_provider_consent(); session.user_message("Change the vocal")
                result = session.run()
                self.assertEqual(result["error"]["code"], "STEP_LIMIT")
                self.assertEqual(result["proposal"]["edit"]["start_frame"], 2)
                self.assertFalse((self.project_dir / "renders").exists())
        adapter = FakeAdapter([[call("good", "propose_gain_edit", args)],
                               [call("blocked", "propose_gain_edit", dict(args, end_seconds="0.020"))]])
        session = self.session(adapter, max_tool_calls=1)
        session.grant_provider_consent(); session.user_message("Change the vocal")
        result = session.run()
        self.assertEqual(result["error"]["code"], "STEP_LIMIT")
        self.assertTrue(result["proposal_discarded"])
        self.assertNotIn("proposal", result)

    def test_proposal_and_discard_state_survive_provider_and_history_stops(self):
        args = {"project_id": self.project["project_id"], "stem_id": self.edit["stem_id"],
                "start_seconds": "0.002", "end_seconds": "0.015", "gain_db": -2}
        stops = (
            ("provider error", ProviderError("PROVIDER_ERROR", "Unavailable", "Retry"), "PROVIDER_ERROR"),
            ("provider history", ProviderError("HISTORY_LIMIT", "Too long", "Retry"), "HISTORY_LIMIT"),
            ("incomplete", [], "PROVIDER_INCOMPLETE"),
            ("invalid serialization", ValueError("bad output"), "PROVIDER_INCOMPLETE"),
            ("unexpected error", RuntimeError("unavailable"), "PROVIDER_ERROR"),
            ("local history", None, "HISTORY_LIMIT"),
        )
        for label, failure, code in stops:
            for discarded in (False, True):
                with self.subTest(stop=label, later_proposal_failed=discarded):
                    outputs = [[call("good", "propose_gain_edit", args)]]
                    if discarded:
                        outputs.append([call("bad", "propose_gain_edit", dict(args, end_seconds="999"))])
                    if failure is not None:
                        outputs.append(failure)
                    adapter = FakeAdapter(outputs)
                    session = self.session(adapter)
                    session.grant_provider_consent(); session.user_message("Change the vocal")
                    invoke = session.tools.invoke
                    def limit_after_proposal(name, raw, **kwargs):
                        result = invoke(name, raw, **kwargs)
                        if failure is None and name == "propose_gain_edit" and result["ok"] != discarded:
                            session.max_history_bytes = 1
                        return result
                    with patch.object(session.tools, "invoke", side_effect=limit_after_proposal):
                        result = session.run()
                    self.assertFalse(result["ok"])
                    self.assertEqual(result["error"]["code"], code)
                    if discarded:
                        self.assertTrue(result["proposal_discarded"])
                        self.assertNotIn("proposal", result)
                    else:
                        self.assertEqual(result["proposal"]["edit"]["start_frame"], 2)
                        self.assertNotIn("proposal_discarded", result)
                    self.assertFalse((self.project_dir / "renders").exists())

    def test_schema_rejects_unknown_paths_nonfinite_and_bad_types(self):
        for raw in ('{"project_id":"x","path":"/secret"}', '{"project_id":true}',
                    '{"project_id":"x","project_id":"y"}', '{"project_id": NaN}', '[]'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                validate_arguments("inspect_project", raw)
        for gain in (True, float("nan"), 10 ** 1000):
            bad = dict(self.edit, gain_db=gain)
            with self.subTest(gain=str(gain)[:20]), self.assertRaises(ValueError):
                validate_arguments("render_gain_preview", json.dumps(bad))
        tools = ProjectTools(self.project_dir)
        response = tools.invoke("inspect_project", json.dumps({"project_id": "other"}))
        self.assertEqual(response["error"]["code"], "PROJECT_NOT_FOUND")
        self.source.write_bytes(self.source.read_bytes() + b"x")
        response = tools.invoke("inspect_project", json.dumps({"project_id": self.project["project_id"]}))
        self.assertEqual(response["error"]["code"], "SOURCE_CHANGED")

    def test_decimal_time_conversion(self):
        self.assertEqual(seconds_to_frame("0.0005", 1000), 1)
        self.assertEqual(seconds_to_frame("0.0004999999999999999", 1000), 0)
        self.assertEqual(seconds_to_frame("12.3", 48000), 590400)
        for value in ("nan", "-1", "infinity", "not a time"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                seconds_to_frame(value, 48000)

    def test_failed_verification_contains_report_and_render_for_retry(self):
        tools = ProjectTools(self.project_dir)
        tools.confirm(self.edit)
        report = {"status": "failed", "checks": {"example": {"status": "failed"}}}
        with patch("mix_revision.tools.verify_preview", return_value=report):
            result = tools.invoke("render_gain_preview", json.dumps(self.edit))
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "VERIFICATION_FAILED")
        self.assertEqual(result["report"], report)
        self.assertTrue(result["render"]["render_id"])
        self.assertTrue(tools.invoke("verify_preview", json.dumps({"project_id": self.project["project_id"],
                            "render_id": result["render"]["render_id"]}))["ok"])

    def test_unexpected_verification_error_keeps_render_available(self):
        tools = ProjectTools(self.project_dir)
        tools.confirm(self.edit)
        trace = []
        with patch.object(tools, "_verify", side_effect=RuntimeError("private detail")):
            result = tools.invoke("render_gain_preview", json.dumps(self.edit),
                                  automatic_trace=lambda stage, data: trace.append((stage, data)))
        self.assertEqual(result["error"]["code"], "VERIFICATION_UNAVAILABLE")
        self.assertNotIn("private detail", json.dumps(result))
        self.assertTrue((self.project_dir / "renders" / result["render"]["render_id"]).is_dir())
        self.assertEqual([stage for stage, _ in trace], ["call", "result"])

    def test_missing_render_error_has_no_local_paths_in_trace_or_provider_history(self):
        missing = "00000000-0000-4000-8000-000000000000"
        adapter = FakeAdapter([[call("missing", "verify_preview", {"project_id": self.project["project_id"], "render_id": missing})],
                               [message("The render was not found.")]])
        session = self.session(adapter)
        session.user_message("Check this render.")
        session.grant_provider_consent()
        self.assertTrue(session.run()["ok"])
        stored = next(e["data"]["result"] for e in session.events() if e["kind"] == "tool_result")
        sent = json.loads(adapter.requests[1][0][-1]["output"])
        self.assertEqual(stored["error"]["code"], "RENDER_NOT_FOUND")
        self.assertEqual(sent, stored)
        self.assertNotIn(self.root.name, stored["error"]["message"])
        self.assertNotIn(self.root.name, json.dumps(session.events()))
        self.assertNotIn(self.root.name, json.dumps(adapter.requests))

    def test_failed_verification_report_does_not_expose_source_path(self):
        tools = ProjectTools(self.project_dir)
        tools.confirm(self.edit)
        rendered = tools.invoke("render_gain_preview", json.dumps(self.edit))
        render_id = rendered["data"]["render"]["render_id"]
        self.source.unlink()
        adapter = FakeAdapter([[call("verify", "verify_preview", {"project_id": self.project["project_id"], "render_id": render_id})],
                               [message("The source is missing.")]])
        session = self.session(adapter)
        session.user_message("Check the render.")
        session.grant_provider_consent()
        self.assertTrue(session.run()["ok"])
        result = json.loads(adapter.requests[1][0][-1]["output"])
        self.assertEqual(result["error"]["code"], "VERIFICATION_FAILED")
        self.assertEqual(result["report"]["checks"]["sources"]["status"], "failed")
        self.assertIn("voice.wav", result["report"]["checks"]["sources"]["reason"])
        self.assertNotIn(self.root.name, json.dumps(result))
        self.assertNotIn(self.root.name, json.dumps(session.events()))

    def test_missing_artifact_report_does_not_expose_project_path(self):
        tools = ProjectTools(self.project_dir)
        tools.confirm(self.edit)
        rendered = tools.invoke("render_gain_preview", json.dumps(self.edit))
        render_id = rendered["data"]["render"]["render_id"]
        (self.project_dir / "renders" / render_id / "preview.wav").unlink()
        result = tools.invoke("verify_preview", json.dumps({"project_id": self.project["project_id"], "render_id": render_id}))
        self.assertEqual(result["error"]["code"], "VERIFICATION_FAILED")
        self.assertEqual(result["report"]["checks"]["artifacts"]["status"], "failed")
        self.assertIn("preview.wav", result["report"]["checks"]["artifacts"]["reason"])
        self.assertNotIn(self.root.name, json.dumps(result))

    def test_render_and_report_errors_do_not_expose_paths(self):
        from mix_revision.verify import VerificationError
        tools = ProjectTools(self.project_dir)
        tools.confirm(self.edit)
        with patch("mix_revision.tools.render_gain_preview", side_effect=RenderError("RENDER_FAILED", str(self.project_dir))):
            result = tools.invoke("render_gain_preview", json.dumps(self.edit))
        self.assertEqual(result["error"]["code"], "RENDER_FAILED")
        self.assertNotIn(self.root.name, json.dumps(result))
        with patch("mix_revision.tools.verify_preview", side_effect=VerificationError("REPORT_FAILED", str(self.project_dir))):
            result = tools.invoke("verify_preview", json.dumps({"project_id": self.project["project_id"], "render_id": "r"}))
        self.assertEqual(result["error"]["code"], "REPORT_FAILED")
        self.assertNotIn(self.root.name, json.dumps(result))

    def test_confirmed_protected_overlap_still_fails(self):
        self.project["protected_regions"] = [{"stem_id": None, "start_frame": 5, "end_frame": 7}]
        (self.project_dir / "project.json").write_text(json.dumps(self.project), encoding="utf-8")
        tools = ProjectTools(self.project_dir)
        tools.confirm(self.edit)
        result = tools.invoke("render_gain_preview", json.dumps(self.edit))
        self.assertEqual(result["error"]["code"], "PROTECTED_OVERLAP")
        self.assertFalse((self.project_dir / "renders").exists())

    def test_project_change_between_confirmation_check_and_render_is_rejected(self):
        from mix_revision import tools as tool_module
        tools = ProjectTools(self.project_dir)
        tools.confirm(self.edit)
        original = tool_module.render_gain_preview
        def changed(*args, **kwargs):
            self.project["protected_regions"] = [{"stem_id": None, "start_frame": 20, "end_frame": 22}]
            (self.project_dir / "project.json").write_text(json.dumps(self.project), encoding="utf-8")
            return original(*args, **kwargs)
        with patch("mix_revision.tools.render_gain_preview", side_effect=changed):
            result = tools.invoke("render_gain_preview", json.dumps(self.edit))
        self.assertEqual(result["error"]["code"], "STALE_PROJECT")
        self.assertFalse((self.project_dir / "renders").exists())

    def test_resume_requires_consent_and_interrupted_tools_are_not_reexecuted(self):
        adapter = FakeAdapter([[message("Resumed.")]])
        session = self.session(adapter)
        session.user_message("Make an edit")
        pending = call("pending", "render_gain_preview", self.edit)
        session._append("tool_call", {"call_id": "pending", "name": pending["name"], "arguments": pending["arguments"]}, pending)
        session_id = session.session_id
        resumed = self.session(adapter, session_id=session_id)
        self.assertEqual(resumed.run()["error"]["code"], "CONSENT_REQUIRED")
        resumed.grant_provider_consent()
        self.assertTrue(resumed.run()["ok"])
        result = json.loads(adapter.requests[0][0][-1]["output"])
        self.assertEqual(result["error"]["code"], "INTERRUPTED")
        self.assertFalse((self.project_dir / "renders").exists())

    def test_resume_with_missing_source_gives_clear_error_and_preserves_session(self):
        adapter = FakeAdapter([])
        session = self.session(adapter)
        session.user_message("Keep this conversation.")
        session_id, db_path = session.session_id, session.path
        session.close()
        db_before = db_path.read_bytes()
        source_bytes = self.source.read_bytes()
        self.source.unlink()
        with self.assertRaisesRegex(SessionError, "Restore missing or inaccessible stems"):
            Session(self.project_dir, adapter, session_id=session_id)
        self.assertEqual(db_path.read_bytes(), db_before)
        self.source.write_bytes(source_bytes)
        resumed = self.session(adapter, session_id=session_id)
        self.assertTrue(any(e["data"].get("text") == "Keep this conversation." for e in resumed.events()))
        with patch("mix_revision.orchestration._aliases_source", return_value=True):
            with self.assertRaisesRegex(SessionError, "must not alias"):
                Session(self.project_dir, adapter, session_id=session_id)
        with patch("mix_revision.orchestration._aliases_source", side_effect=PermissionError("source inaccessible")):
            with self.assertRaisesRegex(SessionError, "Restore missing or inaccessible stems"):
                Session(self.project_dir, adapter, session_id=session_id)

    def test_interrupted_automatic_verification_can_be_retried(self):
        adapter = FakeAdapter([[call("render", "render_gain_preview", self.edit)], [message("Please retry verification.")]])
        session = self.session(adapter)
        session.user_message("Lower the voice.")
        session.confirm_edit(self.edit)
        session.grant_provider_consent()
        with patch.object(session.tools, "_verify", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            session.run()
        resumed = self.session(adapter, session_id=session.session_id)
        resumed.grant_provider_consent()
        self.assertTrue(resumed.run()["ok"])
        interrupted = json.loads(adapter.requests[-1][0][-1]["output"])
        render_id = interrupted["render"]["render_id"]
        self.assertEqual(interrupted["render"]["status"], "unverified")
        inspection = resumed.tools.invoke("inspect_project", json.dumps({"project_id": self.project["project_id"]}))
        self.assertIn({"render_id": render_id, "status": "unverified"}, inspection["data"]["renders"])
        verified = resumed.tools.invoke("verify_preview", json.dumps({"project_id": self.project["project_id"], "render_id": render_id}))
        self.assertTrue(verified["ok"])

    def test_provider_failure_and_history_limit_keep_history(self):
        adapter = FakeAdapter([ProviderError("HISTORY_LIMIT", "Too long.", "Start a new conversation."), [message("Recovered")]])
        session = self.session(adapter)
        session.user_message("One")
        session.grant_provider_consent()
        self.assertEqual(session.run()["error"]["code"], "HISTORY_LIMIT")
        self.assertTrue(session.run()["ok"])
        self.assertEqual(adapter.requests[0][0], adapter.requests[1][0])
        self.assertEqual([e["kind"] for e in session.events()].count("error"), 1)

    def test_local_history_limit_stops_without_call_or_truncation(self):
        adapter = FakeAdapter([])
        session = self.session(adapter, max_history_bytes=100)
        session.user_message("This message must remain in the full history.")
        session.grant_provider_consent()
        result = session.run()
        self.assertEqual(result["error"]["code"], "HISTORY_LIMIT")
        self.assertEqual(adapter.requests, [])
        self.assertIn("This message must remain in the full history.", json.dumps(session._history()))

    def test_tool_limit_closes_every_model_call(self):
        args = {"project_id": self.project["project_id"]}
        adapter = FakeAdapter([[call("1", "inspect_project", args), call("2", "inspect_project", args)]])
        session = self.session(adapter, max_tool_calls=1)
        session.user_message("Inspect")
        session.grant_provider_consent()
        self.assertEqual(session.run()["error"]["code"], "STEP_LIMIT")
        results = [e for e in session.events() if e["kind"] == "tool_result"]
        self.assertEqual(len(results), 2)
        self.assertEqual(results[-1]["data"]["result"]["error"]["code"], "STEP_LIMIT")


class OpenAIAdapterTests(unittest.TestCase):
    def test_stateless_full_history_request_and_response(self):
        adapter = OpenAIResponsesAdapter(api_key="secret", model="example")
        response = io.BytesIO(json.dumps({"status": "completed", "output": [message("ok")]}).encode())
        history = [{"role": "developer", "content": "rules"}, {"role": "user", "content": "hello"}]
        with patch("mix_revision.llm.request.urlopen", return_value=response) as send:
            output = adapter.complete(history, [])
        req = send.call_args.args[0]
        body = json.loads(req.data)
        self.assertEqual(body["input"], history)
        self.assertIs(body["store"], False)
        self.assertNotIn("secret", req.data.decode())
        self.assertEqual(output[0]["content"][0]["text"], "ok")

    def test_context_error_is_recoverable_and_does_not_echo_secret(self):
        adapter = OpenAIResponsesAdapter(api_key="secret", model="example")
        body = io.BytesIO(b'{"error":{"code":"context_length_exceeded","message":"secret"}}')
        exc = HTTPError("https://example.test", 400, "bad request", {}, body)
        with patch("mix_revision.llm.request.urlopen", side_effect=exc), self.assertRaises(ProviderError) as caught:
            adapter.complete([], [])
        self.assertEqual(caught.exception.code, "HISTORY_LIMIT")
        self.assertNotIn("secret", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
