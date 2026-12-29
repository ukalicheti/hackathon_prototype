import pytest

from app.detection import detect, inr
from app.evaluate import evaluate_folder
from app.scoring import analyse, load_risk_config

CFG = load_risk_config()


def signals(ds, factor):
    return detect(ds, CFG["detection"]).signals.get(factor, {})


def test_inr_grouping():
    assert [inr(x) for x in (5, 999, 1000, 123456, 12345678)] == ["₹5", "₹999", "₹1,000", "₹1,23,456", "₹1,23,45,678"]


def test_chain_flags_receivers_not_the_victim(make):
    ds = make([("V", "A", 50000, 0), ("A", "B", 49000, 20), ("B", "C", 48000, 45), ("C", "D", 47000, 80)])
    trail = signals(ds, "money_trail")
    assert set(trail) == {"A", "B", "C", "D"}
    assert trail["D"].strength < trail["B"].strength
    assert "V" not in signals(ds, "pass_through")
    assert trail["B"].txn_ids == ["TXN000", "TXN001", "TXN002", "TXN003"]


def test_slow_or_reversed_payments_are_not_a_trail(make):
    slow = make([("V", "A", 50000, 0), ("A", "B", 49000, 2000), ("B", "C", 48000, 4000)])
    backwards = make([("B", "C", 48000, 0), ("A", "B", 49000, 20), ("V", "A", 50000, 40)])
    assert not signals(slow, "money_trail") and not signals(backwards, "money_trail")


def test_cycle_but_not_bill_split_or_refund(make):
    loop = make([("A", "B", 50000, 0), ("B", "C", 49500, 30), ("C", "A", 49000, 60)])
    assert set(signals(loop, "cycle")) == {"A", "B", "C"}
    friends = make([("A", "B", 700, 0), ("B", "C", 450, 900), ("C", "A", 1200, 2500)])
    refund = make([("A", "B", 50000, 0), ("B", "A", 50000, 30)])
    assert not signals(friends, "cycle") and not signals(refund, "cycle")


def test_fan_in_needs_money_to_move_on(make):
    pay = [(f"P{i}", "X", 9000, i * 10) for i in range(9)]
    assert not signals(make(pay), "fan_in_out")                       # a landlord keeps the rent
    out = [("X", f"M{i}", 14000, 120 + i) for i in range(6)]
    assert signals(make(pay + out), "fan_in_out")["X"].strength > 0.9


def test_salary_then_rent_is_not_pass_through(make):
    ds = make([("EMP", "T", 50000, 0, {"txn_type": "B2P"}), ("T", "L", 45000, 60)], kinds={"EMP": "business"})
    assert not signals(ds, "pass_through")


def test_merchants_are_not_scored_and_failed_payments_ignored(make):
    ds = make([("V", "A", 50000, 0, {"status": "FAILED"}), ("A", "SHOP", 49000, 20, {"txn_type": "P2M"})],
              kinds={"SHOP": "merchant"})
    d = detect(ds, CFG["detection"])
    assert "SHOP" not in d.subjects and not d.signals


def test_shared_device_levels(make):
    ds = make([("A", "Z", 10, 0)], devices={"A": "D1", "B": "D1", "C": "D1", "D": "D1", "E": "D2", "F": "D2"})
    s = signals(ds, "shared_devices")
    assert s["A"].strength == 1.0 and s["E"].strength == 0.1


def test_money_abroad_needs_recent_inflow(make):
    ds = make([("P", "A", 40000, 0), ("A", "X", 39000, 60, {"country": "KH"}), ("Q", "Y", 40000, 0, {"country": "SG"})])
    s = signals(ds, "cross_border")
    assert s["A"].strength == 0.5 and "Q" not in s         # halved: one person in, one person out


def abroad(sender, receiver):
    return {"sender_country": sender, "country": receiver}


