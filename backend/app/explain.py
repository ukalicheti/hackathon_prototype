"""Plain-English explanations. The model only sees an evidence object built from our own results.
Its text is checked afterwards: any id or number that is not in the evidence, or any claim of guilt,
rejects the text, and the rule-based explanation is used instead."""
import hashlib
import json
import logging
import re

import httpx

from .config import settings
from .detection import inr

log = logging.getLogger(__name__)
MAX_TXNS = 5
DISCLAIMER = "This is a signal for investigation, not proof of fraud."

SYSTEM = """You write short briefings for a bank's fraud investigators.
Use only the evidence in the JSON you are given.
Rules:
- Write 3 to 5 plain sentences in one paragraph. No headings, lists or markdown.
- Say why the account was flagged, starting with the factor that has the most points.
- Mention one or two transactions by their txn_id.
- When you mention a transaction, give only its own accounts and amount in that sentence.
- Each transaction has a "summary" saying who paid whom. Never swap the sender and the receiver.
- Copy every id, amount and number exactly as written. Do not calculate, round or add up numbers.
- Never say or imply the person is guilty or a criminal. Use "may", "is consistent with" or "needs review".
- End with one thing the investigator should check next."""

ID = re.compile(r"\b(?:TXN|ACC|DEV|CMP|UI|EXT)\d+\b")
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
RUPEES = re.compile(r"(?:₹|Rs\.?|INR)\s*(\d[\d,]*(?:\.\d+)?)")
FROM_TO = re.compile(r"\bfrom (ACC\d+) (?:back )?to (ACC\d+)")
TO_FROM = re.compile(r"\bto (ACC\d+) from (ACC\d+)")
ACTIVE = re.compile(r"\b(ACC\d+|it|(?:the|this) account)(?: has| had| also| then)* (sent|paid|transferred|received)\b", re.I)
GUILT = re.compile(
    r"\b(guilty|criminals?|fraudsters?|launderers?|money mules?|scammers?|thie(?:f|ves)|culprits?|"
    r"(?:proves?|proven|confirms?|confirmed)\b[^.]{0,40}\bfraud\w*|"
    r"(?:is|was|are) (?:definitely|certainly|clearly) \w+)\b", re.I)


def build_evidence(account_id, score, transactions, complaints):
    """`transactions` maps txn_id -> row for this dataset. Complaint text typed by people is left out,
    so it cannot carry instructions to the model."""
    ids = dict.fromkeys(t for f in score.factors for t in f["txn_ids"] if t in transactions)
    # the account's own payments first, then the rest of the trail; the sort keeps factor order
    ids = sorted(ids, key=lambda t: account_id not in (transactions[t]["sender_id"], transactions[t]["receiver_id"]))
    ids = ids[:MAX_TXNS]
    return {
        "account_id": account_id,
        "score_out_of_100": score.score,
        "band": score.band,
        "factors": [{"name": f["label"], "points": f["points"], "finding": f["reason"]} for f in score.factors[:6]],
        "transactions": [{
            "txn_id": t, "summary": f"{transactions[t]['sender_id']} paid {inr(transactions[t]['amount'])} "
                                    f"to {transactions[t]['receiver_id']}",
            "time": str(transactions[t]["timestamp"])[:16], "from": transactions[t]["sender_id"],
            "to": transactions[t]["receiver_id"], "amount_inr": transactions[t]["amount"], "amount_text": inr(transactions[t]["amount"]),
        } for t in ids],
        "complaint_count": len(complaints),
    }


def _numbers(text):
    out = set()
    for n in NUMBER.findall(ID.sub(" ", text)):
        out.add(float(n.replace(",", "")))
    return out


def _wrong_directions(sentence, named, evidence):
    """Check who paid whom. `named` are the transactions the sentence mentions by id."""
    txns = named or evidence["transactions"]
    pairs = {(t["from"], t["to"]) for t in txns}
    out = []
    claims = [(m.start(), m[1], m[2]) for m in FROM_TO.finditer(sentence)]
    claims += [(m.start(), m[2], m[1]) for m in TO_FROM.finditer(sentence)]
    for at, sender, receiver in claims:
        amounts = {round(float(t["amount_inr"])) for t in txns if (t["from"], t["to"]) == (sender, receiver)}
        before = RUPEES.findall(sentence[:at])
        if not amounts:
            out.append(f"no payment from {sender} to {receiver} in the evidence")
        elif before and round(float(before[-1].replace(",", ""))) not in amounts:
            out.append(f"₹{before[-1]} is not what {sender} paid {receiver}")
    if named:
        senders, receivers = {p[0] for p in pairs}, {p[1] for p in pairs}
        out += [f"{a} did not receive that payment" for a in re.findall(r"\bto (ACC\d+)", sentence)
                if a not in receivers]
        out += [f"{a} did not send that payment" for a in re.findall(r"\bfrom (ACC\d+)", sentence)
                if a not in senders]
        for who, verb in ACTIVE.findall(sentence):
            a = who if who.startswith("ACC") else evidence["account_id"]
            if a not in (receivers if verb.lower() == "received" else senders):
                out.append(f"{a} did not {'receive' if verb.lower() == 'received' else 'send'} that payment")
    return out


