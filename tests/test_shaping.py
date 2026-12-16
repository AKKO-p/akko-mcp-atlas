"""What an agent receives of Atlas's documents: compact, cleaned of invisible characters,
every text and every list bounded."""

from akko_mcp_atlas.shaping import Shaper, compact, iso_time
from akko_mcp_atlas.text import NAME_CHARS


def shaper(text_chars=10, max_relations=2, trino=None):
    return Shaper(text_chars, max_relations, trino)


def test_an_atlas_time_is_iso_8601_in_utc_with_milliseconds():
    """Milliseconds since the epoch, an int or a float."""
    assert iso_time(1700000000123) == "2023-11-14T22:13:20.123Z"
    assert iso_time(0.0) == "1970-01-01T00:00:00.000Z"


def test_anything_else_than_a_time_is_empty():
    """A boolean, a text, None, and a number no date holds."""
    for value in (True, "1700000000000", None, [], 10**30, float("nan"), float("inf")):
        assert iso_time(value) == "", value


def test_compact_drops_the_empty_fields_but_keeps_false_and_zero():
    """None, "", [] and {} go; False and 0 stay."""
    assert compact({"a": None, "b": "", "c": [], "d": {}, "e": False, "f": 0, "g": "x"}) == {
        "e": False,
        "f": 0,
        "g": "x",
    }


def test_a_text_is_cleaned_cut_and_named_in_cut():
    """Invisible characters removed, then cut; anything but text is empty."""
    cut = []
    s = shaper(text_chars=4)
    assert s.text("a​b‮c", "f", cut) == "abc" and cut == []
    assert s.text("abcdef", "g", cut) == "abcd" and cut == ["g"]
    assert s.text(5, "h", cut) == "" and cut == ["g"]


def test_a_name_too_long_is_dropped_never_cut():
    """Past NAME_CHARS a name is empty; a non-text is empty."""
    assert Shaper.name("p​ii") == "pii"
    assert Shaper.name("n" * (NAME_CHARS + 1)) == ""
    assert Shaper.name(None) == ""


def test_names_keep_the_names_of_a_list():
    """Empty or non-text names dropped; a non-list answers none."""
    assert shaper().names(["a", "", 5, "b"]) == ["a", "b"]
    assert shaper().names("ab") == []


def test_a_scalar_is_kept_as_an_answer_keeps_it():
    """A text cleaned, a number or boolean as it is, a reference by name, a list bounded
    and named in cut, a mapping left out."""
    s = shaper(text_chars=3, max_relations=2)
    cut = []
    assert s.scalar("abcd", "t", cut) == "abc"
    assert s.scalar(4.5, "n", cut) == 4.5 and s.scalar(False, "b", cut) is False
    assert s.scalar({"guid": "g", "typeName": "t"}, "r", cut) == {"guid": "g", "type": "t"}
    assert s.scalar(["a", "", None, {"x": 1}], "l", cut) == ["a"]
    assert s.scalar([1, 2, 3], "m", cut) == [1, 2]
    assert s.scalar({"x": 1}, "s", cut) is None
    assert cut == ["t", "l", "m"], "a list longer than the bound is named"


def test_a_reference_says_its_status_only_when_it_is_not_active():
    """GUID, type, name, qualified name; status and relationship status when not active."""
    s = shaper()
    assert s.reference(
        {
            "guid": "g",
            "typeName": "hive_table",
            "displayText": "t",
            "uniqueAttributes": {"qualifiedName": "s.t@cm"},
            "status": "ACTIVE",
            "relationshipStatus": "ACTIVE",
        }
    ) == {"guid": "g", "type": "hive_table", "name": "t", "qualified_name": "s.t@cm"}
    assert s.reference(
        {"guid": "g", "entityStatus": "DELETED", "relationshipStatus": "DELETED"}
    ) == {"guid": "g", "status": "DELETED", "relationship_status": "DELETED"}
    assert s.reference({"guid": "g", "uniqueAttributes": "odd"}) == {"guid": "g"}


