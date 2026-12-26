import hashlib
import json
import math
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mix_revision.project import create_project
from mix_revision.render import RenderError, render_eq_preview
from mix_revision.tools import ProjectTools
from mix_revision.verify import report_is_current, verify_preview


class RegionalEQTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "test-tone.wav"
        with wave.open(str(self.source), "wb") as output:
            output.setnchannels(2); output.setsampwidth(2); output.setframerate(1000)
            samples = []
            for frame in range(400):
                x = round(4000 * math.sin(2 * math.pi * 125 * frame / 1000))
                samples.extend((x, 0))
            output.writeframes(struct.pack("<" + "h" * len(samples), *samples))
        self.root_project = self.root / "project"
        self.project = create_project(self.root_project, [self.source], alignment_confirmed=True, no_protected_regions=True)
        self.args = {"project_id": self.project["project_id"], "project_revision": self.project["revision_id"],
                     "stem_id": self.project["stems"][0]["id"], "start_frame": 20, "end_frame": 300,
                     "gain_db": -6.0, "frequency_hz": 125.0}

    def render(self, **changes):
        args = dict(self.args, **changes); args.pop("project_id")
        return render_eq_preview(self.root_project, **args)

    def test_eq_attenuates_frequency_and_preserves_untouched_frames_and_channels(self):
        source_before = self.source.read_bytes()
        result = self.render()
        directory = self.root_project / "renders" / result["render_id"]
        data = (directory / "edited-stem.wav").read_bytes()[56:]
        values = [v[0] for v in struct.iter_unpack("<d", data)]
        original = list(struct.unpack("<" + "h" * 800, source_before[44:]))
        for frame in list(range(20)) + list(range(300, 400)):
            self.assertEqual(values[frame * 2], original[frame * 2] / 32768)
        self.assertTrue(all(values[frame * 2 + 1] == 0 for frame in range(400)))
        self.assertLess(abs(values[200 * 2 + 2]), abs(original[200 * 2 + 2] / 32768) * 0.6)
        report = verify_preview(self.root_project, result["render_id"])
        self.assertEqual(report["status"], "passed")
        self.assertTrue(report_is_current(self.root_project, report))
        self.assertEqual(self.source.read_bytes(), source_before)

    def test_zero_gain_is_noop_and_validation_fails_closed(self):
        result = self.render(gain_db=0)
        folder = self.root_project / "renders" / result["render_id"]
        self.assertEqual((folder / "reference.wav").read_bytes(), (folder / "preview.wav").read_bytes())
        self.assertEqual(verify_preview(self.root_project, result["render_id"])["status"], "passed")
        for changes in ({"frequency_hz": None}, {"frequency_hz": 500}, {"frequency_hz": float("nan")}, {"gain_db": 13}):
            with self.subTest(changes=changes), self.assertRaises(RenderError):
                self.render(**changes)

    def test_eq_protection_and_parameters_are_bound(self):
        self.project["protected_regions"] = [{"stem_id": None, "start_frame": 300, "end_frame": 320}]
        (self.root_project / "project.json").write_text(json.dumps(self.project), encoding="utf-8")
        self.assertEqual(self.render()["status"], "unverified")
        with self.assertRaises(RenderError) as error:
            self.render(end_frame=301)
        self.assertEqual(error.exception.code, "PROTECTED_OVERLAP")
        tools = ProjectTools(self.root_project)
        tools.confirm(self.args)
        wrong = dict(self.args, frequency_hz=126)
        self.assertEqual(tools.invoke("render_eq_preview", json.dumps(wrong))["error"]["code"], "CONFIRMATION_REQUIRED")
        tools.confirm(self.args)
        rendered = tools.invoke("render_eq_preview", json.dumps(self.args))
        self.assertTrue(rendered["ok"])
        self.assertEqual(rendered["data"]["verification"]["data"]["status"], "passed")

    def test_corrupt_eq_evidence_even_with_new_hash_fails_independent_verification(self):
        result = self.render()
        folder = self.root_project / "renders" / result["render_id"]
        path = folder / "edited-stem.wav"
        data = bytearray(path.read_bytes()); struct.pack_into("<d", data, 56 + 100 * 16, 0.5); path.write_bytes(data)
        result["artifacts"]["edited-stem.wav"]["sha256"] = hashlib.sha256(data).hexdigest()
        (folder / "render.json").write_text(json.dumps(result), encoding="utf-8")
        report = verify_preview(self.root_project, result["render_id"])
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["checks"]["edited_stem"]["failed_frame_ranges"], [[100, 101]])

    def test_eq_peak_rejection_and_low_frequency_verification(self):
        loud = self.root / "loud.wav"
        with wave.open(str(loud), "wb") as output:
            output.setnchannels(1); output.setsampwidth(2); output.setframerate(1000)
            samples = [round(28000 * math.sin(2 * math.pi * 125 * frame / 1000)) for frame in range(400)]
            output.writeframes(struct.pack("<" + "h" * len(samples), *samples))
        directory = self.root / "loud-project"
        project = create_project(directory, [loud], alignment_confirmed=True, no_protected_regions=True)
        with self.assertRaises(RenderError) as caught:
            render_eq_preview(directory, project_revision=project["revision_id"], stem_id=project["stems"][0]["id"],
                              start_frame=0, end_frame=350, gain_db=12, frequency_hz=125)
        self.assertEqual(caught.exception.code, "PREVIEW_PEAK_EXCEEDED")
        self.assertEqual(list((directory / "renders").iterdir()), [])

        low = self.root / "low.wav"
        with wave.open(str(low), "wb") as output:
            output.setnchannels(1); output.setsampwidth(2); output.setframerate(48000)
            output.writeframes(struct.pack("<h", 2000) * 24000)
        directory = self.root / "low-project"
        project = create_project(directory, [low], alignment_confirmed=True, no_protected_regions=True)
        record = render_eq_preview(directory, project_revision=project["revision_id"], stem_id=project["stems"][0]["id"],
                                   start_frame=0, end_frame=24000, gain_db=-12, frequency_hz=20)
        self.assertEqual(verify_preview(directory, record["render_id"])["status"], "passed")


if __name__ == "__main__":
    unittest.main()
