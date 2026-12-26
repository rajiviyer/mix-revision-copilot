"""Independent, fail-closed verification of a regional-gain render."""

from __future__ import annotations

from contextlib import ExitStack
from decimal import Decimal, localcontext
import hashlib
import json
import math
import os
from pathlib import Path
import stat
import struct
import uuid

from .project import _hash_file, _publish_manifest


class VerificationError(ValueError):
    """Verification could not start or its report could not be published."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


NAMES = ("reference.wav", "preview.wav", "edited-stem.wav")
CHECKS = ("project", "parameters", "protection", "sources", "artifacts", "format",
          "edited_stem", "untouched", "protected_samples", "reference_mix", "preview_mix", "peaks", "bindings")


class _SafePathError(OSError):
    """An explicitly constructed path error containing a filename only."""


def _safe_reason(exc):
    if isinstance(exc, OSError) and not isinstance(exc, _SafePathError):
        name = Path(os.fsdecode(exc.filename)).name if exc.filename else None
        return f"{name}: file is unavailable or inaccessible." if name else "A required file or directory is unavailable or inaccessible."
    return str(exc)


def _digest(project_id, revision, edit):
    is_eq = edit.get("type") == "eq"
    fields = ["mix-revision-eq-v1" if is_eq else "mix-revision-edit-v1"]
    fields.extend(value.encode("utf-8").hex() for value in (project_id, revision, edit["stem_id"]))
    fields.extend((str(edit["start_frame"]), str(edit["end_frame"])))
    gain = float(edit["gain_db"])
    fields.append(struct.pack(">d", 0.0 if gain == 0 else gain).hex())
    if is_eq:
        fields.append(struct.pack(">d", float(edit["frequency_hz"])).hex())
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode("ascii")).hexdigest()


def _directory(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or
            getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
        raise _SafePathError(f"{path.name} must be a regular directory, not a link or junction")


def _regular_file(path):
    """Reject links and other redirecting filesystem entries for project outputs."""
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or
            getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
        raise _SafePathError(f"{path.name} must be a regular file, not a link or reparse point")


def _has_file_identity(path):
    return bool(path.stat().st_ino)


def _aliases_source(artifact, source):
    """Use content as a conservative fallback when file IDs are unavailable.

    A source is PCM and a valid output is IEEE-float WAV, so equal byte hashes
    cannot describe a valid source/output pair. Rejecting equal hashes also
    catches hard links on filesystems that report zero as the file ID.
    """
    if _has_file_identity(artifact) and _has_file_identity(source):
        return os.path.samefile(artifact, source)
    return _hash_file(artifact) == _hash_file(source)


def _output_files(manifest_path, project_path, directory, source_paths):
    """Check output locations, including hard links to source media."""
    _regular_file(manifest_path)
    _regular_file(project_path)
    for name in NAMES:
        artifact = directory / name
        _regular_file(artifact)
        if any(_aliases_source(artifact, source) for source in source_paths):
            raise _SafePathError(f"{name} aliases an original source; render again")


def _wav(path, tag, bits, channels, rate, frames):
    """Locate one complete WAV data chunk without using the renderer's parser."""
    size = path.stat().st_size
    with path.open("rb") as f:
        head = f.read(12)
        if len(head) != 12 or head[:4] != b"RIFF" or head[8:] != b"WAVE" or struct.unpack_from("<I", head, 4)[0] + 8 != size:
            raise ValueError(f"{path.name}: invalid RIFF header or length")
        fmt = data = None
        while f.tell() < size:
            chunk = f.read(8)
            if len(chunk) != 8:
                raise ValueError(f"{path.name}: incomplete chunk")
            name, length = struct.unpack("<4sI", chunk)
            start = f.tell()
            end = start + length
            padded = end if end == size else end + (length & 1)
            if padded > size:
                raise ValueError(f"{path.name}: truncated chunk")
            if name == b"fmt ":
                if fmt is not None or length < 16:
                    raise ValueError(f"{path.name}: invalid format chunk")
                fmt = struct.unpack("<HHIIHH", f.read(16))
            if name == b"data":
                if data is not None:
                    raise ValueError(f"{path.name}: duplicate data chunk")
                data = (start, length)
            f.seek(padded)
        align = channels * (bits // 8)
        if fmt != (tag, channels, rate, rate * align, align, bits) or data is None or data[1] != frames * align:
            raise ValueError(f"{path.name}: audio format or frame count differs from the project")
        return data[0]


def _samples(f, count, channels, bits, floating):
    width = bits // 8
    raw = f.read(count * channels * width)
    if len(raw) != count * channels * width:
        raise ValueError("Audio was truncated during verification")
    if floating:
        return [v[0] for v in struct.iter_unpack("<f" if bits == 32 else "<d", raw)]
    scale = float(1 << (bits - 1))
    return [int.from_bytes(raw[i:i + width], "little", signed=True) / scale for i in range(0, len(raw), width)]


def _record_failure(check, frame, deviation):
    check["status"] = "failed"
    if math.isfinite(deviation):
        check["max_deviation"] = max(check["max_deviation"], deviation)
    else:
        check["nonfinite_samples"] += 1
    ranges = check["failed_frame_ranges"]
    if ranges and ranges[-1][1] == frame:
        ranges[-1][1] += 1
    elif not ranges or ranges[-1][1] <= frame:
        ranges.append([frame, frame + 1])


def _measurement():
    return {"status": "passed", "max_deviation": 0.0, "nonfinite_samples": 0, "failed_frame_ranges": []}


def verify_preview(project_dir, render_id):
    """Verify and publish a new report; a failed run also returns all check results."""
    try:
        if not isinstance(render_id, str) or str(uuid.UUID(render_id)) != render_id:
            raise ValueError("invalid render ID")
        root = Path(project_dir).expanduser().resolve(strict=True)
        renders = root / "renders"
        _directory(renders)
        directory = renders / render_id
        _directory(directory)
        manifest_path = directory / "render.json"
        _regular_file(manifest_path)
        manifest_hash = _hash_file(manifest_path)
        record = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise VerificationError("RENDER_NOT_FOUND", "The selected render could not be opened.") from exc

    checks = {name: {"status": "skipped", "reason": "A required earlier check did not pass."} for name in CHECKS}
    report = {"schema_version": 1, "report_id": str(uuid.uuid4()), "render_id": render_id,
              "status": "failed", "checks": checks, "bindings": {"render_manifest_sha256": manifest_hash}}
    paths = {}
    try:
        if (not isinstance(record, dict) or type(record.get("schema_version")) is not int or
                record.get("schema_version") != 1 or record.get("render_id") != render_id or record.get("status") != "unverified"):
            raise ValueError("Invalid render manifest")
        project_path = root / "project.json"
        _regular_file(project_path)
        snapshot = record["project_snapshot"]
        project_hash = _hash_file(project_path)
        project = json.loads(project_path.read_text(encoding="utf-8"))
        if (not isinstance(project, dict) or project != snapshot or project_hash != record["project_manifest_sha256"] or
                type(project.get("schema_version")) is not int or project.get("schema_version") != 1 or project.get("alignment_confirmed") is not True or
                record["project_id"] != project["project_id"] or record["project_revision"] != project["revision_id"]):
            raise ValueError("Project snapshot or revision has changed")
        checks["project"] = {"status": "passed"}
        report["bindings"]["project_manifest_sha256"] = project_hash
    except (OSError, ValueError, KeyError, TypeError) as exc:
        checks["project"] = {"status": "failed", "reason": _safe_reason(exc)}
        return _finish(root, report)

    try:
        stems = project["stems"]
        ids = [s["id"] for s in stems]
        edit = record["edit"]
        start, end, gain = edit["start_frame"], edit["end_frame"], edit["gain_db"]
        if (not stems or len(set(ids)) != len(ids) or edit["stem_id"] not in ids or
                type(start) is not int or type(end) is not int or isinstance(gain, bool) or
                not isinstance(gain, (int, float)) or not math.isfinite(gain) or not -24 <= gain <= 24):
            raise ValueError("Invalid edit or stems")
        rate, frames = stems[0]["sample_rate"], stems[0]["frame_count"]
        if type(rate) is not int or rate <= 0 or type(frames) is not int or frames <= 0:
            raise ValueError("Invalid project audio shape")
        ramp = max(1, (rate * 5 + 500) // 1000)
        if not (0 <= start < end <= frames and end - start >= 2 * ramp + 1):
            raise ValueError("Invalid edit frame range")
        is_eq = edit.get("type") == "eq"
        if "type" in edit and not is_eq:
            raise ValueError("Unknown edit type")
        if is_eq:
            frequency = edit["frequency_hz"]
            if (isinstance(frequency, bool) or not isinstance(frequency, (int, float)) or not math.isfinite(frequency) or
                    not 20 <= frequency <= min(20000, rate * 0.49) or not -12 <= gain <= 12):
                raise ValueError("Invalid EQ parameters")
        digest = _digest(project["project_id"], project["revision_id"], edit)
        version = "mix-revision-eq-v1" if is_eq else "mix-revision-edit-v1"
        if record["parameter_serialization"] != version or record["parameter_sha256"] != digest:
            raise ValueError("Edit parameter digest does not match")
        if is_eq:
            if record["envelope"] != {"version": 1, "ramp_frames": ramp, "filter": "peaking-eq-v1", "q": 1.0}:
                raise ValueError("Recorded EQ envelope does not match the edit")
            # Independently calculate the response and use a transposed filter form.
            a = math.pow(10.0, gain / 40.0)
            angle = 2.0 * math.pi * frequency / rate
            alpha = math.sin(angle) / 2.0
            a0 = 1.0 + alpha / a
            coeff = ((1.0 + alpha * a) / a0, (-2.0 * math.cos(angle)) / a0,
                     (1.0 - alpha * a) / a0, (-2.0 * math.cos(angle)) / a0,
                     (1.0 - alpha / a) / a0)
            states = [[0.0, 0.0] for _ in range(2)]
            multiplier = 1.0
        else:
            with localcontext() as context:
                context.prec = 200
                multiplier = float((Decimal(10).ln() * Decimal.from_float(float(gain) / 20.0)).exp())
            if record["envelope"] != {"version": 1, "ramp_frames": ramp, "multiplier": multiplier}:
                raise ValueError("Recorded gain envelope does not match the edit")
        checks["parameters"] = {"status": "passed"}
        report.update({"edit": edit, "parameter_serialization": version, "parameter_sha256": digest})
    except (ValueError, KeyError, TypeError, OverflowError, ArithmeticError) as exc:
        checks["parameters"] = {"status": "failed", "reason": str(exc)}
        return _finish(root, report)

    try:
        regions = project["protected_regions"]
        if not isinstance(regions, list):
            raise ValueError("Protected regions are invalid")
        for region in regions:
            a, b, owner = region["start_frame"], region["end_frame"], region["stem_id"]
            if (set(region) != {"stem_id", "start_frame", "end_frame"} or owner not in ids + [None] or
                    type(a) is not int or type(b) is not int or not 0 <= a < b <= frames):
                raise ValueError("A protected region is invalid")
            if owner in (None, edit["stem_id"]) and start < b and a < end:
                raise ValueError("The edit overlaps a protected region")
        checks["protection"] = {"status": "passed"}
    except (KeyError, TypeError, ValueError) as exc:
        checks["protection"] = {"status": "failed", "reason": str(exc)}
        return _finish(root, report)

    try:
        if record["sources"] != [{"stem_id": s["id"], "sha256": s["sha256"]} for s in stems]:
            raise ValueError("Source list differs from the project")
        for stem in stems:
            path = Path(stem["source_path"])
            if _hash_file(path) != stem["sha256"]:
                raise ValueError(f"{path.name}: source changed")
            paths["source:" + stem["id"]] = (path, stem["sha256"])
        checks["sources"] = {"status": "passed"}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        checks["sources"] = {"status": "failed", "reason": _safe_reason(exc)}
        return _finish(root, report)

    try:
        if set(record["artifacts"]) != set(NAMES):
            raise ValueError("Artifact list is incomplete")
        _output_files(manifest_path, project_path, directory, [Path(s["source_path"]) for s in stems])
        for name in NAMES:
            path = directory / name
            digest = _hash_file(path)
            if digest != record["artifacts"][name]["sha256"]:
                raise ValueError(f"{name}: artifact changed")
            paths["artifact:" + name] = (path, digest)
        checks["artifacts"] = {"status": "passed"}
        report["bindings"]["sources"] = {s["id"]: s["sha256"] for s in stems}
        report["bindings"]["artifacts"] = {name: record["artifacts"][name]["sha256"] for name in NAMES}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        checks["artifacts"] = {"status": "failed", "reason": _safe_reason(exc)}
        return _finish(root, report)

    try:
        offsets = []
        for s in stems:
            if (s["sample_rate"] != rate or s["frame_count"] != frames or s["format_tag"] != 1 or
                    s["channels"] not in (1, 2) or s["bits_per_sample"] not in (16, 24)):
                raise ValueError("Source format or alignment differs from the project")
            offsets.append(_wav(Path(s["source_path"]), 1, s["bits_per_sample"], s["channels"], rate, frames))
        selected = ids.index(edit["stem_id"])
        offsets.extend(_wav(directory / name, 3, 64 if name == "edited-stem.wav" else 32,
                            stems[selected]["channels"] if name == "edited-stem.wav" else 2, rate, frames) for name in NAMES)
        checks["format"] = {"status": "passed"}
    except (OSError, ValueError, KeyError, TypeError, struct.error) as exc:
        checks["format"] = {"status": "failed", "reason": _safe_reason(exc)}
        return _finish(root, report)

    for name in ("edited_stem", "untouched", "protected_samples", "reference_mix", "preview_mix"):
        checks[name] = _measurement()
    checks["peaks"] = {"status": "passed", "reference_max": 0.0, "preview_max": 0.0, "failed_frame_ranges": []}
    try:
        with ExitStack() as stack:
            files = [stack.enter_context(Path(s["source_path"]).open("rb")) for s in stems]
            files += [stack.enter_context((directory / name).open("rb")) for name in NAMES]
            for file, offset in zip(files, offsets):
                file.seek(offset)
            for block in range(0, frames, 2048):
                count = min(2048, frames - block)
                values = [_samples(f, count, s["channels"], s["bits_per_sample"], False) for f, s in zip(files, stems)]
                ref = _samples(files[-3], count, 2, 32, True)
                out = _samples(files[-2], count, 2, 32, True)
                evidence = _samples(files[-1], count, stems[selected]["channels"], 64, True)
                for local in range(count):
                    frame = block + local
                    weight = min(1.0, (frame - start) / ramp, (end - 1 - frame) / ramp) if start <= frame < end else 0.0
                    factor = 1.0 + (multiplier - 1.0) * weight
                    ref_mix = [0.0, 0.0]
                    out_mix = [0.0, 0.0]
                    for index, stem in enumerate(stems):
                        ch = stem["channels"]
                        samples = values[index][local * ch:local * ch + ch]
                        edited = [x * factor for x in samples] if index == selected else samples
                        if is_eq and index == selected and start <= frame < end and gain != 0:
                            edited = []
                            for channel, sample in enumerate(samples):
                                b0, b1, b2, a1, a2 = coeff
                                s1, s2 = states[channel]
                                filtered = b0 * sample + s1
                                states[channel] = [b1 * sample - a1 * filtered + s2,
                                                   b2 * sample - a2 * filtered]
                                edited.append(sample + (filtered - sample) * weight)
                        if index == selected:
                            for channel, expected in enumerate(edited):
                                actual = evidence[local * ch + channel]
                                deviation = abs(actual - expected)
                                for key, applies, threshold in (("edited_stem", True, 1e-6),
                                    ("untouched", not start <= frame < end, 0.0),
                                    ("protected_samples", any(r["stem_id"] in (None, edit["stem_id"]) and r["start_frame"] <= frame < r["end_frame"] for r in regions), 0.0)):
                                    if applies:
                                        checks[key]["max_deviation"] = max(checks[key]["max_deviation"], deviation) if math.isfinite(deviation) else checks[key]["max_deviation"]
                                        if not math.isfinite(deviation) or deviation > threshold:
                                            _record_failure(checks[key], frame, deviation)
                        for channel in (0, 1):
                            ref_mix[channel] += samples[min(channel, ch - 1)]
                            out_mix[channel] += edited[min(channel, ch - 1)]
                    for channel in (0, 1):
                        for key, actual, expected in (("reference_mix", ref[local * 2 + channel], ref_mix[channel]),
                                                      ("preview_mix", out[local * 2 + channel], out_mix[channel])):
                            rounded = struct.unpack("<f", struct.pack("<f", expected))[0]
                            deviation = abs(actual - rounded)
                            if math.isfinite(deviation):
                                checks[key]["max_deviation"] = max(checks[key]["max_deviation"], deviation)
                            if not math.isfinite(deviation) or deviation > 1e-6:
                                _record_failure(checks[key], frame, deviation)
                        peak = checks["peaks"]
                        peak["reference_max"] = max(peak["reference_max"], abs(ref_mix[channel]))
                        peak["preview_max"] = max(peak["preview_max"], abs(out_mix[channel]))
                        if abs(ref_mix[channel]) > 1.0 or abs(out_mix[channel]) > 1.0:
                            peak["status"] = "failed"
                            ranges = peak["failed_frame_ranges"]
                            if ranges and ranges[-1][1] == frame:
                                ranges[-1][1] += 1
                            elif not ranges or ranges[-1][1] <= frame:
                                ranges.append([frame, frame + 1])
    except (OSError, ValueError, struct.error, OverflowError) as exc:
        for name in ("edited_stem", "untouched", "protected_samples", "reference_mix", "preview_mix", "peaks"):
            checks[name]["status"] = "failed"
            checks[name]["reason"] = f"Verification could not finish: {_safe_reason(exc)}"

    try:
        _directory(renders)
        _directory(directory)
        _output_files(manifest_path, project_path, directory, [Path(s["source_path"]) for s in stems])
        if _hash_file(manifest_path) != manifest_hash or _hash_file(project_path) != project_hash:
            raise ValueError("A manifest changed during verification")
        for path, expected in paths.values():
            if _hash_file(path) != expected:
                raise ValueError(f"{path.name}: file changed during verification")
        _directory(renders)
        _directory(directory)
        _output_files(manifest_path, project_path, directory, [Path(s["source_path"]) for s in stems])
        checks["bindings"] = {"status": "passed"}
    except (OSError, ValueError) as exc:
        checks["bindings"] = {"status": "failed", "reason": _safe_reason(exc)}
    return _finish(root, report)


def _finish(root, report):
    report["status"] = "passed" if all(c["status"] == "passed" for c in report["checks"].values()) else "failed"
    reports = root / "reports"
    temporary = None
    try:
        reports.mkdir(exist_ok=True)
        _directory(reports)
        temporary = reports / ("." + report["report_id"] + ".partial")
        with temporary.open("x", encoding="utf-8", newline="\n") as output:
            json.dump(report, output, ensure_ascii=True, indent=2, allow_nan=False)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        _publish_manifest(temporary, reports / (report["report_id"] + ".json"))
        temporary = None
        return report
    except (OSError, ValueError) as exc:
        raise VerificationError("REPORT_FAILED", "Could not publish the verification report; check project storage.") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def report_is_current(project_dir, report):
    """Recheck all bindings immediately before displaying a passed report as current."""
    try:
        if report["status"] != "passed" or any(report["checks"][name]["status"] != "passed" for name in CHECKS):
            return False
        render_id = report["render_id"]
        if str(uuid.UUID(render_id)) != render_id:
            return False
        root = Path(project_dir).expanduser().resolve(strict=True)
        directory = root / "renders" / render_id
        _directory(root / "renders")
        _directory(directory)
        binding = report["bindings"]
        _regular_file(directory / "render.json")
        _regular_file(root / "project.json")
        if _hash_file(directory / "render.json") != binding["render_manifest_sha256"] or _hash_file(root / "project.json") != binding["project_manifest_sha256"]:
            return False
        project = json.loads((root / "project.json").read_text(encoding="utf-8"))
        stems = project["stems"]
        if {s["id"]: s["sha256"] for s in stems} != binding["sources"] or set(binding["artifacts"]) != set(NAMES):
            return False
        _output_files(directory / "render.json", root / "project.json", directory, [Path(s["source_path"]) for s in stems])
        if not (all(_hash_file(Path(s["source_path"])) == s["sha256"] for s in stems) and
                all(_hash_file(directory / name) == binding["artifacts"][name] for name in NAMES)):
            return False
        _directory(root / "renders")
        _directory(directory)
        _output_files(directory / "render.json", root / "project.json", directory, [Path(s["source_path"]) for s in stems])
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False
