"""
Core utility function tests.
"""

# Local
from libex_core.text import strip_html, strip_image_size_suffix


# ============================================================
# STRIP HTML TESTS
# ============================================================

def test_strip_html_removes_tags():
    """HTML tags are removed from text."""
    assert strip_html("<p>Hello world</p>") == "Hello world"


def test_strip_html_removes_nested_tags():
    """Nested HTML tags are removed."""
    assert strip_html("<p><strong>Bold</strong> text</p>") == "Bold text"


def test_strip_html_returns_none_for_none():
    """None input returns None."""
    assert strip_html(None) is None


def test_strip_html_returns_none_for_empty():
    """Empty string returns None."""
    assert strip_html("") is None


def test_strip_html_returns_none_for_whitespace():
    """Whitespace-only string returns None."""
    assert strip_html("   ") is None


def test_strip_html_strips_whitespace():
    """Leading and trailing whitespace is stripped."""
    assert strip_html("  Hello  ") == "Hello"


def test_strip_html_returns_none_for_tags_only():
    """String containing only tags returns None."""
    assert strip_html("<p></p>") is None


def test_strip_html_preserves_text_content():
    result = strip_html("<p>Project Hail Mary</p>")
    assert result is not None
    assert "Project Hail Mary" in result


def test_strip_html_handles_complex_html():
    """Complex nested HTML is fully stripped."""
    html = "<p><b>THE #1</b> <i>NEW YORK TIMES</i> BESTSELLER</p>"
    assert strip_html(html) == "THE #1 NEW YORK TIMES BESTSELLER"


# ============================================================
# STRIP HTML - BLOCK BOUNDARIES
# ============================================================

def test_strip_html_paragraphs_become_breaks():
    """Each closing paragraph is a blank line, so paragraphs do not fuse."""
    html = "<p><b>HEADER</b></p><p>Para one...</p><p>Para two.</p>"
    assert strip_html(html) == "HEADER\n\nPara one...\n\nPara two."


def test_strip_html_br_variants_become_single_newline():
    """br in every spelling is one newline."""
    for tag in ("<br>", "<br/>", "<br />", "<BR>", "<br class='x'>"):
        assert strip_html(f"a{tag}b") == "a\nb"


def test_strip_html_tags_are_case_and_attribute_tolerant():
    """Uppercase tags and attributes still break."""
    assert strip_html('<P class="x">One</P ><P>Two</P>') == "One\n\nTwo"


def test_strip_html_other_block_tags_break():
    """div, headings, list items and blockquote close a paragraph."""
    for tag in ("div", "h1", "h6", "li", "ul", "ol", "blockquote"):
        assert strip_html(f"<{tag}>A</{tag}><{tag}>B</{tag}>") == "A\n\nB"


def test_strip_html_inline_tags_stay_inline():
    """Inline closers produce no break."""
    assert strip_html("a<b>b</b>c <i>d</i><span>e</span><a href='x'>f</a>") == "abc def"


def test_strip_html_unlisted_tags_do_not_break():
    """Closers outside the block list, and tags that only start like br, stay inline."""
    assert strip_html("a<break>b</pre>c") == "abc"
    assert strip_html("<pre>x</pre><pre>y</pre>") == "xy"
    assert strip_html("<table>x</table><span>y</span>") == "xy"
    assert strip_html("a<brx>b<bra/>c") == "abc"


def test_strip_html_whitespace_between_paragraphs_is_tidy():
    """No stray spaces or extra blank lines around a break."""
    assert strip_html("<p>One. </p> \n <p> Two.</p>\n\n\n<p>Three.</p>") == "One.\n\nTwo.\n\nThree."


def test_strip_html_markup_free_text_unchanged():
    """Text with no markup and no spaced newlines comes out as it went in."""
    assert strip_html("Plain text.\n\nSecond one, 1 < 2.") == "Plain text.\n\nSecond one, 1 < 2."


# ============================================================
# STRIP HTML — ESCAPE SEQUENCE CLEANING
# ============================================================

def test_strip_html_cleans_escaped_quotes():
    """Escaped quotes are unescaped."""
    assert strip_html(r'He said \"hello\"') == 'He said "hello"'


def test_strip_html_cleans_literal_newlines():
    """Literal \\r\\n sequences become actual newlines."""
    result = strip_html('First paragraph.\\r\\n\\r\\nSecond paragraph.')
    assert '\n' in result
    assert '\\r' not in result
    assert '\\n' not in result


def test_strip_html_strips_wrapping_quotes():
    """Leading and trailing quotes from Audible bio wrapping are removed."""
    assert strip_html('"A great author."') == "A great author."


def test_strip_html_collapses_excessive_newlines():
    """Three or more consecutive newlines collapse to two."""
    result = strip_html('First.\n\n\n\n\nSecond.')
    assert result is not None
    assert '\n\n\n' not in result
    assert 'First.' in result
    assert 'Second.' in result


def test_strip_html_collapses_multiple_spaces():
    """Multiple consecutive spaces collapse to one."""
    assert strip_html('Hello    world') == 'Hello world'


def test_strip_html_handles_audible_bio_mess():
    """Handles the full Audible contributor bio format."""
    bio = '\\"Ted Dekker is a true master.\\r\\n\\r\\nHe has sold millions.\\"'
    result = strip_html(bio)
    assert result is not None
    assert '\\"' not in result
    assert '\\r' not in result
    assert '\\n' not in result
    assert 'Ted Dekker' in result
    assert 'He has sold millions.' in result


# ============================================================
# STRIP IMAGE SIZE SUFFIX TESTS
# ============================================================

def test_strip_image_size_suffix_removes_suffix():
    url = "https://example.com/image._SX500_.jpg"
    result = strip_image_size_suffix(url)
    assert result is not None
    assert "._SX500_." not in result


def test_strip_image_size_suffix_returns_none_for_none():
    """None input returns None."""
    assert strip_image_size_suffix(None) is None


def test_strip_image_size_suffix_returns_none_for_empty():
    """Empty string returns None."""
    assert strip_image_size_suffix("") is None


def test_strip_image_size_suffix_preserves_base_url():
    url = "https://m.media-amazon.com/images/I/81Nzlrfud+L._SX500_.jpg"
    result = strip_image_size_suffix(url)
    assert result is not None
    assert "m.media-amazon.com" in result


def test_strip_image_size_suffix_handles_url_without_suffix():
    """URL without size suffix is returned unchanged."""
    url = "https://example.com/image.jpg"
    result = strip_image_size_suffix(url)
    assert result == url


def test_strip_image_size_suffix_handles_various_sizes():
    suffixes = ["._SX500_.", "._SY300_."]
    for suffix in suffixes:
        url = f"https://example.com/image{suffix}jpg"
        result = strip_image_size_suffix(url)
        assert result is not None
        assert "._" not in result, f"Suffix not removed: {suffix}"
