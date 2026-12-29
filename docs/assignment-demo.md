# Session 3 demonstration guide

This guide uses the current regional-gain workflow. The agent can inspect project details and propose a change, but it cannot listen, identify a song section, or judge how a mix sounds. You choose the audio, section and final settings.

## Before recording

- Choose aligned mono or stereo 16-bit or 24-bit integer PCM WAV stems with the same sample rate and length. Use audio you have permission to publish on YouTube. Start with one vocal stem at least 11 seconds long; this makes the examples below easy to follow. Multiple stems are supported if they meet the same requirements.
- Use a new project folder and name. Source files stay in their original locations and must remain available and unchanged. Choose source levels that do not clip when summed; the app rejects a reference or preview that exceeds its peak limit.
- Start the app using the [Windows instructions](../README.md#run-on-windows). Have a working playback device and a model and API key available. The app sends conversation text, filenames and tool data to the model provider after you consent; audio remains local. Do not show or say the key in the recording.
- Arrange the window so the chat and **Show agent activity** control are readable. The activity panel is expandable and its divider is draggable. Check that your screen recorder captures system audio before recording; an audible comparison is part of the demonstration.

## Recording walkthrough

1. **Create a protected project.** In **Project**, select the WAV stem, choose a project location and name, and confirm frame-zero alignment. Under **Protected regions**, choose the vocal stem or **All stems**, enter 8 to 10 seconds, and select **Add region**. Create the project. Do not also select the confirmation that there are no protected regions.
2. **Ask the agent.** In **Revision**, connect the model after reviewing the disclosure. Send: “Make the vocal quieter.” With only one vocal stem, the agent should still ask for the unclear time range; answer: “From 2 to 6 seconds. Reduce it by 6 dB.” If it asks another question, answer using your actual stem. Model responses can vary. Check that the proposed stem, range and gain appear in the editable fields; retry or correct them if needed.
3. **Show the agent working.** Expand **Show agent activity** and show the ordered conversation, tool calls and results. Point out `inspect_project` and `propose_gain_edit`. Their separate calls and results show the interaction; the visible trace is not a display of private model reasoning. The model can make multiple calls during a request, but the log records conversation and tool events rather than a separate record of every provider request.
4. **Review and render.** Check the stem, 2–6 second range, and −6 dB setting. Select **Review & render**. Show the exact-edit confirmation and approve it only if correct. Show the `render_gain_preview` call and automatic `verify_preview` result in the activity panel. A proposal alone does not render anything.
5. **Verify and compare.** In **Compare**, select the render and examine the verification status and individual checks. If needed, select **Verify selected** and wait for the result. Select **Load verified comparison**, seek to within 2–6 seconds, and play while switching **Before** and **After**. Explain that both versions share the same playback position. If checks fail, stop and fix the issue instead of presenting the preview as verified.
6. **Demonstrate protection.** Return to **Revision**. Enter the same stem, 8.5–9.5 seconds, and −6 dB in the edit fields, then select **Review & render**. Show the overlap rejection. This validation can occur before a tool call, so do not claim this attempted edit must appear in the tool log. Return to a safe range before any further render.
7. **Export the real log.** Use **Export log ▾ → Selected conversation…** and choose a new filename. Explain that the exported JSON contains the conversation and tool events, including automatic verification. A separately run offline verification uses a separate log; export it separately if you want to submit it. Inspect all logs before sharing: they can contain filenames, user text and identifiers and are not automatically redacted. Never include a key or audio file in the log.

The [complete demo session export](../examples/demo-session.json) contains the real conversation, calls, results, confirmation, and automatic verification for the recorded revision. The protected-region rejection is shown in the video and occurs before a tool call, so it is not in that log. The import sequence was recorded in a separate project with the same stem. The [earlier trace excerpt](../examples/llm-trace-excerpt.md) illustrates clarification in a different session.

## Publication checklist

1. Confirm permission to publish any audio heard or visible. Review the recording for private paths, keys, account details, filenames and other information you do not want to share.
2. The complete exported demo log is linked above and from the README. Inspect any new log for sensitive content before sharing it.
3. The [recorded demo](https://youtu.be/C7AxXkP3IPU) is uploaded as an unlisted YouTube video.
4. After this PR is reviewed and merged, submit the GitHub repository and YouTube video links to the LMS.
