# AI-Powered UPI Fraud Network Detection

Finds suspicious networks of UPI accounts (mule chains, fan-in/fan-out, circular flows) by analysing who pays whom, how fast money moves, and which accounts share devices, and gives each account a risk score.

Risk scores are signals for an investigator to look at. They are not proof of fraud.

## What it does

- Finds pass-through accounts, money trails, circular flows, fan-in/fan-out, shared devices, bursts and unusual amounts
- Covers payments into India, out of India and between foreign accounts: quick relays across a border, loops through several countries, and trails that continue after the first foreign account
- Scores each individual account from 0 to 100 and shows how many points each signal added
- Lets an investigator search, follow the money in time order, file complaints, record decisions and export a case report
- Explains a score in plain English with a local or Claude model, checks that text against the evidence, and falls back to a rule-based explanation

## Setup

You need Python 3.11+, Node 22+ and Docker. Ollama is optional.

```bash
cp .env.example .env                 # then set NEO4J_PASSWORD and API_KEY
docker compose up -d                 # Neo4j. Optional: without it, graph queries run in memory

python -m venv .venv
.venv/Scripts/activate               # macOS/Linux: source .venv/bin/activate
pip install -r backend/requirements.txt
python data_generator/generate_upi_data.py

cd backend
uvicorn app.main:app --port 8010     # API docs: http://localhost:8010/docs
```

In a second terminal:

```bash
cd frontend
npm install
npm run dev                          # http://localhost:5173
```

The dashboard asks for the `API_KEY` value from `.env` the first time you change something. To use another API address, set `API_URL` before `npm run dev`.

**AI explanations** are set by `LLM_PROVIDER` in `.env`:

| Value | Needs |
|---|---|
| `ollama` | `ollama pull qwen2.5:3b`. Data stays on your machine. Expect a minute or more per explanation without a GPU |
| `claude` | `ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart`. Sends the account's evidence to Anthropic and is billed |
| `none` | Nothing. Uses the rule-based explanation |

## How it works

```
CSV files -> validation -> detectors + Isolation Forest -> risk score -> FastAPI -> React dashboard
                 |                                             ^
                 +-> Neo4j: neighbours, search, money trail    +-- complaints (SQLite, with cases and audit log)
```

| Path | Contents |
|---|---|
| `backend/app/data.py` | Validation with clear errors, adapter for other file formats |
| `backend/app/detection.py`, `ml.py` | The signals. None of them read the labels |
| `backend/app/scoring.py` | Combines signals, spreads risk downstream only |
| `backend/app/graph_store.py` | Neo4j queries with an in-memory equivalent |
| `backend/app/explain.py` | AI text and the checker |
| `backend/app/evaluate.py` | The only module that reads labels |
| `config/risk.yaml` | Every weight and threshold |

**Score.** Each signal has a strength from 0 to 1 and a weight. They combine as `100 x (1 - product(1 - weight x strength))`. 70 or more is high and 40 or more is medium. Risk spreads from a risky sender to the receiver, never back, so people who paid a mule are not treated as suspects.

**Not counted as suspicious:** merchants and businesses (not scored), salary as incoming money, and collecting money without passing it on, as a landlord does.

**International payments** are scored on behaviour: how much of the money was only passing through, and how fast. Nothing is added for the country alone. A country on the example list in `risk.yaml` adds up to 15% strength, and only to money that is already being relayed. One person passing one payment to one other person counts half, because a favour for a relative looks the same.

**Friends or mules?** A sending money to a friend, who sends it to a friend within minutes, looks like a mule chain. Two checks on earlier payments help tell them apart:

- **Past relationship.** If the people had already paid each other at least 24 hours before (₹100 or more), pass-through, trail, loop and cross-border relay signals count for less, down to half when every payment was between people who knew each other.
- **Repetition.** *Repeated relay for new people* counts separate occasions, at least 24 hours apart, on which an account received ₹5,000 or more from someone new and passed on at least 80% of it. Anyone who does this, and any trail through them, gets no reduction for knowing each other.

A one-off chain between friends who have never paid each other before still looks like a mule chain and can be rated medium, which means "please check". A mule could also build up a fake history with small payments first. The people's history is only as long as the data loaded.

## API

Interactive docs are at `/docs`. Endpoints marked * need the `X-API-Key` header.

| Endpoint | Purpose |
|---|---|
| `GET /stats`, `GET /alerts`, `GET /accounts?q=` | Overview, filtered alerts, search |
| `GET /accounts/{id}` and `/transactions`, `/graph`, `/trail` | Account detail. `/trail?direction=both` gives the complete trail |
| `GET /international`, `GET /international/transactions?flow=` | `incoming`, `outgoing` and `abroad` (between foreign accounts), by country |
| `POST /accounts/{id}/explain` * | AI explanation |
| `GET /complaints`, `POST /complaints` * | Filing a complaint updates scores straight away |
| `GET /cases`, `PATCH /cases/{id}` *, `GET /cases/{id}/export` * | Decisions and the STR-style report |
| `GET /audit` * | Append-only log |
| `POST /dataset/generate` *, `POST /admin/refresh` * | New data; reload data and `risk.yaml` |

VPAs are masked everywhere except in an exported case, and each export is logged.

## Results

**On our own synthetic data:**

