"""
Shared stand-ins for the stored fill's tests: candidates as the reader returns
them, with the match components rounded to 32-bit floats as the server's are, and
a fake Audible that answers a search page by page.
"""

# Standard library
import struct

# Local
from libex_core.storage.read.search import FillCandidate


def f4(value):
    """The nearest 32-bit float, which is what pg_trgm hands back."""
    return struct.unpack("f", struct.pack("f", value))[0]


def candidate(
    asin="B0FILL0001",
    title="Some Long Title Nobody Typed",
    *,
    subtitle=None,
    ws=0.0,
    cov=0.0,
    series_title=None,
    series_position=None,
    series_ws=None,
    series_cov=None,
    folded_title=None,
    region="us",
):
    return FillCandidate(
        asin=asin,
        region=region,
        title=title,
        subtitle=subtitle,
        folded_title=folded_title if folded_title is not None else f"{title} {subtitle or ''}".lower(),
        ws=None if ws is None else f4(ws),
        cov=None if cov is None else f4(cov),
        series_title=series_title,
        series_position=series_position,
        series_ws=None if series_ws is None else f4(series_ws),
        series_cov=None if series_cov is None else f4(series_cov),
    )


# ============================================================
# A fake Audible
# ============================================================

class FakeAudible:
    """Answers a catalog search page by page, from one sequence of ASINs per
    limit, as Audible does: the same query can come in a different order at
    another limit, repeat or skip rows inside a walk, answer `[]` past the end
    of a small set and, past offset plus limit of 500, answer a fixed full page
    of books it never served. Every request is recorded as (page, limit)."""

    def __init__(self, sequence, *, total="exact", changing=False):
        self._sequence = sequence
        self._total = total
        self._changing = changing
        self.requests = []
        self._asked = {}

    def sequence(self, limit):
        return self._sequence[limit] if isinstance(self._sequence, dict) else self._sequence

    def total(self, limit):
        if self._total == "exact":
            return len(self.sequence(limit))
        return self._total

    async def page(self, k, limit):
        self.requests.append((k, limit))
        if (k + 1) * limit > 500:
            return [{"asin": f"PLATEAU{i:04d}"} for i in range(limit)], self.total(limit)
        rows = [{"asin": asin} for asin in self.sequence(limit)[k * limit:(k + 1) * limit]]
        asked = self._asked[(k, limit)] = self._asked.get((k, limit), 0) + 1
        if self._changing and asked > 1 and len(rows) > 1:
            rows[0], rows[1] = rows[1], rows[0]
        return rows, self.total(limit)
