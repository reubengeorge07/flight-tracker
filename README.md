# Faro fare tracker

Checks these flights every 30 minutes on GitHub Actions, logs the price, and pings you on a new low:

| Flight | Route | Date | Source | How often |
|---|---|---|---|---|
| FR5783 | Memmingen → Faro | 24 Mar 2027 | Ryanair MCP server (no key) | every 30 min |
| FR5782 | Faro → Memmingen | 31 Mar 2027 | Ryanair MCP server (no key) | every 30 min |
| LH4178 | Munich → Faro | 24 Mar 2027 | Google Flights via SerpApi | every 8 h |
| LH1787 | Faro → Munich | 31 Mar 2027 | Google Flights via SerpApi | every 8 h |

Lufthansa only sells its fare API to partners, so Lufthansa prices come from Google Flights through SerpApi.
The free SerpApi plan allows 250 searches a month. 2 legs × 3 checks a day ≈ 180 a month, which fits.
Change `lufthansa_min_hours_between_checks` in `config.json` if you upgrade.

An alert goes out when a single leg **or** a round-trip total (both legs added) drops below its previous low.

## Setup (about 15 minutes)

1. **Create a public GitHub repo** and push this folder to it.
   (GitHub Pages is free for public repos. Only prices end up in the repo; your keys stay in Secrets.)
2. **Turn on the dashboard:** Settings → Pages → Source: *Deploy from a branch* → Branch `main`, folder `/docs`.
   It will be at `https://<your-username>.github.io/<repo-name>/`.
3. **Add secrets:** Settings → Secrets and variables → Actions → *New repository secret*. All are optional; add the ones you want.

   | Secret | What to put |
   |---|---|
   | `SERPAPI_KEY` | Free key from serpapi.com (needed for Lufthansa) |
   | `SMTP_USER` | Your Gmail address |
   | `SMTP_PASSWORD` | A Gmail **app password** (Google account → Security → 2-Step Verification → App passwords) |
   | `ALERT_EMAIL_TO` | Where alerts go (can be the same address) |
   | `CALLMEBOT_PHONE` | Your WhatsApp number with country code, e.g. `+4915112345678` |
   | `CALLMEBOT_APIKEY` | From CallMeBot: follow the WhatsApp steps on callmebot.com (you message their bot once and it replies with your key) |

4. **Run it once by hand:** Actions → *Check flight prices* → *Run workflow* (tick "Check Lufthansa now").
   After that it runs on its own every 30 minutes.

## If a flight shows "not found"

The run log says which leg, and the raw API answers are attached to each run as a `debug-…` artifact.
Common reasons: the flight isn't on sale yet, it's sold out, or the response format changed.
If the format changed, the parsing lives in `extract_flight_price()` (Ryanair) and `lufthansa_price()` in `tracker/check_prices.py`.

## Changing flights

Edit `config.json`. Each leg needs an `id`, `carrier` (`ryanair` or `lufthansa`), airports, date and flight number.
Then update the `LEGS` / `TRIPS` labels at the top of the script in `docs/index.html`.

## Notes

- GitHub's scheduled runs can start 5–15 minutes late at busy times. That's normal.
- If Ryanair starts refusing GitHub's servers, the same script runs unchanged on a Raspberry Pi or a small VPS with cron.
- Test locally: `pip install -r requirements.txt && python tracker/check_prices.py`
