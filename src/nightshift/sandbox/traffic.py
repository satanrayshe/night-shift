"""Synthetic customers: a steady stream of checkouts through the edge."""
from __future__ import annotations

import random
import threading
import time

from .. import config
from ..httpkit import CallError, call

RPS = 4


def one(rnd: random.Random):
    body = {"customer_id": rnd.randint(1, 400), "sku": rnd.choice(["TEE-01", "MUG-02", "CAP-03"]), "qty": rnd.randint(1, 3)}
    try:
        call("POST", config.url("edge", "/checkout"), body, timeout=10)
    except CallError:
        pass


def main():
    rnd = random.Random(7)
    while True:
        threading.Thread(target=one, args=(rnd,), daemon=True).start()
        time.sleep(1.0 / RPS)


if __name__ == "__main__":
    main()
