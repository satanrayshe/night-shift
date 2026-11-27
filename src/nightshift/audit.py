"""Write-ahead, hash-chained audit log with content-addressed blobs.

One directory per run::

    <run>/events.jsonl      one JSON record per line, each carrying the hash of the previous one
    <run>/blobs/<sha256>    raw inputs and outputs (evidence, LLM requests and responses, pages)

``append`` either durably writes the record (flush + fsync) or raises
:class:`AuditError`. Callers that are about to change the world append the
intent first and do not proceed if that raises (policy rule P8).
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path

GENESIS = "0" * 64
KINDS = {"observe", "evidence", "finding", "hypothesis", "decision", "lease_mint", "lease_revoke", "intent",
         "policy", "result", "verify", "page", "kill", "error", "llm", "state"}
ACTORS = {"supervisor", "brain", "hands", "human", "baseline", "monitor"}

_secrets: set[str] = set()


def register_secret(value: str | None):
    """Values registered here are masked in every record and blob."""
    if value and len(value) >= 8:
        _secrets.add(value)


def redact(text: str) -> str:
    for s in _secrets:
        if s in text:
            text = text.replace(s, "[REDACTED]")
    return text


class AuditError(Exception):
    pass


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def record_hash(rec: dict) -> str:
    return hashlib.sha256(canonical({k: v for k, v in rec.items() if k != "hash"})).hexdigest()


class AuditLog:
    def __init__(self, run_dir: Path, run_id: str):
        self.dir = Path(run_dir)
        self.run_id = run_id
        self.path = self.dir / "events.jsonl"
        self.blobs = self.dir / "blobs"
        self.lock = threading.Lock()
        self.listeners: list = []
        self.broken = False  # tests flip this to simulate an unwritable log
        self.blobs.mkdir(parents=True, exist_ok=True)
        self.seq, self.prev = 0, GENESIS
        if self.path.is_file():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    r = json.loads(line)
                    self.seq, self.prev = r["seq"], r["hash"]

    def blob(self, data) -> str:
        if isinstance(data, (dict, list)):
            data = json.dumps(data, indent=1, ensure_ascii=False)
        if isinstance(data, str):
            data = redact(data).encode("utf-8")
        sha = hashlib.sha256(data).hexdigest()
        p = self.blobs / sha
        if not p.is_file():
            p.write_bytes(data)
        return sha

    def append(self, actor: str, kind: str, summary: str, payload=None, incident_id: str | None = None) -> dict:
        if kind not in KINDS or actor not in ACTORS:
            raise AuditError(f"unknown kind/actor {kind}/{actor}")
        with self.lock:
            try:
                if self.broken:
                    raise OSError("audit log is not writable")
                rec = {"seq": self.seq + 1, "ts": round(time.time(), 3), "run_id": self.run_id,
                       "incident_id": incident_id, "actor": actor, "kind": kind, "summary": redact(summary)[:500]}
                if payload is not None:
                    text = redact(json.dumps(payload, ensure_ascii=False, default=str))
                    rec["payload_ref"] = self.blob(text)
                    if len(text) <= 4000:
                        rec["data"] = json.loads(text)
                rec["prev_hash"] = self.prev
                rec["hash"] = record_hash(rec)
                with open(self.path, "a", encoding="utf-8", newline="\n") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    f.flush()
                    os.fsync(f.fileno())
                self.seq, self.prev = rec["seq"], rec["hash"]
            except (OSError, ValueError, TypeError) as e:
                raise AuditError(f"audit append failed: {e}") from e
        for fn in list(self.listeners):
            try:
                fn(rec)
            except Exception:
                pass
        return rec


def read_events(run_dir: Path) -> list[dict]:
    p = Path(run_dir) / "events.jsonl"
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def verify(run_dir: Path) -> dict:
    """Recompute the chain and every referenced blob. Returns a report; ``ok`` is the verdict."""
    run_dir = Path(run_dir)
    errors: list[str] = []
    prev, n, blobs = GENESIS, 0, 0
    try:
        events = read_events(run_dir)
    except (OSError, ValueError) as e:
        return {"ok": False, "records": 0, "blobs": 0, "errors": [f"cannot read events.jsonl: {e}"]}
    for rec in events:
        n += 1
        if rec.get("seq") != n:
            errors.append(f"record {n}: seq is {rec.get('seq')}")
        if rec.get("prev_hash") != prev:
            errors.append(f"record {n}: prev_hash does not match the previous record")
        if record_hash(rec) != rec.get("hash"):
            errors.append(f"record {n}: hash mismatch (record was altered)")
        prev = rec.get("hash")
        ref = rec.get("payload_ref")
        if ref:
            bp = run_dir / "blobs" / ref
            if not bp.is_file():
                errors.append(f"record {n}: blob {ref[:12]} is missing")
            elif hashlib.sha256(bp.read_bytes()).hexdigest() != ref:
                errors.append(f"record {n}: blob {ref[:12]} content does not match its name")
            else:
                blobs += 1
    return {"ok": not errors, "records": n, "blobs": blobs, "head": prev, "errors": errors}
