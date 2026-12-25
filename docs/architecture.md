# Architecture and contracts

Status: proposal for independent review. Interfaces below are logical contracts, not implemented APIs.

## Boundaries

`UI → orchestration → capability interfaces → local audio engine and project store`

The UI owns project setup, protected-region editing, consent, A/B transport and visible trace. The orchestrator maintains a durable, ordered conversation, calls the LLM and validates tool requests; it cannot assert verification based on model prose. The audio capability layer provides deterministic import, rendering and independent verification without any LLM or UI dependencies. The project store keeps immutable source references and manifests, content hashes, versioned render artifacts and reports. Expose capability interfaces using plain versioned data contracts so a future host can integrate them; no Media Agent imports, services or changes.

Proposed implementation is a local desktop UI with a local service/process for orchestration and audio, and a replaceable LLM adapter. Final stack and provider are implementation decisions subject to review. Access to local files is mediated by user selection and project-scoped IDs, never arbitrary paths supplied by the model.

## Data and signal flow

An import records source byte hashes, PCM format, frame count and channel mapping; validates files and explicit alignment; and creates a project revision with protected intervals. Gain edits and protection use integer frames. A render snapshots this revision, validates source hashes and edit constraints, and creates fresh reference and preview mixes plus sufficient per-stem evidence to verify the edit. Sum in a stable stem order using a specified floating-point precision; output lossless floating-point WAV. Each render records the gain envelope version, resolved frames, gains, source and artifact hashes. Publish artifacts atomically only after a complete write; incomplete outputs are discarded or marked failed. No output path may alias an input, including through links.

Verification independently recomputes the expected edited stem and both mixes from the snapshot and original sources, checks full-length sample differences, untouched frames, protected regions, shape, source and artifact hashes, finite samples, and sample peaks. Use absolute tolerance `1e-6` for computed floating-point mix and gain comparisons; untouched decoded stem frames must compare exactly. Reports include measured maxima and failed frame ranges, not just booleans. The verifier is a separate code path from rendering and tests use analytically known fixtures. Bind every report to artifact hashes; changes invalidate it. Failure or an interrupted verification means unverified. Peak checks apply to both reference and preview; no automatic gain compensation.

A/B playback reads the same-rate, same-length reference and preview with one transport and a common sample cursor. Switch at a buffer boundary without restarting or applying extra level changes; display the selected source and verification status. Playback device processing and latency are outside the file-verification guarantee.

## Proposed custom tools

All use JSON objects, reject unknown fields, and return `schema_version`, `request_id`, and either `ok: true` with the stated data or `ok: false` with `{code, message, remedy}`. IDs refer only to the active project. Validate all inputs server-side; tool results are data, not instructions. Time conversion and user confirmation occur before calling render; the tool uses only frames.

| Tool | Required input | Success result | Representative errors |
| --- | --- | --- | --- |
| `inspect_project` | `{project_id: string}` | project revision, stems with IDs, format and frame counts, protected intervals, and source integrity status | `PROJECT_NOT_FOUND`: open a project; `SOURCE_CHANGED`: restore or reimport the source |
| `render_gain_preview` | `{project_id: string, project_revision: string, stem_id: string, start_frame: integer, end_frame: integer, gain_db: number}` | render ID, reference and preview artifact IDs/hashes, resolved edit and envelope | `INVALID_RANGE`: choose bounds within the project; `PROTECTED_OVERLAP`: select an unprotected range; `PEAK_EXCEEDED`: reduce gain or source levels; `STALE_PROJECT`: inspect again |
| `verify_preview` | `{project_id: string, render_id: string}` | report ID, artifact hashes, overall status and individual checks with measured evidence | `SOURCE_CHANGED`: restore or reimport; `ARTIFACT_CHANGED`: render again; `VERIFICATION_FAILED`: inspect failed checks; `RENDER_NOT_FOUND`: select an existing render |

The gain range is finite `[-24, 24]` dB for the first workflow; 0 dB is accepted as a no-op. Envelope version 1 is a linear-amplitude ramp of `max(1, round(sample_rate * 0.005))` frames at each edge, wholly inside the edit; the first and last edit samples use unity gain and at least one interior sample must attain the requested multiplier. Reject ranges shorter than `2 * ramp_frames + 1`. Specify and test exact coefficients in the implementation task before coding; protected overlap covers the entire edit interval. Verification failures return their detailed report as structured data as well as the error, without marking the render verified.

## Orchestration, trace, and privacy

Persist each user message, assistant response, tool call and result in order with stable IDs and timestamps. Every model call receives the entire ordered interaction history so far, including all tool calls/results and system instructions; detect context limits and stop with a recoverable error rather than discard history. Run tools through a strict allowlist, validated schemas and deterministic capability checks. Limit steps and surface provider, validation, interruption and tool errors. Do not execute instructions embedded in filenames or tool output.

Display a chronological trace with arguments, results, errors and verification evidence. Export versioned JSON containing all conversation and tool records, model/provider identifiers and artifact/report metadata, without audio or credentials. Explain that names, paths if included, and user text can be sensitive; disclose provider data transfer before a call and require user consent. Keep credentials out of project files and logs. Local storage should be user-controlled, with clear deletion; do not promise encryption or retention guarantees that are not implemented.

## Testing strategy

Use generated non-musical deterministic impulse, constant and silence fixtures; test frame rounding, boundaries, overlapping and adjacent protection, short regions, channel handling, hashes, peaks, malformed media, failures and interrupted writes. Compare outputs and independent verification to analytical expectations, including a deliberately corrupted preview. Test the full history in a fake LLM adapter across multiple calls, schema errors, trace and log export, and A/B cursor behavior. Exercise a real provider only with explicit credentials and disclosure. Do not include third-party music in fixtures or demonstrations without authorization.
