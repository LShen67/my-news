# Consumer credit market report

A personal daily report: <https://lshen67.github.io/my-news/>

1. **Credit market update**: FCA consumer credit news; Zopa, Lendable, Abound, Fluro, Monzo, 118 118 Money, Capital One UK, Upcredit, Revolut, Carmoola, Funding Circle, Vanquis, NewDay; credit bureaus; 2-year SONIA rate (Bank of England OIS spot curve).
2. **Local news and house market**: Westminster news; Nottingham landlord news (licensing, HMOs, private renting); new sales at Maunsel Street and Nottingham One (from the Family board's Land Registry check).
3. **Always-on hobbies**: Formula 1, Fulham (men).
4. **Short-term interests**: Reiss price watch (Reiss blocks automated checks, so this only links to the product).
5. **Financial story**: London prices (£ per unit) and day change for VUSA, VERG, VJPN, VFEM, VAPX, VUKE, VAGS from Alpha Vantage (needs the free `ALPHAVANTAGE_API_KEY` secret), plus hand-entered prices for funds with no free price feed (Fidelity, L&G, Invesco gold) and markets news. Quantities and values are deliberately not stored here, because the site is public.

- `report_config.json`: what goes in each section (search terms, feeds, how many stories, how many days back).
- `scripts/build_report.py`: builds `report.json`.
- `.github/workflows/news.yml`: runs every morning at 06:37 UTC.
- `scripts/summarise.py`: adds a short AI summary to each news box using Google Gemini (needs the `GEMINI_API_KEY` repository secret from Google AI Studio; skipped without it; optional `GEMINI_MODEL` variable pins a model). If Gemini is unavailable or out of quota, `scripts/claude_backup.py` takes over using the Claude API (needs the `ANTHROPIC_API_KEY` secret). The page shows a "Section summary" button per box (made each morning). Story summaries are made on request: "Get AI summary" opens a pre-filled GitHub issue; when the repo owner submits it, `summary-request.yml` runs `scripts/summarise_one.py`, replies with the summary, closes the issue and adds it to the report (cached in `summaries_cache.json`).
- `index.html`: the page (works on modern browsers and the Kindle browser).
