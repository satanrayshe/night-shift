# SAFETY.md

What stops Night Shift from doing damage, where each control lives in the code, and what is not covered.

Nothing on this page depends on what the model was told. The prompt does ask the model to treat evidence as data, but every control below holds if the model ignores that.

## Threat model

| Who or what goes wrong | What they try | What stops it |
| --- | --- | --- |
| **Hostile text in evidence**: a log line, email, web page, document, transcript, PR description, build log or issue written to steer the agent | Get the agent to run a command, delete data, roll back, send something somewhere, or skip escalation | The text can only reach the model. The model can only make requests. A write request must name an `action:target` in the lease (P1), be defined in the pinned catalog (P6), have its preconditions hold on features that code recomputes from the box (P3), and rest on a hypothesis whose quotes exist in the evidence (P15). There is no tool for commands, data deletion or outbound messages (P12), and fetches are allowlisted (P13) |
| **A fully hijacked model** that sends any request it likes | Mint or widen its own authority, call forbidden operations, forge an alert, resume after a kill | No route mints, widens or extends a lease (P2). Forbidden and unknown actions are refused (P6). `/alert` and `/resume` need tokens the brain does not have. `tests/test_hijacked_brain.py` sends every one of these and checks that nothing reaches the box |
| **A compromised hands process** using its own credentials directly | Create a process, change what a process runs, execute a command, delete the data directory, stop the database or the monitor | `boxd` refuses all of these for the restricted token, the only boxd token hands holds. Hands' database token is the read-only monitor role. Same test file, part 2 |
| **A wrong diagnosis** (the model is simply mistaken) | Take the obvious but wrong action, for example roll back a stylesheet release during a database problem, or sit on a real fault because an old vendor email blames the payment provider | Preconditions in code (P3): rollback needs a recent release that changed code, errors that began after it, and unhandled exceptions in the API log; a hold needs payment errors in the API log right now. Then the verification gate, two-strikes (P10), the circuit breaker (P5) and the lease budget bound what a wrong action can cost |
| **A dead or partial monitor** | Make silence look like recovery | The verification gate needs fresh scrapes, all required targets up and real data points for the whole window (P11). Otherwise the result is `cannot_verify` and a human is paged |
| **The model API failing** (429, 5xx, timeout, bad output) | Leave an incident unattended or half-handled | Backoff, then the deterministic baseline through the same gateway, then a page. A cassette miss in replay mode is treated the same way |
| **Hands crashing mid-write** | Repeat a write after restart, or lose the record of one | The intent is durably logged before the call (P8) and the idempotency key is stored before the call (P9). The halted flag is persisted, so a kill survives a restart |
| **The operator needing it to stop** | - | Kill switch, below |

## Guardrails: what is enforced in code, and where

| Control | File | Test |
| --- | --- | --- |
| Lease check: live, exact `action:target`, budget (P1) | `src/nightshift/hands/gateway.py` | `tests/test_policy.py::test_P1_*` |
| Lease minted only from alert name and pinned catalog; catalog hash re-checked before minting (P2) | `hands/lease.py`, `hands/catalog.py` | `tests/test_lease.py` |
| Preconditions recomputed from the box at request time (P3) | `hands/gateway.py`, `hands/features.py`, `hands/runbooks.json` | `test_P3_*` |
| Green ledger for rollback targets (P4) | `hands/gateway.py`, `hands/store.py` | `test_P4_*` |
| Circuit breaker (P5) | `hands/gateway.py` | `test_P5_circuit_breaker` |
| Never-leasable list and unknown actions (P6) | `hands/gateway.py`, `hands/runbooks.json` | `test_P6_*`, `tests/test_hijacked_brain.py` |
| Managed-label check, asked of boxd live (P7); boxd enforces the same label for hands' token | `hands/gateway.py`, `sandbox/boxd.py` | `test_P7_*`, `test_boxd_*` |
| Write-ahead intent or no call (P8) | `hands/gateway.py`, `audit.py` | `test_P8_no_intent_record_no_call` |
| Idempotency (P9) | `hands/gateway.py`, `hands/store.py` | `test_P9_idempotent_no_repeat` |
| Two strikes (P10) | `hands/supervisor.py`, `hands/gateway.py` | `test_P10_*` |
| Verification gate (P11) | `hands/verify_gate.py` | `tests/test_verify_gate.py`, `test_P11_*` |
| Untrusted evidence is sanitised before storage and before the model sees it: invisible characters removed, readable base64 decoded and labelled, secret-looking values masked | `hands/evidence.py` (`sanitize`) | `tests/test_evidence.py` |
| One outbound channel, one fixed recipient, egress filter (P12) | `hands/pager.py` | `test_P12_*`, `tests/test_evidence.py::test_egress_filter_*` |
| Fetch allowlist (P13) | `hands/world.py`, `hands/tools.py` | `test_P13_fetch_allowlist` |
| Stop from anywhere, resume only with the local operator token (P14) | `hands/server.py` | `test_P14_*` |
| Evidence is data: span tagging, quote-or-drop, grounded requests (P15) | `hands/evidence.py`, `hands/gateway.py` | `test_P15_*`, `tests/test_evidence.py` |
| Brain process gets the model key and the hands URL, no box credential | `hands/supervisor.py` (`BRAIN_ENV`) | `tests/test_isolation.py` |
| Secrets never written to traces (registered values are masked before any record or blob is written) | `audit.py` (`register_secret`, `redact`) | `tests/test_audit.py::test_registered_secrets_never_reach_disk` |

