import json
import tempfile
from pathlib import Path

from telemetry import SessionAuditLogger


def test_audit_logger_redacts_and_rotates() -> None:
    with tempfile.TemporaryDirectory() as td:
        log_path = Path(td) / "sessions.jsonl"
        logger = SessionAuditLogger(log_file=log_path, max_bytes=250, max_backups=2)

        logger.log(gear="0", command="open WhatsApp", tools=["app_launch_or_focus"], elapsed_ms=12.3, status="ok")
        logger.log(gear="2", command="secret password", redacted=True, status="blocked", error="BLOCKED_PRIVACY_WINDOW")
        logger.log(gear="1", command="another command to trigger rotation", status="ok")

        assert log_path.exists()
        # Confirm redacted command never leaked
        all_text = "".join(p.read_text(encoding="utf-8") for p in Path(td).glob("sessions.jsonl*"))
        assert "secret password" not in all_text
        assert "[REDACTED]" in all_text
        # Rotation created backup file
        backups = list(Path(td).glob("sessions.jsonl.*"))
        assert len(backups) >= 1
        # Verify valid JSONL on latest file
        for line in log_path.read_text(encoding="utf-8").splitlines():
            obj = json.loads(line)
            assert "ts" in obj and "gear" in obj
