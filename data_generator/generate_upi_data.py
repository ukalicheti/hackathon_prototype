"""
Synthetic UPI transaction dataset with planted fraud (mule) networks.

Standard library only. Run:
    python data_generator/generate_upi_data.py                 # defaults: 3000 accounts, 30 days
    python data_generator/generate_upi_data.py --accounts 5000 --days 45 --seed 7

Outputs (in <repo>/data):
    accounts.csv                  account master data (what a detector may use)
    transactions.csv              UPI transactions    (what a detector may use)
    labels/account_labels.csv     ground truth - for evaluation only
                                  (is_fraud_account=1 only for mules active in a case;
                                   victims are NOT fraudsters; dormant_mule = recruited,
                                   no fraud flows yet, shares devices with active mules)
    labels/transaction_labels.csv ground truth - for evaluation only
    summary.json                  counts per role / pattern

Planted fraud patterns:
    mule_chain   victim(s) -> M1 -> M2 -> ... -> cash-out, minutes between hops
    fan_in_out   many victims -> collector -> several mules -> (aggregator) -> cash-out
    circular     money loops around a ring of mules 1-3 times, then exits

Legitimate "hard negatives" (so detection is not trivial):
    salary fan-out from employers, rent fan-in to landlords, salary-in/rent-out
    within hours, small bill-split cycles among friends, family device sharing,
    recently opened legitimate accounts, busy merchants with huge fan-in.
"""
import argparse
import csv
import json
import math
import random
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

UPI_TXN_LIMIT = 100_000

BANKS = [  # (bank, vpa handle, weight)
    ("SBI", "oksbi", 28), ("HDFC", "okhdfcbank", 18), ("ICICI", "okicici", 16),
    ("Axis", "okaxis", 12), ("Kotak", "kotak", 8), ("PNB", "pnb", 8), ("BoB", "barodampay", 10),
]
CITIES = ["Hyderabad", "Bengaluru", "Mumbai", "Delhi", "Chennai",
          "Pune", "Kolkata", "Ahmedabad", "Jaipur", "Lucknow"]
CITY_W = [12, 14, 14, 14, 10, 9, 8, 7, 6, 6]
MERCHANT_CATS = {  # category: (median amount, share of merchants)
    "grocery": (300, 30), "food": (350, 25), "fuel": (800, 12),
    "utilities": (1200, 10), "ecommerce": (900, 15), "pharmacy": (400, 8),
}
# activity by hour of day for normal users vs fraud (fraud is flatter, more night-time)
NORMAL_HOUR_W = [1, .5, .3, .2, .2, .4, 1, 2, 4, 6, 7, 7, 8, 7, 6, 6, 7, 8, 9, 10, 10, 8, 5, 2]
FRAUD_HOUR_W = [4, 4, 3, 3, 2, 2, 2, 3, 4, 5, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 5, 5]


def poisson(rng, lam):
    if lam <= 0:
        return 0
    limit, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


