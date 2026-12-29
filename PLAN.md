# Implementation Plan: UPI Fraud Network Detection

Scope: full. Nothing is dropped. Estimated total build time is about 7.5 hours.
Each step must pass its check before the next one starts. Risk scores are investigation signals, not proof of fraud.

| # | Step | Build | Done when | Time | Status |
|---|---|---|---|---|---|
| 0 | Decisions | LLM provider, styling, international corridors | All answered | 5m | ✅ |
| 1 | Setup | Folders, docker-compose (Neo4j), FastAPI `/health`, Vite + React + TypeScript + Tailwind, `.env.example`, requirements | Neo4j browser, `/health` and the React page all work | 25m | ✅ |
| 2 | Dataset | Done: accounts, transactions, 3 fraud patterns, separate labels. To add: complaints (~65% of victims report, plus false complaints), `currency`/`country`/FX fields, cross-border payments and a planted cross-border cash-out pattern, at least 10k transactions at 500 accounts | Summary shows complaints and cross-border counts; labels stay separate | 45m | ✅ |
| 3 | Data validation | Format check with clear errors, adapter for other file formats, evaluation report that works on any labelled data | A bad file is rejected with a clear message | 15m | ✅ |
| 4 | Neo4j | Accounts as nodes, transactions as `SENT` relationships {amount, ts, txn_id}; queries for search, neighbourhood, money trail in time order | Searching an account shows its connections and trail | 30m | ✅ |
| 5 | Detection | Pass-through, money trails, cycles, fan-in/out, bursts, unusual amounts, shared devices, money sent abroad and high-risk corridors; merchants, salary and rent excluded | Most planted cases caught; few bill-split groups or landlords flagged | 55m | ✅ |
| 6 | Risk scoring | 0–100 weighted score from `config/risk.yaml`, low/medium/high bands, proximity spreads downstream only (victims are not suspects), per-factor breakdown | Top 20 are mostly mules; no victim rated high | 25m | ✅ |
| 7 | ML | Isolation Forest on individual accounts only, no labels; features: daily count, average amount, totals in/out, unique counterparties, burst ratio | ML factor added to the score and its effect measured | 25m | ✅ |
| 8 | API | Stats, alerts, account, graph, trail, complaints, dataset generation, explain, cases (status + reason), audit log, STR-style case export, masked VPAs, Pydantic checks, CORS, `/docs` | Every endpoint works from `/docs` | 45m | ✅ |
| 9 | Dashboard | Overview, alerts, risk chart, search and filters, account detail with factor breakdown, transaction history, Cytoscape graph (risk colours, arrows, click to open), money trail, complaint form, case status, audit view, export, regenerate button | Search → account → trail → complaint → scores update → mark case → export | 90m | ✅ |
| 10 | AI explanations | Evidence object sent to Ollama (local) or Claude, a checker that rejects made-up IDs and amounts, rule-based fallback, caching | Only real transactions are quoted; works with the LLM off | 25m | ✅ |
| 11 | Tests and docs | pytest (detection precision/recall, scoring, API), README (setup, architecture, API, limitations, Roadmap and Compliance) | Tests pass; a fresh setup works from the README | 30m | ✅ |
| 12 | External benchmark | Run on IBM's public synthetic AML dataset through the adapter | Precision/recall reported on external data | 45m+ | ✅ |
| 13 | International payments | Incoming, outgoing and foreign-to-foreign payments; quick relays, loops across borders, trails past the first foreign account; scoring on behaviour, not country; International page and country-by-country trail view | Every planted case caught, no genuine account rated high, existing features still work | | ✅ |
| 14 | Friends or mules | Past relationship and repetition checks; genuine friend chains added to the data; generator now gives identical data for a seed | Fewer friends flagged, no fraud missed | | ✅ |
| ⭐ | If time permits | AI chat assistant, mobile layout, demo slides | | | |

**Step 0 decisions:** Ollama by default with Claude as an option, Tailwind, and an example list of corridors in `config/risk.yaml` (KH and MM are treated as high-risk; all corridors are in the data generator). The corridor list is a default nobody has confirmed yet.

**Step 12 result:** the benchmark runs, but the detectors do poorly on IBM's data (no correct high alerts; medium or above: 2.1% precision, 8.5% recall). See the README.

**Order of safety:** after step 9 the demo works end to end. Steps 10–12 add to a system that is already working.

## Roadmap (not built: needs partners, real data or legal review)
- Real authorised bank or payment-provider data under NDA, possibly through the RBI regulatory sandbox
- Real-time payment scoring (this version analyses in batches)
- Full cross-border messaging (ISO 20022) and GIFT City IFSC integration
- Formal regulatory review (RBI, NPCI, PMLA / FIU-IND, DPDP Act, IFSCA)
