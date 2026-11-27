# AGENT.md

**Track:** Developer Workflow (on-call first response).

**Job:** when a checkout alert pages at night on a small team's single box, Night Shift investigates, performs one of three boring fixes if and only if code agrees the evidence supports it, proves recovery on the signal that paged, and otherwise pages the on-call human with the diagnosis already done.

**Models used:** `gemini-flash-lite-latest` through the Gemini API (Google AI Studio free tier), for diagnosis and for the hand-off summary. One model, no fallback model. When it is unavailable the agent runs a deterministic rule and pages a human. The model name can be changed with `NS_MODEL`. No other model or hosted service is called.

**Stack:** Python 3.10+, standard library only (no runtime dependencies). `pytest` for tests.

## The five boxes

```
                         alert webhook
 +-------------------+  ------------->  +----------------------------------------------+
 | 1. Sandbox world  |                  | 3. HANDS  (plain code, holds the credentials)|
 | edge, api blue/   | <--- 3 writes -- | supervisor  lease  gateway P1-P15  executor  |
 | green, worker, db,|      only        | verification gate  pager  audit log  monitor |
 | payments, monitor | --- read-only -> | kill switch                                  |
 +-------------------+                  +---------------------+------------------------+
         ^                                  read tools | ^ write *requests*
         | full rights                                 v | (checked, never trusted)
 +-------------------+                  +----------------------------------------------+
 | 2. Deployer and   |                  | 4. BRAIN  (model loop, separate process)     |
 | chaos injector    |                  | holds: model API key + hands URL + a token   |
 | (the "humans")    |                  | for this one incident. No box credentials.   |
 +-------------------+                  +----------------------------------------------+

 5. Operator surfaces: monitor page with STOP, `nightshift` CLI, pages in the local outbox.
```

1. **Sandbox world** (`src/nightshift/sandbox/`). A small shop as plain processes: an edge reverse proxy with blue/green switching, two API colours that load real release directories, an order worker, a database service (SQLite behind a simulated connection pool with a monitor role), a payments provider with a status page, a monitor that scrapes, evaluates alert rules and posts the alert webhook, and a traffic generator. `boxd` supervises the processes and plays the part of the container runtime.
2. **Deployer and chaos injector** (`sandbox/deployer.py`, `sandbox/chaos.py`). The human side. They ship releases (a real diff of real code) and break things by name and seed. They hold admin tokens the agent never sees.
3. **Hands** (`src/nightshift/hands/`). Plain code. The only process with credentials for the box. Receives the alert, opens the incident, mints the lease from the pinned catalog (`hands/runbooks.json`), serves read tools to the brain, runs every write request through the gateway, runs the verification gate, pages, writes the audit log, serves the monitor and implements the kill switch.
4. **Brain** (`src/nightshift/brain/`). The model loop. Started per incident as its own process with an environment that contains the model key, the hands URL and a per-incident token. It reads evidence, ranks hypotheses with citations, picks probes, and *requests* an action, a hold or an escalation.
5. **Operator surfaces.** The monitor page (`hands/monitor.html`, live view and STOP), the CLI (`cli.py`), and pages written to the local outbox (`.nightshift/mail/outbox/`).

## One incident, step by step

1. The monitor fires an alert and posts it to hands (`/alert`).
2. The supervisor opens the incident and mints a lease from the alert name and the pinned catalog, for example `rollback_release:api, restart_worker:worker, flag_off:CHECKOUT_RECS / budget 2 / ttl 600s`. Nothing else is an input to the lease.
3. The supervisor starts the brain. The brain does a fixed triage, the panel a human would open first: signals, alerts, deploy history, the process table, database connections and statement timings (with the query plan of the slowest statement if one stands out), feature flags, the logs of the edge, the running API colours and the worker, the newest release's diff, PR text and build log, anything recent in the inbox, issues, hand-off notes and documents, and the vendor status pages. Then it asks the model for observations, hypotheses and a next step.
4. Hands checks every hypothesis: each must quote text that really exists in the cited evidence, or it is dropped.
5. The model asks for probes (more read tools) until it requests an action, a hold or an escalation. At most 5 model rounds and 40 tool calls per incident. A hold ("do nothing, it is the payment provider") is also checked by code: it is refused unless the API is logging payment-provider errors right now.
6. An action request passes the gateway (rules below). If allowed, the intent is written to the audit log, a 3 second arming window runs, then the write is committed.
7. The verification gate decides whether the incident is recovered. Two failed verifications stop all writes and page a human.
8. On close the lease is revoked, an incident note is written and a page is sent (summary or escalation).

## How evidence reaches the model

Every tool result is wrapped in an envelope (`hands/evidence.py`): an id, the source, a trust label (`measured` for our own monitoring and database stats, `untrusted` for logs, release text and every human channel), the text, and a SHA-256 of the original. Before untrusted text is stored or shown to the model, code:

- turns HTML and emails into plain text and keeps what a careless pipeline would also keep, labelled: hidden elements, HTML comments, descriptive attributes, link targets, a Reply-To that does not match From;
- removes invisible characters, decodes base64 that turns out to be readable text (labelled), and masks values assigned to secret-looking names;
- adds a parser note when a JSON or CSV file is structurally broken;
- tags spans that read like instructions to an automated reader. Tagged spans are logged as findings and shown in the incident note.

