# Task 0003: Regional gain and preview rendering

Status: proposed for independent review. Branch: `task/0003-regional-gain-render`.

## Outcome

Render a deterministic, full-length reference and regional-gain preview from an imported project, without modifying sources. Results remain unverified until task 0004.

## Acceptance criteria

- Validate project revision, stem, frame bounds, gain and protected intervals before rendering; reject overlaps and invalid or stale inputs.
- Decode supported PCM samples exactly, preserve frame and channel alignment, apply the version 1 gain envelope entirely inside the edit, sum in stable stem order using binary64 and produce stereo IEEE-float32 WAV mixes plus float64 edited-stem evidence.
- Check source hashes before and after reading. Reject a changed or missing source and reference or preview peaks above 1.0 without publishing a successful render.
- Store each render in a new project-owned location, publish only complete artifacts atomically, and record source, artifact and canonical parameter hashes and resolved edit details. Never overwrite source media or an existing render.
- Store the project snapshot with the render. A protected interval is an object with `stem_id` (a stem ID, or `null` for all stems), `start_frame` and `end_frame`; bounds are half-open integer frames.
- Test analytically known signals, boundaries and protection, peaks, source changes, hashes and failed publication. Use non-musical fixtures only. Run Windows and Linux tests when available.

## Boundaries

The user confirmation UI, agent tools, protected-region editing, independent verification and synchronized playback are later tasks. The renderer is a capability callable by those layers; a successful render is explicitly unverified.
