"""What an agent receives of Atlas's answers: compact, cleaned and bounded.

Atlas answers documents made for its own UI: every attribute of an entity, the full entities
it refers to, internal fields. An agent needs a few of them, and every byte it reads costs.
`Shaper` keeps what describes an object (its name, type, status, description, owner,
classifications, glossary terms, scalar attributes and the objects it relates to, by name),
drops what is empty, and bounds every list (``MCP_MAX_RELATIONS``, counted in
``<name>_cut``) and every text (``MCP_TEXT_CHARS``, named in ``cut``).

Every text Atlas holds is untrusted: a description is written by anyone who may edit the
catalogue, and an agent reads it. Control, format and separator characters are removed
(newline and tab kept: `akko_mcp_atlas.text`), so that no hidden instruction, bidirectional
override or zero-width text reaches the agent unseen; a name longer than ``NAME_CHARS`` is
dropped whole, never cut.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping
from typing import Any

from .text import clean_name, clean_text

# The attributes an entity's answer names at its top level, not among its attributes.
_NAMED = ("qualifiedName", "name", "description", "owner", "userDescription")
# Atlas's own fields of an object reference, of which a reference keeps these.
_STATUS_ACTIVE = "ACTIVE"
_JSON_SCALARS = (str, int, float, bool)


def _object(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _items(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _is_reference(value: Any) -> bool:
    """Whether ``value`` is an Atlas object reference (AtlasObjectId, AtlasRelatedObjectId)."""
    return (
        isinstance(value, Mapping)
        and isinstance(value.get("guid"), str)
        and ("typeName" in value or "displayText" in value or "uniqueAttributes" in value)
    )


def iso_time(value: Any) -> str:
    """An Atlas time (milliseconds since the epoch) in ISO 8601, UTC; empty for anything
    else."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return ""
    try:
        moment = dt.datetime.fromtimestamp(value / 1000, tz=dt.timezone.utc)
    except (OverflowError, OSError, ValueError):
        return ""
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def compact(fields: Mapping[str, Any]) -> dict[str, Any]:
    """``fields`` without the empty ones (None, empty text, list or mapping); False and 0
    are kept."""
    return {k: v for k, v in fields.items() if v is not None and v != "" and v != [] and v != {}}


