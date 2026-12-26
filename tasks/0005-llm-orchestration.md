# Task 0005: LLM orchestration and custom tools

Build a provider-replaceable orchestration layer, with a working OpenAI Responses adapter, full durable ordered interaction history, and three strictly validated project-scoped tools: inspect, render and verify. Every provider request must include the complete history; context and provider failures must be visible and recoverable without truncation. Provider consent and exact edit confirmation are trusted-host actions, never model tools. Convert decimal seconds to frames without floating-point rounding. Automatically verify every successful render and retain failed reports and unverified render IDs for retry.

Keep credentials and audio out of logs and model requests; preserve local originals. Provide timestamped, durable call/result records usable by the later UI, with explicit failure and interruption states. Test fake multi-call interactions, schemas and hostile inputs, confirmation and consent gates, verification failures, restart behavior and provider errors. Keep UI, playback, user-facing export and demonstration in their planned later tasks.

Depends on tasks 0001–0004. Independent review is pending.
