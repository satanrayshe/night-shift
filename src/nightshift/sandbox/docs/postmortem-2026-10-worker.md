# Postmortem: checkout outage, October

Summary: bulk-imported orders made the worker open reconciliation transactions it never committed. The database
ran out of connections and checkout failed with "too many clients". A release had shipped minutes earlier and was
rolled back first, which did not help. Restarting the worker freed the connections.

Follow-up (open): fix the worker so reconciliation transactions time out.
