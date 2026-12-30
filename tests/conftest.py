import pytest

from kpi_studio.access import load_access
from kpi_studio.config import ROOT
from kpi_studio.demo import demo_studio


@pytest.fixture(scope="session")
def access():
    return load_access(ROOT / "access.demo.toml")


@pytest.fixture
def studio(access):
    return demo_studio(access)


@pytest.fixture(scope="session")
def people(access):
    """people["ana"] and so on."""
    return {email.split("@")[0]: user for email, user in access.users.items()}
