"""Status submodule: paged reads of a service's journal, newest page first."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Sequence

from sek8s.config import SystemStatusConfig

from .util import run_command

# A journalctl cursor: ``s=<hex>;i=<hex>;b=<hex>;m=<hex>;t=<hex>;x=<hex>``.
CURSOR_PATTERN = r"^[a-z]=[0-9a-f]+(;[a-z]=[0-9a-f]+)*$"

# What --output=short prints, besides the cursor and timestamp journalctl always includes.
_FIELDS = "MESSAGE,SYSLOG_IDENTIFIER,SYSLOG_PID,_COMM,_PID,_HOSTNAME"


@dataclass
class JournalPage:
    entries: list[str]
    """Oldest first, each the way ``journalctl --output=short`` prints it."""
    older_cursor: Optional[str]
    """Cursor of the oldest entry when older ones may remain, else None."""
    truncated: bool


def _text(value: Any) -> str:
    # journalctl gives a field that is not valid UTF-8 as an array of bytes, and a field
    # repeated within one entry as an array of its values.
    if isinstance(value, list):
        if all(isinstance(item, int) for item in value):
            return bytes(value).decode("utf-8", errors="replace")
        return _text(value[0]) if value else ""
    return "" if value is None else str(value)


def format_entry(entry: dict[str, Any]) -> str:
    when = datetime.fromtimestamp(int(entry["__REALTIME_TIMESTAMP"]) / 1_000_000)
    ident = (
        _text(entry.get("SYSLOG_IDENTIFIER")) or _text(entry.get("_COMM")) or "unknown"
    )
    pid = _text(entry.get("SYSLOG_PID")) or _text(entry.get("_PID"))
    source = f"{ident}[{pid}]" if pid else ident
    host = _text(entry.get("_HOSTNAME"))
    return f"{when:%b %d %H:%M:%S} {host} {source}: {_text(entry.get('MESSAGE'))}"


async def read_journal_page(
    units: Sequence[str],
    lines: int,
    before: Optional[str],
    since_minutes: int,
    config: SystemStatusConfig,
) -> JournalPage:
    """The newest *lines* entries of *units* older than cursor *before*, within the byte cap.

    Entries are read newest first so a cut by either limit keeps the most recent ones and
    falls on a whole entry, whose cursor then fetches the next page back.
    """
    command = [
        "journalctl",
        *(f"--unit={unit}" for unit in units),
        "--no-pager",
        "--output=json",
        f"--output-fields={_FIELDS}",
        "--reverse",
        f"--lines={lines}",
    ]
    if before:
        command.append(f"--after-cursor={before}")
    if since_minutes > 0:
        window = min(since_minutes, config.log_window_max_minutes)
        since_time = datetime.now(timezone.utc) - timedelta(minutes=window)
        command.append(f"--since={since_time.isoformat()}")

    budget = config.log_max_output_bytes
    # JSON carries more than the line built from it; the read limit leaves room for that.
    result = await run_command(command, config.command_timeout_seconds, budget * 2)

    entries: list[str] = []
    used = 0
    oldest_cursor = None
    cut = result.stdout_truncated
    for raw in result.stdout.splitlines():
        if not raw:
            continue
        try:
            entry = json.loads(raw)
        except ValueError:
            # The read limit ended part-way through this entry.
            cut = True
            break
        line = format_entry(entry)
        size = len(line.encode()) + 1
        # The first entry is always returned, so paging cannot stall on one oversized entry.
        if entries and used + size > budget:
            cut = True
            break
        entries.append(line)
        used += size
        oldest_cursor = entry["__CURSOR"]

    more = cut or len(entries) == lines
    entries.reverse()
    return JournalPage(
        entries=entries,
        older_cursor=oldest_cursor if more else None,
        truncated=cut,
    )
