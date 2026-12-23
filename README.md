# News

A personal daily report: <https://lshen67.github.io/my-news/>

A build on GitHub Actions gathers the news every hour, saves it as `report.json`, and `index.html` shows it (it also installs as an app). Public sections: **AI and credit news**, **Always-on hobbies**, **Learn Claude** and **Career**. The other sections are personal and can be locked (see **Private mode**).

| File | What it does |
| --- | --- |
| `index.html`, `sw.js` | The page and its offline copy. Plain ES5 JavaScript, so old browsers work |
| `report_config.json` | The public boxes: sources, keywords, limits |
| `scripts/build_report.py` | Builds `report.json` |
| `scripts/notify.py`, `scripts/weather_warnings.py` | The morning phone notification (ntfy), with Met Office warnings |
| `scripts/price_watch.py`, `scripts/update_prices.py` | Price checks and fund prices |
| `scripts/archive_report.py` | Keeps 14 days for "Yesterday's news", search and the Sunday recap |
| `scripts/run_state.py` | Lets the first run in each UK time window do the once-a-day jobs, as GitHub can delay or drop runs |
| `scripts/vault.py`, `scripts/split_report.py`, `scripts/quiet.py` | Private mode |

## Private mode

This repository, its page and its job logs are public. With the `PRIVATE_PASSPHRASE` repository secret set, everything personal is kept in them only as ciphertext:

