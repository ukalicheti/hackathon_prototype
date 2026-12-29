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
    complaints.csv                victim complaints, including some false ones (detector may use)
    labels/complaint_labels.csv   ground truth - for evaluation only
    summary.json                  counts per role / pattern

Planted fraud patterns:
    mule_chain   victim(s) -> M1 -> M2 -> ... -> cash-out, minutes between hops
    fan_in_out   many victims -> collector -> several mules -> (aggregator) -> cash-out
    circular     money loops around a ring of mules 1-3 times, then exits
    cross_border victims -> collector -> mules -> account abroad -> 1-3 more accounts abroad
    inbound      victims abroad -> foreign collector -> Indian mule -> several mules
    border_cycle money leaves India, moves between accounts abroad, and comes back

`amount` is always INR. International rows also carry both countries (`sender_country`, and
`country` for the receiver) and the currency of the foreign side (the sender's if both are foreign), the
currency, the FX rate (INR per unit) and the foreign amount.

Legitimate "hard negatives" (so detection is not trivial):
    salary fan-out from employers, rent fan-in to landlords, salary-in/rent-out
    within hours, small bill-split cycles among friends, family device sharing,
    recently opened legitimate accounts, busy merchants with huge fan-in,
    travellers paying abroad, family remittances both ways (some with high-risk corridors,
    some partly passed on), freelancers paid from abroad, tourists paying Indian merchants,
    everyday payments between people and merchants abroad,
    friends passing money along a chain within minutes (some have paid each other before, some not),
    and complaints filed against innocent accounts.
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
# Simulated cross-border corridors: country -> (currency, INR per unit, legit weight, fraud weight).
# Rates are fixed, approximate values. Not every corridor here is live on real UPI.
CORRIDORS = {
    "AE": ("AED", 24.0, 30, 20), "SG": ("SGD", 66.0, 25, 8), "NP": ("NPR", 0.625, 15, 4),
    "FR": ("EUR", 98.0, 8, 0), "LK": ("LKR", 0.29, 6, 3), "TH": ("THB", 2.6, 12, 15),
    "KH": ("USD", 88.0, 2, 30), "MM": ("MMK", 0.042, 2, 20),
}
FRAUD_COMPLAINTS = ["investment_scam", "impersonation", "task_scam", "phishing", "unknown_debit"]
FALSE_COMPLAINTS = ["wrong_transfer", "goods_not_received", "unknown_debit", "payment_dispute"]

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


def flow(t):
    """domestic, outgoing (India to abroad), incoming (abroad to India) or abroad (foreign to foreign)"""
    home = t["sender_country"] == "IN", t["country"] == "IN"
    return {(True, True): "domestic", (True, False): "outgoing", (False, True): "incoming"}.get(home, "abroad")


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
        self.complaints = []                 # (complaint row, disputed txn, genuine?)
        self._acc = self._dev = 0

    # ---------- helpers ----------
    def minutes(self, lo, hi):
        return timedelta(minutes=self.rng.uniform(lo, hi))

    def new_device(self):
        self._dev += 1
        return f"D{self._dev}"

    def new_account(self, account_type, role, age_days, kyc="FULL", device=None, category="", city=None,
                    country="IN"):
        self._acc += 1
        aid = f"A{self._acc}"
        bank, handle, _ = self.rng.choices(BANKS, weights=[b[2] for b in BANKS])[0]
        if country != "IN":
            bank, handle, city = f"{country}-PARTNER", f"intl{country.lower()}", "Overseas"
        self.accounts[aid] = dict(
            account_id=aid, vpa_handle=handle, account_type=account_type, bank=bank,
            city=city or self.rng.choices(CITIES, weights=CITY_W)[0],
            created_at=(self.start - timedelta(days=age_days)).date().isoformat(),
            kyc_level=kyc, device_id=device or self.new_device(), merchant_category=category, country=country,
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
        country, origin = self.accounts[r]["country"], self.accounts[s]["country"]
        foreign = origin if origin != "IN" else country
        currency, fx = CORRIDORS[foreign][:2] if foreign != "IN" else ("INR", 1.0)
        self.txns.append(dict(
            sender_country=origin, country=country, currency=currency, fx_rate=fx, foreign_amount=round(amt / fx, 2),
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

        # overseas merchants and relatives (legit cross-border receivers)
        codes = list(CORRIDORS)
        legit_w = [CORRIDORS[k][2] for k in codes]
        self.foreign_merchants = [
            self.new_account("merchant", "merchant", rng.uniform(200, 2500), category="travel", country=k)
            for k in codes for _ in range(max(1, c.accounts // 1500))]
        self.relatives = {}
        for a in rng.sample(self.individuals, max(6, int(n_ind * 0.015))):
            k = rng.choices(codes, weights=legit_w)[0]
            self.relatives[a] = self.new_account("individual", "normal", rng.uniform(200, 2500), country=k)
        self.foreign_people = [
            self.new_account("individual", "normal", rng.uniform(100, 2500),
                             country=rng.choices(codes, weights=legit_w)[0])
            for _ in range(max(24, int(c.accounts * 0.025)))]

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
                self.friends[a] = [f for f in dict.fromkeys(fr) if f != a] or [rng.choice(self.individuals)]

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
        # small populations transact a little more so demos still have enough traffic
        expected = len(self.individuals) * (c.p2p_rate + c.p2m_rate) * scale
        boost = max(1.0, min(2.0, 1.1 * c.min_txns / expected)) if c.accounts >= 500 else 1.0
        for a in self.individuals:
            act = rng.lognormvariate(0, 0.5)
            for _ in range(poisson(rng, c.p2p_rate * act * scale * boost)):
                status = "FAILED" if rng.random() < 0.01 else "SUCCESS"
                self.add(self.normal_time(), a, rng.choice(self.friends[a]), self.amount(500, 1.0, hi=50_000),
                         "P2P", "normal_p2p", status=status)
            self.p2m(a, poisson(rng, c.p2m_rate * act * scale * boost))

        # travellers paying abroad, and remittances to relatives
        for a in rng.sample(self.individuals, max(6, int(len(self.individuals) * 0.02))):
            m = rng.choices(self.foreign_merchants, weights=[
                CORRIDORS[self.accounts[f]["country"]][2] for f in self.foreign_merchants])[0]
            day = rng.randrange(max(1, c.days - 5))
            for _ in range(rng.randint(3, 8)):
                self.add(self.normal_time(day + rng.randrange(5)), a, m, self.amount(1800, 0.8), "P2M", "travel")
        for a, rel in self.relatives.items():
            for _ in range(rng.randint(1, 2)):
                self.add(self.normal_time(), a, rel, self.amount(12_000, 0.6, 1_000, 60_000), "P2P", "remittance")

        self.incoming_and_foreign(scale)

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

    def incoming_and_foreign(self, scale):
        """Ordinary money from abroad into India, and ordinary payments between foreign accounts."""
        rng, people = self.rng, self.foreign_people
        where = {a: self.accounts[a]["country"] for a in people + self.foreign_merchants}
        for a in people:
            near = [b for b in people if b != a and where[b] == where[a]]
            others = [b for b in people if b != a]
            shops = [m for m in self.foreign_merchants if where[m] == where[a]]
            for _ in range(poisson(rng, 4 * scale)):
                to = rng.choice(near if near and rng.random() < 0.8 else others)
                self.add(self.normal_time(), a, to, self.amount(1500, 0.9, hi=60_000), "P2P", "foreign_p2p")
            for _ in range(poisson(rng, 6 * scale)):
                self.add(self.normal_time(), a, rng.choice(shops), self.amount(1200, 0.8), "P2M", "foreign_p2m")
        # tourists paying Indian merchants
        for a in rng.sample(people, max(4, len(people) // 3)):
            day, city = rng.randrange(max(1, self.cfg.days - 5)), rng.choices(CITIES, weights=CITY_W)[0]
            for _ in range(rng.randint(3, 8)):
                self.add(self.normal_time(day + rng.randrange(5)), a, self.pick_merchant(city),
                         self.amount(1500, 0.8), "P2M", "tourist")
        # families in India receiving money; some pass part of it to a relative soon after
        for a in rng.sample(self.individuals, max(8, int(len(self.individuals) * 0.025))):
            sender = rng.choice(people)
            for _ in range(rng.randint(1, 2)):
                t, amt = self.normal_time(), self.amount(25_000, 0.6, 3_000, 95_000)
                self.add(t, sender, a, amt, "P2P", "remittance_in")
                kind = rng.random()
                if kind < 0.55:     # most share a part; some were only collecting it for a relative
                    part = rng.uniform(0.1, 0.5) if kind < 0.4 else rng.uniform(0.85, 1.0)
                    self.add(t + self.minutes(60, 24 * 60), a, rng.choice(self.friends[a]), round(amt * part),
                             "P2P", "remittance_shared" if kind < 0.4 else "remittance_forwarded")
        # freelancers paid by clients abroad
        for a in rng.sample(self.individuals, max(4, int(len(self.individuals) * 0.008))):
            for client in rng.sample(people, rng.randint(1, 2)):
                for _ in range(rng.randint(1, 3)):
                    self.add(self.normal_time(), client, a, self.amount(20_000, 0.6, 4_000, 95_000),
                             "P2P", "freelance_in")

    def friend_chains(self):
        """A sends money to a friend, who sends it to a friend, and so on within minutes. Whether they have
        paid each other before is left to their ordinary payments, so some of these look like strangers.
        Uses its own random numbers, so the rest of the dataset stays the same for a given seed."""
        rng = random.Random(f"friends-{self.cfg.seed}")
        for _ in range(max(6, int(30 * self.cfg.accounts / 3000))):
            chain = [rng.choice(self.individuals)]
            for _ in range(rng.randint(2, 4)):
                near = [f for f in self.friends[chain[-1]] if f not in chain]
                if near:
                    chain.append(rng.choice(near))
            amount = min(max(rng.lognormvariate(math.log(12_000), 0.8), 1_000), 90_000)
            t = self.start + timedelta(days=rng.randrange(self.cfg.days), hours=rng.randint(8, 21),
                                       minutes=rng.randrange(60))
            for a, b in zip(chain, chain[1:]):
                self.add(t, a, b, float(round(amount)), "P2P", "friend_chain")
                amount *= rng.uniform(0.9, 1.0)
                t += timedelta(minutes=rng.uniform(2, 60))

    # ---------- fraud ----------
    def pick_mules(self, k, exclude=()):
        rng = self.rng
        rings = [r for r in self.rings if len(set(r) - set(exclude)) >= k]
        if rings and rng.random() < 0.7:
            return rng.sample([m for m in rng.choice(rings) if m not in exclude], k)
        return rng.sample([m for m in self.mules if m not in exclude], k)

    def pick_victims(self, k, among=None):
        pool = [a for a in among or self.individuals if a not in self.victims]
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

    def case_cross_border(self, cid):
        p, rng = "cross_border", self.rng
        collector = self.pick_mules(1)[0]
        layer = self.pick_mules(rng.randint(2, 4), exclude={collector})
        t0, total = self.fraud_start(), 0.0
        last = t0
        for v in self.pick_victims(rng.randint(2, 6)):
            amt = self.victim_amount(35_000)
            last = max(last, self.transfer(v, collector, amt, t0 + self.minutes(0, 180), p, cid))
            total += amt
        abroad = {}
        for m, share in zip(layer, self.split(self.forward(total), len(layer))):
            end = self.transfer(collector, m, share, last + self.minutes(5, 90), p, cid)
            if len(abroad) < 2:
                abroad[self.foreign_mule()] = [0.0, end]
            dest = rng.choice(list(abroad))
            share = self.forward(share)
            end = self.transfer(m, dest, share, end + self.minutes(5, 180), p, cid, max_split=2)
            abroad[dest] = [abroad[dest][0] + share, max(abroad[dest][1], end)]
        # layering continues abroad: the first foreign account is rarely the last one
        for f, (amount, end) in abroad.items():
            for _ in range(rng.randint(1, 3) if amount else 0):
                nxt, amount = self.foreign_mule(), self.forward(amount)
                end = self.transfer(f, nxt, amount, end + self.minutes(20, 480), p, cid)
                f = nxt

    def foreign_mule(self):
        codes = list(CORRIDORS)
        k = self.rng.choices(codes, weights=[CORRIDORS[x][3] for x in codes])[0]
        return self.new_account("individual", "foreign_mule", self.rng.uniform(10, 300), "MIN", country=k)

    def case_inbound(self, cid):
        """Victims abroad -> foreign collector -> Indian mule -> several mules, within hours."""
        p, rng = "inbound", self.rng
        collector, receiver = self.foreign_mule(), self.pick_mules(1)[0]
        layer = self.pick_mules(rng.randint(2, 4), exclude={receiver})
        t0, total = self.fraud_start(), 0.0
        last = t0
        for v in self.pick_victims(rng.randint(2, 5), self.foreign_people):
            amt = self.victim_amount(35_000)
            last = max(last, self.transfer(v, collector, amt, t0 + self.minutes(0, 240), p, cid))
            total += amt
        total = self.forward(total)
        last = self.transfer(collector, receiver, total, last + self.minutes(10, 480), p, cid)
        for m, share in zip(layer, self.split(self.forward(total), len(layer))):
            end = self.transfer(receiver, m, share, last + self.minutes(3, 90), p, cid)
            self.cash_out(m, self.forward(share), end + self.minutes(5, 120), p, cid)

    def case_border_cycle(self, cid):
        """Money leaves India, moves between accounts abroad, and returns to where it started."""
        p, rng = "border_cycle", self.rng
        home = self.pick_mules(rng.randint(1, 2))
        ring = [home[0]] + [self.foreign_mule() for _ in range(rng.randint(2, 3))] + home[1:]
        amount = self.victim_amount(60_000)
        last = self.transfer(self.pick_victims(1)[0], ring[0], amount, self.fraud_start(), p, cid)
        for _ in range(rng.randint(1, 2)):
            for i, a in enumerate(ring):
                amount = round(amount * rng.uniform(0.96, 0.995))
                last = self.transfer(a, ring[(i + 1) % len(ring)], amount, last + self.minutes(10, 360), p, cid)
        self.cash_out(ring[0], amount, last, p, cid)

    def file_complaints(self):
        """About 65% of victims report; some innocent accounts are reported too."""
        rng = self.rng
        lost = {}
        for t in self.txns:
            if t["case_id"] and t["sender_id"] in self.victims and t["status"] == "SUCCESS":
                lost.setdefault(t["sender_id"], t)
        def file(t, category, genuine):
            delay = timedelta(hours=min(rng.lognormvariate(math.log(20), 1.0), 24 * 10))
            self.complaints.append((dict(
                filed_at=t["timestamp"] + delay, complainant_id=t["sender_id"],
                reported_account_id=t["receiver_id"], amount=t["amount"], category=category), t, genuine))
        for v in sorted(lost):
            if rng.random() < self.cfg.report_rate:
                file(lost[v], rng.choice(FRAUD_COMPLAINTS), 1)
        n_false = max(3, round(0.2 * len(self.complaints)))
        legit = [t for t in self.txns if t["pattern"] in ("normal_p2p", "normal_p2m", "rent")
                 and t["status"] == "SUCCESS" and self.role[t["receiver_id"]] != "mule"]
        for t in rng.sample(legit, n_false):
            file(t, rng.choice(FALSE_COMPLAINTS), 0)

    def plant_fraud(self):
        f = self.cfg.accounts / 3000
        n = 0
        for count, fn in ((int(10 * f), self.case_mule_chain),
                          (int(6 * f), self.case_fan_in_out),
                          (int(5 * f), self.case_circular),
                          (int(4 * f), self.case_cross_border),
                          (int(4 * f), self.case_inbound),
                          (int(3 * f), self.case_border_cycle)):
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
        for row, _, _ in self.complaints:
            for k in ("complainant_id", "reported_account_id"):
                row[k] = amap[row[k]]

    def write(self, out):
        out = Path(out)
        (out / "labels").mkdir(parents=True, exist_ok=True)
        self.txns.sort(key=lambda t: t["timestamp"])
        acc_cols = ["account_id", "vpa", "account_type", "bank", "city", "created_at",
                    "kyc_level", "device_id", "merchant_category", "country"]
        with open(out / "accounts.csv", "w", newline="") as f:
            w = csv.DictWriter(f, acc_cols)
            w.writeheader()
            for aid in sorted(self.accounts):
                w.writerow({k: self.accounts[aid][k] for k in acc_cols})

        txn_cols = ["txn_id", "timestamp", "sender_id", "receiver_id", "sender_vpa", "receiver_vpa",
                    "amount", "txn_type", "status", "device_id", "sender_country", "country", "currency", "fx_rate", "foreign_amount"]
        with open(out / "transactions.csv", "w", newline="") as f, \
                open(out / "labels" / "transaction_labels.csv", "w", newline="") as g:
            w, lw = csv.writer(f), csv.writer(g)
            w.writerow(txn_cols)
            lw.writerow(["txn_id", "is_fraud", "pattern", "case_id"])
            for i, t in enumerate(self.txns, 1):
                tid = t["txn_id"] = f"TXN{i:07d}"
                w.writerow([tid, t["timestamp"].isoformat(sep=" ", timespec="seconds"), t["sender_id"],
                            t["receiver_id"], self.accounts[t["sender_id"]]["vpa"],
                            self.accounts[t["receiver_id"]]["vpa"], t["amount"], t["txn_type"],
                            t["status"], t["device_id"], t["sender_country"], t["country"], t["currency"], t["fx_rate"],
                            t["foreign_amount"]])
                lw.writerow([tid, int(bool(t["case_id"])), t["pattern"], t["case_id"]])

        self.complaints.sort(key=lambda c: c[0]["filed_at"])
        with open(out / "complaints.csv", "w", newline="") as f, \
                open(out / "labels" / "complaint_labels.csv", "w", newline="") as g:
            w, lw = csv.writer(f), csv.writer(g)
            w.writerow(["complaint_id", "filed_at", "complainant_id", "reported_account_id", "txn_id",
                        "amount", "category"])
            lw.writerow(["complaint_id", "is_genuine", "case_id"])
            for i, (row, t, genuine) in enumerate(self.complaints, 1):
                cid = f"CMP{i:05d}"
                w.writerow([cid, row["filed_at"].isoformat(sep=" ", timespec="seconds"), row["complainant_id"],
                            row["reported_account_id"], t["txn_id"], row["amount"], row["category"]])
                lw.writerow([cid, genuine, t["case_id"]])

        with open(out / "labels" / "account_labels.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["account_id", "role", "is_fraud_account", "was_victim", "fraud_case_ids"])
            for aid in sorted(self.accounts):
                role = self.role[aid]
                active = role in ("mule", "foreign_mule") and bool(self.cases.get(aid))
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
            "complaints": len(self.complaints),
            "false_complaints": sum(not g for _, _, g in self.complaints),
            "international_txns": dict(Counter(flow(t) for t in self.txns if flow(t) != "domestic")),
            "international_fraud_txns": dict(Counter(flow(t) for t in fraud if flow(t) != "domestic")),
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
        self.file_complaints()
        self.friend_chains()
        self.anonymise()
        self.validate()
        return self.write(self.cfg.out)


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--accounts", type=int, default=3000)
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--start", default="2026-11-01")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--mule-rate", type=float, default=0.03, help="share of accounts that are mules")
    ap.add_argument("--p2p-rate", type=float, default=6, help="avg P2P payments per user per 30 days")
    ap.add_argument("--p2m-rate", type=float, default=10, help="avg merchant payments per user per 30 days")
    ap.add_argument("--min-txns", type=int, default=10_000,
                    help="aim for at least this many transactions (500+ accounts)")
    ap.add_argument("--report-rate", type=float, default=0.65, help="share of victims who complain")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent.parent / "data"))
    cfg = ap.parse_args(argv)
    if cfg.days < 5:
        ap.error("--days must be at least 5")
    if cfg.accounts < 100:
        ap.error("--accounts must be at least 100")
    return cfg


def main():
    cfg = parse_args()
    print(json.dumps(Generator(cfg).run(), indent=2))


if __name__ == "__main__":
    main()