class Shaper:
    """Turns Atlas's documents into an agent's answers, within ``text_chars`` characters a
    text and ``max_relations`` objects a list; ``trino_names`` gives the Trino names of a
    table entity (empty when none is mapped)."""

    def __init__(
        self,
        text_chars: int,
        max_relations: int,
        trino_names: Any = None,
    ) -> None:
        """Hold the bounds."""
        self.text_chars = text_chars
        self.max_relations = max_relations
        self._trino_names = trino_names

    # Texts and names.

    def text(self, value: Any, field: str, cut: list[str]) -> str:
        """A text Atlas holds, cleaned and cut to ``text_chars``; ``field`` is added to
        ``cut`` when it was cut. Anything but text is empty."""
        if not isinstance(value, str):
            return ""
        cleaned, was_cut = clean_text(value, self.text_chars)
        if was_cut:
            cut.append(field)
        return cleaned

    @staticmethod
    def name(value: Any) -> str:
        """A name Atlas holds, cleaned; dropped when too long or not text."""
        return clean_name(value) if isinstance(value, str) else ""

    def names(self, values: Any) -> list[str]:
        """The names of a list, cleaned, the empty ones dropped."""
        return [n for n in (self.name(v) for v in _items(values)) if n]

    def scalar(self, value: Any, field: str, cut: list[str]) -> Any:
        """An attribute's value as an answer keeps it: a text cleaned and cut, a number or a
        boolean as it is, a list of those bounded, a reference by name; anything else (a
        mapping, a struct) is left out (None)."""
        if isinstance(value, str):
            return self.text(value, field, cut)
        if isinstance(value, _JSON_SCALARS):
            return value
        if _is_reference(value):
            return self.reference(value)
        if isinstance(value, list):
            kept = [self.scalar(v, field, cut) for v in value[: self.max_relations]]
            if len(value) > self.max_relations:
                cut.append(field)
            return [v for v in kept if v is not None and v != ""]
        return None

    # Object references and headers.

    def reference(self, ref: Mapping[str, Any]) -> dict[str, Any]:
        """An object reference: its GUID, type, name and qualified name, and its status when
        it is not active."""
        unique = _object(ref.get("uniqueAttributes"))
        status = ref.get("entityStatus") or ref.get("status")
        return compact(
            {
                "guid": self.name(ref.get("guid")),
                "type": self.name(ref.get("typeName")),
                "name": self.name(ref.get("displayText")),
                "qualified_name": self.name(unique.get("qualifiedName")),
                "status": self.name(status) if status and status != _STATUS_ACTIVE else "",
                "relationship_status": self.name(ref.get("relationshipStatus"))
                if ref.get("relationshipStatus") not in (None, _STATUS_ACTIVE)
                else "",
            }
        )

    def header(self, header: Mapping[str, Any]) -> dict[str, Any]:
        """An entity header (a search's or a lineage's): what names and describes it."""
        attributes = _object(header.get("attributes"))
        cut: list[str] = []
        qualified = self.name(attributes.get("qualifiedName"))
        out = compact(
            {
                "guid": self.name(header.get("guid")),
                "type": self.name(header.get("typeName")),
                "name": self.name(attributes.get("name")) or self.name(header.get("displayText")),
                "qualified_name": qualified,
                "status": self.name(header.get("status")),
                "description": self.text(
                    attributes.get("userDescription") or attributes.get("description"),
                    "description",
                    cut,
                ),
                "owner": self.name(attributes.get("owner")),
                "classifications": self.names(header.get("classificationNames")),
                "terms": self.names(header.get("meaningNames")),
                "labels": self.names(header.get("labels")),
                "trino_names": self.trino_names(header.get("typeName"), qualified),
                "cut": cut,
            }
        )
        return out

    def trino_names(self, type_name: Any, qualified_name: str) -> list[str]:
        """The Trino names of a table entity, ``catalog.schema.table``, by ``ATLAS_CLUSTERS``."""
        if self._trino_names is None or not qualified_name:
            return []
        names: list[str] = self._trino_names(type_name, qualified_name)
        return names

    def scalars(self, values: Any, prefix: str, cut: list[str]) -> dict[str, Any]:
        """The scalar values of the object ``values``, by cleaned name, each as `scalar`
        keeps it (``prefix`` names them in ``cut``); a name or a value left out, or an empty
        text, is absent."""
        out: dict[str, Any] = {}
        for key, value in _object(values).items():
            name = self.name(key)
            kept = self.scalar(value, f"{prefix}{key}", cut) if name else None
            if kept is not None and kept != "":
                out[name] = kept
        return out

    # Entities.

    def classification(self, item: Mapping[str, Any], guid: str) -> dict[str, Any]:
        """A classification of the entity ``guid``: its name, whether it was propagated from
        another entity (and which), and its attributes."""
        cut: list[str] = []
        attributes = self.scalars(item.get("attributes"), "classification.", cut)
        source = item.get("entityGuid")
        return compact(
            {
                "name": self.name(item.get("typeName")),
                "propagated_from": self.name(source) if source and source != guid else "",
                "attributes": attributes,
                "status": self.name(item.get("entityStatus"))
                if item.get("entityStatus") not in (None, _STATUS_ACTIVE)
                else "",
                "cut": cut,
            }
        )

    def bounded_list(self, out: dict[str, Any], key: str, items: Iterable[Any]) -> None:
        """Put ``items`` in ``out[key]``, at most ``max_relations`` of them, the others
        counted in ``out[key + "_cut"]``; nothing when there is none."""
        listed = list(items)
        if not listed:
            return
        out[key] = listed[: self.max_relations]
        if len(listed) > self.max_relations:
            out[f"{key}_cut"] = len(listed) - self.max_relations

    def entity(self, entity: Mapping[str, Any]) -> dict[str, Any]:
        """An entity: what names and describes it, its scalar attributes, the objects it
        relates to by name (bounded), its classifications, terms and labels."""
        attributes = _object(entity.get("attributes"))
        guid = self.name(entity.get("guid"))
        cut: list[str] = []
        qualified = self.name(attributes.get("qualifiedName"))
        out = compact(
            {
                "guid": guid,
                "type": self.name(entity.get("typeName")),
                "name": self.name(attributes.get("name")),
                "qualified_name": qualified,
                "status": self.name(entity.get("status")),
                "description": self.text(
                    attributes.get("userDescription") or attributes.get("description"),
                    "description",
                    cut,
                ),
                "owner": self.name(attributes.get("owner")),
                "created_by": self.name(entity.get("createdBy")),
                "updated_by": self.name(entity.get("updatedBy")),
                "created": iso_time(entity.get("createTime")),
                "updated": iso_time(entity.get("updateTime")),
                "version": entity.get("version")
                if isinstance(entity.get("version"), int)
                else None,
                "trino_names": self.trino_names(entity.get("typeName"), qualified),
                "labels": self.names(entity.get("labels")),
            }
        )
        scalars: dict[str, Any] = {}
        relations: dict[str, Any] = {}
        for source in (attributes, _object(entity.get("relationshipAttributes"))):
            for key, value in source.items():
                name = self.name(key)
                if not name or name in _NAMED or name in scalars or name in relations:
                    continue
                refs = [v for v in _items(value) if _is_reference(v)]
                if _is_reference(value):
                    relations[name] = self.reference(value)
                elif refs:
                    group: dict[str, Any] = {}
                    self.bounded_list(group, name, (self.reference(r) for r in refs))
                    relations[name] = group[name]
                    if f"{name}_cut" in group:
                        relations[f"{name}_cut"] = group[f"{name}_cut"]
                else:
                    kept = self.scalar(value, name, cut)
                    if kept is not None and kept != "" and kept != []:
                        scalars[name] = kept
        if scalars:
            out["attributes"] = scalars
        if relations:
            out["relations"] = relations
        self.bounded_list(
            out,
            "classifications",
            (self.classification(_object(c), guid) for c in _items(entity.get("classifications"))),
        )
        self.bounded_list(
            out,
            "terms",
            (
                compact(
                    {
                        "guid": self.name(_object(m).get("termGuid")),
                        "name": self.name(_object(m).get("displayText")),
                    }
                )
                for m in _items(entity.get("meanings"))
            ),
        )
        business = {
            self.name(group): self.scalars(values, f"business.{group}.", cut)
            for group, values in _object(entity.get("businessAttributes")).items()
            if self.name(group)
        }
        if any(business.values()):
            out["business_metadata"] = {k: v for k, v in business.items() if v}
        custom = {
            self.name(k): self.text(v, f"custom.{k}", cut)
            for k, v in _object(entity.get("customAttributes")).items()
            if self.name(k)
        }
        if custom:
            out["custom_attributes"] = custom
        if cut:
            out["cut"] = sorted(set(cut))
        return out

    def columns(
        self, entity: Mapping[str, Any], referred: Mapping[str, Any]
    ) -> list[dict[str, Any]]:
        """The columns of a table entity, from its ``columns`` (and ``partitionKeys``) and
        the entities Atlas referred to in its answer, in their position when Atlas gives one;
        a column that is not active is left out."""
        found: list[tuple[int, int, dict[str, Any]]] = []
        relations = _object(entity.get("relationshipAttributes"))
        attributes = _object(entity.get("attributes"))
        for kind in ("columns", "partitionKeys"):
            refs = _items(relations.get(kind)) or _items(attributes.get(kind))
            for order, ref in enumerate(refs):
                ref = _object(ref)
                if ref.get("relationshipStatus", _STATUS_ACTIVE) != _STATUS_ACTIVE:
                    continue
                column = _object(referred.get(str(ref.get("guid") or "")))
                if column and column.get("status", _STATUS_ACTIVE) != _STATUS_ACTIVE:
                    continue
                shaped = self.column(column, ref, kind == "partitionKeys")
                position = _object(column.get("attributes")).get("position")
                rank = (
                    position
                    if isinstance(position, int) and not isinstance(position, bool)
                    else order
                )
                found.append((kind == "partitionKeys", rank, shaped))
        found.sort(key=lambda item: (item[0], item[1]))
        return [shaped for _, _, shaped in found]

    def column(
        self, column: Mapping[str, Any], ref: Mapping[str, Any], partition: bool
    ) -> dict[str, Any]:
        """One column: its name and type, description, classifications and terms; from the
        reference alone when Atlas did not refer to the column's entity."""
        attributes = _object(column.get("attributes"))
        cut: list[str] = []
        guid = self.name(ref.get("guid"))
        return compact(
            {
                "name": self.name(attributes.get("name")) or self.name(ref.get("displayText")),
                "type": self.name(attributes.get("type") or attributes.get("data_type")),
                "description": self.text(
                    attributes.get("userDescription")
                    or attributes.get("description")
                    or attributes.get("comment"),
                    "description",
                    cut,
                ),
                "guid": guid,
                "partition_key": True if partition else None,
                "classifications": [
                    self.classification(_object(c), guid)
                    for c in _items(column.get("classifications"))[: self.max_relations]
                ],
                "terms": [
                    n
                    for n in (
                        self.name(_object(m).get("displayText"))
                        for m in _items(column.get("meanings"))[: self.max_relations]
                    )
                    if n
                ],
                "cut": cut,
            }
        )
