from pathlib import Path
import struct
import tempfile
import unittest
import wave

from mix_revision.project import create_project
from mix_revision.waveform import WaveformError, waveform_peaks


class WaveformTests(unittest.TestCase):
    def test_stereo_peaks_and_changed_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "stem.wav"
            samples = [(-16384, 8192), (0, 0), (32767, -32768), (0, 0)]
            with wave.open(str(source), "wb") as output:
                output.setnchannels(2); output.setsampwidth(2); output.setframerate(1000)
                output.writeframes(b"".join(struct.pack("<hh", *sample) for sample in samples))
            project = create_project(root / "project", [source], alignment_confirmed=True, no_protected_regions=True)
            stem = project["stems"][0]
            before = source.read_bytes()
            result = waveform_peaks(stem, bins=2)
            self.assertEqual(result["peaks"], [(-0.5, 0.25), (-1.0, 32767 / 32768)])
            self.assertEqual(result["frames"], 4)
            self.assertEqual(source.read_bytes(), before)
            with self.assertRaisesRegex(WaveformError, "cancelled"):
                waveform_peaks(stem, cancelled=lambda: True)
            source.write_bytes(before[:-1] + bytes([before[-1] ^ 1]))
            with self.assertRaisesRegex(WaveformError, "source changed"):
                waveform_peaks(stem)

    def test_invalid_resolution(self):
        with self.assertRaises(WaveformError):
            waveform_peaks({}, bins=4097)


if __name__ == "__main__":
    unittest.main()
