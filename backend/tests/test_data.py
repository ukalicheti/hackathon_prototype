import json
import os
import shutil
import subprocess
import sys

import pandas as pd
import pytest

from app.config import ROOT
from app.data import DataError, load_dataset, load_with_adapter

IBM = """Timestamp,From Bank,Account,To Bank,Account,Amount Received,Receiving Currency,Amount Paid,Payment Currency,Payment Format,Is Laundering
2022/09/01 00:20,010,A1,011,B1,10.00,US Dollar,10.00,US Dollar,ACH,1
2022/09/01 00:25,011,B1,012,C1,20.00,Euro,20.00,Euro,ACH,0
2022/09/01 00:30,012,C1,012,C1,5.00,Euro,5.00,Euro,Reinvestment,0
"""


def test_generated_data_has_all_parts(data_dir, dataset):
    summary = json.loads((data_dir / "summary.json").read_text())
    assert summary["complaints"] > summary["false_complaints"] > 0
    for kind in ("incoming", "outgoing", "abroad"):
        assert summary["international_txns"][kind] > summary["international_fraud_txns"][kind] > 0
    assert set(dataset.txns["flow"]) == {"domestic", "incoming", "outgoing", "abroad"}
    assert set(summary["transactions_by_pattern"]) >= {"mule_chain", "fan_in_out", "circular", "cross_border",
                                                       "inbound", "border_cycle", "remittance_in", "tourist",
                                                       "freelance_in", "foreign_p2p", "foreign_p2m"}
    assert not {"is_fraud", "pattern", "case_id", "role"} & (set(dataset.txns) | set(dataset.accounts))


def test_bad_file_lists_every_problem(data_dir, tmp_path):
    shutil.copytree(data_dir, tmp_path / "d")
    path = tmp_path / "d" / "transactions.csv"
    df = pd.read_csv(path, dtype=str)
    df.loc[0, "amount"] = "abc"
    df.loc[1, "timestamp"] = "yesterday"
    df.loc[2, "receiver_id"] = "NOBODY"
    df.loc[3, "status"] = "MAYBE"
    df.loc[4, "amount"] = "-5"
    df.loc[5, "txn_id"] = df.loc[6, "txn_id"]
    df.to_csv(path, index=False)
    with pytest.raises(DataError) as err:
        load_dataset(tmp_path / "d")
    text = str(err.value)
    for part in ("2 rows with amount", "abc", "yesterday", "NOBODY", "MAYBE", "duplicate txn_id"):
        assert part in text


def test_old_files_without_sender_country_still_load(data_dir, dataset, tmp_path):
    shutil.copytree(data_dir, tmp_path / "d")
    path = tmp_path / "d" / "transactions.csv"
    pd.read_csv(path, dtype=str).drop(columns=["sender_country"]).to_csv(path, index=False)
    assert load_dataset(tmp_path / "d").txns["flow"].equals(dataset.txns["flow"])


def test_missing_file_and_column(tmp_path):
    (tmp_path / "accounts.csv").write_text("account_id,vpa\nA,a@x\n")
    with pytest.raises(DataError) as err:
        load_dataset(tmp_path)
    assert "accounts.csv: missing columns" in str(err.value)
    assert "transactions.csv: file not found" in str(err.value)


def test_ibm_adapter(tmp_path):
    path = tmp_path / "ibm.csv"
    path.write_text(IBM)
    ds, labels = load_with_adapter(path, "ibm_aml")
    assert list(ds.txns["amount"]) == [880, 1960]           # converted to INR, self-transfer dropped
    assert list(ds.txns["sender_id"]) == ["010-A1", "011-B1"]
    assert labels[ds.txns["txn_id"]].tolist() == [1, 0]
    path.write_text(IBM.replace("20.00,Euro,ACH", "20.00,Doubloon,ACH"))
    with pytest.raises(DataError, match="Doubloon"):
        load_with_adapter(path, "ibm_aml")


def test_same_seed_gives_the_same_data(tmp_path):
    """Python orders sets of text differently on each start, which must not reach the output."""
    files = []
    for start in ("1", "2"):
        out = tmp_path / start
        subprocess.run([sys.executable, str(ROOT / "data_generator" / "generate_upi_data.py"), "--accounts", "200",
                        "--out", str(out)], check=True, capture_output=True, env={**os.environ, "PYTHONHASHSEED": start})
        files.append((out / "transactions.csv").read_bytes())
    assert files[0] == files[1]
