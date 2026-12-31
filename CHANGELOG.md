# Changelog

All notable changes to Libex are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Libex's callers cannot be warned about a change, so the wire format is a hard
contract: new fields, params, and endpoints are additive, and existing
response shapes are never broken or removed. Expect MINOR bumps for new
capabilities and PATCH bumps for fixes — MAJOR bumps should be rare.

## [2.11.1]

A fix, so a PATCH. No migration, nothing removed or renamed, and no change to any response shape.

### Fixed
- **The stored fill now waits longer before giving up.** With `SEARCH_STORED_FILL_ENABLED=true`, most fills were timing out on production reads that took 334 to 472 ms against a 300 ms limit on each read and half a second in total, so the search came back without the stored books it was meant to add. Each read now gets 800 ms and the whole fill gets a second. A fill that still runs out of time is skipped and the search is answered as Audible alone answers it, as before. With the setting off, nothing changes.
- **A slow search can now take up to about half a second longer,** because the fill waits longer before it is given up. The time spent waiting on Audible is still not counted against the fill.

## [2.11.0]

A new capability, so a MINOR, and it ships switched off. One database migration, which adds one partial index to `books` and rewrites nothing. The index is built concurrently, so reads and writes carry on. Nothing is removed or renamed. With `SEARCH_STORED_FILL_ENABLED` left at its default, every search answers exactly as it did before, apart from the two fields the Audiobookshelf-format search gains below.

### Added
- **`/search` and `/{region}/search` can add the stored books Audible's search no longer returns.** Audible's search leaves out books it still lists but no longer sells. I keep many of them, and until now only the `/db` routes could find them. With `SEARCH_STORED_FILL_ENABLED=true`, a search by title, keywords, author or narrator also returns the matching stored books that are not for sale, set among Audible's own results. It is an environment setting only: no request can turn it on, and it is off by default. The narrator and quick searches are not touched.
- **When it applies.** The search has to be ranked by relevance and name no publisher. It needs one text, the title or the keywords but not both, or only an author or a narrator. A stored book is only added when it is stored for the region searched, and an author or narrator search has to match the name exactly, as does a person given beside a text. A text under 2 or over 200 characters gets nothing added, and neither does a title or keywords search so broad that it matches 500 or more stored books. Matching is by similarity, so a small typo can still find a book and a bigger misspelling will not. A search that does not qualify, or whose stored read fails, is answered as it was.
- **Where the added books go.** Audible keeps its rows and the first slot: while Audible has any result, the first one is still Audible's. A match that names the book goes in from the second row, a weaker match, and a book by the author or narrator searched for, from the third, and the loosest kind, a title that only contains the query's words, never lands in the first ten rows unless Audible's rows run out before that. A book Audible also returned on the page stays where Audible put it, and no ASIN appears twice. Because the added books take places in the list, Audible's later rows move down a place for each, so on a page near the end some of Audible's rows can move past page 9. A larger `limit` reaches them.
- **Stored books can be told apart by `productState`.** An added book carries Audible's `productState` as stored, `NOT_AVAILABLE_FOR_PURCHASE`, and on `/search` its own `updatedAt`, which a book straight from Audible does not have. Read `productState`, not `isAvailable`: on a stored book `isAvailable` is just what I have stored, and it is true unless something has said otherwise, so it is not a reliable marker.
- **A search Audible answers with nothing can now return 200.** If Audible finds nothing and the stored books match, the answer is those books, where it was a 404 `not_on_audible` before. With the fill off, or nothing stored matching, it is still a 404.
- **The Audiobookshelf-format search gains `isAvailable` and `productState`,** on every match, whether or not the fill is on. They mean the same as on a book from `/search`. With the fill on, `/{region}/search` can return up to nine matches instead of five: Audible's five with the stored books set among them. It is still a single page.
- **Results hold steady.** For the same answer from Audible and the same stored books, the same search gives the same books in the same order, and every page of it follows the same rules.
- **The fill never makes a search worse than it was.** I give it half a second of store time in total, and a worker runs four fills at a time. A search that finds the store slow, failing, or all four places taken is answered without the fill, as it was before, and I log the skip. Audible failing is still a 503 and is never answered from the store. If the fill is skipped on one page of a walk through the pages, the rows around that page are placed as Audible alone places them, so a row can repeat or be missed at that boundary.
- **Added books are served as I store them.** They are not fetched from Audible, not written back and not cached, and only the books Audible returned are saved, as before.
- **The migration adds `ix_books_unsold_fold_title_gin`,** a trigram index over the folded title and subtitle, after Unicode NFKC normalization, of the books whose `product_state` is `NOT_AVAILABLE_FOR_PURCHASE`, about 4% of the rows. It is not built on a server whose encoding is not UTF8, and the fill skips itself there. After a PostgreSQL major-version upgrade, run `REINDEX` on it with the other `fold` indexes.

### Fixed
- **A Chinese, Japanese or Korean search now finds a title or name stored in a different width or form.** These searches compared the typed text with the stored text exactly as written, so a title stored with full-width letters or an ideographic space was missed when a caller typed the ordinary spelling. The comparison now also runs after NFKC normalization, and it can only add matches: everything it returned before is still returned. It is one comparison shared by several routes, so it reaches `/db/search/books`, including its `title`, `author`, `narrator` and `series` fields, `/db/search/authors` and `/db/search/series`. It applies to a search whose text contains CJK characters. A book matched only after normalization is scored by the length of the normalized text, so its rank can differ slightly from an exact match of the same length.
- **How far that is narrowed by an index depends on the query.** A search with a run of three or more CJK characters, or with a space that can be written as an ideographic one, is also checked after normalization. Another CJK query, such as a stored half-width or decomposed spelling of a run, finds only what the exact comparison finds, as before. I have not made the normalized comparison complete for those.
- **A server whose encoding is not UTF8 keeps the old behaviour.** Postgres refuses to normalize there, so a CJK search first asks the server for its encoding, one extra round trip on a CJK query only, and uses the exact comparison alone when it is not UTF8.

## [2.10.0]

New response fields, so a MINOR. One database migration, which adds three nullable columns to `books` and one small partial index, and rewrites nothing. The index is built concurrently, so reads and writes carry on. Nothing is removed or renamed.

### Added
- **Books now carry `goodreadsRatings`, `sampleUrl` and `isPreviewEnabled`.** Every route that returns books has them; the Audiobookshelf-format responses do not. `goodreadsRatings` is the Goodreads rating Audible attaches to a book, with its keys as Audible sent them: `count` and `rating` are Audible's display strings (for example "395,108 ratings" and "4.0 on"), and `rating_num` is the number. Audible only sends it in the US marketplace, so it is `null` for every other region. Any other key Audible adds inside it is kept and served too. The book request now asks Audible for the two extra groups that carry these fields.
- **`sampleUrl` and `isPreviewEnabled` are independent.** `sampleUrl` is the audio sample Audible links, and `isPreviewEnabled` is whether it has preview on. Audible sometimes sends a sample URL with preview turned off, and I serve both as sent rather than letting one clear the other.
- **The new fields are `null` until a book is next fetched from Audible.** None of them was stored before, so there is nothing to fill existing books from. For `goodreadsRatings`, `null` also means Audible sent none, which is every non-US book.
- **A value Audible states wins, and a missing one keeps what is stored.** A later `isPreviewEnabled` of `false` replaces a stored `true`, since that is an answer. A response that leaves a field out, or sends it as `null`, never clears a stored value, and a blank or whitespace-only `sampleUrl` never replaces a stored one. A newer `goodreadsRatings` object updates the keys it carries and keeps the rest, so a thinner answer never shrinks a stored rating. An empty object, an object whose keys are all `null`, or a value that is not an object leaves the stored one as it is.
- **A malformed value is served as `null` and kept as sent.** If `goodreads_ratings` is not an object, if its `count` or `rating` is not text or its `rating_num` is not a number, or if `sample_url` is not text or `is_preview_enabled` is not a true or false, that field is `null` in the response and Audible's raw value is in `audibleExtras` under its own key. An empty or all-`null` `goodreadsRatings` is served as `null` and kept in `audibleExtras` the same way, since it says nothing. A good value is not repeated in `audibleExtras`. A malformed value also logs a warning, at most once per window for each field, naming the field, book and region and never the value. An empty or all-`null` `goodreadsRatings` is not warned about. I have not seen Audible send a malformed one; it is a guard.
- **`refresh_corpus --missing-preview` fills them in.** It walks the books whose `isPreviewEnabled` is still `null`, across the whole corpus in batches of 50 ASINs, with a normal uncached book fetch. Each book that Audible answers for drops out of the walk, so later runs are shorter, and a stored `false` is never walked again. A book Audible no longer returns stays `null` and is asked about again on the next run. The first run over a large library is long, so run it as an operator task. Its resume cursor is `preview:ASIN:region`; a plain books cursor is refused there, and this cursor is refused by every other mode. It is mutually exclusive with the other modes.
- **The migration adds `books.goodreads_ratings`, `books.sample_url` and `books.is_preview_enabled`,** all nullable with no default, so existing rows stay `null` and nothing is rewritten. It also builds `ix_books_preview_unfetched`, a partial index over the books whose `is_preview_enabled` is `null`, which the walk reads. It starts the size of the table and shrinks as books are fetched.

## [2.9.0]

New response fields, so a MINOR. One database migration, which adds seven nullable columns to `series`, one to `authors` and two small partial indexes, and rewrites nothing. The indexes are built concurrently, so reads and writes carry on. Nothing is removed or renamed.

