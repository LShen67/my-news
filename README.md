# Consumer credit market report

A personal daily report: <https://lshen67.github.io/my-news/>

1. **Credit market update**: FCA consumer credit news; Zopa, Lendable, Abound, Fluro, Monzo, 118 118 Money, Capital One UK, Upcredit, Revolut, Carmoola, Funding Circle, Vanquis, NewDay; price comparison and credit marketplaces (ClearScore, MONY Group, Experian, Compare the Market); credit bureaus; 2-year SONIA rate (Bank of England OIS spot curve).
2. **Local news and house market**: Westminster news; Nottingham landlord news (licensing, HMOs, private renting); new sales at Maunsel Street and Nottingham One (from the Family board's Land Registry check).
3. **Always-on hobbies**: Formula 1, Fulham (men).
4. **Short-term interests**: Reiss price watch (Reiss blocks automated checks, so this only links to the product).
5. **Financial story**: the whole portfolio in one place: a summary (whole portfolio, Liquid = Investment ISA, Long-term = Pension + Junior ISA, and each account) and a holdings table with weights of the whole portfolio, Day / 1M / 3M / 1Y returns and change since 29 Nov 2026; then the portfolio by region and by sector. Prices refresh every 12 hours (`prices.yml`, `scripts/update_prices.py`, holdings and accounts in `prices_config.json`). Unit counts are in the `PORTFOLIO_UNITS` secret (one list for all accounts) and never stored here. Plus markets news.

- Stories are chosen by trust of the outlet, popularity (how many outlets carry the same story), relevance to the box's keywords and freshness (`recent()` in `scripts/build_report.py`). F1 and Fulham also show the latest highlights video (last 6 days) from the official FORMULA 1 and Fulham FC YouTube channels (public channel feeds). Limits: Regulation 3, Lendable / Capital One UK / Fluro 2 each, other lenders 1 each, price comparison / credit marketplaces (ClearScore, MONY Group, Experian, Compare the Market) 1 each, Credit bureaus 3, F1 3, Fulham 2, Markets 3, Westminster 3, Nottingham 3.
- `report_config.json`: what goes in each section (search terms, feeds, how many stories, how many days back).
- `scripts/build_report.py`: builds `report.json`.
- `.github/workflows/news.yml`: runs every morning at 06:37 UTC.
- `scripts/summarise.py`: adds a short AI summary to each news box using Google Gemini (needs the `GEMINI_API_KEY` repository secret from Google AI Studio; skipped without it; optional `GEMINI_MODEL` variable pins a model). If Gemini is unavailable or out of quota, `scripts/claude_backup.py` takes over using the Claude API (needs the `ANTHROPIC_API_KEY` secret). The page shows a "Section summary" button per box (made each morning). Story summaries are made on request: "Get AI summary" opens a pre-filled GitHub issue; when the repo owner submits it, `summary-request.yml` runs `scripts/summarise_one.py`, replies with the summary, closes the issue and adds it to the report (cached in `summaries_cache.json`).
- `index.html`: the page (works on modern browsers and the Kindle browser).
