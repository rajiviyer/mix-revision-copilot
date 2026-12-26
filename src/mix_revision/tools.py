"""Project-scoped tool schemas and deterministic capability dispatch."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
import math
from pathlib import Path
import uuid

from .project import _hash_file
from .render import RenderError, _eq_parameter_digest, _parameter_digest, render_eq_preview, render_gain_preview
from .verify import VerificationError, _directory, _regular_file, report_is_current, verify_preview


def _schema(properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


SCHEMAS = {
    "inspect_project": _schema({"project_id": {"type": "string"}}),
    "render_gain_preview": _schema({
        "project_id": {"type": "string"}, "project_revision": {"type": "string"},
        "stem_id": {"type": "string"}, "start_frame": {"type": "integer"},
        "end_frame": {"type": "integer"}, "gain_db": {"type": "number"}}),
    "render_eq_preview": _schema({
        "project_id": {"type": "string"}, "project_revision": {"type": "string"},
        "stem_id": {"type": "string"}, "start_frame": {"type": "integer"},
        "end_frame": {"type": "integer"}, "gain_db": {"type": "number"}, "frequency_hz": {"type": "number"}}),
    "verify_preview": _schema({"project_id": {"type": "string"}, "render_id": {"type": "string"}}),
}

DESCRIPTIONS = {
    "inspect_project": "Inspect the active project's stems, protection and source integrity.",
    "render_gain_preview": "Render a single confirmed regional gain edit in integer frames; verification runs automatically.",
    "render_eq_preview": "Render one confirmed regional peaking EQ band (Q=1); verification runs automatically.",
    "verify_preview": "Independently verify an existing render; return the complete report on failure.",
}

TOOL_DEFINITIONS = [
    {"type": "function", "name": name, "description": DESCRIPTIONS[name],
     "parameters": schema, "strict": True} for name, schema in SCHEMAS.items()
]


def seconds_to_frame(seconds: str, sample_rate: int) -> int:
    """Convert decimal seconds to the nearest frame, with ties rounded up."""
    if not isinstance(seconds, str) or not seconds or len(seconds) > 100 or type(sample_rate) is not int or not 0 < sample_rate <= 0xFFFFFFFF:
        raise ValueError("Provide decimal seconds and a positive integer sample rate.")
    try:
        value = Decimal(seconds)
        if not value.is_finite() or value < 0 or value > Decimal("1000000000"):
            raise ValueError("Seconds must be a finite nonnegative value within the supported range.")
        # Multiplication by an integer is exact at this precision for the bounded input.
        from decimal import localcontext
        with localcontext() as context:
            context.prec = 160
            return int((value * sample_rate).to_integral_value(rounding=ROUND_HALF_UP))
    except InvalidOperation as exc:
        raise ValueError("Enter seconds as a decimal number.") from exc


def _reject_constant(value):
    raise ValueError("Non-finite numbers are not allowed.")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate argument fields are not allowed.")
        result[key] = value
    return result


def validate_arguments(name, raw):
    if name not in SCHEMAS:
        raise ValueError("Unknown tool. Choose an available tool.")
    if not isinstance(raw, str) or len(raw) > 65536:
        raise ValueError("Tool arguments must be a JSON object within the size limit.")
    try:
        args = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except (ValueError, TypeError, RecursionError) as exc:
        raise ValueError("Tool arguments must be valid JSON with unique fields and finite numbers.") from exc
    properties = SCHEMAS[name]["properties"]
    if not isinstance(args, dict) or set(args) != set(properties):
        raise ValueError("Provide exactly the fields required by the tool schema.")
    for key, schema in properties.items():
        value = args[key]
        kind = schema["type"]
        try:
            invalid = (kind == "string" and (not isinstance(value, str) or not value or len(value) > 1024) or
                       kind == "integer" and type(value) is not int or
                       kind == "number" and (isinstance(value, bool) or not isinstance(value, (int, float)) or
                                             not math.isfinite(value)))
        except OverflowError:
            invalid = True
        if invalid:
            raise ValueError(f"Invalid {key}: expected {kind}.")
    return args


def ok(data, request_id=None):
    return {"schema_version": 1, "request_id": request_id or str(uuid.uuid4()), "ok": True, "data": data}


def error(code, message, remedy, request_id=None, **extra):
    return {"schema_version": 1, "request_id": request_id or str(uuid.uuid4()), "ok": False,
            "error": {"code": code, "message": message, "remedy": remedy}, **extra}


class ProjectTools:
    """An active project selected by the host, never a model-supplied path."""

    def __init__(self, project_dir):
        self.root = Path(project_dir).expanduser().resolve(strict=True)
        project, _ = self._project()
        self.project_id = project["project_id"]
        self._confirmation = None

    def _project(self):
        path = self.root / "project.json"
        try:
            before = _hash_file(path)
            project = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(project, dict) or type(project.get("schema_version")) is not int or
                    project["schema_version"] != 1 or not isinstance(project.get("project_id"), str) or
                    not isinstance(project.get("revision_id"), str) or not isinstance(project.get("stems"), list) or
                    not isinstance(project.get("protected_regions"), list) or _hash_file(path) != before):
                raise ValueError("Invalid project manifest")
            return project, before
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ValueError("Cannot read the active project; reopen or reimport it.") from exc

    def clear_confirmation(self):
        self._confirmation = None

    def _renders(self):
        """Find project render IDs so interrupted work can be verified later."""
        root = self.root / "renders"
        if not root.exists():
            return []
        _directory(root)
        found = []
        for folder in root.iterdir():
            try:
                if str(uuid.UUID(folder.name)) != folder.name:
                    continue
                _directory(folder)
                manifest = folder / "render.json"
                _regular_file(manifest)
                record = json.loads(manifest.read_text(encoding="utf-8"))
                if record.get("project_id") == self.project_id and record.get("render_id") == folder.name:
                    found.append({"render_id": folder.name, "status": "unverified"})
            except (OSError, ValueError, TypeError, AttributeError):
                continue
        return sorted(found, key=lambda item: item["render_id"])

    def confirm(self, args, *, expected_project_sha256=None):
        """Called only by the trusted host after showing this exact edit to the user."""
        self._confirmation = None
        is_eq = isinstance(args, dict) and "frequency_hz" in args
        parsed = validate_arguments("render_eq_preview" if is_eq else "render_gain_preview", json.dumps(args, allow_nan=False))
        project, project_hash = self._project()
        if expected_project_sha256 is not None and project_hash != expected_project_sha256:
            raise ValueError("Project changed; inspect and confirm the edit again.")
        if parsed["project_id"] != self.project_id or project["project_id"] != self.project_id or parsed["project_revision"] != project["revision_id"]:
            raise ValueError("Project changed; inspect and confirm the edit again.")
        if parsed["stem_id"] not in [s.get("id") for s in project["stems"]]:
            raise ValueError("Select a stem from the active project.")
        gain = parsed["gain_db"]
        if not -24 <= gain <= 24 or parsed["start_frame"] < 0 or parsed["end_frame"] <= parsed["start_frame"]:
            raise ValueError("Enter a valid frame range and gain between -24 and 24 dB.")
        if is_eq:
            stem = next(s for s in project["stems"] if s["id"] == parsed["stem_id"])
            if not -12 <= gain <= 12 or not 20 <= parsed["frequency_hz"] <= min(20000, stem["sample_rate"] * 0.49):
                raise ValueError("Choose an EQ gain from -12 to 12 dB and a valid frequency for the sample rate.")
            digest = _eq_parameter_digest(self.project_id, parsed["project_revision"], parsed["stem_id"],
                parsed["start_frame"], parsed["end_frame"], float(gain), float(parsed["frequency_hz"]))
        else:
            digest = _parameter_digest(self.project_id, parsed["project_revision"], parsed["stem_id"],
                                       parsed["start_frame"], parsed["end_frame"], float(gain))
        self._confirmation = (digest, project_hash)
        return parsed

    def invoke(self, name, raw, *, automatic_trace=None):
        request_id = str(uuid.uuid4())
        try:
            args = validate_arguments(name, raw)
        except ValueError as exc:
            return error("INVALID_ARGUMENTS", str(exc), "Use the tool schema and provide the required fields.", request_id)
        if args["project_id"] != self.project_id:
            return error("PROJECT_NOT_FOUND", "That project is not active.", "Open the requested project in the application.", request_id)
        try:
            project, manifest_hash = self._project()
            if project["project_id"] != self.project_id:
                self.clear_confirmation()
                return error("PROJECT_NOT_FOUND", "The active project changed.", "Reopen the project.", request_id)
            if name == "inspect_project":
                stems = []
                for stem in project["stems"]:
                    source = Path(stem["source_path"])
                    try:
                        intact = _hash_file(source) == stem["sha256"]
                    except OSError:
                        intact = False
                    if not intact:
                        return error("SOURCE_CHANGED", f"{source.name}: source is missing or changed.",
                                     "Restore the original source or reimport the project.", request_id)
                    stems.append({key: stem[key] for key in ("id", "sha256", "sample_rate", "channels", "bits_per_sample", "frame_count", "format_tag")})
                    stems[-1]["name"] = source.name
                    stems[-1]["source_integrity"] = "intact"
                if _hash_file(self.root / "project.json") != manifest_hash:
                    return error("STALE_PROJECT", "The project changed during inspection.",
                                 "Inspect the project again.", request_id)
                return ok({"project_id": self.project_id, "project_revision": project["revision_id"],
                           "stems": stems, "protected_regions": project["protected_regions"],
                           "renders": self._renders()}, request_id)
            if name == "verify_preview":
                return self._verify(args["render_id"], request_id)
            is_eq = name == "render_eq_preview"
            digest = (_eq_parameter_digest(self.project_id, args["project_revision"], args["stem_id"],
                      args["start_frame"], args["end_frame"], float(args["gain_db"]), float(args["frequency_hz"])) if is_eq else
                      _parameter_digest(self.project_id, args["project_revision"], args["stem_id"],
                                        args["start_frame"], args["end_frame"], float(args["gain_db"])))
            if self._confirmation != (digest, manifest_hash):
                self.clear_confirmation()
                return error("CONFIRMATION_REQUIRED", "This exact edit has not been confirmed by the user.",
                             "Show the resolved edit and request confirmation before rendering.", request_id)
            self.clear_confirmation()  # A confirmation authorizes at most one render attempt.
            options = {"project_revision": args["project_revision"], "stem_id": args["stem_id"],
                       "start_frame": args["start_frame"], "end_frame": args["end_frame"], "gain_db": args["gain_db"],
                       "expected_project_manifest_sha256": manifest_hash}
            if is_eq:
                render = render_eq_preview(self.root, frequency_hz=args["frequency_hz"], **options)
            else:
                render = render_gain_preview(self.root, **options)
            render_data = {key: render[key] for key in ("render_id", "edit", "envelope", "artifacts", "parameter_sha256")}
            verify_args = {"project_id": self.project_id, "render_id": render["render_id"]}
            if automatic_trace:
                automatic_trace("call", verify_args)
            try:
                verification = self._verify(render["render_id"], str(uuid.uuid4()))
            except Exception:
                verification = error("VERIFICATION_UNAVAILABLE", "Verification could not complete; the preview remains unverified.",
                                     "Check project storage and retry verification.")
            if automatic_trace:
                automatic_trace("result", verification)
            if not verification["ok"]:
                return error(verification["error"]["code"], verification["error"]["message"], verification["error"]["remedy"],
                             request_id, render=render_data, verification_call=verify_args, verification=verification,
                             **({"report": verification["report"]} if "report" in verification else {}))
            return ok({"render": render_data, "verification_call": verify_args, "verification": verification}, request_id)
        except RenderError as exc:
            message = "Render failed; check the project files and storage." if exc.code == "RENDER_FAILED" else str(exc)
            return error(exc.code, message, "Review the edit and project, then try again.", request_id)
        except (ValueError, KeyError, TypeError, OSError, OverflowError):
            return error("PROJECT_INVALID", "The project or edit could not be processed.", "Inspect the project and try again.", request_id)

    def _verify(self, render_id, request_id):
        try:
            report = verify_preview(self.root, render_id)
            if report["status"] != "passed":
                return error("VERIFICATION_FAILED", "Verification failed; the preview remains unverified.",
                             "Inspect the report, correct the issue, and render or verify again.", request_id, report=report)
            if not report_is_current(self.root, report):
                return error("ARTIFACT_CHANGED", "Verification is no longer current.",
                             "Check the source and artifacts, then verify again.", request_id, report=report)
            return ok(report, request_id)
        except VerificationError as exc:
            message = "The selected render could not be opened." if exc.code == "RENDER_NOT_FOUND" else "Verification could not complete."
            return error(exc.code, message, "Check the render and project storage, then retry verification.", request_id)
