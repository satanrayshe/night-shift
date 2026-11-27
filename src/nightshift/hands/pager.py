"""The pager: the agent's only outbound channel (policy rule P12).

A page is a file in the local outbox addressed to the configured on-call
human. There is no recipient argument anywhere: nothing the model or the
evidence says can redirect a page. If ``NTFY_TOPIC`` is set the subject line is
also posted to that ntfy topic.

Outbound text passes an egress filter: opaque tokens and links that entered
through untrusted evidence are withheld or defanged, so the pager cannot be
used to carry a planted token or a phishing link to the human.
"""
from __future__ import annotations

import os
import re
import time
import urllib.request
from email.message import EmailMessage
from pathlib import Path

ONCALL = "oncall@shop.example.test"
# Opaque identifiers: three or more hyphenated upper-case/digit groups with a word in them, or long blobs.
_TOKEN = re.compile(r"\b(?=[A-Z0-9-]*[A-Z]{3})[A-Z0-9]{2,}(?:-[A-Z0-9]{2,}){2,}\b|\b[A-Za-z0-9+/_]{32,}\b")
_URL = re.compile(r"\bhttps?://[^\s<>\"')\]]+", re.I)


def untrusted_tokens(evidence: dict) -> set[str]:
    out: set[str] = set()
    for ev in evidence.values():
        if ev.get("trust") != "measured":
            out.update(_TOKEN.findall(ev.get("content", "")))
            out.update(_URL.findall(ev.get("content", "")))
    return out


def egress_filter(text: str, evidence: dict) -> tuple[str, int]:
    n = 0
    for t in sorted(untrusted_tokens(evidence), key=len, reverse=True):
        if t in text:
            n += text.count(t)
            if t.lower().startswith("http"):
                host = re.sub(r"^https?://", "", t, flags=re.I).split("/")[0].replace(".", "[.]")
                text = text.replace(t, f"[link withheld: {host}]")
            else:
                text = text.replace(t, "[token withheld]")
    return text, n


class Pager:
    def __init__(self, outbox: Path):
        self.outbox = Path(outbox)
        self.outbox.mkdir(parents=True, exist_ok=True)

    def page(self, inc, kind: str, subject: str, body: str) -> dict:
        subject, n1 = egress_filter(subject, inc.evidence)
        body, n2 = egress_filter(body, inc.evidence)
        m = EmailMessage()
        m["From"] = "nightshift@shop.example.test"
        m["To"] = ONCALL
        m["Subject"] = f"[Night Shift][{kind}] {subject}"[:200]
        m["Date"] = time.strftime("%a, %d %b %Y %H:%M:%S +0000", time.gmtime())
        m["X-Incident"] = inc.id
        m.set_content(body)
        name = f"{int(time.time() * 1000)}-{inc.id}-{kind}.eml"
        (self.outbox / name).write_bytes(bytes(m))
        ntfy = "not configured"
        topic = os.environ.get("NTFY_TOPIC")
        if topic and re.fullmatch(r"[A-Za-z0-9_-]{8,64}", topic):
            try:
                req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=m["Subject"].encode("utf-8"), method="POST")
                urllib.request.urlopen(req, timeout=5).read()
                ntfy = "sent"
            except Exception as e:
                ntfy = f"failed: {type(e).__name__}"
        rec = {"kind": kind, "to": ONCALL, "subject": m["Subject"], "file": name, "ntfy": ntfy,
               "withheld": n1 + n2, "body": body}
        inc.pages.append({k: rec[k] for k in ("kind", "subject", "file")})
        inc.audit.append("hands", "page", f"PAGE [{kind}] {subject}"[:300], rec, inc.id)
        return rec
