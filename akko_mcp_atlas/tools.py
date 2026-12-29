"""The built-in tools: nineteen reads of Atlas, none that writes.

Every tool validates its arguments before Atlas is asked anything: a GUID, a type name or
a classification name is a short identifier (``GUID``, ``TYPE_NAME``), a text holds no
control character and stays under its bound, a limit and an offset stay within the
server's. A value goes into the path as one encoded segment (`segment`) or into the
query, never as a piece of a path, so that no argument can reach another endpoint. The
client sends only ``GET``.

Each call reads Atlas as its caller (`akko_mcp_atlas.atlas.identity`), notes in its audit
record the GUIDs it served (``entities``), the items it returned (``rows``), and the
SHA-256 of a search's or a DSL query's text (``query``), never the text. Its answer is
shaped (`akko_mcp_atlas.shaping`) and bounded to ``MCP_MAX_RESULT_BYTES``.
"""

from __future__ import annotations

import datetime as dt
import re
import time
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Callable, Literal, Optional
from urllib.parse import quote

from pydantic import Field

from .atlas.client import OBJECTS_REFUSED, AtlasClient, Credentials, segment
from .atlas.errors import (
    AtlasBadRequest,
    AtlasError,
    AtlasFailed,
    AtlasNotFound,
    AtlasRefused,
)
from .atlas.identity import CallIdentity
from .atlas.settings import TYPE_NAME  # a type, classification, glossary or attribute name
from .audit import note
from .config import Config
from .shaping import Shaper, compact, iso_time
from .tooling import Registrar, bounded, dumps, error_answer, size

# An Atlas GUID: a UUID as Atlas makes them, or another short identifier of letters,
# digits, - and _.
GUID = re.compile(r"[A-Za-z0-9_-]{1,64}")
# The categories of type definitions.
TYPE_CATEGORIES = (
    "entity",
    "classification",
    "enum",
    "struct",
    "relationship",
    "business_metadata",
)
MAX_NAME_CHARS = 1024
# The furthest offset in a list a tool reads whole from Atlas (columns, terms, types).
MAX_ITEMS = 1_000_000
# A quoted text, as the lexer of Atlas reads it: a backslash escapes nothing.
_DSL_QUOTED = re.compile(r'"[^"]*"|\'[^\']*\'|`[^`]*`')
# Outside the quoted texts: a comment, which Atlas does not read, or a quote left open.
_DSL_UNREAD = re.compile(r"--|/\*|[\"'`]")
# A page clause of a DSL query, outside its quoted strings: the page is the arguments' own,
# within the server's bounds, never a clause that asks Atlas for more.
_DSL_PAGE = re.compile(r"\b(?:limit|offset)\s+\d", re.IGNORECASE)
# The patterns of a DSL query: every quoted string, with the "like" before it when there is one.
_DSL_LIKE = re.compile(rf"(\blike\s*)?({_DSL_QUOTED.pattern})", re.IGNORECASE)
# What Atlas reads in a pattern as a regular expression does, beside * and ?, outside what is
# already in brackets or escaped.
_DSL_REGEX = re.compile(r"(\\.|\[[^\]]*\])|([.|+(){}$])")
# A Hive database, as a DSL query quotes it: nothing that could leave the quotes.
_DATABASE = re.compile(r"[A-Za-z0-9_-]{1,128}")
# What follows the @ of a qualified name in a free text: Atlas's index splits the text there
# and matches the whole catalogue, or nothing.
_CLUSTER_SUFFIX = re.compile(r"(?<=[^\s@])@\S*")
# The entity types whose comment a search leaves out, beside the types of a table.
_COMMENTED_COLUMNS = frozenset({"hive_column", "iceberg_column"})
# The entities read in one request to complete a search: their GUIDs fit in one URL.
_BULK = 50
# The columns read in one request of a relationship search, or of a DSL query.
_COLUMNS_PAGE = 500
# The tables one call of describe_catalog_tables reads, and the names it takes: past the first
# bound, the others are named for the next call.
_TABLES = 20
_NAMES = 100
# The columns whose attributes one call of describe_catalog_tables reads: the tables past them
# are named for the next call, and a table wider than them is left to describe_catalog_table.
_COLUMNS_READ = 500
# The requests one call of get_entities sends at most: Atlas refuses a whole list for one GUID
# it does not hold, and the list is then halved to find it.
_ENTITIES_REQUESTS = 12
# The types of the columns of tables, in the order they are asked.
_COLUMN_TYPES = ("hive_column", "iceberg_column")
# The entities one search looks through when Atlas cannot apply its filter itself (an entity
# without a description or an owner): past them, the answer says where to go on.
_SCANNED = 500
# A label, as Atlas accepts them.
_LABEL = re.compile(r"[A-Za-z0-9_-]{1,50}")
# The select clause of a DSL query, outside its quoted strings: what it names, and what follows.
_DSL_SELECT = re.compile(r"\bselect\b(.*?)(?=\borderby\b|$)", re.IGNORECASE | re.DOTALL)
_DSL_COUNT = re.compile(r"\s*count\s*\(\s*\)(?:\s+as\s+\w+)?\s*", re.IGNORECASE)
# What tells a value of entities without naming them: no row could be checked.
_DSL_AGGREGATE = re.compile(r"\b(?:min|max|sum)\s*\(|\bgroupby\b", re.IGNORECASE)
# The type a DSL query reads.
_DSL_TYPE = re.compile(rf"\s*(?:from\s+)?({TYPE_NAME.pattern})(?=\s|$)", re.IGNORECASE)
# What a name must not hold to stay one name inside the quotes of a DSL query.
_DSL_SPECIAL = re.compile(r"[\"'\\*?]")
# What a value asked as a pattern cannot say as itself.
_NOT_PLAIN = re.compile(r"['*?\[\]^]")
_COLUMN_ATTRIBUTES = ("type", "comment", "description", "position")
# How long the answers that change only with the model of the catalogue (its type
# definitions, Atlas's version) are kept, and how many: each by the user Atlas saw, since
# Ranger may show one user fewer types than another.
CACHE_SECONDS = 300.0
CACHE_ENTRIES = 256
# The fields of a type definition's attribute an answer keeps.
_ATTRIBUTE_FIELDS = ("name", "typeName", "cardinality", "isOptional", "isUnique", "isIndexable")


# The next step an agent may take when a tool fails, by the kind of the failure.
HINTS_GUID = {"not_found": "find the entity with search_entities and use the guid it answers"}
HINTS_SEARCH = {
    "invalid_argument": "check the type and classification names with list_types",
}
# A hive_db read as an entity: Atlas may read one of its two relationships named "tables".
DATABASE_TABLES = (
    'the "tables" of this database may be a part of them: atlas can leave the Iceberg ones out; '
    "list them all with list_catalog_tables, or with search_entities and its database argument"
)
# A table without columns: never told as a fact, since Atlas may fail to answer them.
NO_COLUMNS = (
    "atlas answered no column of this table, which does not mean it has none: try search_dsl "
    'with hive_column where qualifiedName like "schema[.]table[.]*"'
)
# A search by a term that finds nothing: Atlas does not say whether the term exists.
TERM_EMPTY = (
    "no entity matched: check the term's exact name, in its case, with list_glossaries and "
    "get_glossary, or try fewer filters"
)
# Atlas counts by type, and leaves out the types the account may not read: all of them, at times.
NO_COUNT = (
    "atlas counted no entity: its catalogue is empty, or this account may not read the type "
    "definitions; count with search_dsl, such as hive_table select count()"
)
NO_TYPES = (
    "atlas answered no type of this category: this account may not have the right to read them"
)
# Atlas 2.1 fails to compare a date once a query goes through a relationship.
TERM_DATE = (
    "atlas may not take term and modified_after together (Atlas 2.1): ask again without "
    "modified_after"
)
DSL_FAILED = (
    "atlas read this DSL query and failed to run it; do not send it again: write it without "
    "'not' and without a condition on a map attribute (parameters), or use search_entities"
)
# A search by words and a classification: Atlas's basic search finds nothing with the two.
CLASSIFIED_EMPTY = (
    "nothing matched: with a classification, query matches names only; a classification is often "
    "on the columns, not on their table: try type_name hive_column, or fewer filters"
)
SELECT_REFUSED = (
    "a select names attributes of the entities themselves, or is count() alone: min, max, sum and "
    "groupby are not served, since they would tell values of entities the caller may not read"
)
HINTS_BY_NAME = {
    "not_found": "find the entity with search_entities (its name, its type_name)",
    "invalid_argument": "check the type name with list_types",
}
HINTS_TABLE = {
    "not_found": "find the table with search_entities (its name, type_name hive_table), "
    "then get_entity with its guid",
}
HINTS_TYPE = {"not_found": "list the type names with list_types"}
# What the paging arguments say, in every tool that takes them.
LIMIT = "the items of a page; 0: the server's default (MCP_SEARCH_LIMIT)"
OFFSET = "the first item to answer: the next_offset of the page before"


def _arg(description: str, **schema: Any) -> Any:
    """An argument's description, and bounds the schema states (``minimum``) without the
    validation of the SDK: the tool checks them itself and answers ``invalid_argument``."""
    return Field(description=description, json_schema_extra=schema or None)


def check_guid(value: Any, what: str = "guid") -> str:
    """``value`` when it is a GUID, else ValueError."""
    if not isinstance(value, str) or not GUID.fullmatch(value):
        raise ValueError(f"{what} must be an Atlas GUID: letters, digits, - and _, 1 to 64")
    return value


def check_type_name(value: Any, what: str = "type_name") -> str:
    """``value`` when it is a type name, else ValueError."""
    if not isinstance(value, str) or not TYPE_NAME.fullmatch(value):
        raise ValueError(
            f"{what} must be an Atlas type name: a letter or _, then letters, digits, _ . -"
        )
    return value


