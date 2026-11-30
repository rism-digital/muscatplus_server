# ruff: noqa: S101

import asyncio
import queue
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pyoxigraph import NamedNode, RdfFormat, parse
from small_asc.client import SolrError

from linked_data import export
from linked_data.export import record_type_context, serialize_doc
from search_server.resources.institutions.institution import Institution
from search_server.resources.people.person import Person
from search_server.resources.shared import iiif_collection as links


@pytest.fixture
def req(app):
    return SimpleNamespace(
        app=app,
        headers={},
        scheme="https",
        host="rism.online",
        ctx=SimpleNamespace(translations=app.ctx.translations),
    )


@pytest.fixture
def search(monkeypatch):
    mock = AsyncMock(
        return_value=SimpleNamespace(hits=1, raw_response={"responseHeader": {}})
    )
    monkeypatch.setattr(links, "SolrConnection", SimpleNamespace(search=mock))
    return mock


@pytest.mark.parametrize("kind", ["person", "institution"])
def test_live_eligibility_query(req, search, kind):
    doc = {"id": f"{kind}_123"}
    result = asyncio.run(
        links.authority_collection(doc, {"request": req, "direct_request": True}, kind)
    )
    plural = "people" if kind == "person" else "institutions"
    assert result["id"] == f"https://rism.online/iiif/collections/{plural}/123/"
    assert result["type"] == links.IIIF_COLLECTION_TYPE
    query = search.call_args.args[0]
    assert query["limit"] == 0
    assert query["filter"][:4] == [
        "type:holding", "iiif_manifest_uris_sm:*", "-project_s:*", "institution_id:*",
    ]
    if kind == "person":
        assert query["filter"][-1] == (
            '(creator_id:"person_123" OR all_related_people_ids:"person_123")'
        )
    else:
        assert query["filter"][-1] == 'institution_id:"institution_123"'


@pytest.mark.parametrize("kind", ["person", "institution"])
def test_no_holdings_omits_link(req, search, kind):
    search.return_value.hits = 0
    assert asyncio.run(links.authority_collection(
        {"id": f"{kind}_1"}, {"request": req, "direct_request": True}, kind,
    )) is None


@pytest.mark.parametrize("kind", ["person", "institution"])
@pytest.mark.parametrize("external", [False, True])
def test_no_queries_for_embedded_or_external_authorities(req, search, kind, external):
    obj = {"id": f"{kind}_1"}
    if external:
        obj["project_s"] = "diamm"
    assert asyncio.run(links.authority_collection(
        obj, {"request": req, "direct_request": external}, kind,
    )) is None
    search.assert_not_called()


@pytest.mark.parametrize("kind", ["person", "institution"])
@pytest.mark.parametrize("available", [False, True])
def test_bulk_eligibility_avoids_per_record_queries(req, search, kind, available):
    result = asyncio.run(links.authority_collection(
        {"id": f"{kind}_1"},
        {"request": req, "direct_request": True,
         "iiif_eligible_ids": {f"{kind}_1"} if available else set()},
        kind,
    ))
    assert (result is not None) == available
    search.assert_not_called()


@pytest.mark.parametrize("kind", ["person", "institution"])
def test_bulk_facets_union_relationships(search, kind):
    fields = (
        ["creator_id", "all_related_people_ids"]
        if kind == "person" else ["institution_id"]
    )
    search.return_value.raw_response["facets"] = {
        field: {"buckets": [{"val": f"{kind}_{i}"}, {"val": f"{kind}_shared"}]}
        for i, field in enumerate(fields)
    }
    result = asyncio.run(links.eligible_authority_ids(kind, client="shared-client"))
    assert result == {f"{kind}_{i}" for i in range(len(fields))} | {f"{kind}_shared"}
    assert search.call_args.kwargs == {"client": "shared-client"}
    assert set(search.call_args.args[0]["facet"]) == set(fields)
    assert all(spec["limit"] == -1 for spec in search.call_args.args[0]["facet"].values())


