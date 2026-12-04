"""Load (or remove) the development seed catalog.

    python -m app.seed            # load seeds/movies.json
    python -m app.seed --remove   # delete the seed rows again

The seed catalog exists so search can be developed and tested without a TMDB
API key. Its rows use ids at or above SEED_ID_FLOOR, far above any real TMDB id,
so loading it cannot overwrite real films.

That isolation has a catch worth knowing: because the seed rows are separate
rows rather than the same ones, once a real catalog is ingested most seed films
appear twice - once as a seed row and once as the real TMDB entry. Duplicates
skew search results and any eval run over them, so remove the seed rows once
real data is in place. Hence --remove.
"""

import argparse
import json
from pathlib import Path

from app.database import get_cursor
from app.ingest import upsert_movies

SEED_FILE = Path(__file__).resolve().parent.parent / "seeds" / "movies.json"

# Real TMDB ids are far below this. Anything at or above it is seed data.
SEED_ID_FLOOR = 9_000_000


def load_seed_rows() -> list[dict]:
    """Read the seed file and shape it like parsed TMDB rows."""
    payload = json.loads(SEED_FILE.read_text())
    return [
        {
            "tmdb_id": movie["tmdb_id"],
            "title": movie["title"],
            "overview": movie.get("overview"),
            "genres": movie.get("genres", []),
            "release_year": movie.get("release_year"),
            "popularity": movie.get("popularity"),
            "poster_path": None,
        }
        for movie in payload["movies"]
    ]


def count_real_films() -> int:
    """How many non-seed films are in the catalog."""
    with get_cursor() as cur:
        cur.execute("SELECT count(*) FROM movies WHERE tmdb_id < %s", (SEED_ID_FLOOR,))
        return cur.fetchone()[0]


def remove_seed_rows() -> int:
    """Delete every seed row. Returns how many were removed."""
    with get_cursor(commit=True) as cur:
        cur.execute("DELETE FROM movies WHERE tmdb_id >= %s", (SEED_ID_FLOOR,))
        return cur.rowcount


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--remove",
        action="store_true",
        help="Delete the seed rows instead of loading them",
    )
    args = parser.parse_args()

    if args.remove:
        removed = remove_seed_rows()
        print(f"Removed {removed} seed films.")
        return 0

    real = count_real_films()
    if real:
        print(
            f"Warning: the catalog already holds {real} real TMDB films.\n"
            "Seed rows are separate rows, so most seed films will now appear twice\n"
            "and skew search results. Use --remove instead unless you specifically\n"
            "want both."
        )

    rows = load_seed_rows()
    inserted, updated = upsert_movies(rows)
    print(f"Seeded {len(rows)} films: {inserted} inserted, {updated} updated.")
    print("Next: python -m app.backfill")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
