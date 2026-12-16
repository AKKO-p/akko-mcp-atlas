"""The built-in tools: fifteen reads of Atlas, none that writes.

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

import re
from collections.abc import Mapping
from typing import Any, Callable, Literal, Optional

from .atlas.client import AtlasClient, Credentials, segment
from .atlas.errors import AtlasBadRequest, AtlasNotFound
from .atlas.identity import CallIdentity
from .audit import note
from .config import Config
from .shaping import Shaper, compact, iso_time
from .tooling import Registrar, bounded, dumps, error_answer

# An Atlas GUID: a UUID as Atlas makes them, or another short identifier of letters,
# digits, - and _.
GUID = re.compile(r"[A-Za-z0-9_-]{1,64}")
# A type, classification, glossary or attribute name.
TYPE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,254}")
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
# The fields of a type definition's attribute an answer keeps.
_ATTRIBUTE_FIELDS = ("name", "typeName", "cardinality", "isOptional", "isUnique", "isIndexable")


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
    store them; ValueError for anything else."""
    if not isinstance(name, str) or len(name) > MAX_NAME_CHARS:
        raise ValueError("table must be a Trino name, catalog.schema.table")
    parts = name.strip().lower().split(".")
    if (
        len(parts) != 3
        or not all(parts)
        or any(any(ord(c) < 33 or ord(c) == 127 or c in '@"`' for c in p) for p in parts)
    ):
        raise ValueError(
            "table must be a Trino name, catalog.schema.table: three names without a space, "
            "a quote, an @ or a dot inside one"
        )
    return parts[0], parts[1], parts[2]


