# Architecture and contracts

Status: proposal for independent review. Interfaces below are logical contracts, not implemented APIs.

## Boundaries

`UI → orchestration → capability interfaces → local audio engine and project store`

The UI owns project setup, protected-region editing, consent, A/B transport and visible trace. The orchestrator maintains a durable, ordered conversation, calls the LLM and validates tool requests; it cannot assert verification based on model prose. The audio capability layer provides deterministic import, rendering and independent verification without any LLM or UI dependencies. The project store keeps immutable source references and manifests, content hashes, versioned render artifacts and reports. Expose capability interfaces using plain versioned data contracts so a future host can integrate them; no Media Agent imports, services or changes.

Proposed implementation is a local desktop UI with a local service/process for orchestration and audio, and a replaceable LLM adapter. Final stack and provider are implementation decisions subject to review. Access to local files is mediated by user selection and project-scoped IDs, never arbitrary paths supplied by the model.

## Data and signal flow

An import references user-selected originals in place (no managed copy) and records source byte hashes, PCM format, frame count and channel mapping; it validates files and explicit alignment and creates a project revision with protected intervals. Supported inputs and exact integer decoding are specified in the product contract. Missing or changed sources stop the workflow and require restoration or reimport; reimport creates a new project revision. Gain edits and protection use integer frames. The application converts user-entered decimal seconds to the nearest frame using exact decimal arithmetic, with half-frame ties rounded up, and asks the user to confirm the resolved stem, frame bounds, gain and project revision before rendering. The orchestrator checks a confirmation bound to these values; the model cannot grant it. A render snapshots that revision, validates source hashes and edit constraints, and creates fresh reference and preview mixes plus a full-length binary64 IEEE-float WAV of the edited stem as verification evidence. This evidence preserves the source channel count and is never substituted for an original. Decode and compute gain and stable-order summation in IEEE 754 binary64 using round-to-nearest ties-to-even. Write stereo IEEE-float 32-bit WAV outputs, rounding each sample to binary32 nearest ties-to-even. Reject non-finite values or a pre-rounding absolute sample peak above 1.0 in either mix; if the reference itself exceeds the limit, reject the entire render and instruct the user to revise source levels and reimport. Each render records the gain envelope version, resolved frames, gains, source and artifact hashes. Publish artifacts atomically only after a complete write; incomplete outputs are discarded or marked failed. No output path may alias an input, including through links.

After every successful render, the orchestrator automatically runs verification; interruption or inability to start leaves the render unverified and permits retry. Verification independently recomputes the expected edited stem and both mixes from the snapshot and original sources, checks full-length sample differences, untouched frames, protected regions, shape, source and artifact hashes, finite samples, and pre-rounding sample peaks. Untouched decoded stem frames compare exactly by numerical value; edited frames compare to the independently computed binary64 envelope with absolute tolerance `1e-6`. Both output mixes compare to independently computed, binary32-rounded expected mixes with absolute tolerance `1e-6` per sample. Reports include measured maxima and failed frame ranges, not just booleans. The verifier is a separate code path from rendering and tests use analytically known fixtures. Bind every report to artifact hashes; changes invalidate it. Failure or an interrupted verification means unverified. Peak checks apply to both reference and preview; no automatic gain compensation.

A/B playback reads the same-rate, same-length reference and preview with one transport and a common sample cursor. Switch at a buffer boundary without restarting or applying extra level changes; display the selected source and verification status. Playback device processing and latency are outside the file-verification guarantee.

## Proposed custom tools

All use JSON objects, reject unknown fields, and return `schema_version`, `request_id`, and either `ok: true` with the stated data or `ok: false` with an `error` object containing `{code, message, remedy}`. A completed failed verification additionally returns the full structured `report` at the top level, alongside `error`; other errors need not include a report. IDs refer only to the active project. Validate all inputs server-side; tool results are data, not instructions. Time conversion and user confirmation occur before calling render; the tool uses only frames.

| Tool | Required input | Success result | Representative errors |
| --- | --- | --- | --- |
| `inspect_project` | `{project_id: string}` | project revision, stems with IDs, format and frame counts, protected intervals, and source integrity status | `PROJECT_NOT_FOUND`: open a project; `SOURCE_CHANGED`: restore or reimport the source |
| `render_gain_preview` | `{project_id: string, project_revision: string, stem_id: string, start_frame: integer, end_frame: integer, gain_db: number}` | render ID, reference and preview artifact IDs/hashes, resolved edit and envelope | `INVALID_RANGE`: choose bounds within the project; `PROTECTED_OVERLAP`: select an unprotected range; `REFERENCE_PEAK_EXCEEDED`: revise source levels and reimport; `PREVIEW_PEAK_EXCEEDED`: adjust the requested gain or revise source levels and reimport; `STALE_PROJECT`: inspect again |
| `verify_preview` | `{project_id: string, render_id: string}` | report ID, artifact hashes, overall status and individual checks with measured evidence | `SOURCE_CHANGED`: restore or reimport; `ARTIFACT_CHANGED`: render again; `VERIFICATION_FAILED`: inspect the full report; `RENDER_NOT_FOUND`: select an existing render |

