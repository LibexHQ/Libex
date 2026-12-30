# Background jobs

Everything here is optional and runs as its own stack, next to the API stack, on the same Docker host. Deploy the API stack first: only the API container runs the database migration at startup, and it creates the Docker networks the job stacks join. The variables for each job are in [Configuration](configuration.md).

| Job | Compose file | Runs | Proxy |
|---|---|---|---|
| [Seeder](#seeder) | `docker-compose.seeder.yml` | Continuously, in cycles | Required, hostname must contain `seeder` |
| [Chapter backfill](#chapter-backfill) | `docker-compose.backfill.yml` | Once, then exits | Required, hostname must contain `backfill` |
| [Corpus refresh](#corpus-refresh) | `docker-compose.refresh.yml` | Once, then exits | Required, hostname must contain `refresh` |
| [Backup](#backup) | `docker-compose.backup.yml` | On a schedule | None |

## Seeder

Off by default, and not part of `docker-compose.yml` at all. It is a separate stack running its own container (`libex-seeder`) with its own VPN exit. Deploy it as its own stack (`docker compose`, Portainer, or similar) after the API stack is up.

It expands the local database so the `/db/*` endpoints have more to return, and runs two independent workers in that one container:

- **Expansion** walks author, series, and narrator relationships to discover books you haven't requested yet. Each cycle compounds: a single book fetch can seed hundreds of related books over time. Runs every `SEEDER_INTERVAL_HOURS` (default 24).
- **New releases** scans Audible's recent catalog by release date so fresh titles get picked up automatically. It runs on its own worker and its own interval (`SEEDER_NEW_RELEASES_INTERVAL_HOURS`, default 24), so you can have it run more often than the heavier expansion work without waiting behind it. It walks every category in Audible's taxonomy by release date, going as deep as the catalog allows per category.
- **Release-window refresh** (optional, `SEEDER_REFRESH_ENABLED`, default off) re-fetches a book's details as its release date nears, since things like the date, cover, narrator, and runtime firm up over time. It keeps checking for 30 days after release, on a tapering cadence, since a title's data is still settling in the weeks just after it comes out. It refreshes more often the closer a book is to its release date on either side, roughly yearly when far out, down to daily right around release, before leaving it alone once the 30 days are up. Runs as a second phase of the new-releases worker.

Both workers share the same regions and rate limit. They run independently and rate-limit themselves to one Audible request per `SEEDER_REQUEST_DELAY` seconds (default 1.0). Set `SEEDER_REGIONS` to seed multiple markets (e.g. `us,uk,de`).

It requires `SEEDER_PROXY_URL`. Its hostname must contain `seeder`, or the seeder refuses to start rather than risk sending sustained, unattended traffic out through the API's own exit IP. See [Egress](egress.md).

To turn it off, stop or remove the seeder stack. It's a separate stack, so this has no effect on the API.

## Chapter backfill

A one-off, not a service. It fills in chapters for stored books that have none checked yet, then exits. Its restart policy is `"no"` on purpose: a finished run should stay finished rather than restart in a loop.

It requires its own `BACKFILL_PROXY_URL`, with a hostname containing `backfill`. Re-run it by redeploying the stack:

```bash
docker compose -f docker-compose.backfill.yml up
```

## Corpus refresh

Another one-off. It re-fetches every stored book, for when a fix needs to reach rows Libex already has.

It ships running `--dry-run`: it reads the database and prints what it would do, but never calls Audible, until you edit the compose file to swap in the real command (the real command is the commented-out line beside it).

It requires its own `REFRESH_PROXY_URL`, with a hostname containing `refresh`. A clean stop can take up to two 300-second write drains, hence its `610s` grace period. Cutting a stop short rewinds its resume cursor by a whole page. Use `REFRESH_RESUME_FROM` to pick back up after a clean stop: the last log line is `RESUME CURSOR: <asin>:<region>`, and that value goes in `REFRESH_RESUME_FROM`.

## Backup

Its own stack, with no VPN exit. It never talks to Audible, only to Postgres and to whatever destination you configure.

With no destination configured it comes up, logs that it has nothing to do, and waits, rather than exiting into a restart loop. Configure an FTPS host, user, password, and path and it starts dumping to schedule (daily at 03:00 UTC by default), keeping a recent tier of dumps plus an older one so a problem noticed late still has something to recover from.

FTPS here means explicit FTPS on port 21 (upgraded with `AUTH TLS`), not implicit FTPS on port 990. The server's certificate has to be supplied and is always verified. There's no setting to skip that.

### Restoring a backup

> **Not documented yet.** I haven't written a restore procedure, and I won't guess at one here. Until this section exists, don't treat these pages as a tested way to restore.
