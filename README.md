# Consumer credit market report

A personal daily report: <https://lshen67.github.io/my-news/>

1. **Credit market update**: FCA consumer credit news; Zopa, Lendable, Abound, Fluro, Monzo, 118 118 Money, Capital One UK, Upcredit, Revolut, Carmoola, Funding Circle, Vanquis, NewDay; price comparison and credit marketplaces (ClearScore, MONY Group, Experian, Compare the Market); credit bureaus; open banking (open finance, pay by bank, VRPs); 2-year SONIA rate (Bank of England OIS spot curve).
2. **Local news and house market**: Westminster news; Nottingham landlord news (licensing, HMOs, private renting); new sales at Maunsel Street and Nottingham One (from the Family board's Land Registry check).
3. **Always-on hobbies**: Formula 1, Fulham (men).
4. **Short-term interests**: Reiss price watch (Reiss blocks automated checks, so this only links to the product).
5. **Financial story**: shares I watch (QFIN, COF; FT Markets) and £1 in $ and ¥ (ECB reference rates via frankfurter.dev), each with its daily change; then the whole portfolio in one place: a summary (whole portfolio, Liquid = Investment ISA, Long-term = Pension + Junior ISA, and each account) and a holdings table with weights of the whole portfolio, Day / 3M / 1Y returns and change since 29 Nov 2026; then the portfolio by region and by sector. Prices refresh every 12 hours (`prices.yml`, `scripts/update_prices.py`, holdings and accounts in `prices_config.json`). Unit counts are in the `PORTFOLIO_UNITS` secret (one list for all accounts) and never stored here. Plus markets news.

- A NEW badge marks stories that were not in any report from the previous 3 days (same link or same story; `seen_history.json`, `mark_new()` in `scripts/build_report.py`).
- Stories are chosen by trust of the outlet, popularity (how many outlets carry the same story), relevance to the box's keywords and freshness (`recent()` in `scripts/build_report.py`). F1 and Fulham also show the latest highlights video (last 6 days) from the official FORMULA 1 YouTube channel, and for Fulham from Sky Sports Premier League first, then Fulham FC (public channel feeds). Limits: Regulation 3, Lendable / Capital One UK / Fluro 2 each, other lenders 1 each, price comparison / credit marketplaces (ClearScore, MONY Group, Experian, Compare the Market) 1 each, Credit bureaus 3, F1 3, Fulham 2, Markets 3, Westminster 3, Nottingham 3.
- `report_config.json`: what goes in each section (search terms, feeds, how many stories, how many days back).
- `scripts/build_report.py`: builds `report.json`.
- `.github/workflows/news.yml`: runs every morning at 06:37 UTC.
- `scripts/summarise.py`: adds a short AI summary to each news box using Google Gemini (needs the `GEMINI_API_KEY` repository secret from Google AI Studio; skipped without it; optional `GEMINI_MODEL` variable pins a model). If Gemini is unavailable or out of quota, `scripts/claude_backup.py` takes over using the Claude API (needs the `ANTHROPIC_API_KEY` secret). The page shows a "Section summary" button per box (made each morning). Each story has "Ask AI: Claude · ChatGPT" links (iPad/modern browsers only) that open that app with a ready-made prompt for a 3-bullet summary with source links; it runs on your own free account there, so no API key or quota is used. The older GitHub-issue route (`summary-request.yml`, `scripts/summarise_one.py`, `summaries_cache.json`) is still in the repo; cached summaries still show as "Summary".
- `index.html`: the page (works on modern browsers and the Kindle browser).

## How the portfolio figures work
- Weights are shares of the whole portfolio (Investment ISA, Pension and Junior ISA together); no £ amounts are shown. Liquid = Investment ISA; Long-term = Pension and Junior ISA.
- Day = latest daily change. 3M / 1Y = total return from FT Markets (FutureWise Class 7 uses Class 9; IUSA uses VUSA). Since (Summary only) = change from the prices on 29 Nov 2026. Group figures assume today's holdings throughout.
- Regions follow each fund's investment area; FutureWise is split by its underlying funds (factsheet, 30 Sep 2026). Sectors are looked through to each fund's holdings (FT Markets) and shown as weights only, condensed into 7 groups (`sector_groups` in `prices_config.json`); gold, bonds, property and cash go into "Other". A region's change is the value-weighted change of the holdings in it, not an index return.
- Prices: London-listed ETFs/ETCs from Alpha Vantage or FT (delayed); funds use the daily fund price (FT Markets); FutureWise Class 7 is an estimate (last real price moved by Class 9). Refreshed every 12 hours.
