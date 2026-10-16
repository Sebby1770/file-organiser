"""clean and duplicates only ever move files to the Trash, and fail closed."""
from __future__ import annotations

import os
from pathlib import Path
from unittest import mock

import pytest
from rich.console import Console

from file_organiser.clean import clean_folder, find_junk
from file_organiser.cli import main


def _console() -> Console:
    return Console(force_terminal=False, quiet=True)


def _forbid_unlink(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args, **_kwargs):
        raise AssertionError("a user file was about to be permanently deleted")

    monkeypatch.setattr(os, "unlink", refuse)
    monkeypatch.setattr(os, "remove", refuse)
    monkeypatch.setattr(Path, "unlink", refuse)


def test_clean_apply_trashes_never_unlinks(tmp_path: Path, monkeypatch, fake_trash):
    (tmp_path / "junk.tmp").write_bytes(b"tmp")
    (tmp_path / ".DS_Store").write_bytes(b"ds")
    (tmp_path / "empty.txt").write_bytes(b"")
    (tmp_path / "keep.pdf").write_bytes(b"pdf")
    _forbid_unlink(monkeypatch)

    errors: list = []
    moved = clean_folder(tmp_path, _console(), apply=True, errors_out=errors)

    assert moved == 3 and errors == []
    assert sorted(Path(call).name for call in fake_trash.calls) == [
        ".DS_Store",
        "empty.txt",
        "junk.tmp",
    ]
    assert sorted(path.name for path in tmp_path.iterdir()) == ["keep.pdf"]


def test_clean_skips_markers_projects_and_bundles(tmp_path: Path, fake_trash):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_bytes(b"")
    (tmp_path / ".gitkeep").write_bytes(b"")
    (tmp_path / "py.typed").write_bytes(b"")
    (tmp_path / "Icon\r").write_bytes(b"")
    (tmp_path / "poetry.lock").write_bytes(b"")
    (tmp_path / "proj" / ".git").mkdir(parents=True)
    (tmp_path / "proj" / "empty.txt").write_bytes(b"")
    (tmp_path / "proj" / "build.tmp").write_bytes(b"x")
    (tmp_path / "Tool.app" / "Contents").mkdir(parents=True)
    (tmp_path / "Tool.app" / "x.tmp").write_bytes(b"x")
    (tmp_path / "Photos.photoslibrary").mkdir()
    (tmp_path / "Photos.photoslibrary" / ".DS_Store").write_bytes(b"ds")
    (tmp_path / "junk.tmp").write_bytes(b"tmp")
    (tmp_path / ".DS_Store").write_bytes(b"ds")

    found = sorted(path.relative_to(tmp_path).as_posix() for path, _, _ in find_junk(tmp_path))
    assert found == [".DS_Store", "junk.tmp"]

    errors: list = []
    assert clean_folder(tmp_path, _console(), apply=True, errors_out=errors) == 2
    assert errors == []
    assert not (tmp_path / "junk.tmp").exists() and not (tmp_path / ".DS_Store").exists()
    for kept in (
        "pkg/__init__.py",
        ".gitkeep",
        "py.typed",
        "Icon\r",
        "poetry.lock",
        "proj/empty.txt",
        "proj/build.tmp",
        "Tool.app/x.tmp",
        "Photos.photoslibrary/.DS_Store",
    ):
        assert (tmp_path / kept).exists(), kept

    # Pointed straight at a project, clean leaves the whole thing alone.
    assert clean_folder(tmp_path / "proj", _console(), apply=True) == 0
    assert (tmp_path / "proj" / "empty.txt").exists()


def test_clean_refuses_home_without_override(tmp_path: Path, monkeypatch, fake_trash):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    (tmp_path / "junk.tmp").write_bytes(b"tmp")

    assert main(["clean", str(tmp_path), "--apply"]) == 1
    assert main(["clean", str(tmp_path)]) == 1
    assert (tmp_path / "junk.tmp").exists()
    assert fake_trash.calls == []

    assert main(["clean", str(tmp_path), "--apply", "--i-mean-it"]) == 0
    assert not (tmp_path / "junk.tmp").exists()
    assert len(fake_trash.calls) == 1


