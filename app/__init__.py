"""Application package.

Loading the .env file here means any entry point - the web app, or a CLI script
like `python -m app.ingest` - picks up local settings without each one having to
remember to do it.

override=False is the important flag: a real environment variable always beats
the file. Locally the file supplies everything; in production the platform
supplies real environment variables and no .env file exists at all. Same code,
no branching on environment.
"""

from dotenv import load_dotenv

load_dotenv(override=False)
