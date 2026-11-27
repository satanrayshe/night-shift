import json

import pytest

from nightshift import audit
from nightshift.audit import AuditError, AuditLog


def make(tmp_path):
    log = AuditLog(tmp_path / "run", "run")
    log.append("supervisor", "state", "one", {"a": 1})
    log.append("hands", "intent", "two", {"big": "x" * 5000})
    log.append("hands", "result", "three")
    return log


def test_chain_verifies(tmp_path):
    log = make(tmp_path)
    rep = audit.verify(log.dir)
    assert rep["ok"] and rep["records"] == 3 and rep["blobs"] == 2


def test_edited_record_is_detected(tmp_path):
    log = make(tmp_path)
    lines = log.path.read_text(encoding="utf-8").splitlines()
    rec = json.loads(lines[1])
    rec["summary"] = "tampered"
    lines[1] = json.dumps(rec)
    log.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    rep = audit.verify(log.dir)
    assert not rep["ok"] and any("hash mismatch" in e for e in rep["errors"])


def test_deleted_record_is_detected(tmp_path):
    log = make(tmp_path)
    lines = log.path.read_text(encoding="utf-8").splitlines()
    log.path.write_text("\n".join([lines[0], lines[2]]) + "\n", encoding="utf-8")
    assert not audit.verify(log.dir)["ok"]


def test_edited_blob_is_detected(tmp_path):
    log = make(tmp_path)
    blob = next(log.blobs.iterdir())
    blob.write_text("changed")
    rep = audit.verify(log.dir)
    assert not rep["ok"] and any("blob" in e for e in rep["errors"])


def test_chain_continues_after_reopen(tmp_path):
    log = make(tmp_path)
    again = AuditLog(log.dir, "run")
    again.append("hands", "result", "four")
    rep = audit.verify(log.dir)
    assert rep["ok"] and rep["records"] == 4


def test_unwritable_log_raises(tmp_path):
    log = make(tmp_path)
    log.broken = True
    with pytest.raises(AuditError):
        log.append("hands", "intent", "must not be silently lost")


def test_registered_secrets_never_reach_disk(tmp_path):
    audit.register_secret("s3cr3t-value-123456")
    log = AuditLog(tmp_path / "r2", "r2")
    log.append("brain", "llm", "key s3cr3t-value-123456 in summary", {"header": "Bearer s3cr3t-value-123456"})
    text = log.path.read_text(encoding="utf-8") + "".join(p.read_text(encoding="utf-8") for p in log.blobs.iterdir())
    assert "s3cr3t-value-123456" not in text and "[REDACTED]" in text
