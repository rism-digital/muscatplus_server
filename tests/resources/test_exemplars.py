from types import SimpleNamespace

import pytest

from search_server.resources.sources.exemplars import Holding
from search_server.server import app


@pytest.mark.parametrize("project", ["diamm", "cantus"])
def test_external_holdings_use_the_external_holding_route(project: str) -> None:
    req = SimpleNamespace(headers={}, scheme="http", host="testserver", app=app)
    holding = {
        "project_s": project,
        "external_institution_id": f"{project}_institution_42",
        "source_id": f"{project}_source_1000476",
    }

    result = Holding(holding, context={"request": req}).get_sid(holding)

    assert result == f"http://testserver/external/{project}/source/1000476/holding/42"  # noqa: S101
