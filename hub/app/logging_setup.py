"""JSON logs to stdout, and to a file of the process on the data volume (`logs/<role>.log`, rotated): the
diagnostic endpoints read the files of both processes (`app/api/diag.py`)."""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key in ("job_id", "item_id", "task_id", "user_id", "provider"):
            if hasattr(record, key):
                data[key] = getattr(record, key)
        if record.exc_info:
            data["exc"] = self.formatException(record.exc_info)
        return json.dumps(data, ensure_ascii=False)


LOG_BYTES = 5_000_000  # a file this big is rotated
LOG_FILES = 3  # of a process, kept: the current and the ones before


def log_file(data_dir: Path, role: str) -> Path:
    return data_dir / "logs" / f"{role}.log"


def setup_logging(level: str = "INFO", file: Path | None = None) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    if file is not None:
        try:
            file.parent.mkdir(parents=True, exist_ok=True)
            kept = RotatingFileHandler(file, maxBytes=LOG_BYTES, backupCount=LOG_FILES - 1, encoding="utf-8")
            kept.setFormatter(JsonFormatter())
            root.addHandler(kept)
        except OSError as e:  # a read-only disk: the stdout log is enough to run
            print(f"log file {file} not written: {e!r}", file=sys.stderr)
    root.setLevel(level.upper())
    for noisy in ("httpx", "httpcore", "hpack", "psycopg", "sqlalchemy.engine", "multipart"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers[:] = []
        lg.propagate = True
