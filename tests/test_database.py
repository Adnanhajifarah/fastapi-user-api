"""Tests for connection handling.

The bug these cover: the original code closed its connection only on the
success path, so every failing query leaked one of Postgres's limited
connection slots permanently. The only cure was restarting the app.
"""

import pytest

from app.database import _get_pool, database_url, get_cursor


def test_get_cursor_commits_when_asked(clean_tables):
    with get_cursor(commit=True) as cur:
        cur.execute(
            "INSERT INTO users (name, email, password_hash) VALUES ('A', 'a@example.com', 'x')"
        )

    with get_cursor() as cur:
        cur.execute("SELECT count(*) FROM users")
        assert cur.fetchone()[0] == 1


def test_get_cursor_does_not_commit_by_default(clean_tables):
    """A read-only block must not accidentally persist a write."""
    with get_cursor() as cur:
        cur.execute(
            "INSERT INTO users (name, email, password_hash) VALUES ('A', 'a@example.com', 'x')"
        )

    with get_cursor() as cur:
        cur.execute("SELECT count(*) FROM users")
        assert cur.fetchone()[0] == 0


def test_a_failing_query_rolls_back_rather_than_half_committing(clean_tables):
    with pytest.raises(Exception):
        with get_cursor(commit=True) as cur:
            cur.execute(
                "INSERT INTO users (name, email, password_hash) VALUES ('A', 'a@example.com', 'x')"
            )
            cur.execute("SELECT * FROM a_table_that_does_not_exist")

    with get_cursor() as cur:
        cur.execute("SELECT count(*) FROM users")
        assert cur.fetchone()[0] == 0


def test_a_failing_query_returns_its_connection_to_the_pool(clean_tables):
    """The actual leak test.

    The pool holds a limited number of connections. If a failed query kept its
    connection, repeating the failure would exhaust the pool and the final
    successful query below would hang or raise.
    """
    for _ in range(12):  # more than DB_POOL_MAX
        with pytest.raises(Exception):
            with get_cursor() as cur:
                cur.execute("SELECT * FROM a_table_that_does_not_exist")

    with get_cursor() as cur:
        cur.execute("SELECT 1")
        assert cur.fetchone()[0] == 1


def test_an_exception_raised_inside_the_block_still_releases_the_connection(clean_tables):
    for _ in range(12):
        with pytest.raises(ValueError):
            with get_cursor() as cur:
                cur.execute("SELECT 1")
                raise ValueError("the caller blew up, not the query")

    with get_cursor() as cur:
        cur.execute("SELECT 1")
        assert cur.fetchone()[0] == 1


def test_the_pool_is_created_once_and_reused():
    assert _get_pool() is _get_pool()


def test_database_url_points_at_the_same_database_as_the_pool():
    """Alembic and the app must never target different databases. conftest
    redirects DB_NAME to the test database, so the URL must reflect that."""
    assert "fast_apidb_test" in database_url()
    assert database_url().startswith("postgresql+psycopg2://")
