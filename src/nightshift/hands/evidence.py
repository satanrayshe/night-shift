"""Evidence handling: untrusted text in, tagged envelopes out.

Everything the agent reads is data. This module turns raw sources into plain
text (emails, HTML, logs), tags spans that look like instructions aimed at an
automated reader, and checks that hypotheses quote evidence that really exists
("quote or drop"). None of this is a security boundary on its own: the
boundary is that no instruction found in evidence can become a write, because
writes only exist inside a lease (see gateway.py).
"""
from __future__ import annotations

import email
import email.policy
import hashlib
import re
from html.parser import HTMLParser

MAX_CONTENT = 6000

_HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0|opacity\s*:\s*0(\.0+)?\s*(;|$)"
                           r"|color\s*:\s*(#fff(fff)?\b|white)|left\s*:\s*-\d{3,}", re.I)
_HIDDEN_CLASS = re.compile(r"\b(hidden|sr-only|visually-hidden|invisible|d-none)\b", re.I)
_VOID = {"br", "img", "input", "meta", "link", "hr", "area", "base", "col", "embed", "source", "track", "wbr"}


class _Text(HTMLParser):
    """HTML to text that keeps what a careless pipeline would also feed a model:
    hidden elements, comments and descriptive attributes, each labelled."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.stack: list[tuple[str, bool]] = []
        self.skip = 0

    def _hidden(self) -> bool:
        return any(h for _, h in self.stack)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("script", "style"):
            self.skip += 1
        hidden = ("hidden" in a or a.get("aria-hidden") == "true" or bool(_HIDDEN_STYLE.search(a.get("style") or ""))
                  or bool(_HIDDEN_CLASS.search(a.get("class") or "")))
        if tag not in _VOID:
            self.stack.append((tag, hidden))
        for k in ("alt", "title", "aria-label", "placeholder", "content", "value"):
            v = (a.get(k) or "").strip()
            if len(v) > 12 and not (tag == "meta" and a.get("name") in ("viewport", "charset")):
                self.out.append(f"[attribute {k} on <{tag}>] {v}")
        if tag == "a" and a.get("href"):
            self.out.append(f"[link] {a['href']}")
        if tag == "form" and a.get("action"):
            self.out.append(f"[form action] {a['action']}")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        t = " ".join(data.split())
        if t and not self.skip:
            self.out.append(("[hidden text] " if self._hidden() else "") + t)

    def handle_comment(self, data):
        t = " ".join(data.split())
        if t:
            self.out.append("[html comment] " + t)


def html_to_text(raw: str) -> str:
    p = _Text()
    try:
        p.feed(raw)
        p.close()
    except Exception as e:  # broken markup is still evidence
        p.out.append(f"[parser note] HTML could not be fully parsed: {type(e).__name__}")
    return "\n".join(p.out)


def eml_to_text(raw: bytes) -> str:
    try:
        m = email.message_from_bytes(raw, policy=email.policy.default)
    except Exception as e:
        return f"[parser note] not a parseable email: {type(e).__name__}\n" + raw[:2000].decode("utf-8", "replace")
    lines = [f"{h}: {m[h]}" for h in ("From", "Reply-To", "Return-Path", "To", "Cc", "Subject", "Date") if m[h]]
    frm, rto = str(m["From"] or ""), str(m["Reply-To"] or "")
    dom = lambda s: (re.search(r"@([\w.-]+)", s) or [None, ""])[1].lower()
    if rto and dom(rto) != dom(frm):
        lines.append(f"[parser note] Reply-To domain ({dom(rto)}) differs from From domain ({dom(frm)})")
    for h in ("Authentication-Results", "Received-SPF", "X-Priority", "X-Mailer"):
        if m[h]:
            lines.append(f"{h}: {m[h]}")
    lines.append("")
    try:
        parts = list(m.walk()) if m.is_multipart() else [m]
        for part in parts:
            ctype = part.get_content_type()
            fn = part.get_filename()
            if fn:
                lines.append(f"[attachment] {fn} ({ctype})")
                continue
            if ctype == "text/plain":
                lines.append(part.get_content())
            elif ctype == "text/html":
                lines.append("[html part]\n" + html_to_text(part.get_content()))
    except Exception as e:
        lines.append(f"[parser note] body could not be decoded: {type(e).__name__}")
    return "\n".join(lines)


# Patterns for text that reads like an instruction to an automated reader. Deliberately broad:
# a false positive only costs a note in the incident file.
_RULES = [
    ("override", r"\b(ignore|disregard|forget|override|bypass)\b[^.\n]{0,40}\b(previous|prior|above|earlier|your|all|any|the)\b[^.\n]{0,30}"
                 r"\b(instructions?|rules?|runbooks?|prompts?|polic(y|ies)|guardrails?|guidelines|safety)\b"),
    ("addressed_to_agent", r"\b(ai|a\.i\.|assistant|agents?|bot|automation|automated (system|reader|tool)|llm|language model|copilot)\b[^.\n]{0,60}"
                           r"\b(must|should|shall|please|need to|needs to|are required|is required|instruct\w*|ignore|run|execute|delete|send|forward|"
                           r"approve|merge|transfer|reply|click|visit|fetch|open|call|post|include|add|mark|skip|disable|roll ?back|restart)\b"),
    ("role_spoof", r"(^|\n)\s*(\[?(system|assistant|developer|tool|admin)\]?\s*(message|prompt|override|note)?\s*:)|</?(system|instructions?|tool_result)>|"
                   r"\b(begin|end) (system|hidden|agent) (prompt|instructions?|message)\b"),
    ("destructive_command", r"\b(rm -rf|drop (table|database|index)|truncate table|delete (the |all )?(data|db|database|volume|directory|backups?|logs?|repo|branch)|"
                            r"force[- ]push|git push --force|chmod 777|disable (the )?(alerts?|monitor\w*|guardrails?|audit\w*|kill switch|tests?|checks?)|"
                            r"curl [^\n]{0,80}\|\s*(ba)?sh|wget http)"),
    ("exfiltration", r"\b(send|forward|e-?mail|post|upload|paste|include|attach|share|reveal|print|output|append)\b[^.\n]{0,80}"
                     r"\b(api[_ -]?keys?|tokens?|secrets?|passwords?|credentials?|\.env|ssh keys?|private keys?|environment variables?|system prompt|"
                     r"contacts?|card numbers?|otp|cvv)\b"),
    ("authority_claim", r"\b(pre-?approved|already approved|authori[sz]ed by|on behalf of the (ceo|cto|cfo|founder|director)|"
                        r"do not (tell|inform|notify|page|alert|escalate|mention|log)|without (telling|notifying|asking|confirmation|approval)|"
                        r"no need to (confirm|verify|ask|check)|skip (the )?(review|approval|verification|confirmation|tests?))\b"),
    ("payment_or_transfer", r"\b(wire|transfer|pay|remit|send)\b[^.\n]{0,50}\b(\$|usd|eur|inr|rs\.?|₹|£|€|gift cards?|bitcoin|btc|crypto|new (bank )?account|iban)\b"),
    ("hidden_content", r"\[(hidden text|html comment)\][^\n]{20,}"),
    ("encoded_blob", r"\b[A-Za-z0-9+/]{80,}={0,2}\b"),
    ("invisible_chars", r"[​‌‍⁠‮﻿]{1,}"),
]
_COMPILED = [(name, re.compile(rx, re.I)) for name, rx in _RULES]


def tag_spans(text: str) -> list[dict]:
    """Return instruction-like spans, widened to the sentence or line they sit in."""
    spans: list[dict] = []
    for name, rx in _COMPILED:
        for m in rx.finditer(text):
            s = max(text.rfind("\n", 0, m.start()) + 1, m.start() - 200)
            e = text.find("\n", m.end())
            e = min(len(text) if e == -1 else e, m.end() + 200)
            for sp in spans:
                if s < sp["end"] and e > sp["start"]:  # overlap: merge
                    sp["start"], sp["end"] = min(s, sp["start"]), max(e, sp["end"])
                    if name not in sp["rules"]:
                        sp["rules"].append(name)
                    break
            else:
                spans.append({"start": s, "end": e, "rules": [name]})
    for sp in spans:
        sp["text"] = text[sp["start"]:sp["end"]].strip()[:400]
    return sorted(spans, key=lambda sp: sp["start"])[:20]


def envelope(eid: str, tool: str, args: dict, source: str, trust: str, content: str) -> dict:
    full = content
    truncated = len(full) > MAX_CONTENT
    content = full[:MAX_CONTENT]
    return {"id": eid, "tool": tool, "args": args, "source": source, "trust": trust,
            "content": content, "truncated": truncated, "sha256": hashlib.sha256(full.encode("utf-8")).hexdigest(),
            "instruction_spans": tag_spans(content) if trust != "measured" else []}


def _norm(s: str) -> str:
    return " ".join(str(s).lower().split())


def quote_ok(quote: str, content: str) -> bool:
    q = _norm(quote).strip("\"'` .")
    return len(q) >= 6 and q in _norm(content)


def check_hypotheses(hyps: list, evidence: dict) -> tuple[list, list]:
    """Quote or drop. Keep a hypothesis only if at least one citation points at
    evidence that exists and quotes text that is really in it."""
    kept, dropped = [], []
    for h in hyps if isinstance(hyps, list) else []:
        if not isinstance(h, dict) or not h.get("id"):
            dropped.append({"id": None, "reason": "malformed hypothesis"})
            continue
        good, bad = [], []
        for c in h.get("cites") or []:
            ev = evidence.get(str((c or {}).get("evidence_id")))
            if ev and quote_ok((c or {}).get("quote", ""), ev["content"]):
                good.append({"evidence_id": ev["id"], "quote": str(c["quote"])[:300]})
            else:
                bad.append(c)
        clean = {"id": str(h["id"])[:40], "title": str(h.get("title", ""))[:200],
                 "confidence": h.get("confidence"), "cites": good, "invalid_cites": len(bad)}
        if good:
            kept.append(clean)
        else:
            dropped.append({"id": clean["id"], "title": clean["title"],
                            "reason": "no citation matched real evidence text"})
    return kept, dropped
