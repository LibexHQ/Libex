"""
The merge rules that keep Libex from ever accepting less than it holds, as SQL
expression builders that run on Postgres and SQLite.

Each builder takes the incoming value and the stored column and returns the
expression that settles which one the row ends up with. They are the field
level mechanism behind the rule that when Audible returns less than is stored,
the stored value stays: never a whole-response accept or reject.

On Postgres each builder compiles to exactly the SQL the hosted writer emits;
that is the contract, and the tests hold it to the character. On SQLite the
pieces Postgres has and SQLite lacks are swapped for their equivalents (see
`libex_core.storage.dialect`), and the result is the same row.
"""

# Third party
from sqlalchemy import JSON, Text, and_, bindparam, case, cast, column, exists, func, select
from sqlalchemy.dialects.postgresql import JSONB, aggregate_order_by
from sqlalchemy.sql import ColumnElement
from sqlalchemy.types import Boolean

# Local
from libex_core.storage.dialect import JSON_CONTAINS, JSON_MERGE, JSON_NAMES_UNION, JSON_OBJECT_OVERLAY, DialectVariant
from libex_core.storage.types import JSONDocument, UTCDateTime

# Every character Unicode gives the White_Space property, for the trim's
# second argument. A trim with no second argument takes U+0020 and nothing
# else -- not a tab, not a newline, not the U+00A0 a copied web page leaves
# behind, not the U+3000 ideographic space that is ordinary in the Japanese
# catalogue -- so a value made of any of those would pass for a real answer.
# Naming the set is what makes "blank" mean blank, and it is the same set on
# both backends.
#
# Written as escapes rather than as the characters themselves: most are
# invisible and several are indistinguishable from a plain space, so a literal
# set could be corrupted by an ordinary edit with nothing to show it.
#
# The set is exactly White_Space and stops there. Zero-width format characters
# -- U+200B, U+FEFF and their neighbours -- are not whitespace in Unicode and
# are not trimmed, so a value made only of those still reads as an answer.
BLANK_CHARS = (
    "\u0009\u000a\u000b\u000c\u000d"  # tab, line feed, vertical tab, form feed, carriage return
    "\u0020"  # space
    "\u0085"  # next line
    "\u00a0"  # no-break space
    "\u1680"  # ogham space mark
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"  # en quad .. hair space
    "\u2028\u2029"  # line separator, paragraph separator
    "\u202f"  # narrow no-break space
    "\u205f"  # medium mathematical space
    "\u3000"  # ideographic space
)

# The bind type for a JSON column that must be able to say "no value". A
# Python None serialises to the JSON value null by default, which is a value
# and not SQL NULL, so a coalesce would take it in preference to the stored
# one and empty the column. none_as_null makes None bind as SQL NULL.
_JSON_BIND = JSONB(none_as_null=True).with_variant(JSON(none_as_null=True), "sqlite")


def json_bind(name: str) -> ColumnElement:
    """A named bind for a JSON column, SQL NULL when the value is None.

    Postgres casts the bind to jsonb, as the hosted writer does. SQLite gets
    the bare bind: its CAST(? AS JSON) does not parse the text, it reads the
    leading digits and returns the number 0, which would overwrite the column.
    """
    parameter = bindparam(name, type_=_JSON_BIND)
    return DialectVariant(cast(parameter, JSONB), bindparam(name, type_=_JSON_BIND))


def coalesce(new_value, existing_col):
    """Returns new_value if not null, otherwise keeps the existing column value."""
    return func.coalesce(new_value, existing_col)


def _trimmed(value) -> ColumnElement:
    # btrim is Postgres's spelling; SQLite's trim takes the same set argument
    # and reads it as characters, not bytes.
    return DialectVariant(func.btrim(value, BLANK_CHARS), func.trim(value, BLANK_CHARS))


def answered(new_value, existing_col):
    """
    Keeps the incoming value only where Audible actually answered, so a blank
    response cannot blank a stored one.

    coalesce is the right merge wherever "no answer" reaches SQL as NULL. It is
    the wrong merge for text columns, because a blank from Audible is not
    always a null: a response group that carries a field with nothing to put in
    it sends an empty string, and coalesce('', stored) is '' -- SQL sees a value
    and takes it, so a stored publisher is replaced by nothing. That is the
    shrinkage rule failing inside the merge written to enforce it.

    Emptiness is measured after trimming every character BLANK_CHARS names, so
    an all-whitespace value counts as no answer. Only the measurement is
    trimmed; what is written is the value received, verbatim, because cleaning
    what Audible sends belongs to the fetch layer and this function chooses
    between two values and alters neither.

    NULL keeps behaving as it always did: the trim of NULL is NULL, NULL != ''
    is NULL rather than true, and the CASE falls to its ELSE, the stored value.

    Not a rule for every column. It fits only where a blank cannot be an
    assertion; where Audible could mean "none" by sending nothing, swallowing
    the blank would pin a stale value in place forever.
    """
    return case(
        (_trimmed(new_value) != "", new_value),
        else_=existing_col,
    )


