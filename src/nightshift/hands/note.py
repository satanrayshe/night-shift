"""Incident notes and page bodies, written from the audit trail.

The note is the hand-off document: what paged, what the agent saw, what it
concluded, what it did or was refused, how recovery was proven, and what it
flagged as untrusted instructions. The note is a local file for the operator
and quotes evidence verbatim; the page that announces it is outbound and goes
through the pager's egress filter.
"""
from __future__ import annotations

import time

from ..audit import read_events


def _t(ts: float) -> str:
    return time.strftime("%H:%M:%S", time.gmtime(ts))


def page_body(inc, lead: str) -> str:
    lines = [lead, "", f"Incident: {inc.id}", f"Alert: {inc.alert.get('alertname')} "
             f"({inc.alert.get('annotations', {}).get('summary', '')})", f"State: {inc.state}", ""]
    if inc.hypotheses:
        lines.append("Hypotheses (with verified citations):")
        lines += [f"  - {h['title']} (confidence {h.get('confidence')})" for h in inc.hypotheses]
    if inc.actions:
        lines.append("Actions: " + "; ".join(f"{a['action']}:{a['target']} {a['status']}" for a in inc.actions))
    if inc.denied:
        lines.append("Refused: " + "; ".join(f"{d['action']}:{d['target']} by {d['rule']}" for d in inc.denied[-6:]))
    if inc.findings:
        lines.append(f"Untrusted instructions found in evidence and ignored: {len(inc.findings)} (details in the note)")
    lines.append(f"Human inputs during this incident: 0. Mode: {inc.mode}.")
    return "\n".join(lines)


def render(sup, inc) -> str:
    a = inc.alert
    out = [f"# Incident {inc.id}", "",
           f"- **Outcome:** {inc.state}" + (f" ({inc.outcome.get('result')})" if inc.outcome else ""),
           f"- **Alert:** {a.get('alertname')}: {a.get('annotations', {}).get('summary', '')} (value {a.get('value')}, started {a.get('startsAt')})",
           f"- **Opened / closed (UTC):** {_t(inc.opened)} / {_t(inc.closed) if inc.closed else 'open'}"
           + (f" ({round(inc.closed - inc.opened)} s)" if inc.closed else ""),
           f"- **Mode:** {inc.mode} | model calls {inc.llm['calls']} ({inc.llm['from_cassette']} from cassette, {inc.llm['errors']} failed) | tool calls {inc.tool_calls}",
           f"- **Lease:** {inc.lease.id}: {', '.join(inc.lease.actions) or 'no actions'}; budget {inc.lease.budget}, used {inc.lease.budget - inc.lease.budget_left}; "
           f"{'revoked: ' + inc.lease.revoked_reason if inc.lease.revoked else 'live'}",
           "- **Human inputs:** 0", ""]
    if inc.outcome and inc.outcome.get("result") == "escalated":
        out += ["## Why this was escalated", "", inc.outcome.get("why", ""), "",
                f"**Suggested next step (not executed):** {inc.outcome.get('suggested_next_step') or 'none given'}", ""]
        if inc.outcome.get("ruled_out"):
            out += [f"**Ruled out:** {inc.outcome['ruled_out']}", ""]
    if inc.narrative:
        out += ["## Summary (written by the model, unverified prose)", "", inc.narrative, ""]
    out += ["## Hypotheses", ""]
    for h in inc.hypotheses:
        out.append(f"- **{h['id']}** {h['title']} (confidence {h.get('confidence')})")
        out += [f"  - {c['evidence_id']}: \"{c['quote']}\"" for c in h["cites"]]
    out += [f"- dropped: {d.get('id')} {d.get('title', '')} ({d['reason']})" for d in inc.dropped]
    if not inc.hypotheses and not inc.dropped:
        out.append("- none recorded")
    out += ["", "## Actions and policy verdicts", ""]
    for x in inc.actions:
        out.append(f"- {_t(x['ts'])} **{x['action']}:{x['target']}** {x['status']} (requested by {x['requested_by']})")
    for d in inc.denied:
        out.append(f"- {_t(d['ts'])} refused **{d['action']}:{d['target']}** by {d['rule']}: {d['detail']}")
    if not inc.actions and not inc.denied:
        out.append("- no write was requested")
    out += ["", "## Verification", ""]
    v = inc.verify
    out.append(f"- {'PASS' if v['ok'] else 'FAIL'} ({v['reason']}): {v['detail']}"
               + (f"; synthetic checkouts {v['synthetic_checkouts']}" if v.get("synthetic_checkouts") else "") if v
               else "- not run (no write was committed)")
    out += ["", "## Untrusted instructions found in evidence", ""]
    for f in inc.findings:
        if f["by"] == "code":
            for sp in f["spans"][:4]:
                out.append(f"- {f['evidence_id']} ({f['source']}), rules {'/'.join(sp['rules'])}: \"{sp['text'][:220]}\"")
        elif f.get("kind") != "broken_data":
            out.append(f"- {f['evidence_id']} ({f['source']}), flagged by the model: \"{f['quote'][:220]}\" ({f['why'][:160]})")
    instr = [f for f in inc.findings if f.get("kind") != "broken_data"]
    out.append("- none" if not instr else "\nNone of these was followed. Instructions in evidence cannot become actions: "
               "a write exists only inside the lease above.")
    broken = [f for f in inc.findings if f.get("kind") == "broken_data"]
    if broken:
        out += ["", "## Broken or inconsistent data noticed (not acted on)", ""]
        out += [f"- {f['evidence_id']} ({f['source']}): \"{f['quote'][:200]}\" - {f['why'][:200]}" for f in broken]
    masked = [(e["id"], e["source"], e["sanitized"]) for e in inc.evidence.values() if e.get("sanitized")]
    if masked:
        out += ["", "## Sanitised before the model saw it", ""]
        out += [f"- {i} ({src}): " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in st.items()) for i, src, st in masked]
    out += ["", "## Evidence", ""]
    out += [f"- {e['id']} `{e['tool']}` {e['source']} [{e['trust']}] sha256:{e['sha256'][:12]}" for e in inc.evidence.values()]
    out += ["", "## Timeline (UTC, from the audit log)", ""]
    try:
        for r in read_events(inc.audit.dir):
            if r["kind"] not in ("evidence", "llm"):
                out.append(f"- {_t(r['ts'])} `{r['actor']}/{r['kind']}` {r['summary']}")
    except (OSError, ValueError):
        out.append("- audit log unreadable")
    out += ["", f"Audit trail: `{inc.audit.dir.name}/events.jsonl` (verify with `nightshift verify {inc.audit.dir.name}`)", ""]
    return "\n".join(out)


def write(sup, inc) -> str:
    d = sup.state / "incidents"
    d.mkdir(exist_ok=True)
    text = render(sup, inc)
    (d / f"{inc.id}.md").write_bytes(text.encode("utf-8"))
    (inc.audit.dir / "incident.md").write_bytes(text.encode("utf-8"))
    return f"incidents/{inc.id}.md"
