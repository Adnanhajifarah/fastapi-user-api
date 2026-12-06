# FastAPI User API

A RESTful backend API built with FastAPI and PostgreSQL for user registration,
retrieval, and JWT-based authentication. Passwords are hashed with bcrypt before
storage; login issues a signed JWT, and protected routes require a valid token.

## Features
- Create users with securely hashed passwords (`POST /users`)
- List users, paginated and token-protected (`GET /users`)
- Login that returns a JWT access token (`POST /login`)
- Protected route returning the current user (`GET /me`, requires a bearer token)
- Login failures reveal nothing about which emails are registered: identical
  response and equalized response time whether the account exists or not
- Versioned schema with Alembic migrations, including pgvector for the
  recommender work in progress
- TMDB catalog ingestion as a re-runnable CLI script (`python -m app.ingest`)
- Local sentence-transformer embeddings stored in pgvector, backfilled
  incrementally (`python -m app.backfill`)
- Semantic search over the catalog, with a Postgres full-text search
  baseline alongside it so retrieval quality can actually be measured
- Pooled database connections, released on every path including errors
- Input validation with Pydantic (email format + password length)
- Parameterized SQL via psycopg2 to prevent injection
- Health check endpoint (`GET /health`)

## Tech Stack
- Python, FastAPI
- PostgreSQL (psycopg2, with a threaded connection pool)
- Alembic for schema migrations; pgvector for embeddings
- sentence-transformers (all-MiniLM-L6-v2, 384-dim, runs locally and free)
- Passlib + bcrypt for password hashing
- PyJWT for token-based authentication
- Pydantic for request validation

## Endpoints
| Method | Path    | Auth   | Description                            |
|--------|---------|--------|----------------------------------------|
| GET    | /       | —      | Service status                         |
| GET    | /health | —      | Health check                           |
| GET    | /users  | Bearer | List users, paginated (`limit`, `offset`) |
| POST   | /users  | —      | Create a user (name, email, password)  |
| POST   | /login  | —      | Verify credentials, return a JWT       |
| GET    | /me     | Bearer | Return the current authenticated user  |

## Configuration

Read from environment variables, with local defaults. Copy `.env.example` to
`.env` and fill it in; `app/__init__.py` loads that file on import, so the web
app and every CLI script pick it up. Real environment variables always win over
the file, so production sets them directly and needs no `.env`. **`.env` is
gitignored - never commit it.**

| Variable           | Default            | Purpose                         |
|--------------------|--------------------|---------------------------------|
| DB_NAME            | fast_apidb         | Database name                   |
| DB_USER            | adn                | Database user                   |
| DB_PASSWORD        | (empty)            | Database password               |
| DB_HOST            | localhost          | Database host                   |
| DB_PORT            | 5432               | Database port                   |
| JWT_SECRET_KEY     | dev-only-change-me | Secret used to sign tokens      |
| JWT_EXPIRE_MINUTES | 30                 | Access-token lifetime (minutes) |
| APP_ENV            | development        | Set to `production` to require a real `JWT_SECRET_KEY` |
| DB_POOL_MIN        | 1                  | Minimum pooled connections      |
| DB_POOL_MAX        | 10                 | Maximum pooled connections      |

With `APP_ENV=production` the app refuses to start unless `JWT_SECRET_KEY` is
set, rather than silently signing tokens with the public development key.

Generate a real secret for anything beyond local dev:

```bash
python -c "import secrets; print(secrets.token_hex(32))"
export JWT_SECRET_KEY=<paste-the-output>
```

## Database setup

Create the database, then let Alembic build the schema. The `movies` table uses
pgvector, so the extension must be available to the server.

```bash
createdb fast_apidb
alembic upgrade head
```

`alembic upgrade head` creates `users`, `movies` and `favorites`, and enables the
pgvector extension. The schema lives in `alembic/versions/` rather than in
hand-run SQL, so a fresh clone reproduces it exactly.

Useful commands:

```bash
alembic current    # which revision this database is on
alembic history    # the full chain of revisions
alembic downgrade -1   # undo the most recent revision
```

## Loading the film catalog

Ingestion is a command-line script, not an endpoint - it makes hundreds of
outbound requests and takes minutes. Get a free TMDB key at
<https://www.themoviedb.org/settings/api>, then:

```bash
export TMDB_API_KEY=your-key-here
python -m app.ingest --pages 100        # ~2,000 films, 20 per page
python -m app.ingest --pages 2 --dry-run  # fetch and parse, write nothing
```

Re-running is safe. Films are matched on their TMDB id, so a second run updates
existing rows rather than duplicating them. If a film's title or overview has
changed, its stored embedding is cleared so the backfill recomputes it; films
whose text is unchanged keep theirs.

See `.env.example` for every environment variable the project reads.

### Working without a TMDB key

A 30-film seed catalog is checked in so search can be developed and tested
without an API key, and so the recommendation eval has a fixed set of films that
does not shift the way TMDB's popular list does:

