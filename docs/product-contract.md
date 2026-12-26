# Product contract

Status: proposed; implementation starts only after independent review.

## Audience and outcome

A producer or mixing engineer imports stems they are authorized to use, asks for a gain adjustment over a time range, and receives an inspectable, verified preview. The user retains creative control and can compare it with the original. The application is standalone and must not depend on or modify Media Agent.

## First workflow

1. Import one or more local, already aligned mono or stereo PCM WAV stems. The project references the selected files in place rather than copying them; it records their hashes and requires the files to remain available and unchanged. The user confirms their shared timeline origin and specifies protected regions, including which stems they apply to. A project with no protected regions must say so explicitly.
2. Inspect the imported project and request, for example, “Lower Lead Vocal by 2 dB from 12.0 to 18.0 seconds.” If the stem or bounds are ambiguous, ask rather than guess. The application, not the model, converts times to frames and displays the resolved stem, bounds, gain and protected-region implications. The user confirms that exact edit before each render; a confirmation is invalidated by any change to those values or the project revision.
3. Render a new preview of the complete mix from the imported stems and a corresponding unedited reference mix using the same summing path. The requested gain applies only to the selected stem. No file is overwritten.
4. Automatically run verification after every successful render, checking source integrity, timeline and channel shape, edit confinement, protected regions, and peak limits. Show individual results and evidence; a failed, interrupted or incomplete check cannot be labeled verified. An unverified render may be auditioned only with its status clearly visible.
5. Compare reference and preview at the same timeline position with synchronized A/B switching and an obvious verification status. Export the preview and conversation/tool log on request.

## Media and timeline contract

- Accept RIFF/WAVE format-tag 1, signed 16-bit or signed 24-bit integer PCM only, with one or two channels. Decode each signed integer sample `s` as `s / 2^(bits-1)` in binary64; reject malformed, truncated, extensible, floating-point, compressed and other formats. Inputs must share sample rate and frame count; each begins at frame zero. Reject mismatches rather than resample, pad, trim, or infer offsets. Mono is duplicated to stereo for the mix; stereo is preserved.
- Use integer sample frames and half-open intervals `[start, end)`. Convert a user time in seconds to the nearest frame, with half-frame ties rounded up, and display the resolved bounds before rendering. Require `0 <= start < end <= frame_count`.
- Protected intervals are half-open and scoped to a stem or all stems. Any intersection with an edit, including a transition, is rejected; do not split or silently alter the requested edit. Outside the edit interval the edited stem's decoded sample values remain identical to its original. Other stems are unchanged.
- Apply linear amplitude gain `10^(dB/20)` with the exact envelope defined in the [architecture](architecture.md#gain-envelope). Do not normalize, limit, resample, time-stretch, or shift audio. Compute gain and sum in binary64, and write stereo 32-bit IEEE floating-point WAV, rounding samples to binary32 nearest, ties to even. Reject non-finite samples and either mix if its absolute sample peak exceeds 1.0 before output rounding. If the unedited reference already exceeds 1.0, reject the render even if the edit would reduce the preview peak; tell the user to revise the supplied source levels and reimport. Sample peak is not a true-peak or loudness guarantee.
- Preserve original files byte-for-byte, recording SHA-256 hashes at import and checking them before render and verification. Originals are read-only inputs; previews and reference are separate project-owned artifacts. Stop if a source changes or is unavailable. Never replace a verified artifact after verification; bind reports to SHA-256 hashes of inputs, parameters, and outputs as specified in the architecture.

## Acceptance criteria

- A supplied compatible project can complete the workflow without changing originals. At least two LLM calls in one interaction each include the full ordered history available at that point, including prior user/assistant messages and tool calls/results. If history exceeds provider limits, stop and explain; do not silently truncate or summarize it.
- A valid edit affects only the specified stem and frames, retains frame count, sample rate and alignment, and leaves protected samples unchanged. For verification, untouched decoded stem frames compare exactly by numerical value; edited frames compare to the independently computed binary64 envelope with absolute tolerance `1e-6`. Both output mixes compare to independently computed, binary32-rounded expected mixes with absolute tolerance `1e-6` per sample. The architecture specifies the per-stem evidence used for these checks.
- An overlapping protected region, missing or modified source, invalid bounds, unsupported format, non-finite sample, or peak above 1.0 yields an actionable error, no verified preview, and no overwrite. A failed verification cannot be bypassed by model text.
- The UI displays ordered tool calls, arguments, results and errors, and individual verification checks. The user can export a versioned log containing the full conversation and trace, with sensitive data handling clearly disclosed before export.
- Synchronized A/B playback preserves sample position, channel mapping and gain; switching does not restart playback. UI must distinguish an unverified or failed preview. Demonstrate success and a rejected protected-region edit.

## Boundaries

Initial delivery excludes DAW integration, arbitrary effects, mastering, stem separation, resampling, source generation, automatic creative decisions, cloud media storage, collaboration, and Media Agent integration. A single bounded regional EQ band is an explicit extension to the original gain-only workflow; it follows the verification and preservation requirements above. A later integration can reuse documented capability interfaces without coupling this project to Media Agent.

## Product decisions to review

Local-first desktop operation is proposed. Media stays local; text, tool arguments and results may be sent to the selected LLM provider, so the UI must disclose that before use. Select a provider and platform during implementation after review; do not claim offline operation for the agent. Provide explicit project deletion and log export controls; avoid logging media bytes or secrets.