def test_a_header_prefers_the_user_description_and_names_its_trino_name():
    """userDescription before description; the name from the attributes, else the display
    text; the Trino names from the mapping given."""
    calls = []

    def trino(type_name, qualified):
        calls.append((type_name, qualified))
        return ["hive.s.t"]

    s = shaper(trino=trino)
    out = s.header(
        {
            "guid": "g",
            "typeName": "hive_table",
            "displayText": "shown",
            "status": "ACTIVE",
            "attributes": {
                "qualifiedName": "s.t@cm",
                "userDescription": "mine",
                "description": "theirs",
                "owner": "o",
            },
            "classificationNames": ["PII"],
            "meaningNames": ["Customer"],
            "labels": ["gold"],
        }
    )
    assert out == {
        "guid": "g",
        "type": "hive_table",
        "name": "shown",
        "qualified_name": "s.t@cm",
        "status": "ACTIVE",
        "description": "mine",
        "owner": "o",
        "classifications": ["PII"],
        "terms": ["Customer"],
        "labels": ["gold"],
        "trino_names": ["hive.s.t"],
    }
    assert calls == [("hive_table", "s.t@cm")]
    assert s.header({"attributes": "odd"}) == {}, "no qualified name: no Trino name asked"
    assert calls == [("hive_table", "s.t@cm")]


def test_a_header_of_a_long_description_says_it_was_cut():
    """The description cut is named in cut."""
    out = shaper(text_chars=2).header({"attributes": {"description": "abc"}})
    assert out == {"description": "ab", "cut": ["description"]}


def test_without_a_mapping_no_trino_name_is_given():
    """A shaper without trino_names answers none."""
    assert shaper().trino_names("hive_table", "s.t@cm") == []


def test_scalars_keep_the_values_by_cleaned_name():
    """A name too long is left out, a mapping value left out, a text cut and named with its
    prefix; a non-object answers none."""
    s = shaper(text_chars=2)
    cut = []
    long_key = "k" * (NAME_CHARS + 1)
    assert s.scalars({"a​": "xyz", long_key: 1, "m": {"x": 1}, "n": 0}, "p.", cut) == {
        "a": "xy",
        "n": 0,
    }
    assert cut == ["p.a"]  # by its cleaned name: no hidden character reaches cut
    assert s.scalars(["x"], "", cut) == {}


def test_a_classification_says_whence_it_was_propagated():
    """Its own entity: no propagated_from; another entity: named; a deleted entity: its
    status; long attributes cut."""
    s = shaper(text_chars=2)
    assert s.classification({"typeName": "PII", "entityGuid": "g"}, "g") == {"name": "PII"}
    assert s.classification(
        {
            "typeName": "PII",
            "entityGuid": "db",
            "entityStatus": "DELETED",
            "attributes": {"level": "high"},
        },
        "g",
    ) == {
        "name": "PII",
        "propagated_from": "db",
        "attributes": {"level": "hi"},
        "status": "DELETED",
        "cut": ["classification.level"],
    }
    assert s.classification({"typeName": "X", "entityStatus": "ACTIVE"}, "g") == {"name": "X"}


def test_a_bounded_list_keeps_max_relations_and_counts_the_others():
    """Nothing when empty; the others counted in <key>_cut."""
    out = {}
    s = shaper(max_relations=2)
    s.bounded_list(out, "a", [])
    assert out == {}
    s.bounded_list(out, "b", iter([1, 2]))
    assert out == {"b": [1, 2]}
    s.bounded_list(out, "c", [1, 2, 3, 4])
    assert out["c"] == [1, 2] and out["c_cut"] == 2


