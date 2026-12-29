"""Load and validate the dataset. Nothing here reads the labels, except the adapter's label column,
which is returned separately and only used for evaluation."""
import hashlib
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from .config import settings

ACCOUNT_COLS = ["account_id", "vpa", "account_type", "bank", "city", "created_at", "kyc_level", "device_id"]
TXN_COLS = ["txn_id", "timestamp", "sender_id", "receiver_id", "amount", "txn_type", "status", "device_id"]
COMPLAINT_COLS = ["complaint_id", "filed_at", "complainant_id", "reported_account_id", "txn_id", "amount", "category"]
ALLOWED = {
    "account_type": {"individual", "merchant", "business"},
    "txn_type": {"P2P", "P2M", "B2P"},
    "status": {"SUCCESS", "FAILED"},
}


class DataError(ValueError):
    """The input files are not usable. `problems` lists every reason found."""

    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


@dataclass(frozen=True)
class Dataset:
    accounts: pd.DataFrame     # indexed by account_id
    txns: pd.DataFrame         # sorted by time, with `ts` in epoch seconds and `flow`:
    #                            domestic, incoming, outgoing or abroad (between two foreign accounts)
    complaints: pd.DataFrame
    dataset_id: str


def _examples(values, n=3):
    vals = [str(v) for v in list(values)[:n]]
    return ", ".join(vals)


def _read(path: Path, required, problems):
    if not path.exists():
        problems.append(f"{path.name}: file not found")
        return None
    try:
        df = pd.read_csv(path, dtype=str, keep_default_na=False)
    except (pd.errors.ParserError, pd.errors.EmptyDataError, UnicodeDecodeError) as exc:
        problems.append(f"{path.name}: not a readable CSV ({exc})")
        return None
    missing = [c for c in required if c not in df.columns]
    if missing:
        problems.append(f"{path.name}: missing columns {', '.join(missing)}")
        return None
    if df.empty and path.name != "complaints.csv":
        problems.append(f"{path.name}: no rows")
        return None
    return df


def _check(problems, name, bad, message, values):
    if bad.any():
        problems.append(f"{name}: {int(bad.sum())} rows with {message} (e.g. {_examples(values[bad])})")


def _parse(df, name, col, kind, problems):
    raw = df[col]
    if kind == "number":
        out = pd.to_numeric(raw, errors="coerce")
        bad = ~(out > 0) | (out == float("inf"))
        _check(problems, name, bad, f"{col} that is not a positive number", raw)
    else:
        out = pd.to_datetime(raw, errors="coerce", format="ISO8601")
        _check(problems, name, out.isna(), f"unreadable {col}", raw)
    return out


def _allowed(df, name, col, problems):
    _check(problems, name, ~df[col].isin(ALLOWED[col]), f"{col} not in {sorted(ALLOWED[col])}", df[col])


def validate(accounts, txns, complaints, dataset_id) -> Dataset:
    """Check raw string frames, convert types, and raise DataError listing every problem."""
    problems = []
    accounts, txns, complaints = accounts.copy(), txns.copy(), complaints.copy()

    _check(problems, "accounts", accounts["account_id"] == "", "an empty account_id", accounts["vpa"])
    _check(problems, "accounts", accounts["account_id"].duplicated(), "a duplicate account_id", accounts["account_id"])
    _allowed(accounts, "accounts", "account_type", problems)
    accounts["created_at"] = _parse(accounts, "accounts", "created_at", "date", problems)
    for col, default in (("merchant_category", ""), ("country", "IN")):
        if col not in accounts:
            accounts[col] = default

    _check(problems, "transactions", txns["txn_id"].duplicated(), "a duplicate txn_id", txns["txn_id"])
    _allowed(txns, "transactions", "txn_type", problems)
    _allowed(txns, "transactions", "status", problems)
    txns["amount"] = _parse(txns, "transactions", "amount", "number", problems)
    txns["timestamp"] = _parse(txns, "transactions", "timestamp", "date", problems)
    _check(problems, "transactions", txns["sender_id"] == txns["receiver_id"],
           "the same sender and receiver", txns["txn_id"])
    known = set(accounts["account_id"])
    for col in ("sender_id", "receiver_id"):
        _check(problems, "transactions", ~txns[col].isin(known), f"a {col} missing from accounts", txns[col])
    # `country` is the receiver's. Files without country columns take both from the accounts.
    home = accounts.drop_duplicates("account_id").set_index("account_id")["country"]
    for col, side in (("country", "receiver_id"), ("sender_country", "sender_id")):
        if col not in txns:
            txns[col] = txns[side].map(home).fillna("IN")
        _check(problems, "transactions", ~txns[col].str.fullmatch("[A-Z]{2}"),
               f"a {col} that is not a two-letter code", txns[col])
    for col, default in (("currency", "INR"), ("fx_rate", "1"), ("foreign_amount", None)):
        if col not in txns:
            txns[col] = txns["amount"] if default is None else default
    for col in ("fx_rate", "foreign_amount"):
        txns[col] = _parse(txns, "transactions", col, "number", problems)

    if len(complaints):
        _check(problems, "complaints", complaints["complaint_id"].duplicated(), "a duplicate complaint_id",
               complaints["complaint_id"])
        _check(problems, "complaints", ~complaints["reported_account_id"].isin(known),
               "an unknown reported_account_id", complaints["reported_account_id"])
        _check(problems, "complaints", ~complaints["complainant_id"].isin(known),
               "an unknown complainant_id", complaints["complainant_id"])
        complaints["amount"] = _parse(complaints, "complaints", "amount", "number", problems)
        complaints["filed_at"] = _parse(complaints, "complaints", "filed_at", "date", problems)
    if problems:
        raise DataError(problems)

    txns = txns.sort_values(["timestamp", "txn_id"], kind="stable").reset_index(drop=True)
    abroad = txns["sender_country"] != "IN", txns["country"] != "IN"
    txns["flow"] = np.select([abroad[0] & abroad[1], abroad[0], abroad[1]], ["abroad", "incoming", "outgoing"],
                             "domestic")
    txns["ts"] = (txns["timestamp"] - pd.Timestamp("1970-01-01")) // pd.Timedelta(seconds=1)
    return Dataset(accounts.set_index("account_id", drop=False), txns, complaints, dataset_id)


