"""Detectors. Each gives an account a strength from 0 to 1, a plain-English reason, and the
transaction ids behind it. Labels are never read.

Two exclusions keep ordinary behaviour out:
  * salary (B2P) is not counted as incoming money, so a victim or tenant who is paid and then
    pays someone does not look like a mule passing money on;
  * merchants and businesses are not scored, and merchant payments are ignored unless the
    category is a possible cash-out (see config/risk.yaml).
Collecting rent is not a signal by itself: fan-in counts only when the money quickly moves on.
"""
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from itertools import accumulate

import numpy as np

from .data import Dataset

HOUR = 3600
MAX_EVIDENCE = 40


@dataclass
class Signal:
    strength: float
    reason: str
    txn_ids: list[str] = field(default_factory=list)


@dataclass
class Transfer:
    """One or more payments between the same two accounts, minutes apart."""
    sender: str
    receiver: str
    amount: float
    start: int
    end: int
    txn_ids: list[str]
    country: str             # receiver's
    sender_country: str

    @property
    def crosses(self):
        return self.country != self.sender_country


@dataclass
class Detection:
    signals: dict[str, dict[str, Signal]]    # factor -> account -> Signal
    subjects: set[str]                       # accounts that are scored
    transfers: list[Transfer]


def inr(x):
    """Indian digit grouping: 1234567 -> ₹12,34,567"""
    s = str(int(round(x)))
    head, tail = s[:-3], s[-3:]
    parts = []
    while head:
        parts.insert(0, head[-2:])
        head = head[:-2]
    return "₹" + ",".join(parts + [tail])


def ramp(value, low, high):
    """0 below `low`, rising to 1 at `high`; `low` itself gives 0.5 when it is a minimum count."""
    if value < low:
        return 0.0
    return min(1.0, 0.5 + 0.5 * (value - low) / max(high - low, 1e-9))


def step_strength(table, n):
    """Look up the entry for the largest key <= n."""
    keys = [k for k in table if k <= n]
    return float(table[max(keys)]) if keys else 0.0


def build_transfers(ds: Dataset, cfg) -> list[Transfer]:
    cats = set(cfg["cash_out_categories"])
    cash_out = set(ds.accounts.index[ds.accounts["merchant_category"].isin(cats)])
    t = ds.txns
    keep = (t["status"] == "SUCCESS") & (
        (t["txn_type"] == "P2P") | ((t["txn_type"] == "P2M") & t["receiver_id"].isin(cash_out)))
    t = t[keep]
    gap = cfg["merge_gap_minutes"] * 60
    out, latest = [], {}
    for tid, s, r, amt, ts, country, origin in zip(t["txn_id"], t["sender_id"], t["receiver_id"], t["amount"],
                                                   t["ts"], t["country"], t["sender_country"]):
        ts = int(ts)
        cur = latest.get((s, r))
        if cur and ts - cur.end <= gap:
            cur.amount += amt
            cur.end = ts
            cur.txn_ids.append(tid)
        else:
            cur = latest[(s, r)] = Transfer(s, r, float(amt), ts, ts, [tid], country, origin)
            out.append(cur)
    out.sort(key=lambda x: (x.start, x.txn_ids[0]))
    return out


def match_flows(ins, outs, window):
    """First-in-first-out matching of money received to money sent within `window` seconds.
    Returns (amount forwarded, {out index: amount funded by recent inflow}, used in-transfers,
    {id of in-transfer: amount of it that moved on})."""
    queue, i, total = deque(), 0, 0.0
    funded, used, moved = {}, {}, defaultdict(float)
    for j, o in enumerate(outs):
        while i < len(ins) and ins[i].start <= o.start:
            queue.append([ins[i].amount, ins[i]])
            i += 1
        while queue and o.start - queue[0][1].end > window:
            queue.popleft()
        need = o.amount
        while queue and need > 0.5:
            take = min(need, queue[0][0])
            need -= take
            queue[0][0] -= take
            used[id(queue[0][1])] = queue[0][1]
            moved[id(queue[0][1])] += take
            if queue[0][0] <= 0.5:
                queue.popleft()
        if o.amount - need > 0:
            funded[j] = o.amount - need
            total += o.amount - need
    return total, funded, list(used.values()), moved


