"""Spending data for spend/ (the spending page): your bank accounts and cards through Enable Banking (open banking,
read-only), encrypted before anything is saved.

Enable Banking lets a newly registered production app run in "restricted mode" once you link your own accounts to it,
for individual non-commercial use (https://enablebanking.com/docs/api/linked-accounts/). GoCardless Bank Account Data
stopped taking new accounts in July 2025.

Secrets:
  EB_APP_ID         the application id shown after registering the app (used as the JWT "kid")
  EB_PRIVATE_KEY    the app's RSA private key (PEM), which signs each request; it never leaves GitHub's runner
  SPEND_PASSPHRASE  any passphrase you choose; you type it on the page to unlock your data
Nothing readable is written to this public repo: spend/data.enc holds accounts, balances, transactions, the bank sessions
and any approval links, encrypted with AES-256-GCM using a key from the passphrase (PBKDF2-SHA256, 310,000 rounds).

Run modes (workflow inputs):
  python scripts/spend.py                    refresh balances and transactions for every connected bank
  python scripts/spend.py --connect Lloyds   start connecting a bank: its approval link appears on the page (encrypted)
  python scripts/spend.py --finish CODE      finish a connection with the one-time code your bank sends back to the page
"""
import argparse
import base64
import json
import os
import uuid
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

API = "https://api.enablebanking.com"
DATA = "spend/data.enc"
PAGE = "https://lshen67.github.io/my-news/spend/"
UA = "my-news-spend/1.0 (personal spending page)"
NOW = datetime.now(timezone.utc)
ROUNDS = 310000


# ---------- encryption (the page does the same in reverse with Web Crypto) ----------
def _key(passphrase, salt):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ROUNDS).derive(passphrase.encode())


def encrypt(obj, passphrase):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    salt, iv = os.urandom(16), os.urandom(12)
    ct = AESGCM(_key(passphrase, salt)).encrypt(iv, json.dumps(obj, ensure_ascii=False).encode(), None)
    b64 = lambda b: base64.b64encode(b).decode()
    return {"v": 1, "kdf": "PBKDF2-SHA256", "rounds": ROUNDS, "salt": b64(salt), "iv": b64(iv), "data": b64(ct)}


def decrypt(env, passphrase):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    d = lambda s: base64.b64decode(s)
    return json.loads(AESGCM(_key(passphrase, d(env["salt"]))).decrypt(d(env["iv"]), d(env["data"]), None))


# ---------- Enable Banking API: each request carries a JWT signed with the app's private key (RS256) ----------
def jwt(app_id, pem):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    b64u = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
    iat = int(NOW.timestamp())
    head = b64u(json.dumps({"typ": "JWT", "alg": "RS256", "kid": app_id}).encode())
    body = b64u(json.dumps({"iss": "enablebanking.com", "aud": "api.enablebanking.com", "iat": iat, "exp": iat + 3600}).encode())
    key = serialization.load_pem_private_key(pem.encode(), password=None)
    sig = key.sign((head + "." + body).encode(), padding.PKCS1v15(), hashes.SHA256())
    return head + "." + body + "." + b64u(sig)


