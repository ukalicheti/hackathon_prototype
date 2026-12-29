"""Measure detection against ground truth. This is the only module that reads labels.

    python -m app.evaluate                                  # data/ and its labels
    python -m app.evaluate --data-dir some/folder
    python -m app.evaluate --file HI-Small_Trans.csv --adapter ibm_aml --sample 5000
"""
import argparse
import json
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from .config import settings
from .data import join_columns, load_dataset, load_with_adapter
from .scoring import analyse, load_risk_config, score_accounts


def metrics(scores, fraud, bands):
    """`fraud` is the set of truly fraudulent accounts among those scored."""
    s = pd.Series({a: v.score for a, v in scores.items()}).sort_values(ascending=False, kind="stable")
    truth = s.index.isin(fraud)
    out = {"accounts_scored": len(s), "fraud_accounts": int(truth.sum()),
           "fraud_rate": round(float(truth.mean()), 4)}
    for name in ("high", "medium"):
        flagged = (s >= bands[name]).to_numpy()
        hits = int((flagged & truth).sum())
        out[f"{name}_or_above"] = {
            "flagged": int(flagged.sum()), "correct": hits,
            "precision": round(hits / flagged.sum(), 3) if flagged.any() else None,
            "recall": round(hits / truth.sum(), 3) if truth.any() else None}
    k = min(20, len(s))
    out["top_20_precision"] = round(float(truth[:k].mean()), 3)
    n = int(truth.sum())
    out["precision_at_fraud_count"] = round(float(truth[:n].mean()), 3) if n else None
    # average precision, the area under the precision-recall curve
    hits = truth.cumsum()
    ranks = np.arange(1, len(s) + 1)
    out["average_precision"] = round(float((hits / ranks)[truth].mean()), 3) if n else None
    return out


def evaluate_folder(data_dir: Path):
    ds, cfg = load_dataset(data_dir), load_risk_config()
    detection, ml, scores = analyse(ds, cfg)
    labels = pd.read_csv(Path(data_dir) / "labels" / "account_labels.csv", keep_default_na=False)
    labels["score"] = labels["account_id"].map({a: s.score for a, s in scores.items()})
    labels["band"] = labels["account_id"].map({a: s.band for a, s in scores.items()})
    fraud = set(labels.loc[labels["is_fraud_account"] == 1, "account_id"])
    report = metrics(scores, fraud, cfg["bands"])

    lab = labels.dropna(subset=["band"])
    report["bands_by_role"] = {r: g["band"].value_counts().to_dict() for r, g in lab.groupby("role")}
    report["victims_by_band"] = lab[lab["was_victim"] == 1]["band"].value_counts().to_dict()

    tl = pd.read_csv(Path(data_dir) / "labels" / "transaction_labels.csv", keep_default_na=False)
    txns = ds.txns.merge(tl, on="txn_id")
    by_id = lab.set_index("account_id")["band"]
    lookalikes = {
        "landlords": set(txns.loc[txns["pattern"] == "rent", "receiver_id"]),
        "bill_split": set(txns.loc[txns["pattern"] == "bill_split", "sender_id"]),
        "remitters": set(txns.loc[txns["pattern"] == "remittance", "sender_id"]),
        "remittance_receivers": set(txns.loc[txns["pattern"] == "remittance_in", "receiver_id"]),
        "remittance_forwarders": set(txns.loc[txns["pattern"] == "remittance_forwarded", "sender_id"]),
        "freelancers": set(txns.loc[txns["pattern"] == "freelance_in", "receiver_id"]),
        "tourists_and_travellers": set(txns.loc[txns["pattern"].isin(["tourist", "travel"]), "sender_id"]),
        # the first sender only paid out, so the people under test are those who received
        "friend_chains": set(txns.loc[txns["pattern"] == "friend_chain", "receiver_id"]),
        "people_abroad": set(txns.loc[txns["pattern"].isin(["foreign_p2p", "foreign_p2m"]), "sender_id"]),
    }
    report["lookalikes_flagged"] = {
        k: f"{int((by_id.reindex(sorted(v - fraud)).isin(['high', 'medium'])).sum())} of {len(v - fraud)}"
        for k, v in lookalikes.items()}

    pattern = tl[tl["case_id"] != ""].drop_duplicates("case_id").set_index("case_id")["pattern"]
    caught, cases = {}, {}
    for _, row in lab[lab["is_fraud_account"] == 1].iterrows():
        for case in row["fraud_case_ids"].split(";"):
            cases[case] = pattern[case]
            if row["band"] == "high":
                caught[case] = True
    report["cases_with_a_high_risk_account"] = {
        p: f"{sum(1 for c in caught if cases[c] == p)} of {sum(1 for v in cases.values() if v == p)}"
        for p in sorted(set(cases.values()))}

    no_ml = metrics(score_accounts(detection, {}, ds.complaints.to_dict("records"), cfg), fraud, cfg["bands"])
    keys = ("average_precision", "precision_at_fraud_count", "high_or_above", "medium_or_above")
    report["without_ml"] = {k: no_ml[k] for k in keys}
    no_rep = metrics(score_accounts(detection, ml, [], cfg), fraud, cfg["bands"])
    report["without_complaints"] = {k: no_rep[k] for k in keys}
    return report


