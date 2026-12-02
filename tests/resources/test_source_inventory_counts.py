# ruff: noqa: S101

from types import SimpleNamespace

import pytest

from search_server.resources.search.source_result import SourceSearchResult


@pytest.mark.parametrize("count", [None, 0, 1, 343, 1234])
def test_inventory_count_in_source_summary(app, count):
    req = SimpleNamespace(ctx=SimpleNamespace(translations=app.ctx.translations))
    obj = {} if count is None else {"num_inventory_items_i": count}
    summary = SourceSearchResult({}, context={"request": req}).get_summary(obj)
    if not count:
        assert summary is None
    else:
        assert summary["numInventoryItems"]["label"] == app.ctx.translations["records.inventory_items"]
        assert summary["numInventoryItems"]["value"] == {"none": [str(count)]}


def test_inventory_count_is_independent_of_source_members_and_holdings(app):
    req = SimpleNamespace(ctx=SimpleNamespace(translations=app.ctx.translations))
    summary = SourceSearchResult({}, context={"request": req}).get_summary({
        "num_inventory_items_i": 343,
        "num_source_members_i": 12,
        "num_holdings_i": 2,
    })
    assert summary["numInventoryItems"]["value"] == {"none": ["343"]}
    assert summary["numItems"]["value"] == {"none": ["12"]}
    assert summary["numExemplars"]["value"] == {"none": ["2"]}


def test_inventory_count_retains_requested_language(app):
    req = SimpleNamespace(ctx=SimpleNamespace(
        translations={
            "records.inventory_items": {"de": app.ctx.translations["records.inventory_items"]["de"]}
        },
    ))
    summary = SourceSearchResult({}, context={"request": req}).get_summary({
        "num_inventory_items_i": 1234,
    })
    assert summary["numInventoryItems"] == {
        "label": {"de": app.ctx.translations["records.inventory_items"]["de"]},
        "value": {"none": ["1234"]},
    }


def test_inventory_count_is_in_full_source_search_result(app):
    req = SimpleNamespace(
        app=app, headers={}, scheme="https", host="rism.online",
        ctx=SimpleNamespace(translations=app.ctx.translations),
    )
    result = SourceSearchResult({
        "id": "source_123",
        "standard_titles_json": [{"title": "Example inventory"}],
        "record_type_s": "single_item",
        "source_type_s": "manuscript",
        "num_inventory_items_i": 343,
    }, context={"request": req}).serialized
    assert result["id"] == "https://rism.online/sources/123"
    assert result["summary"]["numInventoryItems"]["value"] == {"none": ["343"]}
