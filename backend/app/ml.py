"""Isolation Forest over simple behaviour features. Unsupervised: no labels are used."""
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest

from .data import Dataset
from .detection import Signal

FEATURES = {
    "daily_count": "payments per active day",
    "avg_amount": "average payment",
    "total_in": "total received",
    "total_out": "total sent",
    "unique_counterparties": "number of different people paid or paying",
    "burst_ratio": "share of activity on the busiest day",
}


def features(ds: Dataset, subjects) -> pd.DataFrame:
    """One row per individual account. Salary is left out so that payday is not an anomaly."""
    t = ds.txns[(ds.txns["status"] == "SUCCESS") & (ds.txns["txn_type"] != "B2P")]
    day = t["ts"] // 86400
    cols = ["account", "other", "amount", "day", "sent"]
    sent = pd.DataFrame(dict(zip(cols, (t["sender_id"], t["receiver_id"], t["amount"], day, True))))
    got = pd.DataFrame(dict(zip(cols, (t["receiver_id"], t["sender_id"], t["amount"], day, False))))
    both = pd.concat([sent, got], ignore_index=True)
    both = both[both["account"].isin(subjects)]
    g = both.groupby("account")
    per_day = both.groupby(["account", "day"]).size()
    out = pd.DataFrame({
        "daily_count": g.size() / g["day"].nunique(),
        "avg_amount": g["amount"].mean(),
        "total_in": both[~both["sent"]].groupby("account")["amount"].sum(),
        "total_out": both[both["sent"]].groupby("account")["amount"].sum(),
        "unique_counterparties": g["other"].nunique(),
        "burst_ratio": per_day.groupby("account").max() / g.size(),
    }).fillna(0.0)
    return out[list(FEATURES)].sort_index()


def anomaly_signals(ds: Dataset, subjects, cfg) -> dict[str, Signal]:
    x = features(ds, subjects)
    if not cfg["enabled"] or len(x) < 50:
        return {}
    logged = np.log1p(x[["daily_count", "avg_amount", "total_in", "total_out", "unique_counterparties"]])
    logged["burst_ratio"] = x["burst_ratio"]
    model = IsolationForest(n_estimators=cfg["trees"], random_state=cfg["seed"]).fit(logged)
    rank = pd.Series(-model.score_samples(logged), index=x.index).rank(pct=True)
    z = (logged - logged.median()) / logged.std().replace(0, 1)
    start = cfg["from_percentile"] / 100
    out = {}
    for a, r in rank[rank > start].items():
        top = z.loc[a].abs().idxmax()
        way = "high" if z.at[a, top] > 0 else "low"
        out[a] = Signal(round(float((r - start) / (1 - start)), 4),
                        f"More unusual than {min(int(r * 100), 99)}% of accounts; stands out for {way} {FEATURES[top]}")
    return out