def test_partial_eligibility_is_an_error(req, search):
    search.return_value.raw_response = {"responseHeader": {"partialResults": True}}
    with pytest.raises(SolrError, match="Incomplete"):
        asyncio.run(links.authority_collection(
            {"id": "person_1"}, {"request": req, "direct_request": True}, "person",
        ))
    with pytest.raises(SolrError, match="Incomplete"):
        asyncio.run(links.eligible_authority_ids("person"))


@pytest.mark.parametrize("kind,serializer", [("person", Person), ("institution", Institution)])
@pytest.mark.parametrize("available", [False, True])
def test_top_level_serializer(req, monkeypatch, kind, serializer, available):
    # Existing source counts are independent of Collection membership.
    monkeypatch.setattr(
        f"search_server.resources.{('people.person' if kind == 'person' else 'institutions.institution')}.result_count",
        AsyncMock(return_value=0),
    )
    doc = {"id": f"{kind}_1", f"{kind}_id": f"{kind}_1", "name_s": "Example"}
    result = asyncio.run(serializer(doc, context={
        "request": req, "direct_request": True,
        "iiif_eligible_ids": {f"{kind}_1"} if available else set(),
    }).serialized)
    assert ("iiifCollection" in result) == available


@pytest.mark.parametrize("kind,serializer", [("person", Person), ("institution", Institution)])
@pytest.mark.parametrize("output_format", ["nt", "ttl"])
@pytest.mark.parametrize("available", [False, True])
def test_rdf_export_contains_iri_link_and_collection_type(
    monkeypatch, kind, serializer, output_format, available,
):
    monkeypatch.setattr(
        f"search_server.resources.{('people.person' if kind == 'person' else 'institutions.institution')}.result_count",
        AsyncMock(return_value=0),
    )
    doc = {"id": f"{kind}_1", f"{kind}_id": f"{kind}_1", "name_s": "Example"}
    text, _ = asyncio.run(serialize_doc(
        doc, serializer, record_type_context(kind), None, output_format,
        iiif_eligible_ids={f"{kind}_1"} if available else set(),
    ))
    quads = list(parse(
        input=text.encode(),
        format=RdfFormat.N_TRIPLES if output_format == "nt" else RdfFormat.TURTLE,
    ))
    triples = {(q.subject, q.predicate, q.object) for q in quads}
    plural = "people" if kind == "person" else "institutions"
    collection = NamedNode(f"https://rism.online/iiif/collections/{plural}/1/")
    expected = (
        NamedNode(f"https://rism.online/{plural}/1"),
        NamedNode("https://rism.online/api/v1#iiifCollection"),
        collection,
    )
    assert (expected in triples) == available
    assert ((
        collection,
        NamedNode("http://www.w3.org/1999/02/22-rdf-syntax-ns#type"),
        NamedNode(links.IIIF_COLLECTION_TYPE),
    ) in triples) == available


@pytest.mark.parametrize("kind", ["person", "institution", "source"])
def test_export_worker_precomputes_eligibility_once(monkeypatch, tmp_path, kind):
    eligible = {f"{kind}_1"}
    lookup = AsyncMock(return_value=eligible)
    serialize = AsyncMock(return_value=("<urn:a> <urn:b> <urn:c> .", export.StageTimings()))
    monkeypatch.setattr(export, "eligible_authority_ids", lookup)
    monkeypatch.setattr(export, "serialize_doc", serialize)
    inputs = queue.Queue()
    inputs.put([{"id": f"{kind}_1"}, {"id": f"{kind}_2"}])
    inputs.put(None)
    results = queue.Queue()
    asyncio.run(export.run_worker_async(
        0, kind, inputs, results, tmp_path, 1, 10, "nt",
    ))
    if kind in ("person", "institution"):
        lookup.assert_awaited_once()
        assert all(call.args[-1] is eligible for call in serialize.call_args_list)
    else:
        lookup.assert_not_called()
        assert all(call.args[-1] is None for call in serialize.call_args_list)
    assert results.get_nowait()["records_succeeded"] == 2
