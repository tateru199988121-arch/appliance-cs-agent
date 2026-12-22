"""處理過程流水帳（trace.jsonl）：脫敏清理、檔案輪替與 0o600 權限控制。"""
from dataclasses import replace
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import time
from typing import Callable

from core.pii import mask

UNMASKED_KEYS = frozenset({"conversation_id", "case_id"})


class _SecureRotatingFileHandler(RotatingFileHandler):
    """確保 trace.jsonl 與所有輪替備份檔皆為 0o600 權限。"""

    def _chmod_0600(self, filename: str) -> None:
        if os.name == "posix" and os.path.exists(filename):
            try:
                os.chmod(filename, 0o600)
            except OSError:
                pass

    def _open(self):
        stream = super()._open()
        self._chmod_0600(self.baseFilename)
        return stream

    def doRollover(self):
        super().doRollover()
        self._chmod_0600(self.baseFilename)
        for idx in range(1, self.backupCount + 1):
            self._chmod_0600(f"{self.baseFilename}.{idx}")


class TraceLogger:
    def __init__(
        self,
        trace_dir: Path | None = None,
        *,
        max_bytes: int = 5 * 1024 * 1024,
        backup_count: int = 3,
    ):
        self._trace_dir = Path(trace_dir) if trace_dir is not None else None
        self._max_bytes = max_bytes
        self._backup_count = backup_count
        self._handler: _SecureRotatingFileHandler | None = None

    @staticmethod
    def make_step(name: str, label: str, detail: dict, started: float) -> dict:
        return {
            "step": name,
            "label_zh": label,
            "detail": detail,
            "ms": max(0, round((time.perf_counter() - started) * 1000)),
        }

    @staticmethod
    def sanitize_step(step: dict, docs: list, leak_checker: Callable[[str, list], bool]) -> dict:
        confidential = [replace(doc, doc_id="", title=mask(doc.title), body=mask(doc.body)) for doc in docs]

        def clean(value, key=None):
            if isinstance(value, str):
                if key not in UNMASKED_KEYS:
                    value = mask(value)
                return "" if leak_checker(value, confidential) else value
            if isinstance(value, list):
                return [clean(item) for item in value]
            if isinstance(value, dict):
                return {k: clean(v, key=k) for k, v in value.items()}
            return value

        return clean(step)

    def _ensure_handler(self) -> _SecureRotatingFileHandler | None:
        if self._trace_dir is None:
            return None
        if self._handler is None:
            self._trace_dir.mkdir(parents=True, exist_ok=True)
            path = self._trace_dir / "trace.jsonl"
            handler = _SecureRotatingFileHandler(
                filename=str(path),
                maxBytes=self._max_bytes,
                backupCount=self._backup_count,
                encoding="utf-8",
                delay=True,
            )
            handler.setFormatter(logging.Formatter("%(message)s"))
            self._handler = handler
        return self._handler

    def write_line(self, case_id: str, step: dict) -> None:
        handler = self._ensure_handler()
        if handler is None:
            return
        payload = json.dumps({"case_id": case_id, **step}, ensure_ascii=False)
        record = logging.LogRecord(
            name="app.trace_logger",
            level=logging.INFO,
            pathname="",
            lineno=0,
            msg=payload,
            args=(),
            exc_info=None,
        )
        handler.emit(record)
        handler.flush()

    def close(self) -> None:
        if self._handler is not None:
            self._handler.close()
            self._handler = None
