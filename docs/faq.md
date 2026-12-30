# FAQ

## Do I need an API key or an account to run or call Libex?

No. Libex has no authentication and no API keys, on libexdb.com and on your own instance alike.

## Do I have to use a proxy or a VPN?

Not for the API. Leave `AUDIBLE_PROXY_URL` blank and the API calls Audible directly from your host, and logs that at startup. The seeder, chapter backfill and corpus refresh stacks do require one: each refuses to deploy without its own proxy variable, because they send sustained, unattended traffic. See [Egress](egress.md).

## The API won't start on a database I already run. What does it need?

PostgreSQL 14 or newer, with the `pg_trgm` and `unaccent` extensions. The startup migration creates both in the `public` schema, so the role running migrations has to be allowed to create them, or someone with that privilege runs `CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public` and `CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA public` first. On a large library the index builds take a while, and the API doesn't serve until they finish. The compose file's `postgres:16-alpine` has both already. A server older than 14 is quieter: chapters never store, a warning is logged, and everything else keeps working. See [Install](install.md#requirements).

## A book returns 404 from `/book` but I can see it in `/db`. Why?

`/book` asks Audible, and if Audible has delisted a book it no longer returns it. `/db` is Libex's stored copy, which keeps books Audible has removed. A delisted book is served from the `/db` endpoints, for example `/db/book/<ASIN>?region=us`. See [Delisted Books](https://github.com/LibexHQ/Libex#delisted-books) in the README.

## How do I make search include books Audible no longer sells?

Set `SEARCH_STORED_FILL_ENABLED=true` in the API stack's environment. It is off by default. On, `/search` and `/{region}/search` add matching stored books that Audible still lists but no longer sells and its search leaves out, each carrying `productState`. It can only be turned on in the environment; no request can switch it on.

## What is the difference between a delisted book and one Audible no longer sells?

A delisted book is gone from Audible, so `/book` returns `404` and only `/db` has it. A book Audible no longer sells is still returned by `/book`, with `productState` set to `NOT_AVAILABLE_FOR_PURCHASE`; it is just left out of Audible's search. `SEARCH_STORED_FILL_ENABLED` adds the second kind back into search results. See [Books Audible No Longer Sells](https://github.com/LibexHQ/Libex#books-audible-no-longer-sells) in the README.

## Why is there almost nothing stored for Italy, India and Brazil?

`it`, `in` and `br` are supported like every other market, but libexdb.com has seen almost no traffic for them, so there is next to nothing stored. Coverage grows with regional traffic: every `?region=xx` request that fetches from Audible persists what it gets. Your own instance starts empty for every region.

## Do I need Axiom?

No. Logging to Axiom is optional. Leave `AXIOM_TOKEN` empty and Libex logs to stdout and a rotating file only, and nothing leaves your server. See [Logging](logging.md).

## I added more stacks and now Postgres runs out of connections.

Postgres starts with `max_connections=200`. The API's six workers account for up to 120, the seeder and corpus refresh up to 20 each while they run, and chapter backfill up to 16. Backup uses none. Raise `max_connections` in the postgres command in `docker-compose.yml` if you add more Libex stacks against the same database than that. See [Configuration](configuration.md#connection-budget).

## The seeder (or backfill, or refresh) refuses to start.

Check its proxy variable. Each of these three stacks needs its own proxy, and its hostname has to contain the stack's name: `seeder` for `SEEDER_PROXY_URL`, `backfill` for `BACKFILL_PROXY_URL`, `refresh` for `REFRESH_PROXY_URL`. A blank value fails the deploy naming the variable. The proxy must also be an `http://` or `https://` one; SOCKS and anything else are refused. See [Egress](egress.md).

## Compose says a network has "incorrect label com.docker.compose.network".

A network named `libex-db` or one of the egress networks was created by hand, and Compose rejects a network it didn't label. Remove it with `docker network rm <name>` and redeploy the stack that is meant to create it. The API stack creates `libex-db` and `libex-egress`, and each job stack creates its own egress network, so the API stack has to go first.

## My backup stack started but nothing is being backed up.

With no FTPS destination configured the backup container comes up, says it has nothing to do, and waits. It never exits, on purpose. Fill in `BACKUP_FTPS_HOST`, `BACKUP_FTPS_USER`, `BACKUP_FTPS_PASSWORD` and `BACKUP_FTPS_PATH`. A misspelled `BACKUP_*` name sets nothing and raises no error, so read the startup log line: it names the destination the container actually resolved. See [Background jobs](jobs.md#backup).

## What base URL do I give Audiobookshelf?

Include the region, because Audiobookshelf's custom metadata provider calls `/{region}/search`, not `/search`. For your own instance that is `http://YOUR-IP:3333/us`. The flat `/search` endpoint returns a different format that Audiobookshelf can't parse.
