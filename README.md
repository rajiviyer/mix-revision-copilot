# Mix Revision Copilot

A standalone assistant for producers and mixing engineers to make and inspect bounded revisions to their own stems.

- [Product contract](docs/product-contract.md)
- [Architecture and tool contracts](docs/architecture.md)
- [Implementation roadmap](docs/roadmap.md)
- [First review task](tasks/0001-product-and-architecture.md)
- [Session 3 demonstration guide](docs/assignment-demo.md)

The first workflow imports aligned producer-supplied stems, applies a requested regional gain change, verifies the preview and compares before and after.

## Run on Windows

Install Python 3.10 or later with Tk support, then run these commands once from the project folder:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

Open `.venv\Scripts\mix-revision-copilot.exe` to start the desktop application. An OpenAI API key, access to the selected model, and a working audio output device are needed for the complete workflow. Existing renders can be verified locally and compared without a model connection. No API key or real-provider request is required for the automated tests.

1. Select aligned 16-bit or 24-bit PCM WAV stems and a new project location. Add protected regions or explicitly confirm that there are none, and confirm frame-zero alignment.
2. Connect a model after reviewing the provider disclosure. In the chat panel, describe a revision, for example “Turn voice.wav down 2 dB from 12 to 18 seconds”, and select **Send request / answer**. If the agent asks a question, replace the message with your answer and send it. Review or adjust the proposed stem, times and gain, then select **Review & render** and confirm the exact edit. You can also enter the settings manually.
3. Follow the conversation in chat; expand **Show agent activity** to see the complete tool trace. Drag the divider between chat and activity to resize them; drag the center divider to change the workspace width. Workflow pages can scroll on smaller windows. In **Compare**, inspect the individual verification checks, load the verified comparison, and switch between Before and After at the same position. A verified preview can be exported to a new WAV file.

To change an existing project's protection, use **Change protection…**. This creates a separate project from the original stems and leaves the existing project and its reports intact. The comparison player currently loads up to 512 MiB of combined audio into memory and plays verified copies only. It requires a playback device that supports the project's sample rate. Device processing and latency are outside the file-verification guarantee.

## Development status

Imported sources stay in place; users confirm that stems share frame-zero alignment. The renderer rejects edits intersecting protected intervals. The orchestrator verifies each successful render and retains a report or a retryable unverified render. The comparison player rechecks report bindings and loads verified copies rather than relying on model prose. Publication requires an atomic non-overwriting rename; if the operating system or filesystem does not support it, choose another location. Run tests with `python -m unittest discover -s tests -v`.

The replaceable adapter includes an OpenAI Responses implementation. The application requests consent before sending conversation text, filenames and tool arguments/results to the provider. Audio stays local. The API key is kept in memory, not saved by the adapter; do not enter credentials in the conversation. Conversation and trace records are stored locally in the project's `conversations` directory; offline verification traces are stored separately in `local-verifications`. Use **Export log** to export a selected conversation or offline verification session as versioned JSON without connecting a model. Each file contains one session; offline verification is not included in the conversation file. Logs can contain sensitive text and filenames and are not automatically redacted; inspect them before sharing. The export never overwrites an existing file. Deletion controls remain planned. The adapter follows the [OpenAI function calling guide](https://developers.openai.com/api/docs/guides/function-calling) and does not silently truncate history.

## Tool examples

| Example request | Tool |
| --- | --- |
| “What stems and protected regions are in this project?” | `inspect_project` |
| “Turn voice.wav down 2 dB from 12 to 18 seconds.” | `inspect_project`, then `propose_gain_edit` prepares editable settings without rendering. |
| Confirm a proposed 12–18 second edit in **Review & render**. | The application converts seconds to frames; after confirmation, the model is asked to call `render_gain_preview`. The application automatically runs `verify_preview` after a successful render. |
| Select **Verify selected** for a render. | The application runs `verify_preview` at the user's request. |

Each tool has a strict schema and returns an error with a remedy. The application confirms the resolved edit through a separate trusted action; the model cannot approve it. See the architecture for arguments, results, and errors.

The agent cannot hear or analyze the audio, identify unmarked sections, or know which creative change sounds best. It should ask when the stem or time range is unclear; check any suggested gain before approving it. A proposal alone never renders a preview.

## Session 3 submission

Watch the [Session 3 demo on YouTube](https://youtu.be/C7AxXkP3IPU) and see the [complete exported demo conversation and tool log](examples/demo-session.json). The log records project inspection, clarification, a gain proposal, confirmation, rendering, and automatic verification. The protected-region rejection shown in the video occurs in the UI before a tool call and is not in the conversation log. The import footage shows a separate project using the same original stem.

The [demo guide](docs/assignment-demo.md) describes the workflow. A [redacted excerpt of an earlier interaction](examples/llm-trace-excerpt.md) shows a separate project inspection and clarification.
