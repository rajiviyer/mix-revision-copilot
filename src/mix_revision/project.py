"""Create a project referencing validated, aligned PCM WAV files."""

from __future__ import annotations

import hashlib
import ctypes
import errno
import json
import os
from pathlib import Path
import struct
import sys
import uuid


class ImportErrorDetail(ValueError):
    """A recoverable project import error for presentation to the user."""


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _publish_manifest(source: Path, target: Path) -> None:
    """Atomically rename without replacement; fail closed if unavailable."""
    if os.name == "nt":
        os.rename(source, target)  # Windows fails if the target already exists.
        return

    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform.startswith("linux"):
        name, args = "renameat2", (-100, os.fsencode(source), -100, os.fsencode(target), 1)
        argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    elif sys.platform == "darwin":
        name, args = "renamex_np", (os.fsencode(source), os.fsencode(target), 4)
        argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    else:
        raise OSError(errno.ENOTSUP, "Atomic non-overwriting rename is unsupported on this platform")
    try:
        rename = getattr(libc, name)
    except AttributeError as exc:
        raise OSError(errno.ENOTSUP, "Atomic non-overwriting rename is unavailable") from exc
    rename.argtypes = argtypes
    rename.restype = ctypes.c_int
    if rename(*args) != 0:
        code = ctypes.get_errno()
        if code in (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP):
            raise OSError(errno.ENOTSUP, "Filesystem does not support atomic non-overwriting rename; choose another project location")
        raise OSError(code, os.strerror(code), str(target))


