# Running your own Libex

These pages are for running your own copy of Libex. If you only want to call the API, you don't need any of this: use [libexdb.com](https://libexdb.com), and the [README](https://github.com/LibexHQ/Libex#readme) covers every endpoint.

Your own instance is the same code that runs libexdb.com. It starts with an empty library and fills it from the requests you make, and from the seeder if you choose to run it. What you configure, what you leave off and what you log is up to you.

## What differs from libexdb.com

The code, endpoints and response shapes are the same. What you'll notice as a caller:

- Your library starts empty. Stored-book lists (`/db/*`, including `/db/new-releases` and `/db/coming-soon`) hold what your instance has fetched, and are only as complete as what you've requested or seeded.
- The stored search fill is off by default. Set `SEARCH_STORED_FILL_ENABLED=true` for `/search` and `/{region}/search` to add stored books that Audible still lists but no longer sells.
- `CACHE_TTL` defaults to 86400 seconds (24 hours). For what the public instance runs, see [How libexdb.com is configured](https://github.com/LibexHQ/Libex#how-libexdbcom-is-configured).
- Logging, and what leaves your server, is yours to decide. See [Logging](logging.md).
- Libex has no accounts, keys or rate limits, on your instance as on libexdb.com.

## Where to start

| If you want to | Read |
|---|---|
| Get an instance running | [Install](install.md) |
| Know what each setting does and what it defaults to | [Configuration](configuration.md) |
| Send Audible traffic through a proxy or VPN | [Egress](egress.md) |
| Grow the library, fill in chapters, refresh stored books or take backups | [Background jobs](jobs.md) |
| Move to a new version | [Upgrading](upgrading.md) |
| Decide what your instance logs | [Logging](logging.md) |
| Use Libex's lookups as a Python package or command-line tool, with no server | [Library and CLI](library.md) |
| Fix something that isn't working | [FAQ](faq.md) |

## The shape of it

Libex ships as five Docker Compose stacks. The API stack is the only one you need to serve requests. The other four are optional jobs that join the API stack's Docker networks by name, so the API stack is always deployed first:

| Stack | Compose file | What it is |
|---|---|---|
| API | `docker-compose.yml` | The API and its PostgreSQL database |
| Seeder | `docker-compose.seeder.yml` | Expands the local library in the background |
| Chapter backfill | `docker-compose.backfill.yml` | Fills in chapters for stored books that have none, then exits |
| Corpus refresh | `docker-compose.refresh.yml` | Re-fetches every stored book, then exits |
| Backup | `docker-compose.backup.yml` | Scheduled PostgreSQL backups |

The compose files are in the [repository](https://github.com/LibexHQ/Libex).
