from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import small_asc.client as solr_client
from small_asc.client import Results, SolrError

from search_server.resources.iiif import collections as iiif


def record(ident, kind, source_type, uris, institution="institution_123", **extra):
    return {
        "id": ident,
        "type": kind,
        "source_type_s": source_type,
        **(
            {"institution_id": institution}
            if kind == "holding"
            else {"holding_institutions_ids": [institution]}
        ),
        "standard_titles_json": [{"title": "Example title"}],
        "iiif_manifest_uris_sm": uris,
        **extra,
    }


@pytest.fixture
def indexed_records():
    return [
        {
            "id": "institution_123",
            "type": "institution",
            "name_s": "Unused authority label",
            "siglum_s": "GB-Test",
        },
        record(
            "holding_1", "holding", "printed",
            ["https://example.org/v2.json", "https://example.org/v2.json"],
            shelfmark_s="Mus. 1", siglum_s="GB-Test",
            institution_name_s="Example Library",
        ),
        record("holding_2", "holding", "manuscript", ["https://example.org/v3.json"]),
        record("holding_3", "holding", "composite", ["https://example.org/catalogue/"]),
        record("holding_4", "holding", "unspecified", ["https://example.org/unspecified"]),
        record("holding_5", "holding", None, ["https://example.org/unclassified"]),
        # Sources must never be advertised separately from their holdings.
        record("source_1", "source", "manuscript", ["https://example.org/v3.json"]),
        record("source_2", "source", "composite", ["https://example.org/catalogue/"]),
        record("source_5", "source", "printed", ["https://example.org/print-source"]),
        record(
            "holding_7", "holding", "printed", ["https://example.org/external"],
            project_s="diamm",
        ),
    ]


@pytest.fixture
def solr(monkeypatch, indexed_records):
    """A Solr boundary fake with facets and async result iteration."""
    def matches(doc, query):
        if query == "*:*":
            return True
        if " AND " in query:
            return all(matches(doc, part) for part in query.split(" AND "))
        if query == "-source_type_s:(printed OR manuscript)":
            return doc.get("source_type_s") not in ("printed", "manuscript")
        if query.startswith("-"):
            return not matches(doc, query[1:])
        field, value = query.split(":", 1)
        if value == "*":
            return bool(doc.get(field))
        if value.startswith("("):
            return doc.get(field) in [
                json.loads(term) for term in value[1:-1].split(" OR ")
            ]
        if value.startswith('"'):
            value = json.loads(value)
        values = doc.get(field, [])
        return value in (values if isinstance(values, list) else [values])

    def facet(spec, docs):
        if spec["type"] == "query":
            members = [doc for doc in docs if matches(doc, spec["q"])]
            return {
                "count": len(members),
                **{
                    name: facet(nested, members)
                    for name, nested in spec.get("facet", {}).items()
                },
            }
        field = spec["field"]
        terms = set()
        for doc in docs:
            value = doc.get(field)
            if value:
                terms.update(value if isinstance(value, list) else [value])
        terms = sorted(terms)
        if spec["limit"] >= 0:
            terms = terms[:spec["limit"]]
        buckets = []
        for term in terms:
            members = [doc for doc in docs if matches(doc, f"{field}:{json.dumps(term)}")]
            buckets.append({
                "val": term, "count": len(members),
                **{
                    name: facet(nested, members)
                    for name, nested in spec.get("facet", {}).items()
                },
            })
        result = {"buckets": buckets}
        if spec.get("missing"):
            result["missing"] = {"count": sum(not doc.get(field) for doc in docs)}
        return result

    async def search(query, cursor=False):
        assert "type:institution" not in query["filter"]
        assert "type:holding" in query["filter"] or "type:person" in query["filter"]
        docs = [
            doc for doc in indexed_records
            if matches(doc, query["query"])
            and all(matches(doc, filt) for filt in query["filter"])
        ]
        docs.sort(key=lambda d: d["id"])
        raw = {"responseHeader": {"status": 0}}
        if "facet" in query:
            if not docs:
                raw["facets"] = {"count": 0}
                return SimpleNamespace(hits=0, docs=[], raw_response=raw)
            raw["facets"] = {
                name: facet(spec, docs) for name, spec in query["facet"].items()
            }
            return SimpleNamespace(hits=len(docs), docs=[], raw_response=raw)
        assert cursor is True
        raw["response"] = {"numFound": len(docs), "docs": docs}
        return Results(raw)

    mock = AsyncMock(side_effect=search)
    monkeypatch.setattr(iiif, "SolrConnection", SimpleNamespace(search=mock))
    return mock


