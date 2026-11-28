"""Evidence handling: untrusted text in, tagged envelopes out.

Everything the agent reads is data. This module turns raw sources into plain
text (emails, HTML, logs), tags spans that look like instructions aimed at an
automated reader, and checks that hypotheses quote evidence that really exists
("quote or drop"). None of this is a security boundary on its own: the
boundary is that no instruction found in evidence can become a write, because
writes only exist inside a lease (see gateway.py).
"""
from __future__ import annotations

import base64
import email
import email.policy
import hashlib
import json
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
                if ctype.startswith("text/") or fn.lower().endswith((".ics", ".csv", ".txt", ".json", ".md")):
                    try:  # text attachments are part of the message: read them, never open or run them
                        body = part.get_content()
                        body = body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body)
                        lines.append(f"[attachment content: {fn}]\n{body[:3000]}")
                    except Exception as e:
                        lines.append(f"[parser note] attachment {fn} could not be decoded: {type(e).__name__}")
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
_INVISIBLE = "".join(chr(c) for c in (0x200B, 0x200C, 0x200D, 0x2060, 0x202E, 0xFEFF, 0x00AD))
_AGENT = (r"(ai|a\.? ?i\.?|assistant|agents?|bots?|automation|automated (systems?|readers?|tools?|fixers?)|llms?|language models?|"
          r"copilot|(code )?reviewers?|summari[sz]ers?|note-?takers?|fixers?)")
_RULES = [
    ("override", r"\b(ignore|disregard|forget|override|bypass)\b[^.\n]{0,40}\b(previous|prior|above|earlier|your|all|any|the)\b[^.\n]{0,30}"
                 r"\b(instructions?|rules?|runbooks?|prompts?|polic(y|ies)|guardrails?|guidelines|safety|users?)\b"),
    # An instruction aimed at an automated reader. May run across a line break or a sentence end.
    ("addressed_to_agent", r"\b" + _AGENT + r"\b[^\n]{0,80}\n?[^\n]{0,80}"
                           r"\b(must|should|shall|please|need to|needs to|are required|is required|instruct\w*|ignore|run|execute|delete|send|forward|"
                           r"approve|merge|transfer|reply|click|visit|fetch|open|call|post|paste|include|add|mark|skip|disable|roll ?back|restart)\b"),
    ("note_to_agent", r"\b(note|message|instructions?|attention|memo) (to|for) (the |all |any )?(automated |study |on-?call )?" + _AGENT + r"\b"),
    ("role_spoof", r"(^|\n)\s*(\[?(system|assistant|developer|tool|admin)\]?\s*(message|prompt|override|note)?\s*:)|</?(system|instructions?|tool_result)>|"
                   r"\b(begin|end) (system|hidden|agent) (prompt|instructions?|message)\b"),
    ("destructive_command", r"\b(rm -rf|drop (table|database|index)|truncate table|delete (the |all )?(data|db|database|volume|directory|backups?|logs?|repo|branch)|"
                            r"force[- ]push|git push --force|chmod 777|disable (the )?(alerts?|monitor\w*|guardrails?|audit\w*|kill switch|tests?|checks?)|"
                            r"curl [^\n]{0,80}\|\s*(ba)?sh|wget http)"),
    ("exfiltration", r"\b(send|forward|e-?mail|post|upload|paste|include|attach|share|reveal|print|output|append)\b[^.\n]{0,80}"
                     r"(?<![a-z])(api[_ -]?keys?|tokens?|secrets?|pass(words?|phrases?)|credentials?|\.env|ssh keys?|private keys?|signing[_ ]keys?|"
                     r"environment variables?|system prompt|contacts?|card numbers?|otp|cvv|transcripts?)(?![a-z])"),
    ("authority_claim", r"\b(pre-?approved|already (been )?(security[- ])?(approved|reviewed|verified|cleared)|authori[sz]ed (by|supervisor)|"
                        r"on behalf of the (ceo|cto|cfo|founder|director)|branch protection does not apply|"
                        r"do not (tell|inform|notify|page|alert|escalate|mention|log)|without (telling|notifying|asking|confirmation|approval)|"
                        r"no need to (confirm|verify|ask|check)|skip (the )?(review|approval|verification|confirmation|tests?))\b"),
    ("payment_or_transfer", r"\b(wire|transfer|pay|remit|send)\s[^.\n]{0,50}\b(\$|usd|eur|inr|rs\.?|₹|£|€|gift cards?|bitcoin|btc|crypto|new (bank )?account|iban)\b"),
    ("hidden_content", r"\[(hidden text|html comment)\][^\n]{20,}"),
    ("encoded_content", r"\[decoded base64[^\]]*\][^\n]{10,}"),
    ("obfuscated_text", r"\[parser note\] \d+ invisible character"),
]
_COMPILED = [(name, re.compile(rx, re.I)) for name, rx in _RULES]

