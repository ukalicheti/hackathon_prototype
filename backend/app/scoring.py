"""Combine detector signals into a 0-100 investigation score with a per-factor breakdown."""
import math
from collections import defaultdict
from dataclasses import dataclass

import yaml

from .config import settings
from .data import Dataset
from .detection import Detection, Signal, detect, inr, step_strength
from .ml import anomaly_signals

LABELS = {
    "pass_through": "Quick pass-through", "repeat_relay": "Repeated relay for new people", "money_trail": "Money trail", "cycle": "Circular flow",
    "fan_in_out": "Fan-in / fan-out", "shared_devices": "Shared device", "cross_border": "Quick transfer abroad",
    "cross_border_in": "Money from abroad moved on",
    "complaints": "Complaints", "proximity": "Received from risky accounts", "burst": "Burst of activity",
    "unusual_amount": "Unusual amount", "ml_anomaly": "ML anomaly",
}


def load_risk_config():
    cfg = yaml.safe_load((settings.config_dir / "risk.yaml").read_text(encoding="utf-8"))
    if set(cfg["weights"]) != set(LABELS):
        raise ValueError(f"risk.yaml weights must be exactly: {', '.join(LABELS)}")
    if not all(0 <= w < 1 for w in cfg["weights"].values()):
        raise ValueError("risk.yaml weights must be at least 0 and below 1")
    if not 0 < cfg["bands"]["medium"] < cfg["bands"]["high"] <= 100:
        raise ValueError("risk.yaml bands must satisfy 0 < medium < high <= 100")
    return cfg


@dataclass
class Score:
    score: float
    band: str
    factors: list[dict]      # key, label, points, strength, reason, txn_ids; largest first


def _risk(signals, weights, account):
    """Noisy-OR of all factors, 0 to 1."""
    keep = 1.0
    for factor, by_account in signals.items():
        if account in by_account:
            keep *= 1 - weights[factor] * by_account[account].strength
    return 1 - keep


def complaint_signals(complaints, subjects, cfg):
    people, txns = defaultdict(set), defaultdict(list)
    for c in complaints:
        people[c["reported_account_id"]].add(c["complainant_id"])
        if c.get("txn_id"):
            txns[c["reported_account_id"]].append(c["txn_id"])
    out = {}
    for a, who in people.items():
        if a in subjects:
            n = len(who)
            out[a] = Signal(step_strength(cfg["complaints"]["strength"], n),
                            f"Reported by {n} {'person' if n == 1 else 'different people'}", txns[a])
    return out


def proximity_signals(detection: Detection, base, cfg):
    """Risk flows only downstream, from a risky sender to whoever received the money. Senders get
    nothing, because the people paying a mule are usually its victims."""
    c = cfg["proximity"]
    received, edges = defaultdict(float), defaultdict(lambda: [0.0, []])
    for t in detection.transfers:
        received[t.receiver] += t.amount
        e = edges[(t.sender, t.receiver)]
        e[0] += t.amount
        e[1] += t.txn_ids
    current, best = dict(base), {}
    for _ in range(c["rounds"]):
        update = {}
        for (s, r), (amount, ids) in edges.items():
            risk = current.get(s, 0.0)
            if r not in detection.subjects or risk < c["min_source_risk"] or amount < c["min_amount"]:
                continue
            strength = risk * c["decay"] * (amount / received[r]) * min(1.0, amount / c["full_amount"])
            if strength > best.get(r, (0,))[0] + 1e-9:
                best[r] = update[r] = (strength, s, amount, ids)
        if not update:
            break
        for r, (strength, *_rest) in update.items():
            current[r] = max(current.get(r, 0.0), strength)
    return {r: Signal(round(v, 4), f"Received {inr(amount)} from {s}, an account with strong risk signals", ids[:40])
            for r, (v, s, amount, ids) in best.items()}


def score_accounts(detection: Detection, ml, complaints, cfg) -> dict[str, Score]:
    weights, bands = cfg["weights"], cfg["bands"]
    signals = dict(detection.signals)
    signals["complaints"] = complaint_signals(complaints, detection.subjects, cfg["detection"])
    base = {a: _risk(signals, weights, a) for a in detection.subjects}
    signals["proximity"] = proximity_signals(detection, base, cfg["detection"])
    signals["ml_anomaly"] = ml

    out = {}
    for a in detection.subjects:
        score = round(100 * _risk(signals, weights, a), 1)
        # share the score between factors in proportion to their effect
        parts = [(f, s[a], -math.log(1 - weights[f] * s[a].strength)) for f, s in signals.items() if a in s]
        total = sum(p for *_, p in parts) or 1.0
        factors = [dict(key=f, label=LABELS[f], points=round(score * p / total, 1), strength=sig.strength,
                        reason=sig.reason, txn_ids=sig.txn_ids) for f, sig, p in parts if p > 0]
        factors.sort(key=lambda x: -x["points"])
        band = "high" if score >= bands["high"] else "medium" if score >= bands["medium"] else "low"
        out[a] = Score(score, band, factors)
    return out


def analyse(ds: Dataset, cfg=None):
    """Full run on one dataset. Returns (detection, ml signals, scores)."""
    cfg = cfg or load_risk_config()
    detection = detect(ds, cfg["detection"])
    ml = anomaly_signals(ds, detection.subjects, cfg["ml"])
    return detection, ml, score_accounts(detection, ml, ds.complaints.to_dict("records"), cfg)
