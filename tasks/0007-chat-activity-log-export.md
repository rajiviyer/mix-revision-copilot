# Task 0007: Readable chat, agent activity and log export

Replace the default raw trace panel with a readable conversation and a message composer. Present concise activity and verification results in chat, and retain a collapsed-by-default, expandable view of the complete ordered tool calls, arguments, results and errors. Preserve review and confirmation before rendering, independent verification and existing session history.

Let users export a selected saved conversation or offline verification session as versioned JSON without requiring a model connection. Include ordered conversation and tool records, event IDs, timestamps, model/provider metadata and recorded verification evidence. Disclose before export that the log can contain private text, filenames and other sensitive material; do not claim automatic redaction. Never overwrite an existing file. Local-only verification sessions are separate and should not be represented as included in a conversation export.

Test live and resumed chat, trace visibility, export completeness, privacy disclosure, independent sessions, cancellation and non-overwrite behavior. Use synthetic fixtures. Independent review is pending.