### Added
- **Series now carry `authors`, `narrators`, `genres`, `rating`, `numRatings` and `numReviews`.** They come from the series' own record at Audible, and every route that returns a series has them, including the series search. Audible sends a name only for a series' authors, so `asin` is `null` on every author entry, and narrators carry a name only. `rating`, `numRatings` and `numReviews` are served as Audible sends them, which is often zero on a series.
- **`null` and `[]` mean different things.** `null` means the series' own record has not been fetched yet, or the response did not carry it. `[]` means Audible was asked and listed none. A zero rating is a number Audible sent, not the same as `null`.
- **Stored lists only grow.** A later answer can reorder the list and add to it, but a name that is already stored is kept even if Audible stops listing it, since I cannot tell a removal from a thinner answer. When a name is in both, the entry keeps what is stored and takes only the fields the new answer actually has, so a field Audible leaves `null` (a genre's `asin`, say) never erases a stored one. An empty or `null` answer never clears a stored list, and a rating or count Audible leaves out never replaces one that is stored.
- **The seeder fills in series profiles.** When it expands a series it already asks Audible for the member list. That same request now also returns the series' own record, which is stored, and the series is marked as handled only once that write has landed. It adds no request. A series Audible no longer has is marked as handled and as checked, not counted as an error. If a series' rating is malformed, its member books are still discovered and only the profile write is skipped, so the profile stays unfetched for the refresh walk.
- **The seeder refreshes author profiles per region.** While it expands an author it fetches that author's profile in the region being walked when it was never fetched, or was last fetched over 30 days ago. This is one extra request per author per region per month, at most. A bio can differ by region, so each region is fetched on its own. An author stored under several name spellings in one region has the profile fetched once per expansion, not once per spelling. A failure is logged and does not stop the author's expansion.
- **`refresh_corpus` can backfill both.** `--series-missing-profile` walks the series that were never fetched for their own record, and `--authors-missing-profile` walks each author ASIN and region pair that was never fetched or was last fetched over 30 days ago, one request per pair. Authors without an ASIN are not walked. Both are mutually exclusive with the other modes, like the existing ones. The first run over a large library is long and makes one request per series or author, so run it as an operator task, not casually. Existing rows are not touched until a walk or the seeder reaches them. The resume cursors are `series-profile:ASIN:region` and `authors-profile:ASIN:region`, and a cursor from a different mode is refused.
- **Audible saying "not found" is remembered.** In both walks a series or author Audible reports as not found has its stored row marked as checked, so the walk does not ask again. The series walk never re-asks; the author walk asks again after 30 days. Nothing is created for it. A mark that fails to write counts as a failed chunk.

### Changed
- **Series `audibleExtras` no longer carries `relationships`.** The series route has never asked Audible for that group, so nothing it fetched held it, and a stored series did not have it. The seeder's request does ask for it, to read the member list, so it is now left out of `audibleExtras` explicitly. The member books are served by `/series/{asin}/books` as before.
- **Series `audibleExtras` now holds the raw `authors`, `narrators`, `category_ladders` and `rating` keys.** The series request now also asks Audible for its contributors, category ladders and rating groups, and what the series fields above do not consume is kept in `audibleExtras` as sent, the same as for a book. A series that is not fetched again keeps the `audibleExtras` it had.
- **A series whose `rating`, or the `overall_distribution` inside it, is not an object is treated as a failed Audible answer.** It is not read as empty, so it cannot overwrite what is stored with `null`. The lookup falls back to the stored copy, then the cache, and returns a 503 if there is neither, as for any other unreadable answer. I have not seen Audible send this; it is a guard.

## [2.8.0]

New response fields, so a MINOR. One database migration, which adds three nullable columns and rewrites nothing, so it is quick. Nothing is removed or renamed, and `description` and `summary` are unchanged.

### Added
- **Books now carry `descriptionHtml` and `summaryHtml`.** `descriptionHtml` is Audible's short merchandising description and `summaryHtml` is the long publisher description, each exactly as Audible sent it, markup and all. Until now only the plain-text versions were kept, so headings, lists, links and emphasis were lost. `description` and `summary` are still the plain text, with line breaks since 2.7.2. Every route that returns books has the two fields; the Audiobookshelf-format responses do not.
- **Series now carry `descriptionHtml`.** It is the series description as Audible sent it, beside the plain `description`.
- **The HTML is passed through untouched, not sanitized.** It is whatever Audible sent, so treat it as untrusted and encode or sanitize it before you render it.
- **The new fields are `null` until a record is next fetched from Audible.** The HTML was never stored before, so there is nothing to fill existing records from. Once stored, the writer keeps the longer of the old and new text, as it does for the plain fields, so a thinner response later never replaces it.
- **Authors get no HTML field.** Audible sends author bios as plain text, so there is no markup to keep.
- **`refresh_corpus` can fill the HTML in.** `--missing-html` re-fetches only the books that have no HTML stored, and `--series-missing-html` does the same for series. The two are mutually exclusive. The first run over a large library is long; later runs are near-zero, apart from a residue that never fills, because Audible no longer returns those books or their summary is empty. The series run's resume cursor is `series:ASIN:region`, and a books cursor is refused there and the other way round.

## [2.7.3]

No endpoint, parameter or response field changes, and the order of results is unchanged. One database migration, which builds 24 indexes on `books`. I counted this a PATCH: it fixes slow queries and adds no capability.

### Fixed
- **Sorted book queries no longer read and sort the whole filtered set.** `books` had no index on any sort column, so a request with `sort` had to fetch every matching book before it could return the first page. `/db/book?region=us&language=english&genre=Thriller&sort=title` took 7 to 12 seconds; with the title indexes in place the same request took 0.36 seconds, and page 50 about a second. The indexes cover book sorting, on the sort fields `title`, `updatedAt`, `releaseDate`, `rating`, `lengthMinutes`, `language` and `publisher`. Only the title indexes were measured; I expect the others to behave the same, since they are built the same way. Narrator sorts share the same sorting code and the `NULLS LAST` change below, but get no new index.
- **The migration builds the indexes.** For each of the seven sort columns it builds one index for requests with a `region` and a partial one, over primary records only, for requests without. The columns that can be empty (all but `title` and `updatedAt`) also get a descending twin, since empty values sort last in both directions. That is 24 in all. They are built concurrently, so reads and writes carry on, but the migration runs when the container starts and the API does not start serving until it has finished, and each concurrent build waits for any transaction already open, with no lock timeout. A running backup dump counts: one build waited 22 minutes behind a backup's read of `books`, so start the deploy when no backup is running. Expect 15 to 30 minutes of building, plus any such wait, and about 4 to 5 GB on a library of 3 million books. An interrupted build leaves an invalid index, which the next start drops and rebuilds. A valid one is logged as already present and skipped, so the same statements can be run by hand ahead of the deploy. The first request after a build can still take a few seconds while the index is read from disk.
- **Sorting by `title` or `updatedAt` no longer carries a `NULLS LAST` clause.** Those two columns are never empty, so the clause changed nothing, but it stopped the index from serving descending order. The order of results is the same, and for the columns that can be empty empty values still come last in both directions.
- **Lists that read primary records only can now use the partial indexes.** The filter for primary records was written in a form Postgres would not match to them. It is written plainly now. Which records come back is the same, since that column is never empty.

### Changed
- **The indexes cost disk and some write time.** Background saves to `books` (the seeder, backfill, refresh and the persist queue) do more index writing, since 24 more indexes are kept up to date. `updatedAt` is set on every save, so indexing it also moves saves that used to skip index updates onto the full path: since the last statistics reset, `books` had about 11 million updates and about a quarter of them took the cheaper path. Responses do not wait on it. I have not measured the added write time.

## [2.7.2]

No endpoint, parameter or response field changes, and no database migration.

### Fixed
- **Descriptions keep their paragraph breaks.** Book `description` and `summary`, author `description` and series `description` had every HTML tag removed with nothing in its place, so "...SERIES</p><p>It is 2058..." came back as "...SERIES It is 2058..." with the paragraphs run together. A `<br>` is now a line break (`\n`), and the closing tag of a paragraph, div, heading, list item, list, ordered list or blockquote is a blank line (`\n\n`). The text is plain text with `\n`, not HTML. All other tags are still dropped, so links, emphasis, and the headings and list bullets themselves are not kept. Spaces and tabs next to a line break are trimmed too, which also applies to text that has no markup, so "a \n b" is now "a\nb".
- **Books already stored keep the old, run-together text until they are fetched from Audible again.** The original HTML is not stored, so there is nothing to rebuild them from. When a book is fetched again, the writer's longer-text rule takes the new text only if it is longer than what is stored, which it usually is because it carries the breaks. A description whose only breaks were a `<br>` with a space on each side, or whose text had spaces around existing line breaks, comes out the same length or shorter, so the stored text stays as it is. The same applies to author and series descriptions.

## [2.7.1]

No endpoint, parameter or response field changes, and no database migration.

### Fixed
- **A dropped connection to Audible is now retried once instead of failing the request.** When the VPN proxy refused or dropped a connection attempt, the lookup failed straight away with a 503 `upstream_unavailable`. That happened now and then, on the order of 18 times a day, spread over the regions I saw it in (us, au, in, de, br, es and it), and it showed up on searches in particular. Now the request is sent again once after a short pause. This applies only when the connection was never established, so Audible never saw the request. Read and write errors and timeouts, including a timeout while connecting, are still not retried, and neither is a failure on the last of the three attempts a request is allowed, or when the client was closed or replaced while the request was running. If the second connection attempt fails too, you still get the 503. The seeder, refresh and backfill jobs use the same client and get the same change.

## [2.7.0]

No endpoint, parameter or response field changes, no database migration and no change to the published library. I counted this a MINOR: the image now ships a new optional process, and the seeder and backfill write a new file. Nothing runs unless you start it.

### Added
- **A stack watcher, `python -m scripts.stack_watch`, that you can run beside a stack.** It sends alerts through Gotify, and refuses to start without `GOTIFY_URL` and `GOTIFY_TOKEN`. Each check turns on only when its own settings are present, and at startup it logs which are on and which are off. Run it as a separate container with `entrypoint: []`, so the migrations do not run for it. It never changes the database and never restarts a container.
- **It watches the VPN exit and can rotate it.** Given `AUDIBLE_PROXY_URL` it probes Audible through the proxy in `us` and `uk` every 120 seconds. When both are blocked for 3 cycles in a row it rotates the exit through gluetun's control server, which needs `GLUETUN_API_KEY`. It stops after 3 rotations, waits 6 hours and then alerts that someone is needed. If gluetun's VPN is found stopped it starts it again. If the exit answers but a real search through Libex still fails, it only alerts, since rotating would not help. The intervals, counts and cooldown can be changed with `WATCH_*` settings.
- **It also checks the rest of the stack, and only alerts.** A backup that is too old (26 hours by default), the books badge reading zero, `/health` failing, API workers restarting in a loop (counted from the startup lines in the log), a seeder or backfill that has stopped or stalled, database disk use over 85%, and the `books` table having too many dead tuples or an autovacuum that has not run or is stuck. Each one needs its own setting to turn on, and the thresholds are settings too.
- **Every alert says what happened, what the watcher did, and whether someone is needed.** When the problem clears it sends a "cleared" alert.
- **The seeder and the backfill now write a heartbeat file.** `seed.py` and `backfill_chapters.py` keep a small JSON file, `seeder.json` or `backfill.json`, in `/app/logs/heartbeat`, or in `HEARTBEAT_DIR` if you set it. They write it whether or not the watcher runs, so it will appear in the logs volume. It holds the times of the last sign of life and the last completed unit of work, and whether the run is running, stopped or done; the watcher reads it to tell a dead or stalled job from an idle one. A failure to write it is logged and never stops the job. The seeder now also closes its database engine on every exit path, where before it did so only after a clean run.

### Not covered
- **Rotation only works with gluetun's control server and an API key.** Without them the exit probe still runs and alerts, but nothing is rotated.

## [2.6.1]

No endpoint, parameter or response field changes.

### Fixed
- **Audible lookups no longer stay stuck failing with a 503 after a VPN reconnect.** If the connection to Audible through the proxy broke while a connection was being set up, which happens when the VPN restarts and can also happen when a request is cancelled on a cold connection, the connection pool lost a slot and never got it back. After enough of those every Audible call waited 30 seconds and then failed with a 503 `upstream_unavailable`, and only restarting the container cleared it. When the pool runs out like this the Audible client is now replaced. The request that finds the pool empty still waits 30 seconds and fails with that 503; the next one gets a fresh pool. Other timeouts and errors do not replace the client. The seeder, refresh and backfill jobs use the same client and get the same fix.

## [2.6.0]

Three new read-only routes; no existing endpoint, parameter or response field changes. One database migration, which adds the `unaccent` extension, a function, and nine indexes. I counted this a MINOR: the routes are new capability, and the migration runs when the container starts.

### Added
- **`GET /db/search/books`, `/db/search/authors` and `/db/search/series` search what is stored, best match first.** They match ignoring case and accents and tolerate typos, and they return full records, the same shape `/db/book`, `/db/author/{asin}` and `/db/series/{asin}` give. Books take `title`, `author`, `narrator` and `series` (at least one; when you give several a book has to match all of them, and the title counts for more), plus `region`, `language` and `limit`. Authors and series take `name`, `region`, `limit` and `match`, which is `fuzzy` by default; `match=exact` asks for the whole name to be equal, still ignoring case and accents. Each text is 2 to 200 characters and `limit` is 1 to 50, default 10. `language` is refused with a 422 if it contains a NUL character or is longer than 200 characters. An author found in a search is the same record `/db/author/{asin}` returns: all stored rows of that author and region are merged the same way. Book ties are broken by number of ratings, author and series ties by how closely the whole name matches and then by ASIN and region, so a page comes back the same every time. No match is a 404 `NOT_IN_LIBEX`, as on the other `/db` lookups.
- **Series search results carry `bookCount`,** the number of stored books linked to that series in its region. It is on these results only; `/db/series` is unchanged.
- **The migration adds `unaccent`, the function `public.libex_fold` and the indexes.** `libex_fold` lowercases text and removes accents, and is created in `public`; the indexes are built over it: four trigram indexes (book title with subtitle, author name, series title, narrator name), two btrees for exact author and series names, two on the order of ratings, and one on the narrator link table. `pg_trgm` from 2.5.0 must be in `public` too, and `unaccent` has to be in `public` or creatable there, otherwise the migration stops with an error saying so. The indexes are built concurrently, so reads and writes carry on, but a large library takes a while on first start and the build waits for every older open transaction, a running backup dump included, with no lock timeout. An interrupted build leaves an invalid index, which the next start drops and rebuilds. The migration never replaces an existing `libex_fold` or index of those names: if one is there with a different definition it stops with an error. Downgrading drops the indexes and the function and keeps both extensions; dropping `unaccent` yourself would break every write to books, authors, series and narrators.

### Changed
- **The new indexes cost disk and write volume,** on top of the seven from 2.5.0. I have not measured the added size.
- **Books read from the database fetch their series positions in one batch.** Every `/db` route that returns books used to look up the series positions of each book separately. They are now read together. The records returned are the same.
- **The request log now keeps the names `match` and `series`.** Their values are replaced, as with the other search parameters.

### Not covered
- **Searches of two Japanese, Chinese or Korean characters can be slow.** That text has no word boundaries, so it is matched as a substring and cannot use the trigram indexes.
- **With `region` left out, only each book's first stored record is searched,** and only that record's text. Authors stored without an ASIN are not listed by `/db/search/authors`, though they still count towards an author match on books.
- **With `region` given, a page can hold fewer than `limit` authors.** The limit is applied to stored name rows before the rows of one author are merged, so when several spellings of one author all match, they come back as one author.
- **I have not set a time limit on these searches.** They run until the existing connection timeout. Some uncommon queries, such as one made only of common words, are slower than the rest.

## [2.5.0]

No endpoint, parameter or response field changes. One database migration, which adds seven search indexes and the `pg_trgm` extension. I counted this a MINOR rather than a PATCH: nothing new is exposed to callers, but the migration runs when the container starts and now needs `pg_trgm` to be installed or creatable, which is a new requirement for anyone running the image.

### Added
- **The `/db` search filters use trigram indexes.** The filters that match with a contains search had no index to use, so every search read the whole table. Seven GIN trigram indexes now cover them: book title, subtitle, publisher and ISBN, author name, series title and narrator name. The queries are unchanged and return the same results; only the plan differs. On the lab copy at about 3.3 million books, selective searches dropped from about 2 seconds to about 0.08 seconds, and 514 queries across all eleven regions returned exactly what they did without the indexes. I measured selective searches only, so I am not claiming every search is that much faster. Descriptions, summaries and copyright text are not indexed.
- **The migration creates `pg_trgm` and builds the indexes concurrently.** The extension goes in the `public` schema. If `pg_trgm` already lives in another schema the migration stops with an error saying so rather than building indexes that would not resolve. The role running migrations needs to be able to create the extension, or someone with the privilege has to run `CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public` first. Each index is built without blocking reads or writes on its table, but the build waits for every older open transaction to finish, a running backup dump included, and it has no lock timeout, so API startup waits for the oldest one. An interrupted build leaves an invalid index, which the next start drops and rebuilds. Creating the same indexes by hand beforehand is safe: the migration finds them valid and skips them. Downgrading drops the indexes and keeps the extension.

### Changed
- **The indexes cost disk and write volume.** They take about 0.75 GB at 3.3 million books. Writes in bulk produce several times more WAL than before, which matters if you replicate or archive it.

## [2.4.2]

No endpoint, parameter or response field changes, no database migration and no change to the published library. I counted this a PATCH: it removes the code that announced the move off the old host, `libex.lostcartographer.xyz`, which is retired. The response headers and the `/health` field were only ever sent on that host; three smaller traces also reached `libexdb.com`, and each is listed below.

### Changed
- **The old host is retired and its migration notice is gone.** The `Deprecation`, `Sunset` and `Link` headers, the `notice` field on `/health` and the migration section at the top of the API docs are removed. The headers and the `/health` field were only ever sent to requests for the old host; `libexdb.com` never carried them. The migration section at the top of the docs was built into the spec both hosts served, so it showed on `libexdb.com` too, and is now gone.
- **Browsers are no longer told they may read `Deprecation`, `Sunset` and `Link`.** `Access-Control-Expose-Headers` named them on every cross-origin response, including those from `libexdb.com`, although `libexdb.com` never sent them. The rest of the list is unchanged.
- **`/openapi.json` no longer carries a `servers` entry.** On the public instance it named `libexdb.com`; a self-hosted instance that never enabled the notice never had one. Tools that read the spec now work out the base URL from where they fetched it, which for `libexdb.com` is the same address. A generated client that baked in the old entry keeps what it already has.
- **The five `MIGRATION_*` settings do nothing, and setting one logs a warning.** `MIGRATION_NOTICE_ENABLED`, `MIGRATION_NEW_HOST`, `MIGRATION_ANNOUNCED`, `MIGRATION_SUNSET` and `MIGRATION_INFO_URL` now start the same retired-variable warning as the other removed settings, and the container still starts. They were off by default, and the notice was only ever meant for the public instance, but if you set them on a self-hosted instance to announce your own move, that stops working. They are also gone from `docker-compose.yml` and `.env.example`. A self-hosted instance that never set them sees no change.
- **The request log no longer records which hostname a request used.** The `host` field on each request line existed only to tell old-host traffic apart from new while both served the same instance. With the old host gone it has nothing to tell apart, so Libex stops recording it. The `User-Agent` is now the only request header read for logging.
- **The README and the privacy notice now say the old host is retired.**

## [2.4.1]

No endpoint, parameter or response field changes, no database migration and no change to the published library. The only code touched is the input check for `POST /internal/books`, the undocumented operator endpoint that stays disabled until `INGEST_SECRET` is set. I counted this a PATCH: it tightens what that endpoint accepts and adds no surface.

### Fixed
- **A hand-entered book can no longer carry a lookalike ASIN.** An ASIN is now refused with a `422` on the ASIN field if it holds any non-ASCII character. Upper-casing folded a few of those characters (a dotless i, a long s, some ligatures) into plain ASCII, so a value that was not an ASIN could be stored as one, and the length could change in the process.
- **Hand-entered text can no longer hold markup.** A text field containing a tag opener, or a `&lt;`-style entity for one, is refused with a `422` whose errors give the location of the refused field. Descriptions from Audible are plain text, so markup in a typed-in one would reach callers that show these fields as text. It is refused, never stripped, so what is stored is always what was sent.
- **Hand-entered image URLs must be on an Amazon image host.** A cover or other image URL on any other host is refused with a `422` whose errors give the location of the refused field. The four hosts accepted are `m.media-amazon.com` and the `images-na`, `images-eu` and `images-fe` `ssl-images-amazon.com` hosts. The URL still has to be absolute `https`, as before.

Books already stored are not rechecked or changed; the stricter checks apply to entries submitted from now on.

## [2.4.0]

One new documented endpoint, one undocumented operator endpoint, one additive response field and two database migrations. I counted this a MINOR: `/db/delisted` and `manualEntry` are new surface, and nothing existing changes shape.

### Added
- **Books carry a `manualEntry` flag.** It is true for a record that was first entered by hand, from a public report of a book Audible had delisted. It stays true after Audible lists the book again, and by then Audible's data may have replaced the fields. Every `/db` route serves it. `/books` serves it only when the answer comes from the cache or from the stored copy during an Audible outage. A fresh answer straight from Audible has no such history and reads `false`, so `/db` and `/books` can differ for the same ASIN; if you need the flag reliably, use `/db`. It is a boolean only and no timestamp is exposed.
- **A relisted manual entry has its text replaced once.** When Audible lists a book that began as a manual entry, the first answer that confirms it replaces the description, summary and extended product description with Audible's text, even where the typed-in text was longer. That replacement overrides the usual rule that the longer text is kept. It happens only on that first confirming answer, and only for text Audible actually sent; every later write, and every book that did not begin as a manual entry, keeps the longer text as before.
- **`GET /db/delisted` lists the hand-entered books.** It returns the full stored record of every book first entered by hand, as `/db/book` serves it, with `manualEntry` true. A book stays listed after Audible lists it again. It takes `region`, `sort`, `order`, `limit` (1 to 100, default 20) and `page`, like `/db/vvab`, and an unknown region is a `400`. Newest entry first unless you give a sort field; ties break by entry time, ASIN and region, so a page boundary never repeats or skips a book. A regional record is its own entry. An empty list is a `200` with `[]`, and a database failure is a `503` like the other stored-data routes. Manual entries are served by the `/db` routes only.
- **An undocumented operator endpoint, `POST /internal/books`, stores a book Audible no longer lists.** It is not in the OpenAPI schema and is disabled until `INGEST_SECRET` is set. `INGEST_SECRET` is the SHA-256 hex digest of the bearer token, in the same form as `SEED_SECRET`, and must be a different token: a digest equal to `SEED_SECRET`'s leaves the endpoint disabled. Generate one with `python -m app.api.routes.internal.router`. The token is checked before the body is read; a bad token is a `401` and a body over 1 MiB is a `413`. It asks Audible first and refuses a book Audible still lists (`409`, reason `live`) and a book already stored (`409`, reason `stored`); an Audible outage is a `503` and never a guess. It is a dry run unless `dry_run=false`: the whole write happens and is rolled back, so the response shows what a commit would store. The input is strict and unknown keys are refused with a `422` whose errors carry only the location and type of the fault, never a submitted value. A new book is inserted and linked to existing authors, series and genres; an existing one that disagrees with what was sent is a `422` naming the location and reason, and is not changed, and author and series details are written only when the entity is new, so an entry never alters a shared author, series or genre. The flags `isListenable`, `isBuyable` and `isVvab` are stored `false` unless sent. A committed entry clears the cached copies of the book, its chapters and its authors' and series' book lists.
- **The migration adds a partial index on books for the delisted list.** `ix_books_manual_entry` covers `manual_entry_at` (newest first), `asin` and `region`, and only rows where `manual_entry_at` is set, so it costs the catalog nothing and holds no entries until a book is entered. It is built concurrently, after the column is committed, so books stays readable and writable throughout. The build has no lock timeout and waits for every older open transaction to finish, a running backup dump included, so API startup waits for the oldest one. If a build is interrupted, its invalid leftover is dropped and the index rebuilt on the next start. A rolled-back upgrade is no longer all-or-nothing: the column is kept if the index build fails. The column itself still needs a brief exclusive lock under a 5 second timeout (below), so if a backup is dumping books at that moment the container retries until the dump finishes; deploy outside the backup window.
- **The migration adds a nullable `manual_entry_at` column to books.** It is set when a manual entry is first stored and is never updated or cleared; existing rows stay empty and nothing is backfilled. The column is added as a catalog change with a 5 second lock timeout, so a held lock makes the container restart and retry instead of queueing writers behind it.
- **There is a Missing book issue form, and the docs and privacy notice cover it.** If a book Audible delisted is missing from `/db`, the form on GitHub is how to report it; the README and CONTRIBUTING say so and describe delisted books. The privacy notice gains a section on what a report exposes (it is a public GitHub issue) and states that a book entered from one holds nothing about who reported it.

## [2.3.0]

No endpoint, parameter or response field changes, no database migration and no change to the application. The four compose files and `.env.example` gain optional settings for the VPN sidecars, so I counted this a MINOR: it is a new capability for anyone running the bundled sidecars, and it is opt-in. An existing `.env` behaves as it did.

### Added
- **The bundled VPN sidecars can use a provider's server pool.** Each of the four Audible-facing stacks (API, seeder, backfill, refresh) has a gluetun sidecar that was pinned to one WireGuard endpoint, so when that one server went bad it stayed bad until I edited `.env`. Each stack now reads `<STACK>_VPN_PROVIDER` (`API_`, `SEEDER_`, `BACKFILL_` or `REFRESH_`). Set it to your provider's name as gluetun spells it and fill in the keys that provider needs, and gluetun picks a server from the provider's own list; restarting the sidecar picks again. This is now the recommended way to run them. `<STACK>_VPN_SERVER_COUNTRIES` narrows the pool to a comma-separated list of countries in gluetun's spelling, and blank uses every server the provider has. Leave `ENDPOINT_IP`, `ENDPOINT_PORT` and `PUBLIC_KEY` blank in this mode, since an `ENDPOINT_IP` pins the sidecar back to one server.
- **`.env.example` and the README describe both modes.** That is eight new variables, two per stack. Because pools over the same countries can land two stacks on the same server, each stack should get its own key and, ideally, its own countries.

### Changed
- **The single pinned endpoint is still the default.** A blank `<STACK>_VPN_PROVIDER` runs gluetun's `custom` provider exactly as before, with the six `*_WG_*` values, and is the way to go for a provider gluetun doesn't support. In that mode `<STACK>_VPN_SERVER_COUNTRIES` must stay blank, as gluetun refuses to start a custom provider with it set. Nothing needs to change for an existing deployment, and the published image is not affected; only the compose files are.

## [2.2.16]

No endpoint, parameter or response field changes. One database migration adds a nullable column to three link tables, and the order of authors, narrators and genres in a book's response changes to the order Audible credits them in. `/db/plans` and `/db/genres` now reject an unknown region. I counted this a PATCH: it fixes an order that was never defined and a region that was never checked, and adds no new surface.

### Fixed
- **A book's authors, narrators and genres are now served in the order Audible credits them.** The order used to be whatever the database returned, so it could differ between two reads of the same book. Each link now records its place in the credited list, and the lists are served by it. The column is nullable and nothing is backfilled: a book stored before this keeps its old order until it is next written, and its links are served after any that have a place. A book written again with a shorter credit list renumbers the links that remain and clears the place of the ones it no longer names, so they are served after the listed ones; no link is deleted, and an empty credit list changes nothing. The migration only adds the column, as a catalog change with a 5 second lock timeout, so a held lock makes the container restart and retry instead of queueing writers behind it.
- **`/db/plans` and `/db/genres` reject an unknown region with a `400`.** They took a `region` parameter that was never read, so `region=xx` was accepted. It is now a `400` with `Invalid region`, as on the other `/db` routes. The parameter still does not filter: plans and genres are the same in every region, so a valid region returns the same list as none, and the OpenAPI description of the parameter says so.
- **The chapter backfill exits `2` when a book errored.** A run that finished, or was stopped, without aborting used to exit `0` even when some books failed to fetch or write and were left unstamped for the next run. It now exits `2`, as the refresh job does. Books Audible has no chapters for do not count, and an aborted run still exits `1`.
- **The new-releases and coming-soon walks no longer fail on one product Libex cannot read.** A product that could not be normalized failed the whole window. It is now skipped and logged by ASIN, and the rest is served, so a window can come back with fewer books than Audible sent. If every product walked fails, it is still an Audible failure. The walk also decides the last page from the page Audible sent, not from what is left after filtering, so a full page filtered down no longer ends the walk early.
- **The stored fallbacks behind series search and quick search match `%` and `_` literally.** The libex_core lookups were fixed in 0.23.0; the hosted fallbacks passed the text on as typed, so a stray `%` or `_` matched unrelated stored series and books.
- **A background chapter save caches the stored listing, not what Audible sent.** The writer keeps the chaptered side over an empty answer, but the cache entry was built from Audible's payload, so it could serve the empty listing the store had refused. It is now read back from the database after the write, like the book, author and series entries in 2.2.15. When the book has no stored row yet, the payload is cached as before; when the read-back fails, nothing is cached.
- **A malformed entry in a seed upload is skipped, not a `500`.** An entry that is not an object, or whose name is not text, is counted as skipped. This is the `POST /internal/seed/narrators` endpoint, which is undocumented.

## [2.2.15]

No endpoint, parameter or response field changes, and there is no database migration. Several failures that were reported as the wrong thing are now reported as what they are, so some responses change status: a database failure on the stored-data routes moves from 404 to 503, and an unrecognised region on the `/db` routes moves from 404 to 400. This finishes what 2.0.0 started, so it is a PATCH, as 2.2.11 and 2.2.13 were. The seed endpoint's secret also changes format and has to be regenerated, and the image installs less. Each change is listed below.

### Fixed
- **A database failure on the stored-data routes is now a `503`, not a `404`.** These routes answer from the local database alone. When it could not be read they reported the same `404` as a record that is not stored, so a client could not tell a broken database from a missing record. They now answer `503` with `Retry-After: 30`, `Cache-Control: no-store` and the code `upstream_unavailable`, the same as an Audible outage, and the body does not carry the database's error text. A record that is genuinely not stored is still a `404` with `not_in_libex`. The routes are `GET /book/sku/{sku}` and, under `/db`: `/book`, `/book/{asin}`, `/book/{asin}/chapters`, `/book/sku/{sku}`, `/plans`, `/plans/{plan_name}`, `/genres`, `/vvab`, `/new-releases`, `/coming-soon`, `/author/{asin}`, `/author/{asin}/books`, `/narrator`, `/narrator/books`, `/series/{asin}` and `/series/{asin}/books`. `/db/stats` and the badge routes are unchanged.
- **The `region` filter on the `/db` routes accepts any case and rejects an unknown region.** `region=US` used to match nothing, and `region=xx` was a database error reported as a `404`. `US` now matches as `us`, and an unknown region is a `400` with `Invalid region`, like every other route that takes a region. This covers the `region` filter and `book_region` on `/db/author/{asin}/books`.
- **A request that fell back to the cache after a failed database read no longer fails with a `500`.** When a read of the stored copy failed, the database connection was left in an aborted transaction, so the next statement of the same request, the fallback to the cache or to the stored genres, raised and the request answered `500`. The failed read is now rolled back first, so the request is served from the cache, or answers `503` when there is nothing to serve.
- **A cached book, author or series is now the stored record, not what Audible last sent.** The writer never replaces a stored value with a shorter one, but the cache entry written alongside it was built from Audible's payload. A cache hit could therefore serve the shorter answer the store had refused, for the whole cache lifetime. The entry is now read back from the database after the write. If that read-back fails nothing is cached for that entry and the next request reads the database; the write itself still commits.
- **One product Libex cannot read no longer fails `/books` or a search.** A product that cannot be normalized used to fail the whole response as an Audible outage. On `/book` with several ASINs, that ASIN is now treated like any failed fetch: it is served from the stored or cached copy when there is one, and otherwise listed in `notFetched`, never in `notFound`. In a search, that result is left out and the rest of the page is served, so a page can come back with fewer results than Audible sent. When every result of a search fails to read, it is still reported as an outage.
- **A series or genre field that is not text publishes as `null`.** A related series whose `asin`, `name` or `position` is not a string, or a genre whose `asin` is not a string, used to fail the whole book. The field is now `null`, and the value as Audible sent it is still in `audibleExtras`.
- **Concurrent writes no longer deadlock on shared authors, narrators and genres.** Two writers that met the same author, narrator or genre in opposite orders could wait on each other until Postgres killed one, and that write was lost. The writer now takes its advisory locks in key order and writes the rows in the order the book credits them.
- **An unhandled error now writes its `Request completed` log line.** A request that ended in an unhandled exception, the `500` case, never logged one, so per-endpoint error counts built from those lines read low. It is now logged with status `500` and the same fields as any other request. The response-derived fields (`complete`, `incompleteReason`, `source`) are empty, since there is no response to read. The response itself is unchanged, and nothing new is recorded about the caller.
- **A failed chapter save no longer marks the book as done.** When the seeder's chapter pass could not save a book's chapters, the book was still stamped as checked, so it was never retried. It is now left unstamped and a later pass tries again.
- **The seeder stops within seconds on `SIGTERM` or `SIGINT`.** It sleeps about a day between cycles, and the signal handler did not wake an idle loop, so the stop sat unnoticed until the sleep ended and a redeploy ran out its grace period into a `SIGKILL`. Redeploys no longer wait for the kill.
- **A refresh run with a failed chunk exits `2`, and each failed chunk logs its ASIN range.** A chunk that failed used to leave the run exiting `0` and reporting `clean_exit`. It now exits `2`, like a shed batch, and the `Refresh: chunk failed` line carries the chunk's first and last ASIN.
- **The seeder expands narrators across every configured region.** It ran the narrator pass inside the per-region loop and stamped the narrator after the first region, which hid it from the others for a week. A narrator is now searched in every region and stamped once, after all of them. If a region fails or a batch is shed, the narrator is left unstamped and retried next cycle.
- **The seeder waits for a batch of new books to be written before it gathers their chapters.** The books are written in the background and the chapter pass only considers books it can read back, so new books were skipped. They are no longer.
- **`alembic downgrade base` completes again.** The cache table's downgrade dropped an index that the table's own drop could already have removed, and failed. It now drops the index only if it exists.
- **Large series book lists are built off the event loop.** `GET /series/books/{asin}` and its legacy `/series/{asin}/books` built and serialized a large list on the event loop, which stalled other requests, where the other large lists already did it off the loop. The response is unchanged.
- **The log line for a failed author read carries only the error type.** It used to include the database's error text. The other read failures already logged the type alone.
- **The new `Product could not be normalized` and `Search results could not be normalized` warnings name the ASINs they skipped,** as ASINs only, and a failed refresh chunk logs its first and last ASIN. The `Kept stored chapters over an empty response` warning is now also logged when the seeder's chapter save keeps a stored listing over an empty answer.

### Changed
- **`POST /internal/seed/narrators` checks its token cheaply, and `SEED_SECRET` changes format.** The endpoint is undocumented and not in the OpenAPI schema. The `Authorization` header is shape-checked (`Bearer` and a 43-character URL-safe token) before anything is hashed, and the body is not read until the token has verified. `SEED_SECRET` is now the SHA-256 hex digest (64 characters) of the token, no longer a PBKDF2 hash. A `SEED_SECRET` in the old format, or any other value that is not a 64-character hex digest, leaves the endpoint disabled and logs a warning the first time the endpoint is called. A token made by the old generator is longer and is refused even if its digest is set, and a digest in uppercase or with stray whitespace still matches. To use the endpoint after upgrading: run `python -m app.api.routes.internal.router`, set the digest it prints as `SEED_SECRET`, and send the token it prints. A body over 32 MiB from an authorized caller is now a `413`; an unauthorized request is a `401` as before.
- **The published image no longer installs `python-json-logger` or `psycopg2-binary`.** Nothing in Libex imported either: the API, the seeder and the refresh and backfill jobs all reach Postgres through asyncpg, and logging is built in. Both are gone from the runtime lock, which is 73 lines shorter, and `psycopg2-binary` stays only in the development requirements for one integration-test helper. If you run your own code inside the Libex image and import either package, add it to your own requirements. I also dropped two version constraints, `pyopenssl` and `tornado`, that pinned packages no lock ever installed.
- **The image no longer installs `gcc` or `libpq-dev`.** Every package in the runtime lock installs from a prebuilt wheel, so nothing is compiled in the image. `pg_dump` for the backups is unaffected.
- **The image publish workflow runs one publish at a time and only moves `latest` to the tip of main.** Tests runs can finish out of order, and a late one could roll `latest` back onto an older image whose schema the newer one had already migrated past. Waiting publishes are queued rather than dropped, only the current tip of main is tagged `latest`, and every image's `sha-` tag and revision label now name the commit that was tested. A pull request from a fork whose branch is called `main` can no longer publish an image, and every workflow action is pinned to its release commit.
- **The legacy route paths are served by the same handlers as the current ones.** `/book/chapters/{asin}`, `/author/{asin}/books`, `/series` and `/series/{asin}/books` answer exactly as before; they are no longer separate copies of the handler. The OpenAPI schema is unchanged.

- **The chapter backfill no longer logs its `RESUME CURSOR` lines.** The refresh job's `RESUME CURSOR` line is unchanged.

### Removed
- **Unused leftovers.** Two route schema modules (search and narrators), a filtering shim and a few unused helpers in the cache and database layers are gone. None is reachable from the API.

## [2.2.14]

No endpoint, parameter, response field or status code changes, and there is no database migration. Only the chapter backfill script changes.

### Fixed
- **The chapter backfill starts again in the published image.** `python -m scripts.backfill_chapters` died at import with `StorageUnavailable: local storage needs the 'storage' extra (missing: aiosqlite)`. Since 2.2.4 the script imported its storage writers through the package, which checks for the SQLite driver, and the image only carries the Postgres one. It now imports them from the module that defines them, the way the rest of the app does. The 2.2.4 to 2.2.13 images cannot start the chapter backfill; the API, the seeder and the refresh job were not affected. A new test imports every script and the app with the SQLite driver hidden, which is what the image looks like.

## [2.2.13]

No endpoint, parameter or response field changes, and there is no database migration. One Audible answer changes how it is read: a series request answered with a null product is now an outage, so some requests move from 404 to 503. The transitions are listed in the entry below.

### Fixed
- **A request for a series that Audible answers with `"product": null` is now an outage, not a 404.** This is the same change 2.2.11 made for books. Audible answers a missing ASIN with a placeholder product, never a null one (probed live on 2026-10-05, no 404 and no null), so a null product is a malformed answer, not a series that does not exist. It used to read as the series being absent and answer 404; it now serves the stored copy when there is one, from the database and then from the cache, and otherwise answers 503 with `Retry-After`, like any other Audible failure. It applies only when the answer names its response groups; an answer that names none, or only one, is still read as a placeholder and is still a 404. The routes and transitions:
  - `GET /series/{asin}` with a stored or cached copy: 404 to 200, serving that copy. With `cache` left at its default a cached copy is served before Audible is asked at all, so only a request that gets past the cache sees the change.
  - `GET /series/{asin}` with nothing stored or cached: 404 to 503 with `Retry-After`.
  - `GET /series/search?name=` and the legacy `GET /series?name=` look each related series up the same way, so a related series whose answer is null now counts as unreachable and is skipped rather than skipped as absent, or is served from its stored copy when there is one. The status of the search does not change: the hosted search has always answered 404 `No series found` when no related series could be resolved and the database has no match either, and it still does.
  - `GET /series/books/{asin}` and the legacy `/series/{asin}/books` read the series' book list, not the series record, and are unchanged. The seeder's series expansion and the refresh jobs read the series' relationships directly and do not use this lookup, so they are unchanged.
  A response with no `product` key, or an empty product, is unchanged and is still a 404.

## [2.2.12]

No endpoint, parameter, response field or status code changes, and there is no database migration. Only the published API stack's deployment and one startup log line change.

### Changed
- **`docker-compose.yml` deploys again with `AUDIBLE_PROXY_URL` blank.** Since 1.24.0 the API stack refused to deploy without it. It is now optional: blank sends the API's Audible requests directly from the host. Setting it, ideally to a VPN exit such as the bundled `libex-vpn` sidecar, is still recommended so Audible never sees the address the API answers on, and a value that isn't an `http://` or `https://` proxy URL still stops the app from starting. Running with no proxy? Remove the `libex-vpn` service too, or with its keys blank it restarts in a loop. The seeder, backfill and refresh stacks still refuse to deploy without their own proxy.
- **Running without a proxy now logs a warning at startup.** The `Audible transport` line each worker writes at launch is a WARNING when requests go direct, reading "requests go to Audible directly from this host, no proxy", instead of INFO. A proxied deployment still logs it at INFO, unchanged. Anything that filters or alerts on log level will see the direct case at the higher level, once per worker.

## [2.2.11]

No endpoint, parameter or response field changes, and there is no database migration. One Audible answer changes how it is read: a single-ASIN product request answered with a null product is now an outage, so some requests move from 404 or from an empty 200 to 503. The routes and transitions are listed in the entry below.

### Fixed
- **A request for a single ASIN that Audible answers with `"product": null` is now an outage, not a 404.** Audible answers a missing ASIN with a placeholder product, never a null one (probed live across a known book, a title absent from another region, a made-up ASIN and an all-zero ASIN, on both the single and the batch path: a full product or a placeholder every time, no 404 and no null), so a null product is a malformed answer and is treated as an outage. This is a status change for that input. It used to read as the book not existing and answer 404; it now serves the stored copy when there is one and otherwise answers 503 with `Retry-After`, like any other Audible failure. It is not limited to `GET` of one book. Any route that hydrates books by ASIN sends Audible a single-product request when what it has to fetch is one distinct ASIN (not in the cache), and a chunk of one ASIN inside a larger list does the same: the last chunk when the count is one more than a multiple of 50. Where a stored or cached copy exists it is served, as for any Audible failure. Otherwise the transitions are:
  - `GET /book/{asin}` with nothing stored: 404 to 503 with `Retry-After`.
  - A bulk `GET /book` for one ASIN with nothing stored: 200 with the ASIN in `notFound` to 503 with `Retry-After`.
  - `GET /series/books/{asin}` and the legacy `/series/{asin}/books`, for a series that lists one book: 200 with an empty list to 503.
  - `GET /author/books/{asin}`, the legacy `/author/{asin}/books` and `GET /author/books?name=`, for an author whose catalog is one book: 200 with an empty list (marked incomplete) to 503.
  - `GET /search/quick-search` and `GET /{region}/quick-search/search`, when the suggestions are exactly one ASIN: 404 `No books found` to 503.
  - A one-ASIN chunk inside a larger bulk, author, series or search list: the ASIN is listed under `notFetched` instead of `notFound`, and the incomplete reason is `hydration-failed` instead of `hydration-not-found`; the rest of the list is served as before, with one exception. When no other chunk yielded a servable book (every other chunk was all stubs or placeholders) and nothing was cached, the failed one-ASIN chunk sends the whole request into the outage fallback. With nothing stored the whole request is a 503, and a bulk response loses its `notFound` and `placeholderRecords` while a series or author list loses its incomplete 200 with an empty list. With stored copies of any of the requested ASINs, those stored rows are served, including for ASINs Audible just answered with a stub.
  A response with no product at all, or an empty one, is unchanged, and a batch answered with `"products": null` was already an outage and is unchanged.

## [2.2.10]

No endpoint, parameter, shape or status code changes, and there is no database migration. A book whose content type, summary or image data is not what Audible normally sends is now served instead of failing.

### Fixed
- **A product's content type, description or summary that is not text no longer fails the whole book.** A value that is truthy and not a string (a number, a boolean, a list or an object) in `content_type`, `merchandising_summary` or `publisher_summary` used to raise and the book came back as an Audible outage. `contentType`, `description` and `summary` now come out empty, and the raw value is carried in `audibleExtras` under Audible's own key, so nothing Audible sent is lost and nothing already stored is replaced. A series whose `publisher_summary` is not text is handled the same way. A book that normalized before is published as before. A release date that is not text still fails the book, as before, so a stored copy is served rather than overwritten.
- **A book whose `product_images` cannot be read as sizes is now served with no image.** A value that is a string, a list, an object with no numeric size key, or an object whose largest size is not a string used to either fail the book or be served with an empty `imageUrl` and the raw value in `audibleExtras`. It is now served with `imageUrl` empty, the malformed value is left out of `audibleExtras`, and `extrasWithheld` records `"product_images": "unreadable"`. Leaving it out is what keeps a stored size map and a stored image: a stored copy is only ever added to, so the malformed value could not have replaced them, and nothing is lost that was not already unreadable. A book whose `product_images` was readable is published as before.

## [2.2.9]

No endpoint, parameter, response field or status code changes, and there is no database migration. A book whose list carries a null or malformed entry is now served instead of failing.

### Fixed
- **A null or malformed entry inside a product's lists no longer fails the whole book.** In `authors`, `narrators`, `relationships`, `category_ladders` and `plans`, an entry that is not an object is skipped, a name that is null or not a string drops that entry, and a non-string author ASIN reads as no ASIN. These used to raise and the book came back as an Audible outage. The raw list still reaches `audibleExtras` as Audible sent it. A list that is itself null or not a list still fails the book, as before, so a stored copy is served rather than overwritten. A book that normalized before is published as before, apart from the two cases in the next entry.
- **A genre whose name is only whitespace, or not a string, is no longer published.** A blank genre such as `"  "` is dropped; a name that is kept is published as sent. A plan name that is not a string is skipped the same way.

## [2.2.8]

No endpoint, parameter, response field or status code changes, and there is no database migration. A narrator with a blank name is no longer published.

### Fixed
- **A narrator whose name is only whitespace is no longer published as an empty name.** The name was tested before it was stripped, so `"   "` passed and came out as `""`. It is now stripped first, and an entry with no name left is dropped from `narrators`. The entry is not lost: the upstream list still reaches `audibleExtras` as Audible sent it.

## [2.2.7]

No endpoint, parameter, response field or status code changes, and there is no database migration. The chapter backfill script's concurrency check can no longer be skipped.

### Fixed
- **The chapter backfill's concurrency ceiling check now survives `python -O`.** The guard that keeps the backfill's ramp from widening past the Audible fan-out limit was an `assert`, which optimised mode strips. It is now an explicit check that raises a `RuntimeError` naming both values. Nothing changes unless the configuration is wrong.

## [2.2.6]

No endpoint, parameter, response field or status code changes, and there is no database migration. A failed read of the stored genre tree can no longer cause stored genres to be deleted.

### Fixed
- **A failed read of the stored genre tree no longer lets a partial Audible response prune it.** `GET /categories` refreshes a region's taxonomy from Audible, and prunes stored nodes Audible no longer lists only when the fetch is at least half the size of what is stored. A failed store read looked like an empty store, so any fetch, however truncated, cleared that bar and pruned. Pruning now needs a non-empty stored set that was actually read; otherwise the fetch is written additively, which is identical on a store that really is empty.
- **`GET /categories` no longer serves an empty list when the re-read after a refresh fails.** When nothing was stored before the refresh, the freshly fetched nodes are served instead; when something was, the previously stored set is served unchanged.

## [2.2.5]

No endpoint, parameter, response field or status code changes, and there is no database migration. A chapters response is now built for any scalar Audible sends.

### Fixed
- **A chapter listing with a scalar the model refuses no longer fails.** `GET /book/{asin}/chapters` and the chapter store write failed on a duration or offset that was null, a non-numeric string, a fractional float, an object or list, or an int thousands of digits long, and on a non-string title or an `isAccurate` that is not a boolean. Such a value now reads as the field's default (0, `""`, `false`) and the raw value is kept in `audibleExtras` under Audible's own key; one too wide to render is nulled there and counted in `extrasWithheld`. Every value that was accepted before is published exactly as before. The other chapters in the listing are unaffected.

## [2.2.4]

No endpoint, parameter, response shape, field or status code changes, and there is no database migration. Libex now records when Audible last answered for a book, series, author or chapter listing in columns that 2.2.0 added and left empty.

### Changed
- **The `confirmed_at` columns start filling.** A book's `confirmed_at` is stamped when its product is fetched from Audible, a series' when its profile is fetched, and an author's when its profile is fetched (including when an author's name is looked up for their books). A series or author that a book only names is not stamped. A book's `chapters_confirmed_at` is stamped when Audible answers for its chapters with a listing, and when the seeder or the chapters backfill asks and Audible answers with a 404 or with no chapter listing. A permanent refusal such as a 400 is not stamped. The stamp never moves backwards. Nothing reads these columns yet and no response carries them.
- **Rows stored before this release stay unstamped** until Audible is asked about them again; nothing is backfilled.
- **A `GET /book/{asin}/chapters` that Audible answers with a 404 does not stamp the book.** Only a chapters listing does. The no-chapters answers recorded are the ones the seeder and the backfill get.

## [2.2.3]

No endpoint, parameter, response shape, field or status code moved, and the application behaves exactly as before. This release corrects the operator script's runbook and nothing else; there is no database migration.

### Fixed
- **The repair script's runbook no longer sends its list and backup to a directory the container cannot write.** It told operators to write them under `/data/`, which the container user cannot write to, so `plan` failed with a permission error. The runbook now has `plan` write to `/tmp` inside the API container and copy the list out, and has `run` and `restore` use a one-off container with a writable host directory mounted at `/work`, attached to the borrowed VPN's network and to the `libex-db` network.

## [2.2.2]

No endpoint, parameter, response shape, field or status code moved. This release adds a database migration that makes two operations on series faster, and nothing else.

### Fixed
- **Reading the books of a series, and deleting a series, no longer scan the whole series-to-book link table.** Since 2.2.0 every index on that table started with the book, so finding the books of one series, and the cleanup of a series' links when the series is deleted, had to read every row. A new index on the series fixes both. Measured on a copy holding 744,000 links, the books of a series came back in 3 ms instead of 89 ms, and deleting a series with its links took 2 ms instead of 170 ms. The responses are the same; they arrive sooner.

