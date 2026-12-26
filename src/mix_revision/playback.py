"""One-cursor reference/preview transport; no rendering or gain processing."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import threading
import uuid

from .verify import _directory, _regular_file, _wav, report_is_current


class PlaybackError(ValueError):
    pass


class ABBuffer:
    """Switch sources only between blocks, retaining the same frame cursor."""

    def __init__(self, reference: bytes, preview: bytes, rate: int):
        if not reference or len(reference) != len(preview) or len(reference) % 8 or rate <= 0:
            raise PlaybackError("The two stereo previews must have matching complete frames.")
        self.reference, self.preview, self.rate = reference, preview, rate
        self.frames = len(reference) // 8
        self._cursor = 0
        self._choice = "reference"
        self._lock = threading.Lock()

    def select(self, choice):
        if choice not in ("reference", "preview"):
            raise PlaybackError("Choose reference or preview.")
        with self._lock:
            self._choice = choice

    def seek(self, frame):
        if type(frame) is not int or not 0 <= frame <= self.frames:
            raise PlaybackError("Choose a position within the preview.")
        with self._lock:
            self._cursor = frame

    def position(self):
        with self._lock:
            return self._cursor, self._choice

    def pull(self, frames):
        with self._lock:
            end = min(self.frames, self._cursor + frames)
            source = self.reference if self._choice == "reference" else self.preview
            block = source[self._cursor * 8:end * 8]
            self._cursor = end
        return block + bytes(frames * 8 - len(block))


def load_verified_pair(project_dir, report, *, max_bytes=512 * 1024 * 1024):
    """Load exact verified bytes, checking the current bindings before and after."""
    root = Path(project_dir).resolve(strict=True)
    if not report_is_current(root, report):
        raise PlaybackError("Verification is missing or no longer current. Verify the render again.")
    try:
        render_id = report["render_id"]
        if str(uuid.UUID(render_id)) != render_id:
            raise ValueError("invalid render ID")
        project = json.loads((root / "project.json").read_text(encoding="utf-8"))
        first = project["stems"][0]
        rate, frames = first["sample_rate"], first["frame_count"]
        if frames * 16 > max_bytes:
            raise PlaybackError("This preview is too large for the current player. Use a shorter project.")
        folder = root / "renders" / render_id
        _directory(root / "renders")
        _directory(folder)
        audio = []
        for name in ("reference.wav", "preview.wav"):
            path = folder / name
            _regular_file(path)
            if path.stat().st_size > max_bytes:
                raise PlaybackError("This preview is too large for the current player. Use a shorter project.")
            offset = _wav(path, 3, 32, 2, rate, frames)
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != report["bindings"]["artifacts"][name]:
                raise PlaybackError("The preview changed while loading. Verify it again.")
            audio.append(data[offset:offset + frames * 8])
        if not report_is_current(root, report):
            raise PlaybackError("The project changed while loading. Verify it again.")
        return ABBuffer(audio[0], audio[1], rate)
    except PlaybackError:
        raise
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise PlaybackError("Could not load the verified preview. Check the project files and retry.") from exc


def export_verified_preview(project_dir, report, destination, *, max_bytes=512 * 1024 * 1024):
    """Create a new output file from a current verified preview without replacing anything."""
    root = Path(project_dir).resolve(strict=True)
    if not report_is_current(root, report):
        raise PlaybackError("Verification is missing or no longer current. Verify the render again.")
    try:
        render_id = report["render_id"]
        if str(uuid.UUID(render_id)) != render_id:
            raise ValueError("invalid render ID")
        folder = root / "renders" / render_id
        _directory(root / "renders"); _directory(folder)
        path = folder / "preview.wav"
        _regular_file(path)
        if path.stat().st_size > max_bytes:
            raise PlaybackError("This preview is too large to export with the current player.")
        data = path.read_bytes()
        if (hashlib.sha256(data).hexdigest() != report["bindings"]["artifacts"]["preview.wav"] or
                not report_is_current(root, report)):
            raise PlaybackError("The preview changed. Verify it again before exporting.")
        destination = Path(destination)
        created = False
        try:
            with destination.open("xb") as output:
                created = True
                output.write(data)
                output.flush()
            created = False
        finally:
            if created:
                destination.unlink(missing_ok=True)
    except PlaybackError:
        raise
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise PlaybackError("Could not export the preview. Choose a new file and check storage permissions.") from exc


class AudioPlayer:
    def __init__(self, buffer):
        self.buffer = buffer
        self._stream = None

    def play(self):
        if self._stream is not None:
            return
        try:
            import sounddevice as sd
            if self.buffer.position()[0] >= self.buffer.frames:
                self.buffer.seek(0)
            def callback(outdata, frames, time, status):
                outdata[:] = self.buffer.pull(frames)
            stream = sd.RawOutputStream(samplerate=self.buffer.rate, channels=2, dtype="float32",
                                        callback=callback, clip_off=True, dither_off=True)
            try:
                stream.start()
            except BaseException:
                stream.close()
                raise
            self._stream = stream
        except Exception as exc:
            raise PlaybackError("Could not open an audio output at the project's sample rate. Check the playback device.") from exc

    def pause(self):
        if self._stream is not None:
            stream, self._stream = self._stream, None
            try:
                stream.stop()
            finally:
                stream.close()

    def close(self):
        self.pause()