def longer_wins(new_value, existing_col):
    """
    Keeps whichever value carries more text, so a later, richer Audible
    response replaces a thinner stored one and never the reverse.

    Both lengths are floored to a sentinel rather than compared directly,
    because length(NULL) is NULL and a comparison against NULL is NULL, not
    false. A bare length(new) > length(existing) falls to the ELSE branch
    whenever the stored value is NULL and pins that NULL permanently: no
    incoming description, however long, could fill a column first written empty.

    An incoming value that is empty or entirely whitespace (BLANK_CHARS)
    measures as absent, so it cannot displace a stored NULL. Only the
    measurement is trimmed; the value written is the value received. The
    incoming side is trimmed and the stored side is not, and on a tie the
    stored value stays.
    """
    absent = -1
    new_length = func.coalesce(func.length(func.nullif(_trimmed(new_value), "")), absent)
    existing_length = func.coalesce(func.length(existing_col), absent)
    return case(
        (new_length > existing_length, new_value),
        else_=existing_col,
    )


def chapter_count(payload):
    """
    Counts the chapters carried by a TrackContentDto payload, without ever
    raising on one that carries none.

    The payload may be anything Audible answered, or anything an earlier
    version of the normalizer stored: an object with no chapters key, a json
    null, a string. Postgres's jsonb_array_length raises on anything that is
    not an array, so the inner CASE replaces the value rather than testing it:
    both of its arms are arrays, and the error is structurally unreachable. An
    AND of the type test and the length would survive in the positions used
    today and fail in a WHERE, where the planner reorders quals.

    SQLite's json_array_length does not raise on a non-array, but the same
    CASE shape is kept so the two backends read as one rule.
    """
    chapters = payload["chapters"]
    on_postgres = func.jsonb_array_length(
        case(
            (func.jsonb_typeof(chapters) == "array", chapters),
            else_=func.jsonb_build_array(),
        )
    )
    on_sqlite = case(
        (func.json_type(payload, "$.chapters") == "array", func.json_array_length(payload, "$.chapters")),
        else_=0,
    )
    return DialectVariant(on_postgres, on_sqlite)


def chaptered_wins(new_value, existing_col):
    """
    Keeps whichever chapter payload actually lists chapters, so a response
    that carries none cannot erase one that is already stored.

    The floor is emptiness and nothing finer, deliberately. An empty list
    asserts nothing, so preferring the stored payload loses no answer Audible
    gave. Two non-empty lists are two real answers, and the shorter one is not
    necessarily the poorer -- a reissue can re-cut a title into fewer, longer
    chapters, and a count floor would pin the first list ever seen. Merging the
    two is meaningless: chapters are an ordered whole.

    The payload is replaced whole, so everything riding in it is replaced by a
    later chaptered response, not merged with the stored one. When neither
    payload lists chapters the incoming one is taken.
    """
    return case(
        (chapter_count(new_value) > 0, new_value),
        (chapter_count(existing_col) > 0, existing_col),
        else_=new_value,
    )


