"""File store for practice sessions — deliberately separate from captures.jsonl.

Layout: ``<data_dir>/practice/sessions/<session_id>.json`` (one atomic file per
session). trading-ta-knowledge's bridge_journal reads only captures.jsonl, so
practice records can never be bridged into the LIVE_FORWARD decision loop.
v1 files are never rewritten; they are read as LegacySession summaries.
"""

import os
import re
import tempfile
import threading
from pathlib import Path
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, ValidationError

from fractal_journal.practice_models import (
    LEGACY_SCHEMA_V1,
    LegacySession,
    PracticeSession,
)

PRACTICE_DIRNAME = "practice"
SESSIONS_DIRNAME = "sessions"
_SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class PracticeSessionNotFoundError(Exception):
    def __init__(self, session_id: str) -> None:
        super().__init__(session_id)
        self.session_id: str = session_id


class LegacySessionError(Exception):
    def __init__(self, session_id: str) -> None:
        super().__init__(session_id)
        self.session_id: str = session_id


class _ProblemRef(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore")

    problem_id: str


class _VersionProbe(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore")

    schema_version: str = ""
    session_id: str = ""
    created_at_utc: str = ""
    phase: str = ""
    problem: _ProblemRef | None = None


def _legacy(text: str) -> LegacySession | None:
    try:
        probe = _VersionProbe.model_validate_json(text)
    except ValidationError:
        return None
    if probe.schema_version != LEGACY_SCHEMA_V1 or probe.problem is None:
        return None
    try:
        return LegacySession.model_validate(
            {
                "schema_version": probe.schema_version,
                "session_id": probe.session_id,
                "created_at_utc": probe.created_at_utc,
                "phase": probe.phase,
                "problem_id": probe.problem.problem_id,
            },
        )
    except ValidationError:
        return None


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
                    _ = handle.write(session.model_dump_json())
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
        if _legacy(text) is not None:
            raise LegacySessionError(session_id)
        return PracticeSession.model_validate_json(text)

    def _read_all(self) -> tuple[list[PracticeSession], list[LegacySession]]:
        sessions: list[PracticeSession] = []
        legacy: list[LegacySession] = []
        if not self._dir.exists():
            return sessions, legacy
        for path in sorted(self._dir.glob("*.json")):
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            old = _legacy(text)
            if old is not None:
                legacy.append(old)
                continue
            try:
                sessions.append(PracticeSession.model_validate_json(text))
            except ValidationError:
                continue
        sessions.sort(key=lambda item: item.created_at_utc)
        return sessions, legacy

    def list_all(self) -> tuple[PracticeSession, ...]:
        return tuple(self._read_all()[0])

    def list_legacy(self) -> tuple[LegacySession, ...]:
        return tuple(self._read_all()[1])

    def played_problem_ids(self) -> frozenset[str]:
        sessions, legacy = self._read_all()
        return frozenset(
            [s.problem.problem_id for s in sessions]
            + [old.problem_id for old in legacy],
        )
