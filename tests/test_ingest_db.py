"""Database-level tests for ingestion.

The properties here were previously only ever checked by hand. They are the
ones that break quietly: re-running the ingest duplicating the catalog, or a
stale embedding surviving a text change and poisoning search results.
"""

from app.database import get_cursor
from app.ingest import deduplicate, upsert_movies


def film(tmdb_id: int, title: str, overview: str = "A plot.", genres=None) -> dict:
    return {
        "tmdb_id": tmdb_id,
        "title": title,
        "overview": overview,
        "genres": genres or ["Drama"],
        "release_year": 2020,
        "popularity": 10.0,
        "poster_path": None,
    }


def film_count() -> int:
    with get_cursor() as cur:
        cur.execute("SELECT count(*) FROM movies")
        return cur.fetchone()[0]


def test_first_insert_reports_every_film_as_new(clean_tables):
    inserted, updated = upsert_movies([film(1, "A"), film(2, "B")])

    assert (inserted, updated) == (2, 0)
    assert film_count() == 2


def test_reingesting_updates_instead_of_duplicating(clean_tables):
    """The property that makes the ingest script safe to re-run.

    Without the unique constraint on tmdb_id from migration 0002 there would be
    no conflict for ON CONFLICT to detect, and this would insert a second copy
    of every film on every run.
    """
    rows = [film(1, "A"), film(2, "B")]
    upsert_movies(rows)

    inserted, updated = upsert_movies(rows)

    assert (inserted, updated) == (0, 2)
    assert film_count() == 2


def test_reingesting_refreshes_changed_fields(clean_tables):
    upsert_movies([film(1, "Original Title")])

    upsert_movies([film(1, "Corrected Title")])

    with get_cursor() as cur:
        cur.execute("SELECT title FROM movies WHERE tmdb_id = 1")
        assert cur.fetchone()[0] == "Corrected Title"


def test_changed_title_clears_the_stored_embedding(clean_tables):
    """A changed title means the stored embedding describes text that is gone.

    Setting it back to NULL is what puts the film back in front of the backfill,
    via the partial index on `embedding IS NULL`.
    """
    upsert_movies([film(1, "Original Title")])
    with get_cursor(commit=True) as cur:
        cur.execute("UPDATE movies SET embedding = ARRAY_FILL(0.5::real, ARRAY[384])::vector")

    upsert_movies([film(1, "Different Title")])

    with get_cursor() as cur:
        cur.execute("SELECT embedding IS NULL FROM movies WHERE tmdb_id = 1")
        assert cur.fetchone()[0] is True


def test_changed_overview_clears_the_stored_embedding(clean_tables):
    upsert_movies([film(1, "Title", overview="The original synopsis.")])
    with get_cursor(commit=True) as cur:
        cur.execute("UPDATE movies SET embedding = ARRAY_FILL(0.5::real, ARRAY[384])::vector")

    upsert_movies([film(1, "Title", overview="A rewritten synopsis.")])

    with get_cursor() as cur:
        cur.execute("SELECT embedding IS NULL FROM movies WHERE tmdb_id = 1")
        assert cur.fetchone()[0] is True


def test_unchanged_text_keeps_the_stored_embedding(clean_tables):
    """The other half, and the reason the upsert checks instead of always
    clearing: re-embedding thousands of unchanged films would be pure waste."""
    row = film(1, "Title", overview="A synopsis.")
    upsert_movies([row])
    with get_cursor(commit=True) as cur:
        cur.execute("UPDATE movies SET embedding = ARRAY_FILL(0.5::real, ARRAY[384])::vector")

    # Same text, but other fields move - popularity changes constantly on TMDB.
    changed = {**row, "popularity": 999.0}
    upsert_movies([changed])

    with get_cursor() as cur:
        cur.execute("SELECT embedding IS NULL, popularity FROM movies WHERE tmdb_id = 1")
        is_null, popularity = cur.fetchone()

    assert is_null is False
    assert popularity == 999.0


def test_a_batch_containing_the_same_film_twice_is_accepted(clean_tables):
    """TMDB's popular list reshuffles between page requests, so one film can
    arrive on two pages. Postgres refuses to update the same row twice in a
    single statement, so duplicates must be removed before the write."""
    batch = deduplicate([film(1, "First version"), film(1, "Second version")])

    inserted, updated = upsert_movies(batch)

    assert (inserted, updated) == (1, 0)
    assert film_count() == 1


def test_upserting_nothing_is_harmless(clean_tables):
    assert upsert_movies([]) == (0, 0)


def test_genres_round_trip_as_a_postgres_array(clean_tables):
    upsert_movies([film(1, "A", genres=["Drama", "Science Fiction"])])

    with get_cursor() as cur:
        cur.execute("SELECT genres FROM movies WHERE tmdb_id = 1")
        assert cur.fetchone()[0] == ["Drama", "Science Fiction"]
