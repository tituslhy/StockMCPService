"""Small JSON files that let the dashboards keep their state.

Both dashboards (`ui.compare`, `ui.portfolio`) save what the user built to a
JSON file under `~/.stock_mcp/`, so it survives server restarts and is shared
by every server process the host starts (Claude Desktop may start more than
one). Each app re-reads its file on every tool call.

Concurrency is "last write wins": fine for one person clicking one button at
a time, not for many users.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: Folder the default save files live in.
DEFAULT_DIR: Path = Path.home() / ".stock_mcp"


def saved_file(env_var: str, default_name: str) -> Path:
    """Return where a save file lives, resolved at call time.

    Args:
        env_var: Environment variable that overrides the location. The test
            suite points it at a temporary directory.
        default_name: File name used under `DEFAULT_DIR` otherwise.
    """
    override = os.environ.get(env_var)
    return Path(override) if override else DEFAULT_DIR / default_name


def load_saved(path: Path, what: str) -> dict[str, Any] | None:
    """Read a save file as a JSON object.

    Args:
        path: The save file.
        what: Short name used in log messages, e.g. "compare".

    Returns:
        The parsed object, or `None` if the file is missing, unreadable, or
        not a JSON object. Unreadable and malformed files are logged, never
        raised, so a bad file can't crash a dashboard.
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning("Ignoring unreadable %s file %s: %s", what, path, exc)
        return None
    if not isinstance(raw, dict):
        logger.warning("Ignoring malformed %s file %s", what, path)
        return None
    return raw


def save_atomic(path: Path, payload: dict[str, Any], what: str) -> None:
    """Write a JSON object to a save file.

    Writes to a temporary file first and then renames it over the old one,
    so a crash mid-write can't leave a half-written file. A failed save is
    logged, not raised: the in-process state still works for this session.

    Args:
        path: The save file.
        payload: The JSON-serializable object to save.
        what: Short name used in log messages, e.g. "compare".
    """
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        logger.warning("Could not save %s file %s: %s", what, path, exc)
        # Best-effort cleanup; it can fail for the same reason the save did.
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def delete_saved(path: Path) -> None:
    """Delete a save file if it exists. Used by the test helpers."""
    with contextlib.suppress(FileNotFoundError, NotADirectoryError):
        path.unlink()
