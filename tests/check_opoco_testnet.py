#!/usr/bin/env python3
"""Ask Binance's Spot Testnet the four open questions about OPOCO Order Lists (issue #30).

    python3 tests/check_opoco_testnet.py --dry-run    # no key: the orders it would place, at today's prices
    python3 tests/check_opoco_testnet.py              # places them, prints the answers

Fake money only. The one host it ever talks to is testnet.binance.vision, and no option changes that.
Your key comes from testnet.binance.vision (log in, "Generate HMAC-SHA-256 Key") and is read from the
environment, BINANCE_TESTNET_KEY and BINANCE_TESTNET_SECRET. Neither is printed or written to a file.
Never use a key of a live account here.

Five small BTCUSDT Order Lists, about 160 USDT of testnet money in all:

  fok        a normal entry, exactly as trader-budget writes it: is FOK accepted, and do both exits go live?
  control    the smallest entry, with a stop just under the price
  notional   the same entry, with a stop so low that quantity x stop price is under the minimum. If the
             control's exits go live and these do not, the stop leg is checked at its stop price
  rejected   an entry whose exits are too small at any price: what are the statuses, and is the Coin unlocked?
  gap        an entry below the market with its stop just above it, so the price is already past the stop
             when the entry fills. Needs the price to dip by 0.01%: tried for --gap-minutes

Whatever is still open is cancelled at the end, and the Coins bought are sold. Every answer Binance gave is
kept in trader/state/testnet-opoco.json, to paste from or to look into.
"""

import argparse
import hashlib
import hmac
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal

from _load import load

budget = load("trader-budget", "size")
D = Decimal
HOST = "testnet.binance.vision"
PAIR, COIN = "BTCUSDT", "BTC"
BAD_KEY = (-1022, -2008, -2014, -2015)   # signature or key refused: nothing else will work either
RESTING = ("NEW", "PARTIALLY_FILLED")
REFUSED = ("REJECTED", "EXPIRED")


class TestnetError(Exception):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """The key goes to the testnet and nowhere else."""

    def redirect_request(self, *args):
        return None


