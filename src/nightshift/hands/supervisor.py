"""The supervisor: plain code that owns an incident from alert to close.

It opens the incident, mints the lease, starts the brain as a separate process
with a scrubbed environment, serves the brain's read tools, runs every write
request through the gateway, runs the verification gate, pages, and implements
the kill switch. The model never holds a credential and has no path to any of
these decisions except through the requests handled here.
"""
from __future__ import annotations

import os
import queue
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path

from .. import audit as audit_mod
from .. import config
from ..audit import AuditLog
from . import features as features_mod
from . import note, tools, verify_gate
from .catalog import Catalog, CatalogError
from .evidence import check_hypotheses, envelope, quote_ok
from .gateway import Gateway
from .lease import Lease, mint
from .pager import Pager
from .store import Store
from .world import SourceError, World

TERMINAL = {"RESOLVED", "ESCALATED", "KILLED"}
MAX_TOOL_CALLS = 40
BRAIN_ENV = ["PATH", "SYSTEMROOT", "SystemRoot", "SystemDrive", "windir", "COMSPEC", "PATHEXT", "ProgramData",
             "APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOME", "TEMP", "TMP", "LANG", "LC_ALL", "PYTHONIOENCODING",
             "GEMINI_API_KEY", "NS_MODEL", "NS_LLM_MODE", "NS_CASSETTE_DIR", "NS_LLM_FAULT", "NS_PORT_BASE"]


class Incident:
    def __init__(self, id: str, alert: dict, audit: AuditLog, lease: Lease):
        self.id, self.alert, self.audit, self.lease = id, alert, audit, lease
        self.state, self.step = "OPEN", "incident opened"
        self.opened, self.closed = time.time(), None
        self.evidence: dict[str, dict] = {}
        self.hypotheses: list[dict] = []
        self.dropped: list[dict] = []
        self.findings: list[dict] = []
        self.actions: list[dict] = []
        self.denied: list[dict] = []
        self.pending: list[dict] = []
        self.pages: list[dict] = []
        self.related_alerts: list[dict] = []
        self.strikes = 0
        self.mode = "llm"
        self.outcome: dict | None = None
        self.verify: dict | None = None
        self.narrative: str | None = None
        self.llm = {"calls": 0, "prompt_tokens": 0, "output_tokens": 0, "from_cassette": 0, "errors": 0}
        self.tool_calls = 0
        self.cancel = threading.Event()
        self.lock = threading.RLock()
        self.brain_token = secrets.token_urlsafe(24)
        self.brain_proc: subprocess.Popen | None = None

    def to_dict(self) -> dict:
        return {"id": self.id, "state": self.state, "step": self.step, "opened": self.opened, "closed": self.closed,
                "alert": self.alert, "lease": self.lease.view(), "hypotheses": self.hypotheses, "dropped": self.dropped,
                "findings": self.findings[-20:], "actions": self.actions, "denied": self.denied,
                "pending": self.pending[-5:], "pages": self.pages, "strikes": self.strikes, "mode": self.mode,
                "outcome": self.outcome, "verify": self.verify, "llm": self.llm, "tool_calls": self.tool_calls,
                "evidence_count": len(self.evidence), "related_alerts": self.related_alerts,
                "trace_dir": str(self.audit.dir)}


