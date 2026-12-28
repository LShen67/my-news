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
| `scripts/appliance_watch.py` | Once a day: the lowest in-stock price of exact appliance models at a list of shops (`appliance_watch.json`, private). Tells the phone at the alert price, after a 5% drop and on Sundays, and names the shops it couldn't check. Tests: `python -m unittest discover tests` and `node tests/page.test.cjs` (the page in a browser) |
| `scripts/archive_report.py` | Keeps 14 days for "Yesterday's news" and the Sunday recap |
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
- GitHub starts this repository's scheduled runs hours late and in clumps, so each hour has its own schedule line, a run that comes right after another is skipped, and the price and spending jobs also start a news build when the page is over 55 minutes old. This button fills the gaps that are left.

## Sync across devices

What you do in the app is saved in each device's browser: Learn and Career ticks, stories you've opened (greyed out, and no longer counted as NEW), stories you swiped away (and Undo), videos you've watched, and how many days you have seen something (see **New things first**). To keep all of it in step on your phone, iPad and Chromebook, tap **turn on sync** in the line at the top of the News screen (or in an Up next card, Learn or Career) on each device and paste a GitHub token. Everything then syncs on its own: when you tick, when you leave the app, when you open it or come back to it, with ↻, and once a minute while it is open (the latest change wins).

The line at the top always says how it is going: `synced 10:42`, `not synced (offline?), will try again`, or `sync has stopped on this device` with a link to put in a new token. On an iPad or iPhone, Safari and the app on the Home Screen keep their own data, so turn sync on in the one you use.

- **Make the token once** on GitHub: Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token. Give it no repository access and one account permission: **Gists: Read and write** ([GitHub docs](https://docs.github.com/en/rest/authentication/permissions-required-for-fine-grained-personal-access-tokens)). Paste the same token on each device.
- **Where progress is kept:** a private (secret) gist on your account, `my-news-learned.json`, made by the first device; the others find it. It holds only links and times: lessons ticked or unticked, stories opened (last 14 days) or hidden (last 30 days), videos watched (last 30 days), and the days on which things were seen (120 days), under short codes instead of names, so no address or title is in it.
- **The token stays in the browser** of each device (`localStorage`); it is never in this repository or the website. **Turn off** in the Up next card removes it from that device and keeps your ticks. If the token expires, the line at the top says so and takes a new one.
- Not on the Kindle; the **progress link** still works everywhere as a manual alternative.

## New things first

A story, home, show or event stays in sight until you have had it on the screen on **4 different days**; from the next day it is folded under "Show N seen before". Boxes whose figures rarely change (UK economy, home values, crime, best savings, energy and pension deals, running bests) fold as a whole in the same way. What changes, such as a new price or a new month, is in sight again for 4 days. Live figures (prices, sleep, trains, weather), alerts, dates and lessons never fold. With sync on, your devices share the count: a day counts once, on whichever device you saw it (`foldSeen` in `index.html`).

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

## Li Chess

The chess app moved to its own repository and address: <https://github.com/LShen67/li-chess>, <https://lshen67.github.io/li-chess/>. `chess/` here only sends old links on.

## The morning brief

`scripts/brief.py` puts at most five lines at the top of the News screen: what is different from yesterday (rates, prices, new figures, the portfolio's last move in %, homes nearby, last night's sleep). No AI: each build notes a few facts and compares them with the last ones of an earlier day. It is part of the private half of the report, so it shows on unlocked devices only.
