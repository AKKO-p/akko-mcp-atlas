"""Secrets from a file: read again on rotation, a bad rotation keeps the last good value,
and no message or log holds the secret."""

import logging
import os

import pytest

from akko_mcp_atlas.atlas.secrets import FileSecret, secret_setting


def _rewrite(path, data: bytes) -> None:
    """Write ``data`` and move the file's time forward, so the change is seen whatever the
    clock's resolution."""
    before = os.stat(path).st_mtime_ns if path.exists() else 0
    path.write_bytes(data)
    os.utime(path, ns=(before + 10_000_000, before + 10_000_000))


def test_a_secret_file_is_read_once_until_it_changes(tmp_path, monkeypatch):
    """An unchanged file is not read again; a rotated one is."""
    path = tmp_path / "pw"
    path.write_text("  first\n")
    secret = FileSecret(str(path), "ATLAS_PASSWORD_FILE")
    assert secret.value() == "first"
    opened = []
    real_open = open
    monkeypatch.setattr("builtins.open", lambda *a, **k: opened.append(a[0]) or real_open(*a, **k))
    assert secret.value() == "first" and opened == []
    _rewrite(path, b"second")
    assert secret.value() == "second" and opened == [str(path)]


def test_a_rotation_to_an_empty_file_keeps_the_last_value(tmp_path, caplog):
    """A half-written rotation never empties the secret; the log names the setting and the
    path, never the value."""
    path = tmp_path / "pw"
    path.write_text("good-secret")
    secret = FileSecret(str(path), "ATLAS_PASSWORD_FILE")
    assert secret.value() == "good-secret"
    with caplog.at_level(logging.WARNING):
        _rewrite(path, b"   \n")
        assert secret.value() == "good-secret"
        assert secret.value() == "good-secret"  # said once, not on every read
    (record,) = caplog.records
    assert "ATLAS_PASSWORD_FILE" in record.getMessage() and "is empty" in record.getMessage()
    assert "good-secret" not in caplog.text


def test_an_undecodable_rotation_keeps_the_last_value(tmp_path, caplog):
    """Bytes that are not UTF-8 after a good read keep the good value."""
    path = tmp_path / "pw"
    path.write_text("good-secret")
    secret = FileSecret(str(path))
    secret.value()
    with caplog.at_level(logging.WARNING):
        _rewrite(path, b"\xff\xfe\xfa bad")
        assert secret.value() == "good-secret"
    assert "secret file" in caplog.text and "cannot be decoded" in caplog.text


def test_an_undecodable_first_read_raises_without_the_text(tmp_path):
    """No good value to keep: the failure is raised, and holds no byte of the file."""
    path = tmp_path / "pw"
    path.write_bytes(b"\xff\xfe secret-bytes")
    with pytest.raises(UnicodeError) as raised:
        FileSecret(str(path)).value()
    assert "secret-bytes" not in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__


def test_a_missing_file_raises_oserror(tmp_path):
    """A secret that cannot be read is not taken as empty; the error names the setting,
    never the path (it may reach an agent)."""
    with pytest.raises(OSError) as raised:
        FileSecret(str(tmp_path / "gone"), "ATLAS_PASSWORD_FILE").value()
    assert "ATLAS_PASSWORD_FILE" in str(raised.value) and "gone" not in str(raised.value)


def test_a_file_gone_for_a_while_keeps_the_last_value(tmp_path, caplog):
    """A mounted secret between two versions: the last good value is served, one warning
    is logged, and the new value is read when the file is back."""
    path = tmp_path / "pw"
    path.write_text("one", encoding="utf-8")
    secret = FileSecret(str(path), "ATLAS_PASSWORD_FILE")
    assert secret.value() == "one"
    path.unlink()
    with caplog.at_level(logging.WARNING):
        assert secret.value() == "one" and secret.value() == "one"
    assert len([r for r in caplog.records if "cannot be read" in r.getMessage()]) == 1
    path.write_text("two", encoding="utf-8")
    assert secret.value() == "two"


def test_the_stamp_changes_with_the_file_and_never_holds_the_secret(tmp_path):
    """The stamp tells a rotation apart, without the secret."""
    path = tmp_path / "pw"
    path.write_text("stamp-secret")
    secret = FileSecret(str(path))
    first = secret.stamp()
    assert first == secret.stamp() and "stamp-secret" not in first
    _rewrite(path, b"another-secret, longer")
    second = secret.stamp()
    assert second != first
    path.unlink()
    assert secret.stamp() == "missing"


def test_secret_setting_without_a_file_is_the_plain_variable():
    """No ``_FILE``: the variable itself, or empty."""
    assert secret_setting({"ATLAS_PASSWORD": "pw"}, "ATLAS_PASSWORD") == "pw"
    assert secret_setting({}, "ATLAS_PASSWORD") == ""
    assert secret_setting({"ATLAS_PASSWORD_FILE": ""}, "ATLAS_PASSWORD") == ""


def test_secret_setting_with_a_file_follows_it(tmp_path):
    """``_FILE`` wins over the variable and is read again on rotation."""
    path = tmp_path / "pw"
    path.write_text("from-file")
    got = secret_setting(
        {"ATLAS_PASSWORD": "inline", "ATLAS_PASSWORD_FILE": str(path)}, "ATLAS_PASSWORD"
    )
    assert isinstance(got, FileSecret) and got.value() == "from-file"


@pytest.mark.parametrize(
    ("content", "says"),
    [
        (None, r"ATLAS_PASSWORD_FILE: cannot read .* \((FileNotFoundError|OSError)\)"),
        (b"\xff\xfe secret-bytes", r"ATLAS_PASSWORD_FILE: cannot read .* \(UnicodeError\)"),
        (b"  \n", "ATLAS_PASSWORD_FILE: the file is empty"),
    ],
)
def test_secret_setting_refuses_a_file_it_cannot_use(tmp_path, content, says):
    """A secret file that cannot be read, decoded or is empty refuses the start; the
    message names the type of the failure, never the content."""
    path = tmp_path / "pw"
    if content is not None:
        path.write_bytes(content)
    with pytest.raises(ValueError, match=says) as raised:
        secret_setting({"ATLAS_PASSWORD_FILE": str(path)}, "ATLAS_PASSWORD")
    assert "secret-bytes" not in str(raised.value)
