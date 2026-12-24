"""
The trigram port and the fold against what Postgres answered.

The fixture is every pair measured for the fill against pg_trgm 1.6 with
unaccent 1.1: 174 queries and 2,041 texts, 34,800 pairs, with the server's
word_similarity, similarity and word_similarity the other way round, and the
folded form of each text. The port has to give the same number for every pair,
not a close one: the fill compares scores to fixed bars. The rest of the file
pins what the fixture cannot, and that a wrong answer is a wrong answer.
"""

# Standard library
import gzip
import json
from pathlib import Path

# Third party
import pytest

# Local
from libex_core.storage.read import _trigram as trigram
from libex_core.storage.read._unaccent import fold, unaccent

FIXTURE = Path(__file__).parents[2] / "fixtures" / "pg_trgm_parity.json.gz"


@pytest.fixture(scope="module")
def baseline():
    with gzip.open(FIXTURE, "rt", encoding="utf-8") as handle:
        return json.load(handle)


def test_the_fixture_is_the_whole_baseline(baseline):
    assert baseline["meta"]["pg_trgm"] == "1.6" and baseline["meta"]["unaccent"] == "1.1"
    assert (len(baseline["queries"]), len(baseline["texts"]), len(baseline["pairs"])) == (174, 2041, 34800)


def test_every_folded_text_is_the_servers_own(baseline):
    for raw, expected in baseline["queries"] + baseline["texts"]:
        assert fold(raw) == expected, raw


def test_every_pair_scores_exactly_as_the_server_scored_it(baseline):
    queries, texts = baseline["queries"], baseline["texts"]
    worst = 0.0
    for q, t, word, plain, reverse in baseline["pairs"]:
        a, b = queries[q][1], texts[t][1]
        worst = max(
            worst,
            abs(trigram.word_similarity(a, b) - word),
            abs(trigram.similarity(a, b) - plain),
            abs(trigram.word_similarity(b, a) - reverse),
        )
    assert worst == 0.0


def test_the_baseline_has_both_sides_of_the_match_bar(baseline):
    scores = [p[2] for p in baseline["pairs"]]
    assert sum(s >= 0.6 for s in scores) > 400 and sum(s < 0.6 for s in scores) > 30000


# ============================================================
# WHAT THE FIXTURE CANNOT SHOW
# ============================================================

def test_a_wrong_pair_scores_low_and_an_equal_pair_scores_one():
    assert trigram.word_similarity("atlantis complex", "atlantis code") < 0.7
    assert trigram.word_similarity("atlantis complex", "the atlantis complex") == 1.0
    assert trigram.word_similarity("abc", "xyz") == 0.0
    assert trigram.similarity("abc", "xyz") == 0.0
    assert trigram.similarity("same words", "same words") == 1.0


def test_an_empty_or_wordless_side_scores_zero_on_both():
    for empty in ("", "   ", "!!!", "_"):
        assert trigram.word_similarity(empty, "something") == 0.0
        assert trigram.word_similarity("something", empty) == 0.0
        assert trigram.similarity(empty, "something") == 0.0


def test_a_word_is_padded_two_in_front_and_one_behind():
    assert trigram.trigram_sequence("ab") == ["  a", " ab", "ab "]
    assert trigram.trigram_sequence("a b") == ["  a", " a ", "  b", " b "]
    assert trigram.trigrams("aa aa") == frozenset({"  a", " aa", "aa "})


def test_an_underscore_and_punctuation_break_a_word_and_a_digit_does_not():
    assert trigram.trigram_sequence("a_b") == trigram.trigram_sequence("a b")
    assert trigram.trigram_sequence("a-b") == trigram.trigram_sequence("a b")
    assert trigram.trigram_sequence("a1") == ["  a", " a1", "a1 "]


def test_a_superscript_digit_breaks_a_word_and_a_combining_mark_does_not():
    # What the server measured for "co₂" and for Devanagari: only letters,
    # decimal digits and marks are word characters.
    assert trigram.trigram_sequence("co\u2082") == trigram.trigram_sequence("co")
    assert trigram.trigram_sequence("\u0924\u0902") == ["  \u0924", " \u0924\u0902", "\u0924\u0902 "]


def test_scores_are_the_servers_32_bit_floats():
    # The match bar 0.6 is not a 32-bit float: a score of exactly 3 in 5 is the
    # float just above it, and still reaches the bar.
    assert trigram.float4(0.6) >= 0.6 and trigram.float4(0.6) != 0.6
    score = trigram.word_similarity_of(frozenset("abcde"), ["a", "b", "c", "x", "y"])
    assert score == trigram.float4(0.6) and score >= 0.6


def test_a_stretch_cannot_beat_the_whole_text_bound():
    query = trigram.trigrams("atlantis complex")
    for text in ("the atlantis complex of artemis", "atlantis code", "complex"):
        sequence = trigram.trigram_sequence(text)
        reachable = trigram.could_reach(query, frozenset(sequence), 0.6)
        assert (trigram.word_similarity_of(query, sequence) >= 0.6) <= reachable
    # Exactly the bar is still reachable: 3 of the query's 5 trigrams.
    five = frozenset("abcde")
    assert trigram.could_reach(five, frozenset("abcxy"), 0.6)
    assert not trigram.could_reach(five, frozenset("abxyz"), 0.6)
    assert not trigram.could_reach(query, trigram.trigrams("zzz"), 0.6)
    assert not trigram.could_reach(frozenset(), trigram.trigrams("zzz"), 0.0)


def test_the_squash_keeps_word_characters_only():
    assert trigram.squash("j. r. r. tolkien") == trigram.squash("jrr tolkien") == "jrrtolkien"
    assert trigram.squash("j.r.r. tolkien") != trigram.squash("j.r. tolkien")


# ============================================================
# FOLD
# ============================================================

def test_the_fold_removes_accents_lowers_and_expands_ligatures():
    assert fold("Sébastien Æther Øl Straße") == "sebastien aether ol strasse"
    assert unaccent("Ærø") == "AEro"


def test_the_fold_leaves_kana_hangul_and_unknown_characters_alone():
    # NFKD would take these apart; unaccent does not touch them.
    for text in ("がぎぐ", "한국어", "魔法使い", "😀"):
        assert fold(text) == text


def test_a_capital_sigma_is_lowered_on_its_own_as_the_server_does():
    assert fold("ΟΔΥΣΣΕΥΣ") == "οδυσσευσ"
    assert fold("ΟΔΥΣΣΕΥΣ") != "ΟΔΥΣΣΕΥΣ".lower()
