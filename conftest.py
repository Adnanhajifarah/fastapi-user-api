"""Shared pytest setup.

Two jobs, and the order matters.

First: point the application at a dedicated TEST database before anything from
`app` is imported. app/database.py reads DB_* when it builds its connection
pool, and app/__init__.py loads .env with override=False - meaning a variable
already set here wins. So setting DB_NAME at the top of this file, which pytest
loads before any test module, is what keeps the suite off the development
database. Without it, tests would read and truncate the real 2,000-film catalog.

Second: provide the fixtures - a migrated schema, a clean set of tables per
test, an HTTP client, and a registered user with a token.
"""

import os

# MUST happen before any `from app...` import below.
os.environ["DB_NAME"] = os.environ.get("TEST_DB_NAME", "fast_apidb_test")
os.environ.setdefault("APP_ENV", "development")
os.environ.setdefault("JWT_SECRET_KEY", "test-only-secret-not-used-anywhere-real")

from pathlib import Path  # noqa: E402

import psycopg2  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.database import _connection_settings, close_pool, get_cursor  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent


def _create_test_database_if_missing() -> None:
    """Create the test database.

    Connects to the `postgres` maintenance database because you cannot issue
    CREATE DATABASE from inside the database you are creating. autocommit is
    required too: CREATE DATABASE cannot run inside a transaction.
    """
    settings = _connection_settings()
    target = settings["dbname"]

    admin = psycopg2.connect(**{**settings, "dbname": "postgres"})
    admin.autocommit = True
    try:
        with admin.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (target,))
            if cur.fetchone() is None:
                cur.execute(f'CREATE DATABASE "{target}"')
    finally:
        admin.close()


def _migrate() -> None:
    """Build the schema with Alembic, the same way production would.

    Deliberately not a hand-written CREATE TABLE for tests. If the schema were
    defined twice, the tests could pass against a shape the migrations never
    produce. Running the real migrations also exercises them on every test run.

    Note this is where `CREATE EXTENSION vector` happens for the test database -
    extensions are per-database, so enabling pgvector in development does
    nothing for this one.
    """
    from alembic import command
    from alembic.config import Config

    config = Config(str(REPO_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    command.upgrade(config, "head")


@pytest.fixture(scope="session", autouse=True)
def database():
    """Once per test run: ensure the test database exists and is migrated."""
    _create_test_database_if_missing()
    _migrate()
    yield
    close_pool()


@pytest.fixture(autouse=True)
def clean_tables(database):
    """Empty every table before each test.

    RESTART IDENTITY resets the id counters so tests can rely on predictable
    ids. CASCADE is needed because favorites references users and movies.

    Truncating before rather than after means a failing test leaves its rows
    behind for inspection.
    """
    with get_cursor(commit=True) as cur:
        cur.execute("TRUNCATE users, movies, favorites RESTART IDENTITY CASCADE")
    yield


@pytest.fixture
def client():
    """An HTTP client that calls the app directly, with no network or server."""
    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def registered_user(client):
    """A created account plus its credentials."""
    credentials = {
        "name": "Test User",
        "email": "test.user@example.com",
        "password": "correct-horse-battery",
    }
    response = client.post("/users", json=credentials)
    assert response.status_code == 201, response.text
    return {**credentials, "id": response.json()["id"]}


@pytest.fixture
def auth_headers(client, registered_user):
    """Authorization header holding a valid token for `registered_user`."""
    response = client.post(
        "/login",
        json={
            "email": registered_user["email"],
            "password": registered_user["password"],
        },
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture(scope="session")
def embedded_seed_catalog(database):
    """The seed films plus their vectors, computed once for the whole run.

    Embedding thirty films takes a few seconds, and the per-test truncation
    would otherwise force that cost onto every search test. Computing the
    vectors once here and re-inserting them per test keeps each test isolated
    while paying the model cost a single time.
    """
    from app.embeddings import embed_texts, movie_text
    from app.seed import load_seed_rows

    rows = load_seed_rows()
    texts = [movie_text(r["title"], r["overview"], r["genres"]) for r in rows]
    return list(zip(rows, embed_texts(texts)))


@pytest.fixture
def catalog(clean_tables, embedded_seed_catalog):
    """A freshly populated, fully embedded seed catalog for this one test."""
    from app.backfill import store_embeddings
    from app.ingest import upsert_movies

    rows = [row for row, _ in embedded_seed_catalog]
    upsert_movies(rows)

    with get_cursor() as cur:
        cur.execute("SELECT tmdb_id, id FROM movies")
        database_ids = dict(cur.fetchall())

    store_embeddings(
        [(database_ids[row["tmdb_id"]], vector) for row, vector in embedded_seed_catalog]
    )
    return rows
