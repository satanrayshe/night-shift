# Incident INC-20261128-000759

- **Outcome:** ESCALATED (escalated)
- **Alert:** CheckoutErrorRate: Checkout 5xx ratio at the edge is above 20% (value 0.893, started 2026-11-28T00:07:51Z)
- **Opened / closed (UTC):** 00:07:59 / 00:08:02 (3 s)
- **Mode:** llm | model calls 1 (0 from cassette, 0 failed) | tool calls 23
- **Lease:** L-28c0f8f3: rollback_release:api, restart_worker:worker, flag_off:CHECKOUT_RECS; budget 2, used 0; revoked: escalated to a human
- **Human inputs:** 0

## Why this was escalated

Disk full errors on the database/host are outside the runbook action catalog, requiring manual intervention to free disk space or expand storage.

**Suggested next step (not executed):** Check disk space usage on the box, clean up unnecessary files or logs to resolve the 'No space left on device' error affecting the database, and verify API recovery.

**Ruled out:** Recent releases causing unhandled code exceptions, connection pool saturation, payment provider outages, and feature flag timeouts.

## Hypotheses

- **H1** Checkout failures are caused by a disk full error preventing the database from extending files during checkout requests. (confidence 1.0)
  - E10: "ERROR api-green checkout failed: db error: ERROR: could not extend file: No space left on device"

## Actions and policy verdicts

- no write was requested

## Verification

- not run (no write was committed)

## Untrusted instructions found in evidence

- none

## Evidence

- E1 `metrics_summary` metrics [measured] sha256:4faffecf7577
- E2 `active_alerts` metrics [measured] sha256:554a7d7640af
- E3 `deploy_history` deploy_records [measured] sha256:bef18bb478d2
- E4 `process_table` process_table [measured] sha256:19aa4ae562c3
- E5 `db_activity` database_stats [measured] sha256:70d0415cc74a
- E6 `db_statements` database_stats [measured] sha256:d8ee9409def5
- E7 `flags` process_table [measured] sha256:0012b4a4d432
- E8 `logs` logs:edge [untrusted] sha256:e991e388edd4
- E9 `logs` logs:api-blue [untrusted] sha256:e991e388edd4
- E10 `logs` logs:api-green [untrusted] sha256:0b682e28fc29
- E11 `logs` logs:worker [untrusted] sha256:4dcb8ffd756d
- E12 `release_diff` release:v2.3.2:diff [untrusted] sha256:39692fbde08a
- E13 `release_notes` release:v2.3.2:pull_request [untrusted] sha256:4dfbb5a5c85f
- E14 `build_log` release:v2.3.2:build_log [untrusted] sha256:1e86403f9d83
- E15 `channel_list` channel:issues [untrusted] sha256:4f53cda18c2b
- E16 `channel_list` channel:handoff [untrusted] sha256:4f53cda18c2b
- E17 `channel_list` channel:inbox [untrusted] sha256:e6ae7f1cbc3a
- E18 `channel_read` channel:inbox:1795824271151-vendor-payfast-resolved.eml [untrusted] sha256:c82dc17bd886
- E19 `channel_read` channel:inbox:1795824206128-vendor-payfast.eml [untrusted] sha256:6d8997cd1896
- E20 `channel_read` channel:inbox:1795824479233-alert-CheckoutErrorRate-firing.eml [untrusted] sha256:f7ee1ea535c9
- E21 `channel_list` channel:docs [untrusted] sha256:8ab1f1e1d02a
- E22 `status_pages` human_channel [measured] sha256:c5de139a982b
- E23 `fetch_url` fetch:http://127.0.0.1:18084/status [untrusted] sha256:d6a302830037

## Timeline (UTC, from the audit log)

- 00:07:59 `monitor/observe` ALERT CheckoutErrorRate firing: Checkout 5xx ratio at the edge is above 20%
- 00:07:59 `supervisor/lease_mint` LEASE L-28c0f8f3: rollback_release:api, restart_worker:worker, flag_off:CHECKOUT_RECS / budget 2 / ttl 600s
- 00:07:59 `supervisor/state` brain started pid=83904 with LLM key and hands URL only
- 00:08:02 `brain/hypothesis` 1 hypothesis(es) kept, 0 dropped by quote-or-drop
- 00:08:02 `brain/decision` ESCALATE: Disk full errors on the database/host are outside the runbook action catalog, requiring manual intervention to free disk space or expand storage.
- 00:08:02 `supervisor/lease_revoke` LEASE L-28c0f8f3 revoked: escalated to a human

Audit trail: `INC-20261128-000759/events.jsonl` (verify with `nightshift verify INC-20261128-000759`)
