"""Catalogue text is untrusted: it is cleaned and bounded before it reaches an agent."""

import itertools
import unicodedata

_KEPT_CONTROLS = {"\n", "\t"}
_DROPPED = ("Cc", "Cf", "Zl", "Zp")
# The most characters read for each character a text may keep: a text made mostly of
# dropped characters costs what it may serve, never what the catalogue sent.
_READ_PER_KEPT = 4
# The longest name a catalogue may give and still be served: a classification, a tag, a
# set, a property's key, the owner, the tier, a term's name, glossary, status,
# category or relation, a column of a grain or a join. Catalogues give names as
# identifiers and short labels, far below this; a longer one is dropped, never cut (a cut
# name is another name), and deciding so reads at most 4 * NAME_CHARS + 1 characters of
# it, whatever its length.
NAME_CHARS = 256
# The longest qualified name served: a path (HDFS, S3, a Kafka topic in its cluster) is
# longer than a name, and an agent gives it back whole to read the entity (get_entity_by_name
# takes as many).
QUALIFIED_NAME_CHARS = 1024


def clean_text(text: str, limit: int) -> tuple[str, bool]:
    """Drop control, format and separator characters, then cut to ``limit`` characters.

    Characters of category ``Cc`` are removed except newline and tab; those of category
    ``Cf`` (zero width, bidirectional controls), ``Zl`` (line separator) and ``Zp``
    (paragraph separator) are removed. The boolean says whether the text was cut.

    It reads ``4 * limit + 1`` characters of ``text`` at most, so its cost follows
    ``limit``, not the length of the text: reading stops at the first character kept past
    ``limit``, and a text whose first ``4 * limit + 1`` characters keep fewer is cut there.
    """
    cleaned, cut, _ = clean_text_reporting(text, limit)
    return cleaned, cut


def clean_text_reporting(text: str, limit: int) -> tuple[str, bool, bool]:
    """``clean_text``, and whether it removed a character of what it read.

    The text and the first boolean are those of ``clean_text``, within the same window; the
    second boolean says that at least one character was removed.
    """
    window = _READ_PER_KEPT * limit + 1
    kept: list[str] = []
    read = 0
    for c in itertools.islice(text, window):
        read += 1
        if c in _KEPT_CONTROLS or unicodedata.category(c) not in _DROPPED:
            if len(kept) == limit:
                return "".join(kept), True, read > len(kept) + 1
            kept.append(c)
    return "".join(kept), read == window and len(text) > window, read > len(kept)


def clean_name(name: str, limit: int = NAME_CHARS) -> str:
    """Return ``name`` cleaned as ``clean_text`` does, or ``""`` past ``limit`` characters.

    A name that keeps more than ``limit`` characters once cleaned is dropped whole,
    never cut; its cost follows ``limit``, not its length.
    """
    text, cut = clean_text(name, limit)
    return "" if cut else text


def clean_comment(comment: object, limit: int) -> tuple[object, bool]:
    """A comment, cleaned and cut as ``clean_text`` does.

    Only a string is cleaned; ``None`` (no comment) or any other value is returned as it is,
    never cut. The boolean says whether the comment was cut.
    """
    if isinstance(comment, str):
        return clean_text(comment, limit)
    return comment, False
