"""Append-only JSONL record of every step, action and safety decision."""

from __future__ import annotations

import json
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from glidepilot.config import home, open_private, private_directory


class AuditLog:
    """One file per run. Screenshots are never written; secrets are redacted upstream."""

    def __init__(self, directory: Path | None = None) -> None:
        folder = directory or home() / "sessions"
        private_directory(folder)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.session = f"{stamp}-{secrets.token_hex(3)}"
        self.path = folder / f"{self.session}.jsonl"
        self._file = open_private(self.path)
        self._lock = threading.Lock()

    def write(self, event: str, data: dict[str, Any]) -> None:
        record = {
            "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "session": self.session,
            "event": event,
            **data,
        }
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            if not self._file.closed:
                self._file.write(line + "\n")
                self._file.flush()  # the log must survive a crash mid-run

    def close(self) -> None:
        with self._lock:
            self._file.close()