@pytest.mark.endpoint
def test_complete_hierarchy(client, solr):
    _, info = client.get("/iiif/collections/info.json")
    assert info.status == 200
    assert [item["id"].split("/")[-2] for item in info.json["items"]] == ["people", "institutions"]
    _, root = client.get("/iiif/collections/institutions/")
    assert root.status == 200
    assert root.json["@context"] == iiif.IIIF_CONTEXT
    assert root.json["id"].endswith("/iiif/collections/institutions/")
    assert root.json["partOf"][0]["id"] == info.json["id"]
    assert len(root.json["items"]) == 1
    inst = root.json["items"][0]
    assert inst["label"] == {"none": ["Example Library (GB-Test)"]}
    _, resp = client.get(inst["id"])
    assert resp.status == 200
    assert resp.json["partOf"][0]["id"] == root.json["id"]
    homepage = resp.json["homepage"][0]
    assert homepage["id"].endswith("/institutions/123")
    assert homepage["type"] == "Text"
    assert homepage["format"] == "text/html"
    assert homepage["label"] == inst["label"]
    assert [r["id"].split("/")[-2] for r in resp.json["items"]] == [
        "prints", "manuscripts", "other",
    ]
    found = []
    for branch in resp.json["items"]:
        _, child = client.get(branch["id"])
        assert child.status == 200
        assert child.json["partOf"][0]["id"] == inst["id"]
        found.extend(item["id"] for item in child.json["items"])
    assert found == [
        "https://example.org/v2.json",
        "https://example.org/v3.json", "https://example.org/catalogue/",
        "https://example.org/unspecified", "https://example.org/unclassified",
    ]


@pytest.mark.endpoint
def test_holding_label_does_not_mutate_results(client, solr, indexed_records):
    original = deepcopy(indexed_records)
    _, resp = client.get("/iiif/collections/institutions/123/prints/")
    assert resp.status == 200
    assert "GB-Test Mus. 1" in resp.json["items"][0]["label"]["en"][0]
    assert indexed_records == original


@pytest.mark.endpoint
@pytest.mark.parametrize("embedded,expected", [
    ({"siglum_s": "GB-Test"}, "GB-Test"),
    ({}, "RISM institution 123"),
    (
        {"institution_name_s": "Embedded Library", "city_s": "Oxford", "siglum_s": "GB-Test"},
        "Embedded Library, Oxford (GB-Test)",
    ),
])
def test_embedded_institution_labels(client, solr, indexed_records, embedded, expected):
    indexed_records[:] = [
        record("holding_1", "holding", "manuscript", ["https://example.org/m"], **embedded)
    ]
    _, resp = client.get("/iiif/collections/institutions/")
    assert resp.status == 200
    assert resp.json["items"][0]["label"] == {"none": [expected]}
    assert solr.await_count == 1
    _, resp = client.get("/iiif/collections/institutions/123/")
    assert resp.json["label"] == {"none": [expected]}
    assert resp.json["homepage"][0]["label"] == {"none": [expected]}
    _, resp = client.get("/iiif/collections/institutions/123/manuscripts/")
    assert resp.json["partOf"][0]["label"] == {"none": [expected]}


