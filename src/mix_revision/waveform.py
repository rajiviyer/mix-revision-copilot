"""Read-only, bounded-resolution waveform peaks for a project stem."""

from pathlib import Path

from .project import _hash_file, _inspect_wav
from .render import _data_offset


class WaveformError(ValueError):
    pass


def waveform_peaks(stem, *, bins=1200, cancelled=None):
    """Return min/max decoded samples per frame bin without changing the source."""
    if type(bins) is not int or not 1 <= bins <= 4096:
        raise WaveformError("Choose a valid waveform resolution.")
    try:
        path = Path(stem["source_path"])
        if _hash_file(path) != stem["sha256"]:
            raise WaveformError("The source changed. Restore it or reimport the project.")
        info = _inspect_wav(path)
        if any(info[key] != stem[key] for key in ("sample_rate", "channels", "bits_per_sample", "frame_count", "format_tag")):
            raise WaveformError("The source format changed. Restore it or reimport the project.")
        frames, channels = info["frame_count"], info["channels"]
        width = info["bits_per_sample"] // 8
        scale = float(1 << (info["bits_per_sample"] - 1))
        count = min(bins, frames)
        peaks = []
        with path.open("rb") as source:
            source.seek(_data_offset(source))
            for index in range(count):
                if cancelled and cancelled():
                    raise WaveformError("Waveform request cancelled.")
                start, end = index * frames // count, (index + 1) * frames // count
                remaining = end - start
                low, high = 1.0, -1.0
                while remaining:
                    length = min(remaining, 4096)
                    raw = source.read(length * channels * width)
                    if len(raw) != length * channels * width:
                        raise WaveformError("The source changed while drawing the waveform.")
                    for offset in range(0, len(raw), width):
                        value = int.from_bytes(raw[offset:offset + width], "little", signed=True) / scale
                        low, high = min(low, value), max(high, value)
                    remaining -= length
                peaks.append((low, high))
        if _hash_file(path) != stem["sha256"]:
            raise WaveformError("The source changed while drawing the waveform.")
        return {"peaks": peaks, "frames": frames, "sample_rate": info["sample_rate"], "stem_id": stem["id"]}
    except WaveformError:
        raise
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise WaveformError("Cannot draw this waveform. Check the source file and project.") from exc
