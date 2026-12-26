"""
Snapshot mode only (conftest drops it otherwise): the search stored fill on a
restored production dump, with Audible live.

The stack is run twice over the same queries, once with the fill off and once
on, and every check reads what those two runs saw. Audible's own rows are the
baseline: the off walks are repeated, so how much Audible's answer moves
between identical requests is measured, and only a difference beyond that, plus
what a page that was asked for twice can add, counts against the fill.

Measurements are written to an untracked file and never asserted unless the
plan gives a number. Audible requests are counted from the app's own log lines
(this file keeps its own budget; see FILL_BUDGET), and no query text or ASIN is
ever written to a log from here.

The fill is switched per run through LIBEX_SANDBOX_STORED_FILL in compose.yml (default off).
"""

# Standard library
import concurrent.futures
import difflib
import itertools
import json
import os
import re
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

# Third party
import pytest

pytestmark = pytest.mark.timeout(14400)

FILL_VAR = "LIBEX_SANDBOX_STORED_FILL"
# Searches this file may send in the whole run. The shared 120 in
# run.sh covers the ingest probes; a battery with repeated walks needs more.
FILL_BUDGET = int(os.environ.get("LIBEX_SANDBOX_SEARCH_FILL_BUDGET", "800"))
WALKS = int(os.environ.get("LIBEX_SANDBOX_SEARCH_FILL_WALKS", "3"))
UNSOLD = "NOT_AVAILABLE_FOR_PURCHASE"
# What the oracle's own read can say when the machine is loaded: it has no answer.
UNKNOWN = ("timeout", "read_failed")
THROTTLED = re.compile(r"status_code: (429|403)|returned (429|403)")
ASIN = re.compile(r"\b(?:B0[0-9A-Z]{8}|[0-9]{9}[0-9X])\b")

AF7 = {"us": "B003XOCKIK", "ca": "B072P6PWB2", "uk": "B079WXZDSP", "au": "B01BB3VUQW", "de": "B079WWV3QC"}
MARTIAN = "B00B5HZGUG"
REGIONS = ("us", "uk", "ca", "au", "de", "fr", "it", "es", "jp", "in", "br")
# (id, region, params, limit): Sanderson's tied order at two limits, a large set
# with a drifting total, a small set that ends early and a person.
WALKS_LIST = [
    ("af-series", "us", {"title": "Artemis Fowl"}, 10),
    ("sanderson-10", "us", {"author": "Brandon Sanderson"}, 10),
    ("sanderson-50", "us", {"author": "Brandon Sanderson"}, 50),
    ("harry-potter-50", "us", {"title": "Harry Potter"}, 50),
    ("mistborn-10", "us", {"title": "Mistborn"}, 10),
    ("colfer-10", "us", {"author": "Eoin Colfer"}, 10),
]
# The searches with big result sets, walked once more with the fill off after the fill-on phase, so Audible's
# own movement between the two phases is measured and not guessed.
AFTER = ("sanderson-10", "sanderson-50", "harry-potter-50")
TIMEOUT_CLASS = ["The", "love", "Life", "War"]
FLOOD_CLASS = [("us", "Atlantis"), ("us", "Harry Potter"), ("us", "Smith"), ("us", "John"),
               ("de", "Der"), ("fr", "Le"), ("it", "Il"), ("es", "El"), ("br", "O")]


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
    tells them apart per row, with no help from the fill-off run or the plan.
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
    through a walk, which the plan accepts: the rows at that seam can repeat).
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


# ------------------------------------------------------------------ in-container scripts

ORACLE = r'''
import asyncio, json, sys
from app.services.audible import search as S
from libex_core.lookup import _fill_tiers as T

async def one(c):
    q, skip = S._fill.fill_query(**c["params"])
    if q is None:
        return {"skip": skip}
    read, _ = S._fill.stored_reads(S._FillSessions(), q, c["region"])
    scan = await read()
    if scan is None:
        return {"skip": "read_failed"}
    if scan.skipped:
        return {"skip": scan.skipped}
    placed = T.place(T.rank(q.text, scan.candidates, cjk=q.cjk))
    return {"candidates": len(scan.candidates), "placed": [[p.candidate.asin, p.tier, p.anchor] for p in placed]}

async def main():
    out = {}
    for c in PAYLOAD:
        out[c["id"]] = await one(c)
    print(json.dumps(out))
asyncio.run(main())
'''

BENCH = r'''
import asyncio, json, sys, time
from sqlalchemy import text
from app.services.audible import search as S
from app.db.session import AsyncSessionFactory
from libex_core.lookup import _fill_tiers as T

cfg = PAYLOAD
peak = [0]

async def watch(stop):
    while not stop.is_set():
        async with AsyncSessionFactory() as s:
            n = (await s.execute(text("select count(*) from pg_stat_activity where datname = current_database()"))).scalar()
        peak[0] = max(peak[0], n)
        await asyncio.sleep(0.1)

async def read(c):
    q, _ = S._fill.fill_query(**c["params"])
    r, _ = S._fill.stored_reads(S._FillSessions(), q, c["region"])
    began = time.monotonic()
    scan = await r()
    ms = (time.monotonic() - began) * 1000
    if scan is None:
        return ms, "failed", True
    if scan.skipped:
        return ms, scan.skipped, True
    placed = {p.candidate.asin for p in T.place(T.rank(q.text, scan.candidates, cjk=q.cjk))}
    if c.get("expect"):
        return ms, "ok", c["expect"] in placed
    if c.get("absent"):
        return ms, "ok", c["absent"] not in placed
    return ms, "ok", True

async def level(c, n):
    outcomes = []
    async def worker():
        for _ in range(max(1, cfg["reads"] // n)):
            outcomes.append(await read(c))
    await asyncio.gather(*[worker() for _ in range(n)])
    ms = sorted(o[0] for o in outcomes)
    reasons = {}
    for o in outcomes:
        reasons[o[1]] = reasons.get(o[1], 0) + 1
    return {"n": len(ms), "p50": ms[len(ms) // 2], "p95": ms[min(len(ms) - 1, int(0.95 * len(ms)))],
            "max": ms[-1], "outcomes": reasons, "wrong": sum(1 for o in outcomes if not o[2])}

async def main():
    stop = asyncio.Event()
    watcher = asyncio.create_task(watch(stop))
    out = {}
    for c in cfg["classes"]:
        out[c["id"]] = {str(n): await level(c, n) for n in cfg["levels"]}
    stop.set()
    await watcher
    print(json.dumps({"classes": out, "peak_connections": peak[0]}))
asyncio.run(main())
'''