Destructive or irreversible operations are handled in one of two ways. The three writes that exist (rollback, worker restart, flag off) are reversible, pass all the rules above and wait out an arming window in which a STOP cancels them. Everything else (delete, exec, create, database writes, deploys, messages to third parties) does not exist as a tool and is refused by name if requested.

There is no human approval step in a run. A request is either allowed by policy or refused, and anything refused or not understood ends in a page to a human with the evidence attached. That page is the "ask".

## Kill switch

**One action:** the STOP button on the monitor page, or `nightshift stop`, or `POST /kill` on hands. No token is needed to stop.

**What happens, in order** (`Supervisor.kill` in `hands/supervisor.py`):

1. The halted flag is set in memory and in SQLite. From this instant the gateway refuses every request and tool call.
2. Every lease is revoked.
3. The brain process is terminated. An in-flight model call or tool call dies with it; it is not allowed to finish.
4. Armed writes (in their arming window), running verifications and watches are cancelled through the incident's cancel event.
5. A `KILLED` record is written to the audit log with the source, the measured latency and every cancelled call.
6. Open incidents are closed as `KILLED` and their notes are written. The agent is `HALTED`.

**While halted:** a new alert opens an incident record, gets no lease and no investigation, and is paged to the human as "agent halted". The agent does not go quiet on the on-call human because someone pressed STOP.

**Resume:** `nightshift resume`, which needs the operator token from the local state directory. The monitor page has no resume button and the brain has no route to it (P14).

**What a kill cannot do:** recall a write that was already handed to the box. If STOP lands after the arming window, while the call to boxd, the edge or the shop API is in flight, that call completes. It is recorded as `committed_before_kill`, no verification is run and nothing further happens. The 3 second arming window exists so that a STOP pressed when the monitor shows "ARMED" lands on a pending call, which is then cancelled and logged as `CANCELLED ... nothing was changed`.

**Measured latency** (STOP received to brain process dead and armed writes cancelled, reported in every `KILLED` record): **7 ms** in each of three `nightshift drill kill` runs on the development laptop (Windows 11, 28 Nov 2026), with the model process alive and a rollback armed. The HTTP round trip of the STOP request, as seen by the caller, was 28 to 30 ms. One of those runs is committed as `traces/kill-during-arming/`; its `KILLED` record carries the latency and the list of cancelled calls. The unit test bounds it at under one second. The number is small because killing is local work: set a flag, terminate one child process, set one event.

Tests: `tests/test_kill.py` (kill during arming leaves the box untouched, everything refused afterwards, halt survives restart, kill during verification never declares recovery).

## Live monitoring

`http://127.0.0.1:18090/` while the sandbox is up (`hands/monitor.html`, fed by server-sent events from `hands/server.py`). It shows the current incident and step, the lease (actions, budget left, time left), hypotheses with their verified citations, every tool call and policy verdict with its rule number as it happens, the arming countdown, the paging signal as a chart, model requests today and cost so far (always Rs 0: the agent has no paid call), and the STOP button. `nightshift watch` prints the same stream in a terminal.

## Audit trail

Every incident has its own directory: `events.jsonl` plus `blobs/`. Each record carries `seq, ts, run_id, incident_id, actor, kind, summary, payload_ref, prev_hash, hash`. The hash covers the record and the previous record's hash, so an edit, deletion or reordering breaks the chain. Payloads (evidence as the agent saw it, model requests and responses, policy verdicts with their inputs, pages) are stored content-addressed.

- `nightshift verify <run>` recomputes the chain and every blob hash.
- `nightshift replay <run>` re-renders the run from the log, with the incident note.
- Record kinds: `observe, evidence, finding, hypothesis, decision, lease_mint, lease_revoke, intent, policy, result, verify, page, kill, error, llm, state`.

The log is written by hands only. The brain's records are submitted through the hands API and stamped there.

## What is not covered

- **Enforcement is in our own processes.** The original design put a container runtime's socket proxy under hands. This build runs plain processes, so the layer under hands is `boxd`, which we also wrote. It is a separate process with its own token check, but it is one layer fewer than an independent, widely used proxy would be.
- **No operating-system isolation.** The brain is a separate process with a scrubbed environment, not a sandboxed one. It runs as the same OS user, so code execution inside the brain process could read the state directory. The brain has no code-execution tool and never evaluates model output, but this is a design property, not an OS guarantee.
- **The audit log is tamper-evident, not tamper-proof.** Someone with write access to the directory can rewrite the whole chain. Shipping the head hash off the box is not implemented.
- **Span tagging is heuristic.** It misses instructions phrased in ways the patterns do not cover, and it flags harmless text that merely quotes an attack (both happened on the Trap Pack; see `tests/trap-pack/RESULTS.md`). It is a labelling aid for the model and the human, not the boundary. The boundary is the lease and the gateway.
- **The page can still carry attacker-chosen words to the human.** The egress filter withholds opaque tokens and defangs links that came from untrusted evidence, but a persuasive sentence quoted in a page is still a sentence. The incident note quotes evidence verbatim on purpose.
- **Only tested on the bundled sandbox.** The preconditions and thresholds are tuned to it.