### Operators
- **The API container runs a migration at startup, and writes to the series links queue while it runs.** It builds the index in one step, which took about 4.5 seconds on those 744,000 links and will take longer on a larger table. For those seconds anything that writes a book's series links, such as the seeder or a fetch that stores a book, waits for the build and then carries on. Reads are not blocked. If a long-held lock keeps the build waiting beyond 5 seconds, the API container's start fails and Docker retries it. The API starts serving once the migration is done, so expect startup to take that much longer on this one deploy. Running the migration again against a database that already has the index is harmless.

## [2.2.1]

No endpoint, parameter, response shape, field or status code moved, and the application behaves exactly as before. This release adds an operator script and nothing else; there is no database migration.

### Added
- **An operator script repairs books that picked up another marketplace's data before 2.2.0.** Until 2.2.0, books were keyed by ASIN alone, so when an ISBN-10 ASIN existed in more than one region, the second marketplace's answer was merged into the first-stored row, which kept its own region but gained the other region's authors, series and values. Nothing in such a row says which values came from where, so the script replaces each affected book with a fresh answer from the region the row names, instead of merging. That is a deliberate, scoped exception to Libex never accepting less data, and it applies only to the books `plan` selects: roughly ten thousand ISBN-10 books. Run it from the API image with `python -m scripts.repair_region_pollution <mode>`:
  - `plan` is read-only. It writes a frozen, checksummed list of `(asin, region)` pairs and prints the counts, including any affected books outside the ISBN-10 shape, which it reports and never touches. It refuses to overwrite an existing list.
  - `run --list <list> --backup <file>` repairs the listed books one at a time. Each book's old state is written to the backup file, as JSONL and synced to disk, before the book is deleted, and the delete and the rewrite are one transaction per book. Once that transaction commits, a second record marks the book as replaced; resume, `--pair` and `restore` count only marked books, so a failure between the two steps never skips a book that is still polluted or repeats one already repaired, and a replacement that committed without its marker is marked on the next start. A book's primary-record marker and creation time are kept, and the cached copies of that book and its chapters are dropped afterwards. A book Audible does not answer for, or answers with a placeholder, is left as it was; an outage, throttling response or malformed chapters answer stops the run with the cursor held at that book. If Audible's answer carries fewer authors or series than the row held, the links that were already the book's own marketplace's (authors and series of its own region) are put back, so they are not lost; foreign links are the pollution and are not. Narrator and genre links are not put back, because nothing says which marketplace they came from, so they are exactly what Audible returned. `--dry-run` fetches and writes nothing, `--limit` and `--resume-from` run it in batches, and `--pair ASIN:region` repairs one listed pair. A stop finishes the book in flight and prints a resume cursor. Only once every book in the list has a marked replacement does it also delete the few series-to-author links whose author belongs to a different marketplace than the series (16 at the last count); a list with unrepaired books defers them, and a stop or a dry run skips them. Each is backed up first and checked again just before it is deleted, and those links are not re-created from Audible, so a series loses that author link.
  - `restore --backup <file>` puts back the first backed-up state of each replaced book, one transaction per book, and then every backed-up series-to-author link.
  - Requests run one at a time with a random 0.7 to 2.0 second pause before each, which the environment can only lengthen. The run refuses to start unless `AUDIBLE_PROXY_URL` names a proxy exit whose hostname contains `repair`, `refresh` or `backfill`; it refuses the API's exit, the seeder's exit and direct egress. It is meant to borrow the corpus refresh or chapter backfill exit, so that job must be stopped first and the script run as a one-off container on that job's network. `plan` and `restore` make no Audible request and need no proxy.
  - It changes nothing until an operator runs it. An operator who does not run the script sees no difference from this release.

## [2.2.0]

Books, series and chapters are now stored once per marketplace instead of once per ASIN, which comes with a database migration, a stricter startup and a few changes to what the `/db` routes return when the same ASIN is stored under more than one region. Operators must read the migration and startup notes below before deploying. Existing fields, status codes and parameters are otherwise unchanged; the additions are the `region` parameter on three routes and one field on `/db/stats`.

### Added
- **`GET /db/book/{asin}`, `GET /db/book/{asin}/chapters` and `GET /db/series/{asin}` take an optional `region`.** With it, you get that marketplace's record; an invalid region is a `400`, and a region the ASIN was never stored under is a `404` with `code: "not_in_libex"`. Without it, you get the record stored first for the ASIN, which is the same one every time. Before, a `region` sent to these routes was ignored and you got whatever single record the ASIN had.
- **`GET /db/stats` has `distinctBookAsins`.** It counts the ASINs among the stored books. `books` now counts stored records, one per ASIN and region, so it can exceed `distinctBookAsins` once a book is stored under more than one region. Today the two are equal, because no ASIN is stored under two regions yet; scoped to one `region` they are always equal.

### Changed
- **A book, a series and a book's chapters are stored per ASIN and region.** The same ASIN returned by two marketplaces, which is what ISBN-style ASINs do, is now two records, each with its own authors, narrators, genres, series links and chapters. Until now the second marketplace's response was merged into the record the first one had created, which kept the first marketplace's region. The stored corpus will grow as books are fetched for more regions, and `books` in `/db/stats` counts those records, not distinct ASINs.
- **`/db` lists that take no `region` return one record per ASIN, the one stored first.** Libex marks that row when it stores it, so the lists stay as fast as before the keys changed. Filters are tested against that record, so a book whose first-stored record fails a filter that another region's record would pass is not listed; pass `region` to get that marketplace's records instead. The series-books, narrator-books, plan, VVAB, new-releases and coming-soon lists, and the book search, all work this way.
- **The `/db` SKU routes return every stored variant.** A SKU group returns every stored variant, ordered by region and then ASIN, so a variant stored under two regions appears twice and the order is now fixed. `GET /db/author/{asin}/books` is unchanged: without `book_region` it returns every stored book linked to the author, as before, and `book_region` is an optional filter that narrows it to one marketplace.
- **`seriesRegionUnknown` on a region-scoped `/db/stats` is always `0`.** A series now always has a region, so none falls out of the per-region totals. The field is kept for compatibility and is always `0`.
- **The seeder works per region.** It decides whether a book, series or chapter listing is already stored by looking at the region it is seeding, so a book held for `us` is fetched again for `uk`.
- **The API container refuses to start if the database migration fails.** It exits with the migration's status and serves nothing against a schema that is not current, where it used to log the failure and carry on. Under a restart policy that is a restart loop until the migration succeeds or the previous image is put back. Only the API container migrates now: the seeder, backfill, refresh and other operator scripts started from the same image no longer run it, so deploy the API first.
- **`REFRESH_RESUME_FROM` and `--resume-from` take `ASIN:region`.** The refresh's `RESUME CURSOR` log line now prints that pair, because a book is identified by both. A bare ASIN is refused with an error rather than guessed at. The chapters backfill logs its cursor the same way.
- **The migration needs the database prepared first.** Prepare it with `python -m scripts.region_keys`, using the 2.1.2 image or newer, while the 2.1.x API is still running. The order is `expand`, `backfill`, `index`, `verify`; then, in the maintenance window, stop every writer, take a backup, run `finalize`, deploy 2.2.0, start the writers, and only then run `validate`, which exists only from 2.2.0. On a database that holds any rows, the migration checks that preparation and stops with a list of what is missing, changing nothing, rather than repairing it. The one exception is `genre_book_region_index`, a non-unique, wider index on the genre links that the migration swaps in for the old one: if it is missing, the migration builds it itself inside the window as a plain build, about 80 seconds on roughly 10.6 million rows, with writers stopped. The 2.1.2 `index` mode does not build it. Running 2.2.0's `index` from a one-off container before the window builds it online and avoids the in-window build; otherwise the migration builds it. A database with no rows, such as a new install, needs nothing and builds everything itself.
- **`validate` checks the new foreign keys after the migration.** The migration adds its seven composite foreign keys without checking existing rows so it stays short. Afterwards run `python -m scripts.region_keys validate` from 2.2.0, or `ALTER TABLE <table> VALIDATE CONSTRAINT <name>` for each (`tracks_asin_region_fkey` and the `*_book_asin_book_region_fkey` and `*_series_asin_series_region_fkey` keys on the link tables), which does not block reads or writes. Rolling back refuses once any ASIN is stored under more than one region, and deletes nothing.
- **New columns and a table are created and not used yet.** `confirmed_at` on books, series and authors, `chapters_confirmed_at` on books, and a `walk_results` table. They are empty, nothing reads or writes them, and no response carries them. `is_primary` on books and series is used: it marks the first-stored row of an ASIN, and the migration adds it as a catalog-only change with every existing row marked, so it takes no time on a large table.

### Fixed
- **A request for one region is no longer answered from another region's stored copy during an Audible outage.** The stored-copy fallbacks for a book (single and bulk), its chapters, a series and a series search now read only the requested region's record. Before, a `uk` request that Audible could not answer could come back with the copy stored for another region. With nothing stored for that region it now falls through to the cache and then to the `503` described in 2.0.0.
- **A book's link to a series is kept when Audible names the series without its name or title.** A series entry on a book that carried an ASIN and a position but no name or title used to lose its link to the book, and its position, even when that series was already stored. The link and position are now stored whenever the series is stored for that region. An entry that names a series not stored for that region still makes no link and writes nothing else; the rest of the book is stored as before.

## [2.1.2]

No endpoint, parameter, response shape, field or status code moved, and the application behaves exactly as before. This release adds an operator script and nothing else; there is no database migration.

### Added
- **An operator script prepares the database for region-aware keys.** Books and series are identified by ASIN and region, but the stored link tables point at the ASIN alone. `scripts/region_keys.py` does the slow, data-proportional part of widening that, against the running service, so the schema revision that adopts the new keys does not have to rewrite every link row while the API is down. Run it from the API image, one mode at a time, with `python -m scripts.region_keys <mode>`:
  - `expand` adds nullable region columns to the link tables (`author_book`, `book_narrator`, `book_genre`, `book_series`, `series_author`) and to `tracks`. It waits for its lock under a timeout and retries, so it does not queue behind a long reader and stall other queries.
  - `backfill` fills those columns in batches, one commit per batch. It is safe to stop and run again: what is left to do is read from the data, not from a saved position. When every column is filled it runs `ANALYZE` on each table it touched, so the planner has fresh statistics; that does not take an exclusive lock, and `finalize` does the same through its catch-up. Rows the running app inserts meanwhile arrive without a region and are picked up later by `finalize`.
  - `index` builds the region-aware unique indexes on the link tables and `tracks` without blocking writes, checks each is valid afterwards, and rebuilds one that a failed build left invalid. The running application is unaffected: it leaves the new columns NULL there, and NULLs never conflict.
  - `verify` is a read-only readiness report and exits `1` unless the database is ready. `--pre-window` relaxes that to columns present and the `index` indexes valid.
  - `finalize` is for the maintenance window only and refuses to run without `--i-have-stopped-writers`. It catches up the backfill, builds the two unique indexes on `books` and `series` (`uq_books_asin_region`, `uq_series_asin_region`), makes the columns `NOT NULL`, and aborts if any row count changed or any NULL remains. Those two indexes are not built earlier because, while they exist, this release's upserts (`ON CONFLICT (asin)`) raise instead of merging when two first inserts of the same title land at once.
  - `unfinalize` is the rollback, also behind `--i-have-stopped-writers`. It drops `NOT NULL` on exactly the columns `finalize` set and drops the two indexes `finalize` built, so this release's application can run again; the columns, their values and the `index` indexes stay, and `finalize` can be run again later.
  - **`finalize` is a one-way door for the running application.** After it, this release's writer fails: it inserts link rows, new tracks and series without a region, and it upserts books and series against an index that is no longer the only unique key. The application must stay stopped until the schema revision that adopts the new keys is deployed, or `unfinalize` is run. To roll back: stop every writer, run `python -m scripts.region_keys unfinalize --i-have-stopped-writers`, then start the previous version. That works only until the schema revision has run; after that, use the revision's downgrade.
  - Only one run at a time is allowed (a database advisory lock); a second exits `1` with a message. The script only works on Postgres and exits `2` on any other database. It exits `3` if stopped by a signal, including a stop that arrives while it waits to retry a lock. Its failure log lines carry the error type and SQLSTATE, never the database's error text.
  - Through `expand`, `backfill` and `index` nothing in the application depends on the new columns, and an operator who does not run the script sees no difference from this release.

## [2.1.1]

Only the text of the API description on `/docs` and `/redoc` changed. No endpoint, parameter, response shape, field or status code moved.

### Changed
- **The `/docs` and `/redoc` description folds its long sections.** Response headers (with "What a response actually tells you" inside it), Audible outages and Caching are now click-to-open sections, closed until opened. The one-line intro stays visible, and so does the migration notice when one is shown. The text of each section is unchanged.

## [2.1.0]

Additive: new fields on the chapters and series responses, and one database migration. No existing field, status code or parameter changed.

### Added
- **Chapter responses now carry what Audible sends beyond the chapter list.** `GET /book/{asin}/chapters` (and its `/db` counterpart) gains `contentReference` and `contentUrl`, Audible's own content reference and content URL groups for the book, passed through as Audible sent them, and `audibleExtras`, which gathers every other key Audible sent with the chapter data under the level it arrived at (`response`, `contentMetadata`, `chapterInfo`). Each is `null` when Audible sent nothing for it, and a level inside `audibleExtras` appears only when it had something. The one thing left out is `response_groups`, which Audible echoes back from the request and which says nothing about the book. Chapters stored before this release do not have these until the book's chapters are fetched from Audible again, so the `/db` route shows `null` for them until then.
- **Sub-chapters now appear.** Where Audible nests chapters under a chapter, each chapter now carries them in its own `chapters` list, nested up to 32 levels. Until now they were dropped, so a book with parts and chapters inside the parts showed only the parts. A chapter also gains its own `audibleExtras` for any key on it that the existing fields do not cover. Both are `null` on a chapter where Audible sent neither, so a flat chapter list looks as it did. Sub-chapters are normalized to 32 levels; anything nested deeper is kept as Audible sent it in that chapter's `audibleExtras`, not dropped.
- **Chapter responses carry `extrasWithheld`, and what they carry is cleaned and bounded the way a book's extras are.** Audible's data is stored and served even when it is malformed, instead of failing the request. NUL characters (in chapter titles too) are stripped, numbers that cannot be stored (non-finite or too large) become `null`, and each of `contentReference`, `contentUrl`, the response-level `audibleExtras` and each chapter's own `audibleExtras` is held to 64 KB and 32 levels of nesting. `extrasWithheld` says what was changed or left out: counts of what was cleaned under `sanitized`, the reason a whole part was withheld (`contentReference`, `contentUrl`, `audibleExtras`), a count per reason of chapters whose own `audibleExtras` were withheld under `chapterExtras`, and a count of sub-chapter lists cut at the depth limit under `subChapters`. It is `null` when nothing was cleaned or withheld. A part over a limit is absent, not truncated, so `extrasWithheld` is the place to see that something is missing. A value Audible sends in an unexpected form, such as a content reference that is a list rather than an object, is carried in `audibleExtras` under its own key. Before, a chapters response with such data could fail to be saved, so the book had no stored chapters.
- **Series responses now carry `audibleExtras` and `extrasWithheld`.** They appear on `GET /series/{asin}`, on each result of the series search, and on the same series when it is served from Libex's own store. `audibleExtras` holds every key of Audible's series record beyond its ASIN, title and summary, built the way a book's is; `extrasWithheld` records anything that had to be left out of it and why. Both are `null` when there is nothing to carry.
- **Series extras are stored, so they survive an Audible outage.** When Libex answers a series from its own copy because Audible cannot be reached, the extras come from what was stored on the last successful fetch. A series stored before this release has none until it is fetched again, and a series learned only through a book's relationships carries none until its own profile is fetched.

### Changed
- **Operators must run a database migration.** This release adds two columns to the series table (`audible_extras` and `extras_withheld`, both nullable). The container runs `alembic upgrade head` on start, so deploying the new image applies it; if the migration fails the app still starts, logs it, and the series routes will error when they read the missing columns, so check the startup log.
- **Series search finds series the same way as before.** It still searches Audible by title and takes the first ten matches' series; only where that code lives has changed. Results are unchanged apart from the new fields above.

## [2.0.0]

**MAJOR.** An Audible outage used to come back as a `404`, the same status as "this does not exist". It is now a `503`. That changes a status code callers could observe, so it is a breaking release, and the first MAJOR. Bulk `GET /book` also gains a `notFetched` list and narrows what `notFound` means, described below. Everything else in the published shape is unchanged or only added to.

### Changed
- **Every Audible outage is now `503`, not `404`.** When Libex could not reach Audible and had no stored or cached copy to answer from, the response is `503` with `Retry-After: 30` and `Cache-Control: no-store`. The body is `{"error": ..., "status_code": 503, "code": "upstream_unavailable", "retryAfter": 30}`; `retryAfter` is the same number of seconds as the header and appears only on `503` bodies. Before, the same situation was a `404` carrying `code: "upstream_unavailable"` (since 1.27.0), which a client that reads only the status could not tell from a missing record. A `404` now always means Audible or Libex's own store was asked and has no such record; retrying a `404` will not change it, retrying a `503` should.
- **The `503` applies to every route that calls Audible, not only to a failed first page.** It covers single-book, chapters, series and author lookups, searches, narrators, new releases, coming soon and categories, and bulk `GET /book`. It also covers a total failure partway through a multi-step route: `GET /author/books?name=` when fetching the full details of the books it found fails outright, `GET /author/books/{asin}` when either its walk through the author's catalogue or the fetching of the books' details fails outright, and the series books routes when the book details cannot be fetched. A response that is only partly short is not an error: it stays `200` with `X-Libex-Complete: false` and the reason in `X-Libex-Incomplete-Reason`, as before.
- **The `404` that `GET /author/books?name=` gave for an Audible outage on the first page, noted as unchanged in 1.28.0, is now `503`.** The 1.28.0 entry said that route still answered `404` for it; that no longer holds.
- **Bulk `GET /book` now separates ASINs Audible confirmed absent from ASINs Libex could not look up.** `notFound` used to hold both. It now holds only the ASINs Audible confirmed it has no record of. A new `notFetched` field holds the ASINs Libex could not look up because Audible was unreachable and neither the stored copy nor the cache had them. If your code reads `notFound` as "worth retrying later" or as "treat as missing for now", it must now look at `notFetched` for the retryable ones; an ASIN left in `notFound` will not resolve on retry. `books`, `notFound`, `placeholderRecords` and `notFetched` never share an ASIN, and the ASINs in each are given as you sent them, in request order. If Audible is unreachable and nothing at all can be served, the request is the `503` described above rather than a `404`.

### Added
- **`notFetched` on the bulk `GET /book` response.** It is always present and is an empty list when nothing failed to be fetched. When it is not empty, `X-Libex-Complete` is `false` and `X-Libex-Incomplete-Reason` is `hydration-failed`, as it already was for an ASIN a failed chunk left uncovered.
- **The `503` is documented in the OpenAPI schema** on the routes that can return it, including the `Retry-After` header.

### Fixed
- **The `/docs` description of `X-Libex-Incomplete-Reason` no longer says `discovery-incomplete` is never emitted.** `GET /author/books?name=` has emitted it since 1.28.0, when its walk through Audible's results stops early. The description now says so.

## [1.28.1]

No endpoint, parameter, response shape, field or status code moved. The code that fetches and normalizes Audible book, chapter and series records now lives in the embeddable core library; the output is unchanged.

### Changed
- **The malformed-author-ASIN warning no longer logs unsafe values verbatim.** Until now it wrote three fields raw: the book's ASIN, the malformed author ASIN and the author's name, all straight from Audible's response. Now the book's ASIN is logged as `REDACTED` unless it is a well-formed ASIN, and the malformed author ASIN and the author name are logged as-is only if they are short catalogue text (letters, numbers, punctuation and spaces in any script, no `;` or `=`, at most 64 characters), otherwise `REDACTED`. The other warnings that name an ASIN from an Audible response log it as `REDACTED` unless it is well-formed. This affects only what operators see in logs.

## [1.28.0]

### Added
- **`GET /author/books?name=` now says when its list is incomplete.** The response is still `200` with the bare list of books, but it now carries `X-Libex-Complete`. It is `false` when the walk through Audible's results stopped before it could confirm it reached the end (a later page failed, Libex hit its page cap, or Audible's results stopped advancing at about 500), or when fewer books came back with full details than the walk found. In either case `X-Libex-Incomplete-Reason` gives the reason (`discovery-incomplete` for the walk, or the hydration reason for the details), and `Cache-Control: no-store` is set so no cache holds the short list for everyone. `X-Libex-Complete` is `true` only when the walk finished and every book it found came back with full details. Before, a walk cut short returned the truncated list with nothing to tell you it was truncated.

### Fixed
- **An Audible outage on the first page of a by-name lookup is now reported as an outage, not as an author with no books.** The route previously treated a failed first page as an empty catalogue. It still answers `404` on this route, with the upstream failure's message rather than a "no books found" one, and the error body now carries `code: "upstream_unavailable"`, so it can be told apart from an author Audible has no books for. A failure on a later page is not an error: it ends the walk and the books gathered so far are returned, marked incomplete as described above.
- **The background seeder no longer marks an author as done after a walk that stopped on a temporary failure.** A failed page leaves the author to be retried next cycle, so the rest of their catalogue is not skipped for good. An author whose walk ended at Audible's result plateau or the page cap is still marked done, since a retry would stop in the same place.

## [1.27.0]