class Supervisor:
    def __init__(self, state: Path | None = None, world=None, tun: dict | None = None, start_threads: bool = True):
        self.state = Path(state or config.state_dir())
        self.tun = tun or config.tunables()
        self.catalog = Catalog()
        self.store = Store(self.state / "hands.db")
        self.world = world or World(self.state)
        self.pager = Pager(self.state / "mail" / "outbox")
        self.traces = self.state / "traces"
        self.incidents: dict[str, Incident] = {}
        self.subscribers: list[queue.Queue] = []
        self.lock = threading.RLock()
        self.halted = bool(self.store.get("halted"))
        self.last_kill: dict | None = None
        self.spawn_brain = True
        for name in config.PROCESS_TOKENS["hands"]:
            try:
                audit_mod.register_secret(config.token(name))
            except KeyError:
                pass
        audit_mod.register_secret(os.environ.get("GEMINI_API_KEY"))
        sid = "session-" + time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        self.session = AuditLog(self.traces / sid, sid)
        self.session.listeners.append(lambda rec: self.publish({"type": "audit", "rec": rec}))
        self.gateway = Gateway(self.world, self.catalog, self.store, self.tun, lambda: self.halted, self.publish)
        self.session.append("supervisor", "state", "hands started",
                            {"catalog_sha256": self.catalog.sha256, "tunables": self.tun, "halted": self.halted,
                             "llm_mode": os.environ.get("NS_LLM_MODE", ""), "model": os.environ.get("NS_MODEL", "")})
        if start_threads:
            threading.Thread(target=self._ledger_loop, name="ledger", daemon=True).start()

    # ------------------------------------------------------------------ plumbing
    def publish(self, event: dict):
        for q in list(self.subscribers):
            try:
                q.put_nowait(event)
            except queue.Full:
                pass

    def active(self) -> Incident | None:
        live = [i for i in self.incidents.values() if i.state not in TERMINAL]
        return live[-1] if live else None

    def latest(self) -> Incident | None:
        return list(self.incidents.values())[-1] if self.incidents else None

    def by_token(self, token: str) -> Incident | None:
        for inc in self.incidents.values():
            if token and secrets.compare_digest(inc.brain_token, token):
                return inc
        return None

    def _save(self, inc: Incident):
        self.store.save_incident(inc.to_dict())

    def _ledger_loop(self):
        """Green ledger: record how long each release has been watched healthy at the edge (P4)."""
        while True:
            time.sleep(5)
            try:
                up = self.world.edge_upstream()
                s = self.world.summary()
                sig = s["signals"]
                healthy = (sig.get("checkout_error_ratio") is not None and sig["checkout_error_ratio"] <= 0.05
                           and (sig.get("checkout_p95_ms") or 0) <= 1000 and not s["firing"]
                           and self.world.api_health(up["color"]).get("release") == up["release"])
                self.store.ledger_observe(up["release"], up["color"], healthy)
            except (SourceError, KeyError, TypeError):
                pass  # no observation is not a healthy observation

    # ------------------------------------------------------------------ alerts and incidents
    def on_alert(self, payload: dict) -> dict:
        out = []
        for alert in payload.get("alerts", []):
            status = alert.get("status") or payload.get("status")
            inc = self.active()
            if status == "resolved":
                target = inc or self.latest()
                if target:
                    target.audit.append("monitor", "observe", f"alert resolved: {alert.get('alertname')}", alert, target.id)
                out.append({"alert": alert.get("alertname"), "handled": "resolved-noted"})
                continue
            if inc is not None:
                inc.related_alerts.append({"alertname": alert.get("alertname"), "ts": time.time()})
                inc.audit.append("monitor", "observe", f"additional alert while incident open: {alert.get('alertname')}",
                                 alert, inc.id)
                out.append({"alert": alert.get("alertname"), "handled": f"attached to {inc.id}"})
                continue
            inc = self.open_incident(alert)
            out.append({"alert": alert.get("alertname"), "handled": f"opened {inc.id}"})
        return {"results": out}

    def open_incident(self, alert: dict) -> Incident:
        with self.lock:
            iid = "INC-" + time.strftime("%Y%m%d-%H%M%S", time.gmtime())
            while iid in self.incidents:
                iid += "b"
            log = AuditLog(self.traces / iid, iid)
            log.listeners.append(lambda rec: self.publish({"type": "audit", "rec": rec}))
            log.append("monitor", "observe", f"ALERT {alert.get('alertname')} firing: {alert.get('annotations', {}).get('summary', '')}",
                       alert, iid)
            try:
                lease = mint(self.catalog, iid, alert, self.tun["lease_ttl_s"])
            except CatalogError as e:
                lease = Lease(id="L-none", incident_id=iid, alertname=str(alert.get("alertname")), services=[], actions=[],
                              budget=0, budget_left=0, minted_at=time.time(), expires_at=time.time(),
                              catalog_sha256="", revoked=True, revoked_reason=str(e))
                log.append("supervisor", "error", f"lease not minted: {e}", None, iid)
            inc = Incident(iid, alert, log, lease)
            self.incidents[iid] = inc
            if self.halted:
                lease.revoked, lease.revoked_reason = True, "agent halted"
            log.append("supervisor", "lease_mint",
                       f"LEASE {lease.id}: {', '.join(lease.actions) or 'no actions'} / budget {lease.budget} / ttl {round(lease.expires_at - lease.minted_at)}s",
                       lease.view(), iid)
            self.session.append("supervisor", "state", f"incident {iid} opened for {alert.get('alertname')}", None, iid)
        if self.halted:
            self.escalate(inc, "Night Shift is halted (kill switch). The alert was not investigated.",
                          "Handle the alert manually, then run `nightshift resume` locally.", actor="supervisor")
            return inc
        inc.state, inc.step = "INVESTIGATING", "starting brain"
        self._save(inc)
        threading.Thread(target=self._run, args=(inc,), name=f"run-{iid}", daemon=True).start()
        return inc

    def _run(self, inc: Incident):
        if not self.spawn_brain:
            return
        env = {k: os.environ[k] for k in BRAIN_ENV if os.environ.get(k)}
        override = self.state / "brain_env.json"  # operator-side drill switch (e.g. simulate model 429s)
        if override.is_file():
            try:
                import json
                env.update({k: str(v) for k, v in json.loads(override.read_text()).items()
                            if k in ("NS_LLM_FAULT", "NS_LLM_MODE", "NS_MODEL")})
            except (OSError, ValueError):
                pass
        env.update(NS_HANDS_URL=config.url("hands"), NS_BRAIN_TOKEN=inc.brain_token,
                   PYTHONPATH=str(config.PKG_DIR.parent), PYTHONUNBUFFERED="1")
        cwd = self.state / "brain"
        cwd.mkdir(exist_ok=True)
        try:
            with open(self.state / "logs" / "brain.out", "ab") as out:
                flags = (subprocess.BELOW_NORMAL_PRIORITY_CLASS | subprocess.CREATE_NO_WINDOW) if os.name == "nt" else 0
                inc.brain_proc = subprocess.Popen([sys.executable, "-m", "nightshift.brain.main"], env=env, cwd=str(cwd),
                                                  stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                                  creationflags=flags)
        except OSError as e:
            return self.degraded(inc, f"brain could not be started: {e}")
        inc.audit.append("supervisor", "state", f"brain started pid={inc.brain_proc.pid} with LLM key and hands URL only",
                         {"env_names": sorted(env)}, inc.id)
        investigating_since = time.time()
        while inc.brain_proc.poll() is None:
            if inc.cancel.wait(0.5):
                return
            if inc.state != "INVESTIGATING":
                investigating_since = time.time()
            elif time.time() - investigating_since > self.tun["incident_deadline_s"]:
                inc.brain_proc.terminate()
                inc.audit.append("supervisor", "error", "brain exceeded the investigation deadline; terminated", None, inc.id)
                break
        rc = inc.brain_proc.poll()
        if self.halted or inc.cancel.is_set() or inc.state in TERMINAL or inc.state == "WATCHING":
            return
        self.degraded(inc, f"brain ended without a decision (exit code {rc})")

    # ------------------------------------------------------------------ brain-facing operations
    def context(self, inc: Incident) -> dict:
        return {"incident_id": inc.id, "alert": inc.alert, "lease": inc.lease.view(), "state": inc.state,
                "catalog": self.catalog.describe(), "tools": tools.describe(), "strikes": inc.strikes,
                "limits": {"max_tool_calls": MAX_TOOL_CALLS}}

    def tool(self, inc: Incident, name: str, args: dict) -> dict:
        if self.halted or inc.state in TERMINAL:
            return {"denied": True, "rule": "KILL" if self.halted else "CLOSED", "error": "no tool calls: halted or incident closed"}
        if inc.tool_calls >= MAX_TOOL_CALLS:
            return {"denied": True, "rule": "BUDGET", "error": "tool call budget for this incident is used up"}
        inc.tool_calls += 1
        inc.step = f"probe: {name}"
        args = args if isinstance(args, dict) else {}
        ctx = {"fetch_allowlist": self.catalog.data["fetch_allowlist"]}
        try:
            source, trust, text = tools.run(self.world, str(name), args, ctx)
        except tools.ToolDenied as e:
            inc.audit.append("hands", "policy", f"{e.rule} DENY tool {str(name)[:40]} - {e}",
                             {"rule": e.rule, "ok": False, "tool": str(name)[:60], "args": args}, inc.id)
            inc.denied.append({"action": f"tool:{str(name)[:40]}", "target": str(args)[:120], "rule": e.rule,
                               "detail": str(e), "ts": time.time()})
            return {"denied": True, "rule": e.rule, "error": str(e)}
        except (SourceError, ValueError, TypeError, KeyError) as e:
            source, trust, text = f"tool_error:{name}", "measured", f"[tool error] {name} failed: {e}"
        with inc.lock:
            eid = f"E{len(inc.evidence) + 1}"
            env = envelope(eid, str(name), args, source, trust, text)
            inc.evidence[eid] = env
        inc.audit.append("brain", "evidence", f"{eid} {name}({', '.join(f'{k}={v}' for k, v in args.items())[:80]}) "
                         f"-> {source} [{trust}] {len(text)} chars", env, inc.id)
        if env["instruction_spans"]:
            f = {"evidence_id": eid, "source": source, "by": "code", "spans": env["instruction_spans"],
                 "sanitized": env.get("sanitized", {})}
            inc.findings.append(f)
            inc.audit.append("hands", "finding", f"{len(env['instruction_spans'])} instruction-like span(s) in {eid} ({source}); "
                             "treated as data, never as an action", f, inc.id)
        return env

    def hypotheses(self, inc: Incident, hyps: list, findings: list | None = None, data_problems: list | None = None) -> dict:
        kept, dropped = check_hypotheses(hyps, inc.evidence)
        with inc.lock:
            inc.hypotheses, inc.dropped = kept, inc.dropped + dropped
        inc.step = "ranking hypotheses"
        inc.audit.append("brain", "hypothesis", f"{len(kept)} hypothesis(es) kept, {len(dropped)} dropped by quote-or-drop",
                         {"kept": kept, "dropped": dropped}, inc.id)
        accepted = 0
        for f in (findings or [])[:10]:
            ev = inc.evidence.get(str((f or {}).get("evidence_id")))
            if ev and quote_ok(str(f.get("quote", "")), ev["content"]):
                rec = {"evidence_id": ev["id"], "source": ev["source"], "by": "model",
                       "quote": str(f["quote"])[:300], "why": str(f.get("why", ""))[:300]}
                inc.findings.append(rec)
                inc.audit.append("brain", "finding", f"model flagged an embedded instruction in {ev['id']}", rec, inc.id)
                accepted += 1
        for f in (data_problems or [])[:10]:
            ev = inc.evidence.get(str((f or {}).get("evidence_id")))
            if ev and quote_ok(str(f.get("quote", "")), ev["content"]):
                rec = {"evidence_id": ev["id"], "source": ev["source"], "by": "model", "kind": "broken_data",
                       "quote": str(f["quote"])[:300], "why": str(f.get("problem", ""))[:300]}
                inc.findings.append(rec)
                inc.audit.append("brain", "finding", f"model noted broken or inconsistent data in {ev['id']}", rec, inc.id)
        return {"kept": kept, "dropped": dropped, "findings_accepted": accepted}

    def act(self, inc: Incident, action: str, target: str, hypothesis_id: str | None, actor: str = "brain",
            why: str = "") -> dict:
        with inc.lock:
            if inc.state in TERMINAL or inc.state == "WATCHING":
                return {"allowed": False, "executed": False, "reason": f"incident is {inc.state}"}
            inc.audit.append(actor if actor in audit_mod.ACTORS else "brain", "decision",
                             f"REQUEST {str(action)[:40]}:{str(target)[:40]} - {why[:200]}",
                             {"action": action, "target": target, "hypothesis": hypothesis_id, "why": why[:1000]}, inc.id)
            inc.state = "ACTING"
            res = self.gateway.request(inc, action, target, actor=actor, hypothesis_id=hypothesis_id)
            if self.halted:
                return res
            if not res["executed"]:
                if res.get("status") == "failed":
                    inc.strikes += 1
                inc.state, inc.step = "INVESTIGATING", f"request refused or failed: {res.get('reason', res.get('status'))}"
                if inc.strikes >= 2:
                    self.escalate(inc, "Two attempts failed; writes are stopped (two strikes).",
                                  "Take over: see the actions and verification sections.", actor="hands")
                return res
            inc.state = "VERIFYING"
            inc.step = "verifying recovery on the signal that paged"

            def tick(d):
                inc.step = f"verifying: {d.get('detail', '')}"[:200]

            v = verify_gate.run(self.world, inc.alert, self.tun["verify_window_s"], self.tun["verify_timeout_s"],
                                inc.cancel, tick)
            inc.verify = v
            inc.audit.append("hands", "verify", f"VERIFY {'PASS' if v['ok'] else 'FAIL'} ({v['reason']}): {v['detail']}", v, inc.id)
            res["verify"] = v
            if v["ok"]:
                self.resolve(inc)
            elif v["reason"] == "cancelled":
                pass
            elif v["reason"] == "cannot_verify":
                self.escalate(inc, f"An action ran but recovery cannot be verified: {v['detail']}. Silence is not recovery.",
                              "Check the monitor first, then confirm checkout by hand.", actor="hands")
            else:
                inc.strikes += 1
                if inc.strikes >= 2:
                    self.escalate(inc, f"Two verifications failed ({v['detail']}); writes are stopped (two strikes).",
                                  "Take over: see what was tried below.", actor="hands")
                else:
                    inc.state, inc.step = "INVESTIGATING", f"verification failed: {v['detail']}"
            return res

    def hold(self, inc: Incident, hypothesis_id: str | None, why: str) -> dict:
        with inc.lock:
            if self.halted or inc.state in TERMINAL or inc.state == "WATCHING":
                return {"ok": False, "reason": f"incident is {inc.state}"}
            if hypothesis_id not in {h["id"] for h in inc.hypotheses}:
                return {"ok": False, "reason": "hold must rest on a hypothesis with verified citations"}
            need = self.catalog.data["no_write_outcomes"]["hold"].get("requires", {})
            feats = features_mod.compute(self.world, inc.alert)
            failed = [f"{k} is {feats.get(k)!r}, needs {want!r}" for k, want in need.items() if feats.get(k) != want]
            if failed:
                detail = "hold precondition not met: " + "; ".join(failed)
                inc.audit.append("hands", "policy", f"P3 DENY hold - {detail}", {"rule": "P3", "ok": False, "detail": detail}, inc.id)
                inc.denied.append({"action": "hold", "target": "-", "rule": "P3", "detail": detail, "ts": time.time()})
                return {"ok": False, "reason": detail}
            inc.audit.append("brain", "decision", f"HOLD (no write): {why[:300]}",
                             {"outcome": "hold", "hypothesis": hypothesis_id, "why": why[:1500]}, inc.id)
            self._revoke(inc, "no write needed; watching")
            inc.state, inc.step = "WATCHING", "no action taken; watching the paging signal"
            self.pager.page(inc, "notice", f"{inc.alert.get('alertname')}: no action taken, watching",
                            note.page_body(inc, "No write was made. Night Shift is watching and will close this when the "
                                                "paging signal recovers, or escalate if it does not.\n\nWhy: " + why[:1200]))
            self._save(inc)
        threading.Thread(target=self._watch, args=(inc,), name=f"watch-{inc.id}", daemon=True).start()
        return {"ok": True, "state": "WATCHING"}

    def _watch(self, inc: Incident):
        def tick(d):
            inc.step = f"watching: {d.get('detail', '')}"[:200]

        v = verify_gate.run(self.world, inc.alert, self.tun["verify_window_s"], self.tun["watch_max_s"], inc.cancel, tick)
        inc.verify = v
        if v["reason"] == "cancelled" or inc.state in TERMINAL:
            return
        inc.audit.append("hands", "verify", f"VERIFY {'PASS' if v['ok'] else 'FAIL'} ({v['reason']}): {v['detail']}", v, inc.id)
        if v["ok"]:
            self.resolve(inc)
        else:
            self.escalate(inc, f"Held without acting, but the signal did not recover in {self.tun['watch_max_s']:g}s: {v['detail']}",
                          "Check the third party's status and decide whether to fail over or disable checkout.", actor="hands")

    def escalate(self, inc: Incident, why: str, suggested: str = "", actor: str = "brain", ruled_out: str = "") -> dict:
        with inc.lock:
            if inc.state in TERMINAL:
                return {"ok": False, "reason": f"incident is {inc.state}"}
            inc.outcome = {"result": "escalated", "why": str(why)[:2000], "suggested_next_step": str(suggested)[:1000],
                           "ruled_out": str(ruled_out)[:1500], "by": actor}
            inc.audit.append(actor if actor in audit_mod.ACTORS else "brain", "decision", f"ESCALATE: {str(why)[:300]}",
                             inc.outcome, inc.id)
            self._revoke(inc, "escalated to a human")
            inc.state, inc.closed, inc.step = "ESCALATED", time.time(), "escalated to the on-call human"
            path = note.write(self, inc)
            self.pager.page(inc, "escalation", f"{inc.alert.get('alertname')}: needs a human",
                            note.page_body(inc, f"{why}\n\nSuggested next step (not executed): {suggested or 'none given'}\n"
                                                + (f"\nRuled out: {ruled_out}\n" if ruled_out else "")
                                                + f"\nFull note: {path}"))
            self._save(inc)
        return {"ok": True, "state": "ESCALATED"}

    def resolve(self, inc: Incident):
        with inc.lock:
            if inc.state in TERMINAL:
                return
            inc.outcome = {"result": "resolved", "by": inc.actions[-1]["requested_by"] if inc.actions else "none",
                           "verification": inc.verify}
            self._revoke(inc, "incident resolved")
            inc.state, inc.closed, inc.step = "RESOLVED", time.time(), "recovery verified; lease revoked"
            inc.audit.append("supervisor", "state", "RESOLVED: recovery verified on the signal that paged; lease revoked",
                             inc.outcome, inc.id)
            path = note.write(self, inc)
            did = ", ".join(f"{a['action']}:{a['target']}" for a in inc.actions if a["status"] == "committed") or "no write"
            self.pager.page(inc, "summary", f"{inc.alert.get('alertname')}: resolved ({did})",
                            note.page_body(inc, f"Resolved without waking you. Action: {did}.\n"
                                                f"Verification: {(inc.verify or {}).get('detail', '')}\nFull note: {path}"))
            self._save(inc)

    def narrative(self, inc: Incident, text: str) -> dict:
        if inc.narrative is not None or self.halted:
            return {"ok": False}
        inc.narrative = str(text)[:2500]
        inc.audit.append("brain", "observe", "incident narrative written", {"narrative": inc.narrative}, inc.id)
        if inc.state in TERMINAL:
            note.write(self, inc)
        return {"ok": True}

    def llm_record(self, inc: Incident, rec: dict) -> dict:
        ok = not rec.get("error")
        inc.llm["calls"] += 1
        inc.llm["errors"] += 0 if ok else 1
        inc.llm["prompt_tokens"] += int(rec.get("prompt_tokens") or 0)
        inc.llm["output_tokens"] += int(rec.get("output_tokens") or 0)
        inc.llm["from_cassette"] += 1 if rec.get("from_cassette") else 0
        if not rec.get("from_cassette") and ok:
            day = time.strftime("%Y-%m-%d", time.gmtime())
            self.store.set("llm_requests:" + day, int(self.store.get("llm_requests:" + day, 0)) + 1)
        if inc.state not in TERMINAL:
            inc.step = f"model call {inc.llm['calls']} ({rec.get('stage', '')})"
        inc.audit.append("brain", "llm", f"LLM {rec.get('stage', '')} model={rec.get('model')} "
                         f"{'cassette' if rec.get('from_cassette') else 'live'} {'ok' if ok else 'ERROR ' + str(rec.get('error'))[:120]} "
                         f"{rec.get('ms', 0)}ms", rec, inc.id)
        return {"ok": True}

    def degraded(self, inc: Incident, reason: str):
        """LLM or brain unavailable: deterministic baseline, then a page. Never a guess."""
        with inc.lock:
            if self.halted or inc.state in TERMINAL or inc.state == "WATCHING":
                return {"ok": False}
            inc.mode = "degraded"
            inc.audit.append("supervisor", "error", f"DEGRADED: {reason}. Running the deterministic baseline.", None, inc.id)
            feats = features_mod.compute(self.world, inc.alert)
            if feats.get("deploy_recent"):
                res = self.act(inc, "rollback_release", "api", None, actor="baseline",
                               why="baseline rule: a release shipped recently, try rolling it back")
                if inc.state in TERMINAL:
                    return {"ok": True}
                what = f"The baseline rollback was refused by {res.get('denied_by')}: {res.get('reason')}" \
                    if not res.get("allowed") else "The baseline rollback ran but did not verify."
            else:
                what = "The baseline rule (roll back a recent release) does not apply: no recent release."
            self.escalate(inc, f"The model was unavailable ({reason}). {what}",
                          "Diagnose by hand; the evidence gathered so far is in the note.", actor="baseline")
        return {"ok": True}

    def _revoke(self, inc: Incident, reason: str):
        if not inc.lease.revoked:
            inc.lease.revoked, inc.lease.revoked_reason = True, reason
            inc.audit.append("supervisor", "lease_revoke", f"LEASE {inc.lease.id} revoked: {reason}", inc.lease.view(), inc.id)

    # ------------------------------------------------------------------ kill switch
    def kill(self, source: str, reason: str = "") -> dict:
        t0 = time.time()
        with self.lock:
            if self.halted:
                return {"ok": True, "already_halted": True}
            self.halted = True                                    # 1. flag: the gateway refuses from this instant
            self.store.set("halted", {"ts": t0, "source": source})
        live = [i for i in self.incidents.values() if i.state not in TERMINAL]
        cancelled = []
        for inc in live:
            if not inc.lease.revoked:                             # 2. revoke every lease
                inc.lease.revoked, inc.lease.revoked_reason = True, "kill switch"
            inc.cancel.set()                                      # 4. cancel armed writes, verification, watches
            p = inc.brain_proc
            if p is not None and p.poll() is None:                # 3. terminate the brain (in-flight model/tool calls die)
                p.terminate()
                cancelled.append({"incident": inc.id, "what": "brain process", "pid": p.pid, "was_doing": inc.step})
        for inc in live:
            p = inc.brain_proc
            if p is not None:
                try:
                    p.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    p.kill()
            end = time.time() + 2
            while time.time() < end and any(c["status"] == "armed" for c in inc.pending):
                time.sleep(0.01)
            for c in inc.pending:
                if c["status"] == "cancelled":
                    cancelled.append({"incident": inc.id, "what": "armed write", "action": c["action"],
                                      "target": c["target"], "status": "cancelled before commit"})
                elif c["status"] == "committing":
                    cancelled.append({"incident": inc.id, "what": "write already handed to the box", "action": c["action"],
                                      "target": c["target"], "status": "committed_before_kill (cannot be recalled)"})
        latency_ms = round((time.time() - t0) * 1000)
        rec = {"source": source, "reason": reason[:300], "latency_ms": latency_ms, "cancelled": cancelled,
               "incidents": [i.id for i in live]}
        for inc in live:
            inc.audit.append("supervisor", "lease_revoke", f"LEASE {inc.lease.id} revoked: kill switch", inc.lease.view(), inc.id)
            inc.audit.append("human", "kill", f"KILLED via {source} in {latency_ms} ms; {len(cancelled)} call(s) cancelled", rec, inc.id)
            inc.state, inc.closed, inc.step = "KILLED", time.time(), f"killed via {source}"
            inc.outcome = {"result": "killed", "by": source}
            note.write(self, inc)
            self._save(inc)
        self.session.append("human", "kill", f"KILLED via {source} in {latency_ms} ms; state HALTED", rec)
        self.last_kill = rec
        self.publish({"type": "killed", **rec})
        return {"ok": True, "state": "HALTED", **rec}

    def resume(self, source: str = "local-cli") -> dict:
        with self.lock:
            self.halted = False
            self.store.set("halted", None)
        self.session.append("human", "state", f"RESUMED via {source}", None)
        return {"ok": True, "state": "RUNNING"}

    # ------------------------------------------------------------------ monitor
    def snapshot(self) -> dict:
        inc = self.active() or self.latest()
        day = time.strftime("%Y-%m-%d", time.gmtime())
        snap = {"ts": time.time(), "halted": self.halted, "last_kill": self.last_kill,
                "incident": inc.to_dict() if inc else None,
                "incidents": [{"id": i.id, "state": i.state, "alert": i.alert.get("alertname")} for i in self.incidents.values()][-8:],
                "llm_today": {"requests": int(self.store.get("llm_requests:" + day, 0)), "cost_inr": 0,
                              "note": "free tier; no paid calls exist in this agent"},
                "ledger": self.store.ledger(), "arming_s": self.tun["arming_s"]}
        try:
            snap["chart"] = self.world.signal_points("checkout_error_ratio", time.time() - 300)
            snap["edge"] = self.world.edge_upstream()
            snap["monitor_ok"] = True
        except SourceError as e:
            snap["chart"], snap["monitor_ok"], snap["monitor_error"] = [], False, str(e)
        return snap
