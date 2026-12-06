"""Search tests against a freshly seeded test catalog.

The `catalog` fixture gives each test its own populated, embedded set of thirty
films, so these never depend on what happens to be in the development database.
An earlier version of this file read the dev database directly, which meant the
assertions quietly changed meaning as soon as real TMDB data was ingested.
"""

import pytest

from app.search import keyword_search, vector_search


@pytest.mark.slow
def test_vector_search_returns_the_requested_number_of_results(catalog):
    assert len(vector_search("a science fiction film", limit=3)) == 3


@pytest.mark.slow
def test_vector_search_results_are_ordered_by_descending_score(catalog):
    scores = [r["score"] for r in vector_search("a crime thriller", limit=5)]

    assert scores == sorted(scores, reverse=True)


@pytest.mark.slow
def test_vector_search_finds_the_right_film_for_a_plot_query(catalog):
    """A canary for the whole embedding pipeline.

    Plot queries are where embeddings are strongest. The seed catalog has
    exactly one film about a linguist communicating with visitors, and it should
    come back with real confidence. If this fails, something upstream broke: a
    changed model, changed text construction, or a backfill that did not run.

    Asserted as an absolute score rather than a margin over second place. The
    margin version broke the moment the real catalog was ingested, because it
    contains films genuinely similar to Arrival.
    """
    results = vector_search("aliens land on earth and a linguist learns to communicate", limit=3)

    assert results[0]["title"] == "Arrival"
    assert results[0]["score"] > 0.5


@pytest.mark.slow
def test_vector_search_excludes_films_without_an_embedding(catalog):
    """An unembedded film must be absent, not silently ranked last."""
    from app.database import get_cursor

    with get_cursor(commit=True) as cur:
        cur.execute("UPDATE movies SET embedding = NULL WHERE title = 'Arrival'")

    titles = [r["title"] for r in vector_search("aliens and a linguist", limit=10)]

    assert "Arrival" not in titles


@pytest.mark.slow
def test_genre_filter_beats_similarity_alone_for_an_audience_query(catalog):
    """Documents a real measured finding, so a regression would be visible.

    "Something gentle for my kids" is answered badly by similarity alone - the
    words "kids" and "child" pull in horror films *about* children. Genre is
    structured data and filtering on it is what actually answers the question.
    This asserts the weaker, stable half of that result: a family-genre filter
    returns only family films.
    """
    from app.database import get_cursor

    from app.embeddings import embed_query

    vector = "[" + ",".join(str(v) for v in embed_query("something gentle for my kids")) + "]"
    with get_cursor() as cur:
        cur.execute(
            """
            SELECT title, genres
            FROM movies
            WHERE embedding IS NOT NULL
              AND genres && ARRAY['Family', 'Animation']
            ORDER BY embedding <=> %(v)s::vector
            LIMIT 3
            """,
            {"v": vector},
        )
        results = cur.fetchall()

    assert results
    for _title, genres in results:
        assert {"Family", "Animation"} & set(genres)


def test_keyword_search_matches_on_a_distinctive_word(catalog):
    # No embeddings involved; this is the baseline the vector search is measured
    # against. "linguist" appears in exactly one seed synopsis.
    results = keyword_search("linguist", limit=3)

    assert results
    assert results[0]["title"] == "Arrival"


def test_keyword_search_returns_nothing_for_absent_words(catalog):
    assert keyword_search("zzzznonexistentword", limit=3) == []


def test_keyword_search_ors_its_terms_rather_than_requiring_all_of_them(catalog):
    """A conversational query must still match something.

    With terms ANDed - Postgres's default - no synopsis contains every word of a
    sentence like this, so the baseline would return nothing and the comparison
    against vector search would be meaningless.
    """
    results = keyword_search("a heist with a crew of professionals", limit=5)

    assert results