def check_text(value: Any, what: str, limit: int) -> str:
    """``value`` when it is a text of 1 to ``limit`` characters without a control
    character, else ValueError."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{what} must be a non-empty text")
    if len(value) > limit:
        raise ValueError(f"{what} is longer than {limit} characters")
    if any(ord(c) < 32 and c not in "\t\n" or ord(c) == 127 for c in value):
        raise ValueError(f"{what} holds a control character")
    return value


def check_range(value: Any, what: str, low: int, high: int) -> int:
    """``value`` when it is an integer from ``low`` to ``high``, else ValueError."""
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{what} must be an integer from {low} to {high}")
    return value


def trino_name_parts(name: Any) -> tuple[str, str, str]:
    """``catalog.schema.table`` as its three names, folded to lower case as Trino and Hive
    store them, or ``schema.table`` with an empty catalog; ValueError for anything else."""
    if not isinstance(name, str) or len(name) > MAX_NAME_CHARS:
        raise ValueError("table must be a Trino name, catalog.schema.table or schema.table")
    parts = name.strip().lower().split(".")
    if (
        len(parts) not in (2, 3)
        or not all(parts)
        or any(any(ord(c) < 33 or ord(c) == 127 or c in '@"`' for c in p) for p in parts)
    ):
        raise ValueError(
            "table must be a Trino name, catalog.schema.table or schema.table: names without a "
            "space, a quote, an @ or a dot inside one"
        )
    return parts[0] if len(parts) == 3 else "", parts[-2], parts[-1]


def table_name(table: Any, catalog: str, schema: str) -> Any:
    """``table`` under the ``catalog`` and ``schema`` given beside it: a bare name takes both, or
    the schema alone; ``schema.table`` takes the catalog."""
    if catalog and not schema and not (isinstance(table, str) and table.count(".") == 1):
        raise ValueError("give the schema with the catalog, or the table as schema.table")
    return ".".join([*(part for part in (catalog, schema) if part), str(table)])


class AtlasTools:
    """The tools, over one Atlas client, one identity mode and the server's bounds."""

    def __init__(self, client: AtlasClient, identity: CallIdentity, config: Config) -> None:
        """Hold what every call needs."""
        self.client = client
        self.identity = identity
        self.config = config
        self.settings = client.settings
        self.shaper = Shaper(config.text_chars, config.max_relations, self.trino_names)
        self._cache: OrderedDict[tuple[str, str, str], tuple[float, Any]] = OrderedDict()
        # The type of table each catalog's tables were last found under: tried first.
        self._table_type: dict[str, str] = {}

    # Helpers.

    def trino_names(self, type_name: Any, qualified_name: str) -> list[str]:
        """The Trino names of a table entity: ``schema.table@cluster`` under each catalog
        ``ATLAS_CLUSTERS`` maps to that cluster, for a type of ``ATLAS_TABLE_TYPES``."""
        if type_name not in self.settings.table_types:
            return []
        table, at, cluster = qualified_name.rpartition("@")
        schema, dot, name = table.partition(".")
        if not at or not dot or not schema or not name or "." in name:
            return []
        return sorted(
            f"{catalog}.{schema}.{name}"
            for catalog, own in self.settings.clusters.items()
            if own == cluster
            and type_name in self.settings.catalog_table_types.get(catalog, (type_name,))
        )

    async def _get(self, path: str, params: Optional[Mapping[str, Any]] = None) -> Any:
        credentials: Credentials = await self.identity.credentials()
        return await self.client.get(path, params, credentials=credentials)

    async def _dsl(self, query: str, limit: int, offset: int) -> Any:
        """The answer of a DSL query, the dots of its patterns read as dots (`_literal`), its
        percent signs as percent signs (`_encoded`)."""
        params = {"query": _encoded(_literal(query)), "limit": limit, "offset": offset}
        return await self._get("/v2/search/dsl", params)

    async def _get_model(self, path: str, params: Optional[Mapping[str, Any]] = None) -> Any:
        """``_get`` for what changes only with the model of the catalogue (type definitions,
        Atlas's version): kept ``CACHE_SECONDS`` for the user Atlas sees, the latest
        ``CACHE_ENTRIES`` answers in all. A failure is never kept."""
        credentials: Credentials = await self.identity.credentials()
        key = (credentials.user, path, repr(sorted((params or {}).items())))
        now = time.monotonic()
        held = self._cache.get(key)
        if held is not None and now - held[0] < CACHE_SECONDS:
            self._cache.move_to_end(key)
            return held[1]
        doc = await self.client.get(path, params, credentials=credentials)
        self._cache[key] = (now, doc)
        self._cache.move_to_end(key)
        while len(self._cache) > CACHE_ENTRIES:
            self._cache.popitem(last=False)
        return doc

    def _answer(self, answer: dict, lists: tuple[str, ...] = ()) -> str:
        return dumps(bounded(answer, self.config.max_result_bytes, lists))

    def _limit(self, limit: int) -> int:
        return check_range(
            limit or self.config.search_limit,
            "limit",
            1,
            self.config.search_max_limit,
        )

    def _offset(self, offset: int) -> int:
        return check_range(offset, "offset", 0, self.config.search_max_offset)

    def _page(
        self, answer: dict[str, Any], lists: tuple[str, ...], key: str, offset: Optional[int]
    ) -> dict[str, Any]:
        """``answer`` bounded, and what it serves noted: the items of ``answer[key]`` it
        keeps. With an ``offset`` (a page of a listing), ``count`` and ``next_offset`` follow
        the items kept, so that a page cut to fit is continued where it was cut; the listing
        may hold more when Atlas filled the page (``next_offset`` set before) or when the cut
        dropped items."""
        listed = len(answer.get(key) or [])
        if answer.get("truncated") or "next_offset" in answer:
            note(truncated=True, truncated_reason="limit")
        out = bounded(answer, self.config.max_result_bytes, lists)
        items = _list(out.get(key))
        note(
            entities=[i["guid"] for i in items if isinstance(i, dict) and i.get("guid")],
            rows=len(items),
        )
        if offset is not None and "error" not in out:
            out["count"] = len(items)
            if "next_offset" in out or len(items) < listed:
                out["next_offset"] = offset + len(items)
        return out

    def _slice(
        self, out: dict[str, Any], key: str, items: list[Any], offset: int, next_key: str
    ) -> int:
        """Put in ``out[key]`` the page of ``items`` that starts at ``offset``,
        ``max_relations`` long; past it, ``out[next_key]`` is where the next page starts and
        ``out[key + "_cut"]`` counts what is left. Returns the page's length."""
        page = items[offset : offset + self.shaper.max_relations]
        if page:
            out[key] = page
        rest = len(items) - offset - len(page)
        if rest > 0:
            out[next_key] = offset + len(page)
            out[f"{key}_cut"] = rest
        return len(page)

    def _bounded_page(
        self,
        answer: dict[str, Any],
        lists: tuple[str, ...],
        pages: tuple[tuple[str, int, int, str], ...],
    ) -> str:
        """``answer`` bounded; each ``(key, offset, length, next_key)`` page that the byte
        bound cut goes on where it was cut (``next_key``)."""
        out = bounded(answer, self.config.max_result_bytes, lists)
        if "error" not in out:
            for key, offset, length, next_key in pages:
                kept = len(_list(out.get(key)))
                if kept < length:
                    out[next_key] = offset + kept
        return dumps(out)

    @staticmethod
    def _start(offset: Any, what: str = "offset") -> int:
        return check_range(offset, what, 0, MAX_ITEMS)

    # search

    async def search_entities(
        self,
        query: Annotated[
            str, _arg('free text matched against names and descriptions, such as "customer"')
        ] = "",
        type_name: Annotated[
            str, _arg("an entity type, such as hive_table, hive_column, kafka_topic (subtypes too)")
        ] = "",
        classification: Annotated[str, _arg("a classification, such as PII")] = "",
        term: Annotated[
            str,
            _arg(
                "keep the entities assigned this glossary term, as term@glossary or its name "
                "alone: exact, in its case"
            ),
        ] = "",
        limit: Annotated[int, _arg(LIMIT, minimum=0)] = 0,
        offset: Annotated[int, _arg(OFFSET, minimum=0)] = 0,
        include_deleted: Annotated[bool, _arg("include deleted entities")] = False,
        database: Annotated[
            str,
            _arg(
                "keep the tables of this Hive database (Trino schema), Iceberg ones included, or "
                "its columns with type_name hive_column; query then matches names only"
            ),
        ] = "",
        owner: Annotated[
            str, _arg("keep the entities of this owner: the exact name, in its case")
        ] = "",
        label: Annotated[str, _arg("keep the entities that carry this label: the exact name")] = "",
        modified_after: Annotated[
            str,
            _arg(
                "keep the entities modified in Atlas since this date, 2026-01-31 or "
                "2026-01-31T08:00:00Z (UTC); the latest first"
            ),
        ] = "",
        missing: Annotated[
            Literal["none", "description", "owner"],
            _arg(
                "keep the entities without a description (nor a comment), or without an owner; "
                "tables, unless type_name says otherwise"
            ),
        ] = "none",
    ) -> str:
        """Find entities (tables, columns, databases, processes...) in the Atlas catalogue.

        Give one or more of these filters; an entity must meet them all. With classification,
        term, database, owner, label, modified_after or missing, query matches names only. To list
        the tables of a database, give database alone. Answers "entities", each with guid,
        type, name, qualified_name, a short description, owner,
        classifications, terms and, for a table, trino_names; "count" (the entities served),
        "next_offset" (where the next page starts) when there may be more, and
        "approximate_count", Atlas's estimate of all matches. Read one with get_entity.
        """
        try:
            if missing not in ("none", "description", "owner"):
                raise ValueError("missing must be description or owner")
            exact = bool(term or database or owner or label or modified_after or missing != "none")
            # Atlas's basic search answers nothing to words beside a classification.
            exact = exact or bool(query and classification)
            if not (query or type_name or classification or exact):
                raise ValueError(
                    "give a query, a type_name, a classification, a term, a database, an owner, "
                    "a label, modified_after or missing"
                )
            if exact:
                size, start = self._limit(limit), self._offset(offset)
                tables = bool(database) or missing != "none"
                dsl = self._filtered_query(
                    self._types_query(type_name, classification, tables),
                    self._conditions(term, database, owner, label, modified_after),
                    query,
                    include_deleted,
                    latest=bool(modified_after),
                )
                note(query=dsl)
                if missing != "none":
                    return await self._scan(dsl, size, start, missing)
                doc = await self._dsl(dsl, size, start)
                empty = TERM_EMPTY if term else CLASSIFIED_EMPTY if classification else ""
                return await self._search_answer(doc, size, start, empty)
            params: dict[str, Any] = {
                "limit": self._limit(limit),
                "offset": self._offset(offset),
                "excludeDeletedEntities": not include_deleted,
            }
            if query:
                text = check_text(query, "query", self.config.query_max_chars)
                params["query"] = _CLUSTER_SUFFIX.sub("", text)
            if type_name:
                params["typeName"] = check_type_name(type_name)
            if classification:
                params["classification"] = check_type_name(classification, "classification")
            note(query="\n".join(f"{k}={v}" for k, v in params.items()))
            doc = await self._get("/v2/search/basic", params)
            return await self._search_answer(doc, params["limit"], params["offset"])
        except AtlasFailed as exc:
            both = bool(term and modified_after)
            return error_answer(exc, {"unavailable": TERM_DATE} if both else HINTS_SEARCH)
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc, HINTS_SEARCH)

    def _types_query(self, type_name: str, classification: str, tables: bool) -> str:
        """The start of a DSL query of the entities of ``type_name``, else of the tables, else
        of every type that has a name and an owner."""
        isa = f" isa {check_type_name(classification, 'classification')}" if classification else ""
        if type_name:
            return f"{check_type_name(type_name)}{isa} where"
        return _of_types(self.settings.table_types, isa) if tables else f"Asset{isa} where"

    @staticmethod
    def _conditions(
        term: str, database: str, owner: str, label: str, modified_after: str
    ) -> list[str]:
        """The DSL conditions of the filters given. Every value is checked to hold nothing that
        closes its quotes. A database is found by the qualified names: exact, where a free text
        also matches the texts that quote it. Atlas holds the labels of an entity in one
        text, ``|gold|finance|``. A term is read through the relationship that assigns it: the
        basic search takes one in a POST only, and ``hasTerm`` came with Atlas 2.2."""
        found = []
        if term:
            name = check_text(term, "term", MAX_NAME_CHARS).strip()
            if '"' in name or "\\" in name:
                raise ValueError("term must hold no quote and no backslash")
            found.append(f"meanings.{'qualifiedName' if '@' in name else 'name'} {_equals(name)}")
        if database:
            if not isinstance(database, str) or not _DATABASE.fullmatch(database):
                raise ValueError(
                    "database must be the name of a database: letters, digits, _ and -"
                )
            found.append(f'qualifiedName like "{database.lower()}.*"')
        if owner:
            check_text(owner, "owner", MAX_NAME_CHARS)
            if '"' in owner or "\\" in owner:
                raise ValueError("owner must hold no quote and no backslash")
            found.append(f"owner {_equals(owner)}")
        if label:
            if not isinstance(label, str) or not _LABEL.fullmatch(label):
                raise ValueError("label must be 1 to 50 letters, digits, _ and -")
            found.append(f'__labels like "*|{label}|*"')
        if modified_after:
            found.append(f'__modificationTimestamp >= "{_utc(modified_after)}"')
        return found

    def _filtered_query(
        self,
        start: str,
        conditions: Sequence[str],
        query: str,
        deleted: bool = False,
        latest: bool = False,
    ) -> str:
        """The DSL query ``start`` of the entities that meet ``conditions`` and whose name holds
        ``query``, as written or in lower case, sorted by name or, with ``latest``, by the time
        of their last change."""
        wanted = list(conditions)
        if query:
            check_text(query, "query", self.config.query_max_chars)
            if '"' in query or "\\" in query:
                raise ValueError("query must hold no quote and no backslash with these filters")
            text = query.strip().strip("*")
            text = text.replace("'", "?")  # Atlas drops an apostrophe from what it compares
            names = [f'name like "*{t}*"' for t in dict.fromkeys((text, text.lower()))]
            wanted.append(names[0] if len(names) == 1 else f"({' or '.join(names)})")
        if not deleted:
            wanted.append('__state = "ACTIVE"')
        # Atlas needs one condition after "where": every entity has a type.
        order = "__modificationTimestamp desc" if latest else "name"
        return f"{start} {' and '.join(wanted) or '__typeName like "*"'} orderby {order}"

    async def _scan(self, dsl: str, limit: int, offset: int, missing: str) -> str:
        """The entities ``dsl`` finds that lack ``missing``, which Atlas cannot tell by itself:
        read by pages, up to ``limit`` found or ``_SCANNED`` read.
        ``next_offset`` counts the entities read, not those answered. One whose comment could
        not be read is never said to have none: it is counted in ``not_checked``."""
        found: list[tuple[int, Mapping[str, Any]]] = []
        at, page_size, unread, over = offset, self.config.search_max_limit, 0, False
        while len(found) <= limit and at < offset + _SCANNED and not over:
            doc = await self._dsl(dsl, page_size, at)
            page = _list(_mapping(doc).get("entities"))[:page_size]
            kept = [
                (at + i, h)
                for i, h in enumerate(page)
                if isinstance(h, Mapping)
                and h.get("guid") != "-1"  # hidden from the caller
                and _blank(_mapping(h.get("attributes")).get(missing))
            ]
            if missing == "description":
                read = await self._attributes([str(h.get("guid")) for _, h in kept])
                unread += sum(h.get("guid") not in read for _, h in kept)
                kept = [
                    (i, h)
                    for i, h in kept
                    if h.get("guid") in read
                    and all(
                        _blank(read[str(h["guid"])].get(k))
                        for k in ("userDescription", "description", "comment")
                    )
                ]
            found += kept
            over = len(page) < page_size
            at += len(page)
        headers = [h for _, h in found[:limit]]
        if missing != "description":
            headers = await self._with_comments(headers)
        items = [self.shaper.header(h) for h in headers]
        out = bounded({"entities": items}, self.config.max_result_bytes - 256, ("entities",))
        if "error" not in out:
            served = len(_list(out.get("entities")))
            out["count"] = served
            if served < len(found):
                out["next_offset"] = found[served][0]
            elif not over:
                out["next_offset"] = at
            if unread:
                out["not_checked"] = unread
            if not items and not over:
                out["hint"] = "nothing found so far: go on with next_offset"
            elif not items and unread:
                out["hint"] = "atlas did not answer the comments of some entities: this is no proof"
            elif not items:
                out["hint"] = (
                    "nothing matched: try fewer filters, or another type_name (list_types)"
                )
            note(
                entities=[i["guid"] for i in items[:served] if i.get("guid")],
                rows=served,
                truncated="next_offset" in out,
            )
        return dumps(out)

    async def _with_comments(self, headers: list[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
        """``headers`` with the comment of the tables and columns that have no description: a
        search leaves it out, and an agent would open each of them to read it. One request for
        ``_BULK`` of them; one that fails leaves its headers as they are."""
        types = _COMMENTED_COLUMNS.union(self.settings.table_types)
        bare = [
            h["guid"]
            for h in headers
            if h.get("typeName") in types
            and isinstance(h.get("guid"), str)
            and GUID.fullmatch(h["guid"])
            and h["guid"] != "-1"  # hidden from the caller
            and not _mapping(h.get("attributes")).get("description")
        ]
        comments = {
            guid: attributes.get("userDescription") or attributes.get("comment")
            for guid, attributes in (await self._attributes(bare)).items()
        }
        return [
            {
                **h,
                "attributes": {**_mapping(h.get("attributes")), "comment": comments[h["guid"]]},
            }
            if h.get("guid") in comments
            else h
            for h in headers
        ]

    async def _bulk(self, guids: list[str]) -> list[Mapping[str, Any]]:
        """The entities ``guids``, without their relations, in one request."""
        doc = await self._get(
            "/v2/entity/bulk", {"guid": guids, "minExtInfo": True, "ignoreRelationships": True}
        )
        return [e for e in _list(_mapping(doc).get("entities")) if isinstance(e, Mapping)]

    async def _attributes(self, guids: list[str]) -> dict[str, Mapping[str, Any]]:
        """The attributes of the entities ``guids``, by GUID, ``_BULK`` a request; up to the
        first request that fails."""
        found: dict[str, Mapping[str, Any]] = {}
        for at in range(0, len(guids), _BULK):
            try:
                entities = await self._bulk(guids[at : at + _BULK])
            except AtlasError:
                break
            found.update((str(e.get("guid")), _mapping(e.get("attributes"))) for e in entities)
        return found

    async def _search_answer(self, doc: Any, limit: int, offset: int, empty: str = "") -> str:
        """The answer of a search; ``empty``, the hint when it found nothing, if not the usual.
        An entity the caller may not read is left out and counted in ``not_readable``: Atlas
        hides its GUID and attributes, and leaves its name."""
        doc = doc if isinstance(doc, Mapping) else {}
        page = [h for h in _list(doc.get("entities")) if isinstance(h, Mapping)][:limit]
        seen = [i for i, h in enumerate(page) if h.get("guid") != "-1"]
        headers = [page[i] for i in seen]
        items = [self.shaper.header(h) for h in await self._with_comments(headers)]
        answer: dict[str, Any] = {"entities": items}
        rows = self._select_rows(doc.get("attributes"), limit)
        if rows is not None:
            answer.update(rows)
        # A select pages its rows, any other query its entities.
        key = "rows" if rows is not None else "entities"
        if rows is not None:
            page, seen = answer[key], list(range(len(answer[key])))
        return self._search_page(answer, doc, key, len(page), seen, limit, offset, empty)

    def _search_page(
        self,
        answer: dict[str, Any],
        doc: Mapping[str, Any],
        key: str,
        read: int,
        seen: list[int],
        limit: int,
        offset: int,
        empty: str,
    ) -> str:
        """``answer`` as a page of a search, of which Atlas answered ``read`` items; those of
        ``answer[key]`` stood at ``seen`` among them, the others are hidden from the caller."""
        hidden = read - len(answer[key])
        if hidden:
            answer["not_readable"] = hidden
        if read >= limit:
            answer["next_offset"] = offset + limit
        approximate = doc.get("approximateCount")
        if isinstance(approximate, int) and not isinstance(approximate, bool) and approximate >= 0:
            answer["approximate_count"] = approximate
            # A short page (entities deleted or hidden from the caller) is not the last one
            # when Atlas counts more.
            if approximate > offset + read and read:
                answer["next_offset"] = offset + limit
        if hidden and not answer[key]:
            answer["hint"] = (
                "what matched is not readable by this caller: say so, and that access is asked of "
                "the administrator of Atlas; no other tool shows it"
            )
        elif not answer[key] and not offset:
            answer["hint"] = empty or (
                "nothing matched: try fewer filters, a wildcard (sales*), another type_name "
                "(list_types), or database to list the tables of a database"
            )
        out = self._page(answer, ("entities", "rows"), key, offset)
        if hidden and "next_offset" in out:  # counted in what Atlas answered, hidden included
            kept = len(_list(out.get(key)))
            out["next_offset"] = offset + (seen[kept] if kept < len(seen) else read)
        return dumps(out)

    async def search_dsl(
        self,
        query: Annotated[
            str,
            _arg(
                'an Atlas DSL query, such as: hive_table where qualifiedName like "sales[.]*" (the '
                "tables of a database: db.name leaves the Iceberg ones out); hive_column "
                'where qualifiedName like "sales[.]orders[.]*" select name, type; hive_table isa '
                'PII; hive_table where governance.domain = "finance" (a business metadata); '
                "end with select count() to count (no min, max, sum, groupby). No limit "
                "or offset clause: give them as arguments"
            ),
        ],
        limit: Annotated[int, _arg(LIMIT, minimum=0)] = 0,
        offset: Annotated[int, _arg(OFFSET, minimum=0)] = 0,
    ) -> str:
        """Run an Atlas DSL query, the catalogue's own query language: read only.

        Answers as search_entities; a "select" answers "columns" and "rows" instead, and
        "count" and "next_offset" follow its rows. A query Atlas cannot parse answers
        invalid_argument: check the type and attribute names with list_types and get_type.
        """
        try:
            text = check_text(query, "query", self.config.dsl_max_chars)
            if _DSL_UNREAD.search(_DSL_QUOTED.sub(" ", text)):
                raise ValueError("a DSL query holds no comment (-- or /*) and closes its quotes")
            if _DSL_PAGE.search(_DSL_QUOTED.sub('""', text)):
                raise ValueError(
                    "give the page with the limit and offset arguments, not as a limit or "
                    "offset clause of the query"
                )
            size, start = self._limit(limit), self._offset(offset)
            note(query=text)
            checked = _with_guid(text)
            doc = await self._dsl(checked or text, size, start)
            if checked:
                return await self._select_answer(text, doc, size, start)
            if checked is None:  # rows nothing asked for, whose entities are unknown
                doc = {k: v for k, v in _mapping(doc).items() if k != "attributes"}
            return await self._search_answer(doc, size, start)
        except AtlasFailed as exc:
            return error_answer(exc, {"unavailable": DSL_FAILED})
        except AtlasBadRequest as exc:
            note(error=exc.atlas_code or "AtlasBadRequest")
            return dumps(
                {
                    "error": "Atlas could not run this DSL query; check its syntax and the "
                    "type and attribute names (list_types, get_type)",
                    "kind": "invalid_argument",
                }
            )
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc)

    async def _select_answer(self, query: str, doc: Any, limit: int, offset: int) -> str:
        """The answer of a ``select`` whose last column is the GUID of each row's entity
        (`_with_guid`): Atlas and Ranger hide the entities a caller may not read, never the rows
        of a select, so that only the rows of entities the caller may read are kept."""
        doc = _mapping(doc)
        attributes = _mapping(doc.get("attributes"))
        names = _list(attributes.get("name"))
        rows = [r for r in _list(attributes.get("values")) if isinstance(r, list) and r][:limit]
        readable = await self._readable(query, [r[-1] for r in rows])
        seen = [i for i, r in enumerate(rows) if r[-1] in readable]
        kept = {"name": names[:-1], "values": [rows[i][:-1] for i in seen]}
        answer = {"entities": [], **(self._select_rows(kept, limit) or {})}
        return self._search_page(answer, doc, "rows", len(rows), seen, limit, offset, "")

    async def _readable(self, query: str, guids: list[Any]) -> set[str]:
        """Those of ``guids``, entities of the type ``query`` reads, that Atlas shows the caller."""
        found = _DSL_TYPE.match(query)
        start = found.group(1) if found else "Asset"
        wanted = [g for g in dict.fromkeys(guids) if isinstance(g, str) and GUID.fullmatch(g)]
        shown: set[str] = set()
        for part in _parts([f'__guid = "{guid}"' for guid in wanted]):
            doc = await self._dsl(f"{start} where {' or '.join(part)}", len(part), 0)
            headers = _list(_mapping(doc).get("entities"))
            shown.update(str(h.get("guid")) for h in headers if isinstance(h, Mapping))
        return shown.intersection(wanted)

    async def get_catalog_overview(self) -> str:
        """How much the catalogue holds, in one call: "entities" (all of them), "tables" and
        "types" (how many of each type), "classifications" (how many entities carry each),
        and "as_of", when Atlas counted them. The counts are of the whole catalogue, whoever
        asks, for the types the caller may read.
        To count what one database holds, use search_dsl with select count()."""
        try:
            doc = await self._get_model("/admin/metrics")
            data = _mapping(_mapping(doc).get("data"))
            entity = _mapping(data.get("entity"))
            if "entityActive" not in entity:
                raise AtlasNotFound("atlas answered no count of its entities")
            types = self._counts(entity.get("entityActive"))
            if not types:  # never told as an empty catalogue: Atlas leaves out the types it hides
                raise AtlasNotFound(NO_COUNT)
            answer: dict[str, Any] = {
                "as_of": iso_time(_mapping(data.get("general")).get("collectionTime")),
                "entities": sum(types.values()),
                "entities_deleted": sum(self._counts(entity.get("entityDeleted")).values()),
                "tables": {t: types.get(t, 0) for t in self.settings.table_types},
            }
            self.shaper.bounded_mapping(answer, "types", types)
            self.shaper.bounded_mapping(
                answer,
                "classifications",
                self._counts(_mapping(data.get("tag")).get("tagEntities")),
            )
            note(rows=1)
            return self._answer(answer)
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc)

    def _counts(self, values: Any) -> dict[str, int]:
        """The counts of a mapping by cleaned name, the largest first, without the zeros."""
        found = {
            self.shaper.name(k): v
            for k, v in _mapping(values).items()
            if isinstance(v, int) and not isinstance(v, bool) and v > 0 and self.shaper.name(k)
        }
        return dict(sorted(found.items(), key=lambda item: (-item[1], item[0])))

    # entity

    async def get_entity(
        self,
        guid: Annotated[
            str, _arg("the GUID of the entity, as a search or another tool answered it")
        ],
        include_relations: Annotated[
            bool, _arg("list the entities it relates to (by name and GUID, bounded)")
        ] = True,
    ) -> str:
        """Read one entity by its GUID.

        Answers its name, type, status, description, owner, "attributes", classifications,
        glossary terms, labels and "relations" (each related entity by name and GUID; follow
        lineage with get_lineage). A list or a mapping cut to its bound counts the rest in
        "<name>_cut"; a text cut is named in "cut".
        """
        try:
            check_guid(guid)
            note(entities=[guid])  # the target, before Atlas is asked: a refusal is traced
            doc = await self._get(
                f"/v2/entity/guid/{segment(guid)}",
                {"minExtInfo": True, "ignoreRelationships": not include_relations},
            )
            return self._entity_answer(await self._with_columns(doc))
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc, HINTS_GUID)

    async def get_entities(
        self,
        guids: Annotated[
            list[str], _arg("the GUIDs of the entities, 50 at most, as other tools answered them")
        ],
    ) -> str:
        """Read several entities by their GUIDs in one call: "entities", each as get_entity
        answers it, without its relations. "not_read" lists the GUIDs Atlas does not hold or the
        caller may not see, "entities_left" those to ask in another call."""
        try:
            if not isinstance(guids, list) or not 1 <= len(guids) <= _BULK:
                raise ValueError(f"guids must be a list of 1 to {_BULK} GUIDs")
            wanted = list(dict.fromkeys(check_guid(g, "each of guids") for g in guids))
            note(entities=wanted)  # the targets, before Atlas is asked: a refusal is traced
            found: dict[str, Mapping[str, Any]] = {}
            missing: set[str] = set()
            waiting = [wanted]
            for _ in range(_ENTITIES_REQUESTS):
                if not waiting:
                    break
                part = waiting.pop(0)
                try:
                    found.update((str(e.get("guid")), e) for e in await self._bulk(part))
                except (AtlasNotFound, AtlasRefused) as exc:
                    if isinstance(exc, AtlasRefused) and exc.atlas_code != OBJECTS_REFUSED:
                        raise  # the account, not one of the entities: never sent again
                    if len(part) == 1:
                        missing.update(part)
                    else:
                        half = len(part) // 2
                        waiting += [part[:half], part[half:]]
            left = {g for part in waiting for g in part}
            served = [g for g in wanted if g in found]
            if not served and not left:
                raise AtlasNotFound("atlas holds none of these entities, or hides them")
            answer: dict[str, Any] = {"entities": [self.shaper.entity(found[g]) for g in served]}
            out = bounded(answer, self._room(wanted), ("entities",))
            if "error" not in out:
                kept = len(out["entities"])
                left.update(served[kept:])
                not_read = [g for g in wanted if g not in found and g not in left]
                if not_read:
                    out["not_read"] = not_read
                if left:
                    out["entities_left"] = [g for g in wanted if g in left]
                note(entities=served[:kept], rows=kept)
            return dumps(out)
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc, HINTS_GUID)

    def _room(self, names: list[str]) -> int:
        """The bytes of an answer that names some of ``names`` once it was cut to fit."""
        return max(self.config.max_result_bytes - size(names) - 64, 1)

    async def _with_columns(self, doc: Any) -> Any:
        """``doc``, an entity's document, with the columns Atlas left out of it. A type may
        define ``columns`` by two relationships, its own and the one it inherits (an
        ``iceberg_table`` that extends ``hive_table``): Atlas then reads one of them, and
        answers an empty list when the columns hang on the other. Each is read by its label;
        when the caller may not read the types that name them, the columns of a table are found
        by their qualified names. A read that fails leaves ``doc`` as it is."""
        entity = _mapping(_mapping(doc).get("entity"))
        relations = _mapping(entity.get("relationshipAttributes"))
        guid, type_name = entity.get("guid"), entity.get("typeName")
        if relations.get("columns") != [] or not isinstance(guid, str):
            return doc
        try:
            try:
                found = await self._columns_by_type(guid, check_type_name(type_name))
            except AtlasRefused:
                found = await self._columns_by_name(entity)
        except (AtlasError, ValueError):
            return doc
        if not found:
            return doc
        refs = [{k: h.get(k) for k in ("guid", "typeName", "displayText")} for h in found]
        return {
            "entity": {**entity, "relationshipAttributes": {**relations, "columns": refs}},
            "referredEntities": {
                **_mapping(_mapping(doc).get("referredEntities")),
                **{h["guid"]: h for h in found},
            },
        }

    async def _columns_by_type(self, guid: str, type_name: str) -> list[Mapping[str, Any]]:
        """The columns of the table ``guid`` by the relationships its type names ``columns``,
        when it has two of them; none otherwise."""
        definition = await self._get_model(f"/v2/types/typedef/name/{segment(type_name)}")
        names = [
            a["relationshipTypeName"]
            for a in _list(_mapping(definition).get("relationshipAttributeDefs"))
            if isinstance(a, Mapping)
            and a.get("name") == "columns"
            and isinstance(a.get("relationshipTypeName"), str)
        ]
        if len(names) < 2:
            return []
        # The type's own relationship first: the inherited one is the one Atlas read.
        names.sort(key=lambda name: not name.startswith(type_name))
        for name in names:
            relationship = _mapping(
                await self._get_model(f"/v2/types/typedef/name/{segment(name)}")
            )
            label = relationship.get("relationshipLabel") or f"r:{name}"
            found = await self._related(guid, str(label))
            if found:
                return found
        return []

    async def _columns_by_name(self, entity: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        """The columns of a table by their qualified names, which no type definition is needed
        for; none for another entity, nor for a table wider than ``_COLUMNS_READ``, whose
        columns would take too many requests."""
        name = _mapping(entity.get("attributes")).get("qualifiedName")
        if (
            entity.get("typeName") not in self.settings.table_types
            or not isinstance(name, str)
            or "@" not in name
            or _DSL_SPECIAL.search(name)
        ):
            return []
        headers = (await self._columns_of({name: entity})).get(name, [])
        if len(headers) > _COLUMNS_READ:
            return []
        read = await self._attributes([h["guid"] for h in headers])
        return [{**h, "attributes": read.get(h["guid"], h.get("attributes"))} for h in headers]

    async def _related(self, guid: str, label: str) -> list[Mapping[str, Any]]:
        """The headers of the active entities joined to ``guid`` by the relationship
        ``label``, without those hidden from the caller."""
        found: list[Mapping[str, Any]] = []
        for offset in range(0, MAX_ITEMS, _COLUMNS_PAGE):
            doc = await self._get(
                "/v2/search/relationship",
                {
                    "guid": guid,
                    "relation": label,
                    "attributes": _COLUMN_ATTRIBUTES,
                    "excludeDeletedEntities": True,
                    "includeClassificationAttributes": True,
                    "limit": _COLUMNS_PAGE,
                    "offset": offset,
                },
            )
            page = _list(_mapping(doc).get("entities"))
            found += [
                h
                for h in page
                if isinstance(h, Mapping) and isinstance(h.get("guid"), str) and h["guid"] != "-1"
            ]
            if len(page) < _COLUMNS_PAGE:
                break
        return found

    def _entity_answer(self, doc: Any, columns: bool = False, column_offset: int = 0) -> str:
        doc = doc if isinstance(doc, Mapping) else {}
        entity = doc.get("entity")
        if not isinstance(entity, Mapping):
            raise AtlasNotFound("atlas answered no entity")
        answer = self.shaper.entity(entity)
        referred = _mapping(doc.get("referredEntities"))
        self._name_references(answer.get("relations"), referred)
        if columns:
            cols = self.shaper.columns(entity, referred)
            if cols:
                answer.setdefault("relations", {}).pop("columns", None)
                answer.get("relations", {}).pop("columns_cut", None)
                if not answer.get("relations"):
                    answer.pop("relations", None)
            else:
                answer["hint"] = NO_COLUMNS
            length = self._slice(answer, "columns", cols, column_offset, "next_column_offset")
            note(entities=[answer["guid"]] if answer.get("guid") else [], rows=1)
            return self._bounded_page(
                answer, ("columns",), (("columns", column_offset, length, "next_column_offset"),)
            )
        if entity.get("typeName") == "hive_db":
            answer["hint"] = DATABASE_TABLES
        elif (
            entity.get("typeName") in self.settings.table_types
            and _mapping(entity.get("relationshipAttributes")).get("columns") == []
        ):
            answer["hint"] = NO_COLUMNS
        note(entities=[answer["guid"]] if answer.get("guid") else [], rows=1)
        return self._answer(answer, ("columns",))

    def _name_references(self, relations: Any, referred: Mapping[str, Any]) -> None:
        """Name the related entities Atlas left unnamed (Atlas 2.3 sends no ``displayText``
        for some relations) from the entities it referred to in the same answer."""
        for value in _mapping(relations).values():
            for ref in value if isinstance(value, list) else [value]:
                if not isinstance(ref, dict) or ref.get("name"):
                    continue
                attributes = _mapping(
                    _mapping(referred.get(ref.get("guid") or "")).get("attributes")
                )
                name = self.shaper.name(attributes.get("name"))
                if name:
                    ref["name"] = name

    async def get_entity_by_name(
        self,
        type_name: Annotated[str, _arg("the entity type, such as hive_table")],
        qualified_name: Annotated[str, _arg("its qualified name, such as sales.orders@primary")],
    ) -> str:
        """Read one entity by its type and qualified name; answers as get_entity. Not
        found: find it with search_entities."""
        try:
            check_type_name(type_name)
            check_text(qualified_name, "qualified_name", MAX_NAME_CHARS)
            note(query=f"{type_name}\n{qualified_name}")  # the target, as its digest
            doc = await self._get(
                f"/v2/entity/uniqueAttribute/type/{segment(type_name)}",
                {"attr:qualifiedName": qualified_name, "minExtInfo": True},
            )
            return self._entity_answer(await self._with_columns(doc))
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc, HINTS_BY_NAME)

    def _cluster(self, catalog: str) -> str:
        """The Atlas cluster of a Trino catalog, or the only one when no catalog is named; else
        ValueError, which tells the catalogs there are."""
        clusters = self.settings.clusters
        if not clusters:
            raise ValueError(
                "no Trino catalog is mapped to an Atlas cluster on this server (ATLAS_CLUSTERS); "
                "use get_entity_by_name with the qualified name"
            )
        known = ", ".join(sorted(clusters))
        if not catalog:
            if len(set(clusters.values())) > 1:
                raise ValueError(f"name the catalog, one of: {known}")
            return next(iter(clusters.values()))
        if catalog not in clusters:
            raise ValueError(
                f"the catalog {catalog!r} is mapped to no Atlas cluster on this server; it has: "
                f"{known}. Take one of them, or leave the catalog out"
            )
        return clusters[catalog]

    def _name_table(self, item: dict[str, Any], asked: str) -> None:
        """Name the table ``item`` as Trino can query it: ``asked`` when it is one of its Trino
        names, else its only one, since a catalog that does not read its type cannot query it.
        One of several catalogs is never chosen for the caller: ``trino_names`` stays."""
        names = _list(item.get("trino_names"))
        if asked in names or len(names) < 2:
            item.pop("trino_names", None)
        item["name"] = names[0] if len(names) == 1 else asked

    async def list_catalog_tables(
        self,
        catalog: Annotated[
            str,
            _arg(
                "a Trino catalog of this server; empty: the tables of the schema whatever their "
                "catalog, Hive and Iceberg together"
            ),
        ] = "",
        schema: Annotated[
            str, _arg("the schema (the Hive database); empty: list the schemas")
        ] = "",
        name_contains: Annotated[str, _arg("keep the names that contain it")] = "",
        limit: Annotated[
            int, _arg("the items of a page; 0: the most the server allows", minimum=0)
        ] = 0,
        offset: Annotated[int, _arg(OFFSET, minimum=0)] = 0,
    ) -> str:
        """List the tables of a Trino schema as the catalogue holds them, Hive and Iceberg, or
        the schemas when no schema is given. Give schema alone for all its tables: a catalog
        keeps those it reads. One call answers "tables", sorted by
        name, each with its Trino name, guid, type, description or comment, owner,
        classifications and terms: no need to open each table. "next_offset" when there are more.
        For their columns, give them to describe_catalog_tables."""
        try:
            if catalog:
                catalog = check_text(catalog, "catalog", MAX_NAME_CHARS).strip().lower()
            cluster = self._cluster(catalog)
            length_, start = (
                self._limit(limit or self.config.search_max_limit),
                self._offset(offset),
            )
            if schema:
                schema = schema.strip().lower()
                if not _DATABASE.fullmatch(schema):
                    raise ValueError(
                        "schema must be the name of a schema: letters, digits, _ and -"
                    )
                key, pattern = "tables", f"{schema}.*@{cluster}"
                types = self.settings.catalog_table_types.get(catalog, self.settings.table_types)
                first = _of_types(types)
            else:
                key, pattern, first = "schemas", f"*@{cluster}", "hive_db where"
            dsl = self._filtered_query(first, [f'qualifiedName like "{pattern}"'], name_contains)
            note(query=dsl)
            doc = await self._dsl(dsl, length_, start)
            page = [h for h in _list(_mapping(doc).get("entities")) if isinstance(h, Mapping)]
            page = page[:length_]
            own = f"{schema}." if schema else ""  # a table of another schema is never named here
            seen = [
                i
                for i, h in enumerate(page)
                if h.get("guid") != "-1"  # hidden: left out
                and str(_mapping(h.get("attributes")).get("qualifiedName")).lower().startswith(own)
            ]
            items = []
            for header in await self._with_comments([page[i] for i in seen]):
                item = self.shaper.header(header)
                for field in ("qualified_name", "status"):
                    item.pop(field, None)
                name = item.get("name", "")
                asked = ".".join(part for part in (catalog, schema, name) if part)
                self._name_table(item, asked)
                items.append(item)
            out = bounded(
                compact({"catalog": catalog}) | {key: items},
                self.config.max_result_bytes - 64,
                (key,),
            )
            if "error" not in out:
                kept = _list(out.get(key))
                out["count"] = len(kept)
                if len(kept) < len(items):
                    out["next_offset"] = start + seen[len(kept)]
                elif len(page) >= length_:
                    out["next_offset"] = start + length_
                if not items and not start:
                    out["hint"] = (
                        "atlas lists nothing here: check the schema by calling this tool without "
                        "one, or the catalog with get_server_info"
                    )
                note(
                    entities=[i["guid"] for i in kept if i.get("guid")],
                    rows=len(kept),
                    truncated="next_offset" in out,
                )
            return dumps(out)
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc)

    async def _dsl_headers(self, start: str, conditions: list[str]) -> list[Mapping[str, Any]]:
        """The headers of the active entities that meet one of ``conditions``, every page of
        them, without those hidden from the caller; none for a type Atlas does not have."""
        dsl = f'{start} where ({" or ".join(conditions)}) and __state = "ACTIVE" orderby name'
        found: list[Mapping[str, Any]] = []
        for offset in range(0, MAX_ITEMS, _COLUMNS_PAGE):
            try:
                doc = await self._dsl(dsl, _COLUMNS_PAGE, offset)
            except AtlasBadRequest:
                break
            page = _list(_mapping(doc).get("entities"))
            found += [
                h
                for h in page
                if isinstance(h, Mapping) and isinstance(h.get("guid"), str) and h["guid"] != "-1"
            ]
            if len(page) < _COLUMNS_PAGE:
                break
        else:  # never a part of the columns passed for the whole
            raise ValueError(f"these tables hold {MAX_ITEMS} columns or more: ask for fewer tables")
        return found

    async def describe_catalog_tables(
        self,
        tables: Annotated[
            list[str],
            _arg(
                "the tables, as schema.table or catalog.schema.table; or their bare names, with "
                "schema. 20 a call: the others come back in tables_left"
            ),
        ],
        catalog: Annotated[str, _arg("their Trino catalog, not needed")] = "",
        schema: Annotated[str, _arg("the schema of bare names")] = "",
    ) -> str:
        """Describe several tables in one call, by their Trino names: "tables", each with its
        guid, type, description, owner, classifications, terms, and its "columns" (name, type,
        description, classifications, terms). "not_found" names those Atlas does not hold,
        "tables_left" those to ask in the next call. For the GUIDs and the partition keys of the
        columns, or a wide table ("columns_cut"), read one with describe_catalog_table."""
        try:
            if not isinstance(tables, list) or not 1 <= len(tables) <= _NAMES:
                raise ValueError(f"tables must be a list of 1 to {_NAMES} names")
            wanted: dict[str, str] = {}  # the Trino name of each table: its qualified name
            for table in tables:
                parts = trino_name_parts(table_name(table, catalog, schema))
                qualified = f"{parts[1]}.{parts[2]}@{self._cluster(parts[0])}"
                if _DSL_SPECIAL.search(qualified):
                    raise ValueError("a table name must hold no quote, backslash, * or ?")
                wanted[".".join(part for part in parts if part)] = qualified
            note(query="\n".join(wanted))  # the targets, as their digest
            asked = list(wanted)[:_TABLES]
            headers = await self._tables_named([wanted[name] for name in asked])
            columns = await self._columns_of(headers)
            answered = [name for name in asked if wanted[name] in headers]
            fit = 0
            guids: list[str] = []
            for name in answered:
                own = [h["guid"] for h in columns.get(wanted[name], [])]
                if len(own) <= _COLUMNS_READ:  # else a table too wide: answered without them
                    if len(guids) + len(own) > _COLUMNS_READ:
                        break
                    guids += own
                fit += 1
            read = await self._attributes(guids)
            items = [
                self._table_item(name, headers[wanted[name]], columns.get(wanted[name], []), read)
                for name in answered[:fit]
            ]
            missing = [name for name in asked if wanted[name] not in headers]
            out = bounded({"tables": items}, self._room(list(wanted)), ("tables",))
            if "error" not in out:
                kept = len(_list(out.get("tables")))
                left = answered[kept:] + list(wanted)[_TABLES:]
                if missing:
                    out["not_found"] = missing
                if left:
                    out["tables_left"] = left
                if any("columns" not in item for item in items[:kept]):
                    out["hint"] = (
                        "a table without columns here may have some: read it with "
                        "describe_catalog_table"
                    )
                note(entities=[i["guid"] for i in items[:kept] if i.get("guid")], rows=kept)
            return dumps(out)
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc)

    async def _tables_named(self, names: list[str]) -> dict[str, Mapping[str, Any]]:
        """The headers of the tables of these qualified names, by qualified name, with their
        comments: one DSL query for each type of ``ATLAS_TABLE_TYPES`` some are left to find."""
        found: dict[str, Mapping[str, Any]] = {}
        for type_name in self.settings.table_types:
            left = [name for name in names if name not in found]
            for part in _parts([f'qualifiedName = "{name}"' for name in left]):
                headers = await self._dsl_headers(type_name, part)
                for header in await self._with_comments(headers):
                    found[str(_mapping(header.get("attributes")).get("qualifiedName"))] = header
        return found

    async def _columns_of(self, tables: Mapping[str, Any]) -> dict[str, list[Mapping[str, Any]]]:
        """The headers of the columns of ``tables``, by the qualified name of their table: found
        by their own qualified names, which hold for every type of table."""
        found: dict[str, list[Mapping[str, Any]]] = {}
        for type_name in _COLUMN_TYPES:
            left = [name for name in tables if name not in found]
            likes = ['qualifiedName like "{}.*@{}"'.format(*name.rsplit("@", 1)) for name in left]
            for part in _parts(likes):
                for header in await self._dsl_headers(type_name, part):
                    name = str(_mapping(header.get("attributes")).get("qualifiedName"))
                    path, _, cluster = name.rpartition("@")
                    table = f"{'.'.join(path.split('.')[:2])}@{cluster}"
                    if table in left:
                        found.setdefault(table, []).append(header)
        return found

    def _table_item(
        self,
        name: str,
        header: Mapping[str, Any],
        columns: list[Mapping[str, Any]],
        read: Mapping[str, Mapping[str, Any]],
    ) -> dict[str, Any]:
        """One table of describe_catalog_tables: its header under its own Trino name, its columns in
        their position, with their attributes ``read`` and without what each repeats (GUID,
        owner, qualified name); a table too wide has only the count of them, ``columns_cut``."""
        item = self.shaper.header(header)
        for field in ("qualified_name", "status"):
            item.pop(field, None)
        self._name_table(item, name)
        if len(columns) > _COLUMNS_READ:
            item["columns_cut"] = len(columns)
            return item
        shaped = []
        pairs = [(h, read.get(h["guid"], _mapping(h.get("attributes")))) for h in columns]
        for head, attributes in sorted(pairs, key=lambda pair: _position(pair[1])):
            told = self.shaper.column({"attributes": attributes}, head, False)
            told.pop("guid", None)
            told.update(
                compact(
                    {
                        "classifications": self.shaper.names(head.get("classificationNames")),
                        "terms": self.shaper.names(head.get("meaningNames")),
                    }
                )
            )
            shaped.append(told)
        self.shaper.bounded_list(item, "columns", shaped)
        return item

    async def describe_catalog_table(
        self,
        table: Annotated[
            str,
            _arg(
                "the table, as schema.table or catalog.schema.table; or its bare name, with schema"
            ),
        ],
        catalog: Annotated[str, _arg("its Trino catalog, not needed")] = "",
        schema: Annotated[str, _arg("the schema (the Trino schema, the Hive database)")] = "",
        column_offset: Annotated[
            int, _arg("the first column to answer, for a table wider than one answer", minimum=0)
        ] = 0,
    ) -> str:
        """Describe a table by its Trino name as the catalogue holds it: description, owner,
        classifications, terms, and its "columns" with their types, descriptions,
        classifications and terms. A wide table answers its columns by pages:
        "next_column_offset" says where the next page starts."""
        try:
            catalog, schema, name = trino_name_parts(table_name(table, catalog, schema))
            target = ".".join(part for part in (catalog, schema, name) if part)
            note(query=target)  # the target, as its digest
            column_offset = self._start(column_offset, "column_offset")
            cluster = self._cluster(catalog)
            qualified = f"{schema}.{name}@{cluster}"
            last = self._table_type.get(catalog)
            types = sorted(self.settings.table_types, key=lambda t: t != last)
            for type_name in types:
                try:
                    doc = await self._get(
                        f"/v2/entity/uniqueAttribute/type/{segment(type_name)}",
                        {"attr:qualifiedName": qualified},
                    )
                except (AtlasNotFound, AtlasBadRequest):
                    continue  # not a table of this type, or a type this Atlas does not have
                self._table_type[catalog] = type_name
                doc = await self._with_columns(doc)
                return self._entity_answer(doc, columns=True, column_offset=column_offset)
            raise AtlasNotFound(
                f"atlas holds no table {qualified!r} of the types "
                f"{', '.join(self.settings.table_types)}, or the caller may not see it"
            )
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc, HINTS_TABLE)

    async def get_entity_classifications(
        self,
        guid: Annotated[
            str, _arg("the GUID of the entity, as a search or another tool answered it")
        ],
    ) -> str:
        """The classifications of one entity (such as PII, with their attributes), and the
        entity each was propagated from when it was."""
        try:
            check_guid(guid)
            note(entities=[guid])  # the target, before Atlas is asked: a refusal is traced
            doc = await self._get(f"/v2/entity/guid/{segment(guid)}/classifications")
            raw = doc.get("list") if isinstance(doc, Mapping) else doc
            items = [
                self.shaper.classification(c, guid)
                for c in (raw if isinstance(raw, list) else [])
                if isinstance(c, Mapping)
            ]
            answer: dict[str, Any] = {"guid": guid}
            self.shaper.bounded_list(answer, "classifications", items)
            answer.setdefault("classifications", [])
            note(entities=[guid], rows=len(answer["classifications"]))
            return self._answer(answer, ("classifications",))
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc)

    async def get_entity_audit(
        self,
        guid: Annotated[
            str, _arg("the GUID of the entity, as a search or another tool answered it")
        ],
        count: Annotated[int, _arg("the events at most; 0: the server's default", minimum=0)] = 0,
    ) -> str:
        """The latest changes of one entity, newest first: when, by whom, which action
        (created, updated, classification added...)."""
        try:
            check_guid(guid)
            note(entities=[guid])  # the target, before Atlas is asked: a refusal is traced
            wanted = check_range(
                count or self.config.audit_events,
                "count",
                1,
                self.config.audit_events_max,
            )
            doc = await self._get(f"/v2/entity/{segment(guid)}/audit", {"count": wanted})
            events = []
            for event in (doc if isinstance(doc, list) else [])[:wanted]:
                if not isinstance(event, Mapping):
                    continue
                cut: list[str] = []
                events.append(
                    compact(
                        {
                            "time": iso_time(event.get("timestamp")),
                            "user": self.shaper.name(event.get("user")),
                            "action": self.shaper.name(event.get("action")),
                            "details": self.shaper.text(event.get("details"), "details", cut),
                            "cut": cut,
                        }
                    )
                )
            note(entities=[guid], rows=len(events))
            return self._answer({"guid": guid, "events": events}, ("events",))
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc)

    # lineage

    async def get_lineage(
        self,
        guid: Annotated[
            str, _arg("the GUID of the entity, as a search or another tool answered it")
        ],
        direction: Annotated[
            Literal["INPUT", "OUTPUT", "BOTH"],
            _arg("INPUT: where its data comes from; OUTPUT: where it goes; BOTH"),
        ] = "BOTH",
        depth: Annotated[int, _arg("the hops at most; 0: the server's default", minimum=0)] = 0,
    ) -> str:
        """The lineage of one entity: the "entities" met, nearest first, and the "edges"
        between them (from, to), the processes that move the data included. Past the bound,
        the farthest entities are cut and counted in "entities_cut"."""
        try:
            check_guid(guid)
            note(entities=[guid])  # the target, before Atlas is asked: a refusal is traced
            if direction not in ("INPUT", "OUTPUT", "BOTH"):
                raise ValueError("direction must be INPUT, OUTPUT or BOTH")
            hops = check_range(
                depth or self.config.lineage_depth,
                "depth",
                1,
                self.config.lineage_max_depth,
            )
            doc = await self._get(
                f"/v2/lineage/{segment(guid)}", {"direction": direction, "depth": hops}
            )
            return self._lineage_answer(guid, direction, hops, doc)
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc, HINTS_GUID)

    def _lineage_answer(self, guid: str, direction: str, depth: int, doc: Any) -> str:
        doc = doc if isinstance(doc, Mapping) else {}
        nodes = doc.get("guidEntityMap")
        nodes = nodes if isinstance(nodes, Mapping) else {}
        cap = self.config.lineage_max_entities
        order = _nearest_first(guid, nodes, _list(doc.get("relations")))
        kept = order[:cap]
        keep = set(kept)
        entities = [self.shaper.header(nodes[g]) for g in kept if isinstance(nodes[g], Mapping)]
        edges = []
        for relation in _list(doc.get("relations")):
            if not isinstance(relation, Mapping):
                continue
            source, target = relation.get("fromEntityId"), relation.get("toEntityId")
            if isinstance(source, str) and isinstance(target, str):
                if source in keep and target in keep:
                    edges.append({"from": self.shaper.name(source), "to": self.shaper.name(target)})
        answer: dict[str, Any] = {
            "guid": guid,
            "direction": direction,
            "depth": depth,
            "entities": entities,
            "edges": edges,
        }
        if len(order) > cap:
            answer["entities_cut"] = len(order) - cap
            answer["truncated"], answer["truncated_reason"] = True, "limit"
        return dumps(self._page(answer, ("edges", "entities"), "entities", None))

    # glossary

    def _glossary(self, glossary: Mapping[str, Any]) -> dict[str, Any]:
        """What a glossary is, without its terms: name, description, language and usage."""
        cut: list[str] = []
        return compact(
            {
                "guid": self.shaper.name(glossary.get("guid")),
                "name": self.shaper.name(glossary.get("name")),
                "qualified_name": self.shaper.qualified(glossary.get("qualifiedName")),
                "description": self.shaper.text(
                    glossary.get("shortDescription") or glossary.get("longDescription"),
                    "description",
                    cut,
                ),
                "language": self.shaper.name(glossary.get("language")),
                "usage": self.shaper.text(glossary.get("usage"), "usage", cut),
                "cut": cut,
            }
        )

    async def _headers(self, guid: str, kind: str, key: str, offset: int) -> list[dict[str, Any]]:
        """A page of the glossary's ``kind`` (``terms`` or ``categories``) by name and GUID,
        as Atlas pages it, sorted by name: one more than a page, to tell whether more follow."""
        doc = await self._get(
            f"/v2/glossary/{segment(guid)}/{kind}/headers",
            {"limit": self.shaper.max_relations + 1, "offset": offset, "sort": "ASC"},
        )
        return [
            compact(
                {
                    "guid": self.shaper.name(h.get(key)),
                    "name": self.shaper.name(h.get("displayText")),
                }
            )
            for h in _list(doc)
            if isinstance(h, Mapping)
        ]

    async def list_glossaries(
        self,
        limit: Annotated[int, _arg(LIMIT, minimum=0)] = 0,
        offset: Annotated[int, _arg(OFFSET, minimum=0)] = 0,
    ) -> str:
        """The business glossaries of the catalogue: name, description and how many terms
        each holds; "next_offset" when there may be more. Read one with get_glossary."""
        try:
            wanted = self._limit(limit)
            doc = await self._get(
                "/v2/glossary", {"limit": wanted, "offset": self._offset(offset), "sort": "ASC"}
            )
            items = [
                {**self._glossary(g), "term_count": len(_list(g.get("terms")))}
                for g in (doc if isinstance(doc, list) else [])
                if isinstance(g, Mapping)
            ][:wanted]
            answer: dict[str, Any] = {"glossaries": items}
            if len(items) >= wanted:
                answer["next_offset"] = offset + wanted
            return dumps(self._page(answer, ("glossaries",), "glossaries", offset))
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc)

    async def get_glossary(
        self,
        guid: Annotated[str, _arg("the GUID of the glossary, as list_glossaries answers it")],
        offset: Annotated[
            int, _arg("the first term and category to answer, for a large glossary", minimum=0)
        ] = 0,
    ) -> str:
        """One glossary by its GUID, with its "terms" and "categories" (by name and GUID,
        sorted by name), by pages: "next_offset" says where the next page starts. Read a term
        with get_term."""
        try:
            check_guid(guid)
            note(entities=[guid])  # the target, before Atlas is asked: a refusal is traced
            offset = self._start(offset)
            # The glossary itself as an entity, without its relations: the glossary's own
            # answer holds every term, however many. Its terms and categories come by pages.
            doc = await self._get(
                f"/v2/entity/guid/{segment(guid)}",
                {"minExtInfo": True, "ignoreRelationships": True},
            )
            entity = _mapping(_mapping(doc).get("entity"))
            if entity.get("typeName") != "AtlasGlossary":
                raise AtlasNotFound("atlas holds no glossary of this GUID")
            answer = self._glossary(
                {**_mapping(entity.get("attributes")), "guid": entity.get("guid")}
            )
            page = self.shaper.max_relations
            terms = await self._headers(guid, "terms", "termGuid", offset)
            categories = await self._headers(guid, "categories", "categoryGuid", offset)
            for key, items in (("terms", terms), ("categories", categories)):
                if items[:page]:
                    answer[key] = items[:page]
            if len(terms) > page or len(categories) > page:
                answer["next_offset"] = offset + page
            length = len(answer.get("terms", []))
            note(entities=[guid], rows=length)
            return self._bounded_page(
                answer, ("terms", "categories"), (("terms", offset, length, "next_offset"),)
            )
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc)

    async def get_term(
        self,
        guid: Annotated[str, _arg("the GUID of the term, as get_glossary answers it")],
        offset: Annotated[
            int, _arg("the first assigned entity to answer, for a term used widely", minimum=0)
        ] = 0,
    ) -> str:
        """One glossary term by its GUID: definition, examples, abbreviation, its glossary,
        its related terms (synonyms, see also, is a...), and the "assigned_entities" it is
        assigned to, by pages ("next_offset")."""
        try:
            check_guid(guid)
            note(entities=[guid])  # the target, before Atlas is asked: a refusal is traced
            offset = self._start(offset)
            doc = await self._get(f"/v2/glossary/term/{segment(guid)}")
            if not isinstance(doc, Mapping):
                raise AtlasNotFound("atlas answered no term")
            cut: list[str] = []
            shaper = self.shaper
            anchor = _mapping(doc.get("anchor"))
            answer = compact(
                {
                    "guid": shaper.name(doc.get("guid")),
                    "name": shaper.name(doc.get("name")),
                    "qualified_name": shaper.qualified(doc.get("qualifiedName")),
                    "glossary": shaper.name(anchor.get("displayText")),
                    "glossary_guid": shaper.name(anchor.get("glossaryGuid")),
                    "short_description": shaper.text(
                        doc.get("shortDescription"), "short_description", cut
                    ),
                    "long_description": shaper.text(
                        doc.get("longDescription"), "long_description", cut
                    ),
                    "abbreviation": shaper.name(doc.get("abbreviation")),
                    "usage": shaper.text(doc.get("usage"), "usage", cut),
                    "examples": [
                        shaper.text(e, "examples", cut)
                        for e in _list(doc.get("examples"))[: shaper.max_relations]
                    ],
                    "status": shaper.name(
                        (doc.get("additionalAttributes") or {}).get("status")
                        if isinstance(doc.get("additionalAttributes"), Mapping)
                        else ""
                    ),
                }
            )
            related: dict[str, Any] = {}
            for key in (
                "synonyms",
                "antonyms",
                "preferredTerms",
                "preferredToTerms",
                "replacementTerms",
                "replacedBy",
                "translationTerms",
                "translatedTerms",
                "isA",
                "classifies",
                "validValues",
                "validValuesFor",
                "seeAlso",
            ):
                terms = [
                    compact(
                        {
                            "guid": shaper.name(t.get("termGuid")),
                            "name": shaper.name(t.get("displayText")),
                        }
                    )
                    for t in _list(doc.get(key))
                    if isinstance(t, Mapping)
                ]
                shaper.bounded_list(related, key, terms)
            if related:
                answer["related_terms"] = related
            shaper.bounded_list(
                answer,
                "categories",
                (
                    compact(
                        {
                            "guid": shaper.name(c.get("categoryGuid")),
                            "name": shaper.name(c.get("displayText")),
                        }
                    )
                    for c in _list(doc.get("categories"))
                    if isinstance(c, Mapping)
                ),
            )
            assigned = [
                shaper.reference(e)
                for e in _list(doc.get("assignedEntities"))
                if isinstance(e, Mapping)
            ]
            length = self._slice(answer, "assigned_entities", assigned, offset, "next_offset")
            if cut:
                answer["cut"] = sorted(set(cut))
            note(entities=[guid], rows=1)
            return self._bounded_page(
                answer,
                ("assigned_entities",),
                (("assigned_entities", offset, length, "next_offset"),),
            )
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc)

    # types

    async def list_types(
        self,
        category: Annotated[
            Literal[
                "entity", "classification", "enum", "struct", "relationship", "business_metadata"
            ],
            _arg("the category of type definitions"),
        ] = "entity",
        name_contains: Annotated[str, _arg("keep the names that contain it, case ignored")] = "",
        offset: Annotated[int, _arg("the first name to answer", minimum=0)] = 0,
    ) -> str:
        """The names of the type definitions of one category: entity types (hive_table,
        kafka_topic...), classifications (PII...), enums, structs, relationships, business
        metadata, sorted, by pages ("next_offset"). Read one with get_type."""
        try:
            if category not in TYPE_CATEGORIES:
                raise ValueError(f"category must be one of {', '.join(TYPE_CATEGORIES)}")
            if name_contains:
                check_text(name_contains, "name_contains", 256)
            offset = self._start(offset)
            doc = await self._get_model("/v2/types/typedefs/headers", {"type": category})
            wanted = name_contains.lower()
            names = sorted(
                {
                    n
                    for n in (
                        self.shaper.name(h.get("name"))
                        for h in (doc if isinstance(doc, list) else [])
                        if isinstance(h, Mapping)
                        and str(h.get("category", category.upper())).lower() == category
                    )
                    if n and wanted in n.lower()
                }
            )
            answer: dict[str, Any] = {"category": category}
            length = self._slice(answer, "types", names, offset, "next_offset")
            answer.setdefault("types", [])
            if "types_cut" in answer:
                answer["truncated"], answer["truncated_reason"] = True, "limit"
                if not name_contains:
                    answer["hint"] = "name_contains narrows the list to the names you look for"
            if doc == []:
                answer["hint"] = NO_TYPES
            note(rows=len(answer["types"]), truncated="types_cut" in answer)
            return self._bounded_page(
                answer, ("types",), (("types", offset, length, "next_offset"),)
            )
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc)

    async def get_type(
        self, name: Annotated[str, _arg("the name of the type, such as hive_table or PII")]
    ) -> str:
        """One type definition by name: its category, description, super and sub types,
        attributes (name, type, cardinality, optional, unique), and for a classification
        the entity types it applies to, for an enum its values."""
        try:
            check_type_name(name, "name")
            doc = await self._get_model(f"/v2/types/typedef/name/{segment(name)}")
            if not isinstance(doc, Mapping):
                raise AtlasNotFound("atlas answered no type")
            shaper, cut = self.shaper, list[str]()
            answer = compact(
                {
                    "name": shaper.name(doc.get("name")),
                    "category": shaper.name(doc.get("category")).lower(),
                    "description": shaper.text(doc.get("description"), "description", cut),
                    "service_type": shaper.name(doc.get("serviceType")),
                    "version": shaper.name(doc.get("typeVersion")),
                    "super_types": shaper.names(doc.get("superTypes")),
                    "sub_types": shaper.names(doc.get("subTypes")),
                    "entity_types": shaper.names(doc.get("entityTypes")),
                    "values": [
                        shaper.name(e.get("value"))
                        for e in _list(doc.get("elementDefs"))
                        if isinstance(e, Mapping) and shaper.name(e.get("value"))
                    ],
                }
            )
            for key, source in (
                ("attributes", "attributeDefs"),
                ("relationship_attributes", "relationshipAttributeDefs"),
            ):
                shaper.bounded_list(
                    answer,
                    key,
                    (
                        self._attribute_def(a)
                        for a in _list(doc.get(source))
                        if isinstance(a, Mapping)
                    ),
                )
            for end in ("endDef1", "endDef2"):
                if isinstance(doc.get(end), Mapping):
                    answer[end] = compact(
                        {
                            "type": shaper.name(doc[end].get("type")),
                            "name": shaper.name(doc[end].get("name")),
                            "cardinality": shaper.name(doc[end].get("cardinality")),
                        }
                    )
            if cut:
                answer["cut"] = cut
            note(rows=1)
            return self._answer(answer, ("attributes", "relationship_attributes"))
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc, HINTS_TYPE)

    def _attribute_def(self, attribute: Mapping[str, Any]) -> dict[str, Any]:
        """An attribute of a type definition: its names cleaned, its flags as booleans."""
        return compact(
            {
                f: (
                    attribute[f]
                    if isinstance(attribute[f], bool)
                    else self.shaper.name(attribute[f])
                )
                for f in _ATTRIBUTE_FIELDS
                if f in attribute
            }
        )

    def _select_rows(self, attributes: Any, limit: int) -> Optional[dict[str, Any]]:
        """The ``columns`` and ``rows`` of a DSL ``select``, cut to ``limit`` rows; None when
        the answer has none. Every column name is cleaned as a name, every cell as an
        attribute's value (`Shaper.scalar`: a text cleaned and cut, named in ``cut`` by its
        column; a mapping left out as null): what a query selects is catalogue text."""
        if not isinstance(attributes, Mapping):
            return None
        names, values = attributes.get("name"), attributes.get("values")
        if not isinstance(names, list) or not isinstance(values, list):
            return None
        columns = [self.shaper.name(n) if isinstance(n, str) else str(n) for n in names]
        cut: list[str] = []
        rows = [
            [
                self.shaper.scalar(cell, f"rows.{columns[i] if i < len(columns) else i}", cut)
                for i, cell in enumerate(row)
            ]
            for row in [row for row in values if isinstance(row, list)][:limit]
        ]
        out: dict[str, Any] = {"columns": columns, "rows": rows}
        if cut:
            out["cut"] = sorted(set(cut))
        return out

    # relationship

    async def get_relationship(
        self,
        guid: Annotated[str, _arg("the GUID of the relationship")],
    ) -> str:
        """One relationship by its GUID: its type, status, the two entities it joins and its
        attributes."""
        try:
            check_guid(guid)
            note(entities=[guid])  # the target, before Atlas is asked: a refusal is traced
            doc = await self._get(f"/v2/relationship/guid/{segment(guid)}", {"extendedInfo": False})
            relationship = doc.get("relationship") if isinstance(doc, Mapping) else None
            if not isinstance(relationship, Mapping):
                raise AtlasNotFound("atlas answered no relationship")
            shaper, cut = self.shaper, list[str]()
            attributes = shaper.scalars(relationship.get("attributes"), "", cut)
            answer = compact(
                {
                    "guid": shaper.name(relationship.get("guid")),
                    "type": shaper.name(relationship.get("typeName")),
                    "status": shaper.name(relationship.get("status")),
                    "label": shaper.name(relationship.get("label")),
                    "end1": shaper.reference(relationship.get("end1") or {}),
                    "end2": shaper.reference(relationship.get("end2") or {}),
                    "attributes": attributes,
                    "cut": cut,
                }
            )
            note(entities=[guid], rows=1)
            return self._answer(answer)
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc)

    # admin

    async def get_server_info(self) -> str:
        """The Atlas server's version, and how this MCP server reads it (identity mode, the
        Trino catalogs it maps), so that an agent knows which features to expect."""
        try:
            doc = await self._get_model("/admin/version")
            doc = doc if isinstance(doc, Mapping) else {}
            answer = compact(
                {
                    "atlas_version": self.shaper.name(doc.get("Version")),
                    "atlas_name": self.shaper.name(doc.get("Name")),
                    "identity_mode": self.settings.identity_mode,
                    "trino_catalogs": sorted(self.settings.clusters),
                    "table_types": list(self.settings.table_types),
                }
            )
            note(rows=1)
            return self._answer(answer)
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc)


