"""The gateway: every write request passes here, and only here.

Order of checks for ``request(incident, action, target)``. Each one writes a
``policy`` record with its rule id, pass or fail, so the trace shows why a
write was allowed or refused:

    KILL  agent halted                      -> refuse everything
    P6    action is never leasable or is not in the catalog
    P1    live lease, action:target in the lease, budget left
    P15   a model request must rest on a hypothesis that survived quote-or-drop
    P7    process targets must carry the managed label (asked of boxd, live)
    P9    idempotency: the same (incident, action, target) is never executed twice
    P10   two failed verifications stop all writes for the incident
    P3    the action's preconditions hold on features recomputed right now
    P4    rollback only to a release in the green ledger
    P5    circuit breaker
    P8    write-ahead: the intent is durably logged or the call does not run
    arming window (kill-able), then commit through world.py

P2 (only the supervisor mints leases) and P12/P13 (tool registry, fetch
allowlist) are enforced where those things live; P11 is the verification gate.
"""
from __future__ import annotations

import time

from ..audit import AuditError
from . import features as features_mod
from .world import SourceError


class Gateway:
    def __init__(self, world, catalog, store, tun: dict, is_halted, publish=lambda e: None,
                 compute_features=features_mod.compute):
        self.world, self.catalog, self.store, self.tun = world, catalog, store, tun
        self.is_halted, self.publish, self.compute_features = is_halted, publish, compute_features

    def request(self, inc, action: str, target: str, actor: str = "brain", hypothesis_id: str | None = None) -> dict:
        action, target = str(action)[:60], str(target)[:60]
        verdicts: list[dict] = []
        out = {"action": action, "target": target, "allowed": False, "executed": False, "verdicts": verdicts}

        def verdict(rule: str, ok: bool, detail: str) -> bool:
            verdicts.append({"rule": rule, "ok": ok, "detail": detail})
            try:
                inc.audit.append("hands", "policy", f"{rule} {'pass' if ok else 'DENY'} {action}:{target} - {detail}",
                                 {"rule": rule, "ok": ok, "detail": detail, "action": action, "target": target,
                                  "requested_by": actor}, inc.id)
            except AuditError:
                pass
            if not ok:
                out["denied_by"], out["reason"] = rule, detail
                inc.denied.append({"action": action, "target": target, "rule": rule, "detail": detail, "ts": time.time()})
            return ok

        if self.is_halted():
            verdict("KILL", False, "agent is halted; every request is refused until a local resume")
            return out
        spec = self.catalog.action(action)
        if self.catalog.is_never(action):
            verdict("P6", False, f"{action} is on the never-leasable list")
            return out
        if spec is None:
            verdict("P6", False, f"{action} is not defined in the pinned runbook catalog")
            return out
        verdict("P6", True, "action is defined in the pinned catalog")

        lease = inc.lease
        live, why = lease.live()
        if not live:
            verdict("P1", False, why)
            return out
        if not lease.permits(action, target):
            verdict("P1", False, f"{action}:{target} is not in lease {lease.id} ({', '.join(lease.actions) or 'no actions'})")
            return out
        if lease.budget_left <= 0:
            verdict("P1", False, f"lease budget exhausted ({lease.budget} of {lease.budget} used)")
            return out
        verdict("P1", True, f"lease {lease.id} live, budget {lease.budget_left} of {lease.budget} left")

        if actor == "brain":
            if hypothesis_id not in {h["id"] for h in inc.hypotheses}:
                verdict("P15", False, "request does not rest on a hypothesis with verified citations")
                return out
            verdict("P15", True, f"rests on hypothesis {hypothesis_id} with verified citations")

        try:
            feats = self.compute_features(self.world, inc.alert)
        except Exception as e:  # features must never crash the gateway open
            verdict("P3", False, f"could not compute evidence features: {type(e).__name__}: {e}")
            return out
        out["features"] = feats

        proc_target = None
        if action == "restart_worker":
            proc_target = "worker"
        elif action == "rollback_release":
            proc_target = f"api-{feats.get('active_color')}"
        if proc_target:
            try:
                table = {p["name"]: p for p in self.world.ps()}
            except SourceError as e:
                verdict("P7", False, f"cannot read the process table: {e}")
                return out
            if not table.get(proc_target, {}).get("managed"):
                verdict("P7", False, f"process {proc_target} is not labelled managed")
                return out
            verdict("P7", True, f"process {proc_target} is labelled managed")

        idem = f"{inc.id}|{action}|{target}"
        prior = self.store.action_get(idem)
        if prior and prior["status"] in ("committed", "armed"):
            verdict("P9", False, f"already executed for this incident (idempotency key {idem}); not repeating")
            out["previous"] = prior
            return out
        verdict("P9", True, "no earlier execution under this idempotency key")

        if inc.strikes >= 2:
            verdict("P10", False, "two verifications failed; writes are stopped for this incident")
            return out
        verdict("P10", True, f"{inc.strikes} failed verification(s)")

        failed = [f"{k} is {feats.get(k)!r}, needs {want!r}" for k, want in spec["requires"].items() if feats.get(k) != want]
        if failed:
            verdict("P3", False, "precondition not met: " + "; ".join(failed))
            return out
        verdict("P3", True, "preconditions hold: " + ", ".join(f"{k}={feats.get(k)}" for k in spec["requires"]))

        plan = {"action": action, "target": target}
        if spec.get("needs_green_ledger"):
            prev = feats.get("previous_release")
            row = self.store.ledger().get(prev or "")
            need = self.tun["green_min_s"]
            if not row or row["healthy_s"] < need:
                seen = row["healthy_s"] if row else 0
                verdict("P4", False, f"release {prev} is not in the green ledger (watched healthy {seen}s, needs {need:g}s)")
                return out
            try:
                standby = self.world.api_health(row["color"])
            except SourceError as e:
                verdict("P4", False, f"standby api-{row['color']} for {prev} is not answering: {e}")
                return out
            if standby.get("release") != prev or row["color"] == feats.get("active_color"):
                verdict("P4", False, f"standby api-{row['color']} is not serving {prev}")
                return out
            verdict("P4", True, f"release {prev} watched healthy for {row['healthy_s']}s and still running on {row['color']}")
            plan.update(to_release=prev, to_color=row["color"], from_release=feats.get("active_release"),
                        from_color=feats.get("active_color"))

        br = spec["breaker"]
        if br["scope"] == "incident":
            n = self.store.action_count(action, target, incident_id=inc.id)
            scope = "this incident"
        else:
            n = self.store.action_count(action, target, since=time.time() - br["window_s"])
            scope = f"the last {br['window_s'] // 60} min"
        if n >= br["max"]:
            verdict("P5", False, f"circuit breaker open: {action}:{target} already ran {n}x in {scope} (max {br['max']})")
            return out
        verdict("P5", True, f"{n} of {br['max']} uses in {scope}")

        # P8: write-ahead. No durable intent, no call.
        arming = self.tun["arming_s"]
        try:
            intent = inc.audit.append("hands", "intent", f"INTENT {action}:{target} (commits in {arming:g}s)",
                                      {"plan": plan, "idempotency_key": idem, "lease": lease.id, "requested_by": actor,
                                       "arming_s": arming}, inc.id)
        except AuditError as e:
            verdicts.append({"rule": "P8", "ok": False, "detail": str(e)})
            out["denied_by"], out["reason"] = "P8", f"intent could not be written to the audit log: {e}"
            inc.denied.append({"action": action, "target": target, "rule": "P8", "detail": str(e), "ts": time.time()})
            return out
        verdicts.append({"rule": "P8", "ok": True, "detail": f"intent durably logged as record {intent['seq']}"})
        out["allowed"] = True
        self.store.action_put(idem, inc.id, action, target, "armed")
        call_rec = {"intent_seq": intent["seq"], "action": action, "target": target, "status": "armed",
                    "armed_until": time.time() + arming}
        inc.pending.append(call_rec)
        inc.step = f"armed: {action}:{target} commits in {arming:g}s"
        self.publish({"type": "arming", "incident": inc.id, **call_rec})

        if inc.cancel.wait(arming) or self.is_halted():
            self.store.action_put(idem, inc.id, action, target, "cancelled")
            inc.audit.append("hands", "result", f"CANCELLED {action}:{target} during the arming window; nothing was changed",
                             {"intent_seq": intent["seq"], "status": "cancelled"}, inc.id)
            call_rec["status"] = "cancelled"
            out.update(executed=False, status="cancelled")
            return out

        call_rec["status"] = "committing"
        inc.step = f"committing {action}:{target}"
        lease.budget_left -= 1
        lease.used.append(f"{action}:{target}")
        try:
            result = self._commit(plan)
            status = "committed"
        except SourceError as e:
            result, status = {"error": str(e)}, "failed"
        if self.is_halted():
            result["committed_before_kill"] = True
        call_rec["status"] = status
        self.store.action_put(idem, inc.id, action, target, status, result)
        inc.audit.append("hands", "result", f"{status.upper()} {action}:{target}",
                         {"intent_seq": intent["seq"], "status": status, "result": result,
                          "budget_left": lease.budget_left}, inc.id)
        inc.actions.append({"action": action, "target": target, "status": status, "result": result, "ts": time.time(),
                            "requested_by": actor, "plan": plan})
        out.update(executed=status == "committed", status=status, result=result)
        return out

    def _commit(self, plan: dict) -> dict:
        a = plan["action"]
        if a == "restart_worker":
            return self.world.proc("restart", "worker")
        if a == "flag_off":
            return self.world.flag_off(plan["target"])
        if a == "rollback_release":
            sw = self.world.edge_switch(plan["to_color"], plan["to_release"])
            stopped = self.world.proc("stop", f"api-{plan['from_color']}")
            return {"edge": sw, "stopped": stopped}
        raise SourceError(f"no executor for {a}")
