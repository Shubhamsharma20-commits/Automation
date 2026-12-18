import pytest
from playwright.sync_api import sync_playwright

from config.settings import load_settings
from core.api_client import AbfrlApiClient, RunReporter


@pytest.fixture(scope="session")
def settings():
    return load_settings()


@pytest.fixture(scope="session")
def reporter(settings):
    return RunReporter(settings.reports_dir)


@pytest.fixture(scope="session")
def api_client(settings, reporter):
    with sync_playwright() as p:
        client = AbfrlApiClient(p, settings, reporter)
        yield client
        client.close()