FLOOD = r'''
import asyncio, json, logging, sys, time
from app.services.audible import search as S
from app.db.session import AsyncSessionFactory

cfg = PAYLOAD
reasons = {}

class Count(logging.Handler):
    def emit(self, record):
        why = getattr(record, "reason", None)
        if why:
            reasons[why] = reasons.get(why, 0) + 1

log = logging.getLogger("libex")
log.setLevel(logging.INFO)
log.addHandler(Count())

async def page(get, region, params):
    await asyncio.sleep(cfg["audible_ms"] / 1000)
    return [], 0

async def products(get, region, params):
    await asyncio.sleep(cfg["audible_ms"] / 1000)
    return []

S.fetch_search_page = page
S.fetch_search_products = products
outcomes, times = {}, []

async def worker(i, until):
    n = 0
    while time.monotonic() < until:
        q = cfg["queries"][(i + n) % len(cfg["queries"])]
        n += 1
        began = time.monotonic()
        async with AsyncSessionFactory() as session:
            try:
                rows = await S.search_with_stored_fill(q["region"], session, **q["params"])
                kind = "filled" if rows else "empty"
            except Exception as exc:
                kind = type(exc).__name__
        times.append((time.monotonic() - began) * 1000)
        outcomes[kind] = outcomes.get(kind, 0) + 1

async def main():
    until = time.monotonic() + cfg["seconds"]
    await asyncio.gather(*[worker(i, until) for i in range(cfg["concurrency"])])
    times.sort()
    print(json.dumps({"outcomes": outcomes, "reasons": reasons, "n": len(times),
                      "p50": times[len(times) // 2], "p95": times[int(0.95 * len(times))]}))
asyncio.run(main())
'''


def in_container(sbx, script, payload, env=(), timeout=1800):
    """Runs a script in the api container, over its own pool and database, and returns its last line as JSON."""
    args = ["exec", "-T"]
    for e in env:
        args += ["-e", e]
    code = f"import json\nPAYLOAD = json.loads({json.dumps(payload)!r})\n" + script
    done = sbx.compose(*args, "api", "python", "-", stdin=code, timeout=timeout)
    return json.loads(done.stdout.strip().splitlines()[-1])


# ------------------------------------------------------------------ the battery

def case(cid, region, params, kind, expect=(), marked=False, ab=False, limit=10, forbid=()):
    return {"id": cid, "region": region, "params": params, "limit": limit, "kind": kind,
            "expect": list(expect), "marked": marked, "ab": ab, "forbid": list(forbid)}


ABS_CASES = [
    ("abs-af7", "us", {"query": "Artemis Fowl 7"}, AF7["us"]),
    ("abs-af7-author", "us", {"query": "Atlantis Complex", "author": "Eoin Colfer"}, AF7["us"]),
    ("abs-af7-uk", "uk", {"query": "Artemis Fowl 7"}, AF7["uk"]),
    ("abs-martian", "us", {"query": "The Martian"}, MARTIAN),
    ("abs-person", "us", {"author": "Eoin Colfer"}, None),
    ("abs-wrong", "us", {"query": "Atlantis Gene"}, None),
]
ABS_OFF = {"abs-af7", "abs-person", "abs-wrong"}


def sql_rows(sbx, sql):
    return [line.split("\x1f") for line in sbx.psql(sql).split("\n") if line]