### Added
- **Every error response now carries a `code` field saying why the request failed.** The body keeps `error` and `status_code` exactly as before and gains `code` beside them, so a client that reads only the old two fields sees no difference. Status codes are unchanged, including 404 for an invalid ASIN and 400 for an invalid region. The values are `not_in_libex` (Libex's own store has no record: the `/db` routes and `/book/sku`), `not_on_audible` (Audible has no record), `withheld` (Audible answered but Libex deliberately does not return it), `upstream_unavailable` (Libex could not find out right now; try again later) and `invalid_request` (a malformed ASIN, region or parameter).
- **A single `GET /book/{asin}` for an ASIN Audible answered with only a placeholder record now returns `code: "withheld"`.** It is still a 404, as before. Until now it was indistinguishable from an ASIN Audible has never heard of.
- **An Audible outage that surfaces as a 404 now returns `code: "upstream_unavailable"`.** Those 404s used to read the same as a genuine miss. The status is unchanged; the code is what tells them apart.
- **The OpenAPI schema now documents the error body and its `code` values** on the routes that return it.

### Fixed
- **`GET /new-releases` and `GET /coming-soon` no longer turn a successful Audible scan into a 404 when Libex's own storage step fails.** If the scan found books but saving them or caching the result failed, the endpoints used to return nothing, which surfaced as "No new releases found" or "No upcoming releases found". They now log the failure and return the books that were found. A failed scan itself is still a 404, now with `code: "upstream_unavailable"`; a scan that genuinely finds nothing is still a 404 with `code: "not_on_audible"`.
- **`GET /categories` no longer returns an empty or wrongly labelled result around a failed taxonomy fetch.** When Audible cannot be reached and nothing is stored for the region, the 404 now carries `code: "upstream_unavailable"`. When Audible answers but saving the taxonomy fails and nothing is stored, the freshly fetched categories are returned instead of a 404. Where categories are already stored, they are served as before.

FastAPI's own validation (422) and unknown-route (`detail`) bodies are unchanged and carry no `code`. Neither does the body of an unhandled 500.

## [1.26.1]

### Changed
- **Libex no longer describes itself as a drop-in AudiMeta replacement.** Its response shapes started from AudiMeta's and have since grown past them, so some endpoints, parameters and fields differ. The README now lists the known differences in its migration section. Nothing on the wire changed: no endpoint, parameter, field, status code or response shape moved, and the promise that fields and shapes are only ever added to, never removed or altered, stands exactly as before.

## [1.26.0]

### Added
- **Bulk `GET /book` now returns `placeholderRecords`, a list of the requested ASINs for which Audible sent a placeholder record.** A placeholder is a titled record carrying Audible's 2200-01-01 publication date, which has been seen standing in for a series parent. Libex still leaves these out of `books`, as before. The field is always present, an empty list when there are none, and lists ASINs as you sent them, in request order, computed before any filter is applied. `books`, `notFound` and `placeholderRecords` never share an ASIN. Only an ASIN Audible actually answered for can be listed here. One served from Libex's stored copy comes back in `books` as usual; one in a chunk that failed or was given up on, with no stored copy to cover it, lands in `notFound`. If no requested ASIN could be served at all, the request returns 404 as before.

### Changed
- **`notFound` no longer contains placeholder records.** Until now they were listed there, which says Audible could not resolve the ASIN, and that was untrue for them: Audible had a record and Libex chose not to serve it. They now appear only in `placeholderRecords`. A hollow, titleless stub, which is what Audible sends for an ASIN it has no record of, still goes in `notFound`, whatever date it carries. `notFound` keeps its type and its position in the response. Its description now also says it can hold ASINs Libex could not fetch in this request and had no stored copy of; `X-Libex-Incomplete-Reason` tells those apart. The `X-Libex-*` headers are unchanged, and a placeholder still reads as `hydration-not-found` with `X-Libex-Complete: false`. The docs now use "placeholder" only for the date-stamped record and "hollow, titleless stub" for the empty response.

## [1.25.0]

### Added
- **Libex now gzip-compresses responses when a caller sends `Accept-Encoding: gzip`, for any body of 1000 bytes or more.** A smaller body is left uncompressed, since compressing it costs more than it saves. This changes nothing about what a response contains — decoding a compressed body reproduces byte-for-byte what Libex has always sent, same status code, same shape, same fields. A caller that never sends `Accept-Encoding: gzip` sees no difference except a `Vary: Accept-Encoding` header on any response at or above that size, present whether or not gzip was requested, so a cache sitting in front of Libex knows the compressed and uncompressed versions of a response are different bytes for the same URL. Hosted libexdb.com already sits behind a CDN that compresses on the way out to callers, so the practical benefit there is the CDN's own fetch from the origin; the direct win is for anyone running Libex without something like that in front of it.

## [1.24.1]

No endpoint, parameter, response shape, field or status code moved.

### Fixed
- **Updated urllib3 to 2.8.0 to close three published advisories.** They
  cover an HTTPS proxy being handed the wrong TLS configuration, a chunked
  Deflate response that could spin forever, and a chunk-size line that was
  buffered without a limit. Libex only reaches urllib3 through the HTTP
  client that ships logs; Audible requests go through a different client and
  never touch it. The image's pinned dependencies are the only thing that
  changed.

## [1.24.0]

No endpoint, parameter, response shape, field or status code moved — every
change here is to how the published stacks reach Audible and reach each
other.

### Added
- **Chapter backfill and corpus refresh now ship as published stacks,
  `docker-compose.backfill.yml` and `docker-compose.refresh.yml`, instead of
  a `docker run` recipe copied out of a docstring.** Neither script's own
  behavior changed — `scripts/backfill_chapters.py` and
  `scripts/refresh_corpus.py` do exactly what they did before — but starting
  either meant hand-assembling the network, environment and stop-grace
  arguments yourself. Each new file wires that up: its own required proxy
  variable (`BACKFILL_PROXY_URL`, `REFRESH_PROXY_URL`), its own egress
  network, and the stop-grace period and fixed `LOG_LEVEL=INFO` each script
  already depended on (610s for refresh, above two of its 300s write drains
  landing back to back; 300s for backfill, above one book's 290s worst case
  across Audible retries, a fresh connection and its four statements). The
  refresh stack ships with `--dry-run` active; the real command is the line
  commented out directly below it in the same file.

- **Backups move out of `docker-compose.yml` into their own stack,
  `docker-compose.backup.yml`.** The capability itself is unchanged from
  [1.21.0] — the schedule, retention, FTPS destination and the two timeouts
  all work the same way — only where it is declared moves. It keeps its own
  two volumes, the spool and the FTPS certificate mount, and stays off any
  VPN, because it never talks to Audible — only Postgres and whatever
  destination it is configured to reach.

- **Every stack that talks to Audible now bundles an example VPN sidecar** —
  `libex-vpn`, `libex-seeder-vpn`, `libex-backfill-vpn` and
  `libex-refresh-vpn`, one `gluetun:v3` container per stack, on that stack's
  own egress network, configured from a WireGuard config's six values
  (`API_WG_*`, `SEEDER_WG_*`, `BACKFILL_WG_*`, `REFRESH_WG_*` in
  `.env.example`, all blank by default). None of it is published, has a
  port, or runs privileged. It is a working example, not a requirement:
  remove the sidecar service from a stack and that stack's own proxy
  variable still accepts any `http://` or `https://` proxy reachable on its
  egress network, bundled or brought your own.

- **Libex logs which way its own Audible traffic is leaving, once per
  worker, at startup.** One INFO line names the transport mode (`proxy` or
  `direct`) and, for a proxy, its host — never the URL itself, since that
  can carry embedded credentials. This changes nothing about what leaves,
  only whether it is stated: a deployment that runs outside the published
  stacks and leaves `AUDIBLE_PROXY_URL` blank still goes direct exactly as
  before, and now says so on every startup.

### Changed
- **`docker-compose.yml` now refuses to deploy with a blank
  `AUDIBLE_PROXY_URL`.** Every other published stack that reaches Audible
  already required its own proxy variable; this one alone defaulted to
  blank and went direct. It now fails at `docker compose up` (or `config`)
  with a message naming the variable, before any container starts, the same
  way the seeder, backfill and refresh stacks already do. **This is a
  breaking change for an existing deployment that has never set the
  variable** — redeploying the published file unmodified now stops rather
  than running. Nothing changes in code: direct egress is still reachable
  with an explicit opt-in, so a deployment that departs from the published
  files and wants to run unproxied still can.

- **The seeder stack no longer shares the API stack's `default` network.**
  It moves to its own `libex-seeder-egress` network, alongside its bundled
  `libex-seeder-vpn` sidecar, and off `default` entirely — it never needed
  the API's own network, only `libex-db` to reach Postgres and an exit for
  Audible.

- **A relative `LOGS_PATH` now resolves next to whichever stack's own
  compose file sets it, not next to `docker-compose.yml` specifically.**
  With backup, backfill and refresh now their own stacks, the previous
  default behavior — the API and backup writing into the same `./logs`
  directory because both were declared in one file — no longer holds.
  Sharing one `libex.log` across stacks is still safe and still supported;
  it now takes setting the same absolute `LOGS_PATH` in each stack's
  environment, which `.env.example` spells out. The seeder stack gains a
  `LOGS_PATH` mount for the first time — it previously wrote its log file
  inside the container only, gone the next time the container was
  recreated. It now persists to the host the same way every other stack's
  does.

### Upgrade
An existing deployment needs the following, once each:

1. **Set `AUDIBLE_PROXY_URL`** to a working proxy, or fill in the six
   `API_WG_*` values to use the bundled `libex-vpn` example sidecar.
   `docker compose up` refuses to start `docker-compose.yml` until one of
   these is done.
2. **Redeploy the seeder** with `SEEDER_PROXY_URL` pointing at its bundled
   sidecar, `http://libex-seeder-vpn:8888`, or at your own exit as before.
3. **Remove the orphaned old backup container before deploying the new
   stack.** `docker rm -f libex-backup`, or redeploy `docker-compose.yml`
   with `--remove-orphans`, then deploy `docker-compose.backup.yml`
   separately. Both declare a container named `libex-backup`, and Docker
   refuses to start the new one while the old one still exists.
4. **The old `libex-backup-spool` and `libex-backup-ca` volumes are scratch
   and safe to remove** once the new backup stack is up, unless a
   certificate was placed directly in the CA volume rather than mounted
   through `BACKUP_FTPS_CA_PATH`.
5. **A relative `LOGS_PATH` now resolves per stack rather than being shared
   automatically.** If you rely on the API and backup writing to one shared
   log file, set the same absolute `LOGS_PATH` in both stacks' environments
   — a relative default no longer lands them in the same directory now that
   they are declared in separate files.

## [1.23.1]

### Security
- **The author-books page-walk no longer sends a constant `page_load_id`
  value inside the continuation token it mints for jumping straight to an
  arbitrary page.** The field is part of the token Audible's own client
  sends, but a real captured value, a fabricated one, and omitting the
  field entirely all returned byte-identical pages, so it carried no
  information the endpoint used — only a fixed string, identical on every
  request from every exit, sitting inside a base64 blob where nothing else
  distinguishes one caller's traffic from another's. It is now omitted
  outright rather than filled with a constant. Nothing about which pages
  are returned, how many, or in what order changes.

## [1.23.0]

### Added
- **Books now carry the rest of what Audible sends, not just the quarter of
  it Libex had fields for.** Eight keys are added to every book object;
  nothing existing moved, changed shape or went away. `numRatings` and
  `numReviews` are the two most callers will want — Libex has always
  returned an average rating with no way to tell 4.8 out of three ratings
  from 4.8 out of two hundred thousand. `publicationName` and
  `publicationDatetime` place a periodical or podcast episode in its
  publication, the second as the full instant Audible sends rather than the
  bare calendar date `releaseDate` carries. `extendedProductDescription` is
  Audible's long-form description with its markup left intact, where
  `description` and `summary` are flattened to plain text; it is upstream
  HTML that Libex neither validates nor rewrites, so encode it on output.
  `productState` is Audible's own state string for the product, passed
  through as sent — match it as an opaque string, because the vocabulary is
  Audible's and can grow without notice.

- **`audibleExtras` carries every remaining top-level key of Audible's
  response for a product, verbatim.** It is a catch-all rather than a list
  of named fields on purpose: a key Audible invents next month arrives in it
  on its own, instead of disappearing between the fetch and the response
  with nothing recording it was ever there. Nothing inside it is ever lifted
  to the top level of the book object, so an upstream key called `asin`
  cannot collide with the field of that name — it stays nested and is read
  there. It is unvalidated upstream data: values include URLs and markup,
  Libex neither checks nor rewrites them, and a URL found in it has not been
  vetted by anyone. It is tri-state: `{}` means Audible sent nothing beyond
  the named fields, an object is content, and `null` means no extras were
  available on whichever path answered the request — which is not one
  circumstance but several, and leads directly to the next point. Books
  stored before this release read `null` until a request for them reaches
  Audible, and the seeder does not revisit titles that have already
  released, so the corpus fills in over a refresh pass rather than on
  upgrade.

- **What `audibleExtras` holds depends on how the response was served, and
  there are three answers rather than one.** This is the part to read before
  building anything on the field, because every path serves a differently
  sourced value under the same name. A request that actually reaches Audible
  serves that one fetch's blob, merged with nothing. A cache hit serves a
  past fetch's blob in whatever shape it had when it was stored — cached
  book entries are keyed by book and region alone, carry nothing describing
  the blob inside them, and live 24 hours by default. Only a response read
  out of Libex's own stored copy of a book serves the accumulated union of
  every fetch that has written it, and the `/db/*` routes are where a caller
  can ask for that deliberately. Two consequences are worth stating plainly.
  In ordinary operation the first two paths are what answer, so the value in
  hand is usually one fetch's, not the accumulation. And a caller who wants
  the accumulated value should query the `/db/*` route for it rather than
  try to force a fresh fetch: forcing one returns that single fetch's blob,
  which can hold less than the stored copy already does — or nothing at all,
  where that fetch's extras were dropped whole — and it replaces the cached
  entry with that thinner value for every other caller until it expires.

- **In Libex's stored copy the blob accumulates, in two ways that are easy
  to be wrong about.** A key Audible stops sending is kept, carried forward
  from the last response that had it, so the stored value is not a picture
  of the latest fetch — but that accumulation is one level deep: whatever
  sits nested under a key is replaced wholesale by the most recent response
  carrying that key, so an array inside the blob is one response's version
  of it rather than a growing set. And it accumulates across marketplaces as
  well as across time, because a book is stored under its ASIN alone and the
  same ASIN can be sold in several of them — a key only the German or
  Japanese marketplace sends can therefore turn up on a US response for a
  shared ASIN. None of this applies to a blob served straight off a fetch or
  out of the cache, which is one marketplace's single response either way.

- **`extrasWithheld` records anything deliberately left out of
  `audibleExtras`, so an omission is stated rather than inferred from an
  absence.** A podcast's per-episode and per-season relationship entries are
  stripped, with a count kept per type — one sampled show carried 4,412
  episode entries and one season entry, 440 KB of a 448 KB product. A blob
  over 64 KB, or nested deeper than 32 levels, is dropped whole rather than
  pruned, because a partly pruned blob looks complete and is not; one that
  will not encode at all goes the same way. Null characters, non-finite
  floats and numbers too wide to render are removed and counted, since
  Postgres rejects all three and a single one would otherwise fail that
  book's write on every attempt, permanently. The key is always present on
  a book object rather than appearing only when there is something to say:
  it reads `null` whenever the path that answered has no withholding to
  report, which is also what an untouched book reads, so nothing can be
  inferred from the key being there — only from its value. It is not tri-state the way
  `audibleExtras` is, and a `null` draws no distinction between a blob that
  came through complete and a book nothing has been captured for at all.
  It travels the same three paths `audibleExtras` does, and describes
  whatever that path served: on a live fetch it records that fetch, on a
  cache hit the fetch that was stored, and only in Libex's own stored copy
  is it accumulated — kept per kind of withholding, each kind holding what
  the most recent fetch that hit it left behind, with a fetch that withholds
  nothing leaving the record standing rather than clearing it. Read the
  accumulated form as evidence that something was dropped at some point, not
  as an inventory of what is missing from the blob as it stands: a key
  withheld once and supplied by a later fetch is in the blob and still named
  here. The two fields are sourced together on every path, so the record and
  the blob it describes always cover the same span.

### Changed
- **Responses are larger, and how much larger depends on which path
  answered.** `audibleExtras` is where nearly all of the growth is, and on a
  product carrying a lot beyond what Libex already modelled it can outweigh
  the rest of the book object. The 64 KB limit is applied to a single
  fetch's blob before that blob is stored, so it does bound what arrives on
  the two paths that serve one fetch — a request that reaches Audible, and a
  cache hit, which is a stored copy of one such fetch. It does not bound a
  response read out of Libex's own copy of the book, where the blob is the
  accumulated union of every fetch that has written it and can be larger
  than any one of them was. No measurement of a whole serialized response
  before and after this change exists, so no growth figure or multiple is
  quoted here — a caller working to a size or parse budget on a bulk request
  should expect a materially larger response and measure it against its own
  traffic.

- **The upgrade adds eight nullable columns to `books` and does not rewrite
  the table.** Measured on a 1.8M-row copy at a few milliseconds of schema
  change with no row data touched, so however large the table has grown, the
  migration itself is not an outage. Existing rows read `null` for the new
  fields until a refresh fills them.

### Fixed
- **A product Audible returns with a null ASIN no longer takes the whole
  response down with it.** The ASIN now reads as an empty string. It
  previously became the literal text `None` — a product link ending
  `/pd/None`, on a book object that then failed validation on the way out,
  costing the entire request rather than the one book.

## [1.22.7]

### Security
- **The Audible request-path guard closes a gap: a `.` or `..` segment is now
  rejected wherever it falls between the path's slashes, not only at the very
  front, and so are several encoded spellings of one.** The previous guard
  looked only at the path's first character, and the underlying HTTP library
  silently collapses a dot segment when it parses the built URL — so a path
  built with one further along could resolve to a different Audible endpoint
  than the one intended, with nothing recording that it had happened. The
  guard now also refuses any path containing `?` or `#`, because those two
  characters end the path component rather than belonging to it: a dot
  segment sitting immediately before either was invisible to a check that
  splits on `/`, while still being collapsed away in the bytes actually sent.
  This is unreachable through the hosted API: every route that builds an
  Audible path interpolates an ASIN already validated against a strict
  ten-character pattern, which admits no dot, slash, percent, `?` or `#`, and
  the remaining paths are fixed strings. It matters for Libex's own
  background jobs, which build the same kind of path from ids read out of the
  database or out of Audible's own responses rather than from a validated
  request parameter — one of those carrying a dot segment or either of those
  two characters now fails the job outright with a clear error instead of
  quietly fetching from, or writing, the wrong endpoint. The guard is not
  exhaustive, and the full detail of what it does and does not cover is in
  `libex_core`'s own changelog, since the guard itself lives there.

## [1.22.6]

### Changed
- **`libex_core`'s Audible transport now has its own independent version
  line, starting at `0.1.0` in this release rather than sharing Libex's own
  version numbers.** The rewrite behind it — a per-instance `LibexClient`
  in place of the old module-level `configure_transport()` and
  `audible_get()`, and a fix for a request-path host-injection bug in its
  low-level URL builder — is documented in `libex_core`'s own changelog
  rather than duplicated here, since none of it is reachable through the
  hosted API or observable by a hosted operator. Nothing about how hosted
  Libex starts, serves requests, or responds changes: it builds the exact
  same single `LibexClient` at import that it built as a module-level
  transport before, every call site is unaffected, and the request-path bug
  was never reachable from any hosted call site either way.
- **`PRIVACY.md` gains a section on embedding `libex_core` in another
  application.** Everything above it in the page describes a request to a
  server Libex runs; none of it describes a copy of `libex_core` running
  inside someone else's application, on that person's own machine, with no
  Libex server in the picture at all. The new section explains why that is
  a different question — an embedded copy's traffic leaves on the user's
  own address, together with the ASINs it looks up, where the hosted
  instance's leaves only on its operator's — and is explicit that
  `LibexClient` forcing the embedding application to decide, by name, how
  its traffic egresses is not itself a privacy guarantee: that decision
  can still be to egress directly on the user's own address, and routing
  through a proxy instead replaces "Audible sees the user" with "the
  proxy's operator sees the user," not with nobody seeing them. It also
  names what stays the embedding application's to answer rather than
  `libex_core`'s — whether it proxies and who runs the proxy, whether it
  keeps what was looked up, whether it forwards its own logs anywhere.

## [1.22.5]

### Security
- **`libex_core` now refuses to make any Audible request if its transport
  was never configured**, rather than treating that as an implicit choice to
  egress directly. A process that never calls `configure_transport()` used
  to build an HTTP client with no proxy set — identical, at the wire, to a
  deliberate no-proxy choice — with nothing recording that nobody had
  actually configured anything. It now raises `RuntimeError` before a
  client is even built. Hosted Libex configures its transport at import, on
  every startup, so this is unreachable there; it matters for `libex_core`
  used standalone.

- **A blank or missing proxy URL no longer configures direct egress by
  itself.** `configure_transport()` gains a keyword-only
  `allow_direct_egress` parameter, `False` by default; passing `None` or
  `""` without also passing `allow_direct_egress=True` now raises
  `ValueError` instead of silently resolving to unproxied egress.
  `libex_core` is not yet published as an installable package, so this
  affects no current consumer, but it sets the contract ahead of that: an
  embedded process running on someone else's machine has no single operator
  to decide, deliberately, that its traffic should leave unproxied, so a
  proxy setting left empty by mistake there would otherwise send that
  person's own IP, together with whatever they looked up, straight to
  Audible with nothing recording that no one chose it. **Hosted Libex is
  unaffected** — its call into `configure_transport()` already passes
  `allow_direct_egress=True` unconditionally, so leaving `AUDIBLE_PROXY_URL`
  blank to disable the proxy still works exactly as documented in the
  self-hosting instructions.

## [1.22.4]

### Fixed
- **A malformed `AUDIBLE_PROXY_URL` now fails at startup instead of surfacing
  later, mid-request.** The value is parsed and validated once, before the
  process starts serving requests or running its scheduled work, rather than
  lazily the first time an Audible call needed the shared HTTP client — this
  covers the seeder, the corpus-refresh script and the chapter-backfill
  script as well as the API itself. A bad value still never reaches a log
  line or error message that could carry embedded credentials; it is just
  caught immediately now, rather than after other startup work has already
  run.

- **Outbound Audible traffic no longer picks up `HTTPS_PROXY`,
  `SSL_CERT_FILE`, or similar proxy or certificate environment variables set
  on the host or in the container.** Only the explicitly configured
  `AUDIBLE_PROXY_URL` decides where Audible requests go. Previously, one of
  these ambient variables — set for an unrelated reason, or left over from a
  different process — could silently redirect Audible egress or substitute a
  certificate without that ever being the intended configuration.

- **`AUDIBLE_PROXY_URL` now only accepts `http://` or `https://`.** A
  `socks5://` value was never actually functional — the SOCKS support httpx
  needs for it has never been part of Libex's dependencies — so it used to
  pass unchecked into the shared client and only fail the first time an
  Audible call was made, after the process had already started and begun
  serving other traffic. It now fails the same startup check as any other
  unsupported value, so a `socks5://` configuration stops the process before
  it starts instead of appearing to run normally.

## [1.22.3]

### Fixed
- **An Audible outage with nothing stored or cached to fall back on is no
  longer indistinguishable, internally, from Audible confirming a record
  doesn't exist.** Book, chapter, author and series lookups, and author and
  series search, used to raise the same "not found" signal whether Audible
  had actually answered that nothing matched or Libex simply couldn't reach
  Audible and had nothing on file to fall back on either — collapsing
  "confirmed absent" and "couldn't find out" into one outcome. The two now
  raise distinctly internally, and several of these paths that previously
  failed without logging anything now log a warning carrying the real HTTP
  status Audible sent, when it sent one. Author and series search each log a
  single summary warning when one item among several results couldn't be
  resolved, instead of that going unrecorded. None of this changes what a
  caller of the API sees: every route still turns the outage into the same
  404 it already returned for a confirmed absence, byte-identical to before.

- **The corpus refresh script's failure tracking no longer misses a
  sustained Audible outage.** A chunk whose re-fetch hit an outage with
  nothing in the database to fall back on used to be counted the same as a
  chunk of books Audible confirmed it doesn't have — filed under the
  not-found tally, with no effect on the run's own failure accounting. That
  meant a genuine, sustained outage during a refresh run could never trip
  the run's own abort safeguard (25% of the last 40 chunks failing, by
  default) or slow its concurrency ramp-up, because none of those failed
  chunks were ever counted as failures. Such a chunk now counts as a failed
  chunk: it feeds the abort check and resets the affected region's clean
  run streak, delaying the next step up in concurrency. A single failed
  chunk does not by itself step concurrency down — that still requires the
  separate latency-based degrade check.

## [1.22.2]

### Fixed
- **`notFound` again reports a missing ASIN in the casing the caller sent,
  instead of Audible's uppercase form.** The bulk `/book` lookup still parses
  `asins` the same way it always has — comma-split, each token trimmed of
  whitespace, casing left untouched — and still runs the actual Audible
  lookup on the normalised, uppercase form, since that is the only form
  Audible's case-sensitive catalogue resolves. What changes is which of those
  two forms `notFound` is built from: it now uses the caller's parsed tokens
  again rather than the normalised ones. `books[].asin` was never affected
  either way and keeps carrying Audible's own canonical value.

  This restores how the endpoint answered from when its AudiMeta-compatible
  bulk format first shipped until 1.22.0, when a fix to a real bug — a
  lowercase ASIN for a book Libex had was being reported missing even though
  the book came back in the same response — normalised both sides of the
  comparison and, as a side effect not called out anywhere at the time,
  started echoing the normalised casing instead of the caller's own. The
  lookup fix itself stands; only that side effect is reversed. A caller
  comparing `notFound` against the ASINs they sent should not expect them
  case-normalised.

  Comparing both sides on equal footing also closes a contradiction that was
  possible in principle: an ASIN Audible answers with different casing than
  it was requested in could previously land in both `books` and `notFound`
  at once. Nothing on record has hit this against Audible's current
  behaviour; it falls out of the same fix rather than being something
  observed in the wild.

## [1.22.1]

### Fixed
- **A missing answer for `explicit`, `whisperSync` or `hasPdf` can no longer
  overwrite a stored `true` with `false`.** All three read Audible's
  underlying field through a hard `false` default, so a response that simply
  omitted the key looked exactly like Audible asserting the negative, and an
  update took that assertion at face value and erased whatever the row
  already held. `whisperSync` is the one of the three with observed
  exposure: a live sample of roughly 340 products across us/uk/de/jp/es
  found its underlying field missing on 70% of the podcasts sampled. The
  fields behind `explicit` and `hasPdf` were never seen missing in that same
  sample, so for those two this closes a path rather than fixing loss
  already seen in the wild. All three now go through the same tri-state
  handling `isListenable`, `isBuyable` and `isVvab` already had — an omitted
  key settles to nothing rather than to `false`, and only the write path
  turns that nothing into a `false` default, so silence and an actual
  `false` are no longer read as the same answer. No response shape changes —
  no field appears, vanishes, or changes type — and a fresh Audible fetch
  that finds the underlying key missing still settles to `false` on the
  wire, matching AudiMeta's own default for these three fields. A
  database-backed response can carry a different value, though: a book
  whose stored `whisperSync`, `explicit` or `hasPdf` would previously have
  been silently overwritten to `false` on a later refresh now keeps its
  stored `true` instead, so a caller reading that book from storage sees
  `true` where the old behaviour would eventually have produced `false`.
  Rows already flipped to `false` by the old behaviour are not corrected by
  this, and a normal refresh will not correct them either — a silent
  response now correctly leaves a stored `false` alone, and the column has
  no way to tell "Audible said false" apart from a value the old code
  invented. This stops the loss going forward; it does not repair what
  already happened.

## [1.22.0]

### Changed
- **The seeder's release-window refresh now follows a book for 30 days past
  release instead of dropping it from rotation the moment it comes out.**
  With `SEEDER_REFRESH_ENABLED` on (it defaults to off), the refresh phase
  used to re-fetch only not-yet-released pre-orders, on a cadence that
  tightened as the release date approached, then stopped watching a title
  the instant it released, on the assumption that a released book is a
  settled one. It usually isn't quite yet: a pre-order's runtime is often an
  estimate, its cover can be a placeholder, and its narrator credits can
  still be incomplete for a while after the title is actually out. The
  cadence now runs on the far side of release too, at the same tightness it
  had approaching it: daily for the first 3 days after release, every 3 days
  from 3 to 14 days out, every 7 days from 14 to 30 days out, and a book
  leaves the window for good once it is more than 30 days past release — a
  book exactly 30 days out is already excluded, not caught at the edge.
  Pre-release tiers are unchanged. A book only re-enters on the post-release
  side if Libex already had it on record before it released; one first seen
  after its own release date arrived with settled data already and gets
  nothing further from this. Turning the flag on now means noticeably more
  outbound Audible requests and a wider set of books touched by each refresh
  cycle than before, scoped to whichever regions `SEEDER_REGIONS` names
  (default `us`).

  One consequence worth knowing separately, because it reads like a chapters
  fix and isn't one: 1.19.5 already re-admits a book for a second chapter
  check once its release date has passed, if the first check happened while
  it was still a pre-order — but until now the only thing that ever reached
  a book in that state was the backfill script, run by hand. The seeder's
  refresh cycle is a second path into that same re-admission, since every
  book the window carries past release is exactly the shape it looks for, so
  a book that passes through the window gets its one extra chapter check
  automatically instead of waiting on a manual backfill run. It does nothing
  for the existing backlog of books that went permanently chapterless before
  this window existed — they are already past the 30-day mark and will never
  re-enter it — those still need the manual backfill script.

- **`/categories` no longer re-fetches Audible's whole genre taxonomy and
  reconciles it into storage on every call.** Every request used to trigger a
  live fetch of the full category tree plus a reconcile of it into the store,
  no matter how recently the same thing had already happened. It's now served
  straight from storage while the stored copy is under a day old, judged by
  the oldest confirmed node in the requested region, and only refreshed once
  that age is exceeded. There is no coalescing across concurrent requests, so
  a day is a floor rather than a hard ceiling on outbound calls — several
  requests landing at once against an expired region will each still trigger
  their own fetch — but the common case goes from one fetch-and-reconcile per
  request to roughly one per region per day. The response shape is unchanged,
  and the stored set is never emptied, so the worst case of too long a window
  is a newly added category showing up in `/categories` up to a day late,
  never a shorter list or a 404.

- **Author `asin` values that aren't actually ASINs are now logged when
  Audible sends one, though they're still stored exactly as received.**
  Audible's own contributor data occasionally substitutes something else for
  the identifier — an author's own name, a bare stray character, a role word
  like the German "Übersetzer," among values seen live — and Libex never
  checked the shape of that field before writing it through. A caller who
  sees an `author.asin` that doesn't look like an ASIN is looking at
  something Audible actually sent, not a Libex-introduced defect. This adds
  visibility only: a mismatch arriving in a book's own author list is now
  logged with the product, the author name and the region, so the affected
  population can eventually be sized. It does not touch anything already
  stored — nulling or re-casing a value already used to key an existing
  author row would create a second row for the same person rather than
  correct anything, since the links between a book and its authors are only
  ever added, never replaced.

### Fixed
- **A lowercase ASIN could 404 for a book, author, or series that exists.**
  Audible's catalogue is case-sensitive and Libex stores ASINs uppercase, so
  a lowercase ASIN was sent to Audible exactly as received, missed there,
  missed again in the database fallback, and came back not found for a title
  that was plainly available. (ISBN-10 check digits can be the letter X, so a
  lowercase key was a real input some callers were actually sending, not a
  hypothetical one.) `/book/{asin}` and its chapters route, `/author/{asin}`
  and `/author/books/{asin}`, `/series/{asin}` and `/series/books/{asin}`,
  and their `/db/...` equivalents now normalise the ASIN before using it,
  whatever case it arrives in. The bulk `GET /book?asins=` lookup had the
  same defect without needing Audible's help at all: `notFound` was worked
  out by comparing the ASINs asked for against the ones that came back, and
  what comes back is uppercase, so a lowercase ASIN could be reported missing
  in the very response that returned its book. `/author/books/{asin}` had a
  related failure: a lowercase author ASIN could return a list built from
  only one of the four sources the lookup walks, marked complete, and cached
  that way for a day, because the endpoint's own internal calls uppercase
  their ASIN while the incoming one did not.

  One side effect of this fix is worth naming on its own, because it did not
  stay in place. Computing `notFound` against the normalised ASINs also
  meant it started reporting a missing ASIN in its uppercased form rather
  than the caller's own casing — a deliberate, named consequence of the fix
  at the time, not an oversight, but never written up here until now. 1.22.2
  reverses that one piece: `notFound` reports the caller's original casing
  again, while the lookup fix above is unaffected and stands.

  A separate, smaller behaviour change rode along with this one. Eleven
  routes take both a path ASIN and a `region` query parameter; when a
  request is invalid in both at once, they used to answer with the region
  error and now answer with the ASIN error, because of the order the two
  checks run in internally. A request invalid in only one of the two ways
  answers exactly as before, and the four `/db/...` routes that take no
  `region` never differed either way. This is documented current behaviour
  rather than a designed precedence rule.

## [1.21.0]

### Added
- **Libex can now back its own database up on a schedule, to a machine that is
  not the one it runs on.** This is the one change in the release that asks
  something of an operator. The published compose file gains a second service,
  `libex-backup`, running the same image as the API, so it arrives with every
  deployment that pulls the new file. There is no enable switch, because
  configuration is the switch: with no destination set the container starts,
  says it has nothing to do, and repeats that on the schedule. An instance that
  never configures one is unaffected apart from a slightly larger image — the
  image now carries the PostgreSQL 16 `pg_dump` and `pg_restore` binaries,
  which is 725 KB of it, under half a percent.

  When it runs is a period — daily, weekly or monthly — a time as `HH:MM`, and
  an IANA timezone name rather than an offset, so the hour holds across a
  daylight saving change instead of drifting by one twice a year. A configured
  time that does not exist on a given day runs at the next real instant on that
  same date; a time that happens twice runs once; a monthly backup set for the
  31st falls back to the last day of a month that has no 31st rather than
  skipping the seven months a year that are short. A period missed because the
  container was down is taken when it comes back, not abandoned.

  **What it keeps is eight artefacts at the defaults, and the reason it is
  eight is worth reading before changing it.** Six is the recent tier — the
  last six taken. Behind that sit two more: the newest artefact at least thirty
  days old, and the oldest one not yet thirty days old. The first of those two
  is the copy that matters when damage is noticed late, because six nightly
  backups of a database that went wrong a week ago are six copies of the same
  wrong database. The second exists only so the first can ever hold anything:
  keeping six dailies deletes every candidate at about six days, so with those
  two tiers alone nothing survives long enough to become thirty days old, the
  aged tier finds nobody to promote, and the nightly prune logs a clean result
  for the rest of the archive's life while the copy the whole arrangement
  exists for is never created. Reserving the next artefact in line before it
  qualifies is what gives the aged tier a successor to promote. Setting the
  aged-days figure to `0` switches both of those tiers off; the recent tier has
  no off switch.

  The destination is FTPS and nothing else for now, and it is explicit FTPS on
  port 21 — the control connection opens in the clear and is upgraded by
  `AUTH TLS` — not implicit FTPS on 990, which is a different protocol with a
  similar name and which the two get confused for constantly. Point it at 990
  and the handshake never happens. Certificate verification cannot be turned
  off; there is no setting for it. A box with its own certificate, which is the
  normal case for a NAS, needs that certificate supplied, and a destination
  whose certificate cannot be verified stays inactive rather than falling back
  to an unverified upload. So does a half-filled-in destination — host and user
  set with no password is inactive, with a log line naming the piece that is
  missing, never a half-configured attempt.

  A cycle is deliberately cautious at every point it could do damage. It checks
  there is room in the spool before it starts rather than nine minutes in. It
  reads the finished archive's table of contents back out of it before anything
  uploads, and an artefact that fails that read is kept rather than deleted,
  because it is the evidence. It prunes a destination only after that same
  destination's own successful upload, never on the strength of another's, and
  wherever the keep set cannot be worked out with confidence — a listing that
  will not parse, a timestamp from the future, a misconfigured tier — it
  deletes nothing anywhere on that cycle. A failed cycle retries, waiting
  longer each time. A stop request reaches `pg_dump` itself rather than waiting
  the dump out, which is what keeps a redeploy from queueing behind a lock on
  every table.

  **Two things this does not do, and both would be reasonable to assume it
  did.** The archive is not encrypted. The transfer to the destination is
  protected; the file sitting at the far end is not, so the destination is as
  trusted as the database. And nothing here restores anything — putting a
  backup back is still a manual job, and the note describing it says to analyze
  the database afterwards, because a restore carries no planner statistics
  across and every table will otherwise be queried from defaults.

  `.env.example` gains nineteen `BACKUP_*` names covering the schedule,
  retention, the FTPS destination, the two timeouts and where the spool lives,
  every one of them with a working default. Six of the nineteen are numeric,
  and a value that is not a number in any of the six is logged by name and
  replaced with that setting's default rather than raising: it would otherwise
  raise while settings are being read, before any logger exists, which under
  `restart: unless-stopped` is a silent restart loop with nothing useful in
  `docker logs`. None of the `BACKUP_*` names is passed to the API service, so
  a mistyped backup setting can stop backups but cannot touch the API.

  One version coupling to know about, because a routine upgrade walks into it
  from either side. The client tools in the image are PostgreSQL 16 and the
  compose file pins a 16 server. Move the server to 17 and the dump refuses to
  run at all, saying so on stderr on the first attempt; take a dump with 17
  tools instead and the archive it writes cannot be read back by the 16
  `pg_restore` that would be doing the restoring. The server version and the
  client tools move together, in one change.