def one_to_one(ins, outs, funded, moved):
    """True when nearly all relayed money came from one person and went to one person. A single favour
    for a relative looks like this, so by itself it is weaker evidence than a relay between many."""
    by_sender, by_receiver = defaultdict(float), defaultdict(float)
    for t in ins:
        by_sender[t.sender] += moved.get(id(t), 0)
    for j, amount in funded.items():
        by_receiver[outs[j].receiver] += amount
    total = sum(by_receiver.values())
    return total > 0 and min(max(by_sender.values()), max(by_receiver.values())) >= 0.9 * total


class History:
    """What the payments before a given one say about the people in it.

    known(t):  the two had already paid each other, at least `separate_hours` earlier. The gap keeps
               payments of the same episode, such as a second round of a loop, from counting.
    repeats:   account -> [(occasion start, transfer)], for accounts that passed on money from new
               people on several separate occasions."""

    def __init__(self, transfers, cfg):
        self.cfg = cfg["history"]
        self.gap = self.cfg["separate_hours"] * HOUR
        self.first = {}
        for t in transfers:         # sorted by time
            if t.amount >= self.cfg["known_min_amount"]:
                self.first.setdefault(frozenset((t.sender, t.receiver)), t.start)
        self.repeats = {}

    def known(self, t):
        first = self.first.get(frozenset((t.sender, t.receiver)))
        return first is not None and t.start - first >= self.gap

    def note_relays(self, account, ins, passed):
        """Remember separate occasions on which money from someone new was almost all passed on."""
        found, senders = [], set()
        for t in ins:
            if (t.amount >= self.cfg["repeat_min_amount"] and t.sender not in senders and not self.known(t)
                    and passed.get(id(t), 0) >= self.cfg["repeat_min_share"] * t.amount
                    and (not found or t.start - found[-1].start >= self.gap)):
                found.append(t)
                senders.add(t.sender)
        if len(found) >= min(self.cfg["repeat_strength"]):
            self.repeats[account] = found

    def discount(self, share):
        """Multiplier for a signal when `share` of its payments were between people who knew each other."""
        return 1 - (1 - self.cfg["known_factor"]) * share

    def chain_discount(self, chain):
        """(multiplier, note) for a trail or loop. Nothing is taken off when anyone on it keeps relaying
        money from new people, because accomplices know each other too."""
        known = sum(map(self.known, chain))
        if not known or any(a in self.repeats for t in chain for a in (t.sender, t.receiver)):
            return 1.0, ""
        return self.discount(known / len(chain)), (
            f"; {known} of the {len(chain)} payments were between people who had paid each other before, "
            "so it counts for less")

    def relay_discount(self, account, ins, outs, funded, passed):
        """The same for one account's relays, by amount and over both sides."""
        total = sum(funded.values())
        if account in self.repeats or total <= 0:
            return 1.0
        known = sum(passed.get(id(t), 0) for t in ins if self.known(t))
        known += sum(x for j, x in funded.items() if self.known(outs[j]))
        return self.discount(min(1.0, known / (2 * total)))


def _ids(transfers):
    seen = dict.fromkeys(t for tr in transfers for t in tr.txn_ids)
    return list(seen)[:MAX_EVIDENCE]


def _windows(items, seconds):
    """Yield (start index, end index) of the longest window beginning at each item."""
    end = 0
    for start in range(len(items)):
        while end < len(items) and items[end].start - items[start].start <= seconds:
            end += 1
        yield start, end


def _distinct_windows(items, seconds, who):
    """Like _windows, plus the number of distinct people in each window, kept as a running count."""
    counts, distinct, seen_to = Counter(), 0, 0
    for s, e in _windows(items, seconds):
        for t in items[seen_to:e]:
            distinct += counts[who(t)] == 0
            counts[who(t)] += 1
        seen_to = e
        yield s, e, distinct
        counts[who(items[s])] -= 1
        distinct -= counts[who(items[s])] == 0


def _running(values):
    """prefix[e] - prefix[s] is the sum of values[s:e]"""
    return [0, *accumulate(values)]