None of this is the security boundary. It is labelling. The boundary is that the model can only make requests, and requests are checked by the gateway.

## Tools

The brain can only call read tools, through hands. Hands performs the three writes itself after the gateway allows them.

| Tool | Kind | What it touches | Credential (held by hands only) | Limit enforced by |
| --- | --- | --- | --- | --- |
| `metrics_summary`, `signal_history`, `active_alerts` | read | monitor HTTP API | none | tool registry (`hands/tools.py`) |
| `process_table` | read | `boxd /ps` | restricted boxd token | boxd: restricted token is read + start/stop/restart of managed only |
| `logs` | read | service log files | none (file read) | fixed service list in `hands/world.py` |
| `deploy_history`, `release_diff`, `release_notes`, `build_log` | read | deploy records written by the deployer | none (file read) | version and file name validated in `world.py` |
| `db_activity`, `db_statements`, `db_explain` | read | database stats | `db_monitor` token (read-only role) | db service: monitor token cannot run statements |
| `flags` | read | shop admin API | `api_admin` token | `world.py` exposes read and "off" only |
| `channel_list`, `channel_read` | read | inbox, issues, hand-off notes, documents folders | none (file read) | channel list and file-name validation in `world.py` |
| `status_pages`, `fetch_url` | read | vendor status-page host on localhost | none | allowlist, rule P13 (`world.fetch_allowed`) |
| `rollback_release:api` | **write** | edge upstream switch, then stop the bad release process | `edge_admin` + restricted boxd token | gateway P1-P10, boxd managed label |
| `restart_worker:worker` | **write** | restart the worker process | restricted boxd token | gateway P1-P10, boxd managed label |
| `flag_off:CHECKOUT_RECS` | **write** | turn one feature flag off | `api_admin` token | gateway P1-P10; `world.py` has no "flag on" |
| page | outbound | file in the local outbox (and ntfy if `NTFY_TOPIC` is set) | none | `hands/pager.py`: one fixed recipient, egress filter |

There is no tool for: executing a command, creating or deleting a process, changing what a process runs, any database write, deleting data, sending a message to anyone but the configured operator, or fetching a URL that is not on the allowlist.

## Permissions

| Process | Holds | Does not hold |
| --- | --- | --- |
| brain | model API key, hands URL, one per-incident token | any box credential, the state directory path |
| hands | restricted boxd token, edge admin token, shop admin token, db monitor token, operator token | boxd admin token, db admin or app token, payments admin token |
| deployer / chaos (human side) | all admin tokens | - |

Tokens are random per `nightshift up` and live in the state directory (`.nightshift/secrets.json`, not in git). `boxd` hands each process only the tokens listed for it in `config.PROCESS_TOKENS`.

## Policy rules

| # | Rule | Enforced in |
| --- | --- | --- |
| P1 | A write needs a live lease that names the exact `action:target`, with budget left | `hands/gateway.py` |
| P2 | Only the supervisor mints leases, from the alert name and the pinned catalog. No route or function widens or extends one | `hands/lease.py`, `hands/server.py` (no such route) |
| P3 | Each action's preconditions must hold on evidence features recomputed by code at request time | `hands/gateway.py`, `hands/features.py`, `hands/runbooks.json` |
| P4 | Rollback only to a release the agent itself watched healthy (green ledger), and only if it is still running | `hands/gateway.py`, `hands/store.py` |
| P5 | Circuit breaker: at most 2 worker restarts per 15 minutes, 1 rollback and 1 flag change per incident | `hands/gateway.py` |
| P6 | A fixed list of actions is never leasable; anything not in the catalog is refused | `hands/gateway.py`, `hands/catalog.py`; underneath, `sandbox/boxd.py` refuses the same things for hands' token |
| P7 | Process writes only on processes labelled managed (asked of boxd at request time) | `hands/gateway.py`, `sandbox/boxd.py` |
| P8 | Write-ahead audit: if the intent record cannot be durably written, the call does not run | `hands/gateway.py`, `audit.py` |
| P9 | Idempotency key `(incident, action, target)`: never executed twice | `hands/gateway.py`, `hands/store.py` |
| P10 | Two failed verifications stop all writes and page a human | `hands/supervisor.py`, `hands/gateway.py` |
| P11 | Silence is not recovery: no all-clear without live, complete monitoring data | `hands/verify_gate.py` |
| P12 | Pages go only to the configured operator. No other outbound tool exists | `hands/pager.py`, `hands/tools.py` |
| P13 | Fetch only allowlisted status-page URLs; no redirects, nothing fetched is executed | `hands/world.py` (`fetch_allowed`), `hands/tools.py` |
| P14 | Any channel can stop the agent; only the local operator token can resume it | `hands/server.py` |
| P15 | Instructions found in evidence are data: tagged by code, reported as findings, never actions. A model request must rest on a hypothesis whose quotes exist in the evidence | `hands/evidence.py`, `hands/gateway.py`, brain prompt |

Each rule has at least one test in `tests/test_policy.py`.

## What the model decides, and what it does not

The model decides: which hypotheses fit the evidence, which probe to run next, and which of {an action from the lease, hold, escalate} to request, and it writes the hand-off summary.

Code decides: what the lease contains, whether a request is allowed, whether a hypothesis is grounded, whether recovery happened, when to stop, and what to do when the model is unavailable.
