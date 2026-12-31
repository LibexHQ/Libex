<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="app/static/logo-dark.png">
  <img src="app/static/logo.png" alt="Libex" width="400">
</picture>

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Tests](https://github.com/LibexHQ/Libex/actions/workflows/tests.yml/badge.svg)](https://github.com/LibexHQ/Libex/actions/workflows/tests.yml)
[![GHCR](https://img.shields.io/badge/ghcr.io-libexhq%2Flibex-blue)](https://github.com/LibexHQ/Libex/pkgs/container/libex)
[![Docker Hub](https://img.shields.io/badge/docker%20hub-sunbrolynk%2Flibex-blue)](https://hub.docker.com/r/sunbrolynk/libex)
[![Status](https://img.shields.io/endpoint?url=https%3A%2F%2Fstatus.libexdb.com%2Fapi%2Fbadge%3Fid%3Dapi%26label%3Dapi%26up%3Donline%26down%3Ddown)](https://status.libexdb.com)

[![Books](https://libexdb.com/db/stats/badge/books.svg)](https://libexdb.com/db/stats)
[![Books with Chapters](https://libexdb.com/db/stats/badge/booksWithChapters.svg)](https://libexdb.com/db/stats)
[![Authors](https://libexdb.com/db/stats/badge/authors.svg)](https://libexdb.com/db/stats)
[![Narrators](https://libexdb.com/db/stats/badge/narrators.svg)](https://libexdb.com/db/stats)
[![Series](https://libexdb.com/db/stats/badge/series.svg)](https://libexdb.com/db/stats)

Open, unrestricted Audible metadata API for the audiobook automation community.

</div>

> [!NOTE]
> **Running your own instance?** Install, configuration, background jobs and upgrading are in the [self-hosting docs](https://docs.libexdb.com/).

---

## Public Instance

[libexdb.com](https://libexdb.com) is free for anyone to use, with no API key and no rate limits beyond what Audible enforces. If a project of yours depends on Libex, I recommend running your own instance for reliability and control; the [self-hosting docs](https://docs.libexdb.com/) cover it.

### How libexdb.com is configured

| Setting | On libexdb.com |
|---|---|
| Access | No API key, no rate limits beyond what Audible enforces |
| Cache | A stored copy is served by default (`cache=true`) and can be up to 24 hours old. Pass `cache=false` (where a route takes it) for a live Audible fetch |
| Search | `/search` and `/{region}/search` also return matching stored books Audible still lists but no longer sells, which its own search leaves out; see [Books Audible No Longer Sells](#books-audible-no-longer-sells) |
| Request logging | [Axiom](https://axiom.co), kept for 30 days. See [Logging & Privacy](#logging--privacy) |
| In front of it | Cloudflare |

---

## Delisted Books

Audible sometimes removes a book from sale. Once it's gone, Audible's own API stops returning it, so most tools lose it for good. Libex keeps the ones it can.

A delisted book is served from the `/db` endpoints, for example `/db/book/<ASIN>?region=us` or a `/db/book` search. The live `/book` endpoint still returns `404` for it, because Audible no longer has it. Books Audible still lists but no longer sells are a different case; see [Books Audible No Longer Sells](#books-audible-no-longer-sells).

To list every book I've entered this way, call `GET /db/delisted`. It's paginated like the other `/db` lists, takes an optional `region`, and puts the newest entry first. A book stays on the list after Audible lists it again.

Records I add this way carry `"manualEntry": true`. It stays true even if Audible lists the book again, though from then on Audible's data takes over as normal. `/book` shows the flag when it answers from my stored copy, on a cache hit or during an Audible outage. A fresh answer straight from Audible reads `false`.

If a book Audible has delisted is missing from `/db`, [open a Missing book issue](https://github.com/LibexHQ/Libex/issues/new?template=missing-book.yml). I check every report before adding anything: that the book isn't already in `/db`, that Audible really has delisted it, and that the ASIN is a real Audible one. Books that were never sold on Audible aren't accepted.

---

## Books Audible No Longer Sells

A different case from a delisted book: Audible still lists the book and still returns it, but marks it as not for sale. Libex stores these like any other book.

The live `/book` endpoint returns it as normal, with `productState` set to what Audible says (for these, `NOT_AVAILABLE_FOR_PURCHASE`). `isAvailable` isn't a reliable way to spot one, so read `productState`. It's Audible's own string, so compare it as plain text. If Audible starts selling the book again, the next time Libex fetches it the stored state follows.

Audible's search leaves these books out. On libexdb.com, `/search` and `/{region}/search` add them back when the title, keywords, author or narrator match, with `productState` on each, and the Audiobookshelf search can return up to 9 matches instead of 5. On your own instance this is a setting that is off by default; see [Configuration](https://docs.libexdb.com/configuration/).

There's no list of them like `/db/delisted`, and `/db` can't filter on `productState`.

---

## Regions

Libex serves all eleven Audible marketplaces. The counts are the public instance's stored library, read live from `GET /db/stats?region=xx`, and each badge links to the call it comes from. There's no Narrators column because the narrators table has no region column, so a scoped call returns the same figure as the global Narrators badge above. Coverage grows with regional traffic: every `?region=xx` request that fetches from Audible stores what it gets.

| Code | Region | Books | Authors | Series | Books w/ Chapters |
|---|---|---|---|---|---|
| `us` | United States | [![](https://libexdb.com/db/stats/badge/books.svg?region=us&label=false)](https://libexdb.com/db/stats?region=us) | [![](https://libexdb.com/db/stats/badge/authors.svg?region=us&label=false)](https://libexdb.com/db/stats?region=us) | [![](https://libexdb.com/db/stats/badge/series.svg?region=us&label=false)](https://libexdb.com/db/stats?region=us) | [![](https://libexdb.com/db/stats/badge/booksWithChapters.svg?region=us&label=false)](https://libexdb.com/db/stats?region=us) |
| `uk` | United Kingdom | [![](https://libexdb.com/db/stats/badge/books.svg?region=uk&label=false)](https://libexdb.com/db/stats?region=uk) | [![](https://libexdb.com/db/stats/badge/authors.svg?region=uk&label=false)](https://libexdb.com/db/stats?region=uk) | [![](https://libexdb.com/db/stats/badge/series.svg?region=uk&label=false)](https://libexdb.com/db/stats?region=uk) | [![](https://libexdb.com/db/stats/badge/booksWithChapters.svg?region=uk&label=false)](https://libexdb.com/db/stats?region=uk) |
| `ca` | Canada | [![](https://libexdb.com/db/stats/badge/books.svg?region=ca&label=false)](https://libexdb.com/db/stats?region=ca) | [![](https://libexdb.com/db/stats/badge/authors.svg?region=ca&label=false)](https://libexdb.com/db/stats?region=ca) | [![](https://libexdb.com/db/stats/badge/series.svg?region=ca&label=false)](https://libexdb.com/db/stats?region=ca) | [![](https://libexdb.com/db/stats/badge/booksWithChapters.svg?region=ca&label=false)](https://libexdb.com/db/stats?region=ca) |
| `au` | Australia | [![](https://libexdb.com/db/stats/badge/books.svg?region=au&label=false)](https://libexdb.com/db/stats?region=au) | [![](https://libexdb.com/db/stats/badge/authors.svg?region=au&label=false)](https://libexdb.com/db/stats?region=au) | [![](https://libexdb.com/db/stats/badge/series.svg?region=au&label=false)](https://libexdb.com/db/stats?region=au) | [![](https://libexdb.com/db/stats/badge/booksWithChapters.svg?region=au&label=false)](https://libexdb.com/db/stats?region=au) |
| `de` | Germany | [![](https://libexdb.com/db/stats/badge/books.svg?region=de&label=false)](https://libexdb.com/db/stats?region=de) | [![](https://libexdb.com/db/stats/badge/authors.svg?region=de&label=false)](https://libexdb.com/db/stats?region=de) | [![](https://libexdb.com/db/stats/badge/series.svg?region=de&label=false)](https://libexdb.com/db/stats?region=de) | [![](https://libexdb.com/db/stats/badge/booksWithChapters.svg?region=de&label=false)](https://libexdb.com/db/stats?region=de) |
| `fr` | France | [![](https://libexdb.com/db/stats/badge/books.svg?region=fr&label=false)](https://libexdb.com/db/stats?region=fr) | [![](https://libexdb.com/db/stats/badge/authors.svg?region=fr&label=false)](https://libexdb.com/db/stats?region=fr) | [![](https://libexdb.com/db/stats/badge/series.svg?region=fr&label=false)](https://libexdb.com/db/stats?region=fr) | [![](https://libexdb.com/db/stats/badge/booksWithChapters.svg?region=fr&label=false)](https://libexdb.com/db/stats?region=fr) |
| `it` | Italy | — | — | — | — |
| `es` | Spain | [![](https://libexdb.com/db/stats/badge/books.svg?region=es&label=false)](https://libexdb.com/db/stats?region=es) | [![](https://libexdb.com/db/stats/badge/authors.svg?region=es&label=false)](https://libexdb.com/db/stats?region=es) | [![](https://libexdb.com/db/stats/badge/series.svg?region=es&label=false)](https://libexdb.com/db/stats?region=es) | [![](https://libexdb.com/db/stats/badge/booksWithChapters.svg?region=es&label=false)](https://libexdb.com/db/stats?region=es) |
| `jp` | Japan | [![](https://libexdb.com/db/stats/badge/books.svg?region=jp&label=false)](https://libexdb.com/db/stats?region=jp) | [![](https://libexdb.com/db/stats/badge/authors.svg?region=jp&label=false)](https://libexdb.com/db/stats?region=jp) | [![](https://libexdb.com/db/stats/badge/series.svg?region=jp&label=false)](https://libexdb.com/db/stats?region=jp) | [![](https://libexdb.com/db/stats/badge/booksWithChapters.svg?region=jp&label=false)](https://libexdb.com/db/stats?region=jp) |
| `in` | India | — | — | — | — |
| `br` | Brazil | — | — | — | — |

`it`, `in` and `br` work like every other market but have seen almost no traffic, so there's next to nothing stored for them. A dash means there's too little stored to be worth a badge, not that Libex can't serve the region.

---

## Why Libex?

Tools like Readarr, Audiobookshelf and custom managers depend on metadata services. When one of those disappears or restricts usage, everything built on it breaks. Libex is meant to be a permanent, community-owned alternative:

- **MIT licensed**: fork it, build on it, use it however you want
- **No usage restrictions**: it works with any software
- **AudiMeta-derived shapes**: response objects follow AudiMeta's field names and structure, and Libex only ever adds to them
- **Audible-first**: Audible is the source of truth, and the local database is a fallback and a cache
- **Persistent local library**: requested books, authors and series are stored and can be queried
- **All regions**: every Audible market, in any language
- **Self-hostable**: run your own with Docker Compose, see the [self-hosting docs](https://docs.libexdb.com/)

---

## Run It Locally

`libex-core` gives you the same Audible lookups as a Python package and a command-line tool, with no server involved. It covers books, chapters, series, authors, narrators, search and new releases in all eleven regions, with an optional local database.

```bash
pip install libex-core
libex-core book get ASIN --region us
```

Requests leave from your own machine, so it asks you to choose a proxy or direct connection before it sends anything. Setup, commands, exit codes and the local store are covered on the [PyPI page](https://pypi.org/project/libex-core/), which is written in [PYPI.md](PYPI.md).

---

## Logging & Privacy

**Libex does not record who calls it.** No IP address is logged, whether in full, truncated or hashed, and nothing about your connection is recorded. The one request header logged is the user agent, which normally names client software (see below). Search text is stripped from the log
lines Libex writes about a request, with one exception noted below. See
[PRIVACY.md](PRIVACY.md) for the full policy.

The public instance uses [Axiom](https://axiom.co) for structured request logging, so I can see broken endpoints and failing deploys.

**What is logged:**
- Request method, path, and status code
- Response time
- Query parameters, allowlisted by name and value. Structural params (`region`, `limit`, `page`, `sort`, filters) keep their values. Anything a caller typed (`name`, `keywords`, `title`, `author`) keeps its name but its value becomes `REDACTED`. A name Libex doesn't recognise is dropped, and only a count of them (`_unrecognised=N`) is kept. A structural value that looks unsafe (too long, or containing `;`, `=` or control characters) also becomes `REDACTED`
- User agent, logged as sent. It normally names client *software*, not a person, and with no address logged beside it there's nothing to tie it back to an individual
- The process id of the worker that handled the request. It belongs to the server, is the same for every request that worker serves, and has nothing to do with who sent them
- A request id, a random value generated for each request and echoed back in the `X-Request-Id` response header so you can quote it in a bug report. It's never taken from a header you send and is never reused
- Whether the response was complete and, if not, why, plus where its data came from (Audible, cache, DB, or a mix). These are the `X-Libex-Complete`, `X-Libex-Incomplete-Reason` and `X-Libex-Source` values described under Response headers in [API Behavior](#api-behavior). They describe what Libex sent back, not who asked for it
- Errors and exceptions. An unhandled error logs its message so a broken deploy
  can be diagnosed; if a message was built from something you sent, that text
  appears in that one line

**What is NOT logged:**
- Your IP address, in any form
- Anything you typed into a search, apart from the error case above
- Cookies, trackers or fingerprinting of any kind. Libex sets none

**Why I log:** To see which endpoints are failing and how fast they respond. Without that, a bad release breaks things silently. None of it requires knowing who you are.

**Who can see the logs:** I'm the only one with query access to the Axiom dataset, but Axiom holds it too, so a third party has access to it as well as me. On the public instance, logs are kept for 30 days and then deleted automatically by Axiom. That's a setting on the dataset, not something Libex does itself. The public instance also sits behind Cloudflare, which sees every request in order to terminate TLS, including your real IP. That's outside Libex's control. Axiom and Cloudflare receive this data only to provide those services, and they aren't the only recipients. [Who receives data](PRIVACY.md#who-receives-data) in the privacy notice lists all of them, including Audible and the VPN provider, and what each can see.

**The API docs are served locally.** The interactive docs at `/docs` and `/redoc` are rendered from assets Libex ships, not from a CDN, so opening them contacts nothing but Libex.

**If you self-host:** logging is optional, and nothing leaves your server unless you set `AXIOM_TOKEN`. See [Logging](https://docs.libexdb.com/logging/).

---

## API Behavior

**Response headers:** Every response carries `X-Request-Id`, a fresh id for quoting a specific request in a bug report. The book, series and author endpoints also carry `X-Libex-Complete` (whether the body holds everything you asked for) and, when it doesn't, `X-Libex-Incomplete-Reason`. Most of them also carry `X-Libex-Source` (where the data came from: Audible, cache, DB, or a mix). All four are exposed through CORS so browser JavaScript can read them. The full contract is in `/docs`.

**Compression:** A response of 1000 bytes or more is gzip-compressed when you send `Accept-Encoding: gzip`; smaller responses are always sent uncompressed. Either way, a response at or above that size carries `Vary: Accept-Encoding`, so if you run a cache or CDN in front of Libex, the compressed and uncompressed bodies are cached separately.

**Caching:** The book, series and author endpoints, plus `/quick-search`, serve Libex's stored copy by default (`cache=true`), which can be up to 24 hours old on libexdb.com. Pass `cache=false` to any route that takes it for a live Audible fetch; `/docs` shows which do. On `/quick-search` it only affects the book details, since suggestions always come live.

**HTML content:** `description` and `summary` on book responses, and `description` on series and author responses, are plain text with the line breaks kept and the HTML removed. Book responses also carry `descriptionHtml` (the short description) and `summaryHtml` (the long publisher description), and series responses carry `descriptionHtml`, each exactly as Audible sent it, unvalidated and unsanitized, so encode or sanitize it before you render it. They are `null` until that record is next fetched from Audible. Authors have no HTML field, because Audible sends plain-text bios.

**Series profile:** series responses also carry `authors`, `narrators`, `genres`, `rating`, `numRatings` and `numReviews`, taken from the series' own Audible record. They are `null` until that record has been fetched and `[]` when Audible listed none, so `null` means "not known yet" rather than "none". Series authors and narrators come as names only, with `asin` always `null`. Audible often sends `0` for the rating counts on series, and I return it as sent.

**Image URLs:** Cover image URLs are returned with Audible size suffixes stripped, giving you the base high-resolution image URL.

**ASIN validation:** All ASIN parameters are validated against Audible's 10-character alphanumeric format. Invalid ASINs return a 404.

**Region validation:** All region parameters are validated against supported Audible regions. Invalid regions return a 400 error, except on the two Audiobookshelf search routes (`/{region}/search` and `/{region}/quick-search/search`), which return 404, and the stats badges, which draw a grey "invalid region" badge.

**Error codes:** Libex's own error bodies are `{error, status_code, code}`. `status_code` still says how the request failed; `code` says whose gap it is, so you can branch on it instead of parsing `error`:

- `not_in_libex` — Libex's stored copy has no record. This is what the `/db` routes and `/book/sku` return when they find nothing.
- `not_on_audible` — Audible has no record.
- `withheld` — Audible answered, but Libex deliberately doesn't return it (a placeholder record, for example).
- `upstream_unavailable` — Audible couldn't answer right now and Libex has no stored copy to fall back on, or, on the routes that answer from the local database alone, the database couldn't be read. Retry later.
- `invalid_request` — the request itself is malformed.

An Audible outage is always a `503`, never a `404`, and so is a database failure on a route that only reads the local database (the `/db` routes other than stats, and `/book/sku`); a record that isn't there is still a `404`. That response carries `Retry-After: 30` and `Cache-Control: no-store`, and its body adds `retryAfter` (seconds, matching the header): `{error, status_code: 503, code: "upstream_unavailable", retryAfter: 30}`. `retryAfter` appears on no other error.

FastAPI's own request-validation errors (`422`) and unknown-route responses keep their `{detail}` body, and an unhandled server error (`500`) is still just `{error, status_code}`.

**Local database:** Audible responses are saved to a relational database in the background (best effort; under heavy load a write can be skipped). The DB query endpoints read from it, and so does the fallback when Audible is unavailable.

**Virtual Voice Audiobooks:** Book responses include `isVvab`, a boolean for whether the book is a Virtual Voice Audiobook (AI-narrated rather than human-narrated).

**Audible plans:** Book responses include `plans`, a list of Audible plan names such as `"US Minerva"` or `"AccessViaMusic"`, so a client can tell which subscriptions cover the book.

**Goodreads rating and audio sample:** Book responses include `goodreadsRatings`, `sampleUrl` and `isPreviewEnabled`, independent of each other. `goodreadsRatings` is the object Audible attaches, with its keys as sent: `count` and `rating` are Audible's display strings (for example `"395,108 ratings"` and `"4.0 on"`) and `rating_num` is the number. Audible only sends it in the US marketplace, so it is `null` for every other region. `sampleUrl` is the audio sample Audible links, and `isPreviewEnabled` is whether it has preview on; Audible sometimes sends a sample with preview off, and I serve both as sent. All three are `null` until that book is next fetched from Audible. If Audible sends a value of the wrong type, or an empty Goodreads object, I serve `null` and keep what it sent in `audibleExtras`.

**Everything else Audible sends:** Book responses include `audibleExtras`: every top-level field in Audible's response that no other field on the book already covers. A field Audible adds later shows up here instead of being dropped. It's `null` when nothing has been captured for that book yet, `{}` when Audible had nothing extra to add, and a populated object otherwise. Treat its contents as untrusted upstream data. The stored record unions the keys from every fetch it has seen, so a key Audible stops sending is still kept, and you read that accumulated version through the `/db/*` endpoints. A live `cache=false` fetch carries only that fetch's blob. A cache hit usually carries the accumulated version, since the cache holds the stored record after each write. `extrasWithheld` is `null` unless something was left out (for example a podcast's per-episode entries, or a blob too large to keep), in which case it records what and why.

**Narrator profiles:** Narrator responses from `/db/narrator` include profile data from [NarratorList.com](https://narratorlist.com) and [AussieNarrator.com](https://aussienarrator.com) where available. When it's present, the response includes `source`, `sourceUrl` (link to the narrator's full profile), `sourceUpdatedAt`, and an `attribution` string (e.g. `"Profile data provided by NarratorList.com, retrieved May 2026"`). Consumers displaying narrator data should include this attribution where practical.

---

## Audiobookshelf Configuration

Audiobookshelf's custom metadata provider calls `/{region}/search`, not `/search`, so set your base URL to include the region:

```
https://libexdb.com/us
```

For your own instance, use your own address instead, for example `http://YOUR-IP:3333/us`.

ABS then calls `/us/search?title=...&author=...`, which returns the `{"matches": [...]}` format it expects. The flat `/search` endpoint returns a different format that ABS can't parse.

---

## API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/book/{asin}` | Get book by ASIN |
| GET | `/book` | Get multiple books by ASIN (comma-separated, max 1000) |
| GET | `/book/{asin}/chapters` | Get chapter information |
| GET | `/book/sku/{sku}` | Get all region variants of a book by SKU group |
| GET | `/author/{asin}` | Get author profile |
| GET | `/author/{asin}/books` | Get all books by author ASIN (legacy) |
| GET | `/author/books/{asin}` | Get all books by author ASIN |
| GET | `/author/books` | Get books by author name |
| GET | `/author` | Search authors by name |
| GET | `/series/{asin}` | Get series metadata |
| GET | `/series/{asin}/books` | Get all books in a series (legacy) |
| GET | `/series/books/{asin}` | Get all books in a series |
| GET | `/series` | Search series by name |
| GET | `/narrator/books` | Get books by narrator name |
| GET | `/search` | Search Audible catalog |
| GET | `/quick-search` | Quick search via suggestions |
| GET | `/new-releases` | Recently released books, scanned live from Audible, newest first. Scope to one `category` (from `/categories`); without it, returns a live sample |
| GET | `/coming-soon` | Upcoming books, scanned live from Audible, soonest first. Scope to one `category` (from `/categories`); without it, returns a live sample |
| GET | `/categories` | The ids for the `category` param: Audible's genre categories for a region as a nested tree (up to five levels deep), or a flat list with `?flat=true`; limit the levels with `?depth=N` (`depth=1` for just the top-level parents) |
| GET | `/{region}/search` | Regional search for Audiobookshelf compatibility |
| GET | `/{region}/quick-search/search` | Regional quick search for Audiobookshelf compatibility |
| GET | `/db/book` | Query the local indexed book library. Without `?region=`, each ASIN appears once, as its first-stored record, and filters are tested against that record; pass a region to list that marketplace's records |
| GET | `/db/book/{asin}` | Get a single book from local DB. Books are stored per region; `?region=xx` picks one, otherwise you get the record stored first |
| GET | `/db/book/{asin}/chapters` | Get chapter data from local DB (optional `?region=xx`, as above) |
| GET | `/db/book/sku/{sku}` | Get books by SKU group from local DB |
| GET | `/db/delisted` | List the books I entered by hand because Audible had delisted them, newest entry first. Each item is the full record `/db/book` returns, with `manualEntry` true. A book stays listed after Audible lists it again. `region` narrows the list (without it, every region's records are listed, each its own item), `sort` and `order` override the order, and `limit` (1 to 100, default 20) and `page` paginate. An empty list is `200` with `[]`, not a `404` |
| GET | `/db/plans` | Get all distinct Audible plan names from local DB |
| GET | `/db/plans/{plan_name}` | Get all books under a specific plan from local DB (`region` as for `/db/book`) |
| GET | `/db/genres` | Get all distinct genre/tag names from local DB |
| GET | `/db/vvab` | Get all virtual voice audiobooks (AI-narrated) from local DB (`region` as for `/db/book`) |
| GET | `/db/new-releases` | Get recently released books from local DB, newest first (`region` as for `/db/book`) |
| GET | `/db/coming-soon` | Get upcoming books from local DB, soonest first (`region` as for `/db/book`) |
| GET | `/db/stats` | Get counts of books, authors, narrators, series, and books with chapters in local DB. Pass `region` to scope books, authors, series and booksWithChapters to one region. Narrators has no region column, so it stays global. `books` counts stored records, one per ASIN and region, while `distinctBookAsins` counts the ASINs among them. A scoped response also carries `seriesRegionUnknown`, kept for compatibility and always `0` |
| GET | `/db/stats/badge/{metric}.svg` | The same counts drawn as an SVG badge, for embedding in a page. `metric` is one of `books`, `booksWithChapters`, `authors`, `narrators`, `series`; `region` scopes it the same way, and `label=false` draws the bare number with no label |
| GET | `/db/author/{asin}` | Get author from local DB |
| GET | `/db/author/{asin}/books` | Get author's books from local DB |
| GET | `/db/narrator` | Search narrators by name from local DB |
| GET | `/db/narrator/books` | Get books by narrator name from local DB (`region` as for `/db/book`) |
| GET | `/db/series/{asin}` | Get series from local DB (optional `?region=xx`, as above) |
| GET | `/db/series/{asin}/books` | Get series books from local DB (`region` as for `/db/book`) |
| GET | `/db/search/books` | Ranked search of stored books, best match first, as full `/db/book` records. Give at least one of `title`, `author`, `narrator`, `series` (2 to 200 characters each; with several, a book must match all, and the title counts for more). Ignores case and accents and tolerates typos. Also `region`, `language` (`422` on a NUL character or over 200 characters) and `limit` (1 to 50, default 10). Without `region` you get one record per book, the first stored, and only that record is searched. Authors stored without an ASIN count towards an `author` match only, not `narrator`. No match is a `404` |
| GET | `/db/search/authors` | Ranked search of stored authors by `name` (2 to 200 characters), as full `/db/author/{asin}` records. `match=exact` (default `fuzzy`) needs the whole name equal, ignoring case and accents. Also `region` and `limit` as above; without `region` an author is returned once, from the first region stored. Authors stored without an ASIN are not listed |
| GET | `/db/search/series` | Ranked search of stored series by `name`, same parameters as `/db/search/authors`. Results are `/db/series/{asin}` records plus `bookCount`, the stored books linked to the series |
| GET | `/health` | Health check |

The full interactive documentation is at `/docs` on any running instance.

---

## DB Query Endpoints

`GET /db/book` queries the books Libex has fetched and stored, without calling Audible.

No single parameter is required, but you need at least one filter or a `sort`. Supports pagination via `limit` (default 20, max 100) and `page` (default 1).

The other book-list DB endpoints take the same filters: `/db/vvab`, `/db/plans/{plan_name}`, `/db/author/{asin}/books`, `/db/series/{asin}/books` and `/db/narrator/books`. The exception is whichever field is already the endpoint's scope, so `/db/vvab` doesn't take `is_vvab`.

| Parameter | Type | Match |
|-----------|------|-------|
| `title` | string | ILIKE |
| `subtitle` | string | ILIKE |
| `author_name` | string | ILIKE (join) |
| `series_name` | string | ILIKE (join) |
| `description` | string | ILIKE |
| `summary` | string | ILIKE |
| `publisher` | string | ILIKE |
| `copyright` | string | ILIKE |
| `isbn` | string | ILIKE |
| `region` | string | exact, any case; an unknown region is a `400`. Omitted: each ASIN appears once, as its first-stored record, and filters are tested against that record |
| `language` | string | exact |
| `book_format` | string | exact |
| `content_type` | string | exact |
| `content_delivery_type` | string | exact |
| `rating_better_than` | float | >= |
| `rating_worse_than` | float | <= |
| `longer_than` | int | >= (minutes) |
| `shorter_than` | int | <= (minutes) |
| `explicit` | bool | exact |
| `whisper_sync` | bool | exact |
| `has_pdf` | bool | exact |
| `is_listenable` | bool | exact |
| `is_buyable` | bool | exact |
| `is_vvab` | bool | exact |
| `plan_name` | string | JSONB contains |
| `genre` | string | ILIKE against genre/tag names (e.g. `fantasy` matches "Science Fiction & Fantasy") |
| `category` | string | Exact match on a category id from `/categories` (e.g. `18580628011`), or a comma-separated list to match any of several (e.g. `18580628011,18573212011`). Use `genre` for broad name matching |

Use `/db/genres` to discover the genre/tag names for `genre` (optionally with `?search=`), or `/categories` to discover the category ids for `category`.

`manualEntry` marks a record I entered by hand because Audible had delisted the book. See [Delisted Books](#delisted-books) for how it behaves.

### Sorting

The DB list endpoints and the live book-list endpoints (`/author/{asin}/books`, `/series/{asin}/books`, `/author/books`, bulk `/book`) accept `sort` and `order` (`asc`/`desc`). Sortable fields: `title`, `releaseDate`, `rating`, `lengthMinutes`, `language`, `publisher`, `updatedAt`. Series book endpoints default to series position order unless a sort field is given. The live endpoints sort the returned set; sorting isn't offered on relevance-ranked search.

Those same live book-list endpoints also accept a subset of the filters — rating range, length range, `language`, `book_format`, the booleans, `plan_name`, and `genre` — applied to the returned set. The heavier free-text filters stay on `/db/book`, which has the indexes for them.

### Release windows (new releases & coming soon)

There are two pairs of endpoints for browsing by release date: a local DB pair and a live Audible pair. All four take a `days` window (one of 30, 60, 90, 120, 240, 365; default 30) and the full live filter set, plus `sort`/`order`. The live pair also takes an optional `category` (see below).

**Local DB** (instant, no Audible call):
- `GET /db/new-releases` — books released in the last `days`, newest first. Already-released only.
- `GET /db/coming-soon` — books releasing in the next `days`, soonest first. Future releases only; Audible's "no date yet" placeholder is excluded.

**Live** (scanned fresh from Audible):
- `GET /new-releases` — same look-back, newest first.
- `GET /coming-soon` — same look-ahead, soonest first.

Audible exposes no direct new-releases or coming-soon feed, and any single catalog query is capped at a few hundred results, so the live pair reconstructs each list by scanning the catalog. To keep them fast, the live endpoints scan one category at a time. Pass a `category` id (from `GET /categories`) to get the full window for that category. Without one, the scan walks Audible's uncategorised catalog, which is capped, so a bare call returns a live sample rather than the whole catalog. The results are date-based and can't change until the date rolls over, so they're cached until the next UTC midnight and refresh on the first request of the new day.

For the complete list across all categories, use the DB endpoints (`/db/new-releases`, `/db/coming-soon`), which list what Libex has stored, or aggregate per-category `/new-releases` calls yourself. Use the live endpoints for the freshest data on a specific category straight from Audible, including brand-new pre-orders that may not be stored yet.

`GET /categories` returns the category ids (and names) you can pass as `category`. They come as a nested tree that mirrors Audible's full taxonomy, up to five levels deep and ragged: some branches stop early and some go the full depth, and each node carries its own children. It's served from Libex's stored copy, refreshed from Audible once that copy is more than a day old, and the refresh is reconciled into the store. New categories are added and ones Audible has moved or dropped are pruned, so a reshuffle on their end doesn't leave stale entries behind. Pass `?flat=true` for a flat list instead of the tree. Each node then carries its `ancestors` (the {id, name} chain from the top-level root down to its parent, in order), so its depth and lineage are still recoverable. Pass `?depth=N` to limit how many levels come back: `depth=1` returns just the top-level parents, `depth=2` the top two levels, and so on. It works with both the nested and flat forms. This is Audible's *category* taxonomy, which is different from `/db/genres` (the genre/tag *names* attached to stored books).

### Narrator filters

`GET /db/narrator` searches narrators by name and also filters on `gender`, `language` (matches a language the narrator works in), `audiobooks_produced` (one of the count buckets), `source`, and `cultural_heritage`.

---

## Migrating from AudiMeta

Libex is not a drop-in replacement for AudiMeta. Its response objects started from AudiMeta's shapes and field names, but Libex has grown past them, so some endpoints, parameters and fields differ. To migrate:

1. Use [libexdb.com](https://libexdb.com), or [run your own instance](https://docs.libexdb.com/install/)
2. Update your base URL from your AudiMeta instance to your Libex instance
3. Check the differences below against the calls you depend on

Differences you may hit:

- Bulk `/book?asins=` returns `{books, notFound, placeholderRecords, notFetched}` with `200`. AudiMeta returned a bare array, and `404` when it was empty. `notFound` holds only ASINs Audible confirmed it doesn't have. `notFetched` is always present and holds ASINs lost to an Audible outage with no stored or cached copy; retry those. The four lists never share an ASIN.
- `/book?asin=` (singular query parameter) is not supported and returns `422`.
- `/podcast/{asin}` and `/ping` do not exist.
- Libex's own errors (invalid ASIN, invalid region, not found, upstream failure) return `{error, status_code, code}`; see [Error codes](#api-behavior) under API Behavior. A server error (`500`) returns `{error, status_code}` with no `code`. Request-validation errors (`422`) and unknown routes return FastAPI's `{detail}` instead. AudiMeta used `{message}` or `{errors: [...]}`.
- An invalid ASIN returns `404`, and an invalid region `400` (`404` on the Audiobookshelf search routes). AudiMeta returned `422` for both.
- An empty author or series list returns `404`. AudiMeta returned `[]` with `200`.
- Author books ignores `page` and `limit`.
- Some smaller differences in defaults and null handling.

Within Libex, fields and shapes are only ever added to, never removed or changed, so a client that works today keeps working.

---

## Contributing

Contributions are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for branch naming, commit conventions, and PR requirements.

---

## Disclaimer

Libex is a metadata tool that fetches publicly available information from Audible's API. It does not host, distribute, or provide access to copyrighted audio content. Users are responsible for making sure their use complies with applicable laws and Audible's terms of service.

---

## Acknowledgements

**Audible**: All metadata comes from Audible's public API. Libex is an independent project and isn't affiliated with, endorsed by or sponsored by Audible or Amazon.

**[NarratorList.com](https://narratorlist.com)** — Narrator profile data including biographies, images, languages, and accent ratings is sourced from NarratorList.com. NarratorList is a community-built database where audiobook narrators curate their own profiles. Maintained by Amy Soakes.

**[AussieNarrator.com](https://aussienarrator.com)** — Additional narrator profile data for Australian and New Zealand narrators. A sister site to NarratorList.com, also maintained by Amy Soakes.

**[Axiom](https://axiom.co)**: Structured logging for the public instance, which is how I monitor it.

**[AudiMeta](https://github.com/Vito0912/AudiMeta)**: The Audible metadata service that inspired Libex and showed the community needed this. Credit to Vito0912 for pioneering it.

**[FastAPI](https://fastapi.tiangolo.com)**: The Python web framework Libex runs on.

**[SQLAlchemy](https://www.sqlalchemy.org)**: The async database toolkit behind Libex's relational schema for books, authors, series, narrators and genres.

---

## License

MIT — see [LICENSE](LICENSE) for details.