def _link_transfers(transfers, ins, outs, cfg):
    """links[i] = later transfers that carry on roughly the same money from the receiver of i."""
    c = cfg["money_trail"]
    home_gap, abroad_gap = c["max_gap_hours"] * HOUR, c["cross_border_gap_hours"] * HOUR
    lo, hi = c["keep_ratio"]
    index = {id(t): i for i, t in enumerate(transfers)}
    starts = {a: [t.start for t in ts] for a, ts in outs.items()}
    links = [[] for _ in transfers]
    arrivals, pooled = {}, {}

    def pooled_before(b, gap):
        """Everything b's sender received in the `gap` before b."""
        key = id(b), gap
        if key not in pooled:
            if b.sender not in arrivals:
                xs = sorted(ins[b.sender], key=lambda x: x.end)
                arrivals[b.sender] = [x.end for x in xs], _running(x.amount for x in xs)
            ends, total = arrivals[b.sender]
            pooled[key] = total[bisect_right(ends, b.start)] - total[bisect_left(ends, b.start - gap)]
        return pooled[key]

    for i, a in enumerate(transfers):
        if a.amount < c["min_amount"] or a.receiver not in outs:
            continue
        when = starts[a.receiver]
        lo_i, hi_i = bisect_left(when, a.end), bisect_right(when, a.end + abroad_gap)
        if hi_i - lo_i > c["max_onward_payments"]:
            continue            # a hub such as a bank or business: a trail through it means nothing
        for b in outs[a.receiver][lo_i:hi_i]:
            # crossing a border takes longer than a domestic UPI payment
            gap = abroad_gap if a.crosses or b.crosses else home_gap
            if b.start - a.end > gap:
                continue
            if b.receiver == a.sender and lo <= b.amount / a.amount <= hi:
                continue        # straight back to the sender: a refund, not a trail
            ok = lo <= b.amount / a.amount <= hi
            if not ok and b.amount > a.amount:
                pool = pooled_before(b, gap)
                ok = pool > 0 and lo <= b.amount / pool <= hi
            if ok:
                links[i].append(index[id(b)])
    return links


def _route(chain):
    """', crossing IN → KH → IN' for a chain that leaves one country, else nothing."""
    stops = [chain[0].sender_country]
    for t in chain:
        if t.country != stops[-1]:
            stops.append(t.country)
    return f", crossing {' → '.join(stops)}" if len(stops) > 1 else ""


def _trails(transfers, links, cfg, put, history):
    c = cfg["money_trail"]
    n = len(transfers)
    before, prev = [1] * n, [None] * n        # hops up to and including i
    after, nxt = [1] * n, [None] * n
    for i in range(n):                         # links always point forward in time
        for j in links[i]:
            if before[i] + 1 > before[j]:
                before[j], prev[j] = before[i] + 1, i
    for i in range(n - 1, -1, -1):
        for j in links[i]:
            if after[j] + 1 > after[i]:
                after[i], nxt[i] = after[j] + 1, j
    for i, t in enumerate(transfers):
        hops = before[i] + after[i] - 1
        if hops < c["min_hops"]:
            continue
        path, k = [i], prev[i]
        while k is not None:
            path.insert(0, k)
            k = prev[k]
        k = nxt[i]
        while k is not None:
            path.append(k)
            k = nxt[k]
        strength = ramp(hops, c["min_hops"], c["full_hops"])
        last = after[i] == 1
        chain = [transfers[k] for k in path]
        factor, note = history.chain_discount(chain)
        minutes = (chain[-1].end - chain[0].start) // 60
        text = (f"{'End point' if last else 'Middle'} of a {hops}-hop money trail: about {inr(t.amount)} "
                f"moved through {hops + 1} accounts in {minutes // 60}h {minutes % 60}m{_route(chain)}{note}")
        # the first sender may be a victim, so only receivers on the trail are scored
        put(t.receiver, factor * strength * (0.6 if last else 1.0), text, _ids(chain))


def _cycles(transfers, links, cfg, put, history):
    c = cfg["cycle"]
    for i, first in enumerate(transfers):
        stack = [(i, [i])]
        steps = 0
        while stack and steps < 2000:
            steps += 1
            cur, path = stack.pop()
            for j in links[cur]:
                if len(path) >= c["max_hops"]:
                    continue
                t = transfers[j]
                if t.receiver == first.sender:
                    if len(path) + 1 >= c["min_hops"]:
                        loop = [transfers[k] for k in path + [j]]
                        members = {x.sender for x in loop}
                        factor, note = history.chain_discount(loop)
                        for a in members:
                            put(a, factor, f"Part of a {len(members)}-account loop: {inr(first.amount)} went round and "
                                        f"{inr(t.amount)} came back to where it started{_route(loop)}{note}", _ids(loop))
                elif t.receiver not in {transfers[k].sender for k in path}:
                    stack.append((j, path + [j]))