def test_an_entity_keeps_its_scalars_relations_metadata_and_cuts():
    """Named attributes at the top, a relation that is a list of references bounded, a
    scalar under its name once, business metadata and custom attributes cleaned, cut texts
    named once each, sorted."""
    s = shaper(text_chars=3, max_relations=1)
    long_key = "k" * (NAME_CHARS + 1)
    entity = {
        "guid": "g",
        "typeName": "t",
        "version": "3",
        "attributes": {
            "name": "n",
            "qualifiedName": "q",
            "description": "abcdef",
            long_key: "x",
            "empty": "",
            "none": [],
            "struct": {"a": 1},
            "size": 7,
            "inputs": [{"guid": "a", "typeName": "x"}, {"guid": "b", "typeName": "x"}],
            "notes": ["abcd"],
        },
        "relationshipAttributes": {
            "size": 9,
            "db": {"guid": "d", "typeName": "db"},
            "inputs": [],
            "meanings": [{"guid": "m", "displayText": "M"}],
        },
        "classifications": [{"typeName": "A", "entityGuid": "g"}, "odd"],
        "meanings": [{"termGuid": "t1", "displayText": "T"}],
        "businessAttributes": {
            "Gov": {"steward": "longer", "obj": {"x": 1}},
            "Empty": {"obj": {"x": 1}},
            long_key: {"a": "b"},
        },
        "customAttributes": {"team": "abcdef", long_key: "x"},
    }
    out = s.entity(entity)
    assert out == {
        "guid": "g",
        "type": "t",
        "name": "n",
        "qualified_name": "q",
        "description": "abc",
        "attributes": {"size": 7, "notes": ["abc"]},
        "relations": {
            "inputs": [{"guid": "a", "type": "x"}],
            "inputs_cut": 1,
            "db": {"guid": "d", "type": "db"},
            "meanings": [{"guid": "m", "name": "M"}],
        },
        "classifications": [{"name": "A"}],
        "classifications_cut": 1,
        "terms": [{"guid": "t1", "name": "T"}],
        "business_metadata": {"Gov": {"steward": "lon"}},
        "custom_attributes": {"team": "abc"},
        "cut": ["business.Gov.steward", "custom.team", "description", "notes"],
    }


def test_an_entity_of_nothing_answers_nothing():
    """No field at all: an empty answer, no metadata."""
    assert shaper().entity({"businessAttributes": {"G": {}}, "customAttributes": "odd"}) == {}


def test_the_columns_of_a_table_come_in_their_position_partitions_last():
    """Position orders the columns, the order of the references otherwise (a boolean is no
    position); partition keys come after; a deleted relation or a deleted column is left
    out; a column not referred is named from its reference."""
    s = shaper(text_chars=50, max_relations=5)
    referred = {
        "c1": {"attributes": {"name": "b", "type": "int", "position": 1}},
        "c2": {"attributes": {"name": "a", "data_type": "string", "position": 0}},
        "c3": {"status": "DELETED", "attributes": {"name": "gone"}},
        "c4": {"attributes": {"name": "x", "position": True, "comment": "the x"}},
        "p1": {
            "attributes": {"name": "day", "type": "date", "userDescription": "mine"},
            "classifications": [{"typeName": "PII", "entityGuid": "other"}],
            "meanings": [{"displayText": "Day"}, {"displayText": ""}],
        },
    }
    entity = {
        "relationshipAttributes": {
            "columns": [
                {"guid": "c1"},
                {"guid": "c2"},
                {"guid": "c3"},
                {"guid": "c9", "relationshipStatus": "DELETED"},
                {"guid": "c4"},
                {"guid": "c5", "displayText": "unreferred"},
                "odd",
            ],
        },
        "attributes": {"partitionKeys": [{"guid": "p1"}]},
    }
    out = s.columns(entity, referred)
    assert out == [
        {"name": "a", "type": "string", "guid": "c2"},
        {"name": "b", "type": "int", "guid": "c1"},
        {"name": "x", "description": "the x", "guid": "c4"},
        {"name": "unreferred", "guid": "c5"},
        {},
        {
            "name": "day",
            "type": "date",
            "description": "mine",
            "guid": "p1",
            "partition_key": True,
            "classifications": [{"name": "PII", "propagated_from": "other"}],
            "terms": ["Day"],
        },
    ]


def test_a_column_description_cut_is_said():
    """A long comment cut, named in the column's cut."""
    s = shaper(text_chars=2)
    out = s.column({"attributes": {"comment": "abc"}}, {"guid": "c"}, False)
    assert out == {"description": "ab", "guid": "c", "cut": ["description"]}