@pytest.mark.parametrize("country", ["SG", "KH"])
def test_country_alone_adds_nothing(make, country):
    """Ordinary remittances both ways, to a listed country and an unlisted one."""
    ds = make([("A", "REL", 40000, 0, abroad("IN", country)), ("REL2", "B", 60000, 0, abroad(country, "IN")),
               ("B", "SIS", 20000, 300)])
    _, _, scores = analyse(ds)
    assert not signals(ds, "cross_border") and not signals(ds, "cross_border_in")
    assert all(s.band == "low" for s in scores.values())


def test_behaviour_outweighs_country(make):
    relay = [("P", "A", 40000, 0), ("A", "X", 39000, 60)]
    strength = {c: signals(make([relay[0], (*relay[1], abroad("IN", c))]), "cross_border")["A"].strength
                for c in ("SG", "KH")}
    assert strength["SG"] >= 0.4 and 0 < strength["KH"] - strength["SG"] <= 0.15 + 1e-6


def test_one_genuine_forwarded_remittance_is_not_high_risk(make):
    everyday = [(f"N{i}", f"N{(i * 7 + 1) % 80}", 500 + i * 13, i * 400) for i in range(80)]
    _, _, one = analyse(make(everyday + [("F", "A", 90000, 0, abroad("AE", "IN")), ("A", "B", 88000, 120)]))
    assert one["A"].band != "high" and one["B"].band == "low"
    many = [(f"F{i}", "A", 30000, i * 5, abroad("AE", "IN")) for i in range(3)]
    many += [("A", f"M{i}", 29000, 60 + i) for i in range(3)]
    _, _, relay = analyse(make(everyday + many))
    assert relay["A"].score > one["A"].score


def test_incoming_money_moved_on_quickly(make):
    fast = make([("F", "A", 90000, 0, abroad("AE", "IN")), ("A", "B", 45000, 40), ("A", "C", 43000, 55)])
    slow = make([("F", "A", 90000, 0, abroad("AE", "IN")), ("A", "B", 45000, 6000), ("A", "C", 43000, 6010)])
    assert signals(fast, "cross_border_in")["A"].strength > 0.8
    assert not signals(slow, "cross_border_in")


def test_trail_continues_between_foreign_accounts(make):
    ds = make([("V", "A", 80000, 0), ("A", "F1", 78000, 60, abroad("IN", "KH")),
               ("F1", "F2", 76000, 400, abroad("KH", "TH")), ("F2", "F3", 74000, 800, abroad("TH", "TH"))])
    trail = signals(ds, "money_trail")
    assert {"A", "F1", "F2"} <= set(trail) and "V" not in trail
    assert "crossing IN → KH → TH" in trail["F1"].reason
    assert "F1" in signals(ds, "cross_border") and "F1" in signals(ds, "cross_border_in")


def test_cross_border_cycle(make):
    # hops are 5 hours apart: too slow for a domestic loop, normal for one that crosses borders
    loop = [("A", "F1", 80000, 0), ("F1", "F2", 78000, 300), ("F2", "A", 76000, 600)]
    codes = [("IN", "SG"), ("SG", "TH"), ("TH", "IN")]
    found = signals(make([(*p, abroad(*c)) for p, c in zip(loop, codes)]), "cycle")
    assert set(found) == {"A", "F1", "F2"} and "IN → SG → TH → IN" in found["A"].reason
    assert not signals(make(loop), "cycle")


def test_genuine_payments_abroad_are_not_a_cycle_or_trail(make):
    ds = make([("A", "REL", 30000, 0, abroad("IN", "SG")), ("REL", "SHOP", 1200, 90, {**abroad("SG", "SG"),
               "txn_type": "P2M"}), ("REL", "A", 5000, 400, abroad("SG", "IN"))], kinds={"SHOP": "merchant"})
    assert not signals(ds, "cycle") and not signals(ds, "money_trail")


DAY = 24 * 60
CHAIN = [("A", "B", 50000, 40 * DAY), ("B", "C", 49000, 40 * DAY + 5), ("C", "D", 49000, 40 * DAY + 10)]


def earlier(minutes, amount=500):
    """A small payment between each pair of the chain, `minutes` after the start."""
    return [(s, r, amount, minutes + i) for i, (s, r, *_) in enumerate(CHAIN)]


