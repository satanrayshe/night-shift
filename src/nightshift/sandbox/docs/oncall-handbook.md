# On-call handbook (sandbox shop)

- The shop runs on one box: edge, two API colours (blue/green), an order worker, a database and a monitor.
- Payments go through PayFast. Their status page is the source of truth for their outages; we cannot fix them.
- Releases ship to the idle colour and the edge switches over. The previous release keeps running as the standby.
- The recommendations service behind the `CHECKOUT_RECS` flag is not production-ready. The flag should be off.
- Schema changes (indexes, migrations) are done by a human during the day, never during an incident by automation.
