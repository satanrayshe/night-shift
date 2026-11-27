"""The pinned runbook catalog.

``runbooks.json`` is the only place an action can be defined. Its hash is
recorded when hands starts and re-checked before every lease is minted; if the
file changed underneath a running agent, no lease is issued.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

PATH = Path(__file__).with_name("runbooks.json")


class CatalogError(Exception):
    pass


class Catalog:
    def __init__(self, path: Path = PATH):
        self.path = Path(path)
        raw = self.path.read_bytes()
        self.sha256 = hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()
        self.data = json.loads(raw)
        for alert in self.data["alerts"].values():
            for a in alert["actions"]:
                name, target = a.split(":", 1)
                if name not in self.data["actions"] or target not in self.data["actions"][name]["targets"]:
                    raise CatalogError(f"alert references undefined action {a}")
                if name in self.data["never"]:
                    raise CatalogError(f"{name} is in the never list and cannot be leased")

    def check_unchanged(self):
        now = hashlib.sha256(self.path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        if now != self.sha256:
            raise CatalogError("runbook catalog changed on disk since start; refusing to mint a lease")

    def for_alert(self, alertname: str) -> dict | None:
        return self.data["alerts"].get(alertname)

    def action(self, name: str) -> dict | None:
        return self.data["actions"].get(name)

    def is_never(self, name: str) -> bool:
        return name in self.data["never"]

    def describe(self) -> dict:
        """What the brain is told: actions and when they apply. Read-only."""
        return {"actions": {k: {"summary": v["summary"], "when": v["when"], "targets": v["targets"]}
                            for k, v in self.data["actions"].items()},
                "no_write_outcomes": {k: {"summary": v["summary"], "when": v["when"]}
                                      for k, v in self.data["no_write_outcomes"].items()},
                "guidance": self.data.get("guidance", []),
                "source_rank": self.data["source_rank"]}