class EB:
    def __init__(self, app_id, pem):
        self.token = jwt(app_id, pem.replace("\\n", "\n"))

    def call(self, method, path, body=None):
        req = urllib.request.Request(API + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json",
                                              "Accept": "application/json", "User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise RuntimeError("Enable Banking %s %s: HTTP %d %s" % (method, path.split("?")[0], e.code, e.read().decode("utf-8", "replace")[:240]))

    def bank(self, name):
        """A UK bank Enable Banking connects to, by name (personal accounts preferred)."""
        banks = self.call("GET", "/aspsps?country=GB&psu_type=personal").get("aspsps", [])
        hits = [b for b in banks if name.lower() in b["name"].lower()]
        if not hits:
            raise RuntimeError("Enable Banking has no UK bank called '%s' (it lists %d UK banks)" % (name, len(banks)))
        return hits[0]

    def start(self, name):
        b = self.bank(name)
        days = int((b.get("maximum_consent_validity") or 90 * 86400) / 86400)
        state = str(uuid.uuid4())
        r = self.call("POST", "/auth", {"access": {"valid_until": (NOW + timedelta(days=min(days, 180))).isoformat()},
                                        "aspsp": {"name": b["name"], "country": "GB"}, "state": state,
                                        "redirect_url": PAGE, "psu_type": "personal"})
        return {"bank": b["name"], "link": r["url"], "state": state, "created": NOW.isoformat()[:16]}

    def finish(self, code):
        s = self.call("POST", "/sessions", {"code": code})
        return {"id": s["session_id"], "bank": (s.get("aspsp") or {}).get("name", ""), "expires": ((s.get("access") or {}).get("valid_until") or "")[:10],
                "accounts": [{"uid": a["uid"], "hash": a.get("identification_hash") or "", "name": a.get("name") or a.get("product") or "Account", "product": a.get("product") or "",
                              "type": a.get("cash_account_type") or "", "currency": a.get("currency") or "GBP",
                              "last4": ((a.get("account_id") or {}).get("iban") or ((a.get("account_id") or {}).get("other") or {}).get("identification") or "")[-4:]}
                             for a in s.get("accounts") or [] if a.get("uid")]}   # no uid: a closed or blocked account

    def transactions(self, uid, date_from):
        out, key = [], None
        for _ in range(40):   # pages
            q = "?date_from=%s" % date_from + ("&continuation_key=%s" % urllib.parse.quote(key) if key else "")
            r = self.call("GET", "/accounts/%s/transactions%s" % (uid, q))
            out += r.get("transactions") or []
            key = r.get("continuation_key")
            if not key:
                break
        return out


def tx_row(t, uid):
    amt = t.get("transaction_amount") or {}
    debit = t.get("credit_debit_indicator") == "DBIT"
    value = float(amt.get("amount") or 0)
    value = -abs(value) if debit else abs(value)
    party = (t.get("creditor") or {}).get("name") if debit else (t.get("debtor") or {}).get("name")
    text = " ".join(x for x in [party, " ".join(t.get("remittance_information") or []), (t.get("bank_transaction_code") or {}).get("description")] if x)
    date = t.get("booking_date") or t.get("transaction_date") or t.get("value_date") or ""
    return {"id": "%s|%s" % (uid, t.get("entry_reference") or t.get("transaction_id") or "%s|%s|%s" % (date, value, text[:40])),   # references are per account
            "acct": uid, "date": date, "amount": round(value, 2), "currency": amt.get("currency") or "GBP",
            "text": " ".join(text.split())[:140], "merchant": (party or "").strip(), "mcc": t.get("merchant_category_code") or "",
            "pending": (t.get("status") or "BOOK") != "BOOK"}


def tx_rows(got, uid):
    """The bank's transactions as rows, each with its own id: two equal payments on one day (two bus fares) are two payments."""
    rows, times = [], {}
    for t in got:
        row = tx_row(t, uid)
        n = times[row["id"]] = times.get(row["id"], 0) + 1
        if n > 1 and not (t.get("entry_reference") or t.get("transaction_id")):   # the same reference twice is one payment
            row["id"] += "|%d" % n
        rows.append(row)
    return rows


def renew(old, sessions, new):
    """A bank approved again gives its accounts new ids (only identification_hash stays). Move what is kept to the new ids and
    drop the old ones, or every payment would be counted twice."""
    same = lambda a, b: a["hash"] == b["hash"] if a.get("hash") and b.get("hash") else bool(a["last4"]) and (a["last4"], a["name"]) == (b["last4"], b["name"])
    ids = {}
    for sid, s in list(sessions.items()):
        if sid == new["id"] or s["bank"] != new["bank"]:
            continue
        for a in list(s["accounts"]):
            now = next((b for b in new["accounts"] if same(a, b)), None)
            if now:
                ids[a["uid"]] = now["uid"]
                s["accounts"].remove(a)
        if not s["accounts"]:
            del sessions[sid]
    for t in old.get("transactions", []):
        if ids.get(t["acct"], t["acct"]) != t["acct"]:
            t["id"] = ids[t["acct"]] + t["id"][len(t["acct"]):]
            t["acct"] = ids[t["acct"]]
    for was, now in ids.items():
        if was != now and was in (old.get("accounts") or {}):
            old["accounts"][now] = old["accounts"].pop(was)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--connect", default="", help="bank name(s), comma separated, to start connecting")
    ap.add_argument("--finish", default="", help="the code your bank sent back to the page")
    args = ap.parse_args()
    pw, app_id, pem = os.environ.get("SPEND_PASSPHRASE", ""), os.environ.get("EB_APP_ID", "").strip(), os.environ.get("EB_PRIVATE_KEY", "")
    if not (pw and app_id and pem.strip()):
        print("Spending page: add the EB_APP_ID, EB_PRIVATE_KEY and SPEND_PASSPHRASE secrets to turn this on")
        return
    old = {}
    if os.path.exists(DATA):
        try:
            old = decrypt(json.load(open(DATA, encoding="utf-8")), pw)
        except Exception as e:   # a changed passphrase starts a fresh history
            print("Couldn't read the old data with this passphrase (%s); starting afresh" % type(e).__name__)
    eb = EB(app_id, pem)
    sessions = {s["id"]: s for s in old.get("sessions", [])}
    links = [l for l in old.get("pending_links", []) if l.get("created", "") > (NOW - timedelta(days=2)).isoformat()]
    errors = []
    for name in [n.strip() for n in args.connect.split(",") if n.strip()]:
        try:
            links.append(eb.start(name))
        except Exception as e:
            errors.append("Connect %s: %s" % (name, str(e)[:200]))
    if args.finish.strip():
        try:
            s = eb.finish(args.finish.strip())
            sessions[s["id"]] = s
            renew(old, sessions, s)
            links = [l for l in links if l["bank"] != s["bank"]]   # that approval is done
        except Exception as e:
            errors.append("Finishing the connection: %s" % str(e)[:200])
    txs = {t["id"]: t for t in old.get("transactions", []) if not t.get("pending")}
    accounts = {}
    for s in sessions.values():
        live = not s.get("expires") or s["expires"] >= NOW.date().isoformat()
        for a in s["accounts"]:
            info = dict((old.get("accounts") or {}).get(a["uid"]) or {}, id=a["uid"], bank=s["bank"], name=a["name"], last4=a["last4"],
                        product=a["product"], expires=s.get("expires"), lapsed=not live)
            if live:
                try:
                    bal = eb.call("GET", "/accounts/%s/balances" % a["uid"]).get("balances") or []
                    if bal:
                        pick = next((x for x in bal if x.get("balance_type") in ("ITAV", "CLAV", "ITBD", "CLBD", "XPCD")), bal[0])
                        amt = float((pick.get("balance_amount") or {}).get("amount") or 0)
                        info["balance"] = -abs(amt) if pick.get("credit_debit_indicator") == "DBIT" else amt
                    first = not any(t["acct"] == a["uid"] for t in txs.values())
                    since = (NOW - timedelta(days=730 if first else 30)).date().isoformat()
                    try:
                        got = eb.transactions(a["uid"], since)
                    except RuntimeError:
                        if not first:
                            raise
                        got = eb.transactions(a["uid"], (NOW - timedelta(days=89)).date().isoformat())   # bank allows less history
                    for row in tx_rows(got, a["uid"]):
                        txs[row["id"]] = row
                    info["checked"] = NOW.isoformat()[:16]
                except Exception as e:   # banks limit how often they can be asked: keep what we had
                    errors.append("%s: %s" % (a["name"], str(e)[:160]))
            accounts[a["uid"]] = info
    out = {"updated": NOW.isoformat()[:16], "accounts": accounts, "transactions": sorted(txs.values(), key=lambda t: t["date"]),
           "pending_links": links, "sessions": list(sessions.values()), "errors": errors}
    os.makedirs("spend", exist_ok=True)
    with open(DATA, "w", encoding="utf-8") as f:
        json.dump(encrypt(out, pw), f)
    print("Spending data: %d accounts, %d transactions, %d approvals waiting, %d problems (all encrypted)"
          % (len(accounts), len(out["transactions"]), len(links), len(errors)))


if __name__ == "__main__":
    main()
