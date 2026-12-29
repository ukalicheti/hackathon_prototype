"""Holds the analysed dataset in memory and coordinates updates."""
import importlib.util
import json
import shutil
import tempfile
import threading
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path


from .config import ROOT, settings
from .data import Dataset, load_dataset
from .detection import Detection, detect, device_groups
from .explain import build_evidence, explain, rule_based
from .graph_store import Graph
from .ml import anomaly_signals
from .scoring import LABELS, Score, load_risk_config, score_accounts
from .store import Store, now

DATA_FILES = ["accounts.csv", "transactions.csv", "complaints.csv", "summary.json",
              "labels/account_labels.csv", "labels/transaction_labels.csv", "labels/complaint_labels.csv"]
STATUSES = ("new", "under_review", "confirmed_suspicious", "cleared")


class NotFound(LookupError):
    pass


class Conflict(ValueError):
    pass


def mask_vpa(vpa):
    """u001234@oksbi -> u0***34@oksbi"""
    name, _, bank = vpa.partition("@")
    masked = f"{name[:2]}***{name[-2:]}" if len(name) > 4 else "***"
    return f"{masked}@{bank}" if bank else masked


@dataclass
class State:
    """Everything derived from one dataset. Replaced as a whole, so readers never see a mix."""
    ds: Dataset
    cfg: dict
    detection: Detection
    ml: dict
    complaints: list
    scores: dict[str, Score]
    graph: Graph
    txns: dict           # txn_id -> row
    by_account: dict     # account_id -> rows, oldest first
    accounts: dict       # account_id -> row
    devices: dict


