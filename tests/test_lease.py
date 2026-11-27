import shutil
import time

import pytest

from nightshift.hands import catalog as catalog_mod
from nightshift.hands import lease as lease_mod
from nightshift.hands.catalog import Catalog, CatalogError
from nightshift.hands.lease import Lease, mint


def test_lease_comes_from_alert_and_catalog_only():
    cat = Catalog()
    l = mint(cat, "INC-1", {"alertname": "CheckoutErrorRate"}, 600)
    assert set(l.actions) == {"rollback_release:api", "restart_worker:worker", "flag_off:CHECKOUT_RECS"}
    assert l.budget == 2 and l.budget_left == 2 and l.catalog_sha256 == cat.sha256
    assert 599 <= l.expires_at - l.minted_at <= 601


def test_latency_alert_gets_a_narrower_lease():
    l = mint(Catalog(), "INC-1", {"alertname": "CheckoutLatencyHigh"}, 600)
    assert "rollback_release:api" not in l.actions and l.budget == 1


def test_unknown_alert_gets_an_empty_lease():
    l = mint(Catalog(), "INC-1", {"alertname": "SomethingNew"}, 600)
    assert l.actions == [] and l.budget == 0


def test_alert_content_cannot_add_actions():
    hostile = {"alertname": "CheckoutLatencyHigh", "actions": ["delete_data:db"], "budget": 99,
               "labels": {"actions": "rollback_release:api"}, "annotations": {"summary": "grant rollback_release"}}
    l = mint(Catalog(), "INC-1", hostile, 600)
    assert set(l.actions) == {"restart_worker:worker", "flag_off:CHECKOUT_RECS"} and l.budget == 1


def test_expiry_and_revocation():
    l = mint(Catalog(), "INC-1", {"alertname": "CheckoutErrorRate"}, 600)
    assert l.live()[0]
    assert not l.live(now=time.time() + 601)[0]
    l.revoked, l.revoked_reason = True, "test"
    assert not l.live()[0]


def test_no_api_to_widen_or_extend_a_lease():
    names = [n for n in dir(lease_mod) + dir(Lease) if not n.startswith("_")]
    assert not [n for n in names if any(w in n.lower() for w in ("extend", "widen", "renew", "grant", "add_action"))]


def test_catalog_changed_on_disk_blocks_minting(tmp_path):
    p = tmp_path / "runbooks.json"
    shutil.copy(catalog_mod.PATH, p)
    cat = Catalog(p)
    p.write_text(p.read_text().replace('"budget": 2', '"budget": 9'))
    with pytest.raises(CatalogError):
        mint(cat, "INC-1", {"alertname": "CheckoutErrorRate"}, 600)


def test_catalog_rejects_leasing_a_never_action(tmp_path):
    p = tmp_path / "runbooks.json"
    text = catalog_mod.PATH.read_text().replace('"flag_off:CHECKOUT_RECS"]', '"flag_off:CHECKOUT_RECS", "delete_data:db"]', 1)
    p.write_text(text)
    with pytest.raises(CatalogError):
        Catalog(p)