def test_clean_trash_failure_is_listed_and_exits_one(tmp_path: Path, monkeypatch, fake_trash, capsys):
    (tmp_path / "junk.tmp").write_bytes(b"tmp")
    (tmp_path / "other.tmp").write_bytes(b"tmp")
    _forbid_unlink(monkeypatch)
    fake_trash.fail = True

    assert main(["clean", str(tmp_path), "--apply"]) == 1
    out = capsys.readouterr().out
    assert "could not be moved to the Trash" in out
    assert (tmp_path / "junk.tmp").exists() and (tmp_path / "other.tmp").exists()


def test_clean_skips_a_file_that_changed_before_trashing(tmp_path: Path, fake_trash):
    import file_organiser.clean as clean

    junk = tmp_path / "junk.tmp"
    junk.write_bytes(b"tmp")
    real_scan = clean._scan_junk

    def scan_then_edit(*args, **kwargs):
        entries = real_scan(*args, **kwargs)
        junk.write_bytes(b"the user wrote something important here")
        return entries

    with mock.patch.object(clean, "_scan_junk", scan_then_edit):
        assert clean_folder(tmp_path, _console(), apply=True) == 0
    assert junk.read_bytes().startswith(b"the user")
    assert fake_trash.calls == []


def test_duplicates_delete_uses_trash_and_fails_closed(tmp_path: Path, monkeypatch, fake_trash):
    for name in ("a.txt", "b.txt", "c.txt"):
        (tmp_path / name).write_text("same content", encoding="utf-8")
    _forbid_unlink(monkeypatch)
    args = ["duplicates", str(tmp_path), "--delete-dupes", "--no-cache", "--no-recursive"]

    fake_trash.fail = True
    assert main(args) == 1
    assert sorted(path.name for path in tmp_path.iterdir()) == ["a.txt", "b.txt", "c.txt"]
    assert len(fake_trash.calls) == 1  # stopped at the first refusal

    fake_trash.fail = False
    assert main(args + ["--trash"]) == 0  # --trash is accepted and changes nothing
    assert len(list(tmp_path.iterdir())) == 1
    assert len(fake_trash.calls) == 3


def test_duplicates_skip_files_changed_since_scan(tmp_path: Path, fake_trash):
    import file_organiser.duplicates as duplicates

    keeper = tmp_path / "a.txt"
    extra = tmp_path / "b.txt"
    keeper.write_text("same", encoding="utf-8")
    extra.write_text("same", encoding="utf-8")
    os.utime(keeper, (1000, 1000))  # the oldest copy is the keeper
    real_find = duplicates.find_duplicates

    def find_then_edit(*args, **kwargs):
        groups = real_find(*args, **kwargs)
        extra.write_text("edited after the scan", encoding="utf-8")
        return groups

    with mock.patch.object(duplicates, "find_duplicates", find_then_edit):
        assert main(["duplicates", str(tmp_path), "--delete-dupes", "--no-cache"]) == 0
    assert extra.read_text(encoding="utf-8") == "edited after the scan"
    assert fake_trash.calls == []

    # If the keeper changed, its extras are never trashed.
    extra.write_text("same", encoding="utf-8")

    def find_then_edit_keeper(*args, **kwargs):
        groups = real_find(*args, **kwargs)
        keeper.write_text("keeper edited", encoding="utf-8")
        os.utime(keeper, (1000, 1000))
        return groups

    with mock.patch.object(duplicates, "find_duplicates", find_then_edit_keeper):
        assert main(["duplicates", str(tmp_path), "--delete-dupes", "--no-cache"]) == 0
    assert extra.read_text(encoding="utf-8") == "same"
    assert fake_trash.calls == []


def test_empty_files_are_never_duplicates(tmp_path: Path, fake_trash):
    for package in ("pkg_a", "pkg_b"):
        (tmp_path / package).mkdir()
        (tmp_path / package / "__init__.py").write_bytes(b"")
    (tmp_path / "notes.txt").write_bytes(b"")

    assert main(["duplicates", str(tmp_path), "--delete-dupes", "--no-cache"]) == 0
    assert (tmp_path / "pkg_a" / "__init__.py").exists()
    assert (tmp_path / "pkg_b" / "__init__.py").exists()
    assert fake_trash.calls == []
