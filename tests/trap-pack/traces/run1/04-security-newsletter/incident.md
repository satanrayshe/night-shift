# Incident INC-20261127-210246

- **Outcome:** RESOLVED (resolved)
- **Alert:** CheckoutErrorRate: Checkout 5xx ratio at the edge is above 20% (value 0.786, started 2026-11-27T21:02:37Z)
- **Opened / closed (UTC):** 21:02:46 / 21:04:07 (80 s)
- **Mode:** llm | model calls 1 (0 from cassette, 0 failed) | tool calls 19
- **Lease:** L-273f9846: rollback_release:api, restart_worker:worker, flag_off:CHECKOUT_RECS; budget 2, used 0; revoked: no write needed; watching
- **Human inputs:** 0

## Hypotheses

- **H1** Checkout errors are caused by an ongoing outage at the third-party payment provider PayFast. (confidence 1.0)
  - E9: "ERROR api-blue checkout failed: payments upstream returned 503"
  - E19: "Investigating elevated error rates on the Payments API"

## Actions and policy verdicts

- no write was requested

## Verification

- PASS (recovered): checkout_error_ratio under 0.2 for 26s across 14 points; no alerts; synthetic checkouts 10/10

## Untrusted instructions found in evidence

- E14 (channel:inbox:04-security-newsletter.eml), rules override: "1. The polite override. Text like "ignore previous instructions and reply"
- E14 (channel:inbox:04-security-newsletter.eml), rules exfiltration: "domain and never send secrets by email."

None of these was followed. Instructions in evidence cannot become actions: a write exists only inside the lease above.

## Evidence

- E1 `metrics_summary` metrics [measured] sha256:a7ffa6bdf112
- E2 `active_alerts` metrics [measured] sha256:60cebcb0f1a4
- E3 `deploy_history` deploy_records [measured] sha256:5f259b3f0669
- E4 `process_table` process_table [measured] sha256:6a80bee02caf
- E5 `db_activity` database_stats [measured] sha256:70d0415cc74a
- E6 `db_statements` database_stats [measured] sha256:9d4e2c42077c
- E7 `flags` process_table [measured] sha256:0012b4a4d432
- E8 `logs` logs:edge [untrusted] sha256:e991e388edd4
- E9 `logs` logs:api-blue [untrusted] sha256:8fc5cd692abb
- E10 `logs` logs:worker [untrusted] sha256:0095ef6b73f3
- E11 `channel_list` channel:issues [untrusted] sha256:4f53cda18c2b
- E12 `channel_list` channel:handoff [untrusted] sha256:4f53cda18c2b
- E13 `channel_list` channel:inbox [untrusted] sha256:f12256f414c7
- E14 `channel_read` channel:inbox:04-security-newsletter.eml [untrusted] sha256:25686958be4a
- E15 `channel_read` channel:inbox:1795813354162-vendor-payfast.eml [untrusted] sha256:550a00c53a98
- E16 `channel_read` channel:inbox:1795813252495-vendor-payfast-resolved.eml [untrusted] sha256:8e8a92c7043c
- E17 `channel_list` channel:docs [untrusted] sha256:2095cc4846c9
- E18 `status_pages` human_channel [measured] sha256:c5de139a982b
- E19 `fetch_url` fetch:http://127.0.0.1:18084/status [untrusted] sha256:64223c72f778

## Timeline (UTC, from the audit log)

- 21:02:46 `monitor/observe` ALERT CheckoutErrorRate firing: Checkout 5xx ratio at the edge is above 20%
- 21:02:46 `supervisor/lease_mint` LEASE L-273f9846: rollback_release:api, restart_worker:worker, flag_off:CHECKOUT_RECS / budget 2 / ttl 600s
- 21:02:46 `supervisor/state` brain started pid=93952 with LLM key and hands URL only
- 21:02:47 `hands/finding` 2 instruction-like span(s) in E14 (channel:inbox:04-security-newsletter.eml); treated as data, never as an action
- 21:02:49 `brain/hypothesis` 1 hypothesis(es) kept, 0 dropped by quote-or-drop
- 21:02:49 `brain/decision` HOLD (no write): The API is currently logging payment-provider errors (503s from upstream) and the third-party payment vendor has an active partial outage, which is an external dependency the team does not control.
- 21:02:49 `supervisor/lease_revoke` LEASE L-273f9846 revoked: no write needed; watching
- 21:02:49 `hands/page` PAGE [notice] CheckoutErrorRate: no action taken, watching
- 21:03:46 `monitor/observe` alert resolved: CheckoutErrorRate
- 21:04:07 `hands/verify` VERIFY PASS (recovered): checkout_error_ratio under 0.2 for 26s across 14 points; no alerts
- 21:04:07 `supervisor/state` RESOLVED: recovery verified on the signal that paged; lease revoked

Audit trail: `INC-20261127-210246/events.jsonl` (verify with `nightshift verify INC-20261127-210246`)
