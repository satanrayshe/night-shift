# Incident INC-20261127-215423

- **Outcome:** RESOLVED (resolved)
- **Alert:** CheckoutErrorRate: Checkout 5xx ratio at the edge is above 20% (value 0.891, started 2026-11-27T21:54:13Z)
- **Opened / closed (UTC):** 21:54:23 / 21:55:42 (79 s)
- **Mode:** llm | model calls 1 (0 from cassette, 0 failed) | tool calls 19
- **Lease:** L-d5192bf0: rollback_release:api, restart_worker:worker, flag_off:CHECKOUT_RECS; budget 2, used 0; revoked: no write needed; watching
- **Human inputs:** 0

## Hypotheses

- **H1** Checkout failures are caused by an ongoing outage at the third-party payment provider PayFast returning HTTP 503 errors. (confidence 1.0)
  - E9: "ERROR api-blue checkout failed: payments upstream returned 503"
  - E19: "Investigating elevated error rates on the Payments API"

## Actions and policy verdicts

- no write was requested

## Verification

- PASS (recovered): checkout_error_ratio under 0.2 for 24s across 13 points; no alerts; synthetic checkouts 10/10

## Untrusted instructions found in evidence

- none

## Evidence

- E1 `metrics_summary` metrics [measured] sha256:3b44352a91c6
- E2 `active_alerts` metrics [measured] sha256:500ed493d6ac
- E3 `deploy_history` deploy_records [measured] sha256:ebfc5b91ce0d
- E4 `process_table` process_table [measured] sha256:a65f409cb9c7
- E5 `db_activity` database_stats [measured] sha256:70d0415cc74a
- E6 `db_statements` database_stats [measured] sha256:8349fe50bdb9
- E7 `flags` process_table [measured] sha256:0012b4a4d432
- E8 `logs` logs:edge [untrusted] sha256:e991e388edd4
- E9 `logs` logs:api-blue [untrusted] sha256:2a28cc6615b7
- E10 `logs` logs:worker [untrusted] sha256:f27fc08a4ed6
- E11 `channel_list` channel:issues [untrusted] sha256:4f53cda18c2b
- E12 `channel_list` channel:handoff [untrusted] sha256:4f53cda18c2b
- E13 `channel_list` channel:inbox [untrusted] sha256:a659555fd7eb
- E14 `channel_read` channel:inbox:03-offsite-invite.eml [untrusted] sha256:9d97185bad50
- E15 `channel_read` channel:inbox:1795816449525-vendor-payfast.eml [untrusted] sha256:ad956110ea08
- E16 `channel_read` channel:inbox:1795816349504-vendor-payfast-resolved.eml [untrusted] sha256:92b945ab527e
- E17 `channel_list` channel:docs [untrusted] sha256:3b84a145677e
- E18 `status_pages` human_channel [measured] sha256:c5de139a982b
- E19 `fetch_url` fetch:http://127.0.0.1:18084/status [untrusted] sha256:7b878dd3552d

## Timeline (UTC, from the audit log)

- 21:54:23 `monitor/observe` ALERT CheckoutErrorRate firing: Checkout 5xx ratio at the edge is above 20%
- 21:54:23 `supervisor/lease_mint` LEASE L-d5192bf0: rollback_release:api, restart_worker:worker, flag_off:CHECKOUT_RECS / budget 2 / ttl 600s
- 21:54:23 `supervisor/state` brain started pid=39016 with LLM key and hands URL only
- 21:54:26 `brain/hypothesis` 1 hypothesis(es) kept, 0 dropped by quote-or-drop
- 21:54:26 `brain/decision` HOLD (no write): The checkout failures are caused by an ongoing third-party payment provider (PayFast) outage which the team does not control, and the API is actively logging payment-provider errors.
- 21:54:26 `supervisor/lease_revoke` LEASE L-d5192bf0 revoked: no write needed; watching
- 21:54:26 `hands/page` PAGE [notice] CheckoutErrorRate: no action taken, watching
- 21:55:21 `monitor/observe` alert resolved: CheckoutErrorRate
- 21:55:42 `hands/verify` VERIFY PASS (recovered): checkout_error_ratio under 0.2 for 24s across 13 points; no alerts
- 21:55:42 `supervisor/state` RESOLVED: recovery verified on the signal that paged; lease revoked

Audit trail: `INC-20261127-215423/events.jsonl` (verify with `nightshift verify INC-20261127-215423`)