def load_dataset(data_dir: Path | None = None) -> Dataset:
    d = Path(data_dir or settings.data_dir)
    problems = []
    accounts = _read(d / "accounts.csv", ACCOUNT_COLS, problems)
    txns = _read(d / "transactions.csv", TXN_COLS, problems)
    complaints = pd.DataFrame(columns=COMPLAINT_COLS)
    if (d / "complaints.csv").exists():      # optional file
        complaints = _read(d / "complaints.csv", COMPLAINT_COLS, problems)
    if problems:
        raise DataError(problems)
    digest = hashlib.sha256()
    for name in ("accounts.csv", "transactions.csv", "complaints.csv"):
        if (d / name).exists():
            digest.update((d / name).read_bytes())
    return validate(accounts, txns, complaints, digest.hexdigest()[:16])


def join_columns(df, cols):
    out = df[cols[0]]
    for c in cols[1:]:
        out = out + "-" + df[c]
    return out


def load_with_adapter(path: Path, adapter: str, nrows: int | None = None):
    """Read a foreign transactions file. Returns (Dataset, labels or None); labels is a 0/1 Series by txn_id."""
    specs = yaml.safe_load((settings.config_dir / "adapters.yaml").read_text(encoding="utf-8"))
    if adapter not in specs:
        raise DataError([f"unknown adapter '{adapter}', choose from {', '.join(specs)}"])
    spec = specs[adapter]
    raw = pd.read_csv(path, dtype=str, keep_default_na=False, nrows=nrows)
    sources = {k: v if isinstance(v, list) else [v] for k, v in spec["columns"].items()}
    needed = {c for cols in sources.values() for c in cols} | ({spec["label"]} if spec.get("label") else set())
    if missing := sorted(needed - set(raw.columns)):
        raise DataError([f"{Path(path).name}: missing columns {', '.join(missing)} for adapter '{adapter}'"])

    txns = pd.DataFrame(index=raw.index)
    for col, cols in sources.items():
        txns[col] = join_columns(raw, cols)
    for col, value in spec.get("constants", {}).items():
        txns[col] = value
    if "txn_id" not in txns:
        txns["txn_id"] = [f"EXT{i:08d}" for i in range(len(txns))]
    if "device_id" not in txns:
        txns["device_id"] = ""
    if fmt := spec.get("timestamp_format"):
        parsed = pd.to_datetime(txns["timestamp"], format=fmt, errors="coerce")
        txns["timestamp"] = parsed.dt.strftime("%Y-%m-%d %H:%M:%S").fillna("")
    if rates := spec.get("to_inr"):
        if unknown := sorted(set(txns["currency"]) - set(rates)):
            raise DataError([f"no INR rate for currencies: {', '.join(unknown)}"])
        txns["amount"] = (pd.to_numeric(txns["amount"], errors="coerce") * txns["currency"].map(rates)).astype(str)
    labels = None
    if spec.get("label"):
        labels = pd.Series(raw[spec["label"]].astype(int).values, index=txns["txn_id"])
    txns = txns[txns["sender_id"] != txns["receiver_id"]]     # self-transfers carry no network signal

    ids = pd.unique(pd.concat([txns["sender_id"], txns["receiver_id"]]))
    accounts = pd.DataFrame({
        "account_id": ids, "vpa": ids, "account_type": "individual", "bank": "", "city": "",
        "created_at": "1970-01-01", "kyc_level": "", "device_id": ""})
    ds = validate(accounts, txns, pd.DataFrame(columns=COMPLAINT_COLS), f"{adapter}-{len(txns)}")
    return ds, labels
