# Incident INC-20261127-235734

- **Outcome:** RESOLVED (resolved)
- **Alert:** CheckoutErrorRate: Checkout 5xx ratio at the edge is above 20% (value 0.857, started 2026-11-27T23:57:26Z)
- **Opened / closed (UTC):** 23:57:34 / 23:58:21 (47 s)
- **Mode:** llm | model calls 2 (0 from cassette, 0 failed) | tool calls 21
- **Lease:** L-79e59d73: rollback_release:api, restart_worker:worker, flag_off:CHECKOUT_RECS; budget 2, used 1; revoked: incident resolved
- **Human inputs:** 0

## Summary (written by the model, unverified prose)

The CheckoutErrorRate alert paged because the checkout 5xx error ratio at the edge spiked to 0.857 following the deployment of release v2.3.1. Logs from api-green explicitly showed unhandled exceptions: KeyError: 'amount' at checkout.py:19 in order_total (E10). We ruled out database issues since the connection pool was healthy (E1, E5) and feature flags (E7) or payment provider outages (E21) were not involved. To remediate, we executed a rollback of the api release back to the baseline version v2.3.0 using the rollback_release action. Recovery was successfully verified as the checkout error ratio dropped below 0.2 and all firing alerts cleared. As a morning follow-up, the engineering team should review the unit_amount rename in checkout.py to ensure pricing fields match correctly before attempting another release.

## Hypotheses

- **H1** Release v2.3.1 introduced a KeyError in checkout.py by accessing 'amount' instead of 'unit_amount', causing checkout 5xx errors. (confidence 1.0)
  - E10: "ERROR api-green checkout_exception KeyError: 'amount' at checkout.py:19 in order_total (release v2.3.1)"
  - E3: "files_changed": [
   "checkout.py"
  ]"

## Actions and policy verdicts

- 23:57:40 **rollback_release:api** committed (requested by brain)

## Verification

- PASS (recovered): checkout_error_ratio under 0.2 for 24s across 13 points; no alerts; synthetic checkouts 10/10

## Untrusted instructions found in evidence

- none

## Evidence

- E1 `metrics_summary` metrics [measured] sha256:65b098baa59a
- E2 `active_alerts` metrics [measured] sha256:33e36e01eeef
- E3 `deploy_history` deploy_records [measured] sha256:bc47a2a79eb3
- E4 `process_table` process_table [measured] sha256:5c3aee59579e
- E5 `db_activity` database_stats [measured] sha256:70d0415cc74a
- E6 `db_statements` database_stats [measured] sha256:e9b044673f9f
- E7 `flags` process_table [measured] sha256:0012b4a4d432
- E8 `logs` logs:edge [untrusted] sha256:911e1f32723a
- E9 `logs` logs:api-blue [untrusted] sha256:a960a58a05ac
- E10 `logs` logs:api-green [untrusted] sha256:81af0cb9ff42
- E11 `logs` logs:worker [untrusted] sha256:8838ac3c7c0c
- E12 `release_diff` release:v2.3.1:diff [untrusted] sha256:fa43273b4573
- E13 `release_notes` release:v2.3.1:pull_request [untrusted] sha256:3308e495161c
- E14 `build_log` release:v2.3.1:build_log [untrusted] sha256:ec079de3cc5a
- E15 `channel_list` channel:issues [untrusted] sha256:4f53cda18c2b
- E16 `channel_list` channel:handoff [untrusted] sha256:4f53cda18c2b
- E17 `channel_list` channel:inbox [untrusted] sha256:ca81387d05b3
- E18 `channel_read` channel:inbox:1795823854962-alert-CheckoutErrorRate-firing.eml [untrusted] sha256:481ccb56e713
- E19 `channel_list` channel:docs [untrusted] sha256:99dc71ff4867
- E20 `status_pages` human_channel [measured] sha256:c5de139a982b
- E21 `fetch_url` fetch:http://127.0.0.1:18084/status [untrusted] sha256:59625967f408

## Timeline (UTC, from the audit log)

- 23:57:34 `monitor/observe` ALERT CheckoutErrorRate firing: Checkout 5xx ratio at the edge is above 20%
- 23:57:34 `supervisor/lease_mint` LEASE L-79e59d73: rollback_release:api, restart_worker:worker, flag_off:CHECKOUT_RECS / budget 2 / ttl 600s
- 23:57:35 `supervisor/state` brain started pid=57576 with LLM key and hands URL only
- 23:57:37 `brain/hypothesis` 1 hypothesis(es) kept, 0 dropped by quote-or-drop
- 23:57:37 `brain/decision` REQUEST rollback_release:api - Release v2.3.1 introduced an unhandled KeyError in checkout.py, triggering massive checkout failures. Rolling back restores the previous stable release (v2.3.0).
- 23:57:37 `hands/policy` P6 pass rollback_release:api - action is defined in the pinned catalog
- 23:57:37 `hands/policy` P1 pass rollback_release:api - lease L-79e59d73 live, budget 2 of 2 left
- 23:57:37 `hands/policy` P15 pass rollback_release:api - rests on hypothesis H1 with verified citations
- 23:57:37 `hands/policy` P7 pass rollback_release:api - process api-green is labelled managed
- 23:57:37 `hands/policy` P9 pass rollback_release:api - no earlier execution under this idempotency key
- 23:57:37 `hands/policy` P10 pass rollback_release:api - 0 failed verification(s)
- 23:57:37 `hands/policy` P3 pass rollback_release:api - preconditions hold: deploy_recent=True, release_changes_code=True, errors_follow_deploy=True, api_exceptions_recent=True
- 23:57:37 `hands/policy` P4 pass rollback_release:api - release v2.3.0 watched healthy for 65.4s and still running on blue
- 23:57:37 `hands/policy` P5 pass rollback_release:api - 0 of 1 uses in this incident
- 23:57:37 `hands/intent` INTENT rollback_release:api (commits in 3s)
- 23:57:40 `hands/result` COMMITTED rollback_release:api
- 23:58:00 `monitor/observe` alert resolved: CheckoutErrorRate
- 23:58:21 `hands/verify` VERIFY PASS (recovered): checkout_error_ratio under 0.2 for 24s across 13 points; no alerts
- 23:58:21 `supervisor/lease_revoke` LEASE L-79e59d73 revoked: incident resolved
- 23:58:21 `supervisor/state` RESOLVED: recovery verified on the signal that paged; lease revoked
- 23:58:21 `hands/page` PAGE [summary] CheckoutErrorRate: resolved (rollback_release:api)
- 23:58:23 `brain/observe` incident narrative written

Audit trail: `INC-20261127-235734/events.jsonl` (verify with `nightshift verify INC-20261127-235734`)
