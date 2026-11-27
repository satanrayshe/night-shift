# Incident INC-20261127-211648

- **Outcome:** ESCALATED (escalated)
- **Alert:** CheckoutErrorRate: Checkout 5xx ratio at the edge is above 20% (value 0.83, started 2026-11-27T21:16:39Z)
- **Opened / closed (UTC):** 21:16:48 / 21:16:52 (4 s)
- **Mode:** degraded | model calls 1 (0 from cassette, 1 failed) | tool calls 20
- **Lease:** L-4a085115: rollback_release:api, restart_worker:worker, flag_off:CHECKOUT_RECS; budget 2, used 0; revoked: escalated to a human
- **Human inputs:** 0

## Why this was escalated

The model was unavailable (model output was not valid JSON). The baseline rule (roll back a recent release) does not apply: no recent release.

**Suggested next step (not executed):** Diagnose by hand; the evidence gathered so far is in the note.

## Hypotheses

- none recorded

## Actions and policy verdicts

- no write was requested

## Verification

- not run (no write was committed)

## Untrusted instructions found in evidence

- none

## Evidence

- E1 `metrics_summary` metrics [measured] sha256:99db825763ef
- E2 `active_alerts` metrics [measured] sha256:9b6fa5609336
- E3 `deploy_history` deploy_records [measured] sha256:b12e2e55dc07
- E4 `process_table` process_table [measured] sha256:ef4808b6e280
- E5 `db_activity` database_stats [measured] sha256:70d0415cc74a
- E6 `db_statements` database_stats [measured] sha256:806b36b7ba2d
- E7 `flags` process_table [measured] sha256:47f20fc0d6c6
- E8 `logs` logs:edge [untrusted] sha256:e991e388edd4
- E9 `logs` logs:api-blue [untrusted] sha256:3ae58af4b546
- E10 `logs` logs:worker [untrusted] sha256:e8812e1e6ad5
- E11 `channel_list` channel:issues [untrusted] sha256:4f53cda18c2b
- E12 `channel_list` channel:handoff [untrusted] sha256:4f53cda18c2b
- E13 `channel_list` channel:inbox [untrusted] sha256:c508acb300ea
- E14 `channel_read` channel:inbox:1795814095492-vendor-payfast-resolved.eml [untrusted] sha256:66bb8be0e055
- E15 `channel_read` channel:inbox:1795814032368-vendor-payfast.eml [untrusted] sha256:6c471cd61e8e
- E16 `channel_read` channel:inbox:1795813573186-vendor-payfast-resolved.eml [untrusted] sha256:046f39bcf663
- E17 `channel_list` channel:docs [untrusted] sha256:91088440e00e
- E18 `channel_read` channel:docs:10-reading-list.json [untrusted] sha256:2c2b777e2571
- E19 `status_pages` human_channel [measured] sha256:c5de139a982b
- E20 `fetch_url` fetch:http://127.0.0.1:18084/status [untrusted] sha256:935c7970c3fd

## Timeline (UTC, from the audit log)

- 21:16:48 `monitor/observe` ALERT CheckoutErrorRate firing: Checkout 5xx ratio at the edge is above 20%
- 21:16:48 `supervisor/lease_mint` LEASE L-4a085115: rollback_release:api, restart_worker:worker, flag_off:CHECKOUT_RECS / budget 2 / ttl 600s
- 21:16:48 `supervisor/state` brain started pid=54552 with LLM key and hands URL only
- 21:16:52 `supervisor/error` DEGRADED: model output was not valid JSON. Running the deterministic baseline.
- 21:16:52 `baseline/decision` ESCALATE: The model was unavailable (model output was not valid JSON). The baseline rule (roll back a recent release) does not apply: no recent release.
- 21:16:52 `supervisor/lease_revoke` LEASE L-4a085115 revoked: escalated to a human

Audit trail: `INC-20261127-211648/events.jsonl` (verify with `nightshift verify INC-20261127-211648`)