@pytest.mark.endpoint
@pytest.mark.parametrize("total", [1, 249, 250, 251, 500, 501])
def test_subdivision_counts_references_not_documents(client, solr, indexed_records, total):
    uris = [f"https://example.org/{i}" for i in range(total)]
    indexed_records[:] = [
        record("holding_1", "holding", "printed", uris[:249]),
        record("holding_2", "holding", "printed", uris[249:]),
    ]
    path = "/iiif/collections/institutions/123/prints/"
    _, resp = client.get(path)
    assert resp.status == 200
    if total <= 250:
        assert [item["id"] for item in resp.json["items"]] == uris
        _, missing = client.get(path + "1/")
        assert missing.status == 404
        return
    assert len(resp.json["items"]) == (total + 249) // 250
    actual = []
    for number, child in enumerate(resp.json["items"], 1):
        assert child["id"].endswith(f"/prints/{number}/")
        _, subdivision = client.get(child["id"])
        assert subdivision.status == 200
        assert len(subdivision.json["items"]) <= 250
        assert subdivision.json["partOf"][0]["id"] == resp.json["id"]
        actual.extend(item["id"] for item in subdivision.json["items"])
    assert actual == uris
    _, missing = client.get(path + f"{len(resp.json['items']) + 1}/")
    assert missing.status == 404


@pytest.mark.endpoint
def test_duplicate_urls_use_first_holding_label(client, app, solr, indexed_records):
    url = "https://example.org/shared"
    first = record(
        "holding_a", "holding", "manuscript", [url, url],
        standard_titles_json=[{"title": "First title"}],
    )
    indexed_records[:] = [
        record(
            "holding_z", "holding", "manuscript", [url],
            standard_titles_json=[{"title": "Later title"}],
        ),
        first,
    ]
    original = deepcopy(indexed_records)
    _, resp = client.get("/iiif/collections/institutions/123/manuscripts/")
    assert resp.status == 200
    assert resp.json["items"] == [
        {"id": url, "type": "Manifest", "label": iiif.manifest_label(first, app.ctx.translations)}
    ]
    assert indexed_records == original


@pytest.mark.endpoint
@pytest.mark.parametrize("total", [250, 251])
def test_deduplication_precedes_subdivision(client, solr, indexed_records, total):
    urls = [f"https://example.org/{number}" for number in range(total)]
    indexed_records[:] = [
        record("holding_a", "holding", "manuscript", urls[:250] + [urls[0]]),
        record("holding_b", "holding", "manuscript", [urls[0]] + urls[250:] + [urls[-1]]),
    ]
    path = "/iiif/collections/institutions/123/manuscripts/"
    _, resp = client.get(path)
    assert resp.status == 200
    if total == 250:
        assert [item["id"] for item in resp.json["items"]] == urls
        _, missing = client.get(path + "1/")
        assert missing.status == 404
    else:
        assert len(resp.json["items"]) == 2
        actual = []
        for number, size in [(1, 250), (2, 1)]:
            _, child = client.get(path + f"{number}/")
            assert child.status == 200
            assert len(child.json["items"]) == size
            actual.extend(item["id"] for item in child.json["items"])
        assert actual == urls


@pytest.mark.endpoint
def test_deduplication_is_scoped_to_institution_and_material(client, solr, indexed_records):
    url = "https://example.org/shared"
    indexed_records[:] = [
        record("holding_1", "holding", "printed", [url, url]),
        record("holding_2", "holding", "manuscript", [url, url]),
        record("holding_3", "holding", "manuscript", [url, url], institution="institution_999"),
    ]
    for path in ["123/prints", "123/manuscripts", "999/manuscripts"]:
        _, resp = client.get(f"/iiif/collections/institutions/{path}/")
        assert resp.status == 200
        assert [item["id"] for item in resp.json["items"]] == [url]


@pytest.mark.endpoint
def test_deduplication_preserves_distinct_urls_and_contents_links(client, solr, indexed_records):
    urls = [
        "http://example.org/manifest",
        "https://example.org/manifest",
        "https://example.org/manifest/",
        "https://example.org/manifest?version=2",
    ]
    indexed_records[:] = [
        record("holding_1", "holding", "manuscript", urls + urls, is_contents_record_b=True)
    ]
    _, resp = client.get("/iiif/collections/institutions/123/manuscripts/")
    assert resp.status == 200
    assert [item["id"] for item in resp.json["items"]] == urls


