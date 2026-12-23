"""Atomic, content-bound stage state for resumable local processing."""

import json
import os
import tempfile
import atexit
from pathlib import Path

try:
    from .algorithms import settings_hash
except ImportError:
    from algorithms import settings_hash


class Job:
    def __init__(self, path, source_manifest, settings):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.identity = {"source_manifest": source_manifest, "settings_hash": settings_hash(settings), "schema_version": 1}
        self.data = self._read()
        if self.data and any(self.data.get(k) != v for k, v in self.identity.items()):
            self.data = {}
        if not self.data:
            self.data = {**self.identity, "stages": {}}
            self._write()

    def _read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def _write(self):
        fd, temporary = tempfile.mkstemp(prefix=self.path.name + ".", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf8") as stream:
                json.dump(self.data, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def start(self, stage):
        self.data["stages"][stage] = {"status": "running"}
        self._write()
        atexit.register(self.fail_if_running, stage, "进程异常结束或任务中断")

    def complete(self, stage, outputs=None, details=None):
        row = {"status": "complete"}
        if outputs:
            row["outputs"] = [str(Path(x).resolve()) for x in outputs]
        if details:
            row["details"] = details
        self.data["stages"][stage] = row
        self._write()

    def fail(self, stage, error):
        self.data["stages"][stage] = {"status": "failed", "error": str(error)}
        self._write()

    def complete_stage(self, stage):
        return self.data.get("stages", {}).get(stage, {}).get("status") == "complete"

    def fail_if_running(self, stage, error):
        if self.data.get("stages", {}).get(stage, {}).get("status") == "running":
            self.fail(stage, error)
