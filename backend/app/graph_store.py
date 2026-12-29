"""Graph queries. Neo4j is used when it is reachable; otherwise the same queries run in memory,
so the app still works (and can be tested) without a database."""
import logging
from collections import defaultdict

from neo4j import GraphDatabase
from neo4j.exceptions import DriverError, Neo4jError

from .config import settings
from .data import Dataset

log = logging.getLogger(__name__)
HOUR = 3600
FOREVER = 1 << 40
TXN_FIELDS = ["txn_id", "sender_id", "receiver_id", "amount", "ts", "txn_type", "country", "sender_country"]
SCHEMA = 2      # raise this when the stored graph changes shape, so old graphs are reloaded


def _records(ds: Dataset, cash_out_categories):
    """Successful payments as dicts. `follow` marks those a money trail may pass through."""
    cash_out = set(ds.accounts.index[ds.accounts["merchant_category"].isin(cash_out_categories)])
    t = ds.txns[ds.txns["status"] == "SUCCESS"]
    rows = t[TXN_FIELDS].to_dict("records")
    for r in rows:
        r["follow"] = r["txn_type"] == "P2P" or (r["txn_type"] == "P2M" and r["receiver_id"] in cash_out)
    return rows


def _pair(source, target, amount, count, first_ts, last_ts):
    return dict(source=source, target=target, amount=round(float(amount), 2), count=int(count),
                first_ts=int(first_ts), last_ts=int(last_ts))


class MemoryGraph:
    name = "memory"

    def __init__(self, ds: Dataset, cash_out_categories):
        self.accounts = [(a, v.lower()) for a, v in zip(ds.accounts["account_id"], ds.accounts["vpa"])]
        self.out, self.into = defaultdict(list), defaultdict(list)
        for r in _records(ds, cash_out_categories):
            self.out[r["sender_id"]].append(r)
            self.into[r["receiver_id"]].append(r)

    def search(self, q, limit):
        q = q.lower()
        return sorted(a for a, v in self.accounts if q in a.lower() or q in v)[:limit]

    def pairs(self, ids, limit):
        """Total flow between each pair of accounts where one side is in `ids`, largest first."""
        agg = {}
        rows = {r["txn_id"]: r for a in ids for r in self.out.get(a, []) + self.into.get(a, [])}
        for r in rows.values():
            e = agg.setdefault((r["sender_id"], r["receiver_id"]), [0.0, 0, r["ts"], r["ts"]])
            e[0] += r["amount"]
            e[1] += 1
            e[2], e[3] = min(e[2], r["ts"]), max(e[3], r["ts"])
        out = [_pair(s, t, *v) for (s, t), v in agg.items()]
        return sorted(out, key=lambda p: (-p["amount"], p["source"], p["target"]))[:limit]

    def steps(self, frontier, forward):
        side = self.out if forward else self.into
        found = {}
        for f in frontier:
            for r in side.get(f["id"], []):
                if r["follow"] and f["lo"] <= r["ts"] <= f["hi"] and r["amount"] >= f["min"]:
                    found[r["txn_id"]] = {k: r[k] for k in TXN_FIELDS}
        return sorted(found.values(), key=lambda r: (r["ts"], r["txn_id"]))

    def set_scores(self, scores):
        pass

    def close(self):
        pass