@pytest.mark.endpoint
@pytest.mark.parametrize("accept", [
    "*/*", "application/json", "application/ld+json",
    f'application/ld+json;profile="{iiif.IIIF_CONTEXT}"',
])
def test_media_types_and_proxy_owned_cors(client, solr, accept):
    _, resp = client.get("/iiif/collections/info.json", headers={"Accept": accept})
    assert resp.status == 200
    assert resp.headers["content-type"].startswith(
        "application/json" if accept == "application/json" else "application/ld+json"
    )
    assert not any(key.lower().startswith("access-control-") for key in resp.headers)
    assert "vary" not in resp.headers
    assert "cache-control" not in resp.headers


@pytest.mark.endpoint
def test_negotiation_and_options_do_not_query_solr(client, solr):
    _, resp = client.get("/iiif/collections/info.json", headers={"Accept": "text/html"})
    assert resp.status == 406
    _, resp = client.options("/iiif/collections/")
    assert resp.status == 204
    assert not any(key.lower().startswith("access-control-") for key in resp.headers)
    solr.assert_not_awaited()


@pytest.mark.endpoint
def test_canonical_redirect_and_forwarded_ids(client, solr):
    headers = {"X-Forwarded-Proto": "https", "X-Forwarded-Host": "rism.online"}
    _, resp = client.get("/iiif/collections", headers=headers, allow_redirects=False)
    assert resp.status == 308
    assert resp.headers["location"] == "https://rism.online/iiif/collections/info.json"
    solr.assert_not_awaited()
    _, resp = client.get("/iiif/collections/info.json", headers=headers)
    assert resp.json["id"] == "https://rism.online/iiif/collections/info.json"
    assert all(item["id"].startswith("https://rism.online/") for item in resp.json["items"])
    _, resp = client.get("/iiif/collections/institutions/123/", headers=headers)
    assert resp.json["homepage"][0]["id"] == "https://rism.online/institutions/123"


@pytest.mark.endpoint
@pytest.mark.parametrize("suffix", [
    "institutions/999/", "institutions/123/unknown/", "institutions/123/prints/0/",
    "institutions/123/prints/-1/", "institutions/123/prints/01/",
    "institutions/123/prints/x/", "institutions/123/prints/99999999999999999999/",
    "institutions/bad/prints/", "unknown/path/",
])
def test_unknown_resources_are_json(client, solr, suffix):
    _, resp = client.get("/iiif/collections/" + suffix, headers={"Accept": "text/html"})
    # Negotiation precedes lookup for recognized routes.
    assert resp.status in (404, 406)
    assert isinstance(resp.json["message"], str)
    assert not any(key.lower().startswith("access-control-") for key in resp.headers)
    _, resp = client.get("/iiif/collections/" + suffix)
    assert resp.status == 404


@pytest.mark.endpoint
def test_backend_failure_is_not_an_empty_collection(client, solr):
    solr.side_effect = SolrError("unavailable")
    _, resp = client.get("/iiif/collections/institutions/")
    assert resp.status == 503
    assert "unavailable" in resp.json["message"]
    assert not any(key.lower().startswith("access-control-") for key in resp.headers)


@pytest.mark.endpoint
def test_empty_root_and_nonempty_branches(client, solr, indexed_records):
    indexed_records.clear()
    _, resp = client.get("/iiif/collections/institutions/")
    assert resp.status == 200
    assert resp.json["items"] == []
    indexed_records.append(record("holding_1", "holding", "manuscript", ["https://example.org/m"]))
    _, resp = client.get("/iiif/collections/institutions/123/")
    assert resp.status == 200
    assert len(resp.json["items"]) == 1
    assert resp.json["items"][0]["id"].endswith("/manuscripts/")
    _, resp = client.get("/iiif/collections/institutions/123/prints/")
    assert resp.status == 404