# The tools in the order the server registers them, with their titles.
TITLES: dict[str, str] = {
    "search_entities": "Search the Atlas catalogue",
    "search_dsl": "Run an Atlas DSL query",
    "get_catalog_overview": "Count what the catalogue holds",
    "get_entity": "Read an Atlas entity",
    "get_entities": "Read several Atlas entities",
    "get_entity_by_name": "Read an Atlas entity by name",
    "list_catalog_tables": "List the tables of a schema from the catalogue",
    "describe_catalog_table": "Describe a table from the catalogue",
    "describe_catalog_tables": "Describe several tables from the catalogue",
    "get_entity_classifications": "Read an entity's classifications",
    "get_entity_audit": "Read an entity's change history",
    "get_lineage": "Read an entity's lineage",
    "list_glossaries": "List the business glossaries",
    "get_glossary": "Read a glossary",
    "get_term": "Read a glossary term",
    "list_types": "List the type definitions",
    "get_type": "Read a type definition",
    "get_relationship": "Read a relationship",
    "get_server_info": "Read the Atlas version",
}


def _with_guid(dsl: str) -> Optional[str]:
    """``dsl`` with the GUID of each entity as the last column of its ``select``; None when it
    has no select, empty when it counts only. ValueError for a select no row of which could be
    checked."""
    bare = _DSL_QUOTED.sub(lambda found: '"' * len(found.group(0)), dsl)
    select = _DSL_SELECT.search(bare)
    if select is None:
        return None
    if _DSL_AGGREGATE.search(bare):
        raise ValueError(SELECT_REFUSED)
    if _DSL_COUNT.fullmatch(select.group(1)):
        return ""
    end = select.start(1) + len(select.group(1).rstrip())
    return f"{dsl[:end]}, __guid{dsl[end:]}"


