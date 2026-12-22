"""Config for testing."""

import os

import django
from django.conf import settings
from django.test.runner import DiscoverRunner
import pytest

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

settings.ALLOWED_HOSTS = ["django", "localhost", "testserver"]


@pytest.fixture(scope="session", autouse=True)
def django_test_environment():
    """Set up and tear down Django's database test environment for pytest."""
    runner = DiscoverRunner(verbosity=0)
    old_config = runner.setup_databases()
    runner.setup_test_environment()
    yield
    runner.teardown_test_environment()
    runner.teardown_databases(old_config)