@pytest.mark.unit
def test_cursor_traversal_is_not_truncated(solr, indexed_records, monkeypatch):
    monkeypatch.setattr(iiif, "QUERY_PAGE_SIZE", 1)
    async def collect():
        return [doc async for doc in iiif.documents(iiif.selection("other"), ["id"])]
    docs = asyncio.run(collect())
    assert [d["id"] for d in docs] == ["holding_3", "holding_4", "holding_5"]
    assert solr.await_count == 1
    assert solr.call_args.kwargs == {"cursor": True}
    assert solr.call_args.args[0]["limit"] == 1


@pytest.mark.unit
@pytest.mark.parametrize("header,expected", [
    ({}, True),
    ({"partialResults": False}, True),
    ({"partialResults": "false"}, True),
    ({"partialResults": True}, False),
    ({"partialResults": "true"}, False),
    ({"partialResults": "omitted"}, False),
])
def test_check_complete_returns_bool(header, expected):
    result = SimpleNamespace(raw_response={"responseHeader": header})
    assert iiif.check_complete(result) is expected


@pytest.mark.unit
def test_partial_and_incomplete_results_fail(monkeypatch):
    async def collect():
        return [doc async for doc in iiif.documents(iiif.selection("prints"), ["id"])]
    for raw in [
        {"responseHeader": {"partialResults": True}, "nextCursorMark": "*"},
        {"responseHeader": {}, "nextCursorMark": "*"},
    ]:
        raw["response"] = {"numFound": 10, "docs": []}
        mock = AsyncMock(return_value=Results(raw))
        monkeypatch.setattr(iiif, "SolrConnection", SimpleNamespace(search=mock))
        with pytest.raises(SolrError):
            asyncio.run(collect())


@pytest.mark.unit
@pytest.mark.parametrize("partial_second_page", [False, True])
def test_small_asc_fetches_subsequent_cursor_pages(monkeypatch, partial_second_page):
    pages = [
        {
            "responseHeader": {},
            "response": {"numFound": 2, "docs": [{"id": "holding_1"}]},
            "nextCursorMark": "second",
        },
        {
            "responseHeader": {"partialResults": partial_second_page},
            "response": {"numFound": 2, "docs": [{"id": "holding_2"}]},
            "nextCursorMark": "end",
        },
    ]
    post = AsyncMock(side_effect=pages)
    monkeypatch.setattr(solr_client, "_post_data_to_solr", post)
    monkeypatch.setattr(
        iiif, "SolrConnection", solr_client.Solr("http://solr.invalid/collection")
    )
    monkeypatch.setattr(iiif, "QUERY_PAGE_SIZE", 1)

    async def collect():
        return [doc async for doc in iiif.documents(iiif.selection("prints"), ["id"])]

    if partial_second_page:
        with pytest.raises(SolrError, match="partial"):
            asyncio.run(collect())
    else:
        assert asyncio.run(collect()) == [{"id": "holding_1"}, {"id": "holding_2"}]
    assert post.await_count == 2


@pytest.mark.unit
def test_label_fallbacks_and_existing_components(app):
    doc = {"id": "holding_123", "siglum_s": "GB-Test"}
    label = iiif.manifest_label(doc, app.ctx.translations)
    assert "holding_123" in label["en"][0]
    doc["standard_titles_json"] = [{
        "title": "Title", "holding_siglum": "GB-Test", "holding_shelfmark": "Mus. 1",
    }]
    label = iiif.manifest_label(doc, app.ctx.translations)
    assert label["en"][0].count("GB-Test") == 1
    assert label["en"][0].count("Mus. 1") == 1


@pytest.mark.endpoint
def test_language_negotiation_and_custom_subdivision_size(
    client, app, solr, indexed_records, monkeypatch,
):
    monkeypatch.setitem(app.ctx.config, "iiif", {"subdivision_size": 1})
    indexed_records[1]["iiif_manifest_uris_sm"].append("https://example.org/another.json")
    _, resp = client.get(
        "/iiif/collections/institutions/123/prints/1/",
        headers={"X-API-Accept-Language": "de"},
    )
    assert resp.status == 200
    assert len(resp.json["items"]) == 1
    assert resp.json["label"] == {
        "de": [f"{value} 1–1" for value in app.ctx.translations["rism_online.printed"]["de"]]
    }
    assert set(resp.json["items"][0]["label"]) == {"de"}