- **What is private** is listed in `private/manifest.json`: the private sections' boxes and settings, their caches, fund prices, and the detailed notes (`private_notes.md`). Sections marked `"private": true` in `report_config.json` are private.
- **How it works:** a job opens the private files, runs, then seals them again before anything is saved (`scripts/vault.py`): AES-256-GCM, with a key made from the passphrase by PBKDF2-SHA256 (600,000 rounds, [OWASP's figure](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html)). `report.json` keeps only the public sections; the rest is in `private/report.enc`.
- **On your devices:** type the passphrase once in the 🔒 Private card. The browser keeps only the key made from it and decrypts on the device. It needs iOS 16.4 or a current Chrome, Edge or Firefox; older browsers show the public sections.
- **Choose a long passphrase** (five or six random words): anyone can download the ciphertext and try guesses offline.
- **Don't lose or change it:** there is no reset. A different secret stops the build ("does not open private/vault.enc") and changes nothing.
- **Logs and issues** say only that a private box worked or not. Problems are noted in `private_log.txt`, which is sealed too.
- Without the secret nothing is locked: the listed files stay readable, as before.
- Changes can be left for the build without knowing the passphrase: see "Maintaining private files" in `scripts/vault.py`.

Secrets (API keys, the homes' details, portfolio units, mailbox logins) are only ever in GitHub Actions secrets. The spending page (`spend/`) has its own passphrase.

## Fresh news on open (auto-update)

GitHub sometimes delays or drops the hourly build (scheduled runs can be late or skipped when GitHub is busy), so the app can ask for a build itself: when you open it, come back to it, tap ↻ or tap the status line and the news is **over an hour old**, it starts the build on GitHub and picks up the fresh news a few minutes later ("fresh news on its way"). It asks at most once every 20 minutes per device.

- **Turn it on** on each device: when the news is over an hour old, the status line shows **turn on auto-update**. Tap it and paste a GitHub token that can run this repository's Actions: a fine-grained token with access to **my-news only** and the permission **Actions: Read and write** (that's what starting a workflow needs). If you already use sync, you can add that permission and repository to your sync token on GitHub instead and leave the box empty.
- The token stays in that browser (`localStorage`), never in the repository or the website. If it stops working, the status line says so with a **fix** link.
- The hourly GitHub schedule still runs as before; this only fills the gaps.

## Sync across devices

What you do in the app is saved in each device's browser: Learn and Career ticks, stories you've opened (greyed out, and no longer counted as NEW), stories you swiped away (and Undo), and videos you've watched. To keep all of it in step on your phone, iPad and Chromebook, tap **Turn on sync** in an Up next card (Learn or Career) on each device and paste a GitHub token. Everything then syncs on its own: when you tick, when you open the app, and when you come back to it (the latest change wins).

- **Make the token once** on GitHub: Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token. Give it no repository access and one account permission: **Gists: Read and write** ([GitHub docs](https://docs.github.com/en/rest/authentication/permissions-required-for-fine-grained-personal-access-tokens)). Paste the same token on each device.
- **Where progress is kept:** a private (secret) gist on your account, `my-news-learned.json`, made by the first device; the others find it. It holds only links and times: lessons ticked or unticked, stories opened (last 14 days) or hidden (last 30 days), videos watched (last 30 days).
- **The token stays in the browser** of each device (`localStorage`); it is never in this repository or the website. **Turn off** in the Up next card removes it from that device and keeps your ticks. If the token expires, the card says so: turn sync off and on again with a new token.
- Not on the Kindle; the **progress link** still works everywhere as a manual alternative.

## Choosing stories

- Stories are chosen by trust of the outlet, how many outlets carry them, relevance to the box's keywords, and freshness. Those from the last 7 days come first; older ones only fill gaps and are marked "older".
- "Today in 60 seconds" is the day's 5 most-covered public headlines, one per event. No AI is involved.
- Credit and AI-in-lending boxes are UK-only, and company boxes skip stories that only mention a company in someone's past.
- Stock-exchange filings, ratings notices, listing pages and low-quality market sites are filtered out (`JUNK_TITLE`, `JUNK_SOURCES`).
- The archive keeps every story shown at any point in a day; ones that dropped out later are marked "earlier that day".

## Companies House filings

Recent filings from the Companies House API, mostly director appointments and resignations. Companies and numbers are in `report_config.json`. Setup (free): on developer.company-information.service.gov.uk create a **Live** application, then a key of type **REST**, and add it as the `COMPANIES_HOUSE_API_KEY` secret.

## When a news source is busy
Google News searches are cached for 3 hours (`google_cache.json`), so the hourly refresh asks Google about a third as often. If Google refuses, the last saved results (up to 2 days old) are used, and after 3 refusals in a run it stops asking until the next run. If a box still comes out thinner than earlier in the day, it keeps today's earlier stories (from `archive/`) and the page notes "Some stories are from an earlier update".

## Li Chess (`chess/`)

An ad-free chess analysis app at <https://lshen67.github.io/my-news/chess/> (an app of its own: the News app's `scope` is only its own page, `index.html`, because a browser won't offer to install an app that sits inside another installed app's scope, so keep the two apart). Type a Chess.com and/or Lichess username and it downloads your games straight to your device (Chess.com Published-Data API, monthly archives; Lichess API game export, streamed), then shows:
- **Report**: score overall, as White and as Black; openings by colour (best and weakest with 5+ games); results by time control, opponent rating (100+ below, within 100, 100+ above) and game length; how games end; how you do when short of time (under 10% of the clock, from the clock times in the games); a rating chart; and a "What to work on" list worked out from these numbers.
- **Mistakes**: Stockfish 19 lite (WebAssembly, single-threaded, about 1.8 MB, runs in the browser) checks every move of your last 10 to 100 games at depth 10. Moves are graded with Lichess's win-percentage scale (inaccuracy 10+, mistake 20+, blunder 30+ points). It shows blunders per game, when (opening, middlegame, endgame) and with which piece, missed mates, and winning positions (80%+) that weren't won. Lichess games that were already analysed on Lichess use that analysis. Checked games are remembered, so you can stop and carry on.
- **Puzzles**: positions from your own games where you blundered or missed a mate or a winning move: tap a piece, then its square; the engine's move, or any move Stockfish rates as good, counts as solved; "Show answer" highlights the move.

Nothing is sent anywhere except those two APIs; games are kept in the browser (IndexedDB) and analysis and solved puzzles in localStorage. Licences: Stockfish (GPL-3), chess.js (BSD-2), cburnett pieces (GPLv2+); see `chess/LICENSES.md`. Note: Chess.com and Lichess can refuse downloads from some networks (for example cloud servers); the app then says so.

**Review** (the fourth tab, `chess/review.js`): paste one game's PGN, or pick a loaded game, and Stockfish checks every move on the device at depth 12, 16 or 20, keeping its two best lines. Each move gets a label (brilliant, great, best, excellent, good, book, forced, inaccuracy, mistake, miss, blunder) from how much it changed the chance of winning on Lichess's published scale; the rules are the app's own and are listed on the page under "How moves are labelled" (a brilliant move is a sound piece sacrifice, a great move the only one that works, a miss a chance the opponent had just handed over). It shows an evaluation bar, a graph of White's winning chances, both players' accuracy by [Lichess's formula](https://lichess.org/page/accuracy), the better move as an arrow with the engine's line, and a deeper look (three best lines, deepening) at any position. Reviews are kept on the device (the last 12). **Full engine** (optional, `chess/engine-full.js`): the full-size Stockfish 19 (99 MB) is not in this repository; a device that chooses it downloads it once from the engine's npm package through unpkg.com (one fixed version), checks it against the official release's SHA-256 and keeps it in the browser's cache storage. It is used for reviews and the deeper look; the Mistakes and Puzzles tabs keep the small one. There is also a depth of 24. Opening names come from [lichess-org/chess-openings](https://github.com/lichess-org/chess-openings) (CC0).

Boxes that aren't set up yet are hidden on the page, with their sub-tab; they appear once their secrets are added.