def _inspect_wav(path: Path) -> dict:
    """Validate RIFF boundaries and the supported PCM subset without decoding."""
    size = path.stat().st_size
    with path.open("rb") as source:
        header = source.read(12)
        if len(header) != 12 or header[:4] != b"RIFF" or header[8:] != b"WAVE":
            raise ImportErrorDetail(f"{path.name}: expected a RIFF/WAVE file.")
        if struct.unpack_from("<I", header, 4)[0] + 8 != size:
            raise ImportErrorDetail(f"{path.name}: RIFF size does not match the file; export a complete WAV.")
        fmt = None
        data_size = None
        while source.tell() < size:
            chunk = source.read(8)
            if len(chunk) != 8:
                raise ImportErrorDetail(f"{path.name}: incomplete WAV chunk header.")
            chunk_id, length = struct.unpack("<4sI", chunk)
            end = source.tell() + length
            # Some valid WAV exports omit the padding byte on the final chunk.
            # Interior odd-sized chunks still need padding to locate the next one.
            padded_end = end if end == size else end + (length & 1)
            if padded_end > size:
                raise ImportErrorDetail(f"{path.name}: truncated WAV chunk.")
            if chunk_id == b"fmt ":
                if fmt is not None or length < 16:
                    raise ImportErrorDetail(f"{path.name}: invalid or duplicate format chunk.")
                fmt = struct.unpack("<HHIIHH", source.read(16))
            elif chunk_id == b"data":
                if data_size is not None:
                    raise ImportErrorDetail(f"{path.name}: multiple data chunks are unsupported.")
                data_size = length
            source.seek(padded_end)
        if fmt is None or data_size is None:
            raise ImportErrorDetail(f"{path.name}: WAV needs a format chunk and data chunk.")
        tag, channels, rate, byte_rate, block_align, bits = fmt
        if tag != 1 or channels not in (1, 2) or bits not in (16, 24):
            raise ImportErrorDetail(f"{path.name}: use mono or stereo 16-bit or 24-bit integer PCM WAV (format tag 1).")
        expected_align = channels * (bits // 8)
        if rate <= 0 or block_align != expected_align or byte_rate != rate * block_align:
            raise ImportErrorDetail(f"{path.name}: invalid PCM sample rate or block alignment.")
        if data_size == 0 or data_size % block_align:
            raise ImportErrorDetail(f"{path.name}: audio data must contain complete nonempty sample frames.")
        return {"sample_rate": rate, "channels": channels, "bits_per_sample": bits,
                "frame_count": data_size // block_align, "format_tag": tag}


def create_project(destination: str | Path, stems: list[str | Path], *,
                   alignment_confirmed: bool, no_protected_regions: bool,
                   protected_regions: list[dict] | None = None) -> dict:
    """Validate all inputs and create a new manifest without changing originals."""
    if alignment_confirmed is not True:
        raise ImportErrorDetail("Confirm that every stem starts at the same timeline frame zero.")
    if protected_regions is not None and not isinstance(protected_regions, list):
        raise ImportErrorDetail("Protected regions must be a list.")
    regions = protected_regions or []
    if (no_protected_regions is True and regions) or (not regions and no_protected_regions is not True):
        raise ImportErrorDetail("Define protected regions or explicitly confirm that there are none.")
    if not stems:
        raise ImportErrorDetail("Select at least one stem.")
    dest = Path(destination).expanduser().resolve()
    if dest.exists():
        raise ImportErrorDetail(f"Project destination already exists: {dest}. Choose a new directory.")
    entries = []
    seen = set()
    expected = None
    try:
        for supplied in stems:
            path = Path(supplied).expanduser().resolve(strict=True)
            if not path.is_file():
                raise ImportErrorDetail(f"{path}: select a regular WAV file.")
            # Resolving links and checking samefile prevents importing the same source twice.
            if any(os.path.samefile(path, other) for other in seen):
                raise ImportErrorDetail(f"{path.name}: the same source was selected more than once.")
            seen.add(path)
            before = _hash_file(path)
            info = _inspect_wav(path)
            after = _hash_file(path)
            if before != after:
                raise ImportErrorDetail(f"{path.name}: source changed during import; restore it and retry.")
            shape = (info["sample_rate"], info["frame_count"])
            if expected is not None and shape != expected:
                raise ImportErrorDetail(f"{path.name}: all stems must have the same sample rate and frame count; export aligned stems and retry.")
            expected = shape
            entries.append({"id": str(uuid.uuid4()), "source_path": str(path), "sha256": before, **info})
        # Recheck earlier files after inspecting the last source.
        for entry in entries:
            if _hash_file(Path(entry["source_path"])) != entry["sha256"]:
                raise ImportErrorDetail(f"{Path(entry['source_path']).name}: source changed during import; restore it and retry.")
        saved_regions = []
        for region in regions:
            if not isinstance(region, dict) or set(region) != {"stem_index", "start_frame", "end_frame"}:
                raise ImportErrorDetail("Each protected region needs a stem and frame bounds.")
            index, start, end = region["stem_index"], region["start_frame"], region["end_frame"]
            if ((index is not None and (type(index) is not int or not 0 <= index < len(entries))) or
                    type(start) is not int or type(end) is not int or not 0 <= start < end <= expected[1]):
                raise ImportErrorDetail("Protected regions must use a valid stem and frame range.")
            saved_regions.append({"stem_id": None if index is None else entries[index]["id"],
                                  "start_frame": start, "end_frame": end})
        manifest = {"schema_version": 1, "project_id": str(uuid.uuid4()),
                    "revision_id": str(uuid.uuid4()), "alignment_confirmed": True,
                    "protected_regions": saved_regions, "stems": entries}
        dest.mkdir(parents=False, exist_ok=False)
        # Publish only a complete manifest, without replacing an existing path.
        temporary = dest / f".project-{uuid.uuid4().hex}.tmp"
        try:
            try:
                with temporary.open("x", encoding="utf-8", newline="\n") as output:
                    # Escaping preserves POSIX surrogate-escaped filenames in UTF-8 JSON.
                    json.dump(manifest, output, ensure_ascii=True, indent=2)
                    output.write("\n")
                    output.flush()
                    os.fsync(output.fileno())
                _publish_manifest(temporary, dest / "project.json")
            finally:
                temporary.unlink(missing_ok=True)
        except BaseException:
            # Only remove the directory we created, and only if it is empty.
            # Never remove other files that may have appeared concurrently.
            try:
                dest.rmdir()
            except OSError:
                pass
            raise
        return manifest
    except ImportErrorDetail:
        raise
    except (OSError, struct.error) as exc:
        raise ImportErrorDetail(f"Could not import project: {exc}. Check the file, permissions and filesystem support, then retry.") from exc
