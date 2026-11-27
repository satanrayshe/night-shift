import threading
import time

from conftest import ALERT

from nightshift.hands import verify_gate


def clean(n=10, value=0.0):
    now = time.time()
    return lambda name, since: [[now - 3 * (n - i), value] for i in range(n)]


def test_pass_needs_a_full_clean_window(world):
    world.points_fn = clean()
    r = verify_gate.check_once(world, ALERT, time.time() - 30, 30)
    assert r["state"] == "pass"


def test_short_window_is_not_enough(world):
    world.points_fn = clean(n=3)
    assert verify_gate.check_once(world, ALERT, time.time() - 30, 30)["state"] == "wait"


def test_stale_monitor_cannot_verify(world):
    world.points_fn = clean()
    world.health["scrape_age_s"] = 60
    assert verify_gate.check_once(world, ALERT, time.time() - 30, 30)["state"] == "cannot_verify"


def test_unreachable_monitor_cannot_verify(world):
    from nightshift.hands.world import SourceError

    def boom():
        raise SourceError("connection refused")

    world.monitor_health = boom
    assert verify_gate.check_once(world, ALERT, time.time() - 30, 30)["state"] == "cannot_verify"


def test_missing_data_is_not_clean_data(world):
    now = time.time()
    world.points_fn = lambda name, since: [[now - 20, 0.0], [now - 10, None], [now, 0.0]]
    r = verify_gate.check_once(world, ALERT, now - 30, 30)
    assert r["state"] == "wait" and "no data" in r["detail"]


def test_no_points_at_all_is_not_a_pass(world):
    world.points_fn = lambda name, since: []
    assert verify_gate.check_once(world, ALERT, time.time() - 30, 30)["state"] == "wait"


def test_required_target_down_blocks_pass(world):
    world.points_fn = clean()
    world.health["targets"]["worker"] = {"up": False}
    assert verify_gate.check_once(world, ALERT, time.time() - 30, 30)["state"] == "wait"


def test_other_alert_firing_blocks_pass(world):
    world.points_fn = clean()
    world.alert_list = [{"alertname": "CheckoutLatencyHigh"}]
    assert verify_gate.check_once(world, ALERT, time.time() - 30, 30)["state"] == "wait"


def test_signal_above_threshold_blocks_pass(world):
    world.points_fn = clean(value=0.5)
    assert verify_gate.check_once(world, ALERT, time.time() - 30, 30)["state"] == "wait"


def test_synthetic_checkout_must_pass_ten_of_ten(world):
    world.points_fn = clean()
    world.synthetic_ok = False
    r = verify_gate.run(world, ALERT, 30, 3.0, threading.Event())
    assert not r["ok"] and r["reason"] == "not_recovered"
    world.synthetic_ok = True
    r = verify_gate.run(world, ALERT, 30, 5.0, threading.Event())
    assert r["ok"] and r["synthetic_checkouts"] == "10/10"