| Seed | High: precision | High: recall | Medium or above: precision | Medium or above: recall | Cases with a high-risk account |
|---|---|---|---|---|---|
| 42 (default) | 100% | 94% | 78% | 99% | 32 of 32 |
| 7 | 100% | 96% | 70% | 99% | 32 of 32 |
| 99 | 100% | 94% | 65% | 100% | 32 of 32 |
| 2024 | 100% | 96% | 69% | 100% | 32 of 32 |
| 5 | 100% | 96% | 76% | 100% | 32 of 32 |

That includes every planted international case: 4 outgoing, 4 incoming and 3 circular per seed. No victim or genuine account was rated high on these five seeds. On five more (11, 23, 77, 101, 202), 6 genuine accounts were, in two of the seeds.

Medium precision is lower than in earlier versions of this table because the data now includes genuine friend chains, which are hard to tell from mules. Over all ten seeds, with and without the two history checks:

| | Without | With |
|---|---|---|
| Friends in a chain rated medium or high | 396 of 878 (45%) | 264 of 878 (30%) |
| Genuine accounts rated high | 17 | 6 |
| Fraud accounts found (high, and medium or above) | same | same |

Most medium "false alarms" are dormant mules, which share a phone with active mules but have no fraud payments yet. The others are friend chains, and genuine people who pass a whole remittance on to a relative: 28 of 137 across the ten seeds were flagged. From payments alone they look like a mule making one hop.

ML adds little (average precision 0.995 to 0.997 on seed 42).

These numbers are optimistic. The same project wrote both the fraud patterns and the detectors, and several rules (one-to-one relays, which accounts spread risk, and the repetition thresholds) were adjusted after looking at some of these seeds. They show that the system finds what it was designed to find, not how it would do on real fraud.

**On IBM's public synthetic AML data** (HI-Small, 5,000 random accounts, 901,657 transactions, not tuned for it):

| | Flagged | Correct | Precision | Recall |
|---|---|---|---|---|
| High | 12 | 0 | 0% | 0% |
| Medium or above | 240 | 5 | 2.1% | 8.5% |

1.2% of those accounts are launderers, so this is little better than chance, and no account rated high was one. **The detectors do not carry over to this data.** Likely reasons, which we have not tested: the file has no devices, complaints, merchants or salary markers, and our trail rules look for money moving within hours. Any new data source would need its own tuning and evaluation.

```bash
cd backend
python -m app.evaluate               # our data

# IBM data: 476 MB download, about 3 to 4 minutes to run
mkdir -p ../data/external
curl -L -o ../data/external/HI-Small_Trans.csv "https://www.kaggle.com/api/v1/datasets/download/ealtman2019/ibm-transactions-for-anti-money-laundering-aml/HI-Small_Trans.csv"
python -m app.evaluate --file ../data/external/HI-Small_Trans.csv --adapter ibm_aml --sample 5000
```

## Tests

```bash
cd backend && python -m pytest       # no Neo4j or AI model needed
cd frontend && npm run build && npm run lint
```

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
| `transactions.csv` | UPI transactions: sender, receiver, amount, type, status, device ID, both countries, currency and exchange rate |
| `complaints.csv` | Reports from about 65% of victims, plus some false ones |
| `labels/account_labels.csv` | Correct answers for each account (use only for evaluation) |
| `labels/transaction_labels.csv` | Correct answers for each transaction (use only for evaluation) |
| `labels/complaint_labels.csv` | Whether each complaint is genuine (use only for evaluation) |
| `summary.json` | Counts for each role and pattern |

Planted fraud patterns: `mule_chain`, `fan_in_out`, `circular`, `cross_border` (out of India and onward through more foreign accounts), `inbound` (from abroad, then split quickly in India) and `border_cycle` (out of India and back). The data also includes legitimate activity that looks suspicious, so detection is not trivial: salary payments to many accounts, rent from many tenants to one landlord, bill-split cycles among friends, family members sharing a phone, new legitimate accounts, travel, family payments in both directions, remittances passed on to relatives, friends passing money along a chain within minutes, freelancers paid from abroad, tourists paying Indian merchants, everyday payments abroad, and complaints against innocent accounts.

Exchange rates are fixed and approximate. The country list, including which corridors count as high-risk, is an example for the simulation, not an official classification, and not every corridor exists on real UPI.

## Limitations

- Analyses a batch of data. It does not block or score payments as they happen
- International payments are simulated. There is no link to real payment networks, no sanctions screening and no FEMA/LRS limit checks
- Cash withdrawn at an ATM leaves UPI, so trails end there
- One shared API key and no user accounts. The name in the audit log is typed in, not verified
- Read endpoints are open. Keep the API on localhost, or add real authentication before exposing it
- The audit log blocks edits through the app, not by someone with access to the database file
- The AI checker catches wrong ids and amounts, reversed payments in common phrasings, and claims of guilt. It cannot catch every misleading sentence

## Roadmap and compliance

Nothing here has been reviewed for compliance. Real use would need:

- Authorised bank or payment-provider data under NDA, possibly through the RBI regulatory sandbox
- Real-time scoring
- ISO 20022 messaging and GIFT City IFSC integration for cross-border payments
- Legal review covering RBI, NPCI, PMLA / FIU-IND, the DPDP Act and IFSCA. The case export is a draft for internal review, not an official STR filing
