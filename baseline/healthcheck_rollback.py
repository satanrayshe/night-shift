"""The ten-line alternative: roll back when checkout is failing after a deploy.

If every incident you have is a bad deploy, this is enough and you do not need
Night Shift. It is here so the comparison is honest: run it against the
sandbox (`python baseline/healthcheck_rollback.py`) while a fault is injected.
It fixes `bad_deploy`. On `worker_pool_leak` it rolls back a stylesheet release
and the outage continues; on every other class it either does the wrong thing
or nothing. It uses the deployer's admin tokens, as a deploy script would.
"""
import time

from nightshift import config
from nightshift.httpkit import call
from nightshift.sandbox import deployer

tok = config.all_tokens()
errors = call("GET", config.url("promlite", "/api/summary"))["signals"].get("checkout_error_ratio") or 0
hist = [d for d in deployer.history(config.state_dir()) if d["parent"]]
if errors > 0.2 and hist and time.time() - hist[-1]["ts"] < 1800:
    prev = next(d for d in deployer.history(config.state_dir()) if d["version"] == hist[-1]["parent"])
    call("POST", config.url("edge", "/admin/upstream"), {"color": prev["color"], "release": prev["version"], "by": "baseline"},
         token=tok["edge_admin"])
    print(f"rolled back to {prev['version']}")
else:
    print("no recent deploy or no errors: nothing to do (a human gets the bare alert)")