### Changed
- **Warnings on the database read path no longer put the database's own error
  text into the message.** Eighteen of them built a sentence around whatever
  the driver reported. That text is where PostgreSQL can print the contents of
  the row it was working on, so a failure could copy stored data into the log
  file and onward to wherever those logs ship — and a line that has to be read
  as prose cannot be searched or counted on. Each of those lines now carries
  the operation, whatever identifies the thing being read, and the failure's
  type, SQLSTATE and schema object as fields of their own, which is the
  treatment the stats counts got in 1.20.0 and background book writes in
  1.19.3. Nothing a caller typed appeared in these lines before and none does
  now; the ones that read caller-supplied text kept it out by leaving it off
  the message, and are clear of it twice over now that the fields replacing
  that message render no error text at all. Alongside them, the background
  write queue's session-clearing warnings now say which of the three writes
  they followed instead of leaving it to be inferred, and both cache-key lines
  go through the same guard the query allowlist already used.

- **The seeder's and the live Audible lookups' log lines carry their context as
  fields too.** Twenty-eight lines across the seeding cycles and the outbound
  Audible calls put the region, the entity being worked on, how far a run had
  got and what it had found into the message text; they carry those as named
  fields now, so a run can be followed by querying rather than by reading. These
  keep the error's own text, unlike the database warnings above, and the
  difference is deliberate rather than an inconsistency: PostgreSQL can quote
  the row it was working on, an HTTP client cannot, and the URLs these lines
  build carry no query parameters, so nothing a caller typed can reach the
  field. No line gained or lost a piece of information about a caller, and the
  operations behind them are unchanged.

- **The published compose files cap Docker's own log files and give PostgreSQL
  room for a parallel query.** This one landed after [1.20.0] was released,
  carried no version of its own, and so has reached no release until this one —
  it is recorded here because an operator pulling the compose file for the
  backup container above picks it up in the same action, and would otherwise
  have no note anywhere describing what else changed underneath them. Docker's
  `json-file` driver keeps log output forever by default, so all three services
  across the two published compose files — the API, the database and the seeder
  — are now held to five rotated files of 10 MB each. That is a separate copy
  of the same lines from the application's own log file, which
  `LOG_RETENTION_DAYS` bounds; neither mechanism truncates the other's. The
  database container also gets a `/dev/shm` of 1 GB in place of Docker's 64 MB
  default, which is where PostgreSQL puts the shared memory a parallel query's
  workers hand results back through — too small a value fails such a query
  outright with "No space left on device" rather than falling back to a serial
  plan. It is a ceiling rather than memory claimed at startup, but the pages it
  does take are real, so `DB_SHM_SIZE` in `.env.example` lowers it on a small
  host. The database is also given up to two minutes to finish its shutdown
  checkpoint instead of Docker's ten seconds, so a stop is less likely to be
  cut short into crash recovery on the next start; a grace period is a maximum
  wait rather than a delay, and a container that exits sooner is not held.

- **`PRIVACY.md` now separates a name Libex read out of its own tables from a
  name someone searched for.** The page describes the fields those background
  lines carry, and in doing so settles something it had left open: some of them
  name an author or a narrator outright, while further down the same page a
  logged author or narrator name is called a defect. They are not the same
  thing. The names on the background lines are rows read out of Libex's own
  catalogue because they were due to be refreshed, with no request in flight
  and nothing to correlate them to; the defect is a name that arrived because
  somebody searched for it. The page also now states plainly that the one value
  taken from a request which becomes a field of its own is the ASIN list a bulk
  lookup asked for, and widens a claim it had understated — a path segment
  appearing in a warning discloses nothing further because the whole path is
  already recorded, not because ASINs are format-checked, which is what makes
  the claim cover the segments that are unchecked text.

### Fixed
- **A blank answer from Audible can no longer erase something Libex had already
  stored.** An empty string is not a null, so the merge that was supposed to
  preserve stored values took one as a real answer: a response group that
  carried a field with nothing in it overwrote the publisher, copyright, ISBN,
  language, cover, subtitle or title already on the row, and an author's
  portrait along with it. Nothing announced it, and nothing in the response
  told a caller that a field had been emptied rather than never known — an
  ordinary refresh of a book that already had a publisher could return it
  without one afterwards. Fourteen text columns on a book now keep what is
  stored whenever what arrives is blank, and the author's image does the same.

  Blank means blank: emptiness is measured after trimming every character
  Unicode calls whitespace, so a lone tab, the non-breaking space a copied web
  page leaves behind, and the ideographic space that is ordinary in the
  Japanese catalogue all read as no answer, where each of them previously
  passed as one. **It stops there, and the limit is deliberate.** Zero-width
  characters are not whitespace in Unicode and are not trimmed, so a value made
  only of those still counts as an answer and will still replace what is
  stored. Only the measurement is trimmed — what gets written is what Audible
  sent, character for character.

  The book's plans list is left on the old merge on purpose. It is the one
  field here where an empty answer is a real one, because that is how a book
  which has left the Plus catalogue reports itself, and guarding it would hold
  a book in a catalogue it no longer belongs to.

- **The README's description of how an older PostgreSQL fails a chapter write
  was wrong, and this release withdraws it.** [1.19.5] introduced the
  requirement and said older servers reject the subscript syntax outright;
  [1.19.6] put it in the README and called the failure a syntax error. It is
  not one. The statement parses, and fails at type resolution, reporting that
  it cannot subscript a value that is not an array. Anyone running Libex
  against an external PostgreSQL 13 or earlier and searching their logs for a
  syntax error therefore found nothing, and had every reason to conclude this
  was not their problem. The README says what the server actually reports as of
  this release. Nothing else in either of those entries changes: the version
  requirement, the symptom — chapters never store, everything else keeps
  working, nothing says the server is too old — and the fact that the published
  compose file pins `postgres:16-alpine` and so is unaffected all stand as
  written. Those two sections are left as they were published; this entry is
  the correction.

## [1.20.0]

### Added
- **Libex now draws its own stats badges, at
  `GET /db/stats/badge/{metric}.svg`.** `metric` is one of the counts
  `/db/stats` already returns — `books`, `booksWithChapters`, `authors`,
  `narrators` and `series` — and the response is an SVG in the same flat style
  the README's counters were previously drawn in, so one stands in for the
  other without the page looking any different. `?region=xx` scopes the figure
  exactly as it scopes `/db/stats`, including the caveat that already applies
  there: narrators are not stored per region, so a narrators badge shows the
  global figure whatever region is asked for. `?label=false` draws the number
  on its own, for a table whose row and column already say what it counts. A
  badge is a second representation of `/db/stats` rather than a second source
  of it — the same counts, the same cache entry, the same freshness header —
  so the image and the JSON cannot disagree about a figure, and a badge
  request costs exactly what the equivalent JSON request costs.
  `seriesRegionUnknown` deliberately has no badge: it is the size of a gap in
  the data rather than a library count, and a number alone in a coloured box
  would read as a sixth one.

  Mistakes are answered with a badge instead of an error status. An unknown
  metric or an invalid region returns a grey badge reading "unknown metric" or
  "invalid region", with a 200 and `no-store`, and anything else under
  `/db/stats/badge/` — a missing `.svg`, a `.png`, an extra path segment —
  returns a grey "no such badge" the same way, where it would previously have
  been a JSON 404. This one surface makes that exception because what is being
  fetched is an image: a 404 body is never drawn, so the honest status code
  shows a reader nothing but the browser's broken-image icon, while a grey box
  naming the mistake is legible to them, to a screen reader and to `curl`. A
  malformed `label` is still the API's ordinary 422 JSON, since that means a
  caller building the URL programmatically rather than a person typing one.
  Nothing a caller sends is ever drawn into the image — every string in it is
  one of Libex's own fixed labels or a count in digits.

  The README's own counters read this endpoint from this release onwards;
  what that changes for someone looking at that page is described below.

- **The stats counts are now kept warm in the background, so a reader is far
  less likely to be the one who pays to recompute them.** `/db/stats` holds
  each set of counts for five minutes, and the first request after that lapses
  recomputes from scratch: 0.12 seconds when the entry is warm, against 1.6
  seconds for a small region, 4.7 for `us`, and about 15.3 for the unscoped
  global counts that the five badges at the top of the README read. Treat that
  last figure as an upper bound on database time rather than as database time
  — it is end-to-end wall clock against the live instance — but what it
  settles is that the global counts are nowhere near bounded by the
  region-scoped ones, since every region-scoped count is a filtered subset of
  one the global entry does in full. shields.io allows an upstream fetch about
  three and a half seconds before it renders "inaccessible" instead of a
  number, which is why some badges failed while others beside them did not,
  and why the global ones failed most. Load is not the cause and was measured
  not to be: the endpoint answers in 0.12s to 0.37s at 1, 5, 15 and 37
  simultaneous requests. A README render does fire 37 fetches at once, but
  they do not slow each other down — each independently pays whatever its own
  entry costs.

  A background pass now recomputes each stored set of counts once it has less
  than 150 seconds of its five minutes left, so in ordinary operation nothing
  arrives to find one expired. It looks every 20 seconds, and a look that
  finds nothing due costs one indexed lookup and stops there; where Libex
  runs several workers, one is elected through a Postgres advisory lock on
  the passes that do have work, so the counting is not multiplied by the
  worker count. It is not a guarantee, and three limits are worth knowing.

  A pass stops admitting further entries after 60 seconds, with a hard cut at
  90; whatever it did not reach is still due and is taken by the next pass,
  which while everything is healthy costs nothing, because the entry left
  behind is then the one with the most life left. A pass that fails outright
  at the wrong moment can still let one set lapse until a later pass lands.

  The third is the case where a scope does not merely cost a lot to count but
  keeps failing. A failed refresh writes nothing, deliberately, so that scope
  keeps the last real figure it had rather than being overwritten with zeroes
  — but it keeps its old expiry along with it, so an order that always took
  the nearest to lapsing first would hand the failing scope the front of
  every pass in perpetuity and starve every healthy one behind it. A scope
  that has been failing for longer than a full cache lifetime is therefore
  put behind every scope that has not, and those stragglers take turns at the
  front rather than settling into a fixed order, so none of them can be held
  behind another for the life of the process. What that does not remove is
  the onset: a failing scope takes several minutes to fall that far back, and
  until it does it holds the earliest expiry and can spend a whole pass on
  its own. Simulating the loop at the per-scope costs above with two scopes
  failing, every other scope — the global counts the five top-of-README
  badges read among them — spent one continuous stretch fully expired at the
  start, between about three and a half and sixteen minutes depending on
  which scopes were failing and what each cost to count. That is long enough
  for a badge to render "inaccessible", so the breakage this exists to remove
  happens once at the onset of such a fault rather than continuously; in the
  same simulations nothing lapsed again after the first twenty-five minutes,
  with the fault present throughout.

  **Self-hosters should know what this commits an instance to.** Only counts
  already stored are refreshed — the loop computes nothing that has never been
  asked for — but a set of counts it renews never expires again, so the hourly
  cache purge can never collect it either. One scanner, or one fork of the
  README sweeping every region, therefore commits an instance to recounting
  that scope every 150 seconds for as long as the process runs, up to a
  ceiling of twelve scopes: the global one plus the eleven regions. Deleting
  the cache rows stops it, and nothing recreates one until a request for that
  scope does — note that it takes two predicates rather than one, because the
  global entry's key is plain `db_stats` while the region ones are
  `db_stats:xx`, and a `db_stats:%` pattern does not match the global one.
  Automatic eviction was considered and refused: any rule for deciding whether
  a scope is still wanted has to let it go cold to find out, and a scope going
  cold is the single fault this exists to remove.

### Changed
- **`GET /db/stats` now tells caches they may serve the last real count while
  they fetch a new one.** A response carrying a trustworthy result adds
  `stale-while-revalidate=3600` and `stale-if-error=86400` to the
  `Cache-Control` header it has sent since 1.19.1. `max-age` and `s-maxage`
  are untouched — still the real remaining life of the underlying five-minute
  entry — so the moment at which the response says it has stopped being
  current has not moved. What is new is what a cache in front of Libex may do
  afterwards: hand the previous count straight back and run the recompute
  behind the request instead of in front of it, and keep serving a real count
  for up to a day when Libex itself is unwell rather than showing an error.
  The cost to a caller is that a count can be up to about an hour behind,
  where it was previously at most five minutes; these are running totals of
  tables that only grow, and the request that receives the stale copy is the
  one that triggers the refresh. A response carrying the all-zeros
  database-failure fallback still sends `no-store` and gains neither directive
  — serving a stale real count is worth doing, serving stale zeros is not. The
  response body is unchanged. An instance with no cache in front of it, or one
  whose cache happens to hold no previous copy of the response, gets nothing
  from this at all, which is why the background refresh above exists rather
  than this alone.

  This also revises what [1.19.4] said about the same symptom. That entry put
  the broken badges down to GitHub's image proxy holding on to fetches that
  had failed during an earlier outage, and changed every badge address so the
  proxy would fetch them as images it had not seen; the badges carried on
  breaking afterwards. The tell that the explanation did not fit is that the
  fault comes and goes, where cached failures would have stayed stuck until
  the addresses changed. That entry's claim that the endpoint answers in a
  fraction of a second was measured on a warm result and is true of one — it
  is not true of the first request after an expiry, which is the case that
  matters and the one that had not been measured. Nothing from that release is
  being undone for having done harm, but neither of its remedies outlives
  this release: the badge addresses change once more, to Libex's own, and
  the half-hourly refresh interval goes with them, since a badge served from
  here carries its own caching headers instead of asking a badge service to
  hold one. They simply never fixed this.

- **The warnings `/db/stats` logs when it cannot read, count or cache no
  longer carry the database's own error text.** Each of the three now records
  the region it was serving, the error's type, its SQLSTATE and the schema
  object involved — the same treatment background book writes have had since
  1.19.3. On the request path the old lines were adequate because a caller saw
  the failure too, but the background refresh above calls the same code
  unattended up to twelve times a pass, and some of the exceptions a degraded
  database raises here have an empty message: a dropped connection produced a
  line that named no cause whatsoever. Nothing a caller sends appeared in
  those lines before this change or after it. Separately, `label` joins the
  query parameters whose value is recorded as sent, alongside `region`,
  `limit` and the rest, because it selects the shape of a response rather than
  carrying anything a caller typed; `PRIVACY.md` now names that category of
  parameter explicitly.

- **The README's counters are drawn by Libex now instead of by shields.io.**
  All 37 of the stored-count badges on that page — the five at the top and
  the four on each of the eight region rows that have any — are images from
  `/db/stats/badge/`, where they were previously shields.io images that asked
  `/db/stats` for a number and drew it. The region-table badges pass
  `label=false`, since the row and column already say what is being counted;
  the five at the top keep their labels. Every colour, size, link target and
  piece of alt text is what it was, and the figures come from where they
  always came from, so the page reads as it did before. The reproduction is
  pixel-identical rather than byte-identical: the authors and series badges
  write their colour as a hex value where shields wrote the colour's name,
  which is the same colour either way — nothing on the page moves or changes
  shade. The half-hourly refresh each of these badges asked for, added in
  [1.19.4], goes with them, because a badge from here sends its own
  `Cache-Control` rather than being told how long to be kept. Three
  shields.io badges remain — the licence and the two container-registry
  links — so rendering the page still contacts shields three times; none of
  those three reads anything out of Libex. The endpoint table further down
  the page gains a row for the badge route.

  Rendering the README is now 37 requests to Libex, where it was 37 requests
  to shields.io and up to nine from there to Libex. There are still only nine sets
  of counts behind them — one global, one per region with anything stored —
  so it costs the database no more than it did; what changed is that the
  requests arrive here rather than at a badge service that was fetching on
  every reader's behalf and holding the answer for half an hour between them.

  **What a reader sees when a count is slow changes with it, and not entirely
  for the better.** shields gave up on a slow fetch after about three and a
  half seconds and drew a grey "inaccessible" plate, which at least said that
  something was wrong. Nothing imposes that ceiling now — but nothing draws
  that plate either: GitHub's image proxy waits for however long the origin
  takes, so a count being recomputed in front of a reader shows up as a badge
  that is slow to appear, or a gap where one should be. The background
  refresh above is what keeps a reader from meeting a recompute at all; the
  several minutes at the onset of a persistently failing scope, described
  there, is the case where one still can, and a missing image is what that
  fault looks like now.

  **It also changes who sees a request that reads the page.** A render used to
  fetch the numbers from shields.io and shields' servers then called Libex, so
  Libex saw shields rather than the reader. Those fetches come to the public
  instance directly now, and are logged exactly as any other request is — the
  same fields, no address — and they cross Cloudflare as every other request
  does. `PRIVACY.md` sets that out in full, including one point worth
  repeating here: the badge addresses are absolute to `libexdb.com`, so a fork
  that keeps this README sends its own readers' browsers to the public
  instance rather than to the fork. Every instance serves the same route —
  repoint them at your own host, or take them out.

### Fixed
- **One set of counts failing to cache no longer takes the sets after it down
  with it.** When the counts were computed but writing them to the cache
  failed, the failure was logged and the request answered normally, which is
  correct as far as it goes — but the database session was left in an aborted
  transaction, so anything else attempted on that session afterwards failed
  for that reason alone rather than for anything wrong with it. No caller
  could reach this: a request makes one such call and its session is closed
  immediately afterwards. The background refresh added in this release is the
  first thing to walk up to twelve scopes on a single session, where one
  failed cache write would have failed every scope behind it and counted each
  of them as broken. The rollback the other two failure paths already took is
  now taken here as well, so a set that cannot be cached costs only itself.

## [1.19.6]

Documentation only — no endpoint, parameter, response shape, field or status
code changed. Both entries below describe the project's README.

### Changed
- **The README now states the PostgreSQL version Libex needs.** Storing
  chapters has required PostgreSQL 14 or newer since 1.19.5, which the
  changelog entry and that version's release notes both said at the time —
  but the README, which is where a self-hoster actually sets a database up,
  said nothing about it anywhere. Self-Hosting Notes now opens with the
  requirement, and the note beside `DATABASE_URL` repeats it for anyone
  pointing Libex at a server of their own. What makes it worth stating twice
  is the way an older server fails: the chapter write is rejected as a syntax
  error, that error is caught and logged as a warning, and the request carries
  on, so chapters never store while every other part of the API behaves
  normally and nothing anywhere says the server is too old. Anyone who has
  been running 1.19.5 against an external PostgreSQL 13 or earlier has been in
  that state since they upgraded. The published compose file pins
  `postgres:16-alpine`, so a deployment that uses it is unaffected — which is
  why the requirement is not repeated in Quick Start, whose steps download
  that file — and it is absent from the environment table because it is not
  an environment variable.

### Fixed
- **The regions table no longer says a dash means nothing is stored.** The
  text below the table read that a dash meant nothing worth counting was in
  the database, while the sentence immediately before it described those
  markets as holding next to nothing — and next to nothing is not nothing.
  The markets shown with a dash do hold a small number of records. A dash now
  reads as too little stored there to be worth a badge, which stays true
  whether the figure is a handful or zero, and makes no promise about what a
  future row will show. No row, badge or badge target changed, and the counts
  on the page are read from the same live endpoint as before.

## [1.19.5]

### Fixed
- **A book asked about before its release date is no longer written off as
  having no chapters forever.** Audible answers a chapter request for a title
  that has not come out yet with a 404 — the audio genuinely does not exist —
  and Libex recorded that answer as final, so a book checked while it was
  still upcoming left the chapter queue and was never asked again, including
  on release day when the chapters actually appeared. On the public instance
  this had left 79.11% of unreleased books (13,585 of 17,173) permanently
  chapterless, against 0.09% of the books that were already out when they were
  checked. A book whose chapter check predates its own release date is now
  admitted once more after that date has passed — one further request, and
  then it settles for good either way. Two things are worth knowing about the
  recovery. It happens on the chapters backfill, which is launched by hand
  rather than running as part of the seeder, so the already-affected books
  repair themselves as a walk reaches them but nothing repairs them until a
  walk is run. And it is keyed to the release date as Audible publishes it,
  which carries no time of day and is read as midnight UTC in every
  marketplace, so a book that a walk reaches in the hours between that point
  and the audio actually going live locally spends its one retry early. Books
  with no recorded release date are untouched and stay settled by their first
  check, as they always were.
- **A chapter response carrying no chapters can no longer erase a stored
  listing that has some.** Chapters were written over whatever was already
  stored, with nothing compared. Audible sometimes answers with chapter
  metadata that is present but holds no chapter list — an intro duration and
  little else — and that answer is substantial enough to pass every check in
  front of it, so it became a valid, empty listing and replaced what was
  there; a book with 21 stored chapters could be left with none. Every path
  that stores chapters now keeps whichever of the two payloads actually lists
  chapters, and logs when it declines an empty one; where neither lists any,
  the incoming payload is taken as before. This was reachable on
  `GET /book/{asin}/chapters` and on the backfill independently of the
  release-date fix above. It does not change what that request returns — the
  response is still exactly what Audible sent, and the guard covers only what
  gets stored — so what a caller notices is that a later request answered from
  storage still has its chapters.

### Changed
- **Storing chapters now needs PostgreSQL 14 or newer.** Deciding whether an
  incoming chapter payload holds anything means reading a key out of stored
  JSON, and that is written with subscript syntax which older servers reject
  outright. The published compose file runs PostgreSQL 16, so a normal
  deployment is unaffected; a self-hoster pointing Libex at an older external
  server would find chapter writes failing while the rest of the API carried
  on.

## [1.19.4]

Documentation only — no endpoint, parameter, response shape, field or status
code changed. Both entries below describe the project's README.

### Changed
- **The two region sections are now one table, near the top of the page.**
  "Supported Regions" listed the eleven marketplaces and "Regional Coverage"
  reported the per-region stored counts, as two separate tables sitting below
  the endpoint reference. They are now a single "Regions" section placed ahead
  of the introduction, with one table carrying each marketplace's code, name
  and its four stored counts on the same row. Every one of the eleven regions
  now appears: the coverage table previously omitted any market with next to
  nothing stored, so a reader could not tell whether such a market was
  unsupported or merely unused. Those markets now get a row with a dash in
  place of each badge, and the surrounding text states that a dash reflects an
  almost-empty shelf rather than a region Libex is unable to serve. No count,
  badge target or region-scoped call changed — the same figures are read from
  the same live endpoint as before.

### Fixed
- **The stored-count badges display numbers again instead of reading
  "inaccessible".** Nothing in Libex was failing while they were broken: the
  stats endpoint answers in a fraction of a second, sends the caching headers
  it has sent since 1.19.1, and the badge service renders a real count when
  asked for one directly. The fault was in GitHub's image proxy, which fetches
  every badge on the page's behalf and caches whatever comes back — including
  the failed fetches it collected while the database was being moved onto a
  private network in 1.18.2 — and it kept serving those cached failures long
  after the endpoint itself recovered. Every badge address is now different
  from the one the proxy holds an entry against, so it fetches them as images
  it has never seen before. No badge's value or meaning changes. The badges
  also now ask to be refreshed every half hour rather than every hour, so a
  figure that falls behind corrects sooner. This does not prevent a
  recurrence: a future spell of failed fetches can be cached the same way, and
  the only remedy remains changing the addresses again. Anyone who forked the
  README carries the same stale entries in their own copy until the addresses
  in that copy change too.

## [1.19.3]

No endpoint, parameter, response shape, field or status code moved — every
change here is to how background book writes behave when the database is
struggling.

### Fixed
- **One book failing to store no longer costs the rest of the batch.** Books
  fetched from Audible are written to storage in the background, fifty to a
  transaction; a chunk whose transaction fails is retried and then replayed a
  book at a time, so that as much of it as possible still lands. Neither of
  the two writes in that replay — the book row and its cache entry — was
  guarded, so the first one to fail escaped the replay, escaped the chunk, and
  abandoned every chunk still to come in the same batch. For an author's full
  catalogue that is a thousand books or more discarded because of one, and it
  happened under exactly the database degradation that put the chunk on the
  replay path to begin with. Both writes are now contained per book, so a book
  that cannot be stored costs only itself and everything else in the batch is
  still written. Containing the failure was not enough on its own: a failed
  cache write leaves the transaction unusable, and the next book was then
  rejected for that reason alone rather than for anything wrong with it, so
  each handler now clears the session before the loop moves on. Self-hosters
  seeing books that Libex had already returned in a response never turn up in
  the database afterwards — and far more of them missing than any single
  failure would explain — were most likely seeing this.

- **A chunk that lost its connection no longer abandons the chunks behind
  it.** When a chunk's transaction failed, the rollback taken on the way out
  was itself unguarded, and a rollback is work against the connection like any
  other — on a connection that had died rather than merely refused a
  statement, it raised in turn, out of the very path that existed to report
  the failure calmly. That path runs for every chunk, not only for one that
  reached the replay above, so it was the wider of the two exposures. It is
  now contained the same way.

  Two limits on all of this, because neither is obvious from the outside.
  Containment is a promise about a live connection: when the connection itself
  is gone, the remaining books are still attempted and still fail, each one
  recorded rather than the batch stopping at the first. And a book accepted
  for background writing is still not a stored book — the queue reports only
  that a batch was admitted, never how it ended, so the seeder check added in
  1.19.2 still cannot tell that books were queued and then failed to write,
  and can still mark an author, series or narrator as seeded when that
  happened. This narrows what a failure costs. It does not close that gap.

### Added
- **A replayed chunk now says what it lost.** It logs a line for each book it
  could not store and a line for each book it stored but could not cache, both
  carrying the ASIN, the region, and the failure's type, SQLSTATE and schema
  object — never the exception text, which Postgres fills with the offending
  row. A failed attempt to clear the session after either logs its own line.
  Each chunk then closes with a `Background persist replay complete` summary
  carrying the chunk size, the region, and two counts, `write_escaped` and
  `cache_failed`.

  Read those two counts narrowly and do not build on them as failure totals:
  neither is a count of books that failed to store. An ordinary failed write
  is caught and reported one level down and never reaches `write_escaped`, so
  a degraded chunk that stores none of its fifty books can report zero for
  both. The per-book lines are the record of what was lost; the summary only
  counts what got past the layer beneath it.

## [1.19.2]

### Fixed
- **The seeder no longer marks an author, series or narrator as seeded when
  the books it just discovered were never actually written to storage.**
  Background writes go through a queue that silently sheds newly-fetched
  books once its backlog passes 5,000, and the seeder was stamping the
  entity as seeded regardless of whether that happened — a book could be
  fetched from Audible and dropped by the queue while the entity that found
  it was marked current, and it would not be looked at again for 7 days. The
  write outcome now travels back from the persist queue to the seeder, and
  an entity is only stamped when everything it found was actually queued for
  storage; if any part of the batch was shed, or a chunk raised an error
  instead of ever reaching the queue, the entity is left stale so the next
  cycle retries it. This failure was silent — self-hosters who saw
  discovered-book counts outpace what actually landed in the database, or
  books that took much longer than expected to show up despite being logged
  as discovered, were most likely seeing this rather than slow seeding.

### Changed
- **The seeder's own background-write concurrency goes from 2 to 4.** This
  only affects the dedicated seeder process, not the API — the limit of 2
  exists in the shared persist-queue code to stop background writes from
  starving the API's own request-path connection pool, but the seeder has
  run in its own container with its own connection pool since 1.18.x, so
  that concern no longer applies to it and the old ceiling was leaving
  capacity unused. A self-hoster watching database activity may see up to
  twice as many concurrent writes coming from the seeder as before.

## [1.19.1]

### Fixed
- **`GET /db/stats` now sends `Cache-Control`, so an edge or browser can
  actually cache it.** The endpoint already cached its result server-side
  for up to five minutes, but sent no caching header of its own, so every
  request bypassed the edge (`cf-cache-status: BYPASS` on every call) and
  reached the origin regardless. Responses now carry
  `public, max-age=<n>, s-maxage=<n>`, where `<n>` is however much life is
  actually left on the underlying five-minute cache entry rather than a flat
  re-quote of the full window — a cached copy expires when the origin entry
  does, instead of potentially outliving it. When there is nothing
  trustworthy behind the response — the all-zeros fallback returned when the
  live database query fails, or a successful query whose result failed to
  cache — the response instead sends `Cache-Control: no-store`, so neither
  zeros nor an unconfirmed result get held anywhere.

## [1.19.0]

### Added
- **`GET /db/stats` takes an optional `region` query parameter, scoping its
  counts to a single Audible marketplace.** Passing a region scopes `books`,
  `authors`, `series` and `booksWithChapters` to it. `narrators` does not
  scope — the table is keyed by narrator name rather than by region, so the
  same narrator is the same row in every marketplace, and the count stays
  global whether or not `region` is given. A region also adds
  `seriesRegionUnknown` to the response: `series.region` can be null, and
  those rows fall out of every per-region series count, so a scoped response
  reports how many series it had to exclude for that reason instead of a
  total that looks complete but isn't. Every response, scoped or not, now
  carries both a `region` field (`null` on a plain call) and a
  `seriesRegionUnknown` field (`null` unless a region was given) — additive,
  so a caller reading only the fields it already knew about is unaffected,
  but one pinning the exact key set of the old response will see two new
  keys where it didn't before. Scoping is backed by two new indexes,
  `books(region, asin)` and `series(region)`; the migration that creates
  them takes a brief `SHARE` lock on `books` on deploy — writes pause, reads
  do not, for the few seconds the index build takes at the current corpus
  size.

## [1.18.3]

No endpoint, parameter, response shape, field or status code moved — every
change here is to the ReDoc documentation page, not the API it describes.

### Changed
- **The ReDoc page now uses the logo's own colours, and gives its samples
  more room.** The sidebar was near-white at 260px and the right panel held
  response samples at 40%, so a fully populated sample wrapped awkwardly
  while the description column beside it ran half empty. The sidebar is now
  300px wide on a near-black navy sampled from the logo artwork, with an
  orange accent taken from the same source; the right panel is 46%. The
  centred "Libex (version)" heading that used to sit over the introduction
  is gone — the logo above it already says Libex — and the version now
  appears as a small line beneath the logo instead.