def _literal(dsl: str) -> str:
    """``dsl`` with only ``*`` and ``?`` left as wildcards in its ``like`` patterns. Atlas runs a
    pattern as a regular expression, where a dot is any character: ``sales.*`` would also find
    the tables of ``sales2`` and ``sales_old``. In brackets a character is itself, on every Atlas;
    a backslash is not read alike by all."""

    def pattern(found: re.Match[str]) -> str:
        like, quoted = found.group(1), found.group(2)
        if not like:
            return found.group(0)
        return like + _DSL_REGEX.sub(lambda m: m.group(1) or f"[{m.group(2)}]", quoted)

    return _DSL_LIKE.sub(pattern, dsl)


def _encoded(dsl: str) -> str:
    """``dsl`` as Atlas reads it once decoded: it decodes a DSL query a second time, and fails on
    a bare percent sign. The accents of such a query are encoded with it, since the decoder of
    some versions cuts them to one byte; any other query is sent as it is."""
    if "%" not in dsl:
        return dsl
    return "".join(c if c.isascii() and c != "%" else quote(c, safe="") for c in dsl)


def _equals(value: str) -> str:
    """The DSL comparison to ``value``, which holds no double quote and no backslash. Atlas drops
    the apostrophes of a value it compares, and ``d'affaires`` would equal nothing: such a value
    is asked as a pattern, any one character where it holds an apostrophe or a wildcard."""
    if "'" in value:
        return f'like "{_NOT_PLAIN.sub("?", value)}"'
    return f'= "{value}"'


