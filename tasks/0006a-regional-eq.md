# Task 0006a: Independently verified regional EQ

Add one non-destructive peaking EQ band for a selected stem and frame range. Use a fixed Q of 1, a user-selected centre frequency and gain, and 5 ms wet/dry transitions contained entirely inside the edit. Outside the range copy the decoded stem exactly; reject protected overlap and peak violations. Preserve existing gain renders and report compatibility.

Bind the EQ parameters, project snapshot, source files and output hashes to each render and report. Independently recompute the filter and mixes during verification. The EQ tool must require user confirmation of the exact parameters and run verification automatically. Tests cover zero gain, impulse response, stereo state, protected boundaries, tampering, failures and confirmation. No model may claim a preview is verified based on prose.

The follow-up waveform workspace will expose this capability to musicians. Independent review is pending.