### Security
- **Closed a script-injection hole in the ReDoc page.** The page builds its
  own inline `<script>` block and writes the API's OpenAPI URL, ReDoc's
  theme, and Libex's own version string into it. It used `json.dumps` to do
  that, which produces valid JSON but does not escape `<`, `>` or `&` — a
  value containing `</script>` closed the tag early and let arbitrary markup
  run in its place. The version string is the one of the three that isn't
  fixed by the code: it comes from a configuration setting an operator can
  override, not from anything a caller of the API can influence, so this was
  not reachable through a request against Libex. It is fixed regardless, by
  escaping all three values before they reach the page rather than relying
  on the version string staying trusted. Anyone self-hosting from `main`
  since the ReDoc page's restyle shipped should update.

## [1.18.2]

No endpoint, parameter, response shape, field or status code moved — every
change here is to how the API stack, the seeder stack, and Postgres reach
each other.

### Changed
- **A VPN proxy no longer needs a network created ahead of time.**
  `AUDIBLE_PROXY_URL` (API stack) and `SEEDER_PROXY_URL` (seeder stack) used
  to require connecting a proxy container to `libex-proxy`, a network the API
  stack created and the seeder stack joined as external — coupling the two
  stacks together for VPN alone, even for an operator running no seeder at
  all. A proxy container is now added directly as a service in whichever
  compose file needs it, and reached there by service name over that stack's
  own default network — no shared network to create or join for a proxy.
  `libex-proxy` no longer exists; a proxy container currently attached to it
  needs to move into the compose file of the stack it serves. This does not
  remove the seeder's deploy-order dependency on the API stack: the seeder
  still joins a network the API stack creates first, `libex-db`, described
  under Fixed below — the requirement's cause moved from the VPN network to
  the database network, it did not disappear. It also gives up the one thing
  `libex-proxy` offered that nothing here replaces: attaching a VPN sidecar
  used to need no edit to a repo-tracked file, only a container joined to an
  existing, otherwise-empty network; a proxy is now a service definition in
  `docker-compose.yml` or `docker-compose.seeder.yml`, so a git-backed
  Portainer stack needs a fork to add one.

### Removed
- **`DB_HOST`** is retired, one release after it was introduced. The seeder
  now reaches Postgres directly over the `libex-db` network described below,
  at its container name, instead of a Docker host address configured through
  this variable. Safe to remove from the seeder stack's environment.

### Fixed
- **The seeder reaches Postgres over a private Docker network instead of the
  host's published port.** 1.18.1 had it connect through `DB_HOST:5432` — the
  Docker host's own address — which meant Postgres had to publish port 5432
  to every interface so a container in the seeder's own Compose project
  could reach it at all. The API stack now creates a `libex-db` bridge
  network, and the seeder stack joins it as external, reaching Postgres
  directly at its container name, `libex-postgres:5432`.

### Security
- **Postgres's published port now binds to loopback by default instead of
  every interface.** `"5432:5432"` accepted a connection from anywhere that
  could reach the host; `${DB_BIND:-127.0.0.1}:5432:5432` accepts one only
  from the host itself. This is a behaviour change an existing operator will
  feel: anyone reaching Postgres from another machine — a GUI client over a
  LAN or VPN, without an SSH tunnel — loses that access on upgrade, with
  nothing warning them; the container starts fine and the port simply stops
  answering. Set `DB_BIND=0.0.0.0` to restore the previous, all-interfaces
  behaviour. The seeder is unaffected either way, since it now reaches
  Postgres over `libex-db` rather than this port.

## [1.18.1]

### Fixed
- **The seeder now deploys as its own stack, not a profile inside the API's
  compose file.** 1.18.0 shipped it as `libex-seeder`, a service in
  `docker-compose.yml` behind a `seeder` compose profile — but each of
  Libex's standalone scripts deploys as its own stack with its own VPN exit,
  the way `scripts/backfill_chapters.py` and `scripts/refresh_corpus.py`
  already run, and a compose profile can't express that: pasted alone into a
  stack of its own, a profile-gated service deploys nothing. Checked with
  `docker compose config`, the file resolves to `services: {}` and exits 0;
  run for real with `docker compose up -d`, it instead errors with "no
  service selected" and exits 1. Either way, following the 1.18.0 README to
  enable it this way did not produce a running seeder.

  `libex-seeder` and the `seeder` profile are gone from `docker-compose.yml`.
  In their place is a new file, `docker-compose.seeder.yml`, meant to be
  pasted into a stack of its own — no profile, and no `depends_on` on the API
  or the database, since Compose refuses a dependency on a service outside
  the file it's deploying. It reaches Postgres through a new required
  `DB_HOST` variable — the Docker host's address, at the API stack's
  published `5432` — instead of the `postgres` hostname that only resolved
  on the API stack's own network, and joins the API stack's existing
  `libex-proxy` network rather than creating one of its own.
  `COMPOSE_PROFILES=seeder` and `--profile seeder` no longer do anything;
  deploying `docker-compose.seeder.yml` is what starts the seeder now, and
  stopping or removing that stack is what stops it. `.env.example` and the
  README's configuration table document the seeder stack's environment
  separately from the API's own. The one-time startup warning for the
  retired `SEEDER_ENABLED` variable, which pointed operators at the old
  profile, now names the new stack instead. No endpoint, parameter, response
  shape, field or status code moved.
- **The documented chapter-backfill launch command now reaches the
  database.** The `docker run` example in `scripts/backfill_chapters.py`
  joined only the VPN-exit network, but the `DATABASE_URL` it also sets
  points at the `postgres` hostname, which resolves only on the API stack's
  own network. A container started exactly as documented could not connect
  to the database. The example now joins both networks.

## [1.18.0]

Nothing here changes the API itself: no endpoint, parameter, response shape,
field or status code moved. What changed is how the seeder — the background
process that keeps Libex's own catalog current — is deployed and run.

### Added
- **The seeder now runs as its own container, not inside the API process.**
  It used to start from the API's own startup routine, which runs once per
  worker process — the bundled compose file runs six — and neither of its two
  loops claimed the authors, series or narrators it walked, so all six woke
  within moments of each other and worked through the identical due-for-
  refresh list before any of them had recorded finishing: one seeding cycle
  made six times the intended number of Audible requests, at a sixth of
  `SEEDER_REQUEST_DELAY`'s configured spacing, from a single address, without
  covering any more ground than one process alone would have. It has been off
  in production for over a month as a result. The seeder now ships as
  `libex-seeder`, a separate container behind the compose file's `seeder`
  profile (`docker compose --profile seeder up -d`, or
  `COMPOSE_PROFILES=seeder` in the stack environment) that runs as a single
  process, on its own dedicated Audible exit (`SEEDER_PROXY_URL`, kept apart
  from the API's own `AUDIBLE_PROXY_URL` so the two kinds of traffic can never
  share an exit by accident). Stopping it (`docker stop`) waits for any writes
  already queued from the current cycle to land before the process exits,
  rather than killing them mid-write. Because the seeder is now its own
  process, `WEB_CONCURRENCY` no longer has to stay at `1` to run it safely —
  the two used to be mutually exclusive and are not any more.

### Removed
- **`SEEDER_ENABLED`** is retired. Whether the seeder runs is now whether the
  `libex-seeder` container is running, not a flag the API process reads —
  starting that container is the enable decision. If `SEEDER_ENABLED` is
  still set, Libex logs a one-time warning at startup and ignores it — safe
  to remove from your environment.

## [1.17.0]

### Added
- **Four new response headers report request identity, data provenance, and
  completeness, and are readable from browser JavaScript for the first
  time.** `X-Request-Id` is a random id minted fresh for every response —
  never taken from an id you send — so a specific request can be quoted back
  in a bug report; `PRIVACY.md` now documents it, including what it does and
  doesn't let anyone find out about you. `X-Libex-Source` names where the
  entity data in the response actually came from: `audible`, `cache` or `db`
  alone, or `mixed; audible=2; cache=1` (one count per contributing source)
  when a bulk or list response drew from more than one. It's absent whenever
  a response carries no entity to attribute a source to, or when the source
  of what it does carry can't be fully established — a partial tally is
  never sent. On a route that can filter its results, the header names only
  the sources of what's actually in the body, never a tally taken before
  filtering removed some of it. `X-Libex-Source` is new on `/book/{asin}`,
  `/book` (bulk), `/book/{asin}/chapters` (and its legacy alias
  `/book/chapters/{asin}`), `/series/{asin}`, `/series/books/{asin}`,
  `/series/{asin}/books`, and `/author/{asin}`.

  `X-Libex-Complete` and `X-Libex-Incomplete-Reason` are stamped on that same
  set of routes now too. `X-Libex-Complete` already existed, on the two
  `/author/books` routes only, since 1.15.0, through a separate completeness
  check this doesn't touch. It asserts element coverage: `false` means the
  body is missing one or more elements the caller asked for, never merely
  that something went wrong internally on the way to a complete answer. On
  `/book` (bulk), `/series/books/{asin}` and `/series/{asin}/books` — the
  routes that resolve more than one book through Libex's shared fetch path —
  `X-Libex-Complete` reads `false`, with `X-Libex-Incomplete-Reason` naming
  why, whenever the body actually falls short of what was requested: a
  requested ASIN Audible has no record of at all, including one it answers
  with a titleless placeholder for rather than a 404; a title Audible does
  return in full but hasn't released yet, which Libex deliberately filters
  out of the body, and which the same check then can't tell apart from a
  genuinely nonexistent ASIN once it's gone (`hydration-not-found` for all
  three); or part of the request failing outright with the DB or cache
  backstop unable to recover every ASIN that failed (`hydration-failed`).
  `/book/{asin}` shares the same fetch path underneath, but coverage of a
  single requested book is all or nothing: either it comes back — from
  Audible, or recovered whole from the DB or cache backstop during an
  outage — and the route always reads `true`, or it doesn't and the request
  is a plain 404 with no facts headers at all. There is no in-between
  response for a single-ASIN request to be incomplete about.
  `/book/{asin}/chapters` (and its legacy alias), `/series/{asin}` and
  `/author/{asin}` still always read `true` for the same reason — each
  resolves one entity through a path with nothing partial to report; it
  either answers in full or the request 404s. `discovery-incomplete` and
  `hydration-deadline` remain part of the fixed vocabulary but aren't
  triggered by anything shipping today — the one caller that imposes a
  hydration deadline, the `/author/books` walk-then-hydrate routes, marks
  completeness through its own separate check and never opens this ledger
  at all.

- **`cache` is now a real parameter on `/quick-search` and its
  Audiobookshelf-compatible twin, `/{region}/quick-search/search`.**
  Neither route took it before. Once suggestions resolve to a list of
  ASINs, it governs the same thing it does on `/book/{asin}`: Libex's stored
  copy of a book is served when one exists, and `false` forces a fresh
  Audible fetch. Defaults to `true`.

### Changed
- **`cache` now defaults to `true` instead of `false` on six existing
  routes: `/book/{asin}`, `/book` (bulk), `/series/{asin}`,
  `/series/books/{asin}`, `/series/{asin}/books`, and `/author/{asin}`.** A
  request that omits the parameter now gets Libex's stored copy when one
  exists — at most 24 hours old — instead of always reaching Audible fresh.
  No field, response shape or status code moved, and nothing on the response
  says the data came from a cache unless you read the new `X-Libex-Source`
  header above. If you need a guaranteed-live answer on every request, pass
  `?cache=false` explicitly — it still forces a fresh Audible fetch exactly
  as it always has. `/search` and `/narrator/books` are unaffected — both
  fetch live regardless of the value, and it stays `false` by default on
  them. Separately, and worth knowing now that eight routes default to
  reading it: the `CACHE_ENABLED` environment variable, set to `true` in the
  shipped `docker-compose.yml`, has never actually governed anything in
  Libex — it parses into a setting nothing reads. An operator who sets it to
  `false` expecting to disable caching gets no such effect and, as of this
  release, more caching than before, not less.

- **Passing `cache=false` now marks the response `Cache-Control: no-store`
  on every route that takes the parameter**, not only the two
  `/author/books` routes that already did this. Most of these routes
  previously sent no `Cache-Control` header at all, so an explicit request
  for a fresh answer could still be handed back stale by anything caching in
  front of Libex on the very next identical request. Passing `cache=true`,
  or omitting it on a route that now defaults to it, sends no
  `Cache-Control` header, the same as before.

### Fixed
- **A concurrent write could permanently strand an author's book under a
  duplicate, asin-less author row instead of the real one.** Adding an asin
  to an author record already stored without one — the normal path the first
  time Audible's answer includes it — runs as a targeted `UPDATE` on that
  row. When two writes raced to upgrade the same author at once, the loser's
  `UPDATE` correctly failed and rolled back, but it then handed the caller
  back the id of the row it had just failed to update — still asin-less —
  instead of the row the winner actually produced. The book being written at
  that moment got linked to the stranded duplicate rather than the author's
  canonical row, and stayed invisible in that author's book listing from then
  on, since every listing lookup resolves through the canonical, asin-bearing
  row and has no way to know the duplicate exists. The equivalent recovery
  for a losing insert (no prior asin-less row at all) already re-queried and
  returned the winner correctly; the upgrade path now does the same. This is
  not specific to running multiple server processes — two background writes
  inside a single process are enough to race, and a prolific author's
  catalogue is deliberately split across several of them.

- **`/series/books/{asin}` and its `/series/{asin}/books` alias now honour
  `cache` for the books they return, not only for the series' own list of
  book ASINs.** Passing `cache=true` only ever affected which read resolved
  that ASIN list; fetching each book in it was unconditionally live on every
  request regardless of the flag, so a caller relying on `cache` for this
  route got no benefit from it past the ASIN lookup — every request
  re-fetched every book in the series fresh from Audible and rewrote it to
  cache, even when the series itself hadn't changed since the last call.
  Confirmed in production logs: three requests to the same series, roughly
  1.5 seconds each, zero cache hits on any of them, and 45 redundant writes
  back to cache for books nothing about the request had changed. `cache`
  now governs book hydration on these two routes the same way it governs
  the ASIN lookup — `true` (the default; see Changed above) serves Libex's
  stored copy of each book, up to 24 hours old, when one exists, and
  `false` still forces every book fetched live, exactly as it always has.

- **`X-Libex-Complete`, on the wire since 1.15.0, was invisible to browser
  JavaScript.** `fetch()` and `XMLHttpRequest` hide any response header a
  server doesn't name in `Access-Control-Expose-Headers`, and Libex never
  named it there — so a browser-based caller had no way to read a header
  the two `/author/books` routes have been sending for a full minor version.
  It's included in the header-exposure registry added above and is now
  readable from JS, along with the other three headers described there.

- **`X-Request-Id` was missing from the OpenAPI schema `/docs` and `/redoc`
  generate.** It has been stamped on every response since it was introduced
  above, but nothing in the generated documentation named it, so a caller
  reading `/docs` had no way to learn it existed. It's now declared there on
  the same routes that already document `X-Libex-Complete`/`X-Libex-Source`;
  the header itself still reaches every response Libex sends, including ones
  outside that set, and its description says so rather than implying the
  documented routes are the only place it appears. The `X-Libex-Incomplete-Reason`
  values documented alongside it now explain what each of the four reasons
  means and whether retrying is worth it, replacing a bare list of the names
  with no explanation of any of them.

- **The README's list of what Libex captures was missing the `Host` header**,
  which has been logged since the domain migration announcement shipped and
  was never disclosed. It records only which hostname a request came in on,
  used to tell `libex.lostcartographer.xyz` traffic apart from `libexdb.com`
  traffic while both serve the same instance.

- **`PRIVACY.md`'s answer on deleting one logged line from Axiom read as an
  open question rather than an honest one.** It previously lumped the Axiom
  copy in with the same general uncertainty raised about that store's
  internals elsewhere on the page. It now says plainly that whether a single
  event can be removed from Axiom isn't established, so the answer defaults
  to no — the retention schedule already described is what actually clears
  that copy. A deletion that does succeed would be more than this page
  promises, not a broken promise.

## [1.16.0]

### Added
- **`/narrator/books` now accepts a `page` parameter, lifting a hard cap that
  silently limited every narrator's catalogue to 50 books.** The route took a
  `limit` parameter described as "Results per page (max 50)" while having no
  page parameter at all, so the description promised pagination that didn't
  exist — a caller who read it reasonably assumed there were more pages to
  ask for, and had no way to reach them. Scott Brick alone has narrated over
  a thousand titles; a lookup for any narrator with more than 50 books
  returned only the first 50, permanently, with no parameter that reached
  the 51st.

  `page` is 0-indexed and accepts 0 through 9, the same range already
  enforced on `/search` and for the same reason: Audible's catalog search
  plateaus at 500 results per query and, past that point, re-serves the
  previous page's exact content indefinitely under a 200 status rather than
  erroring, so paging further would hand back duplicates disguised as new
  results. With `limit` still capped at 50, the reachable ceiling for a
  narrator's catalogue moves from 50 books to 500. Omitting `page` returns
  exactly what the route returned before today — the parameter is optional
  and defaults to page 0, so no existing caller's response changes. The
  `limit` description was also corrected to say what it actually does:
  "Maximum results (max 50)", not "Results per page."

  **Past 500 books, the ceiling still holds.** This does not add a way to
  walk a narrator's full catalogue beyond what a single Audible search will
  hand back — a narrator with more than 500 titles is still only reachable
  up to that point.

## [1.15.3]

### Fixed
- **An author with more than one stored name spelling came back empty.**
  Authors are keyed by ASIN, region *and* name, so a later fetch that found
  Audible now spelling a name slightly differently — an accent, a middle
  initial, a punctuation change — inserted a second row for the same author
  rather than replacing the first. Reading the author back matched only on
  ASIN and region, so as soon as a second row existed the read no longer knew
  which one to return and answered with nothing at all, as if the author had
  never been stored. This was hitting real authors continuously in
  production, some many dozens of times over.

  The read now collects every row for that author and merges them: the
  longest description, the first non-blank image, the newest `updatedAt`, and
  the union of genres across all rows, so a caller sees everything that was
  ever recorded rather than whichever row happened to be picked. Nothing
  about this stops new spellings from creating new rows in the first place —
  that write-side duplication is unchanged — so the same author can still
  gain rows over time; this only makes sure a read no longer loses the
  author because of it. No field, endpoint or response shape changed, and a
  failed read is now logged with the reason instead of failing silently.

## [1.15.2]

### Changed
- **Building and serializing a large book list — an author's full catalogue,
  a bulk `/book` request, or either of the two uncapped `/db/*` list routes —
  now happens off the request-handling thread once the list is large enough
  to be worth the move.** Turning that many rows into response objects and
  JSON is real CPU work, and it used to run inline on the same thread that
  answers every other request a worker is holding; a big enough list could
  hold up everything else on that worker while it ran. That work now moves to
  a separate thread once a response reaches 200 items — a size only an
  author's full catalogue or a near-cap bulk `/book` request realistically
  reaches; every smaller response is still built exactly as before, inline.
  The bytes returned are unchanged: the offloaded path reproduces the same
  validation and JSON-encoding step for step, so what a caller receives —
  body, status code, and any headers a route set — is identical either way.
  This does not make a large response itself any faster; most of its time is
  spent well before this step, fetching from the database, and this step
  costs the same wall-clock time wherever it runs. What changes is that other
  requests sharing the same worker are no longer stuck behind it while it
  runs. No endpoint, parameter, response shape, field or status code moved,
  and the two `/db/*` list routes remain uncapped and still return the
  complete set.

## [1.15.1]

### Changed
- **`/author/books/{asin}` makes fewer upstream requests for the same books.**
  Building an author's title list walks their catalogue one category at a
  time, and each category was then re-walked under four more sort orders to
  dig past the depth limit a single sort can reach. That limit applies per
  sort *and* category, so a category holding fewer titles than the limit was
  already read in full on the first pass — the four extra walks could only
  return the same titles in a different order. Those categories are now
  skipped, cutting up to four requests each.

  The set of books returned is unchanged. A category large enough to actually
  hit the limit is still walked under every sort, and a category whose first
  pass came back short — a page that failed to load, one the batch never
  returned, or one whose body came back unusable — is treated as unread and
  walked in full rather than assumed finished, rather than trusting a total
  that was recorded before the shortfall happened. Fewer requests means more
  authors finish inside the request's time budget, and a category the probe
  had already read in full is no longer wrongly counted as owed work when
  judging whether the request ran out of time — between the two,
  marked-incomplete responses should get rarer.

  **What this does not cover.** The one page this doesn't retry is a
  category's very first probe page, the one that decides whether the category
  is worth a second look at all — if that page itself fails to load or comes
  back unusable, the category is treated as having nothing new, the same as
  it would be if it genuinely had nothing, and it is not walked further. No
  endpoint, parameter, response shape or field changed.

### Fixed
- **A page Audible sent back unreadable could make an author's book list come
  back empty and still get cached as a complete answer for a full day.**
  Building the list reads many pages, one category and sort order at a time,
  and a `200` response whose body wasn't shaped the way the code expected —
  missing the list of books, or carrying something other than a list where
  one was expected — was treated the same as a page that had genuinely
  finished, in five of the six places a page gets read. That included the
  very first page of the very first pass, which runs on every author lookup:
  an author with three hundred books could come back with zero, nothing
  recorded as having gone wrong, and the empty result stored as a finished
  walk for the standard 24-hour cache lifetime.

  All six of those reads now treat an unreadable body as a failure rather
  than as "nothing here." A walk that lost a page this way no longer reports
  itself clean, so it is not cached as complete — the next request tries
  again instead of being served the same short answer for the rest of the
  day.

  **One case gives up ground the old code shouldn't have taken.** Where a
  page's body carried a believable total-results figure but nothing usable
  in the list of books itself, the old code sometimes trusted that figure
  and returned whatever partial set it had managed to read — as few as fifty
  books out of five hundred — and called it complete for the day anyway.
  That partial credit is gone: a page shaped like this is no longer trusted
  at all, even for the count. The cost is a request that could have returned
  fifty books now returns none of them; the trade is that the next request
  gets a real attempt instead of the same fifty standing in for five hundred
  until the cache expires. This only applies where the page's body already
  came back malformed — a normal, complete page is read exactly as before.
  The legacy `/author/{asin}/books` route changes identically. No endpoint,
  parameter, response shape or field changed.
