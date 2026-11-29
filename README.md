# My News

A simple personal headline page: <https://lshen67.github.io/my-news/>

- `feeds.json`: the topics and the RSS feeds for each. Edit to add or remove topics.
- `scripts/update_news.py`: collects the newest headlines (5 per topic, de-duplicated) into `news.json`.
- `.github/workflows/news.yml`: runs every hour at :23.
- `index.html`: the page. Works on modern browsers (colours, columns, dark mode) and on old ones such as the Kindle browser (plain, one column).

Headlines and links come from the publishers' public RSS feeds (BBC News, The Guardian); each story links to the original article.
