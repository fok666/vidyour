"""Project BPM over the projects router: create default, manual PATCH bounds and server-owned keys."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.projects import create_projects_router
from app.db import Database

BPM_RANGE_DETAIL = {"detail": "BPM must be between 30 and 300"}


@pytest.fixture
def database(tmp_path: Path) -> Database:
    db_path = tmp_path / "vidyour.db"
    db = Database(lambda: sqlite3.connect(db_path, check_same_thread=False))
    db.init_db()
    return db


@pytest.fixture
def client(database: Database) -> Iterator[TestClient]:
    application = FastAPI()
    application.include_router(create_projects_router(database), prefix="/api")
    with TestClient(application, raise_server_exceptions=False) as test_client:
        yield test_client


def _project_with_analyzed_bpm(database: Database) -> str:
    project = database.create_project("Demo")
    assert project is not None
    database.update_project(project.id, bpm=110.2)
    return project.id


def test_post_project_returns_null_bpm_and_manual_false(client: TestClient) -> None:
    # GIVEN
    # an empty database (fixture)

    # WHEN
    response = client.post("/api/projects", json={"name": "Demo"})

    # THEN
    body = response.json()
    assert (response.status_code, body["bpm"], body["bpm_manual"]) == (201, None, False)


@pytest.mark.parametrize("bound", [300, 30])
def test_patch_bound_bpm_stores_manual_value_and_is_returned_by_get(
    client: TestClient, database: Database, bound: int,
) -> None:
    # GIVEN
    project_id = _project_with_analyzed_bpm(database)

    # WHEN
    response = client.patch(f"/api/projects/{project_id}", json={"bpm": bound})

    # THEN
    body = response.json()
    assert (response.status_code, body["bpm"], body["bpm_manual"]) == (
        200, float(bound), True,
    )
    fetched = client.get(f"/api/projects/{project_id}").json()
    assert (fetched["bpm"], fetched["bpm_manual"]) == (float(bound), True)


@pytest.mark.parametrize("payload", [29.9, 300.1, None, "120", True])
def test_patch_out_of_range_or_non_number_bpm_is_rejected_and_bpm_unchanged(
    client: TestClient, database: Database, payload: object,
) -> None:
    # GIVEN
    project_id = _project_with_analyzed_bpm(database)

    # WHEN
    response = client.patch(f"/api/projects/{project_id}", json={"bpm": payload})

    # THEN
    assert response.status_code == 422
    assert response.json() == BPM_RANGE_DETAIL
    fetched = client.get(f"/api/projects/{project_id}").json()
    assert (fetched["bpm"], fetched["bpm_manual"]) == (110.2, False)


def test_patch_ignores_server_owned_keys_and_keeps_other_fields(
    client: TestClient, database: Database,
) -> None:
    # GIVEN
    project = database.create_project("Demo")
    assert project is not None
    client.patch(f"/api/projects/{project.id}", json={"bpm": 90})

    # WHEN
    response = client.patch(
        f"/api/projects/{project.id}",
        json={"name": "Renamed", "bpm_manual": False, "bpm_asset_id": "asset-x"},
    )

    # THEN
    body = response.json()
    assert response.status_code == 200
    assert (
        body["name"], body["bpm"], body["bpm_manual"], body["bpm_asset_id"],
    ) == ("Renamed", 90.0, True, None)
    fetched = client.get(f"/api/projects/{project.id}").json()
    assert (
        fetched["name"], fetched["bpm"], fetched["bpm_manual"], fetched["bpm_asset_id"],
    ) == ("Renamed", 90.0, True, None)