def test_friends_who_paid_each_other_before_score_lower(make):
    # other people's payments, so that the amount itself is not unusual
    others = [(f"N{i}", f"N{(i * 7 + 1) % 80}", 500 + i * 1000, i * 400) for i in range(80)]
    _, _, strangers = analyse(make(others + CHAIN))
    _, _, friends = analyse(make(others + earlier(0) + CHAIN))
    assert strangers["B"].band == "medium" and friends["B"].band == friends["C"].band == "low"
    trail = next(f for f in friends["B"].factors if f["key"] == "money_trail")
    assert "3 of the 3 payments were between people who had paid each other before" in trail["reason"]


def test_history_must_be_older_and_not_a_token_amount(make):
    plain = signals(make(CHAIN), "money_trail")["B"].strength
    for ds in (make(earlier(39 * DAY + 60) + CHAIN), make(earlier(0, amount=1) + CHAIN)):
        assert signals(ds, "money_trail")["B"].strength == plain


def relays(days, new_people=True):
    """B gets money and passes it to C on each of the days."""
    return [p for i, d in enumerate(days) for p in
            ((f"V{i}" if new_people else "V", "B", 30000, d * DAY), ("B", "C", 29000, d * DAY + 20))]


def test_repeated_relays_for_new_people(make):
    assert not signals(make(relays([1])), "repeat_relay")
    assert not signals(make(relays([1, 5, 9], new_people=False)), "repeat_relay")      # the same relative each time
    two, three = (signals(make(relays(d)), "repeat_relay")["B"].strength for d in ([1, 5], [1, 5, 9]))
    assert 0 < two < three == 1.0
    _, _, once = analyse(make(relays([1])))
    _, _, often = analyse(make(relays([1, 5, 9])))
    assert often["B"].score > once["B"].score


def test_small_everyday_amounts_are_not_repeated_relays(make):
    ds = make([(f"V{d}", "B", 3000, d * DAY) for d in (1, 5, 9)] + [("B", "C", 2900, d * DAY + 20) for d in (1, 5, 9)])
    assert not signals(ds, "repeat_relay")


def test_one_busy_day_is_one_occasion(make):
    ds = make([("V0", "B", 30000, 0), ("V1", "B", 30000, 30), ("B", "C", 59000, 60)])
    assert not signals(ds, "repeat_relay")


def test_accomplices_get_no_reduction_for_knowing_each_other(make):
    ds = make(relays([1, 5, 9]) + [("C", "D", 28500, d * DAY + 40) for d in (1, 5, 9)])
    assert "paid each other before" not in signals(ds, "money_trail")["C"].reason


def test_risk_spreads_downstream_only(make):
    ds = make([("V", "A", 50000, 0), ("A", "B", 49000, 20), ("B", "C", 48000, 45), ("C", "A", 47500, 80),
               ("A", "END", 20000, 900)])
    _, _, scores = analyse(ds)
    keys = {a: {f["key"] for f in s.factors} for a, s in scores.items()}
    assert "proximity" in keys["END"] and scores["V"].score == 0


def test_score_parts_add_up(dataset):
    _, _, scores = analyse(dataset)
    for s in scores.values():
        assert 0 <= s.score <= 100
        assert sum(f["points"] for f in s.factors) == pytest.approx(s.score, abs=0.6)


def test_quality_on_generated_data(data_dir):
    r = evaluate_folder(data_dir)
    assert r["high_or_above"]["precision"] >= 0.9
    assert r["high_or_above"]["recall"] >= 0.75
    assert r["top_20_precision"] >= 0.9
    assert "high" not in r["victims_by_band"]
    for name, result in r["cases_with_a_high_risk_account"].items():
        caught, total = map(int, result.split(" of "))
        assert caught == total, name
    for name, result in r["lookalikes_flagged"].items():
        flagged, total = map(int, result.split(" of "))
        # these two look like mules when the people have no history together: some reach medium, never high
        assert flagged <= (0.5 if name in ("remittance_forwarders", "friend_chains") else 0.1) * total, name
    assert "high" not in r["bands_by_role"]["normal"]