```bash
python -m app.seed       # load seeds/movies.json
python -m app.backfill   # compute embeddings for anything missing one
```

Seed rows use ids above 9,000,000 so they cannot overwrite real TMDB films. The
flip side is that they are *separate* rows, so after ingesting the real catalog
most seed films appear twice and skew results. Remove them once real data is in:

```bash
python -m app.seed --remove
```

## Embeddings and search

`python -m app.backfill` embeds every film that has no embedding yet, in batches.
It is separate from ingestion because the two are bound by different things -
ingestion waits on TMDB's network, embedding waits on local compute - and
because when the ingest clears a stale embedding, this picks up only that film.

Two searches live in `app/search.py`:

| Function | How it works |
|---|---|
| `vector_search` | Embeds the query, sorts by pgvector cosine distance |
| `keyword_search` | Postgres full-text search, no embeddings at all |

The keyword search is a deliberate **baseline**. Without something to compare
against, "the results look plausible" is the only available claim about
retrieval quality, and that is not a measurement.

### What the comparison actually shows

Measured over ~2,000 ingested films:

**Plot queries work well.** "Aliens land on earth and a linguist learns to
communicate" returns Arrival at 0.555, with Contact, They Live and Life behind
it - a 0.20 spread between first and fourth, and every neighbour genuinely an
alien-contact film.

**Mood queries do not, and the keyword baseline often beats them.** "A heist
with a crew of professionals" returns RoboCop and The A-Team from the vector
search, while full-text search returns Ocean's Twelve, How to Rob a Bank and
Heat. "Something gentle I can watch with my kids" is worse than useless: the
vector search returns The Hand That Rocks the Cradle, Us and Child's Play,
matching the words "kids" and "child" into horror films *about* children.

**The score spread is the diagnostic.** Where the top four results sit within
0.03 of each other, the ranking is close to a coin flip and should not be
trusted. Where the spread is 0.20, it is meaningful.

**The fix is a WHERE clause, not a better model.** Adding
`AND genres && ARRAY['Family','Animation']` to the kids query returns Mary
Poppins, Epic, Despicable Me 3, Paddington and Coraline. Notably those score
*lower* (0.310) than the unfiltered horror films (0.395) - the embedding was
confidently wrong, and structured data fixed what similarity could not. Genre is
structured; it belongs in a filter, exactly like release year.

Two different embedding models were tested and made no difference, which is what
pointed at the text and the retrieval strategy rather than the model.

### Latency

Exact (unindexed) vector search over ~2,000 films runs in 12-45ms. That is why
there is no HNSW or IVFFlat index on the embedding column: an approximate index
would trade accuracy for speed this workload does not need yet.

## How to run
```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Open the interactive docs at http://127.0.0.1:8000/docs

### Trying the auth flow in /docs
1. `POST /users` to create a user.
2. `POST /login` with the same email/password, then copy the `access_token` from the response.
3. Click **Authorize**, paste the token, and call `GET /me`.

## Tests

```bash
pytest                    # everything
pytest -m "not slow"      # skip tests that load the embedding model
```

Tests run against a **separate database** (`fast_apidb_test`), created and
migrated automatically on the first run. `conftest.py` redirects `DB_NAME`
before anything from `app` is imported, so the suite can never read or truncate
the development catalog. Every table is truncated before each test.

The schema for tests is built by running the real Alembic migrations rather than
a hand-written `CREATE TABLE`. Defining it twice would let tests pass against a
shape the migrations never produce, and this way every test run exercises the
migrations too.

| File | Covers |
|---|---|
| `test_api_users.py` | Every endpoint over HTTP, including the security properties below |
| `test_models.py` | Request/response model guarantees |
| `test_auth.py` | Password hashing, JWT round-trip and expiry |
| `test_security_config.py` | The production guard on the signing key |
| `test_database.py` | Connection pooling and release on error paths |
| `test_tmdb.py` | Parsing raw TMDB payloads (pure, no network) |
| `test_ingest_db.py` | Upsert idempotency and stale-embedding invalidation |
| `test_embeddings.py` | Embedded-text construction and the model |
| `test_search.py` | Vector search, keyword baseline, genre filtering |

### Regression tests for fixed bugs

Each of these corresponds to a defect that was really in this code. Verifying a
fix by hand proves it worked once; these are what stop it returning.

- `/users` returning every account to an unauthenticated caller
- `/login` answering 404 for unknown emails and 401 for wrong passwords, which
  let anyone enumerate registered addresses
- the same leak through response time, because bcrypt ran only for real
  accounts - asserted by checking the verification actually happens for an
  unknown email, rather than by timing, which would be flaky
- `/login` requiring a `name` field it ignored
- database connections leaking on any failing query
- a stale embedding surviving a change to a film's title or overview

## Roadmap
- Recommendation eval harness measuring vector search against the keyword baseline
- `POST /recommend`: vector retrieval plus LLM ranking, with a keyword-search baseline
- Integration tests for the API endpoints (against a test database)
- Dockerfile + docker-compose
- CI (GitHub Actions) and a live deployment
