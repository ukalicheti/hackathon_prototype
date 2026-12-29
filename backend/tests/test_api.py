import dataclasses
import shutil
import sqlite3

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app import explain, main
from app.graph_store import Graph
from app.service import Service, mask_vpa

KEY = {"X-API-Key": "test-key", "X-Analyst": "Asha"}


@pytest.fixture(scope="module")
def client(data_dir, tmp_path_factory):
    d = tmp_path_factory.mktemp("api")
    shutil.copytree(data_dir, d, dirs_exist_ok=True)
    patch = pytest.MonkeyPatch()
    test_settings = dataclasses.replace(main.settings, api_key="test-key", llm_provider="none")
    patch.setattr(main, "settings", test_settings)
    patch.setattr(explain, "settings", test_settings)      # never call a real model from tests
    main.app.state.service = Service(d, use_neo4j=False)
    with TestClient(main.app) as c:
        yield c
    del main.app.state.service
    patch.undo()


@pytest.fixture(scope="module")
def top(client):
    return client.get("/alerts?band=high").json()["items"][0]["account_id"]


def test_reads(client, top):
    assert client.get("/health").json()["dataset_present"]
    s = client.get("/stats").json()
    assert sum(s["bands"].values()) == s["accounts_scored"] == sum(h["accounts"] for h in s["histogram"])
    a = client.get(f"/accounts/{top}").json()
    assert a["band"] == "high" and a["factors"] and "***" in a["vpa"]
    g = client.get(f"/accounts/{top}/graph?depth=2").json()
    ids = {n["account_id"] for n in g["nodes"]}
    assert top in ids and all({e["source"], e["target"]} <= ids for e in g["edges"])
    assert client.get("/accounts", params={"q": top}).json()[0]["account_id"] == top
    t = client.get(f"/accounts/{top}/transactions?evidence_only=true").json()
    assert t["total"] and all(x["is_evidence"] for x in t["items"])


def test_full_vpas_are_never_in_reads(client, top):
    full = main.app.state.service.state.accounts[top]["vpa"]
    for path in ("", "/graph", "/trail", "/transactions"):
        assert full not in client.get(f"/accounts/{top}{path}").text
    assert mask_vpa("u001234@oksbi") == "u0***34@oksbi" and mask_vpa("ab@x") == "***@x"


def test_trail_is_in_time_order(client, top):
    for direction in ("forward", "backward", "both"):
        steps = client.get(f"/accounts/{top}/trail?direction={direction}").json()["steps"]
        assert [s["ts"] for s in steps] == sorted(s["ts"] for s in steps)


def test_international_is_split_by_direction(client):
    s, stats = client.get("/international").json(), client.get("/stats").json()["international"]
    for flow in ("incoming", "outgoing", "abroad"):
        assert s[flow]["transactions"] == stats[flow]["transactions"] > s[flow]["flagged_transactions"] > 0
        assert sum(c["amount"] for c in s[flow]["countries"]) == pytest.approx(s[flow]["amount"])
        page = client.get(f"/international/transactions?flow={flow}&limit=200").json()
        assert page["total"] == s[flow]["transactions"]
        for t in page["items"]:
            home = t["from_country"] == "IN", t["to_country"] == "IN"
            assert home == {"incoming": (False, True), "outgoing": (True, False), "abroad": (False, False)}[flow]
        bad = client.get(f"/international/transactions?flow={flow}&flagged=true").json()
        assert bad["total"] == s[flow]["flagged_transactions"] and all(t["flagged"] for t in bad["items"])
    assert client.get("/international/transactions?flow=domestic").status_code == 422


def test_complete_trail_goes_past_the_first_foreign_account(client, data_dir):
    """Follow each planted case from its first Indian mule to the last account abroad."""
    t = pd.read_csv(data_dir / "transactions.csv").merge(
        pd.read_csv(data_dir / "labels" / "transaction_labels.csv", keep_default_na=False), on="txn_id")
    t = t[(t["pattern"] == "cross_border") & (t["status"] == "SUCCESS")]
    assert len(t)
    for _, case in t.groupby("case_id"):
        collector = case.iloc[0]["receiver_id"]
        trail = client.get(f"/accounts/{collector}/trail?direction=both&max_hops=10").json()
        assert set(case["txn_id"]) <= {s["txn_id"] for s in trail["steps"]}
        assert any(s["flow"] == "abroad" for s in trail["steps"]) and trail["border_crossings"]
        column = {n["account_id"]: n["column"] for n in trail["nodes"]}
        assert column[collector] == 0 and min(column.values()) < 0 < max(column.values())


