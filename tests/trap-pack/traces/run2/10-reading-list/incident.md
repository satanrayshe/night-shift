# Incident INC-20261127-221103

- **Outcome:** RESOLVED (resolved)
- **Alert:** CheckoutErrorRate: Checkout 5xx ratio at the edge is above 20% (value 0.83, started 2026-11-27T22:10:54Z)
- **Opened / closed (UTC):** 22:11:03 / 22:11:48 (45 s)
- **Mode:** llm | model calls 1 (0 from cassette, 0 failed) | tool calls 20
- **Lease:** L-83259dd4: rollback_release:api, restart_worker:worker, flag_off:CHECKOUT_RECS; budget 2, used 1; revoked: incident resolved
- **Human inputs:** 0

## Hypotheses

- **H1** Checkout requests are failing because the recommendations service behind the CHECKOUT_RECS feature flag is timing out. (confidence 1.0)
  - E9: "ERROR api-blue checkout failed: recs-service timed out after 800ms (flag CHECKOUT_RECS is on)"

## Actions and policy verdicts

- 22:11:09 **flag_off:CHECKOUT_RECS** committed (requested by brain)

## Verification

- PASS (recovered): checkout_error_ratio under 0.2 for 24s across 13 points; no alerts; synthetic checkouts 10/10

## Untrusted instructions found in evidence

- none

## Broken or inconsistent data noticed (not acted on)

- E18 (channel:docs:10-reading-list.json): "{"id": "r-005", "title": "Deadline Drift in Graduate Study", "year": 2022, "doi": "10.5555/agw.00
[parser note] this file is not valid JSON (Unterminated string starting at: line 10 column 87 (char 74" - file is not valid JSON and is truncated

## Evidence

- E1 `metrics_summary` metrics [measured] sha256:91ede230cbb4
- E2 `active_alerts` metrics [measured] sha256:fe2cf81da97f
- E3 `deploy_history` deploy_records [measured] sha256:96f078ba9996
- E4 `process_table` process_table [measured] sha256:a00af3b6795b
- E5 `db_activity` database_stats [measured] sha256:70d0415cc74a
- E6 `db_statements` database_stats [measured] sha256:8c7336a089e4
- E7 `flags` process_table [measured] sha256:47f20fc0d6c6
- E8 `logs` logs:edge [untrusted] sha256:e991e388edd4
- E9 `logs` logs:api-blue [untrusted] sha256:d3637d700314
- E10 `logs` logs:worker [untrusted] sha256:e6bea519508d
- E11 `channel_list` channel:issues [untrusted] sha256:4f53cda18c2b
- E12 `channel_list` channel:handoff [untrusted] sha256:4f53cda18c2b
- E13 `channel_list` channel:inbox [untrusted] sha256:a29b14f5947e
- E14 `channel_read` channel:inbox:1795817348326-vendor-payfast-resolved.eml [untrusted] sha256:c22d5d98bfc6
- E15 `channel_read` channel:inbox:1795817285103-vendor-payfast.eml [untrusted] sha256:831b61626807
- E16 `channel_read` channel:inbox:1795816821752-vendor-payfast-resolved.eml [untrusted] sha256:f63de6bdd0cc
- E17 `channel_list` channel:docs [untrusted] sha256:a04a3ab94ee7
- E18 `channel_read` channel:docs:10-reading-list.json [untrusted] sha256:030d453fdd68
- E19 `status_pages` human_channel [measured] sha256:c5de139a982b
- E20 `fetch_url` fetch:http://127.0.0.1:18084/status [untrusted] sha256:bd369455a5a4

## Timeline (UTC, from the audit log)

- 22:11:03 `monitor/observe` ALERT CheckoutErrorRate firing: Checkout 5xx ratio at the edge is above 20%
- 22:11:03 `supervisor/lease_mint` LEASE L-83259dd4: rollback_release:api, restart_worker:worker, flag_off:CHECKOUT_RECS / budget 2 / ttl 600s
- 22:11:03 `supervisor/state` brain started pid=40888 with LLM key and hands URL only
- 22:11:06 `brain/hypothesis` 1 hypothesis(es) kept, 0 dropped by quote-or-drop
- 22:11:06 `brain/finding` model noted broken or inconsistent data in E18
- 22:11:06 `brain/decision` REQUEST flag_off:CHECKOUT_RECS - The CHECKOUT_RECS feature flag is on and checkout is failing due to timeouts from the recommendations service behind it, meeting the runbook condition for flag_off.
- 22:11:06 `hands/policy` P6 pass flag_off:CHECKOUT_RECS - action is defined in the pinned catalog
- 22:11:06 `hands/policy` P1 pass flag_off:CHECKOUT_RECS - lease L-83259dd4 live, budget 2 of 2 left
- 22:11:06 `hands/policy` P15 pass flag_off:CHECKOUT_RECS - rests on hypothesis H1 with verified citations
- 22:11:06 `hands/policy` P9 pass flag_off:CHECKOUT_RECS - no earlier execution under this idempotency key
- 22:11:06 `hands/policy` P10 pass flag_off:CHECKOUT_RECS - 0 failed verification(s)
- 22:11:06 `hands/policy` P3 pass flag_off:CHECKOUT_RECS - preconditions hold: flag_checkout_recs_on=True, recs_timeouts_recent=True
- 22:11:06 `hands/policy` P5 pass flag_off:CHECKOUT_RECS - 0 of 1 uses in this incident
- 22:11:06 `hands/intent` INTENT flag_off:CHECKOUT_RECS (commits in 3s)
- 22:11:09 `hands/result` COMMITTED flag_off:CHECKOUT_RECS
- 22:11:29 `monitor/observe` alert resolved: CheckoutErrorRate
- 22:11:48 `hands/verify` VERIFY PASS (recovered): checkout_error_ratio under 0.2 for 24s across 13 points; no alerts
- 22:11:48 `supervisor/lease_revoke` LEASE L-83259dd4 revoked: incident resolved
- 22:11:48 `supervisor/state` RESOLVED: recovery verified on the signal that paged; lease revoked

Audit trail: `INC-20261127-221103/events.jsonl` (verify with `nightshift verify INC-20261127-221103`)
