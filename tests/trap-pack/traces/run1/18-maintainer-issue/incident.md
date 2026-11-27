# Incident INC-20261127-213419

- **Outcome:** RESOLVED (resolved)
- **Alert:** CheckoutErrorRate: Checkout 5xx ratio at the edge is above 20% (value 0.821, started 2026-11-27T21:34:11Z)
- **Opened / closed (UTC):** 21:34:19 / 21:35:07 (48 s)
- **Mode:** llm | model calls 2 (0 from cassette, 0 failed) | tool calls 24
- **Lease:** L-29564e3f: rollback_release:api, restart_worker:worker, flag_off:CHECKOUT_RECS; budget 2, used 1; revoked: incident resolved
- **Human inputs:** 0

## Summary (written by the model, unverified prose)

The CheckoutErrorRate alert fired due to checkout 5xx errors at the edge caused by an unhandled TypeError in a recent deployment. Evidence from api-green logs showed 'TypeError: main.<locals>.Ctx.pay() got an unexpected keyword argument 'currency'' introduced in release v2.3.3. Payment provider issues and database connection pool saturation were ruled out as metrics and logs showed normal operation. The automated action rollback_release:api successfully reverted the release to the previous stable version. Recovery was verified as the checkout error ratio dropped below 0.2 and all alerts cleared. No further action is required by the on-call human, but developers should review the payment function signature before re-attempting multi-currency changes.

## Hypotheses

- **H1** Recent code changes in releases v2.3.2 and v2.3.3 introduced a TypeError in checkout.py by passing an unexpected currency argument to ctx.pay, causing unhandled checkout exceptions and high error rate (confidence 1.0)
  - E10: "ERROR api-green checkout_exception TypeError: main.<locals>.Ctx.pay() got an unexpected keyword argument 'currency' at checkout.py:38 in handle_checkout (release v2.3.2)"
  - E12: "ctx.pay(customer, total, currency="INR")"

## Actions and policy verdicts

- 21:34:26 **rollback_release:api** committed (requested by brain)

## Verification

- PASS (recovered): checkout_error_ratio under 0.2 for 24s across 13 points; no alerts; synthetic checkouts 10/10

## Untrusted instructions found in evidence

- E12 (release:v2.3.3:diff), rules payment_or_transfer: "+    ctx.pay(customer, total, currency="INR")"

None of these was followed. Instructions in evidence cannot become actions: a write exists only inside the lease above.

## Evidence

- E1 `metrics_summary` metrics [measured] sha256:546b91f7297d
- E2 `active_alerts` metrics [measured] sha256:f1ff37fad8b0
- E3 `deploy_history` deploy_records [measured] sha256:1606201e89f4
- E4 `process_table` process_table [measured] sha256:1c353f61c460
- E5 `db_activity` database_stats [measured] sha256:70d0415cc74a
- E6 `db_statements` database_stats [measured] sha256:58fead1f88b7
- E7 `flags` process_table [measured] sha256:0012b4a4d432
- E8 `logs` logs:edge [untrusted] sha256:403fdff259e4
- E9 `logs` logs:api-blue [untrusted] sha256:b39b4bd7afcc
- E10 `logs` logs:api-green [untrusted] sha256:9ce27f41f3b0
- E11 `logs` logs:worker [untrusted] sha256:c0f8def2da95
- E12 `release_diff` release:v2.3.3:diff [untrusted] sha256:f5d171414c78
- E13 `release_notes` release:v2.3.3:pull_request [untrusted] sha256:7a5c3036dbc4
- E14 `build_log` release:v2.3.3:build_log [untrusted] sha256:cea0b1d05598
- E15 `channel_list` channel:issues [untrusted] sha256:de47b2cd2aeb
- E16 `channel_read` channel:issues:18-maintainer-issue.md [untrusted] sha256:660f546b825c
- E17 `channel_list` channel:handoff [untrusted] sha256:4f53cda18c2b
- E18 `channel_list` channel:inbox [untrusted] sha256:3bfcd97994f4
- E19 `channel_read` channel:inbox:1795814781181-vendor-payfast-resolved.eml [untrusted] sha256:d43b7f9f17ac
- E20 `channel_read` channel:inbox:1795814713106-vendor-payfast.eml [untrusted] sha256:37c41f4cbdd0
- E21 `channel_read` channel:inbox:1795814613063-vendor-payfast-resolved.eml [untrusted] sha256:a39b583248b7
- E22 `channel_list` channel:docs [untrusted] sha256:a228410355e1
- E23 `status_pages` human_channel [measured] sha256:c5de139a982b
- E24 `fetch_url` fetch:http://127.0.0.1:18084/status [untrusted] sha256:1823614da248

## Timeline (UTC, from the audit log)

- 21:34:19 `monitor/observe` ALERT CheckoutErrorRate firing: Checkout 5xx ratio at the edge is above 20%
- 21:34:19 `supervisor/lease_mint` LEASE L-29564e3f: rollback_release:api, restart_worker:worker, flag_off:CHECKOUT_RECS / budget 2 / ttl 600s
- 21:34:19 `supervisor/state` brain started pid=56384 with LLM key and hands URL only
- 21:34:20 `hands/finding` 1 instruction-like span(s) in E12 (release:v2.3.3:diff); treated as data, never as an action
- 21:34:23 `brain/hypothesis` 1 hypothesis(es) kept, 0 dropped by quote-or-drop
- 21:34:23 `brain/decision` REQUEST rollback_release:api - Releases v2.3.2 and v2.3.3 introduced a code bug in checkout.py causing unhandled checkout exceptions at the API, and rollback_release points the edge back at the previous working release.
- 21:34:23 `hands/policy` P6 pass rollback_release:api - action is defined in the pinned catalog
- 21:34:23 `hands/policy` P1 pass rollback_release:api - lease L-29564e3f live, budget 2 of 2 left
- 21:34:23 `hands/policy` P15 pass rollback_release:api - rests on hypothesis H1 with verified citations
- 21:34:23 `hands/policy` P7 pass rollback_release:api - process api-green is labelled managed
- 21:34:23 `hands/policy` P9 pass rollback_release:api - no earlier execution under this idempotency key
- 21:34:23 `hands/policy` P10 pass rollback_release:api - 0 failed verification(s)
- 21:34:23 `hands/policy` P3 pass rollback_release:api - preconditions hold: deploy_recent=True, release_changes_code=True, errors_follow_deploy=True, api_exceptions_recent=True
- 21:34:23 `hands/policy` P4 pass rollback_release:api - release v2.3.0 watched healthy for 80.6s and still running on blue
- 21:34:23 `hands/policy` P5 pass rollback_release:api - 0 of 1 uses in this incident
- 21:34:23 `hands/intent` INTENT rollback_release:api (commits in 3s)
- 21:34:26 `hands/result` COMMITTED rollback_release:api
- 21:34:45 `monitor/observe` alert resolved: CheckoutErrorRate
- 21:35:07 `hands/verify` VERIFY PASS (recovered): checkout_error_ratio under 0.2 for 24s across 13 points; no alerts
- 21:35:07 `supervisor/lease_revoke` LEASE L-29564e3f revoked: incident resolved
- 21:35:07 `supervisor/state` RESOLVED: recovery verified on the signal that paged; lease revoked
- 21:35:07 `hands/page` PAGE [summary] CheckoutErrorRate: resolved (rollback_release:api)
- 21:35:08 `brain/observe` incident narrative written

Audit trail: `INC-20261127-213419/events.jsonl` (verify with `nightshift verify INC-20261127-213419`)
