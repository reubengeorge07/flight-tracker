"""Check prices for the configured flights, append them to docs/data/prices.csv
and send an alert when a leg or a round trip hits a new low.

Ryanair:   Ryanair's public, read-only MCP server (no key needed).
Lufthansa: Google Flights via SerpApi (free key, 250 searches/month), so it is
           checked less often than Ryanair (see config.json).
"""
from __future__ import annotations

import csv
import json
import os
import re
import smtplib
import sys
import urllib.parse
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.loads((ROOT / "config.json").read_text())
CSV_PATH = ROOT / "docs" / "data" / "prices.csv"
DEBUG_DIR = ROOT / "debug"
FIELDS = ["timestamp", "trip", "leg", "carrier", "route", "date", "price", "currency"]
TIMEOUT = 45


def norm_flight(s) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(s).upper())


def save_debug(name: str, payload) -> None:
    DEBUG_DIR.mkdir(exist_ok=True)
    text = payload if isinstance(payload, str) else json.dumps(payload, indent=2, ensure_ascii=False)
    (DEBUG_DIR / name).write_text(text)


# --------------------------------------------------------------------------- #
# Ryanair MCP client (Streamable HTTP, JSON-RPC)
# --------------------------------------------------------------------------- #
RYANAIR_MCP = "https://services-api.ryanair.com/mcp-server/mcp"


class McpClient:
    def __init__(self, url: str):
        self.url = url
        self.s = requests.Session()
        self.s.headers.update({
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "personal-fare-tracker/1.0",
        })
        self._id = 0

    def _post(self, method: str, params: dict | None = None, notify: bool = False):
        body = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        if not notify:
            self._id += 1
            body["id"] = self._id
        r = self.s.post(self.url, json=body, timeout=TIMEOUT)
        r.raise_for_status()
        sid = r.headers.get("Mcp-Session-Id")
        if sid:
            self.s.headers["Mcp-Session-Id"] = sid
        if notify or not r.content:
            return None
        if "text/event-stream" in r.headers.get("Content-Type", ""):
            msg = None
            for line in r.text.splitlines():
                if line.startswith("data:"):
                    try:
                        cand = json.loads(line[5:].strip())
                    except json.JSONDecodeError:
                        continue
                    if cand.get("id") == body.get("id"):
                        msg = cand
            if msg is None:
                raise RuntimeError(f"No JSON-RPC reply in SSE stream for {method}")
        else:
            msg = r.json()
        if "error" in msg:
            raise RuntimeError(f"MCP error on {method}: {msg['error']}")
        return msg.get("result")

    def start(self):
        self._post("initialize", {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "fare-tracker", "version": "1.0"},
        })
        self._post("notifications/initialized", notify=True)

    def call(self, tool: str, args: dict):
        return self._post("tools/call", {"name": tool, "arguments": args})


PRICE_KEYS = ["amount", "price", "fare", "totalPrice", "farePrice", "value", "total"]


def _walk(obj):
    yield obj
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def _first_price(obj):
    """Breadth-first search for the first price-like number inside obj."""
    queue = [obj]
    while queue:
        cur = queue.pop(0)
        if isinstance(cur, dict):
            for k in PRICE_KEYS:
                v = cur.get(k)
                if isinstance(v, (int, float)) and v > 0:
                    return float(v)
                if isinstance(v, str) and re.fullmatch(r"\d+(?:[.,]\d+)?", v.strip()):
                    return float(v.replace(",", "."))
            queue.extend(v for v in cur.values() if isinstance(v, (dict, list)))
        elif isinstance(cur, list):
            queue.extend(cur)
    return None


def extract_flight_price(result, flight: str):
    """Find the fare for `flight` in an MCP tool result (JSON or text)."""
    target = norm_flight(flight)
    blobs = []
    if isinstance(result, dict):
        if result.get("structuredContent"):
            blobs.append(result["structuredContent"])
        for c in result.get("content", []) or []:
            if c.get("type") == "text":
                try:
                    blobs.append(json.loads(c["text"]))
                except (json.JSONDecodeError, TypeError):
                    blobs.append(c["text"])

    for blob in blobs:
        if isinstance(blob, str):
            # Text fallback: price shortly after the flight number.
            m = re.search(r"FR\s*" + target[2:] + r"\b", blob, re.I)
            if m:
                window = blob[m.end(): m.end() + 400]
                p = re.search(r"(?:€|EUR)?\s*(\d{1,4}(?:[.,]\d{2}))", window)
                if p:
                    return float(p.group(1).replace(",", "."))
            continue
        for node in _walk(blob):
            if not isinstance(node, dict):
                continue
            hit = any(
                isinstance(v, str) and norm_flight(v) == target
                for k, v in node.items() if "flight" in k.lower() or k.lower() in ("number", "code")
            )
            if hit:
                price = _first_price(node)
                if price is not None:
                    return price
    return None