class Service:
    def __init__(self, data_dir: Path | None = None, use_neo4j=True, db_path=None):
        self.data_dir = Path(data_dir or settings.data_dir)
        self.use_neo4j = use_neo4j
        self.write_lock = threading.RLock()
        self.store = Store(db_path or self.data_dir / "app.db")
        self.state: State | None = None

    # ---------- building ----------
    def refresh(self):
        with self.write_lock:
            ds, cfg = load_dataset(self.data_dir), load_risk_config()
            detection = detect(ds, cfg["detection"])
            ml = anomaly_signals(ds, detection.subjects, cfg["ml"])
            txns, by_account = {}, defaultdict(list)
            for r in ds.txns.to_dict("records"):
                txns[r["txn_id"]] = r
                by_account[r["sender_id"]].append(r)
                by_account[r["receiver_id"]].append(r)
            complaints = self._complaints(ds)
            graph = Graph(ds, cfg["detection"]["cash_out_categories"], self.use_neo4j)
            old = self.state
            state = State(ds, cfg, detection, ml, complaints, score_accounts(detection, ml, complaints, cfg), graph,
                          txns, dict(by_account), ds.accounts.to_dict("index"), device_groups(ds))
            graph.set_scores(state.scores)
            self.state = state
            if old:
                old.graph.close()

    def close(self):
        if self.state:
            self.state.graph.close()
        self.store.close()

    def _complaints(self, ds):
        base = [dict(c, filed_at=c["filed_at"].isoformat(), description="", source="dataset")
                for c in ds.complaints.to_dict("records")]
        return base + self.store.complaints(ds.dataset_id)

    def _account(self, account_id):
        if account_id not in self.state.accounts:
            raise NotFound(f"No account {account_id}")
        return self.state.accounts[account_id]

    # ---------- views ----------
    def card(self, account_id, cases=None):
        """Short summary used in lists and on graph nodes."""
        st = self.state
        a, s = st.accounts[account_id], st.scores.get(account_id)
        cases = self.store.cases(st.ds.dataset_id) if cases is None else cases
        return {
            "account_id": account_id, "vpa": mask_vpa(a["vpa"]), "account_type": a["account_type"],
            "bank": a["bank"], "city": a["city"], "country": a["country"],
            "score": s.score if s else None, "band": s.band if s else "not_scored",
            "top_factor": s.factors[0]["label"] if s and s.factors else None,
            "status": cases[account_id]["status"] if account_id in cases else "new",
        }

    def stats(self):
        st = self.state
        bands = Counter(s.band for s in st.scores.values())
        flagged = {a for a, s in st.scores.items() if s.band != "low"}
        high = {a for a, s in st.scores.items() if s.band == "high"}
        histogram = [0] * 10
        for s in st.scores.values():
            histogram[min(int(s.score // 10), 9)] += 1
        factors = Counter(f["label"] for a in flagged for f in st.scores[a].factors)
        t = st.ds.txns
        ok = t[t["status"] == "SUCCESS"]
        into_high = ok[ok["receiver_id"].isin(high) & ~ok["sender_id"].isin(high)]
        cases = self.store.cases(st.ds.dataset_id)
        return {
            "dataset_id": st.ds.dataset_id, "accounts": len(st.accounts), "accounts_scored": len(st.scores),
            "transactions": len(t), "from": str(t["timestamp"].min()), "to": str(t["timestamp"].max()),
            "bands": {b: bands.get(b, 0) for b in ("high", "medium", "low")},
            "band_limits": st.cfg["bands"],
            "histogram": [{"range": f"{i * 10}-{i * 10 + 10}", "accounts": n} for i, n in enumerate(histogram)],
            "factors": [{"label": LABELS[k], "accounts": factors.get(LABELS[k], 0)} for k in LABELS],
            "amount_into_high_risk": round(float(into_high["amount"].sum()), 2),
            "international": {f: {"transactions": int((ok["flow"] == f).sum()),
                                  "amount": round(float(ok.loc[ok["flow"] == f, "amount"].sum()), 2)}
                              for f in ("incoming", "outgoing", "abroad")},
            "complaints": len(st.complaints),
            "cases": {s: sum(c["status"] == s for c in cases.values()) for s in STATUSES if s != "new"},
            "graph_backend": st.graph.backend,
        }

    def alerts(self, band=None, status=None, factor=None, q=None, offset=0, limit=50):
        st = self.state
        cases = self.store.cases(st.ds.dataset_id)
        q = (q or "").strip().lower()
        rows = []
        for a, s in st.scores.items():
            if band and s.band != band or not band and s.band == "low":
                continue
            if status and (cases[a]["status"] if a in cases else "new") != status:
                continue
            if factor and factor not in (f["key"] for f in s.factors):
                continue
            if q and q not in a.lower() and q not in st.accounts[a]["vpa"].lower():
                continue
            rows.append((-s.score, a))
        rows.sort()
        return {"total": len(rows), "items": [self.card(a, cases) for _, a in rows[offset:offset + limit]]}

    def search(self, q, limit=20):
        cases = self.store.cases(self.state.ds.dataset_id)
        return [self.card(a, cases) for a in self.state.graph.search(q.strip(), limit) if a in self.state.accounts]

    def account(self, account_id):
        st = self.state
        a = self._account(account_id)
        s = st.scores.get(account_id)
        cases = self.store.cases(st.ds.dataset_id)
        rows = [t for t in st.by_account.get(account_id, []) if t["status"] == "SUCCESS"]
        out = [t for t in rows if t["sender_id"] == account_id]
        into = [t for t in rows if t["receiver_id"] == account_id]
        peers = sorted(st.devices.get(a["device_id"], set()) - {account_id})
        return {
            **self.card(account_id, cases),
            "created_at": str(a["created_at"].date()), "kyc_level": a["kyc_level"], "device_id": a["device_id"],
            "merchant_category": a["merchant_category"],
            "factors": s.factors if s else [],
            "summary": rule_based(self._evidence(account_id)) if s else
            "Merchants and businesses are not scored. They appear here only as counterparties.",
            "total_in": round(sum(t["amount"] for t in into), 2), "count_in": len(into),
            "total_out": round(sum(t["amount"] for t in out), 2), "count_out": len(out),
            "same_device": [self.card(p, cases) for p in peers[:20]],
            "complaints": [c for c in st.complaints if c["reported_account_id"] == account_id],
            "case": cases.get(account_id),
        }

    def transactions(self, account_id, direction=None, evidence_only=False, offset=0, limit=50):
        st = self.state
        self._account(account_id)
        s = st.scores.get(account_id)
        flagged = {t for f in s.factors for t in f["txn_ids"]} if s else set()
        rows = []
        for t in reversed(st.by_account.get(account_id, [])):
            sent = t["sender_id"] == account_id
            if direction and (direction == "out") != sent or evidence_only and t["txn_id"] not in flagged:
                continue
            other = t["receiver_id"] if sent else t["sender_id"]
            o = st.scores.get(other)
            rows.append({
                "txn_id": t["txn_id"], "timestamp": t["timestamp"].isoformat(), "direction": "out" if sent else "in",
                "counterparty": other, "counterparty_vpa": mask_vpa(st.accounts[other]["vpa"]),
                "counterparty_band": o.band if o else "not_scored", "amount": t["amount"], "txn_type": t["txn_type"],
                "status": t["status"], "country": t["country"], "sender_country": t["sender_country"],
                "flow": t["flow"], "currency": t["currency"],
                "foreign_amount": t["foreign_amount"], "is_evidence": t["txn_id"] in flagged})
        return {"total": len(rows), "items": rows[offset:offset + limit]}

    def graph(self, account_id, depth=1, limit=60):
        st = self.state
        self._account(account_id)
        def expandable(a):
            return st.accounts[a]["account_type"] == "individual"
        nodes, edges = st.graph.neighbourhood(account_id, depth, limit, expandable)
        cases = self.store.cases(st.ds.dataset_id)
        return {"center": account_id, "backend": st.graph.backend, "truncated": len(edges) >= limit,
                "nodes": [self.card(n, cases) for n in nodes], "edges": edges}

    def trail(self, account_id, direction="forward", max_hops=6, window_hours=24):
        st = self.state
        self._account(account_id)
        rows, column = {}, {account_id: 0}
        for forward in (True, False):
            if direction == ("backward" if forward else "forward"):
                continue
            for r in sorted(st.graph.trail(account_id, forward, max_hops, window_hours), key=lambda r: r["hop"]):
                # columns count hops from this account: negative is where money came from
                step = r["hop"] if forward else -r["hop"]
                column.setdefault(r["receiver_id" if forward else "sender_id"], step)
                rows.setdefault(r["txn_id"], dict(r, hop=step))
        rows = sorted(rows.values(), key=lambda r: (r["ts"], r["txn_id"]))
        cases = self.store.cases(st.ds.dataset_id)
        ids = sorted({account_id} | {r[k] for r in rows for k in ("sender_id", "receiver_id")})
        for r in rows:
            t = st.txns[r["txn_id"]]
            r.update(timestamp=t["timestamp"].isoformat(), flow=t["flow"], currency=t["currency"],
                     foreign_amount=t["foreign_amount"])
        return {"account_id": account_id, "direction": direction, "backend": st.graph.backend,
                "hops": max((abs(r["hop"]) for r in rows), default=0),
                "countries": sorted({st.accounts[a]["country"] for a in ids}),
                "border_crossings": sum(r["country"] != r["sender_country"] for r in rows),
                "steps": rows, "nodes": [dict(self.card(a, cases), column=column[a]) for a in ids]}

    # ---------- international ----------
    def _international(self):
        """Successful international payments. `flagged` means a high-risk account is on either side."""
        st = self.state
        t = st.ds.txns
        t = t[(t["flow"] != "domestic") & (t["status"] == "SUCCESS")]
        high = {a for a, s in st.scores.items() if s.band == "high"}
        return t.assign(flagged=t["sender_id"].isin(high) | t["receiver_id"].isin(high))

    def international(self):
        t = self._international()
        # the other country: where money came from, or where it went
        t = t.assign(partner=t["sender_country"].where(t["flow"] == "incoming", t["country"]))
        out = {}
        for flow in ("incoming", "outgoing", "abroad"):
            f = t[t["flow"] == flow]
            bad = f[f["flagged"]]
            by = f.groupby("partner")
            flagged = bad.groupby("partner")["amount"].sum()
            out[flow] = {
                "transactions": len(f), "amount": round(float(f["amount"].sum()), 2),
                "flagged_transactions": len(bad), "flagged_amount": round(float(bad["amount"].sum()), 2),
                "countries": sorted(({
                    "country": c, "transactions": len(g), "amount": round(float(g["amount"].sum()), 2),
                    "flagged_amount": round(float(flagged.get(c, 0.0)), 2)} for c, g in by),
                    key=lambda r: -r["amount"])}
        return out

    def international_transactions(self, flow, flagged=False, offset=0, limit=50):
        st = self.state
        t = self._international()
        t = t[(t["flow"] == flow) & (t["flagged"] | (not flagged))].iloc[::-1]
        def side(a):
            s = st.scores.get(a)
            return {"account_id": a, "vpa": mask_vpa(st.accounts[a]["vpa"]), "band": s.band if s else "not_scored"}
        return {"total": len(t), "items": [{
            "txn_id": r["txn_id"], "timestamp": r["timestamp"].isoformat(), "from": side(r["sender_id"]),
            "to": side(r["receiver_id"]), "from_country": r["sender_country"], "to_country": r["country"],
            "amount": r["amount"], "currency": r["currency"], "foreign_amount": r["foreign_amount"],
            "txn_type": r["txn_type"], "flagged": bool(r["flagged"]),
        } for r in t.iloc[offset:offset + limit].to_dict("records")]}

    # ---------- explanations ----------
    def _evidence(self, account_id):
        st = self.state
        return build_evidence(account_id, st.scores[account_id], st.txns,
                              [c for c in st.complaints if c["reported_account_id"] == account_id])

    def explain(self, account_id, provider=None):
        self._account(account_id)
        if account_id not in self.state.scores:
            raise Conflict("Merchants and businesses are not scored, so there is nothing to explain")
        return explain(self._evidence(account_id), self.store, provider)

    # ---------- changes ----------
    def add_complaint(self, actor, txn_id, category, description):
        """File a complaint about one transaction, then rescore."""
        with self.write_lock:
            st = self.state
            t = st.txns.get(txn_id)
            if t is None:
                raise NotFound(f"No transaction {txn_id}")
            if t["status"] != "SUCCESS":
                raise Conflict("That payment failed, so no money moved")
            if any(c["txn_id"] == txn_id for c in st.complaints):
                raise Conflict(f"A complaint about {txn_id} already exists")
            reported = t["receiver_id"]
            before = st.scores[reported].score if reported in st.scores else None
            cid = self.store.add_complaint(st.ds.dataset_id, actor, dict(
                complainant_id=t["sender_id"], reported_account_id=reported, txn_id=txn_id, amount=t["amount"],
                category=category, description=description))
            complaints = self._complaints(st.ds)
            scores = score_accounts(st.detection, st.ml, complaints, st.cfg)
            changed = {a: s for a, s in scores.items() if s.score != st.scores[a].score}
            self.state = State(**{**st.__dict__, "complaints": complaints, "scores": scores})
            st.graph.set_scores(changed)
            return {"complaint_id": cid, "reported_account_id": reported, "score_before": before,
                    "score_after": scores[reported].score if reported in scores else None,
                    "accounts_rescored": len(changed)}

    def update_case(self, actor, account_id, status, reason):
        with self.write_lock:
            self._account(account_id)
            s = self.state.scores.get(account_id)
            if s is None:
                raise Conflict("Merchants and businesses are not scored and cannot have a case")
            self.store.set_case(self.state.ds.dataset_id, actor, account_id, status, reason, s.score)
            return self.store.cases(self.state.ds.dataset_id)[account_id]

    def cases(self):
        cases = self.store.cases(self.state.ds.dataset_id)
        rows = [dict(self.card(a, cases), reason=c["reason"], updated_at=c["updated_at"], updated_by=c["updated_by"])
                for a, c in cases.items()]
        return sorted(rows, key=lambda r: r["updated_at"], reverse=True)

    def export_case(self, actor, account_id):
        """STR-style bundle. VPAs are unmasked here, so each export is audited."""
        st = self.state
        case = self.store.cases(st.ds.dataset_id).get(account_id)
        self._account(account_id)
        if case is None:
            raise Conflict("Set a case status and reason before exporting")
        self.store.audit(st.ds.dataset_id, actor, "case_exported", account_id, status=case["status"])
        a, s = st.accounts[account_id], st.scores[account_id]
        ids = sorted({t for f in s.factors for t in f["txn_ids"]})
        def party(x):
            return {"account_id": x, "vpa": st.accounts[x]["vpa"], "bank": st.accounts[x]["bank"]}
        return {
            "report_type": "STR-style draft for internal review. Not an official FIU-IND filing.",
            "generated_at": now(), "generated_by": actor, "data_notice": "Synthetic data. No real customers.",
            "subject": {**party(account_id), "city": a["city"], "country": a["country"],
                        "opened_on": str(a["created_at"].date()), "kyc_level": a["kyc_level"],
                        "device_id": a["device_id"]},
            "decision": {k: case[k] for k in ("status", "reason", "updated_at", "updated_by")},
            "risk": {"score": s.score, "band": s.band, "factors": s.factors},
            "grounds_for_suspicion": rule_based(self._evidence(account_id)),
            "transactions": [{
                "txn_id": t["txn_id"], "timestamp": t["timestamp"].isoformat(), "from": party(t["sender_id"]),
                "to": party(t["receiver_id"]), "amount_inr": t["amount"],
                "from_country": t["sender_country"], "country": t["country"],
                "currency": t["currency"], "foreign_amount": t["foreign_amount"]} for t in map(st.txns.get, ids)],
            "complaints": [c for c in st.complaints if c["reported_account_id"] == account_id],
            "audit_trail": [r for r in self.store.audit_log(account_id, 1000)
                            if r["dataset_id"] == st.ds.dataset_id],
        }

    def regenerate(self, actor, accounts, days, seed):
        """Build a new synthetic dataset, check it, then replace the current files."""
        with self.write_lock:
            summary = self.data_dir / "summary.json"
            if (self.data_dir / "transactions.csv").exists() and not (
                    summary.exists() and "seed" in json.loads(summary.read_text())):
                raise Conflict("The current data was not made by the generator, so it will not be overwritten")
            spec = importlib.util.spec_from_file_location(
                "generate_upi_data", ROOT / "data_generator" / "generate_upi_data.py")
            gen = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(gen)
            with tempfile.TemporaryDirectory(dir=self.data_dir) as tmp:
                result = gen.Generator(gen.parse_args([
                    "--accounts", str(accounts), "--days", str(days), "--seed", str(seed), "--out", tmp])).run()
                load_dataset(tmp)
                (self.data_dir / "labels").mkdir(exist_ok=True)
                for name in DATA_FILES:
                    shutil.move(Path(tmp) / name, self.data_dir / name)
            self.refresh()
            self.store.audit(self.state.ds.dataset_id, actor, "dataset_generated", "dataset",
                             accounts=accounts, days=days, seed=seed)
            # planted-fraud counts are ground truth, so they are not returned
            return {"dataset_id": self.state.ds.dataset_id, "accounts": result["accounts"],
                    "transactions": result["transactions"], "complaints": result["complaints"]}