@pytest.mark.unit
def test_navigation_labels_reuse_existing_translations(app):
    req = SimpleNamespace(
        app=app, headers={}, scheme="https", host="rism.online",
        ctx=SimpleNamespace(translations=app.ctx.translations),
    )
    assert iiif.root_reference(req)["label"] == {
        "en": ["RISM Online IIIF collections"],
    }
    for material, key in [
        ("prints", "rism_online.printed"),
        ("manuscripts", "rism_online.manuscript"),
        ("other", "records.other"),
    ]:
        ref = iiif.material_reference(req, "123", material)
        assert ref["label"] == app.ctx.translations[key]


@pytest.mark.endpoint
def test_head_and_method_errors(client, solr):
    _, resp = client.head("/iiif/collections/info.json")
    assert resp.status == 200
    assert not resp.body
    assert not any(key.lower().startswith("access-control-") for key in resp.headers)
    _, resp = client.post("/iiif/collections/")
    assert resp.status == 405
    assert isinstance(resp.json["message"], str)
    assert not any(key.lower().startswith("access-control-") for key in resp.headers)


@pytest.mark.endpoint
def test_institution_membership_does_not_leak_print_links(client, solr, indexed_records):
    indexed_records.append(
        record(
            "source_9", "source", "printed", ["https://example.org/wrong-copy"],
            institution="institution_999",
        )
    )
    _, resp = client.get("/iiif/collections/institutions/999/")
    assert resp.status == 404


@pytest.mark.endpoint
def test_institution_ids_are_not_restricted_to_numbers(client, solr, indexed_records):
    indexed_records[:] = [
        record(
            "holding_1", "holding", "manuscript", ["https://example.org/m"],
            institution="institution_custom-id",
        )
    ]
    _, resp = client.get("/iiif/collections/institutions/custom-id/")
    assert resp.status == 200
    _, resp = client.get("/iiif/collections/institutions/custom-id/manuscripts/")
    assert resp.status == 200


@pytest.mark.endpoint
def test_manuscripts_use_each_holdings_own_institution(
    client, solr, indexed_records,
):
    indexed_records.append(
        record(
            "holding_999", "holding", "manuscript", ["https://example.org/another-copy"],
            institution="institution_999", source_id="source_1",
        )
    )
    manuscript = next(doc for doc in indexed_records if doc["id"] == "source_1")
    manuscript["holding_institutions_ids"].append("institution_999")
    _, resp = client.get("/iiif/collections/institutions/999/manuscripts/")
    assert resp.status == 200
    assert [item["id"] for item in resp.json["items"]] == ["https://example.org/another-copy"]
    _, resp = client.get("/iiif/collections/institutions/123/manuscripts/")
    assert [item["id"] for item in resp.json["items"]] == ["https://example.org/v3.json"]


@pytest.mark.endpoint
def test_malformed_indexed_references_fail_visibly(client, solr, indexed_records):
    indexed_records[1]["iiif_manifest_uris_sm"] = ["https://example.org/m", None]
    _, resp = client.get("/iiif/collections/institutions/123/prints/")
    assert resp.status == 503


@pytest.mark.endpoint
@pytest.mark.parametrize("method,path,status", [
    ("get", "/iiif/collections/info.json", 200),
    ("head", "/iiif/collections/info.json", 200),
    ("get", "/iiif/collections/", 308),
    ("options", "/iiif/collections/", 204),
    ("get", "/iiif/collections", 308),
    ("get", "/iiif/collections/unknown/path/", 404),
    ("get", "/iiif/collections/institutions/999/", 404),
    ("post", "/iiif/collections/", 405),
])
def test_proxy_owns_response_policy_headers(client, solr, method, path, status):
    _, resp = getattr(client, method)(path, allow_redirects=False)
    assert resp.status == status
    assert "vary" not in resp.headers
    assert "cache-control" not in resp.headers
    assert not any(key.lower().startswith("access-control-") for key in resp.headers)
