"""Settings for the test suite.

pytest-django imports the settings before conftest.py runs, so test-only
environment defaults must be set here, ahead of the real settings module.
"""

import os

os.environ.setdefault("DJANGO_SECRET_KEY", "test-not-secret")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from tabby.settings import *  # noqa: E402, F403
