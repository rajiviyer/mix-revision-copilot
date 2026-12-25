# Task 0004: Independent preview verification

Implement an audio capability that independently checks each rendered preview against the project snapshot and original stems. Produce a complete, hash-bound report; missing, changed, malformed or interrupted inputs must never yield a verified result. Preserve all source and render files.

Acceptance: check edit parameters and protection, source and artifact integrity and format, full-length edited stem and mixes, finite samples and pre-rounding peaks. Report maxima, failed frame ranges and skipped checks. Recheck bindings before treating a report as current. Exercise analytical and adversarial fixtures. Keep orchestration and UI out of scope.

Depends on tasks 0001–0003. Independent review is pending.
