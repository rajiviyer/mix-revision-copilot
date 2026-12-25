# Mix Revision Copilot

A standalone assistant for producers and mixing engineers to make and inspect bounded revisions to their own stems. This repository is at the **design review** stage; no application has been implemented.

- [Product contract](docs/product-contract.md)
- [Architecture and tool contracts](docs/architecture.md)
- [Implementation roadmap](docs/roadmap.md)
- [First review task](tasks/0001-product-and-architecture.md)

The first workflow will import aligned producer-supplied stems, apply a requested regional gain change, render a preview, verify its constraints, and compare before and after. The design requires independent review before implementation.

## Planned tool examples

| Example request | Tool |
| --- | --- |
| “What stems and protected regions are in this project?” | `inspect_project` |
| “Turn the vocal down 2 dB from 12 to 18 seconds.” | The application converts seconds to frames and displays the resolved edit; after the user confirms it, `render_gain_preview` receives the frame bounds. |
| “Check that the preview respects the edit and protected regions.” | `verify_preview` |

These are proposed interfaces, not available commands. See the architecture for arguments, results, and errors.
