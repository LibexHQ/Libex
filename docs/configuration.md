# Configuration

Every setting is an environment variable, set in the `.env` file next to the compose file. [`.env.example`](https://github.com/LibexHQ/Libex/blob/main/.env.example) lists them all with comments.

Each compose file passes its container a fixed list of variables. A variable that a stack's compose file doesn't name never reaches that stack's container, so set a value in the stack that reads it. Where the same variable appears in more than one stack (`DB_PASSWORD`, `CACHE_TTL`, the log settings), set it in each.

## API stack (`docker-compose.yml`)

| Variable | Default | Description |
|----------|---------|-------------|
| `DB_PASSWORD` | none | **Required.** PostgreSQL password |
| `DB_NAME` | `libex` | PostgreSQL database name |
| `DB_USER` | `libex` | PostgreSQL username |
| `DB_BIND` | `127.0.0.1` | Interface Postgres's published port binds to. Loopback only reaches from the same machine (or over an SSH tunnel); set to `0.0.0.0` to reach it from elsewhere. Only the Postgres password guards it |
| `DB_SHM_SIZE` | `1gb` | Size of `/dev/shm` in the Postgres container. Docker's own default is 64MB, small enough that a parallel scan over a large table fails the query with "No space left on device". It is a ceiling, not RAM claimed at startup, but what it does claim is RAM, competing with the page cache. Lower it on a small host; raise it only after a query has failed that way |
| `PORT` | `3333` | Host port the API is exposed on |
| `HEALTHCHECK_HOST` | `localhost` | Host the container's own healthcheck calls. Leave it at `localhost` if you change `PORT` |
| `LOGS_PATH` | `./logs` | Host path bound to `/app/logs`. See [Logging](logging.md) |
| `CACHE_TTL` | `86400` | Default cache TTL in seconds (24 hours); some endpoints use their own TTL |
| `SEARCH_STORED_FILL_ENABLED` | `false` | Let `/search` and `/{region}/search` add matching stored books that Audible still lists but no longer sells and its search leaves out. Environment only: no request can turn it on |
| `LOG_LEVEL` | `INFO` | Log verbosity: `DEBUG`, `INFO`, `WARNING`, or `ERROR` |
| `LOG_RETENTION_DAYS` | `7` | Days of rotated logs to keep. `0` = infinite, no rotation |
| `AXIOM_TOKEN` | none | Axiom API token (optional; leave blank to log to stdout and the log file only) |
| `AXIOM_DATASET` | `libex` | Axiom dataset name |
| `AUDIBLE_PROXY_URL` | blank | Optional, recommended. Proxy URL for outbound Audible requests only. Blank, the API calls Audible directly from your host and logs that at startup. Set, Audible sees the proxy's address instead of the one your API answers on. Only `http://` and `https://` are supported; any other scheme, or a value that doesn't parse as a proxy URL, refuses to start rather than send traffic out unproxied. API serving, the database, and logging are unaffected either way. See [Egress](egress.md) |
| `SEED_SECRET` | none | SHA-256 hex digest (64 characters) of the bearer token for the internal seed endpoint. Empty, or anything that isn't a 64-character hex digest (such as an old PBKDF2 hash), disables the endpoint. Generate with `python -m app.api.routes.internal.router` |
| `INGEST_SECRET` | none | SHA-256 hex digest (64 characters) of the bearer token for the internal endpoint that adds a book by hand. Empty, or anything that isn't a 64-character hex digest, disables the endpoint. It must differ from `SEED_SECRET`. Generate with `python -m app.api.routes.internal.router` |

The VPN container's variables (`API_VPN_*`, `API_WG_*`) are in [Egress](egress.md).

`DATABASE_URL` is constructed automatically by docker-compose from `DB_NAME`, `DB_USER`, and `DB_PASSWORD`. Only set it manually if running outside of Docker, and whatever it points at must be PostgreSQL 14 or newer. See [Install](install.md#requirements).

This stack also creates two Docker networks, `libex-db` and `libex-egress`, which the other four stacks join by name. Deploy it first.

## Seeder stack (`docker-compose.seeder.yml`)

The seeder is not part of the API stack. It deploys as its own stack, with its own environment, on the same Docker host as the API stack. See [Background jobs](jobs.md#seeder) for what it does.

| Variable | Default | Description |
|----------|---------|-------------|
| `DB_PASSWORD` | none | **Required.** The same password the API stack's `DB_PASSWORD` carries |
| `SEEDER_PROXY_URL` | none | **Required.** The seeder's own outbound proxy, separate from the API stack's `AUDIBLE_PROXY_URL` so it never shares the API's exit IP. Its hostname must contain `seeder` or the seeder refuses to start. See [Egress](egress.md) |
| `DB_USER` | `libex` | PostgreSQL username |
| `DB_NAME` | `libex` | PostgreSQL database name |
| `CACHE_TTL` | `86400` | Shared with the API stack. Both write into the same cache table |
| `SEEDER_INTERVAL_HOURS` | `24` | Hours between seeder cycles |
| `SEEDER_REQUEST_DELAY` | `1.0` | Seconds between Audible requests during seeding |
| `SEEDER_REGIONS` | `us` | Comma-separated regions to seed (e.g. `us,uk,de`) |
| `SEEDER_NEW_RELEASES_INTERVAL_HOURS` | `24` | Hours between new-releases worker runs |
| `SEEDER_REFRESH_ENABLED` | `false` | Re-fetch a book's details around its release date, from pre-order through 30 days after release |
| `SEEDER_MEM_LIMIT` | `1g` | Memory ceiling for the seeder container. Sized against its worst-case backlog, not measured against a live run. Raise it if the container is repeatedly OOM-killed and restarted rather than assuming a bug |
| `LOGS_PATH` | `./logs` | Host path bound to `/app/logs` |
| `LOG_RETENTION_DAYS` | `7` | Days of rotated logs to keep. `0` = infinite, no rotation |
| `LOG_LEVEL` | `INFO` | Log verbosity: `DEBUG`, `INFO`, `WARNING`, or `ERROR` |
| `AXIOM_TOKEN` | none | Axiom API token (optional; leave blank to log to stdout and the log file only) |
| `AXIOM_DATASET` | `libex` | Axiom dataset name |

`DB_PASSWORD` and `SEEDER_PROXY_URL` have no default in `docker-compose.seeder.yml`. A missing one fails the stack deploy naming the variable, rather than starting a container that can't connect. The VPN container's variables (`SEEDER_VPN_*`, `SEEDER_WG_*`) are in [Egress](egress.md).

## Chapter backfill stack (`docker-compose.backfill.yml`)

A one-off job, not a long-running service: it fills in chapters for stored books that have none checked yet, then exits (`restart: "no"`, so a finished run stays finished). Deploy after the API stack. See [Background jobs](jobs.md#chapter-backfill).

| Variable | Default | Description |
|----------|---------|-------------|
| `DB_PASSWORD` | none | **Required.** The same password the API stack's `DB_PASSWORD` carries |
| `BACKFILL_PROXY_URL` | none | **Required.** This stack's own outbound proxy, separate from the other stacks'. Its hostname must contain `backfill` or the job refuses to start. See [Egress](egress.md) |
| `DB_USER` | `libex` | PostgreSQL username |
| `DB_NAME` | `libex` | PostgreSQL database name |
| `LOGS_PATH` | `./logs` | Host path bound to `/app/logs` |
| `LOG_RETENTION_DAYS` | `7` | Days of rotated logs to keep. `0` = infinite, no rotation |
| `AXIOM_TOKEN` | none | Axiom API token (optional; leave blank to log to stdout and the log file only) |
| `AXIOM_DATASET` | `libex` | Axiom dataset name |

Log level is fixed at `INFO` in this stack, not operator-configurable. The mechanism that backs off when Audible starts rate-limiting reads its own `WARNING` lines. The VPN container's variables (`BACKFILL_VPN_*`, `BACKFILL_WG_*`) are in [Egress](egress.md).

## Corpus refresh stack (`docker-compose.refresh.yml`)

Another one-off job: it re-fetches every stored book so a fix reaches existing rows, then exits. It ships running `--dry-run` (prints the plan and still reads the database, but never calls Audible). Edit the file to swap in the real command when you're ready to run it. Deploy after the API stack. See [Background jobs](jobs.md#corpus-refresh).

| Variable | Default | Description |
|----------|---------|-------------|
| `DB_PASSWORD` | none | **Required.** The same password the API stack's `DB_PASSWORD` carries |
| `REFRESH_PROXY_URL` | none | **Required.** This stack's own outbound proxy, separate from the other stacks'. Its hostname must contain `refresh` or the job refuses to start. See [Egress](egress.md) |
| `REFRESH_RESUME_FROM` | none | `ASIN:region` to resume from after a stop. A clean stop prints `RESUME CURSOR: <asin>:<region>` as its last log line. Put that here and redeploy to pick up after it. Blank starts from the beginning; a bare ASIN is refused |
| `DB_USER` | `libex` | PostgreSQL username |
| `DB_NAME` | `libex` | PostgreSQL database name |
| `CACHE_TTL` | `86400` | Shared with the API stack. Both write into the same cache table |
| `LOGS_PATH` | `./logs` | Host path bound to `/app/logs` |
| `LOG_RETENTION_DAYS` | `7` | Days of rotated logs to keep. `0` = infinite, no rotation |
| `AXIOM_TOKEN` | none | Axiom API token (optional; leave blank to log to stdout and the log file only) |
| `AXIOM_DATASET` | `libex` | Axiom dataset name |

Log level is fixed at `INFO` in this stack. The resume cursor is an `INFO` line, and the aborts on sustained rate-limiting or server errors only fire on lines that level lets through. Stop it with `docker stop -t 610 libex-refresh-corpus` (or stop the stack; its `stop_grace_period` is already `610s`). A stop can spend up to two 300-second write drains, and cutting it short rewinds the resume cursor by a whole page. The VPN container's variables (`REFRESH_VPN_*`, `REFRESH_WG_*`) are in [Egress](egress.md).

## Backup stack (`docker-compose.backup.yml`)

Its own stack, with no VPN. It talks only to Postgres and to your backup destination, never to Audible. Deploy after the API stack. See [Background jobs](jobs.md#backup) for what it does when no destination is configured.

| Variable | Default | Description |
|----------|---------|-------------|
| `DB_PASSWORD` | none | **Required.** The same password the API stack's `DB_PASSWORD` carries |
| `DB_USER` | `libex` | PostgreSQL username |
| `DB_NAME` | `libex` | PostgreSQL database name |
| `BACKUP_TIMEZONE` | `UTC` | IANA timezone name (e.g. `Europe/London`) that `BACKUP_TIME` is local to |
| `BACKUP_PERIOD` | `daily` | `daily`, `weekly`, or `monthly` |
| `BACKUP_TIME` | `03:00` | Time of day to run, `HH:MM`, local to `BACKUP_TIMEZONE` |
| `BACKUP_DAY_OF_WEEK` | `sunday` | Used only when `BACKUP_PERIOD=weekly` |
| `BACKUP_DAY_OF_MONTH` | `1` | Used only when `BACKUP_PERIOD=monthly` |
| `BACKUP_RETENTION_RECENT` | `6` | How many of the most recent dumps to keep |
| `BACKUP_RETENTION_AGED_DAYS` | `30` | Also keeps the newest dump at least this many days old, plus the oldest one not yet this old, so a problem noticed late still has an old-enough copy to recover from. `0` disables both aged tiers |
| `BACKUP_DUMP_TIMEOUT_SECONDS` | `3600` | Ceiling on how long `pg_dump` is allowed to run. If you raise it past 3600, raise `stop_grace_period` in `docker-compose.backup.yml` with it, to 300 seconds above the new value (it ships at `3900s`) |
| `BACKUP_DESTINATION_TIMEOUT_SECONDS` | `3600` | Ceiling on how long the upload to the destination is allowed to take |
| `BACKUP_FTPS_HOST` | none | FTPS server. Blank = no destination configured. The container comes up, says so in its log, and waits rather than exiting |
| `BACKUP_FTPS_PORT` | `21` | Explicit FTPS (upgraded with `AUTH TLS`), not implicit FTPS on port 990. The two are not interchangeable |
| `BACKUP_FTPS_USER` | none | FTPS username |
| `BACKUP_FTPS_PASSWORD` | none | FTPS password |
| `BACKUP_FTPS_PATH` | none | Directory on the server to write dumps into. Required once a host is set. There's no way to mean "the login's default directory" other than setting this to `.` |
| `BACKUP_FTPS_CA_PATH` | `libex-backup-ca` (named volume) | Host directory holding the server's certificate, mounted read-only into the container. Set to a real path (e.g. `./ftps-ca`) if your destination presents a self-signed certificate, which is the common case for a NAS. There is no setting to skip verification |
| `BACKUP_FTPS_CA_BUNDLE` | none | Path to the certificate file inside the container, under the `BACKUP_FTPS_CA_PATH` mount |
| `BACKUP_FTPS_SERVER_HOSTNAME` | none | Set only if the certificate's name doesn't match the address you connect to (e.g. a NAS certificate for `nas.local` reached at its LAN IP) |
| `BACKUP_SPOOL_PATH` | `libex-backup-spool` (named volume) | Working area for one dump on its way to the destination. Change to a host path only if you need it on a particular disk. Docker owns the default volume's permissions for you, a bind-mounted path does not |
| `BACKUP_MEM_LIMIT` | `512m` | Memory ceiling for the backup container. Guards against a large dump being read into memory rather than streamed. Raise it if the container is OOM-killed |
| `LOGS_PATH` | `./logs` | Host path bound to `/app/logs` |
| `LOG_RETENTION_DAYS` | `7` | Days of rotated logs to keep. `0` = infinite, no rotation |
| `LOG_LEVEL` | `INFO` | Log verbosity: `DEBUG`, `INFO`, `WARNING`, or `ERROR` |
| `AXIOM_TOKEN` | none | Axiom API token (optional; leave blank to log to stdout and the log file only) |
| `AXIOM_DATASET` | `libex` | Axiom dataset name |

There is no `BACKUP_ENABLED`. What turns backups on is configuration. Leave the FTPS settings blank and the stack runs with nothing to do; fill in a host, user, password, and path and it starts backing up to schedule. A misspelled `BACKUP_*` name sets nothing and raises no error. The container's startup log line names the destination it actually resolved, so check that after a change.

## Connection budget

Postgres is started with `max_connections=200`. The API's 6 workers account for up to 120 of those. The seeder and corpus refresh each add up to 20 more while running, chapter backfill up to 16, and backup none at all (it only shells out to `pg_dump`). Running every stack at once still leaves headroom under 200. Raise `max_connections` in `docker-compose.yml`'s postgres command if you add more Libex stacks against the same database than that.
