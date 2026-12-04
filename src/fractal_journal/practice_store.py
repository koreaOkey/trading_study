"""File store for practice sessions — deliberately separate from captures.jsonl.

Layout: ``<data_dir>/practice/sessions/<session_id>.json`` (one atomic file per
session). trading-ta-knowledge's bridge_journal reads only captures.jsonl, so
practice records can never be bridged into the LIVE_FORWARD decision loop.
"""

import os
import re
import tempfile
import threading
from pathlib import Path

from pydantic import ValidationError

from fractal_journal.practice_models import PracticeSession

PRACTICE_DIRNAME = "practice"
SESSIONS_DIRNAME = "sessions"
_SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class PracticeSessionNotFoundError(Exception):
    def __init__(self, session_id: str) -> None:
        super().__init__(session_id)
        self.session_id: str = session_id


class FilePracticeStore:
    def __init__(self, data_dir: Path) -> None:
        self._dir: Path = data_dir / PRACTICE_DIRNAME / SESSIONS_DIRNAME
        self._lock: threading.Lock = threading.Lock()

    @property
    def directory(self) -> Path:
        return self._dir

    def _path(self, session_id: str) -> Path:
        if _SESSION_ID.fullmatch(session_id) is None:
            raise PracticeSessionNotFoundError(session_id)
        return self._dir / f"{session_id}.json"

    def save(self, session: PracticeSession) -> PracticeSession:
        path = self._path(session.session_id)
        with self._lock:
            self._dir.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(
                prefix=f".{session.session_id}.",
                suffix=".tmp",
                dir=self._dir,
            )
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                    _ = handle.write(session.model_dump_json(indent=1))
                    handle.flush()
                    os.fsync(handle.fileno())
                _ = Path(temporary).replace(path)
            except BaseException:
                Path(temporary).unlink(missing_ok=True)
                raise
        return session

    def get(self, session_id: str) -> PracticeSession:
        path = self._path(session_id)
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise PracticeSessionNotFoundError(session_id) from exc
        return PracticeSession.model_validate_json(text)

    def list_all(self) -> tuple[PracticeSession, ...]:
        if not self._dir.exists():
            return ()
        sessions: list[PracticeSession] = []
        for path in sorted(self._dir.glob("*.json")):
            try:
                sessions.append(
                    PracticeSession.model_validate_json(
                        path.read_text(encoding="utf-8")
                    ),
                )
            except (ValidationError, OSError):
                continue
        return tuple(sorted(sessions, key=lambda item: item.created_at_utc))