class AtlasTools:
    """The tools, over one Atlas client, one identity mode and the server's bounds."""

    def __init__(self, client: AtlasClient, identity: CallIdentity, config: Config) -> None:
        """Hold what every call needs."""
        self.client = client
        self.identity = identity
        self.config = config
        self.settings = client.settings
        self.shaper = Shaper(config.text_chars, config.max_relations, self.trino_names)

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
        )

    async def _get(self, path: str, params: Optional[Mapping[str, Any]] = None) -> Any:
        credentials: Credentials = await self.identity.credentials()
        return await self.client.get(path, params, credentials=credentials)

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

    # search

    async def search_entities(
        self,
        query: str = "",
        type_name: str = "",
        classification: str = "",
        term: str = "",
        limit: int = 0,
        offset: int = 0,
        include_deleted: bool = False,
    ) -> str:
        """Find entities (tables, columns, databases, processes...) in the Atlas catalogue.

        Give one or more of: query, free text matched against names and descriptions
        ("customer", "sales_*"); type_name, an entity type such as hive_table, hive_column,
        hive_db, iceberg_table, kafka_topic (subtypes included); classification, such as
        PII; term, a glossary term as term@glossary. Results come by pages of limit (0: the
        server's default), from offset; "approximate_count" is Atlas's estimate of all
        matches, and "next_offset" is set when there may be more.
        """
        try:
            if not (query or type_name or classification or term):
                raise ValueError("give a query, a type_name, a classification or a term")
            params: dict[str, Any] = {
                "limit": self._limit(limit),
                "offset": self._offset(offset),
                "excludeDeletedEntities": not include_deleted,
            }
            if query:
                params["query"] = check_text(query, "query", self.config.query_max_chars)
            if type_name:
                params["typeName"] = check_type_name(type_name)
            if classification:
                params["classification"] = check_type_name(classification, "classification")
            if term:
                params["termName"] = check_text(term, "term", MAX_NAME_CHARS)
            note(query="\n".join(f"{k}={v}" for k, v in params.items()))
            doc = await self._get("/v2/search/basic", params)
            return self._search_answer(doc, params["limit"], params["offset"])
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc)

    def _search_answer(self, doc: Any, limit: int, offset: int) -> str:
        doc = doc if isinstance(doc, Mapping) else {}
        headers = doc.get("entities")
        items = (
            [self.shaper.header(h) for h in headers if isinstance(h, Mapping)]
            if isinstance(headers, list)
            else []
        )
        answer: dict[str, Any] = {"entities": items[:limit]}
        rows = self._select_rows(doc.get("attributes"), limit)
        if rows is not None:
            answer.update(rows)
        # A select pages its rows, any other query its entities.
        key = "rows" if rows is not None else "entities"
        if len(answer[key]) >= limit:
            answer["next_offset"] = offset + limit
        if isinstance(doc.get("approximateCount"), int) and doc["approximateCount"] >= 0:
            answer["approximate_count"] = doc["approximateCount"]
        return dumps(self._page(answer, ("entities", "rows"), key, offset))

    async def search_dsl(self, query: str, limit: int = 0, offset: int = 0) -> str:
        """Run an Atlas DSL query, the catalogue's own query language: read only.

        Examples: hive_table where name = "sales"; hive_column where table.name = "sales"
        select name, type; hive_table isa PII; hive_db where name like "fin*". Results come
        by pages of limit (0: the server's default), from offset; a "select" answers "columns"
        and "rows".
        """
        try:
            text = check_text(query, "query", self.config.dsl_max_chars)
            size, start = self._limit(limit), self._offset(offset)
            note(query=text)
            doc = await self._get("/v2/search/dsl", {"query": text, "limit": size, "offset": start})
            return self._search_answer(doc, size, start)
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

    # entity

    async def get_entity(self, guid: str, include_relations: bool = True) -> str:
        """Read one entity by its GUID: name, type, status, description, owner, attributes,
        classifications, glossary terms, labels and, with include_relations, the entities it
        relates to (by name and GUID, bounded)."""
        try:
            check_guid(guid)
            doc = await self._get(
                f"/v2/entity/guid/{segment(guid)}",
                {"minExtInfo": True, "ignoreRelationships": not include_relations},
            )
            return self._entity_answer(doc)
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc)

    def _entity_answer(self, doc: Any, columns: bool = False) -> str:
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
                self.shaper.bounded_list(answer, "columns", cols)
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

    async def get_entity_by_name(self, type_name: str, qualified_name: str) -> str:
        """Read one entity by its type and qualified name, such as hive_table and
        sales.orders@primary; as get_entity."""
        try:
            check_type_name(type_name)
            check_text(qualified_name, "qualified_name", MAX_NAME_CHARS)
            doc = await self._get(
                f"/v2/entity/uniqueAttribute/type/{segment(type_name)}",
                {"attr:qualifiedName": qualified_name, "minExtInfo": True},
            )
            return self._entity_answer(doc)
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc)

    async def describe_catalog_table(self, table: str) -> str:
        """Describe a table by its Trino name, catalog.schema.table, as the catalogue holds
        it: description, owner, classifications, terms, and its columns with their types,
        descriptions, classifications and terms. Use the same full names as the Trino
        server's tools."""
        try:
            catalog, schema, name = trino_name_parts(table)
            cluster = self.settings.clusters.get(catalog)
            if cluster is None:
                raise ValueError(
                    f"the catalog {catalog!r} is mapped to no Atlas cluster on this server "
                    "(ATLAS_CLUSTERS); use get_entity_by_name with the qualified name"
                )
            qualified = f"{schema}.{name}@{cluster}"
            for type_name in self.settings.table_types:
                try:
                    doc = await self._get(
                        f"/v2/entity/uniqueAttribute/type/{segment(type_name)}",
                        {"attr:qualifiedName": qualified},
                    )
                except (AtlasNotFound, AtlasBadRequest):
                    continue  # not a table of this type, or a type this Atlas does not have
                return self._entity_answer(doc, columns=True)
            raise AtlasNotFound(
                f"atlas holds no table {qualified!r} of the types "
                f"{', '.join(self.settings.table_types)}, or the caller may not see it"
            )
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc)

    async def get_entity_classifications(self, guid: str) -> str:
        """The classifications of one entity (such as PII, with their attributes), and the
        entity each was propagated from when it was."""
        try:
            check_guid(guid)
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

    async def get_entity_audit(self, guid: str, count: int = 0) -> str:
        """The latest changes of one entity: when, by whom, which action (created, updated,
        classification added...), newest first; count events at most (0: the server's default)."""
        try:
            check_guid(guid)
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
        guid: str,
        direction: Literal["INPUT", "OUTPUT", "BOTH"] = "BOTH",
        depth: int = 0,
    ) -> str:
        """The lineage of one entity: where its data comes from (INPUT), where it goes
        (OUTPUT) or both, up to depth hops (0: the server's default). Answers the entities met
        and the edges between them (from, to), including the processes that move the data."""
        try:
            check_guid(guid)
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
            return error_answer(exc)

    def _lineage_answer(self, guid: str, direction: str, depth: int, doc: Any) -> str:
        doc = doc if isinstance(doc, Mapping) else {}
        nodes = doc.get("guidEntityMap")
        nodes = nodes if isinstance(nodes, Mapping) else {}
        cap = self.config.lineage_max_entities
        order = [guid] if guid in nodes else []
        order += [g for g in nodes if g != guid]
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

    def _glossary(self, glossary: Mapping[str, Any], with_terms: bool) -> dict[str, Any]:
        cut: list[str] = []
        out = compact(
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
        terms = [
            compact(
                {
                    "guid": self.shaper.name(t.get("termGuid")),
                    "name": self.shaper.name(t.get("displayText")),
                }
            )
            for t in _list(glossary.get("terms"))
            if isinstance(t, Mapping)
        ]
        categories = [
            compact(
                {
                    "guid": self.shaper.name(c.get("categoryGuid")),
                    "name": self.shaper.name(c.get("displayText")),
                }
            )
            for c in _list(glossary.get("categories"))
            if isinstance(c, Mapping)
        ]
        if with_terms:
            self.shaper.bounded_list(out, "terms", terms)
            self.shaper.bounded_list(out, "categories", categories)
        else:
            out["term_count"] = len(terms)
        return out

    async def list_glossaries(self, limit: int = 0, offset: int = 0) -> str:
        """The business glossaries of the catalogue: name, description and how many terms
        each holds. Read one with get_glossary."""
        try:
            wanted = self._limit(limit)
            doc = await self._get(
                "/v2/glossary", {"limit": wanted, "offset": self._offset(offset), "sort": "ASC"}
            )
            items = [
                self._glossary(g, False)
                for g in (doc if isinstance(doc, list) else [])
                if isinstance(g, Mapping)
            ][:wanted]
            answer: dict[str, Any] = {"glossaries": items}
            if len(items) >= wanted:
                answer["next_offset"] = offset + wanted
            return dumps(self._page(answer, ("glossaries",), "glossaries", offset))
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc)

    async def get_glossary(self, guid: str) -> str:
        """One glossary by its GUID, with its terms and categories (by name and GUID)."""
        try:
            check_guid(guid)
            doc = await self._get(f"/v2/glossary/{segment(guid)}")
            if not isinstance(doc, Mapping):
                raise AtlasNotFound("atlas answered no glossary")
            answer = self._glossary(doc, True)
            note(entities=[guid], rows=len(answer.get("terms", [])))
            return self._answer(answer, ("terms", "categories"))
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc)

    async def get_term(self, guid: str) -> str:
        """One glossary term by its GUID: definition, examples, abbreviation, its glossary,
        its related terms (synonyms, see also, is a...), and the entities it is assigned to."""
        try:
            check_guid(guid)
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
            shaper.bounded_list(
                answer,
                "assigned_entities",
                (
                    shaper.reference(e)
                    for e in _list(doc.get("assignedEntities"))
                    if isinstance(e, Mapping)
                ),
            )
            if cut:
                answer["cut"] = sorted(set(cut))
            note(entities=[guid], rows=1)
            return self._answer(answer, ("assigned_entities",))
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc)

    # types

    async def list_types(
        self,
        category: Literal[
            "entity", "classification", "enum", "struct", "relationship", "business_metadata"
        ] = "entity",
        name_contains: str = "",
    ) -> str:
        """The type definitions of the catalogue by category: entity types (hive_table,
        kafka_topic...), classifications (PII...), enums, structs, relationships, business
        metadata. name_contains keeps the names that contain it (case ignored)."""
        try:
            if category not in TYPE_CATEGORIES:
                raise ValueError(f"category must be one of {', '.join(TYPE_CATEGORIES)}")
            if name_contains:
                check_text(name_contains, "name_contains", 256)
            doc = await self._get("/v2/types/typedefs/headers", {"type": category})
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
            self.shaper.bounded_list(answer, "types", names)
            answer.setdefault("types", [])
            if "types_cut" in answer:
                answer["truncated"], answer["truncated_reason"] = True, "limit"
            note(rows=len(answer["types"]), truncated="types_cut" in answer)
            return self._answer(answer, ("types",))
        except Exception as exc:  # a failure is an answer the agent can act on, never a crash
            return error_answer(exc)

    async def get_type(self, name: str) -> str:
        """One type definition by name: its category, description, super and sub types,
        attributes (name, type, cardinality, optional, unique), and for a classification
        the entity types it applies to, for an enum its values."""
        try:
            check_type_name(name, "name")
            doc = await self._get(f"/v2/types/typedef/name/{segment(name)}")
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
            return error_answer(exc)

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

    async def get_relationship(self, guid: str) -> str:
        """One relationship by its GUID: its type, status, the two entities it joins and its
        attributes."""
        try:
            check_guid(guid)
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
            doc = await self._get("/admin/version")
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
    "get_entity": "Read an Atlas entity",
    "get_entity_by_name": "Read an Atlas entity by name",
    "describe_catalog_table": "Describe a table from the catalogue",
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