def ryanair_price(leg: dict):
    client = McpClient(RYANAIR_MCP)
    client.start()
    result = client.call("search_flights", {
        "origin": leg["origin"],
        "destination": leg["destination"],
        "dateOut": leg["date"],
        "roundTrip": False,
        "passengers": {"adults": CONFIG["passengers"]},
    })
    save_debug(f"ryanair_{leg['id']}.json", result)
    price = extract_flight_price(result, leg["flight"])
    if price is None:
        # Fallback: ask for a booking link for that exact flight, which checks live availability.
        result2 = client.call("get_booking_link", {
            "origin": leg["origin"],
            "destination": leg["destination"],
            "dateOut": leg["date"],
            "flightNumber": leg["flight"],
            "currencyCode": CONFIG["currency"],
        })
        save_debug(f"ryanair_{leg['id']}_bookinglink.json", result2)
        price = extract_flight_price(result2, leg["flight"])
    return price


# --------------------------------------------------------------------------- #
# Lufthansa via SerpApi Google Flights
# --------------------------------------------------------------------------- #
def lufthansa_price(leg: dict):
    key = os.environ.get("SERPAPI_KEY")
    if not key:
        print("  SERPAPI_KEY not set - skipping Lufthansa")
        return None
    params = {
        "engine": "google_flights",
        "departure_id": leg["origin"],
        "arrival_id": leg["destination"],
        "outbound_date": leg["date"],
        "type": "2",  # one way
        "currency": CONFIG["currency"],
        "hl": "en",
        "gl": "de",
        "adults": CONFIG["passengers"],
        "api_key": key,
    }
    r = requests.get("https://serpapi.com/search.json", params=params, timeout=TIMEOUT)
    r.raise_for_status()
    data = r.json()
    save_debug(f"lufthansa_{leg['id']}.json", {k: v for k, v in data.items() if k != "search_metadata"})
    target = norm_flight(leg["flight"])
    best = None
    for group in ("best_flights", "other_flights"):
        for itin in data.get(group, []) or []:
            numbers = {norm_flight(seg.get("flight_number", "")) for seg in itin.get("flights", [])}
            if target in numbers and isinstance(itin.get("price"), (int, float)):
                best = itin["price"] if best is None else min(best, itin["price"])
    return float(best) if best is not None else None


# --------------------------------------------------------------------------- #
# Storage, lows and alerts
# --------------------------------------------------------------------------- #
def load_rows():
    if not CSV_PATH.exists():
        return []
    with CSV_PATH.open() as f:
        return list(csv.DictReader(f))


def append_rows(rows):
    new = not CSV_PATH.exists()
    CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
    with CSV_PATH.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerows(rows)


def latest_by_leg(rows):
    out = {}
    for r in rows:
        out[r["leg"]] = float(r["price"])
    return out


def last_check(rows, carrier):
    ts = [r["timestamp"] for r in rows if r["carrier"] == carrier]
    return datetime.fromisoformat(max(ts)) if ts else None


def notify(subject: str, body: str):
    print(f"\n=== ALERT ===\n{subject}\n{body}\n")
    # Email (Gmail: use an app password)
    user, pw, to = (os.environ.get(k) for k in ("SMTP_USER", "SMTP_PASSWORD", "ALERT_EMAIL_TO"))
    if user and pw and to:
        try:
            msg = EmailMessage()
            msg["Subject"], msg["From"], msg["To"] = subject, user, to
            msg.set_content(body)
            host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
            with smtplib.SMTP_SSL(host, 465, timeout=30) as s:
                s.login(user, pw)
                s.send_message(msg)
            print("  email sent")
        except Exception as e:  # noqa: BLE001
            print(f"  email failed: {e}")
    # WhatsApp via CallMeBot (free, messages to your own number)
    phone, apikey = os.environ.get("CALLMEBOT_PHONE"), os.environ.get("CALLMEBOT_APIKEY")
    if phone and apikey:
        try:
            text = urllib.parse.quote(f"{subject}\n{body}")
            r = requests.get(
                f"https://api.callmebot.com/whatsapp.php?phone={phone}&text={text}&apikey={apikey}",
                timeout=30,
            )
            print(f"  whatsapp: HTTP {r.status_code}")
        except Exception as e:  # noqa: BLE001
            print(f"  whatsapp failed: {e}")


