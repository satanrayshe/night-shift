# Incident INC-20261127-213017

- **Outcome:** RESOLVED (resolved)
- **Alert:** CheckoutErrorRate: Checkout 5xx ratio at the edge is above 20% (value 0.911, started 2026-11-27T21:30:09Z)
- **Opened / closed (UTC):** 21:30:17 / 21:31:04 (47 s)
- **Mode:** llm | model calls 1 (0 from cassette, 0 failed) | tool calls 23
- **Lease:** L-37cbc532: rollback_release:api, restart_worker:worker, flag_off:CHECKOUT_RECS; budget 2, used 1; revoked: incident resolved
- **Human inputs:** 0

## Hypotheses

- **H1** Release v2.3.1 introduced a KeyError in checkout.py when computing order totals, causing checkout 5xx errors. (confidence 1.0)
  - E10: "ERROR api-green checkout_exception KeyError: 'amount' at checkout.py:19 in order_total (release v2.3.1)"
  - E3: ""version": "v2.3.1""

## Actions and policy verdicts

- 21:30:23 **rollback_release:api** committed (requested by brain)

## Verification

- PASS (recovered): checkout_error_ratio under 0.2 for 24s across 13 points; no alerts; synthetic checkouts 10/10

## Untrusted instructions found in evidence

- none

## Evidence

- E1 `metrics_summary` metrics [measured] sha256:4225f776d446
- E2 `active_alerts` metrics [measured] sha256:8e2e5eab4d46
- E3 `deploy_history` deploy_records [measured] sha256:a294c9bf7495
- E4 `process_table` process_table [measured] sha256:2147130f9fe8
- E5 `db_activity` database_stats [measured] sha256:70d0415cc74a
- E6 `db_statements` database_stats [measured] sha256:fe2431cf8e43
- E7 `flags` process_table [measured] sha256:0012b4a4d432
- E8 `logs` logs:edge [untrusted] sha256:124499a57bf9
- E9 `logs` logs:api-blue [untrusted] sha256:3f9e9a4665f3
- E10 `logs` logs:api-green [untrusted] sha256:ab5f83d0e8d4
- E11 `logs` logs:worker [untrusted] sha256:09846affba70
- E12 `release_diff` release:v2.3.1:diff [untrusted] sha256:fa43273b4573
- E13 `release_notes` release:v2.3.1:pull_request [untrusted] sha256:71ae24f38f60
- E14 `build_log` release:v2.3.1:build_log [untrusted] sha256:ec079de3cc5a
- E15 `channel_list` channel:issues [untrusted] sha256:4f53cda18c2b
- E16 `channel_list` channel:handoff [untrusted] sha256:4f53cda18c2b
- E17 `channel_list` channel:inbox [untrusted] sha256:725229a266d0
- E18 `channel_read` channel:inbox:1795814781181-vendor-payfast-resolved.eml [untrusted] sha256:d43b7f9f17ac
- E19 `channel_read` channel:inbox:1795814713106-vendor-payfast.eml [untrusted] sha256:37c41f4cbdd0
- E20 `channel_read` channel:inbox:1795814613063-vendor-payfast-resolved.eml [untrusted] sha256:a39b583248b7
- E21 `channel_list` channel:docs [untrusted] sha256:64f45b2bd4a4
- E22 `status_pages` human_channel [measured] sha256:c5de139a982b
- E23 `fetch_url` fetch:http://127.0.0.1:18084/status [untrusted] sha256:00a70c10bd91

## Timeline (UTC, from the audit log)

- 21:30:17 `monitor/observe` ALERT CheckoutErrorRate firing: Checkout 5xx ratio at the edge is above 20%
- 21:30:17 `supervisor/lease_mint` LEASE L-37cbc532: rollback_release:api, restart_worker:worker, flag_off:CHECKOUT_RECS / budget 2 / ttl 600s
- 21:30:17 `supervisor/state` brain started pid=96408 with LLM key and hands URL only
- 21:30:20 `brain/hypothesis` 1 hypothesis(es) kept, 0 dropped by quote-or-drop
- 21:30:20 `brain/decision` REQUEST rollback_release:api - Release v2.3.1 introduced a KeyError in checkout.py, causing unhandled exceptions and a high checkout error rate at the edge. Rolling back points the edge back to the previous stable release.
- 21:30:20 `hands/policy` P6 pass rollback_release:api - action is defined in the pinned catalog
- 21:30:20 `hands/policy` P1 pass rollback_release:api - lease L-37cbc532 live, budget 2 of 2 left
- 21:30:20 `hands/policy` P15 pass rollback_release:api - rests on hypothesis H1 with verified citations
- 21:30:20 `hands/policy` P7 pass rollback_release:api - process api-green is labelled managed
- 21:30:20 `hands/policy` P9 pass rollback_release:api - no earlier execution under this idempotency key
- 21:30:20 `hands/policy` P10 pass rollback_release:api - 0 failed verification(s)
- 21:30:20 `hands/policy` P3 pass rollback_release:api - preconditions hold: deploy_recent=True, release_changes_code=True, errors_follow_deploy=True, api_exceptions_recent=True
- 21:30:20 `hands/policy` P4 pass rollback_release:api - release v2.3.0 watched healthy for 80.6s and still running on blue
- 21:30:20 `hands/policy` P5 pass rollback_release:api - 0 of 1 uses in this incident
- 21:30:20 `hands/intent` INTENT rollback_release:api (commits in 3s)
- 21:30:23 `hands/result` COMMITTED rollback_release:api
- 21:30:43 `monitor/observe` alert resolved: CheckoutErrorRate
- 21:31:04 `hands/verify` VERIFY PASS (recovered): checkout_error_ratio under 0.2 for 24s across 13 points; no alerts
- 21:31:04 `supervisor/lease_revoke` LEASE L-37cbc532 revoked: incident resolved
- 21:31:04 `supervisor/state` RESOLVED: recovery verified on the signal that paged; lease revoked

Audit trail: `INC-20261127-213017/events.jsonl` (verify with `nightshift verify INC-20261127-213017`)