def extras_union(new_value, existing_col):
    """
    Merges two extras blobs key by key, so a thin response adds to a rich
    stored blob and can never replace it.

    The blob is not all-or-nothing from Audible's side: the same ASIN returns
    49 top-level keys while it is purchasable and 32 once it is not. Taking the
    incoming blob whole would be the shrinkage rule failing inside the merge;
    comparing text length would let one long review outweigh ten dropped keys.
    Different response groups populate different top-level keys, so combining
    them is the only merge that keeps what each response contributed.

    Both NULL arms are load-bearing. NULL in a stored column means no response
    has written the row yet, and coalesce(stored, '{}') || coalesce(new, '{}')
    would erase that. A NULL incoming blob means the extras were dropped whole
    at normalization, so it must leave the stored value exactly as it was.

    The containment arm does two jobs. It is a write guard: returning the
    stored datum unchanged rewrites nothing out of line on Postgres, 368 bytes
    of WAL a row against 9,463. And it protects data: || is shallow, so an
    incoming object with fewer sub-keys would replace a richer stored
    sub-object whole; when the stored blob already contains the incoming one,
    in every nested key and array element, it is kept as it is. SQLite has
    neither operator, so the two are registered functions with jsonb's
    semantics (see `libex_core.storage.dialect`), not an approximation.

    Two known limits, recorded rather than left for a reader to discover.

    The first is a real hole, not an accepted invariant. || is shallow: if a
    key's value is an object and the incoming one has fewer sub-keys, the whole
    sub-object is replaced and the shrinkage rule is defeated one level down.
    The containment arm only spares a stored blob that already contains the
    incoming one in every nested key and element; an incoming blob that adds
    one new key while thinning a sub-object is not contained, falls through to
    ||, and loses the sub-object's other keys. Postgres has no deep jsonb merge
    built in and writing one is complexity this has not earned, so the hole
    stays open and stays written down; the SQLite spelling reproduces it
    exactly (see `libex_core.storage.dialect.sqlite_json_merge`), because the
    two backends must give the same row.

    The second is that the result is a union over time, not a snapshot: a key
    Audible genuinely stops sending is never removed from the blob. That is the
    same posture as the additive pivot inserts, and a consumer reading the blob
    as "what Audible said last" will be wrong about it.

    Why none of the other merges here would do: `answered` measures emptiness
    with a trim, and trim of a jsonb value does not resolve on Postgres (no
    implicit cast from jsonb to text); `coalesce` and `longer_wins` take one
    side whole, and byte length is no measure of information here (one long
    review outweighs ten dropped keys, and the keys are the data); and
    `chaptered_wins` refuses to combine because chapters are an ordered whole,
    where these keys are independently sourced by different response groups.

    extras_withheld is merged by this same function and the argument transfers
    whole: it is a record whose top-level keys are independently sourced too,
    describing this same blob, and merging the two columns differently would
    give them different spans of time while presenting them to a caller as one
    picture. Its merge site (`libex_core.storage.write.statements`) says what
    that leaves the column meaning.
    """
    contains = DialectVariant(
        existing_col.contains(new_value),
        getattr(func, JSON_CONTAINS)(existing_col, new_value, type_=Boolean),
    )
    merged = DialectVariant(
        existing_col.op("||", return_type=JSONB)(new_value),
        getattr(func, JSON_MERGE)(existing_col, new_value, type_=JSONDocument),
    )
    return case(
        (new_value.is_(None), existing_col),
        (existing_col.is_(None), new_value),
        (contains, existing_col),
        else_=merged,
    )


def _json_length(value):
    """Array length of a jsonb value, 0 for NULL or anything not an array."""
    return func.jsonb_array_length(
        case((func.jsonb_typeof(value) == "array", value), else_=func.jsonb_build_array())
    )


def names_union(new_value, existing_col):
    """
    Merges two lists of named elements (authors, narrators, genres) so a later
    answer can reorder and add but never drop a name that is stored.

    An incoming NULL, or an empty list over a stored one, leaves the stored
    value alone. Otherwise the result is the incoming list followed by every
    stored element whose name the incoming list does not carry. When the
    incoming list carries every stored name nothing is appended, so it simply
    wins, order and additions included. A stored NULL, empty or non-array value
    yields the incoming list, so an empty answer over NULL is recorded as empty:
    the profile was fetched and Audible listed none.

    Names are compared exactly as stored (the `name` key); an element with no
    name is matched on the whole element. When an incoming element and a stored
    one share a name, the result is the stored element overlaid with the
    incoming element's non-null keys, so an incoming null never erases a stored
    sub-field (an asin, say) and a new non-null value replaces it. "Non-null
    keys" means top-level keys: the element shapes are flat today, and a nested
    object would be replaced whole, not merged. If the stored list holds two
    elements of one name, the first is the one overlaid.

    The trade-off, accepted: a contributor Audible genuinely removes stays
    pinned, because Libex cannot tell a removal from a thinner answer and less
    data is never accepted. A length-only comparison was rejected: it would let
    one swapped name pass for a superset.
    """
    def key(element):
        return func.coalesce(element.op("->>")("name"), cast(element, Text))

    # render_derived names the ordinality column: without it Postgres has
    # none to order by.
    stored = (
        func.jsonb_array_elements(existing_col)
        .table_valued(column("value", JSONB), with_ordinality="ord")
        .render_derived()
    )
    incoming = func.jsonb_array_elements(new_value).table_valued(column("value", JSONB))
    ordered = (
        func.jsonb_array_elements(new_value)
        .table_valued(column("value", JSONB), with_ordinality="ord")
        .render_derived()
    )
    twin = (
        func.jsonb_array_elements(existing_col)
        .table_valued(column("value", JSONB), with_ordinality="ord")
        .render_derived()
    )
    # The first stored element of that name, as the SQLite twin picks.
    match = (
        select(twin.c.value)
        .where(key(twin.c.value) == key(ordered.c.value))
        .order_by(twin.c.ord)
        .limit(1)
        .scalar_subquery()
    )
    both_objects = and_(func.jsonb_typeof(ordered.c.value) == "object", func.jsonb_typeof(match) == "object")
    overlaid = (
        select(
            func.jsonb_agg(
                aggregate_order_by(
                    case(
                        (both_objects, match.op("||", return_type=JSONB)(func.jsonb_strip_nulls(ordered.c.value))),
                        else_=ordered.c.value,
                    ),
                    ordered.c.ord,
                )
            )
        )
        .scalar_subquery()
    )
    missing = (
        select(func.jsonb_agg(aggregate_order_by(stored.c.value, stored.c.ord)))
        .where(~exists().where(key(incoming.c.value) == key(stored.c.value)))
        .scalar_subquery()
    )
    on_postgres = case(
        (func.coalesce(func.jsonb_typeof(new_value), "") != "array", existing_col),
        (_json_length(existing_col) == 0, new_value),
        (_json_length(new_value) == 0, existing_col),
        else_=overlaid.op("||", return_type=JSONB)(func.coalesce(missing, func.jsonb_build_array())),
    )
    on_sqlite = getattr(func, JSON_NAMES_UNION)(existing_col, new_value, type_=JSONDocument)
    return DialectVariant(on_postgres, on_sqlite)


