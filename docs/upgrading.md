# Upgrading

Libex is deployed from its published image, so an upgrade is pulling a newer image and redeploying the stacks. Each version's changes are in the [changelog](https://github.com/LibexHQ/Libex/blob/main/CHANGELOG.md). Only the API container runs the database migration at startup, so redeploy the API stack first.

Some releases need more than a redeploy. Those are below.

## Upgrading to 2.2.12

From 2.2.12 the API stack deploys without `AUDIBLE_PROXY_URL` again. A blank value sends the API's Audible requests directly and logs that at startup. The seeder, backfill, and refresh stacks still refuse to start without their own proxy.

## Upgrading to 2.2.0

2.2.0 stores a book or series once per region, which changes the database keys. An instance that already holds data has to be prepared first. A fresh, empty database needs none of this. On one that holds data, the 2.2.0 container refuses to start until `finalize` has run.

1. These modes need the image to be 2.1.2 or newer. With the API still up on it, run them one at a time inside the running API container (`docker exec <api-container> python -m scripts.region_keys <mode>`): `expand`, `backfill`, `index`, then `verify --pre-window`. They are additive and the running API is unaffected.
2. In a short maintenance window with every writer stopped (the API, seeder, backfill and refresh stacks): take a backup, then run `finalize --i-have-stopped-writers`. The API container is stopped by now, so run it as a one-off container from the same 2.1.2 (or newer 2.1.x) image the API was running, with the API's environment and network and the command overridden to `python -m scripts.region_keys finalize --i-have-stopped-writers`. Then deploy 2.2.0. If `index` ran from a version before 2.2.0, the migration builds the genre index itself, which adds about 80 seconds on roughly 10.6 million genre links to the window.
3. With 2.2.0 up, run `validate` from the 2.2.0 API container (`docker exec <api-container> python -m scripts.region_keys validate`). It needs the 2.2.0 image and does not exist in 2.1.x. It checks the existing rows against the new foreign keys without blocking reads or writes.

`unfinalize --i-have-stopped-writers` undoes `finalize` while still on 2.1.x. Rolling the schema back after 2.2.0 has started refuses once any ASIN is stored under more than one region.
