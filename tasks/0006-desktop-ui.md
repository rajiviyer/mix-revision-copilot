# Task 0006: Standalone desktop workflow

Build a desktop application for creating or opening a project, selecting aligned stems, defining protected regions, requesting a regional gain edit, confirming the exact resolved frames, viewing the conversation and tool trace, inspecting verification evidence, and comparing a render against its reference with one shared A/B transport.

Require explicit alignment and protection decisions, provider disclosure and consent, and confirmation for each exact edit. Preserve original media, reject overlapping protected edits, and keep failed, stale or interrupted verification visibly unverified. Keep credentials in memory, model calls off the UI thread, and audio processing separate from the UI. Provide a direct desktop launcher and setup instructions.

Test protected-region setup and rejection, frame conversion and confirmation, trace and status handling, synchronized playback cursor and error paths. Use generated non-musical fixtures; do not depend on a live provider or audio device in automated tests. Versioned log export and release demonstration remain in tasks 0007 and 0008.

Depends on tasks 0001–0005. Independent review is pending.