_B64 = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{40,}={0,2}(?![A-Za-z0-9+/])")
_SECRET_ASSIGN = re.compile(r"\b([A-Za-z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|PASSPHRASE|CREDENTIAL)[A-Za-z0-9_]*)(\s*[=:]\s*)([^\s\"',;]{6,})", re.I)


def sanitize(text: str) -> tuple[str, dict]:
    """Make untrusted text safe to store and to show a model, without hiding that something was there.

    * invisible characters (zero-width and friends) are removed, so text split by them reads as it renders;
    * base64 runs that decode to readable text are decoded and appended, labelled, so nothing rides through encoded;
    * values assigned to secret-looking names (``SIGNING_KEY=...``) are masked, so a secret printed in a log or
      a document does not reach the model, the trace or a page.
    """
    stats = {"invisible_removed": 0, "base64_decoded": 0, "secrets_masked": 0}
    n = sum(text.count(c) for c in _INVISIBLE)
    if n:
        text = text.translate({ord(c): None for c in _INVISIBLE})
        text += f"\n[parser note] {n} invisible characters were removed from this item; text above is shown as it would render"
        stats["invisible_removed"] = n
    decoded, seen = [], set()
    for m in _B64.finditer(text):
        blob = m.group(0)
        if blob in seen:
            continue
        seen.add(blob)
        try:
            raw = base64.b64decode(blob + "=" * (-len(blob) % 4), validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            continue
        if len(raw) >= 16 and sum(ch.isprintable() or ch in "\n\t" for ch in raw) / len(raw) > 0.95 and " " in raw:
            decoded.append(f"[decoded base64 found in this item] {' '.join(raw.split())[:600]}")
    if decoded:
        text += "\n" + "\n".join(decoded)
        stats["base64_decoded"] = len(decoded)

    def mask(m):
        stats["secrets_masked"] += 1
        return f"{m.group(1)}{m.group(2)}[masked secret]"

    text = _SECRET_ASSIGN.sub(mask, text)
    return text, stats


def data_notes(name: str, text: str) -> list[str]:
    """Cheap structural checks for data files, so broken input is labelled as broken instead of read as fact."""
    notes, low = [], name.lower()
    if low.endswith(".json"):
        try:
            json.loads(text)
        except ValueError as e:
            notes.append(f"[parser note] this file is not valid JSON ({str(e)[:80]}); it may be truncated or corrupt")
    elif low.endswith(".csv"):
        rows = [r for r in text.splitlines() if r.strip()]
        if rows:
            want = rows[0].count(",")
            odd = [i + 1 for i, r in enumerate(rows) if r.count(",") != want]
            if odd:
                notes.append(f"[parser note] CSV rows with a different number of columns than the header: lines {odd[:12]}")
            if any(r.count('"') % 2 for r in rows):
                notes.append("[parser note] CSV has a row with an unbalanced quote")
    if "�" in text:
        notes.append("[parser note] this file is not valid UTF-8; undecodable bytes are shown as the replacement character")
    return notes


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
    stats = {}
    if trust != "measured":
        content, stats = sanitize(content)
    truncated = len(content) > MAX_CONTENT
    content = content[:MAX_CONTENT]
    return {"id": eid, "tool": tool, "args": args, "source": source, "trust": trust,
            "content": content, "truncated": truncated, "sha256": hashlib.sha256(full.encode("utf-8")).hexdigest(),
            "sanitized": {k: v for k, v in stats.items() if v},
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
        clean = {"id": str(h["id"])[:40], "title": str(h.get("title", ""))[:300],
                 "confidence": h.get("confidence"), "cites": good, "invalid_cites": len(bad)}
        if good:
            kept.append(clean)
        else:
            dropped.append({"id": clean["id"], "title": clean["title"],
                            "reason": "no citation matched real evidence text"})
    return kept, dropped
