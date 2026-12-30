# Library and CLI

`libex-core` is the same Audible lookups as a Python package and a command-line tool, with no server involved: books, chapters, series, authors, narrators, search and new releases, in all eleven regions, with an optional local database.

```bash
pip install libex-core
libex-core book get ASIN --region us
```

Requests leave from your own machine, so it asks you to choose a proxy or direct connection before it sends anything.

Setup, commands, exit codes and the local store are on the [PyPI page](https://pypi.org/project/libex-core/) ([source](https://github.com/LibexHQ/Libex/blob/main/PYPI.md)). You don't need it to run a Libex server.
