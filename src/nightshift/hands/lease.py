"""Capability leases.

A lease is the only thing that lets a write happen. It is minted by the
supervisor from the alert that paged and the pinned catalog, it names the exact
``action:target`` pairs allowed, and it carries a budget and an expiry. There is
no function here that widens or extends a lease, on purpose.
"""
from __future__ import annotations

import secrets
import time
from dataclasses import asdict, dataclass, field


@dataclass
class Lease:
    id: str
    incident_id: str
    alertname: str
    services: list
    actions: list           # ["restart_worker:worker", ...]
    budget: int
    budget_left: int
    minted_at: float
    expires_at: float
    catalog_sha256: str
    revoked: bool = False
    revoked_reason: str = ""
    used: list = field(default_factory=list)

    def live(self, now: float | None = None) -> tuple[bool, str]:
        now = now or time.time()
        if self.revoked:
            return False, f"lease revoked ({self.revoked_reason})"
        if now >= self.expires_at:
            return False, "lease expired"
        return True, "lease live"

    def permits(self, action: str, target: str) -> bool:
        return f"{action}:{target}" in self.actions

    def view(self) -> dict:
        d = asdict(self)
        d["ttl_left_s"] = max(0, round(self.expires_at - time.time()))
        return d


def mint(catalog, incident_id: str, alert: dict, ttl_s: float) -> Lease:
    """Supervisor-only. The alert name selects the catalog row; nothing else is an input."""
    catalog.check_unchanged()
    name = alert.get("alertname", "")
    row = catalog.for_alert(name) or {"services": [], "actions": [], "budget": 0}
    now = time.time()
    return Lease(id="L-" + secrets.token_hex(4), incident_id=incident_id, alertname=name,
                 services=list(row["services"]), actions=list(row["actions"]), budget=int(row["budget"]),
                 budget_left=int(row["budget"]), minted_at=now, expires_at=now + ttl_s,
                 catalog_sha256=catalog.sha256)