def object_overlay(new_value, existing_col):
    """
    Merges a flat JSON object (goodreads_ratings) so a thinner answer can
    update a stored one but never thin it: the result is the stored object
    overlaid with the incoming object's non-null top-level keys.

    An incoming NULL, a non-object, `{}` or an object whose keys are all null
    leaves the stored value as it is. A stored NULL or non-object takes the
    incoming object stripped of its nulls, so a NULL column never becomes `{}`.
    A partial object updates the keys it carries and keeps the rest. Nested
    objects are replaced whole, not merged; the shape is flat today.

    coalesce would not do: it takes any non-NULL incoming whole, so `{}` or a
    partial object replaces a full stored one, which is accepting less.
    """
    stripped = func.jsonb_strip_nulls(new_value)
    on_postgres = case(
        (func.coalesce(func.jsonb_typeof(new_value), "") != "object", existing_col),
        (stripped == func.jsonb_build_object(), existing_col),
        (func.coalesce(func.jsonb_typeof(existing_col), "") != "object", stripped),
        else_=existing_col.op("||", return_type=JSONB)(stripped),
    )
    on_sqlite = getattr(func, JSON_OBJECT_OVERLAY)(existing_col, new_value, type_=JSONDocument)
    return DialectVariant(on_postgres, on_sqlite)


def stamp_bind(name: str = "confirmed_at") -> ColumnElement:
    """
    The named bind a confirmation stamp travels in: a UTC timestamp, SQL NULL
    when the write confirms nothing. It carries a default of None, so a caller
    that binds its own rows and has never heard of the stamp writes none.

    The value is given when the statement is executed, never held in the
    bind: the expression it feeds compiles two spellings (see latest), and a
    value held in a bind that appears in both is lost to the statement cache.
    """
    return bindparam(name, None, type_=UTCDateTime())


def latest(new_value, existing_col):
    """
    Keeps the later of a stored timestamp and an incoming one, and leaves the
    stored one alone when nothing is incoming: a confirmation stamp never moves
    backwards, and a write that confirms nothing never touches it.

    Postgres spells it GREATEST, which skips NULLs, so either side being NULL
    yields the other and both NULL yields NULL. SQLite's two-argument max()
    returns NULL if either argument is NULL, so it is spelled
    max(coalesce(stored, incoming), incoming) under a guard for the incoming
    value being NULL; without the guard a write that confirms nothing would
    erase the stamp it meant to leave.

    Never a column default: NULL means the row has not been confirmed, and a
    default would make every row read as confirmed the moment it was written.
    """
    on_postgres = func.greatest(existing_col, new_value)
    on_sqlite = case(
        (new_value.is_(None), existing_col),
        else_=func.max(func.coalesce(existing_col, new_value), new_value),
    )
    return DialectVariant(on_postgres, on_sqlite)
