import hashlib
import json
import math
import os
from pathlib import Path
import stat
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mix_revision.project import create_project
from mix_revision.render import _gain_multiplier, render_gain_preview
from mix_revision.verify import VerificationError, _digest, _regular_file, report_is_current, verify_preview


class VerificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source.wav"
        with wave.open(str(self.source), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(1000)
            output.writeframes(struct.pack("<h", 8192) * 30)
        self.project_dir = self.root / "project"
        self.project = create_project(self.project_dir, [self.source], alignment_confirmed=True, no_protected_regions=True)
        self.project["protected_regions"] = [{"stem_id": None, "start_frame": 20, "end_frame": 25}]
        (self.project_dir / "project.json").write_text(json.dumps(self.project), encoding="utf-8")
        self.render = render_gain_preview(self.project_dir, project_revision=self.project["revision_id"],
            stem_id=self.project["stems"][0]["id"], start_frame=2, end_frame=15, gain_db=-20)
        self.folder = self.project_dir / "renders" / self.render["render_id"]

    def verify(self):
        return verify_preview(self.project_dir, self.render["render_id"])

    def corrupt(self, name, frame, value, bits, update_hash=True):
        path = self.folder / name
        data = bytearray(path.read_bytes())
        channels = 1 if name == "edited-stem.wav" else 2
        struct.pack_into("<d" if bits == 64 else "<f", data, 56 + frame * channels * (bits // 8), value)
        path.write_bytes(data)
        if update_hash:
            self.render["artifacts"][name]["sha256"] = hashlib.sha256(data).hexdigest()
            (self.folder / "render.json").write_text(json.dumps(self.render), encoding="utf-8")

    def test_pass_and_report_binding(self):
        original = self.source.read_bytes()
        report = self.verify()
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["checks"]["edited_stem"]["max_deviation"], 0)
        self.assertEqual(report["checks"]["peaks"]["reference_max"], 0.25)
        self.assertTrue(report_is_current(self.project_dir, report))
        self.assertEqual(json.loads((self.project_dir / "reports" / (report["report_id"] + ".json")).read_text()), report)
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(json.loads((self.folder / "render.json").read_text())["status"], "unverified")
        self.corrupt("preview.wav", 6, 0.0, 32, update_hash=False)
        self.assertFalse(report_is_current(self.project_dir, report))

    def test_corrupt_audio_even_with_updated_hash_is_detected(self):
        self.corrupt("preview.wav", 6, 0.7, 32)
        report = self.verify()
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["checks"]["artifacts"]["status"], "passed")
        self.assertEqual(report["checks"]["preview_mix"]["failed_frame_ranges"], [[6, 7]])
        self.assertGreater(report["checks"]["preview_mix"]["max_deviation"], 0.1)
        self.assertFalse(report_is_current(self.project_dir, report))

    def test_untouched_protected_and_nonfinite_samples(self):
        self.corrupt("edited-stem.wav", 22, math.nan, 64)
        report = self.verify()
        for name in ("edited_stem", "untouched", "protected_samples"):
            self.assertEqual(report["checks"][name]["status"], "failed")
            self.assertEqual(report["checks"][name]["failed_frame_ranges"], [[22, 23]])
            self.assertEqual(report["checks"][name]["nonfinite_samples"], 1)

    def test_source_changed_and_missing_artifact_are_fail_closed(self):
        self.source.write_bytes(self.source.read_bytes() + b"x")
        report = self.verify()
        self.assertEqual(report["checks"]["sources"]["status"], "failed")
        self.assertEqual(report["checks"]["preview_mix"]["status"], "skipped")
        self.assertIn("reason", report["checks"]["preview_mix"])
        self.assertFalse(report_is_current(self.project_dir, report))

    def test_missing_artifact_and_invalid_shape(self):
        (self.folder / "preview.wav").unlink()
        self.assertEqual(self.verify()["checks"]["artifacts"]["status"], "failed")

    def test_malformed_audio_even_with_updated_hash(self):
        path = self.folder / "preview.wav"
        data = path.read_bytes()[:-4]
        path.write_bytes(data)
        self.render["artifacts"]["preview.wav"]["sha256"] = hashlib.sha256(data).hexdigest()
        (self.folder / "render.json").write_text(json.dumps(self.render), encoding="utf-8")
        report = self.verify()
        self.assertEqual(report["checks"]["artifacts"]["status"], "passed")
        self.assertEqual(report["checks"]["format"]["status"], "failed")
        self.assertEqual(report["status"], "failed")

    def test_reference_corruption_and_source_freshness(self):
        report = self.verify()
        self.source.write_bytes(self.source.read_bytes() + b"x")
        self.assertFalse(report_is_current(self.project_dir, report))
        self.source.write_bytes(self.source.read_bytes()[:-1])
        self.corrupt("reference.wav", 8, -0.5, 32)
        report = self.verify()
        self.assertEqual(report["checks"]["reference_mix"]["failed_frame_ranges"], [[8, 9]])

    def test_pre_rounding_peak_is_recomputed(self):
        self.render["edit"]["gain_db"] = 14.0
        self.render["parameter_sha256"] = _digest(self.project["project_id"], self.project["revision_id"], self.render["edit"])
        self.render["envelope"]["multiplier"] = _gain_multiplier(14.0)
        (self.folder / "render.json").write_text(json.dumps(self.render), encoding="utf-8")
        report = self.verify()
        self.assertEqual(report["checks"]["peaks"]["status"], "failed")
        self.assertGreater(report["checks"]["peaks"]["preview_max"], 1.0)
        self.assertLessEqual(report["checks"]["peaks"]["reference_max"], 1.0)

    def test_stereo_24bit_and_noop(self):
        source = self.root / "stereo.wav"
        with wave.open(str(source), "wb") as output:
            output.setnchannels(2)
            output.setsampwidth(3)
            output.setframerate(1000)
            output.writeframes((int(2097152).to_bytes(3, "little", signed=True) +
                                int(-2097152).to_bytes(3, "little", signed=True)) * 30)
        directory = self.root / "stereo-project"
        project = create_project(directory, [source], alignment_confirmed=True, no_protected_regions=True)
        result = render_gain_preview(directory, project_revision=project["revision_id"], stem_id=project["stems"][0]["id"],
                                     start_frame=0, end_frame=11, gain_db=0)
        report = verify_preview(directory, result["render_id"])
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["checks"]["peaks"]["preview_max"], 0.25)

    def test_tampered_parameters_and_protected_overlap(self):
        self.render["edit"]["gain_db"] = -10
        (self.folder / "render.json").write_text(json.dumps(self.render), encoding="utf-8")
        self.assertEqual(self.verify()["checks"]["parameters"]["status"], "failed")
        self.render["edit"]["gain_db"] = -20
        self.render["edit"]["end_frame"] = 21
        self.render["parameter_sha256"] = _digest(self.project["project_id"], self.project["revision_id"], self.render["edit"])
        (self.folder / "render.json").write_text(json.dumps(self.render), encoding="utf-8")
        self.assertEqual(self.verify()["checks"]["protection"]["status"], "failed")

    def test_digest_vectors(self):
        edit = {"stem_id": "v", "start_frame": 0, "end_frame": 48000, "gain_db": -2.0}
        self.assertEqual(_digest("p", "r1", edit), "ffc72a035aa91f60bda40f2711f19ab9fbc23b5856979bc0890d9e74f385e010")
        edit["gain_db"] = -0.0
        a = _digest("é", "r", edit)
        edit["gain_db"] = 0.0
        self.assertEqual(a, _digest("é", "r", edit))

    def test_binding_rechecked_during_run_and_report_failure(self):
        from mix_revision import verify
        real_hash = verify._hash_file
        calls = 0
        def changing(path):
            nonlocal calls
            result = real_hash(path)
            if Path(path) == Path(self.project["stems"][0]["source_path"]):
                calls += 1
                if calls == 2:
                    return "changed"
            return result
        with patch("mix_revision.verify._hash_file", side_effect=changing):
            self.assertEqual(self.verify()["checks"]["bindings"]["status"], "failed")
        with patch("mix_revision.verify._publish_manifest", side_effect=OSError("storage unavailable")):
            with self.assertRaises(VerificationError):
                self.verify()
        self.assertFalse(list((self.project_dir / "reports").glob("*.partial")))

    def test_linked_manifests_and_artifacts_invalidate_reports(self):
        report = self.verify()
        paths = [self.folder / "render.json", self.project_dir / "project.json"]
        paths.extend(self.folder / name for name in ("reference.wav", "preview.wav", "edited-stem.wav"))
        for path in paths:
            with self.subTest(path=path.name):
                original = path.read_bytes()
                target = self.root / (path.name + ".copy")
                target.write_bytes(original)
                path.unlink()
                try:
                    try:
                        path.symlink_to(target)
                    except OSError as exc:
                        self.skipTest(f"File symlinks unavailable: {exc}")
                    self.assertFalse(report_is_current(self.project_dir, report))
                    if path.name == "render.json":
                        with self.assertRaises(VerificationError):
                            self.verify()
                    else:
                        result = self.verify()
                        check = "project" if path.name == "project.json" else "artifacts"
                        self.assertEqual(result["checks"][check]["status"], "failed")
                        self.assertEqual(result["status"], "failed")
                finally:
                    path.unlink(missing_ok=True)
                    path.write_bytes(original)
                    target.unlink(missing_ok=True)
        self.assertTrue(report_is_current(self.project_dir, report))

    def test_hard_link_to_source_is_rejected(self):
        path = self.folder / "preview.wav"
        path.unlink()
        try:
            os.link(self.source, path)
        except OSError as exc:
            self.skipTest(f"Hard links unavailable: {exc}")
        report = self.verify()
        self.assertEqual(report["checks"]["artifacts"]["status"], "failed")
        self.assertIn("aliases an original source", report["checks"]["artifacts"]["reason"])
        with patch("mix_revision.verify._has_file_identity", return_value=False):
            report = self.verify()
        self.assertEqual(report["checks"]["artifacts"]["status"], "failed")

    def test_missing_file_identity_accepts_distinct_valid_files(self):
        with patch("mix_revision.verify._has_file_identity", return_value=False), \
             patch("mix_revision.verify.os.path.samefile", return_value=True) as samefile:
            report = self.verify()
            self.assertEqual(report["status"], "passed")
            self.assertTrue(report_is_current(self.project_dir, report))
            samefile.assert_not_called()

    def test_missing_file_identity_rejects_identical_source_bytes(self):
        path = self.folder / "preview.wav"
        path.write_bytes(self.source.read_bytes())
        with patch("mix_revision.verify._has_file_identity", return_value=False):
            report = self.verify()
        self.assertEqual(report["checks"]["artifacts"]["status"], "failed")
        self.assertIn("aliases an original source", report["checks"]["artifacts"]["reason"])

    def test_regular_file_rejects_windows_reparse_attribute(self):
        class ReparseFile:
            name = "preview.wav"
            def lstat(self):
                return SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=0x400)
        with self.assertRaisesRegex(OSError, "reparse point"):
            _regular_file(ReparseFile())

    def test_file_replaced_by_link_during_verification_fails_binding(self):
        from mix_revision import verify
        path = self.folder / "edited-stem.wav"
        target = self.root / "evidence-copy.wav"
        target.write_bytes(path.read_bytes())
        probe = self.root / "symlink-probe"
        try:
            probe.symlink_to(target)
        except OSError as exc:
            self.skipTest(f"File symlinks unavailable: {exc}")
        probe.unlink()
        real_hash = verify._hash_file
        replaced = False
        def changing(file):
            nonlocal replaced
            result = real_hash(file)
            if Path(file).resolve() == path.resolve() and not replaced:
                path.unlink()
                try:
                    path.symlink_to(target)
                except OSError:
                    path.write_bytes(target.read_bytes())
                    raise
                replaced = True
            return result
        with patch("mix_revision.verify._hash_file", side_effect=changing):
            result = self.verify()
        self.assertTrue(replaced)
        self.assertEqual(result["checks"]["bindings"]["status"], "failed")
        self.assertEqual(result["status"], "failed")

    def test_file_replaced_by_link_during_freshness_check(self):
        from mix_revision import verify
        report = self.verify()
        path = self.folder / "edited-stem.wav"
        target = self.root / "evidence-copy.wav"
        target.write_bytes(path.read_bytes())
        probe = self.root / "symlink-probe"
        try:
            probe.symlink_to(target)
        except OSError as exc:
            self.skipTest(f"File symlinks unavailable: {exc}")
        probe.unlink()
        real_hash = verify._hash_file
        def changing(file):
            result = real_hash(file)
            if Path(file).resolve() == path.resolve():
                path.unlink()
                path.symlink_to(target)
            return result
        with patch("mix_revision.verify._hash_file", side_effect=changing):
            self.assertFalse(report_is_current(self.project_dir, report))

    def test_invalid_render_id_does_not_create_report(self):
        with self.assertRaises(VerificationError):
            verify_preview(self.project_dir, "../project.json")
        self.assertFalse((self.project_dir / "reports").exists())


if __name__ == "__main__":
    unittest.main()
