# Logging

On your own instance you are the operator: you decide what is logged and where it goes, and nothing from your instance reaches me. The full account of what the software does as shipped is the [self-hosted section of the privacy notice](https://github.com/LibexHQ/Libex/blob/main/PRIVACY.md#self-hosted-instances). It is not repeated here.

The settings that control it:

| Variable | Default | What it does |
|---|---|---|
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. Warnings and errors go to stderr, everything else to stdout |
| `LOG_RETENTION_DAYS` | `7` | Days of rotated log files to keep. `0` keeps them forever, with no rotation |
| `AXIOM_TOKEN` | none | Leave it empty and nothing leaves your server. Set it and logs also go to [Axiom](https://axiom.co) |
| `AXIOM_DATASET` | `libex` | The Axiom dataset to write to |
| `LOGS_PATH` | `./logs` | Host path for the log file. Libex writes a rotating `libex.log` there |

Rotation is daily. Docker keeps its own copy of the same lines, which the compose files cap at five 10 MB files per container.

To have every stack append to one `libex.log`, set the same absolute `LOGS_PATH` and the same `LOG_RETENTION_DAYS` in each stack. [`.env.example`](https://github.com/LibexHQ/Libex/blob/main/.env.example) explains why that is safe.

Structured context (counts, IDs) is appended to each line, so you can see what a task actually did. Set `LOG_LEVEL=DEBUG` for more detail when troubleshooting. The chapter backfill and corpus refresh stacks fix the level at `INFO`; see [Configuration](configuration.md).