class Neo4jGraph:
    name = "neo4j"

    def __init__(self, driver):
        self.driver = driver

    @classmethod
    def connect(cls):
        driver = GraphDatabase.driver(settings.neo4j_uri, auth=(settings.neo4j_user, settings.neo4j_password),
                                      connection_timeout=3,
                                      notifications_min_severity="OFF")
        try:
            driver.verify_connectivity()
        except Exception:
            driver.close()
            raise
        return cls(driver)

    def _run(self, query, **params):
        return self.driver.execute_query(query, **params).records

    def is_loaded(self, ds: Dataset):
        rows = self._run("MATCH (d:Dataset) RETURN d.id AS id, d.schema AS schema")
        return bool(rows) and rows[0].values() == [ds.dataset_id, SCHEMA]

    def load(self, ds: Dataset, cash_out_categories, batch=5000):
        """Replace the graph with this dataset, unless it is already loaded."""
        if self.is_loaded(ds):
            return False
        self._run("MATCH (d:Dataset) DELETE d")     # marks the graph incomplete until the end
        with self.driver.session() as s:
            s.run("MATCH (a:Account) CALL (a) { DETACH DELETE a } IN TRANSACTIONS OF 1000 ROWS").consume()
        self._run("CREATE CONSTRAINT account_id IF NOT EXISTS FOR (a:Account) REQUIRE a.id IS UNIQUE")
        self._run("CALL db.awaitIndexes(60)")
        nodes = ds.accounts[["account_id", "vpa", "account_type", "bank", "city", "device_id", "country"]]
        nodes = nodes.to_dict("records")
        for i in range(0, len(nodes), batch):
            self._run("UNWIND $rows AS r CREATE (a:Account {id: r.account_id}) SET a.vpa = toLower(r.vpa), "
                      "a.type = r.account_type, a.bank = r.bank, a.city = r.city, a.device_id = r.device_id, "
                      "a.country = r.country", rows=nodes[i:i + batch])
        rows = _records(ds, cash_out_categories)
        for i in range(0, len(rows), batch):
            self._run("UNWIND $rows AS r MATCH (a:Account {id: r.sender_id}), (b:Account {id: r.receiver_id}) "
                      # the planner still thinks the graph is empty here and would scan every node
                      "USING INDEX a:Account(id) USING INDEX b:Account(id) "
                      "CREATE (a)-[:SENT {txn_id: r.txn_id, amount: r.amount, ts: r.ts, txn_type: r.txn_type, "
                      "country: r.country, sender_country: r.sender_country, follow: r.follow}]->(b)", rows=rows[i:i + batch])
        self._run("CREATE (:Dataset {id: $id, schema: $schema})", id=ds.dataset_id, schema=SCHEMA)
        return True

    def set_scores(self, scores):
        rows = [dict(id=a, score=s.score, band=s.band) for a, s in scores.items()]
        self._run("UNWIND $rows AS r MATCH (a:Account {id: r.id}) SET a.risk_score = r.score, a.risk_band = r.band",
                  rows=rows)

    def search(self, q, limit):
        return [r["id"] for r in self._run(
            "MATCH (a:Account) WHERE toLower(a.id) CONTAINS $q OR a.vpa CONTAINS $q "
            "RETURN a.id AS id ORDER BY id LIMIT $limit", q=q.lower(), limit=limit)]

    def pairs(self, ids, limit):
        return [_pair(*r.values()) for r in self._run(
            "MATCH (a:Account)-[r:SENT]-() WHERE a.id IN $ids WITH DISTINCT r "
            "WITH startNode(r).id AS source, endNode(r).id AS target, sum(r.amount) AS amount, count(r) AS n, "
            "min(r.ts) AS first, max(r.ts) AS last "
            "RETURN source, target, amount, n, first, last ORDER BY amount DESC, source, target LIMIT $limit",
            ids=list(ids), limit=limit)]

    def steps(self, frontier, forward):
        pattern = "(a)-[r:SENT]->(b)" if forward else "(a)<-[r:SENT]-(b)"
        return [dict(zip(TXN_FIELDS, r.values())) for r in self._run(
            f"UNWIND $frontier AS f MATCH (a:Account {{id: f.id}}) MATCH {pattern} "
            "WHERE r.follow AND r.ts >= f.lo AND r.ts <= f.hi AND r.amount >= f.min WITH DISTINCT r "
            "RETURN r.txn_id, startNode(r).id, endNode(r).id, r.amount, r.ts, r.txn_type, r.country, "
            "r.sender_country "
            "ORDER BY r.ts, r.txn_id", frontier=frontier)]

    def close(self):
        self.driver.close()


class Graph:
    """Neo4j with an in-memory fallback. A failed query falls back for that call only."""

    def __init__(self, ds, cash_out_categories, use_neo4j=True):
        self.memory = MemoryGraph(ds, cash_out_categories)
        self.neo = None
        if use_neo4j:
            try:
                self.neo = Neo4jGraph.connect()
                self.neo.load(ds, cash_out_categories)
            except (DriverError, Neo4jError, OSError, ValueError) as exc:
                log.warning("Neo4j unavailable, using the in-memory graph: %s", type(exc).__name__)
                self.close()

    @property
    def backend(self):
        return (self.neo or self.memory).name

    def _call(self, method, *args):
        if self.neo:
            try:
                return getattr(self.neo, method)(*args)
            except (DriverError, Neo4jError, OSError) as exc:
                log.warning("Neo4j %s failed, using the in-memory graph: %s", method, type(exc).__name__)
        return getattr(self.memory, method)(*args)

    def set_scores(self, scores):
        self._call("set_scores", scores)

    def search(self, q, limit=20):
        return self._call("search", q, limit)

    def close(self):
        if self.neo:
            self.neo.close()
            self.neo = None

    def neighbourhood(self, account, depth=1, limit=60, expandable=lambda a: True):
        """Accounts within `depth` steps. Only `expandable` accounts are opened further, so one
        busy merchant does not pull in half the network."""
        edges, seen, frontier = {}, {account}, [account]
        for _ in range(depth):
            if not frontier or len(edges) >= limit:
                break
            new = set()
            for p in self._call("pairs", frontier, limit - len(edges)):
                edges.setdefault((p["source"], p["target"]), p)
                new |= {p["source"], p["target"]}
            new -= seen
            seen |= new
            frontier = sorted(a for a in new if expandable(a))
        return sorted(seen), list(edges.values())

    def trail(self, account, forward=True, max_hops=6, window_hours=24, min_amount=1000, keep=0.1, limit=150):
        """Follow money hop by hop in time order. Each next payment must happen within the window
        after (or, going backward, before) the previous one and be at least `keep` of its size."""
        window = window_hours * HOUR
        frontier = [dict(id=account, lo=0, hi=FOREVER, min=float(min_amount))]
        seen, out = set(), []
        for hop in range(1, max_hops + 1):
            rows = [r for r in self._call("steps", frontier, forward) if r["txn_id"] not in seen]
            if len(out) + len(rows) > limit:
                rows = sorted(rows, key=lambda r: -r["amount"])[:limit - len(out)]
            if not rows:
                break
            frontier = []
            for r in rows:
                seen.add(r["txn_id"])
                out.append(dict(r, hop=hop))
                frontier.append(dict(
                    id=r["receiver_id"] if forward else r["sender_id"],
                    lo=r["ts"] if forward else r["ts"] - window,
                    hi=r["ts"] + window if forward else r["ts"],
                    min=max(float(min_amount), r["amount"] * keep)))
        return sorted(out, key=lambda r: (r["ts"], r["txn_id"]))