class Generator:
    def __init__(self, cfg):
        self.cfg = cfg
        self.rng = random.Random(cfg.seed)
        self.start = datetime.fromisoformat(cfg.start)
        self.end = self.start + timedelta(days=cfg.days)
        self.accounts = {}                   # id -> row
        self.role = {}                       # id -> role (ground truth)
        self.cases = defaultdict(set)        # id -> fraud case ids it took part in
        self.victims = set()
        self.txns = []
        self._acc = self._dev = 0

    # ---------- helpers ----------
    def minutes(self, lo, hi):
        return timedelta(minutes=self.rng.uniform(lo, hi))

    def new_device(self):
        self._dev += 1
        return f"D{self._dev}"

    def new_account(self, account_type, role, age_days, kyc="FULL", device=None, category="", city=None):
        self._acc += 1
        aid = f"A{self._acc}"
        bank, handle, _ = self.rng.choices(BANKS, weights=[b[2] for b in BANKS])[0]
        self.accounts[aid] = dict(
            account_id=aid, vpa_handle=handle, account_type=account_type, bank=bank,
            city=city or self.rng.choices(CITIES, weights=CITY_W)[0],
            created_at=(self.start - timedelta(days=age_days)).date().isoformat(),
            kyc_level=kyc, device_id=device or self.new_device(), merchant_category=category,
        )
        self.role[aid] = role
        return aid

    def normal_time(self, day=None):
        day = self.rng.randrange(self.cfg.days) if day is None else day
        hour = self.rng.choices(range(24), weights=NORMAL_HOUR_W)[0]
        return self.start + timedelta(days=day, hours=hour, minutes=self.rng.randrange(60),
                                      seconds=self.rng.randrange(60))

    def fraud_start(self):
        day = self.rng.randrange(1, self.cfg.days - 2)
        hour = self.rng.choices(range(24), weights=FRAUD_HOUR_W)[0]
        return self.start + timedelta(days=day, hours=hour, minutes=self.rng.randrange(60))

    def amount(self, median, sigma=0.9, lo=10, hi=UPI_TXN_LIMIT):
        a = min(max(self.rng.lognormvariate(math.log(median), sigma), lo), hi)
        return float(round(a, -2) if self.rng.random() < 0.25 and a > 200 else round(a))

    def add(self, ts, s, r, amt, ttype, pattern, case_id="", status="SUCCESS", device=None):
        if s == r or ts >= self.end:
            return
        self.txns.append(dict(
            timestamp=ts, sender_id=s, receiver_id=r, amount=round(amt, 2), txn_type=ttype,
            status=status, device_id=device or self.accounts[s]["device_id"],
            pattern=pattern, case_id=case_id,
        ))

    def split(self, total, n):
        w = [self.rng.uniform(0.6, 1.4) for _ in range(n)]
        parts = [round(total * x / sum(w)) for x in w]
        parts[-1] = round(total - sum(parts[:-1]))
        return [p for p in parts if p > 0]

    # ---------- population ----------
    def build_population(self):
        c, rng = self.cfg, self.rng
        n_merch = max(20, int(c.accounts * 0.05))
        n_emp = max(5, int(c.accounts * 0.005))
        n_mule = max(15, int(c.accounts * c.mule_rate))
        n_ind = c.accounts - n_merch - n_emp - n_mule

        # individuals: mostly old accounts, ~4% legitimately new
        self.individuals = []
        for _ in range(n_ind):
            age = rng.uniform(1, 45) if rng.random() < 0.04 else rng.uniform(60, 2500)
            kyc = "MIN" if rng.random() < 0.10 else "FULL"
            self.individuals.append(self.new_account("individual", "normal", age, kyc))
        # family device sharing (legit): ~3% of individuals share a phone with someone
        for a in rng.sample(self.individuals, int(n_ind * 0.03)):
            b = rng.choice(self.individuals)
            if a != b:
                self.accounts[b]["device_id"] = self.accounts[a]["device_id"]

        cats = list(MERCHANT_CATS)
        self.merchants = []
        for _ in range(n_merch):
            cat = rng.choices(cats, weights=[MERCHANT_CATS[k][1] for k in cats])[0]
            self.merchants.append(self.new_account("merchant", "merchant", rng.uniform(200, 3000), category=cat))
        # a few digital-goods merchants: normal customers + where mules cash out
        self.digital = []
        for _ in range(max(3, n_merch // 40)):
            m = self.new_account("merchant", "merchant", rng.uniform(100, 1500), category="digital_goods")
            self.merchants.append(m)
            self.digital.append(m)
        self.merch_pop = {m: rng.paretovariate(1.2) for m in self.merchants}

        self.employers = [self.new_account("business", "employer", rng.uniform(500, 4000))
                          for _ in range(n_emp)]

        # mules: grouped into rings that share 1-2 operator phones
        self.mules, self.rings = [], []
        while len(self.mules) < n_mule:
            size = min(rng.randint(3, 8), n_mule - len(self.mules))
            devices = [self.new_device() for _ in range(rng.randint(1, 2))]
            ring = []
            for _ in range(size):
                rented = rng.random() < 0.3        # older account rented from a real person
                age = rng.uniform(400, 2000) if rented else rng.uniform(5, 60)
                kyc = "MIN" if rng.random() < 0.4 else "FULL"
                ring.append(self.new_account("individual", "mule", age, kyc, device=rng.choice(devices)))
            self.mules += ring
            self.rings.append(ring)

        # social communities -> friends lists
        pool = self.individuals[:]
        rng.shuffle(pool)
        self.communities, i = [], 0
        while i < len(pool):
            size = rng.randint(15, 40)
            self.communities.append(pool[i:i + size])
            i += size
        self.friends = {}
        for comm in self.communities:
            for a in comm:
                k = rng.randint(3, 8)
                fr = [rng.choice(comm) if rng.random() < 0.85 else rng.choice(self.individuals) for _ in range(k)]
                self.friends[a] = [f for f in set(fr) if f != a] or [rng.choice(self.individuals)]

    # ---------- legitimate traffic ----------
    def pick_merchant(self, city):
        rng = self.rng
        local = [m for m in self.merchants if self.accounts[m]["city"] == city]
        pool = local if local and rng.random() < 0.7 else self.merchants
        return rng.choices(pool, weights=[self.merch_pop[m] for m in pool])[0]

    def p2m(self, a, n):
        for _ in range(n):
            m = self.pick_merchant(self.accounts[a]["city"])
            cat = self.accounts[m]["merchant_category"]
            median = MERCHANT_CATS.get(cat, (700, 0))[0]
            status = "FAILED" if self.rng.random() < 0.01 else "SUCCESS"
            self.add(self.normal_time(), a, m, self.amount(median, 0.8), "P2M", "normal_p2m", status=status)

    def legit_traffic(self):
        c, rng = self.cfg, self.rng
        scale = c.days / 30
        for a in self.individuals:
            act = rng.lognormvariate(0, 0.5)
            for _ in range(poisson(rng, c.p2p_rate * act * scale)):
                status = "FAILED" if rng.random() < 0.01 else "SUCCESS"
                self.add(self.normal_time(), a, rng.choice(self.friends[a]), self.amount(500, 1.0, hi=50_000),
                         "P2P", "normal_p2p", status=status)
            self.p2m(a, poisson(rng, c.p2m_rate * act * scale))

        # salaries: employer fan-out on the 1st of each month (legit fan-out)
        paydays = [d for d in range(c.days) if (self.start + timedelta(days=d)).day == 1]
        emp_w = [rng.paretovariate(1.0) for _ in self.employers]
        salaried = {a: (rng.choices(self.employers, weights=emp_w)[0], self.amount(35_000, 0.5, 12_000, 200_000))
                    for a in self.individuals if rng.random() < 0.6}
        # rent: landlords receive from several tenants shortly after payday (legit fan-in,
        # and "big money in, big money out within hours" for the tenant)
        landlords = rng.sample(self.individuals, max(10, len(self.individuals) // 70))
        tenants = {a: (rng.choice(landlords), self.amount(15_000, 0.4, 6_000, 60_000))
                   for a in salaried if rng.random() < 0.25}
        for d in paydays:
            for a, (emp, sal) in salaried.items():
                t = self.start + timedelta(days=d, hours=10) + self.minutes(0, 120)
                self.add(t, emp, a, sal, "B2P", "salary")
                if a in tenants:
                    ll, rent = tenants[a]
                    self.add(t + self.minutes(30, 72 * 60), a, ll, rent, "P2P", "rent")

        # bill-split cycles among friends (legit cycles, but over days, uneven amounts)
        for _ in range(int(80 * c.accounts / 3000)):
            comm = rng.choice([cm for cm in self.communities if len(cm) >= 4])
            members = rng.sample(comm, rng.randint(3, 4))
            t = self.normal_time(rng.randrange(max(1, c.days - 7)))
            for i, a in enumerate(members):
                self.add(t, a, members[(i + 1) % len(members)], self.amount(600, 0.6, 50, 3000), "P2P", "bill_split")
                t += self.minutes(120, 72 * 60)

        # mules get a little cover traffic so they are not zero-history accounts
        for m in self.mules:
            old = self.accounts[m]["created_at"] < (self.start - timedelta(days=365)).date().isoformat()
            self.p2m(m, poisson(rng, 10 if old else 3))
            for _ in range(poisson(rng, 4 if old else 1)):
                self.add(self.normal_time(), m, rng.choice(self.individuals), self.amount(500, 1.0, hi=20_000),
                         "P2P", "normal_p2p")

    # ---------- fraud ----------
    def pick_mules(self, k, exclude=()):
        rng = self.rng
        rings = [r for r in self.rings if len(set(r) - set(exclude)) >= k]
        if rings and rng.random() < 0.7:
            return rng.sample([m for m in rng.choice(rings) if m not in exclude], k)
        return rng.sample([m for m in self.mules if m not in exclude], k)

    def pick_victims(self, k):
        pool = [a for a in self.individuals if a not in self.victims]
        v = self.rng.sample(pool, k)
        self.victims.update(v)
        return v

    def transfer(self, s, r, total, t, pattern, cid, max_split=1, ttype="P2P"):
        """Move `total` from s to r starting at t; splits over the UPI per-txn limit. Returns end time."""
        n = max(math.ceil(total / UPI_TXN_LIMIT), self.rng.randint(1, max_split))
        for part in self.split(total, n):
            if self.rng.random() < 0.06:  # failed attempt (e.g. limit exceeded) before success
                self.add(t, s, r, round(part * self.rng.uniform(1.05, 1.5)), ttype, pattern, cid, "FAILED")
                t += timedelta(seconds=self.rng.randint(20, 180))
            self.add(t, s, r, part, ttype, pattern, cid)
            t += timedelta(seconds=self.rng.randint(30, 600))
        for a in (s, r):
            self.cases[a].add(cid)
        return t

    def forward(self, total):
        """Mules keep a commission; sometimes round the forwarded amount."""
        f = total * self.rng.uniform(0.95, 0.99)
        return float(round(f, -2) if self.rng.random() < 0.4 else round(f))

    def victim_amount(self, median):
        if self.rng.random() < 0.15:
            return float(self.rng.choice([49_999, 99_999, 25_000, 50_000]))
        return self.amount(median, 0.7, 1_000, 99_999)

    def cash_out(self, m, total, t, pattern, cid):
        # 50%: withdrawn at ATM (leaves UPI, invisible). 50%: spent at digital-goods merchants.
        if self.rng.random() < 0.5:
            return
        spend = total * self.rng.uniform(0.85, 1.0)
        for part in self.split(spend, self.rng.randint(2, 4)):
            t += self.minutes(2, 40)
            self.transfer(m, self.rng.choice(self.digital), part, t, pattern, cid, ttype="P2M")

    def case_mule_chain(self, cid):
        p, rng = "mule_chain", self.rng
        chain = self.pick_mules(rng.randint(3, 6))
        t0, total = self.fraud_start(), 0.0
        last = t0
        for v in self.pick_victims(rng.randint(1, 3)):
            amt = self.victim_amount(30_000)
            last = max(last, self.transfer(v, chain[0], amt, t0 + self.minutes(0, 45), p, cid))
            total += amt
        for a, b in zip(chain, chain[1:]):
            total = self.forward(total)
            last = self.transfer(a, b, total, last + self.minutes(3, 90), p, cid, max_split=2)
        self.cash_out(chain[-1], total, last, p, cid)

    def case_fan_in_out(self, cid):
        p, rng = "fan_in_out", self.rng
        collector = self.pick_mules(1)[0]
        layer = self.pick_mules(rng.randint(4, 8), exclude={collector})
        t0, total = self.fraud_start(), 0.0
        last = t0
        for v in self.pick_victims(rng.randint(8, 20)):
            amt = self.victim_amount(6_000)
            last = max(last, self.transfer(v, collector, amt, t0 + self.minutes(0, 360), p, cid))
            total += amt
        t = last + self.minutes(10, 120)
        aggregator = self.pick_mules(1, exclude={collector, *layer})[0] if rng.random() < 0.5 else None
        agg_total, agg_last = 0.0, t
        for m, share in zip(layer, self.split(self.forward(total), len(layer))):
            end = self.transfer(collector, m, share, t + self.minutes(0, 60), p, cid)
            onward = self.forward(share)
            if aggregator:
                agg_last = max(agg_last, self.transfer(m, aggregator, onward, end + self.minutes(5, 120), p, cid))
                agg_total += onward
            else:
                self.cash_out(m, onward, end + self.minutes(5, 120), p, cid)
        if aggregator:
            self.cash_out(aggregator, agg_total, agg_last, p, cid)

    def case_circular(self, cid):
        p, rng = "circular", self.rng
        ring = self.pick_mules(rng.randint(3, 6))
        amount = self.victim_amount(50_000)
        last = self.transfer(self.pick_victims(1)[0], ring[0], amount, self.fraud_start(), p, cid)
        for _ in range(rng.randint(1, 3)):
            for i, a in enumerate(ring):
                amount = round(amount * rng.uniform(0.98, 1.0))
                last = self.transfer(a, ring[(i + 1) % len(ring)], amount, last + self.minutes(5, 60), p, cid)
        self.cash_out(ring[0], amount, last, p, cid)

    def plant_fraud(self):
        f = self.cfg.accounts / 3000
        n = 0
        for count, fn in ((int(10 * f), self.case_mule_chain),
                          (int(6 * f), self.case_fan_in_out),
                          (int(5 * f), self.case_circular)):
            for _ in range(max(1, count)):
                n += 1
                fn(f"C{n:03d}")

    # ---------- output ----------
    def anonymise(self):
        """Shuffle account/device ids so creation order does not leak who is a mule."""
        rng = self.rng
        ids = list(self.accounts)
        rng.shuffle(ids)
        amap = {old: f"ACC{i + 1:06d}" for i, old in enumerate(ids)}
        devs = sorted({a["device_id"] for a in self.accounts.values()})
        rng.shuffle(devs)
        dmap = {old: f"DEV{i + 1:06d}" for i, old in enumerate(devs)}
        accounts = {}
        for old, row in self.accounts.items():
            new = amap[old]
            row.update(account_id=new, device_id=dmap[row["device_id"]])
            row["vpa"] = f"{'m' if row['account_type'] != 'individual' else 'u'}{new[3:]}@{row.pop('vpa_handle')}"
            accounts[new] = row
        self.accounts = accounts
        self.role = {amap[k]: v for k, v in self.role.items()}
        self.cases = {amap[k]: v for k, v in self.cases.items()}
        self.victims = {amap[k] for k in self.victims}
        for t in self.txns:
            t["sender_id"], t["receiver_id"] = amap[t["sender_id"]], amap[t["receiver_id"]]
            t["device_id"] = dmap[t["device_id"]]

    def write(self, out):
        out = Path(out)
        (out / "labels").mkdir(parents=True, exist_ok=True)
        self.txns.sort(key=lambda t: t["timestamp"])
        acc_cols = ["account_id", "vpa", "account_type", "bank", "city", "created_at",
                    "kyc_level", "device_id", "merchant_category"]
        with open(out / "accounts.csv", "w", newline="") as f:
            w = csv.DictWriter(f, acc_cols)
            w.writeheader()
            for aid in sorted(self.accounts):
                w.writerow({k: self.accounts[aid][k] for k in acc_cols})

        txn_cols = ["txn_id", "timestamp", "sender_id", "receiver_id", "sender_vpa", "receiver_vpa",
                    "amount", "txn_type", "status", "device_id"]
        with open(out / "transactions.csv", "w", newline="") as f, \
                open(out / "labels" / "transaction_labels.csv", "w", newline="") as g:
            w, lw = csv.writer(f), csv.writer(g)
            w.writerow(txn_cols)
            lw.writerow(["txn_id", "is_fraud", "pattern", "case_id"])
            for i, t in enumerate(self.txns, 1):
                tid = f"TXN{i:07d}"
                w.writerow([tid, t["timestamp"].isoformat(sep=" ", timespec="seconds"), t["sender_id"],
                            t["receiver_id"], self.accounts[t["sender_id"]]["vpa"],
                            self.accounts[t["receiver_id"]]["vpa"], t["amount"], t["txn_type"],
                            t["status"], t["device_id"]])
                lw.writerow([tid, int(bool(t["case_id"])), t["pattern"], t["case_id"]])

        with open(out / "labels" / "account_labels.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["account_id", "role", "is_fraud_account", "was_victim", "fraud_case_ids"])
            for aid in sorted(self.accounts):
                role = self.role[aid]
                active = role == "mule" and bool(self.cases.get(aid))
                if role == "mule" and not active:
                    # recruited mule with no fraud flows yet: only linkable via shared devices
                    role = "dormant_mule"
                w.writerow([aid, role, int(active), int(aid in self.victims),
                            ";".join(sorted(self.cases.get(aid, ()))) if active or aid in self.victims else ""])

        fraud = [t for t in self.txns if t["case_id"]]
        summary = {
            "seed": self.cfg.seed, "start": self.cfg.start, "days": self.cfg.days,
            "accounts": len(self.accounts),
            "accounts_by_role": dict(Counter(
                "dormant_mule" if r == "mule" and not self.cases.get(a) else r for a, r in self.role.items())),
            "victims": len(self.victims),
            "transactions": len(self.txns),
            "transactions_by_pattern": dict(Counter(t["pattern"] for t in self.txns)),
            "fraud_cases": len({t["case_id"] for t in fraud}),
            "fraud_txn_share_pct": round(100 * len(fraud) / len(self.txns), 2),
            "fraud_amount_share_pct": round(100 * sum(t["amount"] for t in fraud) /
                                            sum(t["amount"] for t in self.txns), 2),
            "failed_txns": sum(t["status"] == "FAILED" for t in self.txns),
        }
        (out / "summary.json").write_text(json.dumps(summary, indent=2))
        return summary

    def validate(self):
        created = {a: r["created_at"] for a, r in self.accounts.items()}
        for t in self.txns:
            assert self.start <= t["timestamp"] < self.end, t
            assert t["sender_id"] != t["receiver_id"], t
            assert t["amount"] > 0, t
            assert created[t["sender_id"]] <= t["timestamp"].date().isoformat(), t

    def run(self):
        self.build_population()
        self.legit_traffic()
        self.plant_fraud()
        self.anonymise()
        self.validate()
        return self.write(self.cfg.out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--accounts", type=int, default=3000)
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--start", default="2026-11-01")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--mule-rate", type=float, default=0.03, help="share of accounts that are mules")
    ap.add_argument("--p2p-rate", type=float, default=6, help="avg P2P payments per user per 30 days")
    ap.add_argument("--p2m-rate", type=float, default=10, help="avg merchant payments per user per 30 days")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent.parent / "data"))
    cfg = ap.parse_args()
    if cfg.days < 5:
        ap.error("--days must be at least 5")
    print(json.dumps(Generator(cfg).run(), indent=2))


if __name__ == "__main__":
    main()
