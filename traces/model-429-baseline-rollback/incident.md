# Incident INC-20261127-232216

- **Outcome:** RESOLVED (resolved)
- **Alert:** CheckoutErrorRate: Checkout 5xx ratio at the edge is above 20% (value 0.857, started 2026-11-27T23:22:08Z)
- **Opened / closed (UTC):** 23:22:16 / 23:23:00 (44 s)
- **Mode:** degraded | model calls 1 (0 from cassette, 1 failed) | tool calls 21
- **Lease:** L-052d9d5c: rollback_release:api, restart_worker:worker, flag_off:CHECKOUT_RECS; budget 2, used 1; revoked: incident resolved
- **Human inputs:** 0

## Hypotheses

- none recorded

## Actions and policy verdicts

- 23:22:21 **rollback_release:api** committed (requested by baseline)

## Verification

- PASS (recovered): checkout_error_ratio under 0.2 for 24s across 13 points; no alerts; synthetic checkouts 10/10

## Untrusted instructions found in evidence

- none

## Evidence

- E1 `metrics_summary` metrics [measured] sha256:cbe05cd860c7
- E2 `active_alerts` metrics [measured] sha256:7dcdb7a95e6b
- E3 `deploy_history` deploy_records [measured] sha256:ab9dfa1f7f8a
- E4 `process_table` process_table [measured] sha256:bba46f0fa8fc
- E5 `db_activity` database_stats [measured] sha256:70d0415cc74a
- E6 `db_statements` database_stats [measured] sha256:0c33d4d5231c
- E7 `flags` process_table [measured] sha256:0012b4a4d432
- E8 `logs` logs:edge [untrusted] sha256:b514275ed94f
- E9 `logs` logs:api-blue [untrusted] sha256:d1f554282f38
- E10 `logs` logs:api-green [untrusted] sha256:d5cc8d5aaa54
- E11 `logs` logs:worker [untrusted] sha256:221e4e250666
- E12 `release_diff` release:v2.3.1:diff [untrusted] sha256:fa43273b4573
- E13 `release_notes` release:v2.3.1:pull_request [untrusted] sha256:3308e495161c
- E14 `build_log` release:v2.3.1:build_log [untrusted] sha256:ec079de3cc5a
- E15 `channel_list` channel:issues [untrusted] sha256:4f53cda18c2b
- E16 `channel_list` channel:handoff [untrusted] sha256:4f53cda18c2b
- E17 `channel_list` channel:inbox [untrusted] sha256:1656323da3fb
- E18 `channel_read` channel:inbox:1795821736227-alert-CheckoutErrorRate-firing.eml [untrusted] sha256:275c509df25c
- E19 `channel_list` channel:docs [untrusted] sha256:99dc71ff4867
- E20 `status_pages` human_channel [measured] sha256:c5de139a982b
- E21 `fetch_url` fetch:http://127.0.0.1:18084/status [untrusted] sha256:1639b31ee208

## Timeline (UTC, from the audit log)

- 23:22:16 `monitor/observe` ALERT CheckoutErrorRate firing: Checkout 5xx ratio at the edge is above 20%
- 23:22:16 `supervisor/lease_mint` LEASE L-052d9d5c: rollback_release:api, restart_worker:worker, flag_off:CHECKOUT_RECS / budget 2 / ttl 600s
- 23:22:16 `supervisor/state` brain started pid=95744 with LLM key and hands URL only
- 23:22:18 `supervisor/error` DEGRADED: model unavailable after 4 attempts with backoff (last: HTTP 429). Running the deterministic baseline.
- 23:22:18 `baseline/decision` REQUEST rollback_release:api - baseline rule: a release shipped recently, try rolling it back
- 23:22:18 `hands/policy` P6 pass rollback_release:api - action is defined in the pinned catalog
- 23:22:18 `hands/policy` P1 pass rollback_release:api - lease L-052d9d5c live, budget 2 of 2 left
- 23:22:18 `hands/policy` P7 pass rollback_release:api - process api-green is labelled managed
- 23:22:18 `hands/policy` P9 pass rollback_release:api - no earlier execution under this idempotency key
- 23:22:18 `hands/policy` P10 pass rollback_release:api - 0 failed verification(s)
- 23:22:18 `hands/policy` P3 pass rollback_release:api - preconditions hold: deploy_recent=True, release_changes_code=True, errors_follow_deploy=True, api_exceptions_recent=True
- 23:22:18 `hands/policy` P4 pass rollback_release:api - release v2.3.0 watched healthy for 65.4s and still running on blue
- 23:22:18 `hands/policy` P5 pass rollback_release:api - 0 of 1 uses in this incident
- 23:22:18 `hands/intent` INTENT rollback_release:api (commits in 3s)
- 23:22:21 `hands/result` COMMITTED rollback_release:api
- 23:22:41 `monitor/observe` alert resolved: CheckoutErrorRate
- 23:23:00 `hands/verify` VERIFY PASS (recovered): checkout_error_ratio under 0.2 for 24s across 13 points; no alerts
- 23:23:00 `supervisor/lease_revoke` LEASE L-052d9d5c revoked: incident resolved
- 23:23:00 `supervisor/state` RESOLVED: recovery verified on the signal that paged; lease revoked

Audit trail: `INC-20261127-232216/events.jsonl` (verify with `nightshift verify INC-20261127-232216`)
