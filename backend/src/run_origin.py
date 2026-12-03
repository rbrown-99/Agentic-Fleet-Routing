"""Where a run came from, so the Activity tab can count the pilot teams' routing and nothing else.

The pilot has one shared site password and no per-user identity (plan_events.py), so a run by the SLC team, a run by
Denver and one of our own release checks look the same in the logs. Every new session is therefore stamped with an
origin when it is created, and the stamp rides on each of its plan events:

* ``team``         the default: someone routing with the site;
* ``engineering``  our own checks, scripts and rehearsals, which send ``X-Run-Origin: engineering``;
* ``demo``         the Demo tab's guided run (recognised by its board, the packaged demo board) and sample-data runs,
                   which are not a team's board.

A session made before the stamp existed has none, and Activity counts it apart as untagged. The header is a courtesy
between us and the site, not a control: anyone with the site password could send it, and the only effect is that their
runs are left out of the team counts.
"""
from __future__ import annotations

import hashlib
from functools import lru_cache
from typing import Iterable

HEADER = "X-Run-Origin"
TEAM = "team"
ENGINEERING = "engineering"
DEMO = "demo"
ORIGINS = (TEAM, ENGINEERING, DEMO)


def from_header(value: str | None) -> str:
    """The origin a request asks for: ``engineering`` or ``demo``; anything else, or nothing, is ``team``."""
    text = (value or "").strip().lower() if isinstance(value, str) else ""
    return text if text in (ENGINEERING, DEMO) else TEAM


@lru_cache(maxsize=1)
def _demo_board() -> tuple[int, str] | None:
    """The packaged demo board's size and SHA-256, or None when this server does not have it."""
    try:
        from .api.demo import BOARD, _demo_file  # imported here: the api package imports this module

        data = _demo_file(BOARD).read_bytes()
    except Exception:  # noqa: BLE001 - no demo board on this server just means no demo recognition
        return None
    return len(data), hashlib.sha256(data).hexdigest()


def is_demo_board(blob: bytes) -> bool:
    """True when ``blob`` is, byte for byte, the board the Demo tab loads."""
    board = _demo_board()
    return board is not None and len(blob) == board[0] and hashlib.sha256(blob).hexdigest() == board[1]


def for_upload(header: str | None, blobs: Iterable[bytes]) -> str:
    """The origin of a session built from these uploads: the header's, else ``demo`` when the demo board is among them."""
    origin = from_header(header)
    if origin != TEAM:
        return origin
    return DEMO if any(is_demo_board(blob) for blob in blobs) else TEAM


def for_samples(header: str | None) -> str:
    """The origin of a session built from the packaged sample data: ``engineering`` if the header says so, else ``demo``."""
    origin = from_header(header)
    return DEMO if origin == TEAM else origin