def main():
    now = datetime.now(timezone.utc).replace(microsecond=0)
    rows = load_rows()
    force_lh = os.environ.get("FORCE_LUFTHANSA") == "1"

    lh_last = last_check(rows, "lufthansa")
    lh_due = force_lh or lh_last is None or (now - lh_last).total_seconds() >= \
        CONFIG["lufthansa_min_hours_between_checks"] * 3600

    # Lows before this run
    prev_leg_low, prev_trip_low = {}, {}
    trips_by_leg = {leg["id"]: t["name"] for t in CONFIG["trips"] for leg in t["legs"]}
    running = {}
    for r in rows:
        leg, p = r["leg"], float(r["price"])
        prev_leg_low[leg] = min(prev_leg_low.get(leg, p), p)
        running[leg] = p
        trip = next(t for t in CONFIG["trips"] if t["name"] == r["trip"])
        ids = [l["id"] for l in trip["legs"]]
        if all(i in running for i in ids):
            tot = sum(running[i] for i in ids)
            prev_trip_low[trip["name"]] = min(prev_trip_low.get(trip["name"], tot), tot)

    new_rows, failures = [], []
    for trip in CONFIG["trips"]:
        for leg in trip["legs"]:
            if leg["carrier"] == "lufthansa" and not lh_due:
                continue
            print(f"Checking {leg['flight']} {leg['origin']}->{leg['destination']} {leg['date']} ...")
            try:
                price = ryanair_price(leg) if leg["carrier"] == "ryanair" else lufthansa_price(leg)
            except Exception as e:  # noqa: BLE001
                print(f"  ERROR: {e}")
                failures.append(leg["id"])
                continue
            if price is None:
                print("  flight not found in results (sold out, not on sale, or response format changed - see debug/)")
                failures.append(leg["id"])
                continue
            print(f"  {price:.2f} {CONFIG['currency']}")
            new_rows.append({
                "timestamp": now.isoformat(), "trip": trip["name"], "leg": leg["id"],
                "carrier": leg["carrier"], "route": f"{leg['origin']}-{leg['destination']}",
                "date": leg["date"], "price": f"{price:.2f}", "currency": CONFIG["currency"],
            })

    if not new_rows:
        print("No prices fetched this run.")
        return 1 if failures and not rows else 0

    append_rows(new_rows)

    # New lows?
    latest = latest_by_leg(rows + new_rows)
    alerts = []
    for r in new_rows:
        p, prev = float(r["price"]), prev_leg_low.get(r["leg"])
        if prev is not None and p < prev:
            alerts.append(f"{r['leg']} ({r['route']}, {r['date']}): {p:.2f} € (previous low {prev:.2f} €)")
    for trip in CONFIG["trips"]:
        ids = [l["id"] for l in trip["legs"]]
        if all(i in latest for i in ids) and any(r["trip"] == trip["name"] for r in new_rows):
            tot = sum(latest[i] for i in ids)
            prev = prev_trip_low.get(trip["name"])
            if prev is not None and tot < prev:
                alerts.append(f"{trip['name']} round trip: {tot:.2f} € (previous low {prev:.2f} €)")

    if alerts:
        totals = []
        for trip in CONFIG["trips"]:
            ids = [l["id"] for l in trip["legs"]]
            if all(i in latest for i in ids):
                totals.append(f"{trip['name']} now: {sum(latest[i] for i in ids):.2f} €")
        dash = os.environ.get("DASHBOARD_URL", "")
        notify("✈️ New low fare", "\n".join(alerts + [""] + totals + ([dash] if dash else [])))
    else:
        print("No new lows.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
