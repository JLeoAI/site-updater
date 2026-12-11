# ArrivalOfTheReplays — Automated Site Updater

Automated GitHub Actions updater for [arrivalofthereplays.com](https://arrivalofthereplays.com).

- Runs every 15 minutes for fast ranked 1v1 replay updates and once an hour for full stats rebuilds.
- Uses GitHub Actions Cache (3-tier split) + optional encrypted `data-seed` Release backup for cold-start recovery.
- Enforces automated JS/JSON validation, `site/live/scan.py`, and `stats_api/assert_clean.py --strict-public` before every Cloudflare Pages deployment via `wrangler`.
