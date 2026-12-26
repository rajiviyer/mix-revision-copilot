"""Deterministic, non-destructive rendering of one regional gain edit."""

from __future__ import annotations

from contextlib import ExitStack
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, localcontext
import hashlib
import json
import math
import os
from pathlib import Path
import stat
import struct
import uuid

from .project import _hash_file, _inspect_wav, _publish_manifest


class RenderError(ValueError):
    """A failed render with a stable code and actionable explanation."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def _gain_multiplier(db: float) -> float:
    """Bound the real power and return only when binary64 rounding is determined."""
    if db == 0.0:
        return 1.0
    # The exponent is the binary64 result of db / 20, as required by the contract.
    exponent = Decimal.from_float(db / 20.0)
    for precision in (40, 80, 160, 320, 640, 1280):
        with localcontext() as context:
            context.prec = precision
            # Decimal.ln/exp are correctly rounded; widening by one decimal ULP
            # bounds their exact results. Directed multiplication retains the bound.
            logarithm = Decimal(10).ln(context=context)
            low_log, high_log = logarithm.next_minus(context), logarithm.next_plus(context)
            lower_factor, upper_factor = (low_log, high_log) if exponent >= 0 else (high_log, low_log)
            context.rounding = ROUND_FLOOR
            low = context.multiply(exponent, lower_factor)
            context.rounding = ROUND_CEILING
            high = context.multiply(exponent, upper_factor)
            low = low.exp(context=context).next_minus(context)
            high = high.exp(context=context).next_plus(context)
            if float(low) == float(high):
                return float(low)
    raise RenderError("GAIN_PRECISION", "Could not determine the correctly rounded gain; choose another value.")


def _parameter_digest(project_id: str, revision: str, stem_id: str,
                      start: int, end: int, gain: float) -> str:
    fields = ["mix-revision-edit-v1", *(s.encode("utf-8").hex() for s in (project_id, revision, stem_id)),
              str(start), str(end), struct.pack(">d", 0.0 if gain == 0 else gain).hex()]
    raw = json.dumps(fields, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _eq_parameter_digest(project_id, revision, stem_id, start, end, gain, frequency):
    fields = ["mix-revision-eq-v1", *(s.encode("utf-8").hex() for s in (project_id, revision, stem_id)),
              str(start), str(end), struct.pack(">d", 0.0 if gain == 0 else gain).hex(),
              struct.pack(">d", frequency).hex()]
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode("ascii")).hexdigest()


def _eq_coefficients(rate, frequency, gain):
    """RBJ peaking EQ, Q=1, normalised to a0=1."""
    amplitude = 10.0 ** (gain / 40.0)
    omega = 2.0 * math.pi * frequency / rate
    alpha, cosine = math.sin(omega) / 2.0, math.cos(omega)
    a0 = 1.0 + alpha / amplitude
    return ((1.0 + alpha * amplitude) / a0, (-2.0 * cosine) / a0,
            (1.0 - alpha * amplitude) / a0, (-2.0 * cosine) / a0,
            (1.0 - alpha / amplitude) / a0)


def render_eq_preview(project_dir, *, project_revision, stem_id, start_frame, end_frame,
                      gain_db, frequency_hz, expected_project_manifest_sha256=None):
    if frequency_hz is None:
        raise RenderError("INVALID_FREQUENCY", "Choose a valid EQ frequency.")
    return render_gain_preview(project_dir, project_revision=project_revision, stem_id=stem_id,
        start_frame=start_frame, end_frame=end_frame, gain_db=gain_db,
        expected_project_manifest_sha256=expected_project_manifest_sha256, _eq_frequency_hz=frequency_hz)


def _data_offset(source) -> int:
    source.seek(12)
    while True:
        chunk = source.read(8)
        if len(chunk) != 8:
            raise RenderError("SOURCE_INVALID", "A source WAV has no readable audio data; reimport it.")
        tag, size = struct.unpack("<4sI", chunk)
        if tag == b"data":
            return source.tell()
        source.seek(size + (size & 1), os.SEEK_CUR)


def _wave_header(rate: int, channels: int, bits: int, frames: int) -> bytes:
    data_bytes = frames * channels * (bits // 8)
    riff_size = 48 + data_bytes  # WAVE + fmt + fact + data headers and data
    if riff_size > 0xFFFFFFFF:
        raise RenderError("OUTPUT_TOO_LARGE", "The render exceeds the WAV size limit; use a shorter project.")
    align = channels * (bits // 8)
    return (b"RIFF" + struct.pack("<I", riff_size) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 3, channels, rate,
            rate * align, align, bits) + b"fact" + struct.pack("<II", 4, frames) + b"data" + struct.pack("<I", data_bytes))


def _decode_frames(raw: bytes, width: int):
    scale = float(1 << (width * 8 - 1))
    for offset in range(0, len(raw), width):
        yield int.from_bytes(raw[offset:offset + width], "little", signed=True) / scale


def _integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _require_source_hash(path: Path, expected: str) -> None:
    try:
        actual = _hash_file(path)
    except OSError as exc:
        raise RenderError("SOURCE_CHANGED", f"{path.name}: source is unavailable; restore it or reimport.") from exc
    if actual != expected:
        raise RenderError("SOURCE_CHANGED", f"{path.name}: source changed; restore it or reimport.")


def render_gain_preview(project_dir: str | Path, *, project_revision: str, stem_id: str,
                        start_frame: int, end_frame: int, gain_db: float,
                        expected_project_manifest_sha256: str | None = None, _eq_frequency_hz=None) -> dict:
    """Render an already-confirmed edit; a returned render is always unverified."""
    staging = None
    created = []
    try:
        root = Path(project_dir).expanduser().resolve(strict=True)
        project_file = root / "project.json"
        project_hash = _hash_file(project_file)
        if expected_project_manifest_sha256 is not None and project_hash != expected_project_manifest_sha256:
            raise RenderError("STALE_PROJECT", "The project changed after confirmation; inspect and confirm the edit again.")
        project = json.loads(project_file.read_text(encoding="utf-8"))
        if (not isinstance(project, dict) or type(project.get("schema_version")) is not int
                or project["schema_version"] != 1 or project.get("alignment_confirmed") is not True):
            raise RenderError("PROJECT_INVALID", "The project manifest is invalid; reimport the stems.")
        if not isinstance(project.get("project_id"), str) or not isinstance(project.get("revision_id"), str):
            raise RenderError("PROJECT_INVALID", "Project identifiers are missing; reimport the stems.")
        if project["revision_id"] != project_revision:
            raise RenderError("STALE_PROJECT", "The project has changed; inspect it and confirm the edit again.")
        stems = project.get("stems")
        if not isinstance(stems, list) or not stems or any(not isinstance(s, dict) or not isinstance(s.get("id"), str) for s in stems):
            raise RenderError("PROJECT_INVALID", "The project has no valid stems; reimport the stems.")
        ids = [stem["id"] for stem in stems]
        if len(set(ids)) != len(ids) or stem_id not in ids:
            raise RenderError("STEM_NOT_FOUND", "Select a unique stem from the current project.")
        if not _integer(start_frame) or not _integer(end_frame):
            raise RenderError("INVALID_RANGE", "Frame bounds must be integers.")
        if isinstance(gain_db, bool) or not isinstance(gain_db, (int, float)):
            raise RenderError("INVALID_GAIN", "Enter a finite gain between -24 and 24 dB.")
        gain = float(gain_db)
        if not math.isfinite(gain) or not -24 <= gain <= 24:
            raise RenderError("INVALID_GAIN", "Enter a finite gain between -24 and 24 dB.")
        gain = 0.0 if gain == 0 else gain
        source_paths = []
        format_info = []
        for stem in stems:
            path = Path(stem["source_path"])
            _require_source_hash(path, stem["sha256"])
            info = _inspect_wav(path)
            if any(info[key] != stem.get(key) for key in ("sample_rate", "channels", "bits_per_sample", "frame_count", "format_tag")):
                raise RenderError("PROJECT_INVALID", f"{path.name}: source metadata does not match the project; reimport.")
            source_paths.append(path)
            format_info.append(info)
        rate, frames = format_info[0]["sample_rate"], format_info[0]["frame_count"]
        is_eq = _eq_frequency_hz is not None
        if is_eq:
            if (isinstance(_eq_frequency_hz, bool) or not isinstance(_eq_frequency_hz, (int, float)) or
                    not math.isfinite(_eq_frequency_hz) or not 20 <= _eq_frequency_hz <= min(20000, rate * 0.49)):
                raise RenderError("INVALID_FREQUENCY", "Choose a frequency from 20 Hz to 49% of the sample rate (maximum 20 kHz).")
            if not -12 <= gain <= 12:
                raise RenderError("INVALID_GAIN", "Choose an EQ gain between -12 and 12 dB.")
            frequency = float(_eq_frequency_hz)
            coefficients = _eq_coefficients(rate, frequency, gain)
            # Independent state per source channel; state is reset at the edit start.
            eq_state = [[0.0, 0.0, 0.0, 0.0] for _ in range(2)]
        if any((info["sample_rate"], info["frame_count"]) != (rate, frames) for info in format_info):
            raise RenderError("PROJECT_INVALID", "Stems are not aligned; reimport compatible sources.")
        ramp = max(1, (rate * 5 + 500) // 1000)
        if not 0 <= start_frame < end_frame <= frames or end_frame - start_frame < 2 * ramp + 1:
            raise RenderError("INVALID_RANGE", "Choose a range within the project long enough for both 5 ms fades.")
        protected = project.get("protected_regions")
        if not isinstance(protected, list):
            raise RenderError("PROJECT_INVALID", "Protected regions are missing; inspect the project.")
        for region in protected:
            if (not isinstance(region, dict) or set(region) != {"stem_id", "start_frame", "end_frame"}
                    or region["stem_id"] not in ids + [None] or not _integer(region["start_frame"])
                    or not _integer(region["end_frame"]) or not 0 <= region["start_frame"] < region["end_frame"] <= frames):
                raise RenderError("PROJECT_INVALID", "A protected region is invalid; inspect the project.")
            if region["stem_id"] in (None, stem_id) and start_frame < region["end_frame"] and region["start_frame"] < end_frame:
                raise RenderError("PROTECTED_OVERLAP", "Choose an edit that does not intersect a protected region.")
        multiplier = 1.0 if is_eq else _gain_multiplier(gain)
        selected = ids.index(stem_id)
        evidence_channels = format_info[selected]["channels"]
        # Check sizes before creating output paths.
        mix_header = _wave_header(rate, 2, 32, frames)
        evidence_header = _wave_header(rate, evidence_channels, 64, frames)
        renders = root / "renders"
        try:
            renders.mkdir()
        except FileExistsError:
            pass
        # lstat detects symlinks without following them; on Windows the reparse
        # attribute also catches junctions and other redirecting reparse points.
        render_stat = renders.lstat()
        reparse = getattr(render_stat, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        if reparse or not stat.S_ISDIR(render_stat.st_mode):
            raise RenderError("OUTPUT_INVALID", "The renders location must be a regular directory, not a link or junction.")
        render_id = str(uuid.uuid4())
        staging = renders / ("." + render_id + ".partial")
        staging.mkdir()
        names = ("reference.wav", "preview.wav", "edited-stem.wav")
        reference_peak = preview_peak = 0.0
        with ExitStack() as stack:
            inputs = [stack.enter_context(path.open("rb")) for path in source_paths]
            for source in inputs:
                source.seek(_data_offset(source))
            outputs = []
            for name in names:
                output = stack.enter_context((staging / name).open("xb"))
                created.append(name)
                outputs.append(output)
            outputs[0].write(mix_header)
            outputs[1].write(mix_header)
            outputs[2].write(evidence_header)
            for block_start in range(0, frames, 2048):
                count = min(2048, frames - block_start)
                blocks = []
                for source, info in zip(inputs, format_info):
                    width = info["bits_per_sample"] // 8
                    expected = count * info["channels"] * width
                    raw = source.read(expected)
                    if len(raw) != expected:
                        raise RenderError("SOURCE_CHANGED", "A source was truncated during rendering; restore it or reimport.")
                    blocks.append(list(_decode_frames(raw, width)))
                ref_bytes, preview_bytes, evidence_bytes = bytearray(), bytearray(), bytearray()
                for local in range(count):
                    frame = block_start + local
                    weight = 0.0
                    if start_frame <= frame < end_frame:
                        offset = frame - start_frame
                        weight = min(1.0, offset / ramp, (end_frame - start_frame - 1 - offset) / ramp)
                    factor = 1.0 + (multiplier - 1.0) * weight
                    ref_left = ref_right = out_left = out_right = 0.0
                    for index, (values, info) in enumerate(zip(blocks, format_info)):
                        channels = info["channels"]
                        left = values[local * channels]
                        right = values[local * channels + 1] if channels == 2 else left
                        edited_left, edited_right = (left * factor, right * factor) if index == selected else (left, right)
                        if is_eq and index == selected and start_frame <= frame < end_frame and gain != 0:
                            changed = []
                            for channel, sample in enumerate((left, right) if channels == 2 else (left,)):
                                x1, x2, y1, y2 = eq_state[channel]
                                b0, b1, b2, a1, a2 = coefficients
                                filtered = b0 * sample + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
                                eq_state[channel] = [sample, x1, filtered, y1]
                                changed.append(sample + (filtered - sample) * weight)
                            edited_left = changed[0]
                            edited_right = changed[1] if channels == 2 else changed[0]
                        ref_left += left
                        ref_right += right
                        out_left += edited_left
                        out_right += edited_right
                        if index == selected:
                            evidence_bytes.extend(struct.pack("<d", edited_left))
                            if channels == 2:
                                evidence_bytes.extend(struct.pack("<d", edited_right))
                    values = (ref_left, ref_right, out_left, out_right)
                    if not all(math.isfinite(v) for v in values):
                        raise RenderError("NONFINITE_AUDIO", "The mix contains non-finite samples; check the sources.")
                    reference_peak = max(reference_peak, abs(ref_left), abs(ref_right))
                    preview_peak = max(preview_peak, abs(out_left), abs(out_right))
                    # Delay peak errors until the whole reference is measured; avoid float32 overflow.
                    if reference_peak <= 1.0 and preview_peak <= 1.0:
                        ref_bytes.extend(struct.pack("<ff", ref_left, ref_right))
                        preview_bytes.extend(struct.pack("<ff", out_left, out_right))
                outputs[0].write(ref_bytes)
                outputs[1].write(preview_bytes)
                outputs[2].write(evidence_bytes)
            if reference_peak > 1.0:
                raise RenderError("REFERENCE_PEAK_EXCEEDED", "The unedited mix exceeds 1.0; revise source levels and reimport.")
            if preview_peak > 1.0:
                raise RenderError("PREVIEW_PEAK_EXCEEDED", "The preview exceeds 1.0; adjust gain or revise source levels and reimport.")
            for output in outputs:
                output.flush()
                os.fsync(output.fileno())
        for path, stem in zip(source_paths, stems):
            _require_source_hash(path, stem["sha256"])
        if _hash_file(project_file) != project_hash:
            raise RenderError("STALE_PROJECT", "The project changed during rendering; inspect it and confirm again.")
        edit = {"stem_id": stem_id, "start_frame": start_frame, "end_frame": end_frame, "gain_db": gain}
        if is_eq:
            edit.update({"type": "eq", "frequency_hz": frequency})
        version = "mix-revision-eq-v1" if is_eq else "mix-revision-edit-v1"
        digest = (_eq_parameter_digest(project["project_id"], project_revision, stem_id, start_frame, end_frame, gain, frequency)
                  if is_eq else _parameter_digest(project["project_id"], project_revision, stem_id, start_frame, end_frame, gain))
        envelope = ({"version": 1, "ramp_frames": ramp, "filter": "peaking-eq-v1", "q": 1.0}
                    if is_eq else {"version": 1, "ramp_frames": ramp, "multiplier": multiplier})
        record = {"schema_version": 1, "render_id": render_id, "status": "unverified",
                  "project_id": project["project_id"], "project_revision": project_revision,
                  "project_manifest_sha256": project_hash, "project_snapshot": project,
                  "edit": edit, "parameter_serialization": version,
                  "parameter_sha256": digest, "envelope": envelope,
                  "sources": [{"stem_id": s["id"], "sha256": s["sha256"]} for s in stems],
                  "artifacts": {name: {"sha256": _hash_file(staging / name)} for name in names},
                  "sample_peaks": {"reference": reference_peak, "preview": preview_peak}}
        with (staging / "render.json").open("x", encoding="utf-8", newline="\n") as output:
            created.append("render.json")
            json.dump(record, output, ensure_ascii=True, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        _publish_manifest(staging, renders / render_id)
        staging = None
        return record
    except RenderError:
        raise
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        raise RenderError("RENDER_FAILED", f"Render failed: {exc}. Check project files and storage, then retry.") from exc
    finally:
        if staging is not None and staging.exists():
            for name in created:
                (staging / name).unlink(missing_ok=True)
            try:
                staging.rmdir()
            except OSError:
                # Do not remove unrelated files that appeared in the staging directory.
                pass
