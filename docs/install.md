# Install

This sets up the API stack: Libex and its PostgreSQL database. It is the only stack you need to serve requests. The [background jobs](jobs.md) are separate stacks you can add later.

## Requirements

- Docker with Compose.
- PostgreSQL 14 or newer. The compose file runs `postgres:16-alpine`, so this only matters if you point Libex at a database you already run. On an older server chapter writes fail: Postgres rejects the jsonb subscript with a type error, not a syntax error. That is logged as a warning and nothing more. Chapters never store, everything else keeps working, and nothing tells you the server is too old.
- The `pg_trgm` and `unaccent` extensions. From 2.5.0 the startup migration creates `pg_trgm` and from 2.6.0 it creates `unaccent` too (both in the `public` schema), and builds the search indexes the `/db` filters and `/db/search` use. The compose file's `postgres:16-alpine` ships both, so this only concerns you on a database you already run: the role running migrations needs to be able to create them, or someone with that privilege runs `CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public` and `CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA public` first. On a large library the index builds take a while, and the API does not start serving until they finish. After a PostgreSQL major-version upgrade, run `REINDEX` on the indexes with `fold` in their name.
- The job stacks reach Postgres over a Docker network the API stack creates, which doesn't cross hosts. Run them on the same Docker host as the API stack.

## Images

The image is published to two registries, under the same tags:

```bash
# GHCR
docker pull ghcr.io/libexhq/libex:latest

# Docker Hub
docker pull sunbrolynk/libex:latest
```

The compose files pull `ghcr.io/libexhq/libex:latest`.

## Run the API stack

```bash
# 1. Create a directory
mkdir libex && cd libex

# 2. Download the compose file and the example environment file
curl -O https://raw.githubusercontent.com/LibexHQ/Libex/main/docker-compose.yml
curl -O https://raw.githubusercontent.com/LibexHQ/Libex/main/.env.example

# 3. Create your environment file
cp .env.example .env
# Edit .env. DB_PASSWORD is required. Everything else has a default.

# 4. Start Libex
docker compose up -d

# 5. Verify
curl http://localhost:3333/health
```

The compose file is [docker-compose.yml](https://github.com/LibexHQ/Libex/blob/main/docker-compose.yml). The API is on port 3333 unless you set `PORT`, and the interactive API documentation is at `/docs`.

### Audible traffic and the VPN container

`AUDIBLE_PROXY_URL` is optional but recommended. Left blank, the API calls Audible directly from your host and logs that at startup. To send it through a proxy, fill in `AUDIBLE_PROXY_URL`, either with the values for the example VPN container that ships in the compose file or with a proxy of your own. [Egress](egress.md) covers both.

The compose file also defines that example VPN container, `libex-vpn`. If you leave its settings blank it exits and restarts in a loop. If you aren't using it, delete the `libex-vpn` service from your copy of the compose file and leave its values blank.

## Add the other stacks

Each of the other four stacks is its own compose file, deployed separately after the API stack:

```bash
docker compose -f docker-compose.seeder.yml up -d
```

What each one does and what it needs is in [Background jobs](jobs.md), and its variables are in [Configuration](configuration.md).

## What you're running

- PostgreSQL is both the persistent library and the cache. There is no Redis.
- Every book, author, series, narrator and genre that is requested is stored in a full relational schema and survives cache expiry indefinitely.
- That stored library powers the `/db/*` endpoints and `/book/sku/{sku}`, and serves as an automatic fallback when Audible is unavailable.
- Cache TTL varies by what is cached. It defaults to `CACHE_TTL` seconds (86400, 24 hours) unless an endpoint sets its own, and expired entries are purged automatically.
- Only the API container runs the database migration at startup. The job stacks never do, so the API has to be up first.
