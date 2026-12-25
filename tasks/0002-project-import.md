# Task 0002: Project setup and stem import

Status: proposed for independent review. Branch: `task/0002-project-import`.

## Outcome

Create a standalone local project manifest from explicitly aligned, user-selected WAV stems while preserving originals in place.

## Scope and acceptance

- Provide a minimal Python project and reusable import capability for the future application UI, with no Media Agent dependency.
- Accept RIFF/WAVE format-tag 1, mono or stereo, 16- or 24-bit integer PCM only. Validate complete, well-formed files, matching sample rates and frame counts, and explicit confirmation of shared frame-zero alignment.
- Record stable project, revision and stem IDs, resolved source paths, format metadata and SHA-256 hashes. Record explicitly whether protected regions exist; this task supports an explicit empty set, with region editing deferred to a later task.
- Reference original files in place; never overwrite them. Detect a source that changes during import and fail without creating a valid project. Reject invalid files with actionable errors.
- Store the manifest in a newly created project directory, without overwriting existing projects. A failed import must not publish a valid manifest.
- Publish with an atomic non-overwriting rename on Windows, Linux or macOS, without requiring hard links. If the platform or filesystem cannot provide that operation, fail safely rather than replace a file.
- Test compatible mono/stereo and 16/24-bit files, malformed and unsupported WAVs, alignment and shape mismatches, unchanged originals, existing destinations, and changed sources.

## Out of scope

Rendering, agent calls, UI, playback and Media Agent integration. Protected-region editing and source revalidation during render/verification belong to later tasks.

## Verification

Run `python -m unittest discover -s tests -v`. Independent Cursor/Grok review is required before merge.