class Testnet(object):
    def __init__(self, key="", secret="", urlopen=None, clock=time.time):
        self._key, self._secret, self._clock = key, secret, clock
        self._urlopen = urlopen or urllib.request.build_opener(NoRedirect).open
        self._ahead_ms = 0

    def sync(self):
        """Signed requests carry the server's time, so a wrong clock here does not matter."""
        self._ahead_ms = self.public("time")["serverTime"] - int(self._clock() * 1000)

    def public(self, path, **params):
        return self._send("GET", path, urllib.parse.urlencode(params), {})

    def signed(self, method, path, **params):
        params.update(recvWindow=10000, timestamp=int(self._clock() * 1000) + self._ahead_ms)
        query = urllib.parse.urlencode(params)
        query += "&signature=" + self.sign(query)
        return self._send(method, path, query, {"X-MBX-APIKEY": self._key})

    def sign(self, query):
        return hmac.new(self._secret.encode(), query.encode(), hashlib.sha256).hexdigest()

    def _send(self, method, path, query, headers):
        url = "https://%s/api/v3/%s%s" % (HOST, path, "?" + query if query else "")
        request = urllib.request.Request(url, headers=headers, method=method)
        try:
            with self._urlopen(request, timeout=20) as answer:
                return json.loads(answer.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                said = json.loads(e.read().decode("utf-8"))
                raise TestnetError("%s (code %s)" % (said["msg"], said["code"]), said["code"])
            except (ValueError, KeyError, TypeError):
                raise TestnetError("HTTP %s from %s" % (e.code, HOST))
        except ValueError:
            raise TestnetError("%s sent an answer that is not JSON" % HOST)
        except (OSError, http.client.HTTPException) as e:
            if budget.is_dns_failure(e):
                raise TestnetError(budget.dns_message(HOST))
            raise TestnetError("can't reach %s: %s" % (HOST, getattr(e, "reason", None) or e))


# ---------------------------------------------------------------- the orders

def read_market(net):
    """Today's prices and the Pair's limits, as Decimals."""
    info = net.public("exchangeInfo", symbol=PAIR)["symbols"][0]
    if not all(info.get(flag) for flag in ("ocoAllowed", "otoAllowed", "opoAllowed")):
        raise TestnetError("the testnet does not allow OPOCO on %s today" % PAIR)
    rules = {f["filterType"]: f for f in info["filters"]}
    book = net.public("ticker/bookTicker", symbol=PAIR)
    return {"tick": D(rules["PRICE_FILTER"]["tickSize"]), "step": D(rules["LOT_SIZE"]["stepSize"]),
            "min_notional": D(rules["NOTIONAL"]["minNotional"]),
            "bid": D(book["bidPrice"]), "ask": D(book["askPrice"]),
            "avg": D(net.public("avgPrice", symbol=PAIR)["price"]),
            "last": D(net.public("ticker/price", symbol=PAIR)["price"])}


def opoco(m, entry, stop, take_profit, qty, in_force="FOK"):
    """The order trader-budget writes (order-list block), but free to break its rules."""
    def price(value):
        return budget.canonical(budget.round_price(value, m["tick"], "down"), m["tick"])
    return {"symbol": PAIR, "workingType": "LIMIT", "workingSide": "BUY", "workingTimeInForce": in_force,
            "workingPrice": price(entry), "workingQuantity": budget.canonical(qty, m["step"]), "pendingSide": "SELL",
            "pendingAboveType": "LIMIT_MAKER", "pendingAbovePrice": price(take_profit),
            "pendingBelowType": "STOP_LOSS", "pendingBelowStopPrice": price(stop)}


def at_least(value, step):
    """value, rounded up to the step."""
    qty = budget.floor_qty(value, step)
    return qty if qty == value else qty + step


def build(name, m, fee):
    """The Order List of one check, at the market m. fee: the taker rate, as a fraction."""
    entry, above = m["ask"] * D("1.002"), m["ask"] * D("1.02")
    if name == "fok":
        return opoco(m, entry, m["bid"] * D("0.98"), above, at_least(D(50) / m["ask"], m["step"]))
    if name == "gap":   # both under the last price, the stop the higher of the two
        return opoco(m, m["last"] * D("0.9999"), m["last"] * D("0.99995"), above,
                     at_least(D(50) / m["ask"], m["step"]), "GTC")
    if name == "rejected":
        # under the minimum at the market and at the take-profit, over it only at the entry's own limit
        qty = budget.floor_qty(m["min_notional"] * D("0.98") / m["ask"], m["step"])
        limit = m["min_notional"] * D("1.02") / qty
        if limit > m["avg"] * D("1.19"):
            raise TestnetError("no quantity is under the minimum at the market and over it at the entry's limit")
        return opoco(m, max(limit, entry), m["bid"] * D("0.98"), m["ask"] * D("1.005"), qty)
    # 6% over the minimum at the market, after a fee taken in the Coin
    qty = at_least(m["min_notional"] * D("1.06") / min(m["bid"], m["avg"]), m["step"]) + (m["step"] if fee else 0)
    if name == "control":
        return opoco(m, entry, m["bid"] * D("0.98"), above, qty)
    stop = m["min_notional"] * D("0.98") / qty
    if stop < m["avg"] * D("0.81"):   # Binance also limits a sell price to 80% of the average: keep that out of it
        raise TestnetError("no stop is under the minimum value and still inside the price limits")
    return opoco(m, entry, stop, above, qty)


# ---------------------------------------------------------------- placing and watching

LEGS = {"LIMIT": "entry", "LIMIT_MAKER": "take_profit", "STOP_LOSS": "stop"}


def balance(net):
    rows = net.signed("GET", "account", omitZeroBalances="true")["balances"]
    row = next((r for r in rows if r["asset"] == COIN), {"free": "0", "locked": "0"})
    return {"free": row["free"], "locked": row["locked"]}


def settle(net, ids, seconds, sleep):
    """The three orders once the entry is done and its exits have left PENDING_NEW, or as they stand
    after that many seconds."""
    for left in range(seconds, -1, -1):
        orders = {}
        for leg, order_id in ids.items():
            try:
                orders[leg] = net.signed("GET", "order", symbol=PAIR, orderId=order_id)
            except TestnetError as e:
                if e.code in BAD_KEY or e.code is None:
                    raise
                orders[leg] = {"status": "UNKNOWN", "error": str(e)}
        entry = orders["entry"]["status"]
        # an order can take a moment to appear in the database these queries read
        waiting = (entry in RESTING + ("UNKNOWN",)
                   or (entry == "FILLED" and any(o["status"] in ("PENDING_NEW", "UNKNOWN") for o in orders.values())))
        if not waiting or not left:
            return orders
        sleep(1)


def place(net, name, order, run_id, seconds, sleep):
    """Send one Order List and record everything Binance says about it."""
    record = {"order": order, "before": balance(net)}
    try:
        answer = net.signed("POST", "orderList/opoco", newOrderRespType="FULL",
                            listClientOrderId="%s-%s" % (run_id, name), **order)
    except TestnetError as e:
        if e.code in BAD_KEY or e.code is None:
            raise
        return dict(record, refused=str(e))
    ids = {LEGS[r["type"]]: r["orderId"] for r in answer["orderReports"]}
    settle(net, ids, seconds, sleep)
    sleep(1)   # a stop that triggers as it is placed needs a moment to sell
    record.update(answer=answer, ids=ids, orders=settle(net, ids, 0, sleep))
    record["list"] = net.signed("GET", "orderList", orderListId=answer["orderListId"])
    record["after"] = balance(net)
    if D(record["orders"]["entry"].get("executedQty", "0")):
        record["trades"] = net.signed("GET", "myTrades", symbol=PAIR, orderId=ids["entry"])
    return record


def close(net, record):
    """Cancel what is left of one Order List. Returns whether the cancel went through."""
    if record.get("list", {}).get("listOrderStatus") != "EXECUTING":
        return False
    try:
        net.signed("DELETE", "orderList", symbol=PAIR, orderListId=record["list"]["orderListId"])
        return True
    except TestnetError as e:
        if e.code in BAD_KEY or e.code is None:
            raise
        return False   # it finished in the meantime


def filled(record):
    return record.get("orders", {}).get("entry", {}).get("status") == "FILLED"


def run_check(net, name, fee, run_id, sleep, gap_minutes):
    tries = gap_minutes * 2 if name == "gap" else 3
    records = []
    for n in range(tries):
        record = place(net, "%s%d" % (name, n), build(name, read_market(net), fee), run_id,
                       25 if name == "gap" else 10, sleep)
        records.append(record)
        if close(net, record) and name == "gap" and not filled(record):
            # the entry can fill between the last look and the cancel: look again
            record["orders"] = settle(net, record["ids"], 3, sleep)
        if filled(record) or (name != "gap" and "refused" in record):
            break
        sleep(1)
    return dict(records[-1], tries=len(records))


def clean_up(net, run_id):
    """Cancel this run's open lists and sell what it still holds. Never touches anything else."""
    said = []
    for row in net.signed("GET", "openOrderList"):
        if row["listClientOrderId"].startswith(run_id):
            net.signed("DELETE", "orderList", symbol=row["symbol"], orderListId=row["orderListId"])
            said.append("cancelled list %s" % row["orderListId"])
    return said


def sell(net, qty, m):
    qty = budget.floor_qty(qty, m["step"])
    if qty * m["bid"] < m["min_notional"] * D("1.02"):
        return "%s %s left: too little to sell" % (budget.decimal_string(qty), COIN)
    net.signed("POST", "order", symbol=PAIR, side="SELL", type="MARKET", quantity=budget.canonical(qty, m["step"]))
    return "sold %s %s" % (budget.canonical(qty, m["step"]), COIN)


# ---------------------------------------------------------------- the answers

def leg_text(record, leg):
    o = record["orders"].get(leg, {"status": "missing"})
    return o["status"] + (" (%s)" % (o.get("expiryReason") or o.get("error")) if o.get("expiryReason") or o.get("error")
                          else "")


def exits(record):
    """live, refused or other: what became of both exits."""
    states = {record["orders"].get(leg, {}).get("status") for leg in ("take_profit", "stop")}
    return "live" if states <= set(RESTING) else "refused" if states <= set(REFUSED) else "other"


def unclear(record, what):
    if "refused" in record:
        return "%s was refused when sent: %s" % (what, record["refused"])
    if not filled(record):
        return "no answer: %s did not fill in %d tries (%s)" % (what, record["tries"], leg_text(record, "entry"))
    return None


def seen(record):
    return "take-profit %s, stop %s" % (leg_text(record, "take_profit"), leg_text(record, "stop"))


def answers(done):
    """{question: answer} in the order of issue #30, from the records of the checks that ran."""
    out = {}
    missing = {"error": "not run"}
    fok, control, low, small, gap = (done.get(n, missing) for n in ("fok", "control", "notional", "rejected", "gap"))
    failed = {id(r): "no answer: %s" % r["error"] for r in (fok, control, low, small, gap) if "error" in r}

    question = "1. The stop leg's minimum order value is checked at"
    if id(control) in failed or id(low) in failed:
        out[question] = failed.get(id(control)) or failed[id(low)]
    elif unclear(control, "the control"):
        out[question] = unclear(control, "the control")
    elif exits(control) != "live":
        out[question] = "no answer: the control's exits did not go live either (%s)" % seen(control)
    elif "refused" in low:
        out[question] = "the stop price, and when the list is sent: %s" % low["refused"]
    elif not filled(low):
        out[question] = unclear(low, "the low-stop entry")
    elif exits(low) == "live":
        out[question] = "the average or last price, not the stop price (a stop worth less than the minimum went live)"
    elif exits(low) == "refused":
        out[question] = "the stop price (same quantity, only the stop was lower: %s)" % seen(low)
    else:
        out[question] = "no answer: %s" % seen(low)

    question = "2. When the exits fail a filter after the entry fills"
    if id(small) in failed or unclear(small, "the small entry"):
        out[question] = failed.get(id(small)) or unclear(small, "the small entry")
    else:
        locked = D(small["after"]["locked"]) - D(small["before"]["locked"])
        out[question] = "%s; list %s / %s; %s" % (
            seen(small), small["list"].get("listStatusType"), small["list"].get("listOrderStatus"),
            "the Coin is free again" if locked <= 0 else "%s %s is still locked" % (budget.decimal_string(locked), COIN))
        if exits(small) == "live":
            out[question] += ". UNEXPECTED: exits under the minimum went live"

    question = "3. When the price is already past the stop as the entry fills"
    if id(gap) in failed or unclear(gap, "the entry below the market"):
        out[question] = failed.get(id(gap)) or unclear(gap, "the entry below the market")
    else:
        status = gap["orders"].get("stop", {}).get("status")
        out[question] = {"FILLED": "the stop sells at once", "REJECTED": "the stop is refused: no protection",
                         "EXPIRED": "the stop is refused or expires: check protection",
                         "NEW": "the stop rests without selling"}.get(status, "unclear") + " (%s)" % seen(gap)

    question = "4. FOK on the working order is"
    if id(fok) in failed:
        out[question] = failed[id(fok)]
    elif "refused" in fok:
        out[question] = "refused: %s" % fok["refused"]
    else:
        sent = "accepted" if fok["answer"]["orderReports"][0].get("timeInForce") == "FOK" else "accepted, but changed"
        exit_qty = fok["orders"].get("stop", {}).get("origQty")
        out[question] = "%s; entry %s; %s; bought %s, exits for %s" % (
            sent, leg_text(fok, "entry"), seen(fok), fok["order"]["workingQuantity"], exit_qty)
    return out


# ---------------------------------------------------------------- the command

def write(path, doc):
    if os.path.dirname(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(doc, indent=2) + "\n")


def run(net, a, sleep=time.sleep):
    if a.dry_run:
        m = read_market(net)
        print("Nothing is sent. At %s %s these would be placed on the testnet:" % (PAIR, m["ask"]))
        for name in a.checks:
            o = build(name, m, fee=D("0.001"))
            print("  %-9s buy %s at up to %s (%s), take-profit %s, stop %s" % (
                name, o["workingQuantity"], o["workingPrice"], o["workingTimeInForce"], o["pendingAbovePrice"],
                o["pendingBelowStopPrice"]))
        return 0
    net.sync()
    start = D(balance(net)["free"])
    rates = net.signed("GET", "account/commission", symbol=PAIR)
    fee = D(rates["standardCommission"]["taker"])
    run_id = "opoco30-%d" % net.public("time")["serverTime"]
    done, tidy = {}, []
    try:
        for name in a.checks:
            print("%s ..." % name, flush=True)
            try:
                done[name] = run_check(net, name, fee, run_id, sleep, a.gap_minutes)
            except TestnetError as e:
                done[name] = {"error": str(e)}
                if e.code in BAD_KEY:
                    raise
    finally:
        try:
            tidy = clean_up(net, run_id)
            now = balance(net)
            tidy.append(sell(net, D(now["free"]) - start, read_market(net)) if D(now["free"]) > start else "nothing to sell")
        except TestnetError as e:
            tidy.append("could not finish cleaning up: %s" % e)
        found = answers(done)
        write(a.out, {"run": run_id, "commission": rates, "answers": found, "checks": done, "clean_up": tidy})
    print()
    for question, answer in found.items():
        print("%s: %s" % (question, answer))
    print("\nClean-up: %s.\nEverything Binance said: %s" % ("; ".join(tidy), a.out))
    return 1 if any(x.startswith("no answer") for x in found.values()) else 0


CHECKS = ("fok", "control", "notional", "rejected", "gap")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Ask Binance's Spot Testnet about OPOCO Order Lists (issue #30).")
    ap.add_argument("checks", nargs="*", metavar="CHECK", help="only these: %s" % ", ".join(CHECKS))
    ap.add_argument("--dry-run", action="store_true", help="show the orders and send nothing; needs no key")
    ap.add_argument("--gap-minutes", type=int, default=10, help="how long to wait for a dip (default 10)")
    ap.add_argument("--out", default="trader/state/testnet-opoco.json")
    a = ap.parse_args(argv)
    if set(a.checks) - set(CHECKS):
        ap.error("unknown check: %s" % ", ".join(sorted(set(a.checks) - set(CHECKS))))
    if a.gap_minutes < 1:
        ap.error("--gap-minutes must be 1 or more")
    a.checks = a.checks or list(CHECKS)
    key, secret = (os.environ.get(n, "").strip() for n in ("BINANCE_TESTNET_KEY", "BINANCE_TESTNET_SECRET"))
    if not a.dry_run and not (key and secret):
        print("Set BINANCE_TESTNET_KEY and BINANCE_TESTNET_SECRET first (from testnet.binance.vision), "
              "or use --dry-run", file=sys.stderr)
        return 2
    try:
        return run(Testnet(key, secret), a)
    except (TestnetError, budget.BlockError) as e:
        print(e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
