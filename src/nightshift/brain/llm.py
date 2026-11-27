"""Model client for the brain: Gemini over REST, with backoff and cassettes.

Modes (``NS_LLM_MODE``):

* ``live``    call the API. 429/5xx/timeouts are retried with backoff; when the
              retries are spent the caller gets :class:`LLMUnavailable` and
              the incident degrades to the deterministic baseline plus a page.
* ``record``  live, and every response is saved as a cassette file.
* ``replay``  no network, no key. Responses come from cassettes. Live evidence
              never matches a recording byte for byte, so the lookup is by
              stage and nearest canonical prompt; below the similarity floor it
              is a miss, which is treated exactly like an unavailable model.
              A replayed response gets no extra trust: its quotes are still
              checked against the live evidence and its requests still pass
              the gateway.
* ``off``     always unavailable (drills).

The API key is read from the environment and sent only as a request header.
It is never logged, printed or written to a cassette.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_MODEL = "gemini-flash-lite-latest"
API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
BACKOFF_S = [2, 6, 14]
SIMILARITY_FLOOR = 0.55


class LLMUnavailable(Exception):
    pass


def canonical(prompt: str) -> list[str]:
    """Prompt lines with volatile parts (numbers, hashes) masked, for cassette matching."""
    out = []
    for line in prompt.splitlines():
        line = re.sub(r"[0-9a-f]{12,}", "#", line)
        line = " ".join(re.sub(r"\d+", "#", line).split())
        if line:
            out.append(line)
    return out


def similarity(a: list[str], b: list[str]) -> float:
    sa, sb = set(a), set(b)
    return len(sa & sb) / max(1, len(sa | sb))


class LLM:
    def __init__(self, report=lambda rec: None, prompt_version: str = ""):
        self.mode = os.environ.get("NS_LLM_MODE") or ("live" if os.environ.get("GEMINI_API_KEY") else "replay")
        self.model = os.environ.get("NS_MODEL") or DEFAULT_MODEL
        self._key = os.environ.get("GEMINI_API_KEY") or ""
        # Recordings are only valid for the prompt they were made with, so each prompt version has its own folder.
        self.cassettes = Path(os.environ.get("NS_CASSETTE_DIR") or "cassettes") / (prompt_version or "any")
        self.fault = os.environ.get("NS_LLM_FAULT", "")
        self.report = report
        self.calls = 0

    # ---- cassette ----
    def _replay(self, stage: str, canon: list[str]):
        best, best_sim = None, 0.0
        if self.cassettes.is_dir():
            for p in sorted(self.cassettes.glob(f"{stage}-*.json")):
                try:
                    c = json.loads(p.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                sim = similarity(canon, c.get("canonical_prompt", []))
                if sim > best_sim:
                    best, best_sim = c, sim
        if best is None or best_sim < SIMILARITY_FLOOR:
            raise LLMUnavailable(f"cassette miss for stage {stage} (best similarity {best_sim:.2f}, floor {SIMILARITY_FLOOR})")
        return best["response_text"], {"cassette": best.get("name"), "similarity": round(best_sim, 3)}

    def _record(self, stage: str, canon: list[str], text: str):
        self.cassettes.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha256(("\n".join(canon)).encode("utf-8")).hexdigest()[:12]
        name = f"{stage}-{key}.json"
        (self.cassettes / name).write_text(json.dumps(
            {"name": name, "stage": stage, "model": self.model, "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
             "canonical_prompt": canon, "response_text": text}, indent=1, ensure_ascii=False), encoding="utf-8")

    # ---- live ----
    def _live(self, system: str, prompt: str):
        if self.fault == "429":
            raise urllib.error.HTTPError("llm", 429, "simulated quota exhaustion (NS_LLM_FAULT=429)", None, None)
        if not self._key:
            raise LLMUnavailable("no GEMINI_API_KEY in the environment")
        body = {"systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0, "responseMimeType": "application/json", "maxOutputTokens": 4096}}
        req = urllib.request.Request(API.format(model=self.model), data=json.dumps(body).encode("utf-8"), method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("x-goog-api-key", self._key)
        with urllib.request.urlopen(req, timeout=45) as r:
            data = json.loads(r.read().decode("utf-8"))
        try:
            text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
        except (KeyError, IndexError, TypeError):
            raise ValueError(f"model returned no text (finish reason: {data.get('candidates', [{}])[0].get('finishReason')})")
        usage = data.get("usageMetadata", {})
        return text, {"prompt_tokens": usage.get("promptTokenCount", 0), "output_tokens": usage.get("candidatesTokenCount", 0)}

    def ask(self, stage: str, system: str, prompt: str, match: str | None = None) -> dict:
        """Return the model's JSON object for this stage, or raise LLMUnavailable.

        ``match`` is the part of the prompt that identifies the situation (the
        evidence); cassettes are matched on it so shared boilerplate does not count.
        """
        self.calls += 1
        canon = canonical(match or prompt)
        t0 = time.time()
        rec = {"stage": stage, "model": self.model, "mode": self.mode, "from_cassette": self.mode == "replay",
               "request": {"system": system, "prompt": prompt}, "attempts": 0}
        try:
            if self.mode == "off":
                raise LLMUnavailable("model disabled (NS_LLM_MODE=off)")
            if self.mode == "replay":
                text, meta = self._replay(stage, canon)
            else:
                text, meta, last = None, {}, "no attempt made"
                for i in range(len(BACKOFF_S) + 1):
                    rec["attempts"] = i + 1
                    try:
                        text, meta = self._live(system, prompt)
                        _parse(text)
                        break
                    except LLMUnavailable as e:  # output was not usable JSON: keep it for the trace, try again
                        if "no GEMINI_API_KEY" in str(e):
                            raise
                        rec.setdefault("bad_outputs", []).append((text or "")[:2000])
                        text, last = None, "model output was not valid JSON"
                    except urllib.error.HTTPError as e:
                        last = f"HTTP {e.code}"
                        if e.code not in (429, 500, 502, 503, 504):
                            raise LLMUnavailable(f"model API refused the request: HTTP {e.code}")
                    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                        last = type(e).__name__
                    except ValueError as e:
                        last = str(e)[:120]
                    if i < len(BACKOFF_S):
                        time.sleep(BACKOFF_S[i] if self.fault != "429" else 0.5)
                if text is None:
                    raise LLMUnavailable(f"model unavailable after {rec['attempts']} attempts with backoff (last: {last})")
            obj = _parse(text)
            if self.mode == "record":
                self._record(stage, canon, text)
            rec.update(meta, response=text, ms=round((time.time() - t0) * 1000))
            self.report(rec)
            return obj
        except LLMUnavailable as e:
            rec.update(error=str(e), ms=round((time.time() - t0) * 1000))
            self.report(rec)
            raise


def _parse(text: str) -> dict:
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\n?|\n?```$", "", t).strip()
    try:
        obj = json.loads(t)
    except ValueError:
        m = re.search(r"\{.*\}", t, re.S)
        if not m:
            raise LLMUnavailable("model output was not JSON")
        try:
            obj = json.loads(m.group(0))
        except ValueError:
            raise LLMUnavailable("model output was not valid JSON")
    if not isinstance(obj, dict):
        raise LLMUnavailable("model output was not a JSON object")
    return obj
