# Mix Revision Copilot

A standalone assistant for producers and mixing engineers to make and inspect bounded revisions to their own stems. Project import and regional gain rendering are implemented; independent verification is under review. Agent orchestration and the UI are not implemented yet.

- [Product contract](docs/product-contract.md)
- [Architecture and tool contracts](docs/architecture.md)
- [Implementation roadmap](docs/roadmap.md)
- [First review task](tasks/0001-product-and-architecture.md)

The first workflow will import aligned producer-supplied stems, apply a requested regional gain change, render a preview, verify its constraints, and compare before and after. The approved design guides each independently reviewed implementation task.

## Development status

The audio capabilities are intended to be called by the application UI. Imported sources stay in place; users must confirm that stems share frame-zero alignment. Import currently supports only projects explicitly confirmed to have no protected regions; the renderer also rejects edits intersecting protected intervals in the project manifest. The verifier writes separate reports and rechecks their bindings before a passed report is treated as current. Automatic verification after rendering belongs to the later orchestration task. Publication requires an atomic non-overwriting rename; if the operating system or filesystem does not support it, choose another location. Run tests with `python -m unittest discover -s tests -v` on Python 3.10 or later.

## Planned tool examples

| Example request | Tool |
| --- | --- |
| “What stems and protected regions are in this project?” | `inspect_project` |
| “Turn the vocal down 2 dB from 12 to 18 seconds.” | The application converts seconds to frames and displays the resolved edit; after the user confirms it, `render_gain_preview` receives the frame bounds. |
| “Check that the preview respects the edit and protected regions.” | `verify_preview` |

These are proposed interfaces, not available commands. See the architecture for arguments, results, and errors.