def _nearest_first(root: str, nodes: Mapping[str, Any], relations: list[Any]) -> list[str]:
    """The GUIDs of ``nodes``, breadth first from ``root`` along ``relations`` either way,
    so that a cut keeps the nearest entities; the nodes no relation reaches come last, in
    Atlas's order."""
    near: dict[str, list[str]] = {}
    for relation in relations:
        if not isinstance(relation, Mapping):
            continue
        source, target = relation.get("fromEntityId"), relation.get("toEntityId")
        if isinstance(source, str) and isinstance(target, str):
            near.setdefault(source, []).append(target)
            near.setdefault(target, []).append(source)
    order = [root] if root in nodes else []
    seen = set(order)
    for current in order:  # grows as it is read: a breadth-first walk
        for other in near.get(current, []):
            if other in nodes and other not in seen:
                seen.add(other)
                order.append(other)
    return order + [g for g in nodes if g not in seen]


def _utc(value: Any) -> str:
    """A date or a time an agent wrote, in ISO 8601, as a DSL query compares it: in UTC, which
    is also what a time without an offset is."""
    try:
        moment = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=dt.timezone.utc)
        moment = moment.astimezone(dt.timezone.utc)
    except (AttributeError, TypeError, ValueError, OverflowError):
        raise ValueError(
            "modified_after must be a date, 2026-01-31, or a time, 2026-01-31T08:00:00Z"
        ) from None
    return f"{moment.replace(tzinfo=None).isoformat(timespec='milliseconds')}Z"


