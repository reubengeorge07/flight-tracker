# Faro fare tracker

Checks these flights every 30 minutes on GitHub Actions, logs the price, and pings you on a new low:

| Flight | Route | Date |
|---|---|---|
| FR5783 | Memmingen → Faro | Wed 24 Mar 2027 |
| FR5782 | Faro → Memmingen | Sun 28 Mar 2027 |
| FR5782 | Faro → Memmingen | Tue 30 Mar 2027 |
| FR5782 | Faro → Memmingen | Wed 31 Mar 2027 |

The dashboard compares the three return dates, each combined with the 24 March flight out.

Prices come from the public fare finder API behind ryanair.com (no key needed). It is undocumented, so it can change without notice.
A price is only recorded when both the flight number and the date match. Fares are for one adult, without bags or seats.

An alert goes out when a round-trip total (both flights added) drops below its previous low, for any of the three return dates. Single flights do not trigger alerts.

## Setup (about 15 minutes)

1. **Create a public GitHub repo** and push this folder to it.
   (GitHub Pages is free for public repos. Only prices end up in the repo; your keys stay in Secrets.)
2. **Turn on the dashboard:** Settings → Pages → Source: *Deploy from a branch* → Branch `main`, folder `/docs`.
   It will be at `https://<your-username>.github.io/<repo-name>/`.
3. **Add secrets:** Settings → Secrets and variables → Actions → *New repository secret*. All are optional and only used for alerts.

   | Secret | What to put |
   |---|---|
   | `NTFY_TOPIC` | Phone notifications: install the ntfy app, subscribe to a hard-to-guess topic name, and put the same name here. Anyone else can subscribe to it too. Keep it private |
   | `SMTP_USER` | For email instead: your Gmail address |
   | `SMTP_PASSWORD` | A Gmail **app password** (Google account → Security → 2-Step Verification → App passwords) |
   | `ALERT_EMAIL_TO` | Where alerts go (can be the same address) |
   | `ALERT_EMAIL_TO_2` | Optional second address. Each person gets a separate email |
   | `CALLMEBOT_PHONE` | Your WhatsApp number with country code, e.g. `+4915112345678` |
   | `CALLMEBOT_APIKEY` | From CallMeBot: follow the WhatsApp steps on callmebot.com (you message their bot once and it replies with your key) |

4. **Run it once by hand:** Actions → *Check flight prices* → *Run workflow*.
   Tick "Only send a test notification" to check that alerts reach you.
   After that it runs on its own every 30 minutes.

## If a flight shows "not found"

The run log says which leg, and the raw API answers are attached to each run as a `debug-…` artifact.
Common reasons: the flight isn't on sale yet, it's sold out, or the response format changed.
The API returns the cheapest fare for the route that day, so a second, cheaper flight on the same day could also hide yours.
If the format changed, the parsing lives in `ryanair_price()` in `tracker/check_prices.py`.

## Changing flights

Edit `config.json`. Each entry in `legs` needs a unique `id`, `carrier` (`ryanair`), airports, date and flight number. `trips` lists which leg ids make a round trip.
Then update the `LEGS` / `TRIPS` labels at the top of the script in `docs/index.html`.

## Notes

- GitHub's scheduled runs can start 5–15 minutes late at busy times. That's normal.
- If Ryanair starts refusing GitHub's servers, the same script runs unchanged on a Raspberry Pi or a small VPS with cron.
- Test locally: `pip install -r requirements.txt && python tracker/check_prices.py`