def _mismatches(text, evidence):
    """Real ids and amounts can still be put together wrongly. In a sentence that names transactions,
    every account and rupee amount must belong to one of those transactions."""
    txns = {t["txn_id"]: t for t in evidence["transactions"]}
    out = []
    for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z])", text):
        named = [txns[i] for i in ID.findall(sentence) if i in txns]
        out += _wrong_directions(sentence, named, evidence)
        if not named:
            continue
        parties = {evidence["account_id"]} | {t[k] for t in named for k in ("from", "to")}
        amounts = {round(float(t["amount_inr"])) for t in named}
        ids = ", ".join(t["txn_id"] for t in named)
        out += [f"{a} is not part of {ids}" for a in re.findall(r"\bACC\d+\b", sentence) if a not in parties]
        out += [f"₹{n} is not the amount of {ids}" for n in RUPEES.findall(sentence)
                if round(float(n.replace(",", ""))) not in amounts]
    return out


def check(text, evidence):
    """Return a list of problems; empty means the text is safe to show."""
    source = json.dumps(evidence, ensure_ascii=False)
    problems = [f"unknown id {i}" for i in sorted(set(ID.findall(text)) - set(ID.findall(source)))]
    allowed = _numbers(source) | {1.0, 100.0}
    problems += [f"number not in evidence: {n:g}" for n in sorted(_numbers(text) - allowed)]
    problems += _mismatches(text, evidence)
    if m := GUILT.search(text):
        problems.append(f"claims guilt: '{m.group(0)}'")
    if len(text.strip()) < 60:
        problems.append("too short")
    return problems


def rule_based(evidence):
    if not evidence["factors"]:
        return f"{evidence['account_id']} shows no risk signals in this dataset. {DISCLAIMER}"
    top = evidence["factors"][:3]
    text = (f"{evidence['account_id']} scores {evidence['score_out_of_100']} out of 100 ({evidence['band']}). "
            f"The main reason is {top[0]['name'].lower()}: {top[0]['finding']}.")
    if len(top) > 1:
        text += " Other signals: " + "; ".join(f"{f['name'].lower()} ({f['finding']})" for f in top[1:]) + "."
    if evidence["transactions"]:
        t = evidence["transactions"][0]
        text += f" Start by reviewing {t['txn_id']}, {t['from']} to {t['to']} for {t['amount_text']} at {t['time']}."
    return f"{text} {DISCLAIMER}"


def _ollama(prompt):
    r = httpx.post(f"{settings.ollama_url}/api/chat", timeout=180, json={
        "model": settings.ollama_model, "stream": False, "options": {"temperature": 0.1, "num_predict": 260},
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]})
    r.raise_for_status()
    return r.json()["message"]["content"]


def _claude(prompt):
    import anthropic

    # credentials come from ANTHROPIC_API_KEY or an `ant auth login` profile
    client = anthropic.Anthropic(timeout=60)
    r = client.beta.messages.create(
        model=settings.claude_model, max_tokens=8000, output_config={"effort": "low"},
        betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        system=SYSTEM, messages=[{"role": "user", "content": prompt}])
    if r.stop_reason != "end_turn":
        raise RuntimeError(f"model stopped with {r.stop_reason}")
    return "".join(b.text for b in r.content if b.type == "text")


PROVIDERS = {"ollama": _ollama, "claude": _claude}


def model_name():
    return {"ollama": settings.ollama_model, "claude": settings.claude_model}.get(settings.llm_provider, "")


def explain(evidence, store=None, provider=None):
    """Returns {text, source, model, note}. Never raises because of the model."""
    provider = provider or settings.llm_provider
    fallback = {"text": rule_based(evidence), "source": "rules", "model": "", "note": ""}
    call = PROVIDERS.get(provider)
    if call is None:
        return dict(fallback, note="AI explanations are turned off.")
    body = json.dumps(evidence, ensure_ascii=False, sort_keys=True)
    key = hashlib.sha256(f"{provider}|{model_name()}|{SYSTEM}|{body}".encode()).hexdigest()
    if store and (hit := store.cached(key)):
        return dict(hit, cached=True)
    prompt, problems = f"Evidence:\n{body}", []
    for _ in range(2):
        try:
            text = " ".join(call(prompt).split())
        except Exception as exc:      # any provider failure means the rule-based text is shown
            log.warning("LLM call failed: %s: %s", type(exc).__name__, exc)
            return dict(fallback, note="The AI model is unavailable, so this is the rule-based explanation.")
        problems = check(text, evidence)
        if not problems:
            result = {"text": f"{text} {DISCLAIMER}", "source": provider, "model": model_name(), "note": ""}
            if store:
                store.cache(key, result)
            return result
        log.info("LLM text rejected: %s", problems)
        prompt = (f"Evidence:\n{body}\n\nAn earlier draft was rejected for: {'; '.join(problems)}. "
                  "Write it again using only ids and numbers from the evidence.")
    return dict(fallback, note="The AI text did not match the evidence, so this is the rule-based explanation.",
                rejected_for=problems)
