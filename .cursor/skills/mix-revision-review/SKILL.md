---
name: mix-revision-review
description: Independently reviews every Mix Revision Copilot pull request or change against its task and product contracts. Use for every review and re-review in this repository.
---

# Mix Revision Copilot review

Review independently. Inspect the complete diff and the current code paths affected by it. Read the relevant task file in `tasks/`, `docs/product-contract.md`, `docs/architecture.md`, `docs/roadmap.md`, and `README.md`; also read any additional documents, prior review comments and tests needed to understand the change. Check the current PR head and whether prior findings were addressed.

Review, where applicable:

- Task scope, acceptance criteria, one-task/branch/PR workflow, dependencies and promised validation.
- Original media preservation, source integrity, sample alignment, channel handling, protected regions, gain bounds, peak rejection, output isolation and failure recovery.
- Determinism, numerical rules, hashes, artifact binding, independent verification, and whether missing or failed checks remain unverified.
- Separation of audio capabilities, agent orchestration and UI; no dependency on or changes to Media Agent.
- Full interaction history across model calls, tool schemas and helpful errors, visible execution trace, log export and privacy disclosures.
- UI clarity, synchronized before/after comparison, real user confirmation, tests that exercise behavior and edge cases, and documentation matching what exists.
- For release or demonstration changes, check the README, reproducibility, authorized media, and the YouTube demonstration requirements.

Confirm a finding against the actual change and describe a concrete trigger and its impact. Check the changed lines and relevant surrounding code before reporting it. Run focused tests when practical and state any material validation gap; do not claim tests or reviews were completed when they were not.

Write review findings and comments in short, concise and simple language and avoid overusing technical jargons. Post a PR comment only when there is a real, actionable issue that needs to be fixed. Do not post speculative problems, praise, optional style preferences or duplicate findings. For each required fix, identify the affected file and line, explain the impact plainly, and give an appropriate severity. If there is nothing to fix, say so in the review outcome without adding a finding comment. Do not modify implementation or approve your own work while acting as the independent reviewer.
