# Task 0001: Product and architecture review

Status: proposed for independent review. Branch: `task/0001-product-architecture`.

Review response: clarified the exact gain envelope and rounding, a consistent sample-check rule, PCM decoding and mix/output precision, reference-peak rejection, application-owned frame conversion and user confirmation, complete failed-verification reports, referenced originals, and automatic verification after each render. These changes are awaiting independent re-review.

Re-review response: made the optional verification report explicit in the error envelope, separated reference and preview peak errors, corrected the README's conversion and confirmation sequence, and selected SHA-256 for integrity hashes. Awaiting independent re-review.

Further review response: specified the exact versioned parameter serialization, including ID encoding, frame representation, gain bit pattern and an example, so the SHA-256 digest is reproducible.

## Outcome

Agree on the product contract, boundaries, safety invariants, tool interfaces, and implementation sequence before writing application code.

## Scope and acceptance

- Document the initial end-to-end workflow, measurable acceptance criteria, and non-goals.
- Define media integrity, region and alignment semantics, verification, and failure handling.
- Describe separate processing, orchestration, and UI boundaries; define at least three tools, history handling, trace and log export.
- Order reviewable implementation tasks, with one task file, branch, and PR per change; retain independent Cursor/Grok review.
- Provide a plan for an authorized-media YouTube demonstration.

## Review questions

1. Are the proposed WAV-only input and protected-region semantics suitable for the initial workflow?
2. Are the verification thresholds and fail-closed behavior sufficient for review?
3. Should the proposed local-first deployment or the initial LLM provider choice change?

## Validation

Documentation review: check cross-references, interfaces, invariants, and roadmap coverage. No implementation or audio is part of this task. Review feedback must be addressed before starting implementation.