def _blank(value: Any) -> bool:
    """Whether an attribute says nothing: absent, or a text of spaces."""
    return value is None or (isinstance(value, str) and not value.strip())


def _of_types(types: Sequence[str], isa: str = "") -> str:
    """The start of a DSL query of the entities of exactly these table types, whether one of
    them extends another or not: an Iceberg type may stand apart from ``hive_table``."""
    names = " or ".join(f'__typeName = "{name}"' for name in types)
    return f"Asset{isa} where ({names}) and"


def _parts(conditions: list[str], limit: int = 2000) -> list[list[str]]:
    """``conditions`` in parts of ``limit`` characters or so, each one DSL query whose URL
    stays short."""
    parts: list[list[str]] = []
    length = limit
    for condition in conditions:
        if length + len(condition) > limit:
            parts.append([])
            length = 0
        parts[-1].append(condition)
        length += len(condition)
    return parts


def _position(attributes: Mapping[str, Any]) -> tuple[bool, int]:
    """Where a column stands in its table, those without a position last."""
    value = attributes.get("position")
    if isinstance(value, int) and not isinstance(value, bool):
        return (False, value)
    return (True, 0)


def _list(value: Any) -> list[Any]:
    """``value`` when Atlas answered a list there, else nothing: a field of another shape is
    ignored, never iterated."""
    return value if isinstance(value, list) else []


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def register_tools(registrar: Registrar, tools: AtlasTools) -> list[str]:
    """Register every built-in tool on ``registrar``; returns their names, in order."""
    for name, title in TITLES.items():
        fn: Callable[..., Any] = getattr(tools, name)
        registrar.tool(title)(_function(fn))
    return list(TITLES)


def _function(method: Callable[..., Any]) -> Callable[..., Any]:
    """``method`` as a plain function of its own arguments, with its name, docstring and
    signature, so that the SDK builds the tool's schema from it and the docstring each tool
    gets (`Registrar.tool`) stays its own."""
    import functools
    import inspect

    @functools.wraps(method)
    async def tool(*args: Any, **kwargs: Any) -> Any:
        return await method(*args, **kwargs)

    tool.__signature__ = inspect.signature(method, eval_str=True)  # type: ignore[attr-defined]
    del tool.__wrapped__  # type: ignore[attr-defined]
    return tool
