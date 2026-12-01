"""
Text and image-URL cleanup for Audible's raw product data.

Audible's own fields carry artifacts that are theirs, not the domain's --
embedded HTML markup, escaped control sequences, and image URLs pinned to a
particular render size. These functions strip that noise so normalized
output reflects the content rather than the delivery format it arrived in.
"""

# Standard library
import re
from typing import Any


def is_unreadable_text(value: Any) -> bool:
    """
    True for a value read as text that is not text: truthy and not a string.
    A falsy value of any type is how Audible says nothing, and strip_html
    reads it as that.
    """
    return bool(value) and not isinstance(value, str)


def strip_html(text: str | None) -> str | None:
    """
    Strips HTML tags and cleans up Audible text artifacts.
    Handles: HTML tags, escaped quotes, literal \\r\\n sequences,
    leading/trailing quotes, and excessive whitespace.
    Before the tags are dropped, <br> becomes a newline and a closing
    p/div/h1-h6/li/ul/ol/blockquote becomes a paragraph break, so block
    text doesn't fuse; spaces and tabs next to a newline are trimmed.
    Returns None for empty, whitespace-only, or None input.
    """
    if not text:
        return None
    # Block boundaries become breaks before the tags go, or paragraphs fuse
    cleaned = re.sub(r'<br\b[^>]*>', '\n', text, flags=re.IGNORECASE)
    cleaned = re.sub(r'</(?:p|div|h[1-6]|li|ul|ol|blockquote)\s*>', '\n\n', cleaned, flags=re.IGNORECASE)
    # Strip HTML tags
    cleaned = re.sub(r'<[^>]+>', '', cleaned)
    # Replace literal \r\n and \n sequences with actual newlines
    cleaned = cleaned.replace('\\r\\n', '\n').replace('\\n', '\n')
    cleaned = cleaned.replace('\r\n', '\n').replace('\r', '\n')
    # Clean up escaped quotes
    cleaned = cleaned.replace('\\"', '"')
    # Strip wrapping quotes only if the entire string is quoted
    cleaned = cleaned.strip()
    if len(cleaned) >= 2 and cleaned[0] == '"' and cleaned[-1] == '"':
        cleaned = cleaned[1:-1].strip()
    # No spaces or tabs hugging a line break
    cleaned = re.sub(r'[ \t]*\n[ \t]*', '\n', cleaned)
    # Collapse multiple newlines into double (paragraph breaks)
    cleaned = re.sub(r'\n{3,}', '\n\n', cleaned)
    # Collapse multiple spaces into one
    cleaned = re.sub(r' {2,}', ' ', cleaned)
    return cleaned.strip() or None


def strip_image_size_suffix(url: str | None) -> str | None:
    """
    Strips Audible image size suffixes from URLs.
    Converts e.g. https://example.com/image._SX500_.jpg
    to https://example.com/image.jpg
    """
    if not url:
        return None
    return re.sub(r'\._\w+_', '', url)
