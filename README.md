# AI-Powered UPI Fraud Network Detection

Finds suspicious networks of UPI accounts (mule chains, fan-in/fan-out, circular flows) by analysing who pays whom, how fast money moves, and which accounts share devices, and gives each account a risk score.

Risk scores are signals for an investigator to look at. They are not proof of fraud.

## Dataset

The dataset is synthetic: no real customer data is used. To generate it (standard-library Python 3.9+, no installs):

```bash
python data_generator/generate_upi_data.py            # 3,000 accounts, 30 days, seed 42
python data_generator/generate_upi_data.py --help     # size, days, seed, mule rate, ...
```

The same seed always gives the same data. Output goes to `data/`, which is not committed:

| File | Purpose |
|---|---|
| `accounts.csv` | Account details: VPA, bank, city, account opening date, KYC level, device ID |
| `transactions.csv` | UPI transactions: sender, receiver, amount, type, status, device ID |
| `labels/account_labels.csv` | Correct answers for each account (use only for evaluation) |
| `labels/transaction_labels.csv` | Correct answers for each transaction (use only for evaluation) |
| `summary.json` | Counts for each role and pattern |

Planted fraud patterns: `mule_chain`, `fan_in_out`, `circular`. The data also includes legitimate activity that looks suspicious, so detection is not trivial: salary payments to many accounts, rent from many tenants to one landlord, bill-split cycles among friends, family members sharing a phone, and new legitimate accounts.