def build_cases(sbx, absent=None):
    """The battery. A pick the dump has no row for is left out and named in `absent`; what is required is checked by the caller."""
    absent = [] if absent is None else absent
    out = []
    for i, text in enumerate(["Atlantis Complex", "The Atlantis Complex", "Artemis Fowl and the Atlantis Complex",
                              "Atlantis Complx", "Artemis Fowl 7", "Artemis Fowl Book 7", "Artemis Fowl #7"]):
        out.append(case(f"af7-us-{i}", "us", {"title": text}, "af7", [AF7["us"]], True, True))
    out.append(case("af7-us-kw", "us", {"keywords": "Atlantis Complex"}, "af7", [AF7["us"]], True, True))
    out.append(case("af7-us-author", "us", {"title": "Atlantis Complex", "author": "Eoin Colfer"}, "af7", [AF7["us"]], True, True))
    for region in ("ca", "uk", "au", "de"):
        for i, text in enumerate(["Artemis Fowl 7", "Atlantis Complex"]):
            out.append(case(f"af7-{region}-{i}", region, {"title": text}, "af7", [AF7[region]], True, True))
    out.append(case("martian", "us", {"title": "The Martian"}, "af7", [MARTIAN], True, True))
    out.append(case("martian-narr", "us", {"title": "The Martian", "narrator": "R. C. Bray"}, "af7", [MARTIAN], True, True))
    out.append(case("series", "us", {"title": "Artemis Fowl"}, "af7", [AF7["us"]], True, True))
    # Numbered siblings: the book itself, and none of the others that differ only in a number.
    for cid, asin, region in (("sib-de", "B0H6H8J1CH", "de"), ("sib-us", "B0H6CQK59W", "us")):
        got = sql_rows(sbx, f"SELECT title FROM books WHERE asin = '{asin}' AND region = '{region}'")
        if not got:
            absent.append(f"sibling {asin} {region}")
            continue
        sibs = sql_rows(sbx, (
            "SELECT b.asin FROM books b WHERE region = '%s' AND product_state = '%s' AND asin <> '%s' "
            "AND b.title <> (SELECT title FROM books WHERE asin = '%s' AND region = '%s') "
            "AND regexp_replace(b.title, '[0-9]+', '#', 'g') = regexp_replace((SELECT title FROM books WHERE asin = '%s' "
            "AND region = '%s'), '[0-9]+', '#', 'g')" % (region, UNSOLD, asin, asin, region, asin, region)))
        out.append(case(cid, region, {"title": got[0][0]}, "sibling", [asin], True, True, forbid=[s[0] for s in sibs]))
    for region in REGIONS:
        picks = [("rand", r) for r in sql_rows(sbx, (
            "SELECT asin || chr(31) || title FROM books WHERE region = '%s' AND product_state = '%s' "
            "AND char_length(title) BETWEEN 8 AND 60 AND title !~ '[A-Z]{4,}' ORDER BY md5(asin) LIMIT 3" % (region, UNSOLD)))]
        if region in ("de", "fr", "it", "es", "br"):
            seen = {r[0] for _t, r in picks}
            picks += [("accent", r) for r in sql_rows(sbx, (
                "SELECT asin || chr(31) || title FROM books WHERE region = '%s' AND product_state = '%s' "
                "AND title ~ '[àâäçéèêëîïôöûüñãõßÀÉ]' AND char_length(title) BETWEEN 8 AND 60 ORDER BY md5(asin) LIMIT 2"
                % (region, UNSOLD))) if r[0] not in seen]
        if not picks:
            absent.append(f"random titles {region}")
        for i, (tag, (asin, title)) in enumerate(picks):
            out.append(case(f"{tag}-{region}-{i}", region, {"title": title}, "must", [asin], ab=True))
    # jp has no CJK-titled unsold rows, so the CJK cases come from the other five.
    for region in ("uk", "de", "us", "ca", "au"):
        got = sql_rows(sbx, (
            "SELECT asin || chr(31) || title FROM books WHERE region = '%s' AND product_state = '%s' "
            "AND (subtitle IS NULL OR subtitle = '') AND title ~ '^[ぁ-んァ-ヶー一-龥]{10,14}$' ORDER BY md5(asin) LIMIT 1" % (region, UNSOLD)))
        if not got:
            absent.append(f"cjk {region}")
            continue
        asin, title = got[0]
        m = len(title)
        # Shares of the title 0.9, 0.62 and 0.3 sit clear of the 0.75 and 0.5 bars either way the field is measured.
        for tag, n, kind in (("hi", -(-9 * m // 10), "cjk-in"), ("mid", round(0.62 * m), "cjk-in"),
                             ("lo", max(3, -(-3 * m // 10)), "cjk-out")):
            out.append(case(f"cjk-{region}-{tag}", region, {"title": title[:n]}, kind,
                            [asin], True, True, limit=50, forbid=[asin]))
    short = [r for region in ("uk", "de", "us", "ca", "au") for r in sql_rows(sbx, (
        "SELECT asin || chr(31) || title || chr(31) || region::text FROM books WHERE region = '%s' "
        "AND product_state = '%s' AND (subtitle IS NULL OR subtitle = '') "
        "AND title ~ '^[ぁ-んァ-ヶー一-龥]{5}$' ORDER BY md5(asin) LIMIT 1" % (region, UNSOLD)))]
    if not short:
        absent.append("cjk 5-character title")
    if short:  # the 4-character minimum: 3 of 5 is over half the title and still not enough
        asin, title, region = short[0]
        out.append(case("cjk-short-3", region, {"title": title[:3]}, "cjk-out", [asin], True, True, 50, [asin]))
        out.append(case("cjk-short-4", region, {"title": title[:4]}, "cjk-in", [asin], True, True, 50, [asin]))
    for i, (region, params) in enumerate([
        ("us", {"title": "Atlantis Code"}), ("us", {"title": "Atlantis Gene"}),
        ("us", {"title": "Artemis Fowl 1"}), ("us", {"title": "Artemis Fowl 8"}), ("us", {"title": "Artemis Fowl 17"}),
        ("us", {"title": "Atlantis Complex", "author": "Brandon Sanderson"}),
        ("us", {"title": "Atlantis Complex", "narrator": "Simon Vance"}),
        ("jp", {"title": "Artemis Fowl 7"}), ("es", {"title": "Atlantis Complex"}),
        ("us", {"title": "Atlantis Complex", "publisher": "Macmillan Audio"}),
        ("us", {"title": "Atlantis Complex", "products_sort_by": "-ReleaseDate"}),
        ("us", {"title": "Atlantis Complex", "keywords": "Artemis Fowl"}),
        ("us", {"author": "Eoin Colfr"}), ("us", {"author": "Tolkien"}),
    ]):
        out.append(case(f"none-{i}", region, params, "none", ab=True, forbid=[AF7["us"]]))
    for i, (region, text) in enumerate(FLOOD_CLASS):
        out.append(case(f"flood-{i}", region, {"title": text}, "flood", ab=True))
    for i, text in enumerate(TIMEOUT_CLASS):
        out.append(case(f"timeout-{i}", "us", {"title": text}, "timeout", ab=True))
    for i, (region, params) in enumerate([
        ("us", {"author": "Eoin Colfer"}), ("us", {"narrator": "R. C. Bray"}),
        ("uk", {"author": "Agatha Christie"}), ("uk", {"narrator": "Simon Vance"}),
    ]):
        out.append(case(f"person-{i}", region, params, "person", ab=True))
    out.append(case("person-heavy", "us", {"narrator": "Virtual Voice"}, "heavy", ab=True))
    return out


def planned_requests(cases):
    """The most this file can send: every battery search once on and the ab ones once off, a page of a walk at most twice."""
    return len(cases) + sum(1 for c in cases if c["ab"]) + len(ABS_CASES) + len(ABS_OFF) \
        + len(WALKS_LIST) * WALKS * (10 + 20) + 10 * len(AFTER)


# ------------------------------------------------------------------ phases

@dataclass
class Phase:
    battery: dict = field(default_factory=dict)
    abs: dict = field(default_factory=dict)
    walks: dict = field(default_factory=dict)
    fill_lines: int = 0


def run_walk(meter, region, params, limit, enabled):
    pages, requests, fills, end = [], [], [], 200
    for page in range(10):
        got = meter.search(region, params, limit, page, expect_line=enabled)
        end = got.status
        if got.status != 200:
            break
        pages.append(got.rows)
        requests.append(got.requests)
        fills.append(got.fill)
    return {"pages": pages, "requests": requests, "fills": fills, "end": end}


def run_phase(meter, cases, enabled):
    phase = Phase()
    start = meter.snap[2]
    for c in cases:
        if enabled or c["ab"]:
            phase.battery[c["id"]] = meter.search(c["region"], c["params"], c["limit"], expect_line=enabled)
    for cid, region, params, _ in ABS_CASES:
        if enabled or cid in ABS_OFF:
            phase.abs[cid] = meter.abs(region, params, expect_line=enabled)
    for wid, region, params, limit in WALKS_LIST:
        phase.walks[wid] = [run_walk(meter, region, params, limit, enabled) for _ in range(WALKS)]
    phase.fill_lines = meter.snap[2] - start
    return phase


def classify(on, off, oracle):
    """
    Marks every fill-on row. The Audiobookshelf match carries no `updatedAt`, so
    there a fill is an unsold row the planner chose that Audible's own answer
    to the same search (the fill-off run, where there was one) did not carry.
    The log-count test then holds the marking to the app's own count.
    """
    for got in on.battery.values():
        mark(got.rows)
    for cid, got in on.abs.items():
        chosen = {a for a, _t, _n in oracle[cid].get("placed", [])}
        seen = {r["asin"] for r in off.abs[cid].rows} if cid in off.abs else set()
        for r in got.rows:
            r["_fill"] = unsold(r) and r["asin"] in chosen and r["asin"] not in seen
    for walks in on.walks.values():
        for w in walks:
            for rows in w["pages"]:
                mark(rows)


@pytest.fixture(scope="module")
def evidence():
    data = {"started": datetime.now(timezone.utc).isoformat(), "walks_per_search": WALKS, "budget": FILL_BUDGET}
    yield data
    data["finished"] = datetime.now(timezone.utc).isoformat()
    path = Path(os.environ.get("LIBEX_SANDBOX_SEARCH_FILL_EVIDENCE") or
                Path.home() / "libex-sandbox" / f"search-fill-evidence-{datetime.now():%Y%m%dT%H%M%S}.json")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=1, default=str)


@pytest.fixture(scope="module")
def cases(sbx, evidence):
    absent = []
    built = build_cases(sbx, absent)
    evidence["regions_without_candidates"] = absent
    ids = {c["id"] for c in built}
    assert "af7-us-0" in ids
    named = {c["expect"][0]: c["region"] for c in built if c["kind"] == "af7"}
    stored = {r[0] for r in sql_rows(sbx, "SELECT asin FROM books WHERE product_state = '%s' AND asin IN (%s)" % (
        UNSOLD, ",".join(f"'{a}'" for a in named)))}
    assert AF7["us"] in stored, "Artemis Fowl 7 is not stored as unsold in us"
    for asin, region in named.items():
        if asin not in stored:
            absent.append(f"stored unsold {asin} {region}")
    built = [c for c in built if c["kind"] != "af7" or c["expect"][0] in stored]
    # What the plan requires overall: a CJK case, an accented case, and enough dump titles.
    assert any(c["kind"] == "cjk-in" for c in built), "no CJK case could be built"
    assert any(c["id"].startswith("accent-") for c in built), "no accented case could be built"
    assert len(by_kind(built, "must")) >= 25, "too few dump titles to ask for"
    need = planned_requests(built)
    if need > FILL_BUDGET:
        pytest.exit(f"the fill battery needs up to {need} searches, the budget is {FILL_BUDGET}", returncode=3)
    return built


@pytest.fixture(scope="module")
def oracle(sbx, cases):
    """What the real reader and planner make of every battery query, with no Audible involved."""
    payload = [{"id": c["id"], "region": c["region"], "params": c["params"]} for c in cases]
    payload += [{"id": cid, "region": r, "params": {("title" if k == "query" else k): v for k, v in prm.items()}}
                for cid, r, prm, _ in ABS_CASES]
    payload += [{"id": f"walk:{wid}", "region": r, "params": prm} for wid, r, prm, _ in WALKS_LIST]
    answers = in_container(sbx, ORACLE, payload)
    # A read that timed out is asked again, warm: the plan is what marks a fill.
    for _ in range(3):
        again = [c for c in payload if answers[c["id"]].get("skip") in UNKNOWN]
        if not again:
            break
        answers.update(in_container(sbx, ORACLE, again))
    return answers


@pytest.fixture(scope="module")
def meter(sbx):
    return Meter(sbx)


@pytest.fixture(scope="module")
def off(sbx, meter, cases, evidence):
    phase = run_phase(meter, cases, enabled=False)
    evidence["searches_after_off_phase"] = meter.spent
    return phase


@pytest.fixture(scope="module")
def on(sbx, meter, cases, off, oracle, evidence, tmp_path_factory):
    with sbx.api_env(tmp_path_factory.mktemp("fill"), **{FILL_VAR: "true"}):
        meter.snap = meter._snap()
        probe = meter.search("us", {"title": "Artemis Fowl 7"}, expect_line=True)
        assert probe.fill is not None, "the fill did not turn on"
        phase = run_phase(meter, cases, enabled=True)
    evidence["searches_total"] = meter.spent
    classify(phase, off, oracle)
    return phase


@pytest.fixture(scope="module")
def off_after(sbx, meter, on):
    """One more fill-off walk of the big searches once the fill-on phase is over (the stack is back to off)."""
    phase = Phase()
    meter.snap = meter._snap()
    for wid, region, params, limit in WALKS_LIST:
        if wid in AFTER:
            phase.walks[wid] = [run_walk(meter, region, params, limit, False)]
    return phase


def by_kind(cases, *kinds):
    return [c for c in cases if c["kind"] in kinds]


def fills_of(got):
    return [r for r in got.rows if is_fill(r)]


def fill_lines(on):
    lines = [g.fill for g in list(on.battery.values()) + list(on.abs.values())]
    lines += [f for ws in on.walks.values() for w in ws for f in w["fills"]]
    return [f for f in lines if f]


# ------------------------------------------------------------------ the dump

def test_the_dump_is_the_production_one_and_unsold_rows_marked_buyable_are_counted(sbx, evidence):
    rows = sql_rows(sbx, (
        "SELECT region::text || chr(31) || count(*) || chr(31) || count(*) FILTER (WHERE is_buyable) FROM books "
        "WHERE product_state = '%s' GROUP BY region ORDER BY 1" % UNSOLD))
    per = {region: [int(n), int(buyable)] for region, n, buyable in rows}
    evidence["unsold_and_buyable_by_region"] = per
    evidence["unsold_total"] = sum(v[0] for v in per.values())
    evidence["unsold_with_is_buyable_true"] = sum(v[1] for v in per.values())
    # 204,252 on the 2026-12-22 dump: a near-empty table means the restore did not carry the data.
    assert evidence["unsold_total"] > 100_000
    assert set(per) <= set(REGIONS)


# ------------------------------------------------------------------ switch off

def test_with_the_fill_off_the_fill_never_runs(off, evidence):
    # Audible's own search sends some unsold rows, so a row's state is not the sign of a fill.
    # With the switch off the sign is the fill's own log line, and there is none.
    rows = [r for g in list(off.battery.values()) + list(off.abs.values()) for r in g.rows]
    rows += [r for ws in off.walks.values() for w in ws for page in w["pages"] for r in page]
    evidence["unsold_rows_audible_sent_with_the_fill_off"] = sum(1 for r in rows if unsold(r))
    assert rows
    assert off.fill_lines == 0
    # Audiobookshelf keeps its five, and carries the two fields whatever the switch says.
    for got in off.abs.values():
        assert len(got.rows) <= 5
        assert all("isAvailable" in m and "productState" in m for m in got.rows)
    for walks in off.walks.values():
        assert all(w["end"] in (200, 404) for w in walks)


def test_the_response_shape_is_the_same_on_and_off(on, off):
    shapes = {frozenset(r) for g in off.battery.values() for r in g.rows}
    assert len(shapes) == 1
    assert {frozenset(r) - {"_fill"} for g in on.battery.values() for r in g.rows} == shapes


# ------------------------------------------------------------------ must hit

def test_artemis_fowl_7_and_the_martian_appear_marked_by_product_state(on, off, cases):
    for c in by_kind(cases, "af7"):
        got = on.battery[c["id"]]
        assert got.status == 200, c["id"]
        hit = [r for r in got.rows if r["asin"] in c["expect"]]
        assert [r["productState"] for r in hit] == [UNSOLD], c["id"]
        # Audible's own first page does not carry it: the stored row is what made it appear.
        assert not [r for r in off.battery[c["id"]].rows if r["asin"] in c["expect"]], c["id"]


def test_numbered_siblings_add_their_own_book_and_none_of_their_neighbours(on, cases, evidence):
    timed_out = []
    for c in by_kind(cases, "sibling"):
        got = on.battery[c["id"]]
        if got.fill and got.fill["skipped"] and got.fill["reason"] == "timeout":
            # Hundreds of same-titled candidates leave this read near the 500 ms limit on a loaded host: the designed degrade.
            timed_out.append(c["id"])
            continue
        assert [r["asin"] for r in fills_of(got) if r["asin"] in c["expect"]] == c["expect"], c["id"]
        # Audible may send a numbered sibling itself; the store must not add one.
        assert not [r for r in fills_of(got) if r["asin"] in c["forbid"]], c["id"]
    evidence["sibling_reads_that_timed_out"] = timed_out
    assert len(timed_out) < len(by_kind(cases, "sibling"))


def test_titles_taken_from_the_dump_each_come_back_in_every_region(on, cases, oracle, evidence):
    wanted = by_kind(cases, "must")
    missing = [c["id"] for c in wanted if not [r for r in on.battery[c["id"]].rows if r["asin"] in c["expect"]]]
    by_store = [c["id"] for c in wanted if [r for r in fills_of(on.battery[c["id"]]) if r["asin"] in c["expect"]]]
    evidence["dump_titles"] = {"asked": len(wanted), "missing": missing, "served_by_the_store": len(by_store),
                               "why": {m: oracle[m].get("skip") for m in missing}}
    assert wanted and missing == []
    assert by_store


def test_the_series_walk_serves_each_unsold_series_book_once(sbx, on, evidence):
    series = {a[0] for a in sql_rows(sbx, (
        "SELECT b.asin FROM books b JOIN book_series bs ON bs.book_asin = b.asin AND bs.book_region = b.region "
        "JOIN series s ON s.asin = bs.series_asin AND s.region = bs.series_region WHERE b.region = 'us' "
        "AND b.product_state = '%s' AND s.title = 'Artemis Fowl'" % UNSOLD))}
    served = [r["asin"] for rows in on.walks["af-series"][0]["pages"] for r in rows if is_fill(r)]
    evidence["series_walk"] = {"unsold_in_series": len(series), "served": len(served),
                               "series_books_served": len(series & set(served))}
    assert series
    assert len(series & set(served)) >= min(len(series), 33)
    assert len(served) == len(set(served))
    # Rule 12: a book of another region is not served as one of this series.
    assert AF7["ca"] not in served


# ------------------------------------------------------------------ must not fill

def test_queries_that_name_nothing_stored_add_nothing(on, cases, oracle):
    for c in by_kind(cases, "none"):
        got = on.battery[c["id"]]
        assert got.status in (200, 404), c["id"]
        tiers = {a: t for a, t, _ in oracle[c["id"]].get("placed", [])}
        for pos, r in enumerate(got.rows):
            if not is_fill(r):
                continue
            # A wrong number, name or region names no book. The only thing allowed is a T3, a title that
            # merely holds the words, and only after every row Audible sent (it never outranks Audible's).
            assert r["asin"] not in c["forbid"], c["id"]
            assert tiers.get(r["asin"]) == "T3", c["id"]
            assert got.audible < c["limit"] and pos >= got.audible, c["id"]


def test_broad_words_put_no_weak_match_in_the_first_ten(on, cases, oracle):
    for c in by_kind(cases, "flood"):
        got = on.battery[c["id"]]
        tiers = {a: t for a, t, _ in oracle[c["id"]].get("placed", [])}
        for pos, r in enumerate(got.rows):
            if is_fill(r):
                # A T3 only follows Audible's rows when they ran out before the page did.
                assert tiers.get(r["asin"]) in ("T1", "T2") or (got.audible < c["limit"] and tiers[r["asin"]] == "T3"), (c["id"], pos)
    # Audible keeps slot 0 whenever it sent anything.
    for c in cases:
        got = on.battery.get(c["id"])
        if got and got.rows and got.audible > 0:
            assert not is_fill(got.rows[0]), c["id"]


def test_timeout_class_words_fall_back_to_audibles_page(on, off, cases, evidence):
    seen = {}
    for c in by_kind(cases, "timeout"):
        got = on.battery[c["id"]]
        seen[c["id"]] = got.fill.get("reason")
        assert fills_of(got) == [], c["id"]
        assert got.fill["skipped"] and got.fill["reason"] in ("timeout", "broad"), c["id"]
        assert got.status == off.battery[c["id"]].status, c["id"]
    evidence["timeout_class_reasons"] = seen


def test_a_person_search_serves_only_that_persons_books(on, cases, evidence):
    filled, degraded = [], {}
    for c in by_kind(cases, "person"):
        got = on.battery[c["id"]]
        key = "authors" if "author" in c["params"] else "narrators"
        name = fold(c["params"].get("author") or c["params"].get("narrator"))
        fills = fills_of(got)
        for r in fills:
            assert name in {fold(x["name"]) for x in r[key]}, c["id"]
        if fills:
            filled.append(c["id"])
        else:
            # A read over the 300 ms limit degrades to Audible's page, as designed; anything else is a miss.
            assert got.fill["skipped"] and got.fill["reason"] in ("timeout", "broad"), c["id"]
            degraded[c["id"]] = got.fill["reason"]
    evidence["person_searches"] = {"filled": filled, "degraded": degraded}
    assert filled


def test_fills_sit_where_the_planner_puts_them(on, cases, oracle):
    checked = 0
    for c in cases:
        got = on.battery.get(c["id"])
        if got is None or got.fill is None or got.fill["skipped"] or c["limit"] != 10 or "placed" not in oracle[c["id"]]:
            continue
        assert placement_problems(got.rows, oracle[c["id"]]["placed"], 10, got.audible) == [], c["id"]
        checked += 1
    assert checked > 10


def test_the_rows_marked_as_fills_are_the_count_the_app_logged(on):
    pages = [(g.rows, g.fill) for g in list(on.battery.values()) + list(on.abs.values())]
    pages += [(rows, f) for ws in on.walks.values() for w in ws for rows, f in zip(w["pages"], w["fills"])]
    checked = 0
    for rows, line in pages:
        if line and not line["skipped"]:
            assert sum(1 for r in rows if is_fill(r)) == line["on_page"], line
            # Only an unsold book is ever stored into a page.
            assert all(unsold(r) for r in rows if is_fill(r)), line
            checked += 1
        elif line:
            # A search the fill skipped carries none, whatever Audible's own rows say.
            assert not [r for r in rows if is_fill(r)], line
    assert checked > 100


def test_cjk_constants_hold_on_real_titles(on, cases, evidence):
    table = {}
    for c in by_kind(cases, "cjk-in", "cjk-out"):
        got = on.battery[c["id"]]
        shown = [r for r in fills_of(got) if r["asin"] in c["expect"]]
        table[c["id"]] = {"query_chars": len(c["params"]["title"]), "shown": bool(shown),
                          "position": next((i for i, r in enumerate(got.rows) if r["asin"] in c["expect"]), None)}
        assert bool(shown) == (c["kind"] == "cjk-in"), c["id"]
    evidence["cjk"] = table
    assert any(k.endswith("-hi") for k in table) and any(k.endswith("-lo") for k in table)


# ------------------------------------------------------------------ audiobookshelf

def test_the_audiobookshelf_search_holds_nine_at_most_and_says_which_are_stored(on):
    for cid, _region, _params, target in ABS_CASES:
        got = on.abs[cid]
        assert got.status in (200, 404), cid
        assert len(got.rows) <= 9, cid
        assert all("isAvailable" in m and "productState" in m for m in got.rows), cid
        stored = fills_of(got)
        if target:
            assert any(is_fill(m) and m["asin"] == target for m in got.rows), cid
        if cid == "abs-wrong":
            assert stored == []
        # Audible keeps slot 0 whenever it sent anything; Audiobookshelf's quick match takes it verbatim.
        if got.rows and got.audible > 0:
            assert not is_fill(got.rows[0]), cid
    assert any(len(g.rows) > 5 for g in on.abs.values())


# ------------------------------------------------------------------ walks

def test_audibles_rows_are_the_same_with_the_fill_on(on, off, off_after, evidence):
    report = {}
    for wid, _r, _p, limit in WALKS_LIST:
        for i, walk in enumerate(on.walks[wid]):
            # A page with no fill line, or a skipped one, was served as Audible's plain page.
            skipped = sum(1 for f in walk["fills"] if f is None or f["skipped"])
            # The fill-off walks from both sides of the fill-on phase: how far Audible moved between them is the baseline.
            offs = [w["pages"] for w in off.walks[wid] + off_after.walks.get(wid, [])]
            report[f"{wid}#{i}"] = ab_report(walk["pages"], walk["requests"], offs, limit, skipped)
    evidence["ab_walks"] = report
    assert [k for k, v in report.items() if not v["ok"]] == []


def test_the_first_page_matches_audibles_own_within_its_noise(on, off, cases, evidence):
    noise = max((r["baseline"] for r in evidence["ab_walks"].values()), default=0)
    worst = {}
    for c in cases:
        if c["id"] in off.battery and off.battery[c["id"]].status == 200 and on.battery[c["id"]].status == 200:
            a = audible_asins([on.battery[c["id"]].rows])
            worst[c["id"]] = mismatch(a, audible_asins([off.battery[c["id"]].rows])[:len(a)])
    evidence["page_zero_mismatch"] = worst
    assert [k for k, v in worst.items() if v > max(2, noise)] == []


def test_requests_per_page_edges_and_the_end_of_a_small_set(on, off, evidence):
    per_page = Counter()
    for wid, _r, _p, _limit in WALKS_LIST:
        for w in on.walks[wid]:
            assert w["end"] in (200, 404), wid
            assert w["requests"][:1] in ([], [1]), wid  # page 0 asks Audible once
            per_page.update(w["requests"])
    evidence["audible_requests_per_page"] = dict(per_page)
    assert set(per_page) <= {1, 2}
    # Harry Potter at 50, page 9, is offset 450 + 50: Audible's last real page, served as real rows.
    for w in on.walks["harry-potter-50"] + off.walks["harry-potter-50"]:
        assert len(w["pages"]) == 10 and w["pages"][9], "page 9 at limit 50"
    # A small set ends: with the fill off the walk 404s, with it on the rows past the end are stored ones only.
    for w in off.walks["mistborn-10"]:
        assert w["end"] == 404 and len(w["pages"]) < 10
    ends = len(off.walks["mistborn-10"][0]["pages"])
    for w in on.walks["mistborn-10"]:
        assert all(is_fill(r) for rows in w["pages"][ends + 1:] for r in rows)


def test_fills_never_repeat_in_a_walk_and_stale_and_straddle_shares_are_recorded(on, evidence):
    straddled = pages = stale = fills = dupes = rows_seen = 0
    for wid, _r, _p, _l in WALKS_LIST:
        for w in on.walks[wid]:
            stored = [r["asin"] for rows in w["pages"] for r in rows if is_fill(r)]
            live = audible_asins(w["pages"])
            assert len(stored) == len(set(stored)), wid
            stale += len(set(stored) & set(live))
            fills += len(stored)
            straddled += sum(1 for n in w["requests"][1:] if n == 2)
            pages += max(0, len(w["requests"]) - 1)
            dupes += len(live) - len(set(live))
            rows_seen += len(live)
    evidence["walk_shares"] = {
        "straddled_pages": straddled, "pages_after_the_first": pages,
        "stale_fills_also_live": stale, "fills": fills,
        "audible_repeats": dupes, "audible_rows": rows_seen,
    }
    assert fills > 0


def test_a_prolific_author_is_served_in_full_up_to_the_capacity(sbx, on, evidence):
    stored = {a[0] for a in sql_rows(sbx, (
        "SELECT DISTINCT b.asin FROM books b JOIN author_book ab ON ab.book_asin = b.asin AND ab.book_region = b.region "
        "JOIN authors a ON a.id = ab.author_id WHERE b.region = 'us' AND b.product_state = '%s' "
        "AND a.name = 'Eoin Colfer'" % UNSOLD))}
    served = [r["asin"] for rows in on.walks["colfer-10"][0]["pages"] for r in rows if is_fill(r)]
    evidence["colfer_walk"] = {"unsold": len(stored), "served": len(served)}
    assert stored and len(set(served) & stored) >= min(len(stored), 33)
    assert len(served) == len(set(served))


# ------------------------------------------------------------------ logs

def test_fill_log_lines_hold_counts_and_reasons_only(sbx, on, cases, evidence):
    lines = [line for line in sbx.app_logs().splitlines() if "Search stored fill" in line]
    assert len(lines) >= 100
    texts = {c["params"].get("title") or c["params"].get("author") or c["params"].get("narrator") for c in cases}
    texts |= {t for _i, _r, prm, _a in ABS_CASES for t in prm.values()}
    for line in lines:
        assert not ASIN.search(line)
        assert not [t for t in texts if t and len(t) >= 6 and t.casefold() in line.casefold()]
        assert "error:" not in line
    evidence["fill_log_lines_checked"] = len(lines)


def test_skip_reasons_and_fill_latency_are_recorded_and_no_fill_failed(on, evidence):
    lines = fill_lines(on)
    reasons = Counter(f["reason"] for f in lines if f["skipped"])
    evidence["skip_reasons"] = dict(reasons)
    evidence["filled_pages"] = sum(1 for f in lines if not f["skipped"])
    took = {"page_0": [f["fill_took"] for f in lines if not f["skipped"] and f["page"] == 0],
            "later": [f["fill_took"] for f in lines if not f["skipped"] and f["page"] > 0]}
    evidence["fill_took_ms"] = {k: {"n": len(v), "p50": p(v, 0.5), "p95": p(v, 0.95), "p99": p(v, 0.99)}
                                for k, v in took.items()}
    assert evidence["filled_pages"] > 0
    # A fill that errored, asked for a third request or planned a page Audible cannot serve is a defect, not a degrade.
    assert not set(reasons) & {"error", "requests", "plan", "busy"}


# ------------------------------------------------------------------ benches

BENCH_CLASSES = [
    {"id": "selective", "region": "us", "params": {"title": "Atlantis Complex"}, "expect": AF7["us"]},
    {"id": "series-position", "region": "us", "params": {"title": "Artemis Fowl 7"}, "expect": AF7["us"]},
    {"id": "series", "region": "us", "params": {"title": "Discworld"}},
    {"id": "wrong", "region": "us", "params": {"title": "Atlantis Code"}, "absent": AF7["us"]},
    {"id": "broad", "region": "us", "params": {"title": "Harry Potter"}},
    {"id": "very-broad", "region": "us", "params": {"title": "love"}},
    {"id": "person", "region": "us", "params": {"author": "Eoin Colfer"}},
    {"id": "cjk", "region": "us", "params": {"title": "ハリー・ポッター"}},
]


def test_candidate_reads_stay_correct_from_one_to_sixty_at_once(sbx, evidence):
    used = "SELECT COALESCE(sum(idx_scan), 0) FROM pg_stat_user_indexes WHERE indexrelname = 'ix_books_unsold_fold_title_gin'"
    before = int(sbx.psql(used))
    result = in_container(sbx, BENCH, {"classes": BENCH_CLASSES, "levels": [1, 6, 24, 60], "reads": 60})
    evidence["db_bench"] = result
    # The index the reads are built for is the one they use.
    assert int(sbx.psql(used)) > before
    # No class answers wrongly at any level; a read that fails or times out is counted, not a wrong answer.
    for cls, levels in result["classes"].items():
        for n, row in levels.items():
            assert row["wrong"] == 0, (cls, n)
    for cls in ("selective", "wrong"):
        one = result["classes"][cls]["1"]
        # A read over its 300 ms limit is the designed degrade, and on a loaded host one in sixty happens.
        assert set(one["outcomes"]) <= {"ok", "timeout"}, cls
        assert one["outcomes"]["ok"] >= 0.95 * one["n"], cls
    # Postgres is set to 200 connections.
    assert result["peak_connections"] < 200


def test_a_flood_of_timeout_class_searches_does_not_slow_stored_reads(sbx, evidence):
    asin = sbx.live_asin("us")
    queries = [{"region": "us", "params": {"title": t}} for t in TIMEOUT_CLASS] + [
        {"region": "us", "params": {"narrator": "Virtual Voice"}},
        {"region": "us", "params": {"title": "Atlantis"}}, {"region": "us", "params": {"title": "Smith"}}]

    def measure(seconds):
        times = []
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            for path, params in ((f"/db/book/{asin}", {"region": "us"}), ("/db/delisted", {"region": "us", "limit": 10})):
                began = time.monotonic()
                assert sbx.http.get(path, params=params).status_code == 200
                times.append((time.monotonic() - began) * 1000)
        return times

    def flood(mode):
        # Six processes of their own, as six workers would be, each over its own pool; Audible is stubbed in them.
        payload = {"queries": queries, "seconds": 35, "concurrency": 8, "audible_ms": 150}
        env = [f"SEARCH_STORED_FILL_ENABLED={mode}"]
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            jobs = [pool.submit(in_container, sbx, FLOOD, payload, env) for _ in range(6)]
            time.sleep(8)
            times = measure(20)
            results = [j.result() for j in jobs]
        return times, results

    idle = measure(10)
    off_times, off_results = flood("false")
    on_times, on_results = flood("true")
    summary = {name: {"n": len(t), "p50": p(t, 0.5), "p95": p(t, 0.95)}
               for name, t in (("idle", idle), ("flood_off", off_times), ("flood_on", on_times))}
    summary["flood_on_outcomes"] = [r["outcomes"] for r in on_results]
    summary["flood_on_skip_reasons"] = [r["reasons"] for r in on_results]
    summary["flood_off_outcomes"] = [r["outcomes"] for r in off_results]
    evidence["flood_bench"] = summary
    assert min(summary[k]["n"] for k in ("idle", "flood_off", "flood_on")) >= 50
    # The plan names no number for "material"; this is twice the off flood's p95 and 100 ms more.
    on95, off95 = summary["flood_on"]["p95"], summary["flood_off"]["p95"]
    assert not (on95 > 2 * off95 and on95 - off95 > 100), (on95, off95)
    # The flood reached the fill when it was on and never when it was off.
    assert sum(r["outcomes"].get("filled", 0) + sum(r["reasons"].values()) for r in on_results) > 0
    assert sum(r["outcomes"].get("filled", 0) + sum(r["reasons"].values()) for r in off_results) == 0
