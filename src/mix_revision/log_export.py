"""Export saved conversation records without changing the session database."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import uuid

from .project import _publish_manifest
from .tools import ProjectTools
from .verify import _directory, _regular_file


def export_conversation_log(project_dir, session_id, destination, *, category="conversations"):
    """Export one saved session; never overwrite an existing file."""
    temporary = None
    try:
        if not isinstance(session_id, str) or str(uuid.UUID(session_id)) != session_id:
            raise ValueError("Select a saved conversation.")
        if category not in ("conversations", "local-verifications"):
            raise ValueError("Select a valid log type.")
        tools = ProjectTools(project_dir)
        folder = tools.root / category
        _directory(folder)
        source = folder / (session_id + ".sqlite3")
        _regular_file(source)
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            metadata = dict(db.execute("SELECT key, value FROM metadata"))
            if (metadata.get("schema_version") != "1" or metadata.get("session_id") != session_id or
                    metadata.get("project_id") != tools.project_id or not metadata.get("provider") or not metadata.get("model")):
                raise ValueError("The saved conversation does not match this project.")
            if category == "local-verifications" and metadata["provider"] != "local":
                raise ValueError("The saved local verification is invalid.")
            rows = db.execute("SELECT sequence, id, timestamp, kind, payload, item FROM events ORDER BY sequence")
            events = [{"sequence": n, "id": event_id, "timestamp": timestamp, "kind": kind,
                       "data": json.loads(payload), "item": json.loads(item) if item is not None else None}
                      for n, event_id, timestamp, kind, payload, item in rows]
        document = {"format": "mix-revision-conversation-log", "schema_version": 1,
                    "category": category, "metadata": metadata, "events": events}
        destination = Path(destination)
        # Stage beside the target, then publish atomically without replacing any file.
        fd, name = tempfile.mkstemp(prefix=".mix-log-", suffix=".tmp", dir=destination.parent)
        temporary = Path(name)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as output:
            json.dump(document, output, ensure_ascii=True, indent=2, allow_nan=False)
            output.write("\n")
            output.flush()
        _publish_manifest(temporary, destination)
        temporary = None
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
        raise ValueError("Could not export this log. Choose a new file and check the project and storage.") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
