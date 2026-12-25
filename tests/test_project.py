import hashlib
import errno
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mix_revision.project import ImportErrorDetail, create_project


class ProjectImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dest = self.root / "project"

    def wav(self, name, channels=1, width=2, rate=48000, frames=20):
        path = self.root / name
        with wave.open(str(path), "wb") as output:
            output.setnchannels(channels)
            output.setsampwidth(width)
            output.setframerate(rate)
            output.writeframes(bytes(channels * width * frames))
        return path

    def odd_wav(self, name, *, padded):
        path = self.root / name
        pcm = bytes(21 * 3)
        fmt = struct.pack("<HHIIHH", 1, 1, 48000, 48000 * 3, 3, 24)
        chunks = b"fmt " + struct.pack("<I", len(fmt)) + fmt
        chunks += b"data" + struct.pack("<I", len(pcm)) + pcm
        if padded:
            chunks += b"\x00"
        body = b"WAVE" + chunks
        path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
        return path

    def create(self, stems, **kwargs):
        return create_project(self.dest, stems, alignment_confirmed=kwargs.get("aligned", True),
                              no_protected_regions=kwargs.get("no_protected", True))

    def test_valid_formats_preserve_sources_and_record_manifest(self):
        sources = [self.wav("mono.wav"), self.wav("stereo24.wav", channels=2, width=3)]
        originals = [path.read_bytes() for path in sources]
        result = self.create(sources)
        self.assertEqual(json.loads((self.dest / "project.json").read_text(encoding="utf-8")), result)
        self.assertEqual(result["protected_regions"], [])
        self.assertEqual([item["frame_count"] for item in result["stems"]], [20, 20])
        self.assertEqual([item["channels"] for item in result["stems"]], [1, 2])
        for path, original, entry in zip(sources, originals, result["stems"]):
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(entry["sha256"], hashlib.sha256(original).hexdigest())
            self.assertEqual(Path(entry["source_path"]), path.resolve())

    def test_explicit_confirmations_required(self):
        source = self.wav("source.wav")
        for kwargs in ({"aligned": False}, {"no_protected": False}):
            with self.assertRaisesRegex(ImportErrorDetail, "[Cc]onfirm"):
                self.create([source], **kwargs)
        self.assertFalse(self.dest.exists())

    def test_mismatch_and_duplicate_rejected(self):
        a = self.wav("a.wav")
        for b in (self.wav("rate.wav", rate=44100), self.wav("length.wav", frames=21), a):
            with self.assertRaises(ImportErrorDetail):
                self.create([a, b])
            self.assertFalse(self.dest.exists())

    def test_unsupported_and_malformed_rejected(self):
        eight = self.wav("eight.wav", width=1)
        truncated = self.wav("truncated.wav")
        truncated.write_bytes(truncated.read_bytes()[:-1])
        extensible = self.wav("extensible.wav")
        data = bytearray(extensible.read_bytes())
        struct.pack_into("<H", data, 20, 0xFFFE)
        extensible.write_bytes(data)
        for path in (eight, truncated, extensible):
            with self.assertRaises(ImportErrorDetail):
                self.create([path])
            self.assertFalse(self.dest.exists())

    def test_odd_length_final_data_without_padding_imports(self):
        source = self.odd_wav("odd.wav", padded=False)
        original = source.read_bytes()
        self.assertEqual(len(original) % 2, 1)
        result = self.create([source])
        self.assertEqual(result["stems"][0]["frame_count"], 21)
        self.assertEqual(source.read_bytes(), original)

    def test_odd_length_final_data_with_padding_imports(self):
        source = self.odd_wav("padded.wav", padded=True)
        self.assertEqual(self.create([source])["stems"][0]["frame_count"], 21)

    def test_existing_destination_is_untouched(self):
        source = self.wav("source.wav")
        self.dest.mkdir()
        sentinel = self.dest / "project.json"
        sentinel.write_text("keep", encoding="utf-8")
        with self.assertRaisesRegex(ImportErrorDetail, "already exists"):
            self.create([source])
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")

    @unittest.skipIf(os.name == "nt", "POSIX byte filenames are unavailable on Windows")
    def test_non_utf8_filename_round_trips_through_manifest(self):
        source_bytes = os.fsencode(self.root) + b"/stem-\xff.wav"
        try:
            raw = open(source_bytes, "wb")
        except OSError as exc:
            if exc.errno in (errno.EILSEQ, errno.EINVAL):
                self.skipTest("filesystem rejects non-UTF-8 filenames")
            raise
        with raw:
            with wave.open(raw, "wb") as output:
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(48000)
                output.writeframes(b"\0\0" * 20)
        source = Path(os.fsdecode(source_bytes))
        result = self.create([source])
        saved = json.loads((self.dest / "project.json").read_text(encoding="utf-8"))
        self.assertEqual(os.fsencode(saved["stems"][0]["source_path"]), os.fsencode(source.resolve()))
        self.assertEqual(saved, result)

    def test_source_change_is_detected(self):
        source = self.wav("source.wav")
        with patch("mix_revision.project._hash_file", side_effect=["first", "second"]):
            with self.assertRaisesRegex(ImportErrorDetail, "changed during import"):
                self.create([source])
        self.assertFalse(self.dest.exists())

    def test_manifest_publish_failure_does_not_publish_partial_file(self):
        source = self.wav("source.wav")
        with patch("mix_revision.project._publish_manifest", side_effect=OSError("publish failed")):
            with self.assertRaisesRegex(ImportErrorDetail, "publish failed"):
                self.create([source])
        self.assertFalse(self.dest.exists())
        self.create([source])
        self.assertTrue((self.dest / "project.json").is_file())

    def test_failed_publish_preserves_unrelated_files_in_project_directory(self):
        source = self.wav("source.wav")

        def fail_with_other_file(_temporary, target):
            (target.parent / "other.txt").write_text("keep", encoding="utf-8")
            raise OSError("publish failed")

        with patch("mix_revision.project._publish_manifest", side_effect=fail_with_other_file):
            with self.assertRaisesRegex(ImportErrorDetail, "publish failed"):
                self.create([source])
        self.assertEqual((self.dest / "other.txt").read_text(encoding="utf-8"), "keep")
        self.assertFalse((self.dest / "project.json").exists())

    def test_publish_does_not_overwrite_existing_manifest(self):
        from mix_revision.project import _publish_manifest
        source = self.root / "staged"
        target = self.root / "existing"
        source.write_text("new", encoding="utf-8")
        target.write_text("keep", encoding="utf-8")
        with self.assertRaises(OSError):
            _publish_manifest(source, target)
        self.assertEqual(target.read_text(encoding="utf-8"), "keep")
        self.assertEqual(source.read_text(encoding="utf-8"), "new")

    def test_project_publication_does_not_require_hard_links(self):
        source = self.wav("source.wav")
        with patch("mix_revision.project.os.link", side_effect=OSError("hard links unsupported")):
            result = self.create([source])
        self.assertEqual(json.loads((self.dest / "project.json").read_text(encoding="utf-8")), result)


if __name__ == "__main__":
    unittest.main()
