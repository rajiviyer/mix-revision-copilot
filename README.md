# Mix Revision Copilot

A standalone assistant for producers and mixing engineers to make and inspect bounded revisions to their own stems. Project import, regional gain rendering and independent verification are implemented. LLM orchestration and tools are under review; the UI is not implemented yet.

- [Product contract](docs/product-contract.md)
- [Architecture and tool contracts](docs/architecture.md)
- [Implementation roadmap](docs/roadmap.md)
- [First review task](tasks/0001-product-and-architecture.md)

The first workflow will import aligned producer-supplied stems, apply a requested regional gain change, render a preview, verify its constraints, and compare before and after. The approved design guides each independently reviewed implementation task.

## Development status

The capabilities are intended to be called by the application UI. Imported sources stay in place; users must confirm that stems share frame-zero alignment. Import currently supports only projects explicitly confirmed to have no protected regions; the renderer also rejects edits intersecting protected intervals in the project manifest. The orchestrator verifies each successful render and retains a report or a retryable unverified render. The UI must recheck report bindings before displaying a passed result as current, and must never derive verification status from model prose. Publication requires an atomic non-overwriting rename; if the operating system or filesystem does not support it, choose another location. Run tests with `python -m unittest discover -s tests -v` on Python 3.10 or later.

The replaceable adapter includes an OpenAI Responses implementation. The host must obtain user consent after explaining that conversation text, filenames and tool arguments/results may be sent to the provider. Audio stays local. The API key is passed to the adapter in memory, not saved by it; do not enter credentials in the conversation. Conversation and trace records are stored locally in the project's `conversations` directory and can contain sensitive user text and filenames. Full user-facing log export and deletion controls are planned for later tasks. The adapter follows the [OpenAI function calling guide](https://developers.openai.com/api/docs/guides/function-calling) and does not silently truncate history.

## Tool examples

| Example request | Tool |
| --- | --- |
| “What stems and protected regions are in this project?” | `inspect_project` |
| “Turn the vocal down 2 dB from 12 to 18 seconds.” | The application converts seconds to frames and displays the resolved edit; after the user confirms it, `render_gain_preview` receives the frame bounds. |
| “Check that the preview respects the edit and protected regions.” | `verify_preview` |

These are capability interfaces for the future application, not CLI commands. Each tool has a strict schema and returns an error with a remedy. The host confirms the resolved edit through a separate trusted action; the model cannot approve it. See the architecture for arguments, results, and errors.
