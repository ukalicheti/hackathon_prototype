import importlib.util

import pandas as pd
import pytest

from app.config import ROOT
from app.data import ACCOUNT_COLS, COMPLAINT_COLS, load_dataset, validate


@pytest.fixture(scope="session")
def data_dir(tmp_path_factory):
    """A generated dataset, separate from the one in data/."""
    spec = importlib.util.spec_from_file_location("gen", ROOT / "data_generator" / "generate_upi_data.py")
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    out = tmp_path_factory.mktemp("data")
    gen.Generator(gen.parse_args(["--accounts", "1500", "--seed", "7", "--out", str(out)])).run()
    return out


@pytest.fixture(scope="session")
def dataset(data_dir):
    return load_dataset(data_dir)


@pytest.fixture
def make():
    """Build a tiny dataset from (sender, receiver, amount, minutes after midnight[, extra columns])."""
    def build(payments, kinds=None, devices=None):
        kinds, devices = kinds or {}, devices or {}
        rows = []
        for i, (s, r, amount, minute, *extra) in enumerate(payments):
            ts = pd.Timestamp("2026-01-01") + pd.Timedelta(minutes=minute)
            rows.append({"txn_id": f"TXN{i:03d}", "timestamp": ts.isoformat(), "sender_id": s, "receiver_id": r,
                         "amount": str(amount), "txn_type": "P2P", "status": "SUCCESS",
                         "device_id": devices.get(s, f"DEV-{s}"), "country": "IN", "sender_country": "IN",
                         **(extra[0] if extra else {})})
        ids = sorted({p[k] for p in payments for k in (0, 1)} | set(devices))
        accounts = pd.DataFrame([dict(zip(ACCOUNT_COLS, [
            a, f"{a}@x", kinds.get(a, "individual"), "B", "C", "2020-01-01", "FULL",
            devices.get(a, f"DEV-{a}")])) for a in ids])
        return validate(accounts, pd.DataFrame(rows), pd.DataFrame(columns=COMPLAINT_COLS), "test")
    return build
