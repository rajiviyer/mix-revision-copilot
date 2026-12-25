import hashlib
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mix_revision.project import create_project
from mix_revision.render import RenderError, _gain_multiplier, _parameter_digest, render_gain_preview


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.project_dir = self.root / "project"

    def stem(self, name, samples, channels=1, width=2, rate=1000):
        path = self.root / name
        with wave.open(str(path), "wb") as output:
            output.setnchannels(channels)
            output.setsampwidth(width)
            output.setframerate(rate)
            output.writeframes(b"".join(int(v).to_bytes(width, "little", signed=True) for v in samples))
        return path

    def project(self, *paths):
        self.manifest = create_project(self.project_dir, list(paths), alignment_confirmed=True, no_protected_regions=True)
        return self.manifest

    def render(self, **kwargs):
        return render_gain_preview(self.project_dir, project_revision=kwargs.get("revision", self.manifest["revision_id"]),
            stem_id=kwargs.get("stem_id", self.manifest["stems"][0]["id"]), start_frame=kwargs.get("start", 2),
            end_frame=kwargs.get("end", 15), gain_db=kwargs.get("gain", -20.0))

    def samples(self, record, name, bits):
        data = (self.project_dir / "renders" / record["render_id"] / name).read_bytes()
        self.assertEqual(data[:4], b"RIFF")
        self.assertEqual(struct.unpack_from("<I", data, 4)[0], len(data) - 8)
        self.assertEqual(struct.unpack_from("<H", data, 20)[0], 3)
        self.assertEqual(struct.unpack_from("<H", data, 34)[0], bits)
        self.assertEqual(data[48:52], b"data")
        self.assertEqual(struct.unpack_from("<I", data, 52)[0], len(data) - 56)
        return [x[0] for x in struct.iter_unpack("<f" if bits == 32 else "<d", data[56:])]

    def test_regional_gain_stereo_mix_evidence_hashes_and_alignment(self):
        voice = self.stem("voice.wav", [8192] * 18)
        other = self.stem("other.wav", [4096, -4096] * 18, channels=2)
        self.project(voice, other)
        originals = [p.read_bytes() for p in (voice, other)]
        record = self.render()
        self.assertEqual(record["status"], "unverified")
        reference = self.samples(record, "reference.wav", 32)
        preview = self.samples(record, "preview.wav", 32)
        evidence = self.samples(record, "edited-stem.wav", 64)
        self.assertEqual(len(evidence), 18)
        self.assertEqual(len(reference), 36)
        for frame in range(18):
            w = min(1.0, (frame - 2) / 5, (14 - frame) / 5) if 2 <= frame < 15 else 0
            expected = 0.25 * (1 + (0.1 - 1) * w)
            self.assertAlmostEqual(evidence[frame], expected, places=14)
            self.assertEqual(reference[frame * 2:frame * 2 + 2], [0.375, 0.125])
            self.assertAlmostEqual(preview[frame * 2], expected + 0.125, places=7)
            self.assertAlmostEqual(preview[frame * 2 + 1], expected - 0.125, places=7)
        directory = self.project_dir / "renders" / record["render_id"]
        self.assertEqual(json.loads((directory / "render.json").read_text()), record)
        self.assertEqual(record["project_snapshot"], self.manifest)
        self.assertEqual(record["project_manifest_sha256"], hashlib.sha256((self.project_dir / "project.json").read_bytes()).hexdigest())
        for name, artifact in record["artifacts"].items():
            self.assertEqual(hashlib.sha256((directory / name).read_bytes()).hexdigest(), artifact["sha256"])
        self.assertEqual([p.read_bytes() for p in (voice, other)], originals)

    def test_gain_multiplier_and_canonical_parameter_vector(self):
        self.assertEqual(_gain_multiplier(-20.0), 0.1)
        self.assertEqual(_gain_multiplier(20.0), 10.0)
        self.assertEqual(_gain_multiplier(0.0), 1.0)
        self.assertEqual(_parameter_digest("p", "r1", "v", 0, 48000, -2.0),
            "ffc72a035aa91f60bda40f2711f19ab9fbc23b5856979bc0890d9e74f385e010")
        self.assertEqual(_parameter_digest("é", "r", "v", 0, 11, 0.0),
                         _parameter_digest("é", "r", "v", 0, 11, -0.0))

    def test_minimum_length_and_noop(self):
        self.project(self.stem("s.wav", [4096] * 15))
        record = self.render(start=0, end=11, gain=0)
        self.assertEqual(self.samples(record, "reference.wav", 32), self.samples(record, "preview.wav", 32))
        with self.assertRaisesRegex(RenderError, "long enough"):
            self.render(start=0, end=10)

    def test_invalid_inputs_and_stale_revision(self):
        self.project(self.stem("s.wav", [4096] * 18))
        for kwargs, code in [({"revision": "old"}, "STALE_PROJECT"), ({"stem_id": "missing"}, "STEM_NOT_FOUND"),
                             ({"gain": math.nan}, "INVALID_GAIN"), ({"gain": 25}, "INVALID_GAIN"),
                             ({"start": -1}, "INVALID_RANGE"), ({"start": True}, "INVALID_RANGE")]:
            with self.subTest(kwargs=kwargs), self.assertRaises(RenderError) as error:
                self.render(**kwargs)
            self.assertEqual(error.exception.code, code)
        self.assertFalse((self.project_dir / "renders").exists())

    def test_boolean_and_float_schema_versions_are_rejected(self):
        self.project(self.stem("s.wav", [4096] * 18))
        for version in (True, 1.0):
            with self.subTest(version=version):
                self.manifest["schema_version"] = version
                (self.project_dir / "project.json").write_text(json.dumps(self.manifest), encoding="utf-8")
                with self.assertRaises(RenderError) as error:
                    self.render()
                self.assertEqual(error.exception.code, "PROJECT_INVALID")
                self.assertFalse((self.project_dir / "renders").exists())

    @unittest.skipUnless(os.name == "nt", "Windows junctions are only available on Windows")
    def test_windows_junction_for_renders_is_rejected(self):
        self.project(self.stem("s.wav", [4096] * 18))
        outside = self.root / "outside"
        outside.mkdir()
        junction = self.project_dir / "renders"
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
                                capture_output=True, text=True, check=False)
        if result.returncode != 0:
            self.skipTest(f"Cannot create a junction on this filesystem: {result.stderr.strip()}")
        try:
            with self.assertRaises(RenderError) as error:
                self.render()
            self.assertEqual(error.exception.code, "OUTPUT_INVALID")
            self.assertEqual(list(outside.iterdir()), [])
        finally:
            # Remove only the junction itself, never its target or contents.
            os.rmdir(junction)

    @unittest.skipIf(os.name == "nt", "Windows junctions have a separate test")
    def test_symlink_for_renders_is_rejected(self):
        self.project(self.stem("s.wav", [4096] * 18))
        outside = self.root / "outside"
        outside.mkdir()
        (self.project_dir / "renders").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(RenderError) as error:
            self.render()
        self.assertEqual(error.exception.code, "OUTPUT_INVALID")
        self.assertEqual(list(outside.iterdir()), [])

    def test_protected_overlap_and_adjacent_allowed(self):
        self.project(self.stem("s.wav", [4096] * 30))
        self.manifest["protected_regions"] = [{"stem_id": None, "start_frame": 15, "end_frame": 20}]
        (self.project_dir / "project.json").write_text(json.dumps(self.manifest), encoding="utf-8")
        with self.assertRaises(RenderError) as error:
            self.render(start=2, end=16)
        self.assertEqual(error.exception.code, "PROTECTED_OVERLAP")
        self.assertEqual(self.render(start=2, end=15)["status"], "unverified")

    def test_other_stem_protection_does_not_block_selected_stem(self):
        self.project(self.stem("a.wav", [4096] * 18), self.stem("b.wav", [4096] * 18))
        self.manifest["protected_regions"] = [{"stem_id": self.manifest["stems"][1]["id"], "start_frame": 3, "end_frame": 12}]
        (self.project_dir / "project.json").write_text(json.dumps(self.manifest), encoding="utf-8")
        self.assertEqual(self.render()["status"], "unverified")

    def test_common_sample_rates_and_fade_endpoints(self):
        for rate, ramp in ((44100, 221), (48000, 240)):
            with self.subTest(rate=rate), tempfile.TemporaryDirectory() as directory:
                folder = Path(directory)
                source = folder / "s.wav"
                with wave.open(str(source), "wb") as output:
                    output.setnchannels(1)
                    output.setsampwidth(2)
                    output.setframerate(rate)
                    output.writeframes(struct.pack("<h", 8192) * (2 * ramp + 1))
                project_dir = folder / "project"
                manifest = create_project(project_dir, [source], alignment_confirmed=True, no_protected_regions=True)
                result = render_gain_preview(project_dir, project_revision=manifest["revision_id"],
                    stem_id=manifest["stems"][0]["id"], start_frame=0, end_frame=2 * ramp + 1, gain_db=-20)
                evidence = (project_dir / "renders" / result["render_id"] / "edited-stem.wav").read_bytes()[56:]
                samples = [value[0] for value in struct.iter_unpack("<d", evidence)]
                self.assertEqual(result["envelope"]["ramp_frames"], ramp)
                self.assertEqual(samples[0], 0.25)
                self.assertEqual(samples[-1], 0.25)
                self.assertAlmostEqual(samples[ramp], 0.025)

    def test_peaks_reject_reference_before_preview_and_leave_no_render(self):
        self.project(self.stem("a.wav", [24576] * 18), self.stem("b.wav", [24576] * 18))
        with self.assertRaises(RenderError) as error:
            self.render(gain=-20)
        self.assertEqual(error.exception.code, "REFERENCE_PEAK_EXCEEDED")
        self.assertEqual(list((self.project_dir / "renders").iterdir()), [])

    def test_preview_peak_and_source_changes_are_rejected(self):
        source = self.stem("a.wav", [24576] * 18)
        self.project(source)
        with self.assertRaises(RenderError) as error:
            self.render(gain=6)
        self.assertEqual(error.exception.code, "PREVIEW_PEAK_EXCEEDED")
        self.assertEqual(list((self.project_dir / "renders").iterdir()), [])
        source.write_bytes(source.read_bytes() + b"changed")
        with self.assertRaises(RenderError) as error:
            self.render()
        self.assertEqual(error.exception.code, "SOURCE_CHANGED")

    def test_missing_and_changed_during_render_sources_fail_without_outputs(self):
        source = self.stem("s.wav", [4096] * 18)
        self.project(source)
        from mix_revision import render as renderer
        real_hash = renderer._hash_file
        calls = 0

        def changing_hash(path):
            nonlocal calls
            result = real_hash(path)
            if Path(path).resolve() == source.resolve():
                calls += 1
                if calls == 2:
                    return "different"
            return result

        with patch("mix_revision.render._hash_file", side_effect=changing_hash):
            with self.assertRaises(RenderError) as error:
                self.render()
        self.assertEqual(error.exception.code, "SOURCE_CHANGED")
        self.assertEqual(list((self.project_dir / "renders").iterdir()), [])
        source.unlink()
        with self.assertRaises(RenderError) as error:
            self.render()
        self.assertEqual(error.exception.code, "SOURCE_CHANGED")

    def test_project_changed_during_render_does_not_publish(self):
        self.project(self.stem("s.wav", [4096] * 18))
        from mix_revision import render as renderer
        real_hash = renderer._hash_file
        calls = 0

        def changing_project_hash(path):
            nonlocal calls
            result = real_hash(path)
            if Path(path).resolve() == (self.project_dir / "project.json").resolve():
                calls += 1
                if calls == 2:
                    return "different"
            return result

        with patch("mix_revision.render._hash_file", side_effect=changing_project_hash):
            with self.assertRaises(RenderError) as error:
                self.render()
        self.assertEqual(error.exception.code, "STALE_PROJECT")
        self.assertEqual(list((self.project_dir / "renders").iterdir()), [])

    def test_24bit_stereo_evidence_and_publish_failure(self):
        self.project(self.stem("s.wav", [4194304, -4194304] * 18, channels=2, width=3))
        record = self.render(gain=0)
        self.assertEqual(self.samples(record, "edited-stem.wav", 64), [0.5, -0.5] * 18)
        with patch("mix_revision.render._publish_manifest", side_effect=OSError("publish failed")):
            with self.assertRaises(RenderError):
                self.render()
        self.assertEqual([p.name for p in (self.project_dir / "renders").iterdir()], [record["render_id"]])


if __name__ == "__main__":
    unittest.main()