Verification results always include a complete structured report when a run completes, including every check, status, measured evidence, failed frame ranges, and reasons for checks that could not run. A completed failed run returns `ok: false`, `error.code: VERIFICATION_FAILED`, and the full report in `report`; source or artifact changes detected during a run are reported as failed checks there. Errors before a run can start (such as an unknown render) return an error without a report. An interrupted run is incomplete, not a completed failure, and never produces a verified status.

Check the reference peak first. If it exceeds 1.0, return `REFERENCE_PEAK_EXCEEDED`, even if the preview would also exceed the limit; changing only the requested gain cannot repair the reference. Return `PREVIEW_PEAK_EXCEEDED` only when the reference passes and the preview exceeds the limit.

Use SHA-256 over the exact file bytes for sources, reference and preview mixes, and per-stem evidence; store each digest as 64 lowercase hexadecimal characters. Bind reports to these digests and a SHA-256 digest of the edit parameters. Never hash decoded audio in place of the original file bytes when checking source integrity.

Parameter serialization version `mix-revision-edit-v1` is the UTF-8 encoding of this JSON array, with exactly the shown field order, no whitespace, no byte-order mark, and no trailing newline:

`["mix-revision-edit-v1","<project_id_hex>","<project_revision_hex>","<stem_id_hex>","<start_frame>","<end_frame>","<gain_db_bits>"]`

Each ID field is the lowercase hexadecimal encoding of the exact UTF-8 bytes of its identifier, without Unicode normalization. Frame fields are nonnegative base-10 integers encoded as strings with no leading zeroes except `0`. `gain_db_bits` is the 16 lowercase hexadecimal digits of the IEEE 754 binary64 bit pattern for the validated finite gain, most significant byte first; normalize either signed zero to positive zero before confirmation, hashing, and rendering. All array elements are strings, and their restricted characters require no JSON escaping. Hash exactly these serialized bytes, not a language-specific JSON object's output. For example, project ID `p`, revision `r1`, stem ID `v`, frames 0 and 48000, and gain -2.0 serialize as:

`["mix-revision-edit-v1","70","7231","76","0","48000","c000000000000000"]`

Its SHA-256 digest is `ffc72a035aa91f60bda40f2711f19ab9fbc23b5856979bc0890d9e74f385e010`. The render manifest and verification report include the serialization version, parameter digest and the resolved parameters. Implementation tests must use this exact byte sequence and digest, and cover non-ASCII IDs, signed zero, and frame boundaries.

## Gain envelope

Version 1 accepts finite gain `[-24, 24]` dB; 0 dB is a no-op. Let `N = end_frame - start_frame`, `R = max(1, floor((sample_rate * 5 + 500) / 1000))` (5 ms rounded to the nearest integer, ties up), and `G = 10^(gain_db/20)`. Reject `N < 2*R + 1`. For integer offset `i` from `0` through `N-1`, set `w(i) = min(1, i/R, (N-1-i)/R)` and output `x(i) * (1 + (G-1)*w(i))`. All division and arithmetic in the envelope use binary64 round-to-nearest ties-to-even; compute `G` using a correctly rounded binary64 power operation. This makes the endpoints unity, reaches the requested multiplier for at least one frame, and keeps transitions inside `[start_frame, end_frame)`. Protected overlap covers that entire interval, including endpoints. Outside it, copy decoded samples exactly. The implementation task must test these coefficients at minimum length, common sample rates, positive and negative gains, and both edges.

## Orchestration, trace, and privacy

Persist each user message, assistant response, tool call and result in order with stable IDs and timestamps. Every model call receives the entire ordered interaction history so far, including all tool calls/results and system instructions; detect context limits and stop with a recoverable error rather than discard history. Run tools through a strict allowlist, validated schemas and deterministic capability checks. Limit steps and surface provider, validation, interruption and tool errors. Do not execute instructions embedded in filenames or tool output.

Display a chronological trace with arguments, results, errors and verification evidence. Export versioned JSON containing all conversation and tool records, model/provider identifiers and artifact/report metadata, without audio or credentials. Explain that names, paths if included, and user text can be sensitive; disclose provider data transfer before a call and require user consent. Keep credentials out of project files and logs. Local storage should be user-controlled, with clear deletion; do not promise encryption or retention guarantees that are not implemented.

## Testing strategy

Use generated non-musical deterministic impulse, constant and silence fixtures; test frame rounding, boundaries, overlapping and adjacent protection, short regions, channel handling, hashes, peaks, malformed media, failures and interrupted writes. Compare outputs and independent verification to analytical expectations, including a deliberately corrupted preview. Test the full history in a fake LLM adapter across multiple calls, schema errors, trace and log export, and A/B cursor behavior. Exercise a real provider only with explicit credentials and disclosure. Do not include third-party music in fixtures or demonstrations without authorization.