def sample_accounts(path: Path, adapter: str, n: int, seed: int, out: Path):
    """Cut a large file down without looking at labels: pick `n` accounts at random, then keep every
    payment touching them or anyone they deal with, so their surroundings stay complete."""
    spec = yaml.safe_load((settings.config_dir / "adapters.yaml").read_text(encoding="utf-8"))[adapter]["columns"]

    def chunks():
        for c in pd.read_csv(path, dtype=str, keep_default_na=False, chunksize=500_000):
            s, r = (join_columns(c, [k] if isinstance(k, str) else k)
                    for k in (spec["sender_id"], spec["receiver_id"]))
            other = (s != r).to_numpy()
            yield c[other], s[other], r[other]

    everyone = set()
    for _, s, r in chunks():
        everyone.update(s.unique(), r.unique())
    picked = set(np.random.default_rng(seed).choice(sorted(everyone), min(n, len(everyone)), replace=False))
    keep = set(picked)
    for _, s, r in chunks():
        keep.update(r[s.isin(picked)], s[r.isin(picked)])
    for i, (c, s, r) in enumerate(chunks()):
        c[(s.isin(keep) | r.isin(keep)).to_numpy()].rename(columns={"Account.1": "Account"}).to_csv(
            out, mode="a", header=i == 0, index=False)
    return picked


def evaluate_external(path: Path, adapter: str, rows=None, sample=None, seed=42):
    picked = None
    if sample:
        with tempfile.TemporaryDirectory() as tmp:
            cut = Path(tmp) / "sample.csv"
            picked = sample_accounts(path, adapter, sample, seed, cut)
            ds, labels = load_with_adapter(cut, adapter)
    else:
        ds, labels = load_with_adapter(path, adapter, rows)
    if labels is None:
        raise SystemExit("This adapter has no label column, so there is nothing to evaluate against.")
    cfg = load_risk_config()
    _, _, scores = analyse(ds, cfg)
    t = ds.txns
    bad = t[t["txn_id"].map(labels) == 1]
    if picked is not None:      # the neighbours are context only, so they are not measured
        scores = {a: s for a, s in scores.items() if a in picked}
    fraud = (set(bad["sender_id"]) | set(bad["receiver_id"])) & set(scores)
    report = {"file": Path(path).name, "adapter": adapter, "transactions": len(t),
              "laundering_transactions": len(bad), "period": [str(t["timestamp"].min()), str(t["timestamp"].max())]}
    report.update(metrics(scores, fraud, cfg["bands"]))
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", type=Path, default=settings.data_dir)
    ap.add_argument("--file", type=Path, help="external transactions file")
    ap.add_argument("--adapter", default="ibm_aml")
    ap.add_argument("--rows", type=int, help="read only the first N rows of --file")
    ap.add_argument("--sample", type=int, help="measure on this many random accounts of --file")
    ap.add_argument("--seed", type=int, default=42, help="seed for --sample")
    a = ap.parse_args()
    report = evaluate_external(a.file, a.adapter, a.rows, a.sample, a.seed) if a.file else evaluate_folder(a.data_dir)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
