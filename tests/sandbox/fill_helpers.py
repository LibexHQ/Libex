"""
The checks and the log-counting meter of test_96_search_fill, kept apart from
the tests so the pure parts run in the ordinary unit suite, with no sandbox.
"""

# Standard library
import difflib
import itertools
import os
import re
import time
import unicodedata
from dataclasses import dataclass

# Third party
import pytest

# Searches the fill battery may send in the whole run. The shared 120 in
# run.sh covers the ingest probes; a battery with repeated walks needs more.
FILL_BUDGET = int(os.environ.get("LIBEX_SANDBOX_SEARCH_FILL_BUDGET", "800"))
UNSOLD = "NOT_AVAILABLE_FOR_PURCHASE"


# ------------------------------------------------------------------ pure checks

def unsold(row) -> bool:
    """The row says Audible no longer sells it. Audible's own search returns some such rows."""
    return row.get("productState") == UNSOLD


def is_fill(row) -> bool:
    """A row the store added: marked by `mark`, never by its state alone."""
    return row.get("_fill") is True


def mark(rows):
    """
    Marks the fills among a response's rows. A stored row leaves through the
    stored copy's own shape and carries its `updatedAt`; a row Audible sent is
    built from Audible's product and has none, whatever state it is in. That
    tells them apart per row, with no help from the fill-off run or the oracle's planned set.
    """
    for r in rows:
        r["_fill"] = r.get("updatedAt") is not None


def audible_asins(pages) -> list[str]:
    return [r["asin"] for rows in pages for r in rows if not is_fill(r)]


def mismatch(a, b) -> int:
    """Rows that differ between two ASIN lists, counted from the larger side of each edit."""
    ops = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    return sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in ops if tag != "equal")


def ab_report(on_pages, on_requests, off_walks, limit, skipped=0):
    """
    One fill-on walk against the repeated fill-off walks. `baseline` is how far
    two off walks of the same search differ from each other (Audible's own
    movement); a page asked for twice may add up to one Audible page of rows,
    and so may a page whose fill read was skipped (the store failing partway
    through a walk: a fill read that fails on one page leaves the rows at that seam able to repeat).
    """
    off = [audible_asins(w) for w in off_walks]
    on = audible_asins(on_pages)
    baseline = max((mismatch(a, b) for a, b in itertools.combinations(off, 2)), default=0)
    best = min(range(len(off)), key=lambda i: mismatch(on, off[i][:len(on)]))
    differ = mismatch(on, off[best][:len(on)])
    fills = sum(1 for rows in on_pages for r in rows if is_fill(r))
    straddles = sum(1 for n in on_requests if n == 2)
    allowed = baseline + limit * (straddles + skipped)
    lost = len(off[best]) - len(on)
    ops = [(tag, [i1, i2], [j1, j2], on[i1:i2][:5], off[best][j1:j2][:5]) for tag, i1, i2, j1, j2 in
           difflib.SequenceMatcher(None, on, off[best][:len(on)], autojunk=False).get_opcodes() if tag != "equal"]
    return {
        "ops": ops, "skipped_pages": skipped,
        "baseline": baseline, "differ": differ, "straddled_pages": straddles, "allowed": allowed,
        "fills": fills, "lost_to_horizon": lost,
        "ok": differ <= allowed and lost <= fills + allowed and lost >= -allowed,
    }


def placement_problems(rows, placed, limit, audible):
    """
    The fills on page 0 against where the planner puts them: anchor plus its
    index in the merged list, with the anchors cut at the end of Audible's rows
    when they run out before the page does (`audible` is how many it sent). A
    fill is never first while Audible sent any, and a T3 never sits in the page
    while Audible has rows to fill it.
    """
    end = audible if audible < limit else None
    shown = {r["asin"] for r in rows if not is_fill(r)}
    if shown & {a for a, _t, _n in placed}:
        return []  # Audible sent a planned book itself, which shifts the rest
    where = {a: (anchor if end is None else min(anchor, end)) + j for j, (a, _t, anchor) in enumerate(placed)}
    predicted = {a: pos for a, pos in where.items() if pos < limit}
    actual = {r["asin"]: i for i, r in enumerate(rows) if is_fill(r)}
    tiers = {a: t for a, t, _n in placed}
    problems = []
    for asin, pos in actual.items():
        if pos == 0 and audible > 0:
            problems.append("a fill in slot 0")
        if tiers.get(asin) == "T3" and pos < limit and end is None:
            problems.append("a T3 fill in the first page")
        if predicted.get(asin) != pos:
            problems.append("a fill off its planned position")
    problems += ["a planned fill missing" for a in predicted if a not in actual]
    return problems


