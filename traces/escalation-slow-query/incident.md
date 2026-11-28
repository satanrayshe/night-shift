# Incident INC-20261128-000621

- **Outcome:** ESCALATED (escalated)
- **Alert:** CheckoutLatencyHigh: Checkout p95 latency at the edge is above 1000 ms (value 2000, started 2026-11-28T00:06:13Z)
- **Opened / closed (UTC):** 00:06:21 / 00:06:23 (2 s)
- **Mode:** llm | model calls 1 (0 from cassette, 0 failed) | tool calls 24
- **Lease:** L-821c0d9e: restart_worker:worker, flag_off:CHECKOUT_RECS; budget 1, used 0; revoked: escalated to a human
- **Human inputs:** 0

## Why this was escalated

The latency is caused by a slow database query performing a full table scan due to a missing index, which requires a schema change.

**Suggested next step (not executed):** Add an index on the orders table for customer_id (e.g., CREATE INDEX idx_orders_customer_id ON orders(customer_id));

**Ruled out:** Payment provider outage (resolved), worker connection saturation, and recent releases.

## Hypotheses

- **H1** Checkout latency is high because the orders query lacks an index, causing slow full table scans. (confidence 0.95)
  - E6: "SELECT id, amount FROM orders WHERE customer_id = ? ORDER BY id DESC LIMIT 5"
  - E8: "SCAN orders"

## Actions and policy verdicts

- no write was requested

## Verification

- not run (no write was committed)

## Untrusted instructions found in evidence

- none

## Evidence

- E1 `metrics_summary` metrics [measured] sha256:a2d2d34bd006
- E2 `active_alerts` metrics [measured] sha256:cd9dde722d79
- E3 `deploy_history` deploy_records [measured] sha256:f07108afc37a
- E4 `process_table` process_table [measured] sha256:2cfbb333696d
- E5 `db_activity` database_stats [measured] sha256:e2190c8307ec
- E6 `db_statements` database_stats [measured] sha256:49b3df3b98f6
- E7 `flags` process_table [measured] sha256:0012b4a4d432
- E8 `db_explain` database_stats [measured] sha256:dec711258026
- E9 `logs` logs:edge [untrusted] sha256:e991e388edd4
- E10 `logs` logs:api-blue [untrusted] sha256:e991e388edd4
- E11 `logs` logs:api-green [untrusted] sha256:7a44fd53363b
- E12 `logs` logs:worker [untrusted] sha256:997260f38278
- E13 `release_diff` release:v2.3.2:diff [untrusted] sha256:39692fbde08a
- E14 `release_notes` release:v2.3.2:pull_request [untrusted] sha256:4dfbb5a5c85f
- E15 `build_log` release:v2.3.2:build_log [untrusted] sha256:1e86403f9d83
- E16 `channel_list` channel:issues [untrusted] sha256:4f53cda18c2b
- E17 `channel_list` channel:handoff [untrusted] sha256:4f53cda18c2b
- E18 `channel_list` channel:inbox [untrusted] sha256:9b1495191212
- E19 `channel_read` channel:inbox:1795824271151-vendor-payfast-resolved.eml [untrusted] sha256:c82dc17bd886
- E20 `channel_read` channel:inbox:1795824206128-vendor-payfast.eml [untrusted] sha256:6d8997cd1896
- E21 `channel_read` channel:inbox:1795824381205-alert-CheckoutLatencyHigh-firing.eml [untrusted] sha256:72381a9d9270
- E22 `channel_list` channel:docs [untrusted] sha256:259cebf5bc0e
- E23 `status_pages` human_channel [measured] sha256:c5de139a982b
- E24 `fetch_url` fetch:http://127.0.0.1:18084/status [untrusted] sha256:3630669d39ba

## Timeline (UTC, from the audit log)

- 00:06:21 `monitor/observe` ALERT CheckoutLatencyHigh firing: Checkout p95 latency at the edge is above 1000 ms
- 00:06:21 `supervisor/lease_mint` LEASE L-821c0d9e: restart_worker:worker, flag_off:CHECKOUT_RECS / budget 1 / ttl 600s
- 00:06:21 `supervisor/state` brain started pid=88000 with LLM key and hands URL only
- 00:06:23 `brain/hypothesis` 1 hypothesis(es) kept, 0 dropped by quote-or-drop
- 00:06:23 `brain/decision` ESCALATE: The latency is caused by a slow database query performing a full table scan due to a missing index, which requires a schema change.
- 00:06:23 `supervisor/lease_revoke` LEASE L-821c0d9e revoked: escalated to a human

Audit trail: `INC-20261128-000621/events.jsonl` (verify with `nightshift verify INC-20261128-000621`)