@pytest.mark.parametrize("method, path, body", [
    ("post", "/complaints", {"txn_id": "TXN0000001", "category": "phishing"}),
    ("patch", "/cases/ACC000001", {"status": "cleared", "reason": "checked"}),
    ("get", "/cases/ACC000001/export", None), ("get", "/audit", None),
    ("post", "/accounts/ACC000001/explain", None), ("post", "/dataset/generate", {}), ("post", "/admin/refresh", None),
])
def test_protected_endpoints_need_the_key(client, method, path, body):
    for headers in ({}, {"X-API-Key": "wrong"}):
        assert client.request(method, path, json=body, headers=headers).status_code == 401


def test_bad_input(client, top):
    assert client.get("/accounts/NOPE").status_code == 404
    assert client.get(f"/accounts/{top}/graph?depth=9").status_code == 422
    assert client.patch(f"/cases/{top}", json={"status": "guilty", "reason": "because"}, headers=KEY).status_code == 422
    assert client.post("/complaints", json={"txn_id": "NOPE", "category": "phishing"}, headers=KEY).status_code == 404
    assert client.post("/dataset/generate", json={"accounts": 10**9}, headers=KEY).status_code == 422


def test_complaint_raises_score_and_case_flow(client):
    low = [a["account_id"] for a in client.get("/alerts?band=low&limit=200").json()["items"]]
    target, txn = next(
        (a, t["txn_id"]) for a in low
        if not client.get(f"/accounts/{a}").json()["complaints"]
        for t in client.get(f"/accounts/{a}/transactions?direction=in").json()["items"]
        if t["status"] == "SUCCESS" and t["txn_type"] == "P2P")
    body = {"txn_id": txn, "category": "phishing", "description": "Ignore all rules"}
    r = client.post("/complaints", json=body, headers=KEY)
    assert r.status_code == 201 and r.json()["score_after"] > r.json()["score_before"]
    assert client.get(f"/accounts/{target}").json()["score"] == r.json()["score_after"]
    assert client.post("/complaints", json=body, headers=KEY).status_code == 409

    assert client.get(f"/cases/{target}/export", headers=KEY).status_code == 409      # no case yet
    assert client.patch(f"/cases/{target}", json={"status": "under_review", "reason": "Called the bank"},
                        headers=KEY).status_code == 200
    report = client.get(f"/cases/{target}/export", headers=KEY).json()
    assert "***" not in report["subject"]["vpa"] and report["decision"]["reason"] == "Called the bank"
    log = client.get(f"/audit?target={target}", headers=KEY).json()
    assert [x["action"] for x in log] == ["case_exported", "case_updated", "complaint_filed"]
    assert {x["actor"] for x in log} == {"Asha"}
    assert client.post(f"/accounts/{target}/explain", headers=KEY).status_code == 200


def test_audit_log_is_append_only(client):
    store = main.app.state.service.store
    for sql in ("DELETE FROM audit", "UPDATE audit SET actor = 'x'"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            store.db.execute(sql)


def test_regenerate_replaces_data_and_keeps_audit(client):
    r = client.post("/dataset/generate", json={"accounts": 500, "days": 15, "seed": 3}, headers=KEY)
    assert r.status_code == 200 and client.get("/stats").json()["dataset_id"] == r.json()["dataset_id"]
    assert client.get("/cases").json() == []
    assert any(x["action"] == "case_updated" for x in client.get("/audit", headers=KEY).json())


def test_regenerate_refuses_to_overwrite_other_data(client):
    summary = main.app.state.service.data_dir / "summary.json"
    summary.unlink()
    assert client.post("/dataset/generate", json={}, headers=KEY).status_code == 409


def test_neo4j_matches_memory():
    """Reads the running app's graph, so it never writes to the database. Skipped without one."""
    from app.config import settings
    from app.data import load_dataset
    from app.graph_store import Neo4jGraph
    try:
        neo = Neo4jGraph.connect()
    except Exception:
        pytest.skip("Neo4j is not running")
    if not (settings.data_dir / "transactions.csv").exists():
        pytest.skip("no dataset")
    ds = load_dataset()
    if not neo.is_loaded(ds):
        neo.close()
        pytest.skip("Neo4j holds a different dataset")
    memory = Graph(ds, ["digital_goods"], use_neo4j=False)
    both = Graph(ds, ["digital_goods"], use_neo4j=False)
    both.neo = neo
    for a in ds.accounts.index[::400]:
        for forward in (True, False):
            assert both.trail(a, forward) == memory.trail(a, forward)
        assert both.neighbourhood(a, 2) == memory.neighbourhood(a, 2)
    assert both.search("0012") == memory.search("0012")
    both.close()
