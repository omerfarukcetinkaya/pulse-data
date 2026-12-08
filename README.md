# pulse-data

Public, machine-generated event data for the **Pulse** iOS app: real events (concerts, theatre, cinema,
comedy, nightlife, festivals and more) collected daily from official APIs and organisers' published
schema.org data. Every event links back to its source.

- Data: `https://omerfarukcetinkaya.github.io/pulse-data/v1/manifest.json` and
  `v1/cities/<city>/<yyyy-mm>.json` (branch `gh-pages`, rewritten daily).
- Privacy policy: `https://omerfarukcetinkaya.github.io/pulse-data/privacy.html`
- Contact: support@foxenmark.com

The workflow in `.github/workflows/crawl.yml` is managed from the app's (private) code repository. It runs about
every 6 hours (two interleaved schedules; a guard job skips a run when a crawl started less than 5 h
ago), crawls the cities in 6 parallel shard jobs (`pulse run --all --shard I/6`, then `pulse pack`), and
a publish job merges the shards' artifacts into the previous data (`pulse merge`) before force-pushing
`gh-pages`. A failed shard's cities keep their previously published data.

Branch `llm-feed` holds events a home server extracted with a local LLM from organisers' pages that have no
structured data (`v1/<city>/<source>.json`, every event grounded in a verbatim quote of its page); the crawl
reads it and ignores files older than 72 h.