def page_zero_noise(off_walks):
    """
    How far Audible's own first page moves between repeated fill-off walks of
    one search. Each walk is what `run_walk` returns: a dict whose "pages" holds
    the rows of every page served.
    """
    firsts = [audible_asins(w["pages"][:1]) for w in off_walks if w["pages"]]
    return max((mismatch(a, b) for a, b in itertools.combinations(firsts, 2)), default=0)


def first_page_problems(on_rows, off_rows, bound):
    """
    Whether the Audible rows of a fill-on first page are the fill-off page's
    leading rows, within `bound` rows of difference. The fill takes slots, so
    the on page is a prefix of the off page, never a reordering of it.
    """
    on = audible_asins([on_rows])
    return mismatch(on, audible_asins([off_rows])[:len(on)]) > bound


def p(values, q):
    values = sorted(values)
    return values[min(len(values) - 1, int(q * len(values)))] if values else None


def fold(text):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text or "").casefold())


# ------------------------------------------------------------------ the meter

@dataclass
class Got:
    status: int
    rows: list
    requests: int
    fill: dict | None
    ms: float
    audible: int = 0  # the rows Audible sent for it, from the app's own log line


class Meter:
    """One search at a time, a second apart, counted from the app's own log lines."""

    SNAP = (
        'L=$(cat /app/logs/* 2>/dev/null); '
        'printf "%s\\n" "$L" | grep -cF "Requested Audible Search"; '
        'printf "%s\\n" "$L" | grep -cE "status_code: (429|403)|returned (429|403)"; '
        'printf "%s\\n" "$L" | grep -cF "Search stored fill"; '
        'echo FILL; printf "%s\\n" "$L" | grep -F "Search stored fill" | sort | tail -n 1; '
        'echo AUDIBLE; printf "%s\\n" "$L" | grep -F "Requested Audible Search" | sort | tail -n 2'
    )

    def __init__(self, sbx):
        self.sbx, self.spent, self.last = sbx, 0, 0.0
        self.snap = self._snap()

    def _snap(self):
        out = self.sbx.compose("exec", "-T", "api", "sh", "-c", self.SNAP).stdout.split("\n")
        at = out.index("FILL")
        end = out.index("AUDIBLE")
        return int(out[0]), int(out[1]), int(out[2]), "".join(out[at + 1:end]), out[end + 1:]

    @staticmethod
    def parse(line):
        found = re.search(r"\((region: .*)\)\s*$", line)
        if not found:
            return None
        fields = {k: v for k, v in re.findall(r"(\w+): ([^,)]+)", found.group(1))}
        for k, v in fields.items():
            try:
                fields[k] = float(v) if "." in v else int(v)
            except ValueError:
                pass
        fields["skipped"] = "Search stored fill skipped" in line
        return fields

    def get(self, path, params, planned=1, expect_line=False) -> Got:
        wait = 1.0 - (time.monotonic() - self.last)
        if wait > 0:
            time.sleep(wait)
        if self.spent + planned > FILL_BUDGET:
            pytest.exit(f"search budget {FILL_BUDGET} would be passed (spent {self.spent})", returncode=3)
        before = self.snap
        began = time.monotonic()
        resp = self.sbx.http.get(path, params=params)
        ms = (time.monotonic() - began) * 1000
        time.sleep(0.4)  # the log queue drains a moment after the answer
        after = self._snap()
        for _ in range(4 if expect_line else 0):
            if after[2] > before[2]:
                break
            time.sleep(0.5)
            after = self._snap()
        self.last, self.snap = time.monotonic(), after
        self.spent += after[0] - before[0]
        if after[1]:
            pytest.exit("Audible throttled or refused (429/403); aborting the run", returncode=3)
        fill = self.parse(after[3]) if after[2] > before[2] else None
        sent = after[0] - before[0]
        lines = [line for line in after[4] if line]
        results = [int(m) for line in lines[-sent:] for m in re.findall(r"results: (\d+)", line)] if sent else []
        body = resp.json() if resp.status_code == 200 else None
        rows = body["matches"] if isinstance(body, dict) else (body or [])
        return Got(resp.status_code, rows, sent, fill, ms, sum(results))

    def search(self, region, params, limit=10, page=0, expect_line=False):
        return self.get("/search", {"region": region, **params, "limit": limit, "page": page},
                        planned=2 if page else 1, expect_line=expect_line)

    def abs(self, region, params, expect_line=False):
        return self.get(f"/{region}/search", params, planned=1, expect_line=expect_line)
