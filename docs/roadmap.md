# Implementation roadmap

Each reviewable change gets one task file, its own branch from the reviewed base, and a PR. Codex implements; Cursor/Grok independently reviews the PR and feedback is resolved before merge. The task states acceptance criteria, dependencies, verification and evidence. Do not mark review as complete without reviewer input. Task 0001 is the design gate; no implementation begins before its review.

| Task | Scope and reviewable outcome | Depends on |
| --- | --- | --- |
| 0001 | Product contract, architecture, and roadmap | — |
| 0002 | Project skeleton and local project/import manifest; WAV validation, source hashes and explicit alignment | 0001 |
| 0003 | Deterministic regional gain and reference/preview render, including protected-region and peak rejection | 0002 |
| 0004 | Independent verifier, immutable artifact binding and adversarial fixture tests | 0003 |
| 0005 | LLM adapter, full-history orchestration and three validated tools with error handling | 0004 |
| 0006 | Standalone UI: import, protection, request, trace, verification and synchronized A/B | 0005 |
| 0006c | Natural-language gain proposals with clarification and user approval | 0006 |
| 0007 | Readable chat, expandable agent activity and versioned conversation log export | 0006c |
| 0007a | Resizable, more readable desktop workspace | 0007 |
| 0008 | Demonstration and release readiness: reproducible script, authorized stems, YouTube recording and link | 0007a |

Later task files are created with their corresponding changes; this table is a plan, not a claim that tasks or PRs already exist. Adjust boundaries after review without dropping the one-task/branch/PR rule. The YouTube demo must show import, the request, multiple model calls and tool trace, preview verification, synchronized A/B, log export, and rejection of an overlapping protected-region edit. Use producer-supplied media with permission or a licensed recording suitable for public posting; never upload stems, logs or credentials without permission. Publishing requires a configured YouTube account and appropriate access. A link and any publishing limitation belong in the final README when the demo exists.
