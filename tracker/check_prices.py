"""Check prices for the configured flights, append them to docs/data/prices.csv
and send an alert when a leg or a round trip hits a new low.

Prices come from Ryanair's public fare finder API (no key needed).
"""
from __future__ import annotations

import csv
import itertools
import json
import os
import re
import smtplib
import sys
import time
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
    (DEBUG_DIR / name).write_text(text, encoding="utf-8")


# --------------------------------------------------------------------------- #
# Ryanair fare finder (the public API behind ryanair.com, no key needed)
# --------------------------------------------------------------------------- #
RYANAIR_FARES = "https://services-api.ryanair.com/farfnd/v4/oneWayFares"


def ryanair_price(leg: dict):
    """Return the fare for exactly this flight number on this date, or None."""
    r = requests.get(RYANAIR_FARES, params={
        "departureAirportIataCode": leg["origin"],
        "arrivalAirportIataCode": leg["destination"],
        "outboundDepartureDateFrom": leg["date"],
        "outboundDepartureDateTo": leg["date"],
        "currency": CONFIG["currency"],
    }, timeout=TIMEOUT)
    r.raise_for_status()
    data = r.json()
    save_debug(f"ryanair_{leg['id']}.json", data)
    for fare in data.get("fares") or []:
        out = fare["outbound"]
        if (norm_flight(out["flightNumber"]) == norm_flight(leg["flight"])
                and out["departureDate"].startswith(leg["date"])):
            if out["price"]["currencyCode"] != CONFIG["currency"]:
                raise RuntimeError(f"Unexpected currency {out['price']['currencyCode']}")
            return float(out["price"]["value"])
    return None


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


def send_emails(subject: str, body: str):
    """Email each configured recipient separately. None if not set up, else whether all were sent."""
    user = os.environ.get("SMTP_USER", "").strip()
    pw = "".join(os.environ.get("SMTP_PASSWORD", "").split())  # Gmail shows app passwords with spaces
    recipients = [a for a in (os.environ.get(k, "").strip() for k in ("ALERT_EMAIL_TO", "ALERT_EMAIL_TO_2")) if a]
    if not (user and pw and recipients):
        return None
    ok = True
    # Addresses are never printed: run logs of a public repo are public.
    for n, to in enumerate(recipients, 1):
        try:
            msg = EmailMessage()
            msg["Subject"], msg["From"], msg["To"] = subject, user, to
            msg.set_content(body)
            host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
            with smtplib.SMTP_SSL(host, 465, timeout=30) as s:
                s.login(user, pw)
                s.send_message(msg)
            print(f"  email {n} of {len(recipients)} sent")
        except Exception as e:  # noqa: BLE001
            ok = False
            reason = f" (SMTP code {e.smtp_code})" if isinstance(e, smtplib.SMTPResponseException) else ""
            print(f"  email {n} of {len(recipients)} failed: {type(e).__name__}{reason}")
    return ok


def send_ntfy(subject: str, body: str):
    """Push notification via ntfy.sh. None if not set up, else whether it was sent."""
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        return None
    payload = {"topic": topic, "title": subject, "message": body}
    if os.environ.get("DASHBOARD_URL"):
        payload["click"] = os.environ["DASHBOARD_URL"]
    reason = ""
    for attempt in range(3):
        if attempt:
            time.sleep(5)
        try:
            r = requests.post("https://ntfy.sh/", json=payload, timeout=30)
            if r.ok:
                print("  ntfy sent")
                return True
            reason = f"HTTP {r.status_code}"
        except requests.RequestException as e:
            reason = type(e).__name__
    print(f"  ntfy failed: {reason}")
    return False


def send_whatsapp(subject: str, body: str):
    """WhatsApp via CallMeBot. None if not set up, else whether it was sent."""
    phone, apikey = os.environ.get("CALLMEBOT_PHONE"), os.environ.get("CALLMEBOT_APIKEY")
    if not (phone and apikey):
        return None
    try:
        r = requests.get("https://api.callmebot.com/whatsapp.php",
                         params={"phone": phone, "text": f"{subject}\n{body}", "apikey": apikey}, timeout=30)
        print(f"  whatsapp: HTTP {r.status_code}")
        return r.ok
    except requests.RequestException as e:
        print(f"  whatsapp failed: {type(e).__name__}")
        return False


def notify(subject: str, body: str) -> bool:
    """Send through every channel that is set up. True if there is one and all succeeded."""
    print(f"\n=== ALERT ===\n{subject}\n{body}\n")
    results = [r for r in (send(subject, body) for send in (send_ntfy, send_emails, send_whatsapp)) if r is not None]
    if not results:
        print("  no notifications set up (add the NTFY_TOPIC secret)")
    return bool(results) and all(results)


def main():
    if os.environ.get("TEST_NOTIFICATION") == "true":
        return 0 if notify("Fare tracker test", "Notifications are working.") else 1

    now = datetime.now(timezone.utc).replace(microsecond=0)
    rows = load_rows()

    # Lows before this run
    prev_leg_low, prev_trip_low = {}, {}
    for r in rows:
        leg, p = r["leg"], float(r["price"])
        prev_leg_low[leg] = min(prev_leg_low.get(leg, p), p)
    # Totals are compared once per check, after all of that check's prices are in.
    running = {}
    for _, group in itertools.groupby(rows, key=lambda r: r["timestamp"]):
        running.update(latest_by_leg(group))
        for trip in CONFIG["trips"]:
            if all(i in running for i in trip["legs"]):
                tot = sum(running[i] for i in trip["legs"])
                prev_trip_low[trip["name"]] = min(prev_trip_low.get(trip["name"], tot), tot)

    new_rows, failures = [], []
    for leg in CONFIG["legs"]:
        print(f"Checking {leg['flight']} {leg['origin']}->{leg['destination']} {leg['date']} ...")
        try:
            price = ryanair_price(leg)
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
            "timestamp": now.isoformat(), "trip": "Ryanair", "leg": leg["id"],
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
        ids = trip["legs"]
        if all(i in latest for i in ids) and any(r["leg"] in ids for r in new_rows):
            tot = sum(latest[i] for i in ids)
            prev = prev_trip_low.get(trip["name"])
            if prev is not None and tot < prev:
                alerts.append(f"{trip['name']} round trip: {tot:.2f} € (previous low {prev:.2f} €)")

    if alerts:
        totals = []
        for trip in CONFIG["trips"]:
            ids = trip["legs"]
            if all(i in latest for i in ids):
                totals.append(f"{trip['name']} now: {sum(latest[i] for i in ids):.2f} €")
        dash = os.environ.get("DASHBOARD_URL", "")
        notify("✈️ New low fare", "\n".join(alerts + [""] + totals + ([dash] if dash else [])))
    else:
        print("No new lows.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