def detect(ds: Dataset, cfg) -> Detection:
    """Run every detector that does not depend on other accounts' scores or on complaints."""
    signals = defaultdict(dict)
    subjects = set(ds.accounts.index[ds.accounts["account_type"] == "individual"])

    def putter(factor):
        def put(account, strength, reason, txn_ids=()):
            if account in subjects and strength > 0.01:
                old = signals[factor].get(account)
                if old is None or strength > old.strength:
                    signals[factor][account] = Signal(round(float(min(strength, 1.0)), 4), reason,
                                                      list(txn_ids)[:MAX_EVIDENCE])
        return put

    transfers = build_transfers(ds, cfg)
    ins, outs = defaultdict(list), defaultdict(list)
    for t in transfers:
        ins[t.receiver].append(t)
        outs[t.sender].append(t)
    for ts in ins.values():
        ts.sort(key=lambda t: t.start)

    # first pass over the accounts, because a trail needs to know about everyone on it
    history, relays = History(transfers, cfg), {}
    for a in sorted(subjects & set(ins) & set(outs)):
        relays[a] = match_flows(ins[a], outs[a], cfg["pass_through"]["window_hours"] * HOUR)
        history.note_relays(a, ins[a], relays[a][3])
    for a, found in history.repeats.items():
        putter("repeat_relay")(
            a, step_strength(cfg["history"]["repeat_strength"], len(found)),
            f"On {len(found)} separate occasions, received money from someone new and passed on at least "
            f"{cfg['history']['repeat_min_share']:.0%} of it within {cfg['pass_through']['window_hours']} hours",
            _ids(found))

    links = _link_transfers(transfers, ins, outs, cfg)
    _trails(transfers, links, cfg, putter("money_trail"), history)
    _cycles(transfers, links, cfg, putter("cycle"), history)

    inflows = np.array([t.amount for t in transfers if t.receiver in subjects]) if transfers else np.array([1.0])
    ua = cfg["unusual_amount"]
    p_low, p_high = np.percentile(inflows, [ua["low_percentile"], ua["high_percentile"]]) if len(inflows) else (1, 2)

    pt, fan, bu, cb = cfg["pass_through"], cfg["fan_in_out"], cfg["burst"], cfg["cross_border"]
    risky = set(cb["high_risk_countries"])
    # sorted so that results do not depend on set order
    for a in sorted(subjects & (set(ins) | set(outs))):
        ai, ao = ins.get(a, []), outs.get(a, [])
        received = sum(t.amount for t in ai)

        # money received and quickly sent on
        moved, funded, used, passed = relays.get(a) or (0.0, {}, [], {})
        ratio = moved / received if received else 0.0
        if ratio >= pt["min_ratio"]:
            onward = [ao[j] for j in funded]
            putter("pass_through")(
                a, ratio * min(1.0, moved / pt["full_amount"])
                * (cfg["one_to_one_factor"] if one_to_one(ai, ao, funded, passed) else 1.0)
                * history.relay_discount(a, ai, ao, funded, passed),
                f"Sent on {ratio:.0%} of the {inr(received)} received, within {pt['window_hours']} hours",
                _ids(sorted(used + onward, key=lambda t: -t.amount)))

        # many senders in, then out again
        best = None
        for s, e, senders in _distinct_windows(ai, fan["in_window_hours"] * HOUR, lambda t: t.sender):
            if senders >= fan["in_min_senders"] and (best is None or senders > best[0]):
                best = (senders, ai[s:e])
        if best and ratio >= pt["min_ratio"]:
            total = sum(t.amount for t in best[1])
            putter("fan_in_out")(
                a, ramp(best[0], fan["in_min_senders"], fan["in_full_senders"]) * ratio,
                f"{best[0]} different people paid in {inr(total)} within {fan['in_window_hours']} hours, "
                f"and {ratio:.0%} of all money received moved on", _ids(best[1]))

        # recently received money spread over many receivers
        best = None
        sent, from_inflow = _running(t.amount for t in ao), _running(funded.get(k, 0) for k in range(len(ao)))
        for s, e, receivers in _distinct_windows(ao, fan["out_window_hours"] * HOUR, lambda t: t.receiver):
            total = sent[e] - sent[s]
            if receivers >= fan["out_min_receivers"] and total >= fan["out_min_amount"]:
                share = (from_inflow[e] - from_inflow[s]) / total
                score = ramp(receivers, fan["out_min_receivers"], fan["out_full_receivers"]) * share
                if best is None or score > best[0]:
                    best = (score, receivers, total, share, ao[s:e])
        if best and best[3] >= 0.5:
            putter("fan_in_out")(
                a, best[0], f"Split {inr(best[2])} between {best[1]} accounts within {fan['out_window_hours']} hours, "
                            f"{best[3]:.0%} of it from money just received", _ids(best[4]))

        # bursts of activity
        both = sorted(ai + ao, key=lambda t: t.start)
        best = None
        amounts, payments = _running(t.amount for t in both), _running(len(t.txn_ids) for t in both)
        for s, e in _windows(both, bu["window_hours"] * HOUR):
            count = payments[e] - payments[s]
            if count >= bu["min_count"] and (best is None or count > best[0]):
                total = amounts[e] - amounts[s]
                if total >= bu["min_amount"]:
                    best = (count, total, both[s:e])
        if best:
            putter("burst")(a, ramp(best[0], bu["min_count"], bu["full_count"]),
                            f"{best[0]} payments worth {inr(best[1])} within {bu['window_hours']} hours", _ids(best[2]))

        # unusually large money in (large money out would point at victims)
        if ai:
            top = max(ai, key=lambda t: t.amount)
            if top.amount > p_low:
                x = (np.log(top.amount) - np.log(p_low)) / max(np.log(p_high) - np.log(p_low), 1e-9)
                putter("unusual_amount")(
                    a, min(1.0, 0.3 + 0.7 * x),
                    f"Received {inr(top.amount)} from one sender, more than {ua['low_percentile']}% of transfers",
                    top.txn_ids)

        # Money crossing a border on both sides of a quick relay. What counts is how much of it was
        # just passing through. A country on the list only strengthens that; alone it adds nothing.
        sent = [j for j, t in enumerate(ao) if t.crosses]
        got = [t for t in ai if t.crosses]
        if sent or got:
            _, quick, _, passed = match_flows(ai, ao, cb["window_hours"] * HOUR)
            scale = cfg["one_to_one_factor"] if one_to_one(ai, ao, quick, passed) else 1.0
            scale *= history.relay_discount(a, ai, ao, quick, passed)

        def relay_strength(total, share, countries):
            low, high = cb["relay_share"]
            relay = min(1.0, max(0.0, (share - low) / (high - low))) * min(1.0, total / cb["full_amount"])
            boost = cb["high_risk_boost"] if set(countries) & risky else 0.0
            return scale * relay * (1 - cb["high_risk_boost"] + boost)

        if sent:
            total = sum(ao[j].amount for j in sent)
            share = sum(quick.get(j, 0) for j in sent) / total
            countries = sorted({ao[j].country for j in sent})
            putter("cross_border")(
                a, relay_strength(total, share, countries),
                f"Sent {inr(total)} to another country ({', '.join(countries)}), {share:.0%} of it within "
                f"{cb['window_hours']} hours of receiving it", _ids([ao[j] for j in sent]))
        if got:
            total = sum(t.amount for t in got)
            share = sum(passed.get(id(t), 0) for t in got) / total
            countries = sorted({t.sender_country for t in got})
            putter("cross_border_in")(
                a, relay_strength(total, share, countries),
                f"Received {inr(total)} from another country ({', '.join(countries)}) and moved {share:.0%} of it on "
                f"within {cb['window_hours']} hours", _ids(got))

    _shared_devices(ds, cfg, putter("shared_devices"))
    return Detection(dict(signals), subjects, transfers)


def device_groups(ds: Dataset) -> dict[str, set[str]]:
    """device -> accounts registered on it or paying from it."""
    groups = defaultdict(set)
    for a, d in zip(ds.accounts["account_id"], ds.accounts["device_id"]):
        if d:
            groups[d].add(a)
    pairs = ds.txns[["sender_id", "device_id"]].drop_duplicates()
    for a, d in zip(pairs["sender_id"], pairs["device_id"]):
        if d:
            groups[d].add(a)
    return dict(groups)


def _shared_devices(ds, cfg, put):
    for device, members in device_groups(ds).items():
        strength = step_strength(cfg["shared_devices"]["strength"], len(members))
        for a in members:
            put(a, strength, f"Uses device {device}, shared by {len(members)} accounts")