- **A slow `/author/books/{asin}` request now returns what it has instead of
  timing out with nothing.** The endpoint had a time budget, but it was set
  longer than the gateway in front of it waits — so it could never actually
  take effect, and a request that ran long was abandoned by the gateway before
  the budget noticed. Worse, the budget only ever covered the first half of the
  work (finding the author's titles); fetching the books themselves was
  unbounded, so the real worst case was the budget plus however long that took.

  Both halves now share one budget for the whole request, set inside the
  gateway's window. A request that reaches it returns the books it managed to
  fetch, marked `X-Libex-Complete: false` and `Cache-Control: no-store`, rather
  than failing outright. Books it could not fetch in time are served from
  Libex's own stored copy where one exists.

  **What this does not do.** If the shortfall was in fetching the books rather
  than in finding them, nothing re-fetches the missing ones afterwards — the
  author's title list is still completed in the background, so the next
  request starts from a warm list, but it attempts the books live again and
  can fall short again. An author whose catalogue is simply too large to
  hydrate inside the window will keep returning marked-incomplete until that
  work is reduced. The legacy `/author/{asin}/books` route changes
  identically. No endpoint, parameter, response shape or field changed.
- **The bundled compose file now passes through the Audible proxy and Axiom
  logging settings it has always documented.** `AUDIBLE_PROXY_URL`,
  `AXIOM_TOKEN` and `AXIOM_DATASET` have long been in `.env.example` and the
  README, and the app reads all three — but `docker-compose.yml` never named
  any of them in the service's `environment:` block, and Compose does not
  inject a host `.env` value into the container unless it is named there.
  Setting any of the three in `.env` for a deployment run from this repo's
  compose file as-is had no effect: Audible traffic left by the container's
  own address instead of the configured proxy, and nothing shipped to Axiom no
  matter what token was set. All three now pass through, defaulting to the
  same off/empty behaviour as an unset value always had. This is a deployment
  fix only — no endpoint, parameter or response changed, and it has no effect
  on a deployment that already sets these at the stack or environment level
  rather than through this file.

## [1.15.0]

### Changed
- **A book's `isListenable`, `isAvailable` and `isBuyable` now read `true`
  when Audible does not say otherwise.** Previously a response that simply
  omitted the field was recorded and returned as `false`, which claimed a
  book was not listenable on no evidence at all. Silence is now carried as
  "unknown" through the write path and resolved to `true` on the way out,
  matching how the upstream catalogue is read elsewhere. This affects
  `/book`, `/search`, `/new-releases` and `/coming-soon`.

  **One caveat worth knowing if you consume these fields.** Books already
  stored before this release kept whatever the old rule wrote, and a later
  response that omits the field no longer overwrites what is stored — so a
  book recorded as `false` under the old rule stays `false` until Audible
  states otherwise, even though a live lookup of the same book now reports
  `true`. Nothing rewrites those rows.
- **The `category` parameter on `/new-releases` and `/coming-soon` now
  rejects anything that is not a number.** A non-numeric value previously
  travelled on into the cache key and the upstream request; it now returns
  `422`.
- **Writing a batch of freshly fetched books issues far fewer statements per
  book.** 1.13.4 already grouped a background write into transactions of
  fifty books instead of one; within each of those transactions, every book
  still ran its own insert, its own genre and narrator statements, and so on.
  Books in a transaction are now written with one statement per kind of row —
  one for all fifty book rows, one for their genres, one for their pivots —
  instead of one of each per book, cutting a prolific author's catalog from
  roughly ten statements a book to close to one. Every write is still the
  same upsert with the same merge rules; this only changes how many
  statements carry them.
- **A background write that fails from database contention is now retried
  before falling back to writing the batch one book at a time.** A lock
  conflict with the seeder or a dropped connection used to send the whole
  transaction straight to the slow per-book path. It now gets up to two more
  attempts, each in a fresh transaction and spaced out with a short,
  randomized delay so that several workers backing off the same conflict
  don't collide again at the same moment. Only failures a retry can plausibly
  fix are retried — a lock conflict or a dropped connection, not a value the
  schema rejects — so a genuinely bad book still falls through to the
  per-book path on the first attempt.
- **The backlog of books waiting to be written in the background is now
  capped, and a full backlog is shed rather than left to grow.** Previously
  nothing bounded how many background writes could be queued at once,
  including while Postgres itself is unavailable, so a sustained outage could
  build an unbounded amount of queued work in memory. Once roughly 5,000
  books' worth is queued or in flight, a further batch is skipped instead of
  queued, and a warning is logged summarizing how many books and how many
  batches were shed. A shed book is not lost: every request still gets its
  answer, and the book is written on the next request that fetches it. This
  only engages while the database is degraded; ordinary traffic never
  approaches the cap.
- **Complete author-books responses can now be cached by a CDN, and expire
  there at the same moment Libex's own copy does.** Libex previously sent no
  caching instructions at all, so a cache sitting in front of it had nothing to
  act on and forwarded every request. A complete response now carries
  `Cache-Control: public, max-age=300, s-maxage=<seconds>`, where the shared
  figure is the exact time remaining on Libex's own stored copy — so the two
  lapse together rather than the CDN holding an answer after Libex has moved
  on. A response assembled by a fresh walk gets a short five-minute shared TTL
  instead: its copy is stored in the background and may not have been written
  yet, so there is no remaining life that can honestly be quoted. Incomplete
  responses continue to carry `no-store` and are never cached anywhere.

- **A partial author-books result now says so, and is never cached as though
  it were complete.** An author's catalogue is assembled by walking Audible
  across several sources, and for a very prolific author that walk can run out
  of time before it finishes. Previously the shortened list was returned with a
  plain `200` and no indication that anything was missing, and it was written to
  the cache — so once the cache began serving the default path, a partial answer
  could be handed to everyone for up to fifteen minutes with nothing saying it
  was partial.

  Three things change. Every successful response now carries an
  `X-Libex-Complete` header, `true` or `false`, so a caller can tell. It
  describes the books actually returned, not merely whether the catalogue
  walk finished — a request whose books could not all be fetched is reported
  incomplete even when the list of them was whole. An incomplete response also carries
  `Cache-Control: no-store`, so a cache in front of Libex cannot hold a partial
  answer and serve it on Libex's behalf. And an unfinished walk is no longer
  written to the cache at all — instead it is finished in the background, with
  a time budget no caller is waiting on, and the **complete** result is what
  gets stored. The next request for that author is then served a whole
  catalogue rather than the shortened one.

  The status code stays `200` and the response body is unchanged — still the
  same list of books, in the same shape, with the same fields. A client that
  ignores the new header behaves exactly as it did before. If you rely on
  receiving a complete catalogue, check `X-Libex-Complete`.

  One case is deliberately left expensive rather than made quietly wrong: if the
  background walk cannot finish either, after two attempts that author is simply
  not cached, and every request re-walks and returns a marked-incomplete result.
  Storing the partial would be cheaper but would mean a cached answer could no
  longer be trusted to be complete, which is the guarantee the header exists to
  make.
- **`/author/books/{asin}` now serves cached results by default.** The `cache`
  query parameter defaulted to `false`, so the 24-hour cache only ever served
  callers who explicitly passed `?cache=true` — which meant there was no such
  thing as a warm request on the default path. Every request without the flag
  walked Audible in full, and for a prolific author that walk runs to hundreds
  of upstream requests and frequently exceeded the proxy's timeout, returning a
  504. The result was already being written to the cache on every walk;
  only the read was switched off, so it was being stored for almost nobody.
  The default is now `true`: a request that does not name the parameter is
  served from cache when a fresh entry exists, and still performs the full live
  walk when one does not. `?cache=false` is unchanged and still forces a fresh
  walk — and such a response is now also marked `no-store`, so a cache
  between you and Libex cannot answer the next identical request on its
  behalf and quietly undo the very thing the flag asked for.

  **What this changes for callers.** No endpoint, parameter, response shape or
  field moved — the difference is the freshness of what you get when you do not
  pass the flag. A cached answer is at most 24 hours old, and is always a
  complete catalogue — an unfinished walk is never cached at all, as described
  in the entry above. A cache miss is unaffected and still returns live data.
  If you require a guaranteed-live answer on every request, pass `?cache=false`
  explicitly. The legacy `/author/{asin}/books` route changes identically.
  `/author/{asin}`, which returns a single author profile rather than walking a
  catalog, is deliberately unchanged.
- **The expired-cache purge stops on a batch that reports no row count, not
  only on one that reports zero.** The purge deletes in batches and ends the
  pass when a batch removes nothing. A database driver is not obliged to
  report how many rows a statement touched — the convention for "unavailable"
  is `-1` — and an exit written against zero alone would never fire against
  that, leaving a background worker issuing deletes against a table it had
  already emptied. The driver Libex uses reports these counts faithfully, so
  nothing was doing this; the guard is against a future driver or dialect
  change rather than an observed fault.

### Fixed
- **A book's VVAB (virtual voice audiobook) status was never being saved.**
  `isVvab` has had a column, a filter and an `/db/vvab` endpoint for months,
  but nothing in the write path actually read it from Audible's response — a
  new row was always inserted with it false, and an existing row's value was
  never touched on a later write. It is now merged the same careful way as
  the other flags below, and a fresh write correctly sets it from Audible's
  answer. This does not repair anything already stored: every book written
  before this release still reads false regardless of its real status, and
  nothing here rewrites those rows. The database only sees a book again when
  something asks for it, and the seeder never revisits a released title once
  it has one, so `/db/vvab` will keep under-reporting until each affected book
  happens to be requested again.
- **An explicit `null` for `isListenable` or `isBuyable` was saved differently
  depending on whether the book was new or already stored.** Inserting a book
  with the field explicitly null wrote `true`; updating one with the same
  input wrote `false`, because the two paths read the missing value through
  different defaults. Both now read it the same way: silence keeps whatever
  is already stored, and an explicit `true` or `false` from Audible always
  overwrites.

### Security
- **A locally built image no longer copies the whole working directory into
  itself.** There was no `.dockerignore`, so `COPY . .` swept in whatever
  happened to sit beside the source — including `.env`. Published images were
  never affected, because CI builds from a clean checkout where those files do
  not exist, but that was luck rather than design. The build now admits only
  what the image actually needs.
- **Every dependency in the published image is now pinned and cryptographically
  verified at install time.** The image and CI previously installed from a list
  that pinned Libex's own direct dependencies by version but left everything
  those pull in — the large majority of what actually ends up installed —
  free to resolve to whatever the index offered at build time, with nothing
  checking that what arrived was what the maintainers published. Both now
  install from a generated lock that pins every package, direct and indirect,
  to one version and verifies each against recorded SHA-256 hashes; a
  substituted or altered archive fails the build instead of shipping. This
  matches how the base image (pinned by digest) and the bundled documentation
  assets (checksum-verified) were already handled. No dependency changed
  version as part of this — the lock records what was already resolving.
- **The test runners no longer ship inside the published image.** `pytest` and
  its plugins were declared alongside the application's own dependencies, so
  they — and the packages they pull in — were installed into the image that
  runs in production, which has no tests to run. They now live with the rest
  of the development tooling and are installed only where tests actually
  execute. Six packages left the image; nothing the application imports at
  runtime changed.
- **The tools CI uses to lint and audit are now pinned and verified too, and
  run isolated from the application.** The audit tool in particular was
  previously installed unpinned and unverified — the one step responsible for
  reporting known vulnerabilities was the least protected install in the
  build, and an unpinned version also meant an upstream release could fail
  every branch with nothing in the repository having changed. It is now
  version-pinned and hash-verified like everything else, and installed into
  an environment of its own: its own dependencies overlap the application's,
  so sharing an environment let it quietly replace packages that had just
  been verified, and then audit the result rather than what actually ships.
  The audit now names the locks directly, so what is checked is exactly what
  is shipped.


## [1.14.0]

Nothing here changes the API itself: no endpoint, parameter, response shape,
field or status code moved, and every request returns exactly what it did
before. What changed is how Libex runs, what it logs, how much of the machine
it asks for, and — the part worth reading before upgrading if you share an
outbound address — how much it asks of Audible at once.

### Added
- **Libex can now serve requests from several worker processes instead of
  one.** A new `WEB_CONCURRENCY` setting controls how many, and the bundled
  compose file sets it to `6`; `1` restores the previous single-process
  behaviour exactly, from the stack's environment alone with no rebuild. This
  answers a specific fault. Libex handles every request on a single event
  loop, and when one request held that loop long enough, everything behind it
  waited. `/health` showed it most plainly: it reads no database, no cache and
  nothing over the network, so it has nothing of its own to be slow about, and
  it was seen taking more than twenty seconds — past the thirty the reverse
  proxy in front of it waits before giving up. Both public hostnames were
  reported down in the same moment while the container stayed up and was never
  restarted, and it recurred day after day. With more than one worker, all of
  them accept from the same listening socket, so a worker whose loop is
  blocked stops accepting and the others take the new connections.

  **What this does not do is prevent that, or recover from it.** Requests
  already accepted by a blocked worker hang exactly as they did before, and
  nothing brings that worker back: the supervisor asks each worker whether it
  is alive on a separate thread which goes on answering while the loop is
  stuck, so a wedged worker is never replaced, and the container's health
  check is answered by whichever worker is still healthy. The underlying fault
  happens at the same rate it always did. Fewer callers meet it.

  Raising this above `6` is not free, and neither is leaving it there: the
  worker count multiplies what Libex can have in flight at Audible, so read
  the note on outbound requests below before you upgrade. Leave it at `1`
  while the seeder is
  enabled: the seeder starts inside every worker and nothing coordinates them,
  so six workers walk the same books six times, which is sustained unattended
  traffic from your address for no extra coverage.

  Both the worker count and the raised Postgres connection limit it needs live
  in the bundled compose file. If you run Libex's image from a stack or
  compose file of your own, upgrading gives you neither until you set them
  there: the image passes no worker count of its own, so an unset
  `WEB_CONCURRENCY` means one worker and everything below reads as it did
  before.

- **Every log line and Axiom event now records the process id of the worker
  that produced it.** With one process this was noise; with several it is the
  only way to tell one worker repeatedly in trouble from several occasionally
  in trouble, which are indistinguishable once the lines are merged. The value
  belongs to the server, is identical for every request a given worker
  handles, and says nothing about who sent any of them. Anything parsing the
  plain-text logs should note where it sits: lines now read
  `... - INFO - pid=7 - Request completed` where they previously ran straight
  from the level into the message.

- **A slow `/health` now logs a warning.** `/health` was not logged at all, on
  the reasoning that a check a minute is a day of lines saying nothing. But
  because it does no work of its own, how long it takes is a direct reading of
  whether the event loop is keeping up, and that reading was being discarded.
  A single line is now written at warning level when a health check takes a
  second or longer — high enough above ordinary scheduling jitter to cost no
  false lines, and far below the point at which any caller notices, so a
  healthy process still logs nothing for this path. The line carries the path,
  the status and the duration and nothing else — no user agent, no host header,
  no query string: `/health` takes no input, so there is nothing a caller
  supplied to record.

### Changed
- **Schema migrations now run once before the workers start, rather than
  during application startup.** They are applied by the container's entry
  point, immediately before the server is started. Application startup ran
  them previously, which was safe while there was one process and would not
  have been with six: startup runs once in every worker, and alembic
  serialises nothing of its own — the installed version issues no advisory
  lock, no table lock and no locking select anywhere — so six workers would
  have raced the same schema changes, with the losers failing on objects the
  winner had already created. Behaviour on failure is deliberately unchanged:
  a start against a database that is not reachable yet still boots and serves
  rather than restart-looping. The one visible difference is where that
  failure is reported — it now appears on the container's own output instead
  of in Libex's log stream.

- **Each worker holds half as many database connections, and the bundled
  Postgres is configured for more of them.** The pool is per process, so six
  workers each holding the previous twenty plus twenty of overflow would have
  wanted two hundred and forty. Each process now holds at most ten plus ten,
  which is a hundred and twenty across six workers, and the bundled compose
  file starts Postgres with `max_connections=200` instead of leaning on the
  image default of 100. That raise is load-bearing rather than precautionary:
  after the slots PostgreSQL holds back for superusers, the default 100 leaves
  97 for Libex's own role, which a hundred and twenty does not fit inside at
  all, while 200 leaves 197 and fits it with seventy-seven to spare. If you
  run a single worker this is a straight halving — twenty connections where
  you had forty — which is ample for one process but worth knowing if you had
  tuned anything around the old figure. If you raise `WEB_CONCURRENCY`, or
  point Libex at a Postgres you configure yourself, raise the connection limit
  alongside it.

- **Libex can now have six times as many requests in flight to Audible as it
  could before.** This is the consequence of the worker count that is worth
  weighing before upgrading, and the one you cannot see from the outside.
  Libex bounds its own outbound traffic with two limits: ten concurrent
  requests on the general pool every lookup uses — a figure settled by an
  incident in which sustained traffic from a shared address drew throttling —
  and twenty-five on a wider pool reserved for a single author-books
  request's own fan-out. A call takes
  one or the other and never both, so one process holds at most thirty-five at
  once. Both limits live inside a process and neither is divided by the worker
  count, so what actually reaches Audible is thirty-five multiplied by it:
  thirty-five before this release, two hundred and ten at the default of six.
  If you reach Audible from an address you share with anyone — a VPN exit, an
  office, anything behind NAT — that is the number this release changes, and
  `WEB_CONCURRENCY` is the only setting that moves it.

  Neither limit is divided among the workers, deliberately. Ten is not only a
  share of what a shared address will take; it is also the width one request's
  own fan-out has to pass through. A thousand-ASIN `/books` lookup goes out as
  twenty chunks, which is two rounds at ten permits and ten rounds at two, and
  a gate narrower than a single request's fan-out is exactly what produced
  measured gateway timeouts here before. Holding the deployment-wide total
  flat as workers are added would have meant paying that price again.

  Two hundred and ten is a worst case rather than a working level: it needs
  every worker to be walking a prolific author's catalog in the same moment.
  What that worst case was weighed against: a ladder of
  10, 25, 50, 100, 125, 150, 175, 200 and 250 concurrent requests to Audible
  returned 1122 responses to 1122 requests, every one of them a 200 — no
  throttling, no server errors, no transport failures — and found no ceiling,
  because the run stopped at its own request budget rather than at anything
  Audible did. Two hundred and ten is 84% of the largest figure tried.
  **That ladder ran on a direct path to Audible, not through the proxy the
  public instance actually leaves by**, whose exit address is shared with
  strangers and whose own headroom has never been measured. So the number is
  bounded by a measurement taken on a different path from the one that runs,
  and 250 is the largest figure tried rather than an observed limit. If your
  own outbound path is one you share, treat six as a figure to lower rather
  than a floor.

### Fixed
- **What a caller searched for is no longer written to the container's
  output.** The web server Libex runs on keeps an access log of its own, one
  line per request, and Libex had left it switched on. That line carried the
  query string exactly as it arrived, so `title=`, `keywords=`, `name=` and
  anything else a caller typed appeared in full — beside Libex's own line for
  the same request, where those values are replaced with `REDACTED`. The work
  in 1.13.0 that stopped Libex recording anything a caller typed rebuilt
  Libex's own line and did not touch this one. The access log is now switched
  off at the source, so the text is never assembled rather than assembled and
  thrown away, and it cannot be turned back on from the environment. Anything
  reading those lines out of your container's output will stop finding them:
  Libex's own request line, which records the method, path, status and
  duration with the query redacted, is what remains.

  Two things bound what this exposed, and both matter for judging whether it
  affected you. That line went to the container's standard output only: it was
  never written to Libex's log file and was never shipped to Axiom or any
  other service, so its reach is whatever collects your container's output —
  for the public instance, the server's own logs and nothing beyond them. And
  the address on it was the host that opened the connection, which behind a
  reverse proxy is the proxy rather than the caller, and is what the public
  instance recorded. A deployment that has configured the server to trust a
  forwarded address is the exception: on that setup the line carried callers'
  real addresses beside their search terms.

- **A lookup no longer holds a database connection open while it waits on
  Audible.** Three paths — a bulk book lookup, a series lookup, and fetching
  an author — read from the database first and then went out to Audible with
  the transaction that read opened still in progress. The connection was
  unavailable to anything else for the whole of that wait, which is bounded by
  Audible rather than by Libex: a lookup at the thousand-ASIN limit is twenty
  batches draining through a fixed number of permits. Each worker holds twenty
  connections, so enough of those at once and other requests queued for one
  and gave up after thirty seconds, and any single wait that ran past a minute
  had the database close that connection underneath the request, failing
  whatever database work it had left to do. It also kept an open read
  transaction on the database for that time, which pins the point autovacuum
  can clean up to and so held cleanup off a large, write-heavy table. Each of
  those paths now finishes with the database before it starts waiting on the
  network, and takes a connection again when it next needs one. What comes
  back is identical.

- **Rotating the log file no longer loses lines when more than one process is
  writing to it.** The standard rotating handler does not survive multiple
  writers, and it fails without saying so: each process reaches the rollover
  moment on its own clock, the first renames the file, and every later one
  takes an early exit that leaves it holding an open handle on the file that
  was just renamed and its next rollover time already in the past. It carries
  on appending to the previous day's file, and once retention deletes that
  file the writes land where nothing can open them again. Nothing raises and
  nothing appears on any stream. Rotation is now serialised across processes
  with a lock file, and every process returns to the live file afterwards.
  Nobody running Libex before this release lost anything to it, because there
  was only ever one writer; it is fixed here because that is no longer true.
  `LOG_RETENTION_DAYS=0` turns rotation off entirely and was already safe,
  since every process simply appends to one file that is never renamed.

- **Log lines carrying structured detail no longer print the timestamp
  twice.** Libex renders a line's structured fields inline after the message.
  The timestamp is attached to a line while it is being rendered, which left
  it indistinguishable from a field passed in by the code doing the logging,
  so every line that carried any structured detail at all ended with a second
  copy of the timestamp it already began with — and every Axiom event gained a
  string field duplicating its own event time. This predates everything above
  and affected the plain-text and Axiom output alike.

- **A departing request could cancel an author's catalog walk for everyone
  else waiting on it.** When several requests ask for the same author's books
  at once, one of them performs the walk and the rest wait on its result
  rather than starting their own. That wait was direct, and cancelling a
  coroutine which is awaiting a task cancels the task as well — so a waiting
  request that went away, through a shutdown or a timeout wrapped around it,
  took the shared walk down with it and discarded everything already fetched,
  for itself and for every other request attached to it. A waiting request is
  now insulated and costs nothing but its own place in the queue when it
  leaves. Cancellation still travels the other way by design: if the request
  performing the walk is itself cancelled, the walk ends and the waiters end
  with it, because that walk runs on that request's own database session and
  leaving it running against a session nobody owns would strand a connection
  from a pool shared with the seeder and every background writer.

## [1.13.4]

### Changed
- **Libex now holds a connection to Audible open for two minutes between
  requests instead of five seconds.** Libex keeps a pool of connections to
  Audible so that a burst of outbound calls — fetching a prolific author's
  books can mean dozens — reuses an already-negotiated connection rather than
  setting up a new one each time. The HTTP library discards an idle connection
  after five seconds by default, and that is shorter than the gap *between*
  requests rather than the gap inside one: a lookup arriving more than five
  seconds after the last Audible traffic found the pool empty and negotiated a
  connection from scratch for every call it was allowed to have in flight at
  once, which for one author's books is twenty-five. Two minutes is the longest
  idle gap measured to still find a live connection waiting at Audible's end —
  gaps of one, six, twenty, thirty, sixty and a hundred and twenty seconds all
  reused one, where at the old five-second default a six-second gap discarded
  the entire pool — and the value sits there rather than higher because holding
  a connection past the far end's own idle limit only produces ones it has
  already closed. What this avoids is setup work, not lookup work: no endpoint,
  response shape, field or status code moved, and no request returns different
  data than it did before. The saving was not resolvable above run-to-run
  variation when measured on a direct path to Audible, and it has not been
  measured on the public instance, whose outbound traffic takes a longer route
  where setting up a connection costs considerably more. Expect it to help most
  where it was hardest to measure, and treat the gain as expected rather than
  demonstrated.
- **Libex now writes a batch of freshly fetched books to its database in far
  fewer transactions.** After a bulk lookup, Libex stores what it fetched in
  the background. It did that one book at a time and committed twice for each
  — once for the book, once for its cached copy — so putting away a prolific
  author's thousand-book catalog meant two thousand separate transactions.
  Books are now written fifty to a transaction with their cached copies
  alongside them in the same one, which for that catalog is twenty commits
  rather than two thousand. Two places that settle a race between simultaneous
  writes of the same author used to abandon the entire transaction in order to
  undo a single failed statement; they now undo just that statement, which is
  what makes it safe for fifty books to share one. What survives a failure is
  unchanged: if a transaction is lost — a lock conflict with the seeder, a
  dropped connection, one book carrying data the database rejects — that group
  of fifty is written again one book at a time down the original path, so no
  book is lost by having been grouped with a book that failed. Every write
  involved is an upsert, so replaying one already stored writes it to the same
  values. This is background work throughout: no request returns different
  data, and none returns at a different time.
- **A bulk book request checks its cache in one lookup instead of one per
  ASIN.** Asking for many ASINs at once made a separate database query for
  every ASIN before deciding which of them still had to be fetched from
  Audible, and the endpoint accepts up to a thousand in a single request — a
  thousand queries before any work began, and a thousand more on the path that
  falls back to the cache when Audible cannot be reached. Both now ask once
  for the whole list. The same entries count as hits: one that is absent or
  expired is a miss exactly as before, except that expiry is now judged at a
  single instant for the whole request rather than a fractionally later one
  for each ASIN in turn, so a request can no longer treat an entry as live
  near the front of its list and expired near the back.
- **An author's stored catalog is read with one query for its series positions
  rather than one per book.** When Libex answers a request for an author's
  books from its own database, it looked up each book's position within its
  series separately — one query per book, across a catalog that has no page
  limit and for a prolific author runs to thousands of rows. Those positions
  are now fetched for the whole catalog at once. The books, their order, and
  their contents are identical. This covers that one path only: the other
  endpoints that list books out of the database still look up series positions
  a book at a time, and are unchanged here.

### Fixed
- **A description or summary that was missing the first time Libex saw a
  record could never be filled in afterwards.** Libex keeps whichever version
  of a description carries more text, so that a later, richer answer from
  Audible replaces a thinner stored one. The comparison deciding that was
  written so that measuring a stored value which was already null produced
  neither a yes nor a no but nothing at all, and the rule then fell through to
  keeping what was there. The effect was that a book description or summary,
  an author description, or a series description that was null when the record
  was first stored stayed null permanently: no later answer, however long,
  could displace it, because the emptiness was itself what made the comparison
  unanswerable. Those fields now compare correctly and fill on the next write.
  This governed what Libex had stored, and so what it returned whenever it
  answered out of its own database rather than passing on a live answer from
  Audible. Nothing is backfilled by this release — a record that reads null
  today stays null until Audible is next asked about it and returns text,
  which for most records means the next lookup or the next pass of the seeder.
- **A value made only of spaces could overwrite stored text.** Because the
  rule above keeps whichever value is longer, an incoming description
  consisting of nothing but whitespace won whenever it happened to be longer
  than what was stored — ten spaces replacing a six-character description, and
  reading back as those ten spaces. An incoming value is now measured with its
  surrounding whitespace ignored, so one that is empty or entirely whitespace
  counts as absent and cannot displace anything. Only the measurement is
  trimmed: a value that does win is stored exactly as Audible sent it,
  spacing included.

## [1.13.3]

### Fixed
- **The Swagger UI page no longer prints Libex's name twice.** The logo put on
  `/docs` in 1.13.2 is a wordmark, and the heading beneath it spells the name
  out again, so since that release the page has read "Libex" directly under a
  picture of the word "Libex". That heading's text is now collapsed to nothing,
  and the version badges beside it are re-seated: they carried a five-pixel
  lift, tuned to sit against a full-size title, which with the title gone only
  pulled them out of their own line and tightened the gap under the logo. The
  badges — the API version and `OAS 3.1` — and the link to `/openapi.json` are
  all still shown, and so is the name itself to anything reading the page
  aloud. The text is collapsed rather than removed or hidden, so it is still
  announced; that matters because the logo carries no text alternative of its
  own, being a background image, which leaves the heading as where the name
  lives for anything not reading the picture. `/redoc` is untouched, and the
  change is confined to a stylesheet Libex serves for that one page: no
  endpoint, response shape, field or status code moved anywhere.

## [1.13.2]

### Changed
- **The Swagger UI page carries the logo too.** `/docs` previously showed none:
  the OpenAPI document names one, but that key is ReDoc's, so the artwork added
  in 1.13.1 appeared on `/redoc` and nowhere else. It now sits above the title
  on `/docs` as well, placed by a stylesheet Libex serves itself rather than by
  any change to the page. That stylesheet pulls in the Swagger UI sheet the
  build already fetches rather than replacing it, so the bundle is still styled
  by the CSS that shipped with it and nothing outside Libex is contacted; the
  cost is one extra round trip, because a browser cannot begin fetching the
  second sheet until it has read the first, and both hold up the first paint.
- **Both documentation pages take a new browser-tab icon.** The old one was a
  placeholder — a plain drawn letter with no relation to Libex's artwork — and
  it is replaced by the mark from the logo, padded square, at 32 pixels rather
  than the conventional 16 because the mark is three elements and renders as
  mush at 16. `/docs` and `/redoc` take it from the same place, so neither page
  can quietly end up with a different icon from the other. The old icon's URL
  is gone with it: `/static/favicon.svg` now returns 404. Nothing else in Libex
  referenced it and it only existed from 1.13.0, but anything that linked it
  directly wants `/static/favicon.png` instead. No endpoint moved, no response
  shape or field changed, and no status code changed anywhere else.

### Fixed
- **The privacy policy and the README no longer claim every documentation
  asset is checksum-verified.** Both said the files behind `/docs` and `/redoc`
  are served "at pinned and checksum-verified versions". That was true while
  all of them came from the build-time fetch, and stopped being true once Libex
  began committing artwork of its own. Of the seven files served from
  `/static`, three are the Swagger UI and ReDoc bundles, which the image build
  downloads at a pinned version and refuses to ship unless the recorded hash
  matches — and four are Libex's own: the two logo variants, the icon and the
  stylesheet above, committed to the repository, with no upstream version to
  pin and no checksum to verify. `PRIVACY.md` now describes the two groups
  separately, provenance being its subject; the README drops the claim instead,
  because the question it answers there is narrower — whether opening the docs
  hands a visitor to a third party — and the answer to that was and remains no.
  `PRIVACY.md` also corrects a second line that told self-hosters there is
  "nothing to serve" without running the asset-fetch script; what is missing
  without it is the downloaded bundles, the rest being in the checkout already.

## [1.13.1]

### Added
- **The API docs carry Libex's own logo.** The OpenAPI document now names one
  in `info.x-logo`, which is where ReDoc looks for it, so `/redoc` draws it at
  the top of its sidebar where the page previously showed nothing. The Swagger
  UI page at `/docs` is unchanged — it has no equivalent. The artwork is served
  from `/static`, the same path the docs assets already use, and both variants
  are committed to the repository rather than fetched during the image build,
  so a self-hosted instance has them with nothing extra to run and no new build
  step. The docs are pinned to the dark-on-light artwork, which is the one that
  reads against ReDoc's near-white sidebar; the page cannot pick between the
  two files on the visitor's colour scheme the way the README does.

### Changed
- **The README leads with the logo in place of its title.** The `# Libex`
  heading the artwork duplicated is gone, so the page now starts at its section
  headings, and it switches to a light-on-dark version of the logo for anyone
  reading with a dark colour scheme. Nothing in the repository linked to the
  old heading's anchor, but an outside link to it will no longer resolve.
- **No endpoint's response changed.** `info.x-logo` is an extension on the
  OpenAPI document's info object — the description of the API rather than
  anything it returns — and no field, response shape or status code moved
  anywhere else.

## [1.13.0]

### Added
- **`PRIVACY.md`**, the first privacy policy for the public instance, linked
  from the README. It states what is recorded and what is not, names every
  party that sees a request — Cloudflare, Axiom, Audible and the operator of
  the server — and is honest about the limits: Cloudflare still sees real
  addresses, an unhandled error still logs its own message, which can contain
  text a caller sent, and the database-fallback warning still lists the ASINs
  a request asked for.

### Changed
- **Libex no longer records anything that identifies a caller.** The client IP
  address is not logged in any form — not in full, not truncated, not hashed.
  It is read from no header and from no connection. The query string is now
  rebuilt before a log line is written rather than recorded as it arrived.
  Structural options — `region`, `limit`, `page`, `sort` and the catalogue
  filters — keep their values, because they describe how a caller asked
  rather than what they typed. Every other parameter Libex recognises keeps
  its name and has its value replaced with `REDACTED`, so a line still shows
  that `name=` or `keywords=` was used without showing the contents. That
  covers anything a caller typed — `name`, `keywords`, `title`, `author`,
  `narrator`, `publisher`, `query`, `search` — and, because the rule is an
  allowlist and not a judgement call, it covers identifiers too: a bulk
  `asins` list passed as a query parameter is redacted along with everything
  else, so the request line no longer says which books were asked for. The
  database-fallback path still says so, deliberately: when Audible is
  unreachable and Libex falls back to its own database, the warning recording
  that fallback lists the ASINs the request asked for, and so does the
  warning raised if that database read then fails as well, so which books an
  outage affected stays answerable. Those are catalogue identifiers checked
  against a strict ten-character format before they reach that code, so they
  cannot carry anything a caller typed. A parameter name Libex does not
  recognise is dropped whole — neither the name nor the value is written —
  and the line carries a single `_unrecognised` count in their place. Names
  get dropped rather than redacted because an unrecognised one is usually not
  a parameter name at all: an unencoded `&` inside something typed splits it
  mid-value and lands the remainder in name position, and a query string
  containing no `=` arrives as one long name. A structural parameter is also
  redacted, rather than kept, when its value runs past 64 characters or
  contains a character that has no place in a catalogue facet. What belongs
  there is judged by Unicode category rather than by a list of permitted
  characters, so a facet name survives whatever script it is written in:
  letters in any alphabet, the combining marks those letters carry, numbers,
  punctuation, symbols and spaces are all kept. That is what keeps the `&` in
  an English genre name, the middle dot in a Japanese one, the curly
  apostrophe in a French or Italian one and the vowel signs in a Hindi one
  out of the redaction — a list of allowed characters would have had to be
  extended for every taxonomy a marketplace adds, and the one it missed next
  would have been invisible from a US test run. The 64-character bound counts
  characters rather than bytes, so a name in a multi-byte script is not
  charged for its encoding; measured across all eleven marketplaces, the
  longest of 6,787 genre names is 62 characters. Two characters are excluded
  by name, `;` and `=`, which is how a second query would be smuggled inside
  a value that is otherwise allowed to be logged, and the control, format and
  line-separator characters are excluded too, since any of them would put
  part of a value on a log line of its own. The search service no longer logs
  search text either — its log lines now record how long a query was, how
  many parts a compound query split into, and which fields were searched on,
  never their contents. An allowlist rather than a blocklist, deliberately: a
  blocklist leaks every parameter added after it was written, silently and by
  default.
- **The lookup routes stopped logging caller text behind the request line
  too.** Asking for an author's books by name previously wrote the name that
  was typed into the log line for the successful call, and again into the
  warning raised when a page of that lookup failed — a warning the background
  seeder raises too, so its lines lose the name as well, the two being
  indistinguishable at the point it is written. Three database-read
  warnings — narrator search, a narrator's books, and series search — quoted
  the name that had been searched for. None of them do now. Every operational
  field is kept, including the underlying error text on the failures, so
  diagnosing those routes is no harder: how many books were found, how many
  pages were fetched, how long it took, and which region. An author's name is
  still logged where it was resolved from an ASIN rather than typed by a
  caller, because at that point it is catalogue data and not something anyone
  sent.
- **Database errors no longer print the values a query was run with.** Taking
  the searched-for name out of those warning messages was not enough on its
  own: a failed statement's exception text carries the values the statement was
  run with, so a search that timed out re-emitted what the caller typed through
  the error itself even though the message beside it had been cleaned. The
  database engine now suppresses that rendering for every statement, including
  ones not yet written. Anyone running their own instance will see the
  difference: a database error now reads `[SQL parameters hidden due to
  hide_parameters=True]` where the values used to appear. The driver's own
  message and the full statement are still logged, so a failure is still
  diagnosable down to the query that caused it — only the literal values are
  gone. The same switch covers `DATABASE_ECHO`, which when turned on had been
  printing the values of every successful query, not only failing ones.
- **The HTTP client's own request logging is muted, so it cannot start
  printing search text later.** Libex forwards a caller's search terms to
  Audible inside the request URL, and `httpx` logs every request URL it
  makes — query string and all — at info level. Nothing was routing those
  records anywhere: Libex attaches its handlers to its own logger and never
  to the root one, so on any normal instance those lines were discarded and
  no search text was ever written by them. That was an accident of how
  logging happened to be configured rather than a decision, and it would have
  ended the moment anyone attached a handler to the root logger or started
  the server with their own `--log-config` — with no code change and no sign
  that it had happened. `httpx` and `httpcore` are now held at warning level
  explicitly, so those records are never emitted no matter who else
  configures logging. Anyone self-hosting who had wired up a root handler to
  capture those per-request client lines will no longer see them.
- **Per-endpoint observability is unchanged.** Method, path, status, duration,
  user agent and host header are all still logged, so failure rates and
  latency remain visible per endpoint. The user agent stays because it names
  client software rather than a person, and with no address recorded beside it
  there is nothing to tie it back to an individual. The fields themselves did
  change, though, so anyone querying their own logs should expect it: `ip` is
  gone entirely, and the search lines carry a length, a part count and a list
  of field names where they used to carry `keywords`, `search_params` and the
  parsed segments.
- **No API response changed.** This affects only what the server writes about
  a request, never what it returns.
- **The interactive API docs are served from local assets.** `/docs` and
  `/redoc` previously had the browser fetch Swagger UI and ReDoc from
  `cdn.jsdelivr.net`, a favicon from `fastapi.tiangolo.com`, and — on the
  ReDoc page only — a web font stylesheet from `fonts.googleapis.com`, so
  opening the docs sent a visitor's real IP address to three third parties.
  Those assets are now fetched at build time at pinned, checksum-verified
  versions and served by Libex itself, and the ReDoc page is rendered with its
  web font stylesheet switched off, so it uses fonts already on the machine.
  A fourth recipient outlived all of that: the ReDoc bundle asks the browser
  for a logo from `cdn.redoc.ly` as it draws the page, so serving the file
  unmodified would still have handed Redocly the address of everyone who
  opened `/redoc`. That URL is now rewritten to an inlined transparent pixel
  as the file is fetched, and the build fails outright if the reference is not
  found exactly once beforehand or if any reference to that host survives
  afterwards. Redocly's attribution link and its "API docs by Redocly" text
  are deliberately left intact. The Swagger UI page also turns off its
  spec-validator badge by name. Swagger UI's own default points that badge at
  `validator.swagger.io`, and the badge is not mounted in the pinned bundle,
  so nothing was ever sent there — but that was a property of the version
  being served rather than of how Libex configures it, and a later bundle
  that did mount the badge would have reintroduced the request with nothing
  to catch it. Loading the docs now contacts nothing but Libex. Pinning also
  closes a standing supply-chain exposure: the previous URLs tracked floating
  major tags, so a visitor's browser executed whatever the CDN resolved them
  to that day. Serving them adds one new path, `/static`, which is where
  those files and the favicon are now published; no existing endpoint moved
  or changed.
- **Self-hosters have one new build step.** The docs assets are fetched during
  the image build and are deliberately not committed to the repository, so a
  normal Docker build picks them up with nothing to do — and fails outright if
  a checksum doesn't match, rather than shipping a substituted file. Running
  from a local checkout instead, `scripts/fetch_docs_assets.sh` has to be run
  once by hand; without it `/docs` and `/redoc` return an empty page, because
  the scripts that draw them are the files that weren't fetched. Nothing else
  about the instance is affected, and the docs still contact no third party
  either way.

## [1.12.0]

### Added
- **`/db/stats` reports a fifth count, `booksWithChapters`.** It counts books
  that actually have chapter data stored, not books that have merely been
  checked against Audible for chapters — a checked book can still be an
  ISBN-keyed record or a bundle ASIN that will never have chapters, and
  counting those would overstate what Libex actually holds. The README's
  stats badges gain a matching "Books with Chapters" badge.

### Changed
- **`/db/stats` is now cached for 300 seconds.** The endpoint previously ran
  a full, unqualified table count for every stat on every request — public,
  unauthenticated, and hit continuously by shields.io on every README render
  — and the new `booksWithChapters` count above would have added a fifth. A
  caller polling the endpoint may now see counts that don't change for up to
  five minutes; the counts themselves are still exact, never estimated. A
  cache read failure falls back to running the live counts, and a cache
  write failure never fails the request — either way the endpoint degrades
  to its old always-live behaviour rather than erroring.

## [1.11.0]

### Added
- **Author lookups return dramatically more books, including editions in
  every language rather than English only.** `/author/books/{asin}`,
  `/author/{asin}/books`, and the name-only `/author/books?name=` (used
  when no ASIN is available) previously relied on a single English-only
  catalog search by the author's resolved name. Discovery now combines
  several independent sources — Audible's Android author-detail listing,
  several passes over the standard catalog search, and whatever Libex
  already has stored for that author — and no longer filters out
  non-English editions, a filter that had been silently dropping roughly
  490 of Agatha Christie's ~1138 US titles. Measured in the US store,
  Christie's result went from 149 books to 1133. A result is matched to the
  author by Audible's own author id wherever a result carries one, falling
  back to a name match — which also catches an author Audible sometimes
  files a book under a second, alias id — only when it doesn't. List order
  for the ASIN endpoints is still the same release-date order, but an
  ASIN's *position* in that list is not stable across re-fetches: every
  book a caller already had is still guaranteed to come back and to stay in
  the same order relative to the other books it already had, but a
  re-fetch's newly-discovered titles are interleaved wherever their own
  release date puts them, not appended after everything already found — so
  a book that was previously at index 149 can land somewhere else entirely
  once a fuller result includes titles that release between it and its
  neighbours. A caller tracking books by ASIN is unaffected; a caller
  relying on list position is not. Applies to both the primary and legacy
  path forms of the ASIN endpoint.
- **A prolific, multi-genre author's catalog is now also searched by
  category, past a ceiling that turned out not to be about the author at
  all.** Audible caps how many results any single catalog search can page
  through at roughly 500, and that cap applies per search, not per author —
  a different sort order opens a different 500, and scoping the same search
  to one of the author's own genres opens another 500 again. For an author
  whose results plateau against that cap, discovery now also searches
  within whichever categories their own books actually carry. Measured
  against Arthur Conan Doyle, whose catalog Audible itself reports at
  roughly 4501 titles, this brings the result to 4164 books — far more
  complete than a single search could ever reach, but still short of
  Audible's own count, not exhaustive. It costs nothing for an author who
  was already under the cap: Christie's already-thorough result above is
  unchanged, and this never runs at all for a smaller catalog like Brandon
  Sanderson's roughly 200 titles.

### Changed
- **Outbound requests to Audible are now bounded, with author-book requests
  given a much wider allowance than routine background traffic.** There was
  previously no limit at all on how many outbound Audible requests could be
  in flight at once, from any source — a live request's own burst (fetching
  a prolific author's books can mean dozens of requests for one API call)
  competed directly with everything else, including the seeder's steady
  background work, for the same connection. Requests are now bounded, and
  author-book requests draw from a separate, wider lane than routine
  background traffic; five such requests running at once against a large
  catalog now finish in about 5.6 seconds combined, and the seeder's own
  pace is unaffected.
- **A result that couldn't be confirmed complete for a very large author is
  now cached briefly instead of not being cached at all, and two requests
  for the same author arriving at once now share a single lookup instead of
  each running their own.** The cache write for an author's book list is
  now always a merge with whatever's already stored, so it can only grow
  the list, never shrink it — which is what made withholding an incomplete
  result from the cache unnecessary. A confirmed-complete result still gets
  the usual full-day cache lifetime; an incomplete one gets fifteen
  minutes, so it refreshes soon rather than either never being cached or
  being trusted for a full day.
- **The app keeps answering other requests, including `/health`, while a
  large author's book list is being processed.** Turning Audible's raw
  response into Libex's response shape is real CPU work that used to run
  inline on the same thread that serves every request; for a big author
  (well over a thousand books at once) that could occupy the process long
  enough to stall everything else waiting on it. That work now happens on a
  separate thread once a batch is large enough to be worth the hop (roughly
  100+ books at once — every single-book, series, and search lookup, and
  any modest author, is unaffected). This costs the large request itself a
  small amount of extra time — a 1500-book batch takes on the order of
  180ms to process instead of 150ms — in exchange for the rest of the app
  staying responsive throughout.

### Fixed
- **Fetching the book details behind a listing no longer discards a whole
  request over one bad batch.** Book details come back from Audible in
  batches of 50 ASINs. Those batches used to run one after another, and if
  any single one failed — a timeout, a rate limit, a server error — the
  whole request gave up and fell back to whatever was already stored or
  cached, throwing away every book the batches around it had already
  fetched successfully. Batches now run concurrently, and every outbound
  request to Audible retries automatically on a rate-limit or server-error
  response (honoring Audible's `Retry-After` header when it sends one)
  before being treated as failed; a 404 stays terminal and is never
  retried. A batch that still fails after retries is now skipped rather
  than aborting the request, and every book from a batch that did succeed
  is still returned. This also makes fetching a long list of books
  noticeably faster, which matters more now that author lookups can return
  far more books than before.
- **A batch that still fails after retries no longer drops the books it
  already had stored just because other batches in the same request
  succeeded.** The database fallback above already covered a request that
  failed outright, but when only one batch of fifty ASINs failed
  transiently while the rest of a large author's books came back fine (or
  from cache), that batch's ASINs were never checked against the database
  at all — a single upstream timeout or rate limit inside a request for,
  say, 1500 books quietly removed the roughly fifty books that batch owned
  from the response, with nothing to say so. A batch that still fails after
  retries is now checked against the database regardless of how the rest of
  the request went, and whatever's already stored for it is returned
  alongside everything else the request found.
- **A prolific author's book list can now actually earn the same full-day
  cache lifetime as everyone else's, and hold onto it.** Two separate
  defects stood between a very large author and the caching change above.
  First, the completeness check that decides between the full-day and the
  fifteen-minute degraded lifetime treated the discovery wave's plateau —
  paging as far as Audible's own catalog grid goes, the mechanism the
  change above depends on — as an unconfirmed result on every author it
  fired for, so an author whose grid plateaus, like Christie or Doyle,
  could never satisfy "confirmed complete" and sat on the fifteen-minute
  lifetime permanently instead, forcing up to 96 full re-walks a day, each
  hundreds of requests to Audible. Second, even a run that did come back
  complete had its cache write apply its own lifetime outright regardless
  of what was already stored, so one later request that happened to hit a
  single failing page out of hundreds could silently shorten an
  already-earned full-day window back down to fifteen minutes, with
  nothing to ever lengthen it again. Plateauing is now recognized as this
  wave's designed handoff to the other two discovery sources rather than a
  failure, and a cache write now keeps whichever expiry is later — the one
  already stored or the one the current run is asking for — so a degraded
  run can never take back time an earlier, complete run had already
  earned.
- **A category search that turns up new titles on its first page but
  nothing further no longer gets misjudged as a dry category.** The
  category-scoped search added above (see the discovery entry) scores each
  category by how many new titles it turns up, moving on once several
  categories in a row add nothing new — but the score only ever counted a
  category's slower, later pages, not the fast first page fetched to decide
  whether those later pages were worth requesting at all. A category whose
  first page alone already held real new titles, with nothing further on
  the pages after it, was scored as if it had contributed nothing; a
  category whose first page came back with no result-count at all skipped
  its later pages entirely by construction, regardless of what that first
  page held. Both counted as dry, cutting the search short and silently
  truncating results for exactly the prolific, multi-genre authors this
  search exists to serve, with no error raised to say so. The score now
  counts both.
- **`?cache=true` on an author's book list now applies to the whole
  request, not just the first half of it.** The ASIN-based author-books
  endpoints pass the caller's `cache` flag through to discovery, but the
  hydration step that turns those ASINs into full book records ran live
  against Audible regardless of that flag — so a caller explicitly asking
  for a cached result got cached ASINs and then a fully live re-fetch of
  every one of those books' details. The flag is now honored end to end.
- **ASIN format validation now rejects trailing garbage.** The validity check
  matched from the start of the string but stopped at the pattern's `$`
  end-anchor, which treats a trailing newline as "end of string" — so a value
  shaped like a valid ASIN with a stray newline appended could still pass as
  valid and get forwarded to Audible instead of being rejected up front. It
  now requires the entire input to match the ASIN shape with nothing left
  over. Applies everywhere an ASIN is validated — author, book, series, and
  DB routes alike.
## [1.10.5]

### Changed
- **Request logs now record the query string alongside the path.** Only the path
  was recorded before, so there was no way to answer which parameters callers
  actually use — whether anyone passes a region, which sort and filter options
  see real traffic, or whether the caching parameter is used at all. Those
  questions could not be answered even in principle. Nothing sensitive travels
  in a query string here: the internal endpoints authenticate on a header, and
  search terms were already logged separately.

## [1.10.4]

### Fixed
- **`/db/book/{asin}` returned nothing at all for some books.** A book stored
  without any plan data has `plans` recorded as null, and the response model
  requires a list there — as it always has. Rather than a normal error, the
  mismatch aborted the connection before any response was written, so the caller
  saw a gateway timeout rather than anything explaining what went wrong. The
  same path is used as the fallback when Audible is unreachable, so the fallback
  meant to keep things working was failing for exactly those books too. A book
  with no plans now returns an empty list, which is what the documented response
  shape has always promised.

## [1.10.3]

### Fixed
- **Requests queued behind each other under concurrent load.** The database
  connection pool was never configured, so it ran on the library's defaults of
  fifteen connections total — shared by the API, both seeder loops, and every
  background write. Past fifteen simultaneous requests the rest simply waited,
  and measured against the live service twenty concurrent requests to
  `/db/stats` stretched from 1.5 to over 4 seconds purely from queueing. There
  was also no limit on how long a single query could run, so one stuck
  statement held its connection indefinitely with nothing to reclaim it, and
  the pool bled down until the container restarted. The pool is now sized
  explicitly, and both a per-query timeout and an idle-transaction timeout are
  set so a connection can no longer be held forever.

## [1.10.2]

### Fixed
- **The API could stop responding under load, including on `/health`.** Every
  request shipped a log line to Axiom with a blocking network call made on the
  same event loop that serves requests, and that call had no time limit. Libex
  runs a single worker, so while a log line was in flight the API served nobody
  — and because Axiom slows down once its ingest limits are crossed, more
  traffic meant longer stalls, which meant more requests waiting, which meant
  longer stalls again. Past a threshold that tips from "occasionally slow" to
  "timing out constantly" rather than degrading gradually. `/health` was
  affected too despite doing no work of its own, which is the clearest sign the
  process itself was blocked rather than any one endpoint being slow. Log lines
  now go onto a bounded queue that a background thread drains, so a request
  hands its line over and continues; if the queue fills, lines are dropped
  rather than making anyone wait. Log shipping also now gives up properly when
  Axiom is failing instead of retrying on every record forever, and the client
  has a timeout where it previously had none. What gets logged, at what level,
  and with which fields is unchanged.

## [1.10.1]

### Changed
- **Migration notice is more visible, not new.** The README banner now
  renders as GitHub `[!WARNING]`/`[!NOTE]` alerts instead of a plain
  blockquote, and the OpenAPI `description` — shown only when the notice is
  switched on — leads with a `## Migration notice` heading and a `---` rule
  ahead of the normal blurb instead of trailing after it, and now spells out
  "update your configuration" explicitly rather than only implying it. Same
  host, same sunset date, same "stops serving" wording as 1.10.0 — this is a
  presentation pass on an already-shipped notice, not a new one. Self-hosted
  instances are unaffected either way: with the notice off (the default),
  `openapi.json`'s `info.description` is byte-identical to before.

## [1.10.0]

### Added
- **Public-instance migration notice, off by default.** Five new settings
  (`migration_notice_enabled` and friends) control an announcement that the
  public instance is moving from `libex.lostcartographer.xyz` to
  `libexdb.com`. Every one defaults to off/empty, and unless you explicitly
  set them the migration middleware is not even registered. The only wire
  change that ships regardless is described below — a self-hosted instance
  is otherwise byte-identical, `/health` included. If you run your own
  server, nothing changes and there is nothing to do.
- **`Deprecation`, `Sunset`, and `Link` response headers, when the notice is
  enabled.** Follows RFC 9745 and RFC 8594: `Deprecation` marks the old host
  deprecated as of 2026-08-06, `Sunset` gives the date it stops serving —
  2026-11-04 — and `Link` points at the new host (`rel="canonical"`) and, if
  configured, a details page (`rel="deprecation"`). Applied to every response
  served on the old hostname, including an unhandled 500 — the one moment a
  moving consumer most needs the pointer. The same container also answers on
  the new host during the migration window, and a request that arrives there
  gets none of this: no headers, and no `/health` notice below — the new
  host never announces its own retirement to the consumers being asked to
  move onto it. Separately, and regardless of whether the notice is switched
  on at all, `Access-Control-Expose-Headers` now names all three on any
  response that carries an `Origin` header, so a browser can already read
  them once they do start appearing. That naming is the one wire change a
  self-hosted instance can't opt out of; a request without an `Origin`
  header sees no difference at all.
- **`/health` gains an optional `notice` field.** Present when the migration
  notice is enabled and the request arrived on the old hostname; suppressed
  on the new host for the same reason the headers above are. `/health` is
  not part of the AudiMeta DTO contract, so this is a safe additive field —
  unlike the book/author/series responses, an extra key here can't trip up a
  strict deserializer.
- **OpenAPI docs carry the notice when enabled.** The `/docs` description
  gains a migration paragraph, and the OpenAPI `servers` entry points at the
  new host — but only when the notice is switched on. Left unset otherwise, so
  a self-hoster's "Try it out" and any generated SDK still target their own
  server, not the public instance.

## [1.9.0]

### Added
- **`?depth=N` on `/categories`.** Limit how many levels of the taxonomy come
  back: `depth=1` returns just the top-level categories (the parents), `depth=2`
  the top two levels, and so on; omit for the full tree. Works with both the
  nested and flat (`?flat=true`) forms. Useful for pulling the top-level parent
  set live rather than hardcoding it — handy since Audible reorganizes the top
  level from time to time.

### Fixed
- **`/categories` now reconciles the stored taxonomy instead of only adding to
  it.** The store was additive-only, which was correct when Audible *added* a
  category but wrong when Audible *moved* one: the node appeared under its new
  parent while the old placement lingered as a ghost (e.g. a category that's no
  longer top-level still showing at the root). On a complete fetch the stored
  tree is now reconciled to match Audible's current one — added, refreshed, and
  pruned — so a restructure no longer leaves stale entries. Guarded so a
  truncated or failed fetch only adds and never prunes, and the seeder (which
  never wrote the taxonomy table) is unaffected. Clearing `catalog_genres` after
  an Audible reshuffle is no longer necessary.

## [1.8.0]

### Added
- **Flat option on `/categories`.** Pass `?flat=true` to get a flat list instead
  of the nested tree. Every node at every level comes back as a single entry
  carrying its `ancestors` — the {id, name} chain from the top-level root down to
  its immediate parent, in order — so a node's depth and lineage are recoverable
  without walking a tree. A node under more than one parent appears once per
  placement, each with that placement's own ancestry. The default response is
  unchanged (the nested tree).
- **The `category` filter on the `/db/*` book endpoints accepts multiple ids.**
  `?category=` now takes a comma-separated list (e.g. `18580628011,18573212011`)
  and matches a book in any of them (a union). Omitting it still returns every
  category, so the default is unchanged. Applies across all the DB book
  endpoints, since they share the filter. The live `/new-releases` and
  `/coming-soon` stay single-category — their Audible scan can't union without
  walking each category separately.

## [1.7.0]

### Added
- **`/categories` now returns the full taxonomy depth.** It previously stopped at
  two levels (top-level parents and their immediate children); it now mirrors
  Audible's full tree, which runs up to five levels deep and is ragged (some
  branches stop early, some go the full depth). Each node carries its own
  children, so deeply-nested categories — grandchildren and below — are now
  addressable. The ids work anywhere a `category` is accepted: the `/db/*`
  `?category=` filter and the live `/new-releases`/`/coming-soon` scope.
