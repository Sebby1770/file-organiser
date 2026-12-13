"""Keep every desktop test's local project database inside its fixture directory."""

import pytest


@pytest.fixture(autouse=True)
def isolated_project_store(tmp_path, monkeypatch):
    monkeypatch.setenv("FILE_ORGANISER_DATA_DIR", str(tmp_path / "app-data"))
