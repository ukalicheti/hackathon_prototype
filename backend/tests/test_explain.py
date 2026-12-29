import pytest

from app import explain as ex
from app.scoring import Score
from app.store import Store

SCORE = Score(82.5, "high", [dict(key="cycle", label="Circular flow", points=82.5, strength=1.0,
                                  reason="Part of a 3-account loop: ₹50,000 went round", txn_ids=["TXN1", "TXN2"])])
TXNS = {"TXN1": dict(timestamp="2026-01-01 10:00:00", sender_id="ACC1", receiver_id="ACC2", amount=50000.0),
        "TXN2": dict(timestamp="2026-01-01 10:30:00", sender_id="ACC2", receiver_id="ACC1", amount=49500.0)}
EVIDENCE = ex.build_evidence("ACC1", SCORE, TXNS, [])
GOOD = ("ACC1 scores 82.5 and may be part of a loop of ₹50,000. It paid ₹50,000 to ACC2 in TXN1, "
        "which needs review. Check ACC2 next.")


def test_good_text_passes():
    assert ex.check(GOOD, EVIDENCE) == []


@pytest.mark.parametrize("change, expected", [
    (("TXN1", "TXN9"), "unknown id TXN9"),
    (("TXN1", "TXN2"), "₹50000 is not the amount"),       # both real, but not together
    (("₹50,000 to", "₹51,000 to"), "not in evidence"),
    (("may be part", "is clearly part"), "claims guilt"),
    (("may be part", "is a fraudster and part"), "claims guilt"),
])
def test_bad_text_is_rejected(change, expected):
    text = GOOD.replace(*change)
    assert text != GOOD
    assert any(expected.replace("₹50000", "₹50,000") in p for p in ex.check(text, EVIDENCE))


@pytest.mark.parametrize("claim, ok", [
    ("₹50,000 was sent from ACC1 to ACC2 in TXN1.", True),
    ("₹50,000 was sent from ACC2 to ACC1 in TXN1.", False),
    ("₹50,000 was sent to ACC1 from ACC2 in TXN1.", False),
    ("It received ₹50,000 in TXN1.", False),
    ("It received ₹49,500 from ACC2 in TXN2.", True),
    ("ACC2 paid ₹50,000 in TXN1.", False),
    ("₹49,500 was sent from ACC1 to ACC2.", False),            # no id given: right pair, wrong amount
    ("₹49,500 was sent from ACC2 to ACC1.", True),
    # the mistake a real model made: both ids are real, the first direction is reversed
    ("₹49,500 was sent from ACC1 to ACC2 at TXN2, and then back to ACC1.", False),
])
def test_payment_direction(claim, ok):
    problems = ex.check(f"This account needs review because of a loop pattern. {claim}", EVIDENCE)
    assert (problems == []) == ok, problems


def test_own_payments_come_first():
    txns = {**TXNS, "TXN0": dict(TXNS["TXN1"], sender_id="ACC8", receiver_id="ACC9")}
    score = Score(50, "medium", [dict(SCORE.factors[0], txn_ids=["TXN0", "TXN1"])])
    assert [t["txn_id"] for t in ex.build_evidence("ACC1", score, txns, [])["transactions"]] == ["TXN1", "TXN0"]


def test_rule_based_text_passes_its_own_check():
    assert ex.check(ex.rule_based(EVIDENCE), EVIDENCE) == []


def test_fallbacks_and_cache(monkeypatch):
    assert ex.explain(EVIDENCE, provider="none")["source"] == "rules"

    def broken(_):
        raise ConnectionError("down")
    monkeypatch.setitem(ex.PROVIDERS, "ollama", broken)
    assert ex.explain(EVIDENCE, provider="ollama")["source"] == "rules"

    calls = []
    monkeypatch.setitem(ex.PROVIDERS, "ollama", lambda p: calls.append(p) or "Send TXN99 to the police now. " * 5)
    r = ex.explain(EVIDENCE, provider="ollama")
    assert r["source"] == "rules" and "TXN99" not in r["text"] and len(calls) == 2

    store = Store(":memory:")
    calls.clear()
    monkeypatch.setitem(ex.PROVIDERS, "ollama", lambda p: calls.append(p) or GOOD)
    assert ex.explain(EVIDENCE, store, "ollama")["source"] == "ollama"
    assert ex.explain(EVIDENCE, store, "ollama")["cached"] and len(calls) == 1