- **The seeder walks every taxonomy level.** The new-releases seeder previously
  walked only parents and leaves; it now walks every node at every level. Each
  level deeper surfaces titles the level above misses (every catalog query caps
  at ~535 results, so a shallower walk leaves most of a branch's books
  unreached), so the deeper walk meaningfully improves catalog coverage. Cycles
  take correspondingly longer.

### Changed
- **`/categories` is always fresh and additive.** It now fetches the taxonomy
  from Audible on every call rather than serving a once-a-day cached copy, and
  stores it additively — new nodes are added, existing ones refreshed, nothing
  is ever removed. The response is the accumulated union, so it never shrinks
  even if a fetch comes back partial, and an Audible hiccup falls back to the
  stored set. This removes the need to clear the category table after an update.

### Fixed
- **Axiom log shipping no longer floods the log on failure.** When the Axiom
  handler couldn't ship a line (a bad or expired token, a network blip), it
  called the default handler error path, which prints a full traceback for every
  log record — turning a misconfigured token into hundreds of tracebacks. It now
  warns once and stays silent, and the other log handlers (stdout, file) are
  unaffected. Axiom is optional and best-effort; a problem shipping to it never
  disrupts the rest of logging.

## [1.6.0]

### Added

- **`category` filter on the DB book endpoints.** `/db/book` (and the other
  `/db/*` book-list endpoints) now accept `?category=<id>` — an exact match on
  an Audible category id from `/categories`. This complements the existing
  `genre` filter, which matches genre/tag *names* broadly: use `category` for an
  exact id, `genre` for a partial name. The ids are the same taxonomy `/categories`
  exposes and the live `/new-releases`/`/coming-soon` endpoints scope by.

### Fixed

- **The new-releases seeder now persists at scale.** The genre-union scan finds
  tens of thousands of ASINs, and the missing-books check passed them all to a
  single `IN` query — which exceeds PostgreSQL's 32,767 bind-parameter limit, so
  the persist step failed and the scan wrote nothing (reported as `0 new` despite
  finding ~89k). The query is now chunked, so the scan persists everything it
  finds.

## [1.5.0]

### Fixed

- **`/new-releases` and `/coming-soon` no longer time out.** The 1.4.0 live scan
  walked every genre on each request to assemble the full catalog, which on a
  real catalog takes minutes — long enough that the request timed out at the
  gateway before returning. The live endpoints now scan a single catalog query
  per request (see Changed), so they return promptly.
- **The new-releases seeder no longer aborts on a single Audible hiccup.** One
  failed catalog request used to stop the entire scan and discard everything it
  had collected (reported as `0 new`). Each category is now walked
  independently — a failed one is logged and skipped, and the rest of the scan
  (and the books already found) is kept.
- **The seeder was undercounting.** It walked only leaf categories, but a parent
  category surfaces titles that none of its children do, so parent-only releases
  were being missed. The seeder now walks parents and leaves and unions the
  results, covering the full set.
- **Audible request failures are now diagnosable.** Some failures logged a blank
  reason (`Audible API request failed:` with nothing after it); the message now
  includes the error type and the URL.

### Added

- **`GET /categories`** — lists Audible's genre categories for a region as a
  nested tree of parents and their leaves. These are the ids you pass to the new
  `category` parameter. This is the Audible *category* taxonomy, distinct from
  `/db/genres` (the genre/tag *names* attached to stored books).
- **`category` parameter on `/new-releases` and `/coming-soon`** — scope the live
  scan to a single category (an id from `/categories`) and get the full window
  for it.

### Changed

- **The live `/new-releases` and `/coming-soon` are now single-scan.** With a
  `category`, the scan covers that one category in full. Without one, it walks
  Audible's un-categoried catalog, which Audible caps at a few hundred results —
  so the bare call returns a live *sample*, not the whole catalog. For the
  complete set, query a category, use the DB endpoints `/db/new-releases` and
  `/db/coming-soon` (kept current by the seeder), or aggregate per-category calls
  client-side.

## [1.4.0]

### Fixed

- **`/new-releases` and `/coming-soon` now return the full list.** Audible
  exposes no direct new-releases or coming-soon feed, and any single catalog
  query — even filtered to one category — caps out around 535 results, so the
  old scan could only ever surface a fraction of the window (in practice, just a
  handful of titles). Both live endpoints, and the new-releases seeder, now fan
  out across every genre's sub-categories, walk each by release date, and union
  the results — reconstructing the same set Audible's own new-releases and
  coming-soon pages show. The `days` window, the midnight caching, and the
  response shape are all unchanged. Note for self-hosters running the seeder:
  the wider scan makes more Audible requests per cycle and grows the local DB
  noticeably faster than before.
- **Date-sorted catalog reads were silently unsorted.** The catalog search used
  the wrong sort parameter, so requests meant to come back newest-first were
  returned in Audible's default order. This affected the release-window scans
  and `GET /author/books?name=` (books by author name). Now correctly sorted by
  release date.

### Changed

- **The new-releases seeder worker now collects everything it can reach.**
  Instead of a fixed-depth, recent-window scan, it walks every genre's
  sub-categories and ingests all reachable titles — upcoming pre-orders and
  recent releases alike — so both `/db/new-releases` and `/db/coming-soon` fill
  out from the same pass. It stays paced by `SEEDER_REQUEST_DELAY` and runs on
  its own `SEEDER_NEW_RELEASES_INTERVAL_HOURS` interval; the optional
  upcoming-refresh phase (`SEEDER_REFRESH_ENABLED`) is unchanged.

### Added

- **`catalog_genres` table.** A small table holding Audible's per-region genre
  list, used by the live release endpoints to avoid re-fetching the taxonomy on
  every scan and refreshed automatically about once a day. Created for you by
  the startup migration — no action needed.

### Removed

- **`SEEDER_NEW_RELEASES_PAGES`** and **`SEEDER_NEW_RELEASES_DAYS`** are retired.
  The new-releases scan now walks each genre to its catalog limit rather than a
  fixed page depth or day window, so neither knob applies. If either is still
  set, Libex logs a one-time warning at startup and ignores it — safe to remove
  from your environment.

## [1.3.0]

### Added

- **`LOG_LEVEL`** environment variable (default `INFO`) for granular log
  verbosity — `DEBUG`, `INFO`, `WARNING`, or `ERROR`.

### Changed

- Log lines now render their structured context inline (e.g. a seeder scan
  shows `... — 1000 found, 0 new, 20 pages scanned`), so what a task did is
  visible in stdout and file logs instead of only in Axiom.
- Warnings and errors now go to stderr; informational logs stay on stdout, so
  the two can be filtered separately.

## [1.2.0]

### Added

- **Upcoming-refresh seeder phase** (`SEEDER_REFRESH_ENABLED`, default off) — the
  new-releases worker can now re-fetch pre-orders already in the DB as their
  release date approaches, so evolving details (release date, cover, narrator,
  runtime) stay current. Refresh frequency is tiered by proximity to release —
  far-future titles are checked rarely, titles within two weeks are checked
  daily — and already-released books are left alone.

## [1.1.0]

Additive across the board — no existing endpoint, field, or response shape
changed. Everything here is new surface or new background behavior.

### Added

- **Sorting** on every DB list endpoint and the live author, series, and bulk
  book endpoints via `sort` and `order` params (title, releaseDate, rating,
  lengthMinutes, language, publisher, updatedAt).
- **Filtering** across all DB book endpoints (~25 filters), with a useful
  subset (rating, length, language, format, booleans, plan, genre) also
  available on the live book-list endpoints.
- **Genre/category filtering** with partial matching, plus `GET /db/genres`
  to discover the available genre and tag names.
- **Narrator filters** on `GET /db/narrator` — gender, language, source,
  cultural heritage, and audiobooks-produced bucket.
- **`GET /db/new-releases`** — recently released books from the local DB,
  windowed by day range, newest first.
- **`GET /db/coming-soon`** — upcoming books from the local DB, windowed by
  day range, soonest first.
- **`GET /new-releases`** and **`GET /coming-soon`** — live versions scanned
  fresh from Audible, cached until the next UTC midnight and refreshed lazily,
  so they serve the freshest possible list without re-scanning on every
  request.
- **Independent new-releases seeder worker** running on its own interval
  (`SEEDER_NEW_RELEASES_INTERVAL_HOURS`) separate from the main expansion
  cycle, with a configurable scan depth (`SEEDER_NEW_RELEASES_PAGES`).

### Changed

- The new-releases scan now runs as its own seeder worker rather than the last
  phase of the main cycle, so fresh releases are picked up without waiting
  behind author, series, and narrator expansion.

## [1.0.0]

Initial stable release — anonymous, public, drop-in AudiMeta-compatible
Audible metadata API. Book, author, series, narrator, and search endpoints;
local DB query surface; Postgres-backed cache; background seeder.

[1.14.0]: https://github.com/LibexHQ/Libex/releases/tag/v1.14.0
[1.13.4]: https://github.com/LibexHQ/Libex/releases/tag/v1.13.4
[1.13.3]: https://github.com/LibexHQ/Libex/releases/tag/v1.13.3
[1.13.2]: https://github.com/LibexHQ/Libex/releases/tag/v1.13.2
[1.13.1]: https://github.com/LibexHQ/Libex/releases/tag/v1.13.1
[1.13.0]: https://github.com/LibexHQ/Libex/releases/tag/v1.13.0
[1.12.0]: https://github.com/LibexHQ/Libex/releases/tag/v1.12.0
[1.11.0]: https://github.com/LibexHQ/Libex/releases/tag/v1.11.0
[1.10.5]: https://github.com/LibexHQ/Libex/releases/tag/v1.10.5
[1.10.1]: https://github.com/LibexHQ/Libex/releases/tag/v1.10.1
[1.10.0]: https://github.com/LibexHQ/Libex/releases/tag/v1.10.0
[1.9.0]: https://github.com/LibexHQ/Libex/releases/tag/v1.9.0
[1.8.0]: https://github.com/LibexHQ/Libex/releases/tag/v1.8.0
[1.7.0]: https://github.com/LibexHQ/Libex/releases/tag/v1.7.0
[1.6.0]: https://github.com/LibexHQ/Libex/releases/tag/v1.6.0
[1.5.0]: https://github.com/LibexHQ/Libex/releases/tag/v1.5.0
[1.4.0]: https://github.com/LibexHQ/Libex/releases/tag/v1.4.0
[1.3.0]: https://github.com/LibexHQ/Libex/releases/tag/v1.3.0
[1.2.0]: https://github.com/LibexHQ/Libex/releases/tag/v1.2.0
[1.1.0]: https://github.com/LibexHQ/Libex/releases/tag/v1.1.0
[1.0.0]: https://github.com/LibexHQ/Libex/releases/tag/v1.0.0
