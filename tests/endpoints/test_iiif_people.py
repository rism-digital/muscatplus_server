import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest
from small_asc.client import SolrError

from tests.endpoints import test_iiif_collections as fixtures

indexed_records = fixtures.indexed_records
solr = fixtures.solr
record = fixtures.record


@pytest.mark.endpoint
@pytest.mark.parametrize("source_type,material,key", [
    ("printed", "prints", "rism_online.printed"),
    ("manuscript", "manuscripts", "rism_online.manuscript"),
    (None, "other", "records.other"),
])
@pytest.mark.parametrize("total", [250, 251, 1234])
@pytest.mark.parametrize("parent", [
    "/iiif/collections/institutions/123/",
    "/iiif/collections/people/1/composer/",
    "/iiif/collections/people/2/other/",
])
def test_material_labels_count_unique_manifests(
    app, client, solr, indexed_records, parent, total, source_type, material, key,
):
    urls = [f"https://example.org/{i}" for i in range(total)]
    indexed_records[:] = [
        record(
            f"holding_{i}", "holding", source_type, urls + [urls[0]],
            creator_id="person_1", all_related_people_ids=["person_1", "person_2"],
        )
        for i in range(2)
    ]
    indexed_records.append(record(
        "holding_external", "holding", source_type, ["https://example.org/excluded"],
        creator_id="person_1", all_related_people_ids=["person_1", "person_2"],
        project_s="diamm",
    ))
    expected = {
        lang: [f"{label} ({total:,})" for label in labels]
        for lang, labels in app.ctx.translations[key].items()
    }
    _, response = client.get(parent)
    assert response.status == 200
    assert response.json["items"][0]["label"] == expected
    _, branch = client.get(parent + material + "/")
    assert branch.status == 200
    assert branch.json["label"] == expected
    if total > 250:
        _, page = client.get(parent + material + "/1/")
        assert page.status == 200
        assert page.json["partOf"][0]["label"] == expected
        assert page.json["label"] == {
            lang: [f"{label} 1–250" for label in labels]
            for lang, labels in app.ctx.translations[key].items()
        }


@pytest.fixture
def people_records(indexed_records):
    indexed_records[:] = [
        {"id": "person_1", "type": "person", "name_s": "Composer", "date_statement_s": "1700–1780"},
        {"id": "person_2", "type": "person", "name_s": "Writer"},
        {"id": "person_3", "type": "person", "name_s": "Owner"},
        record(
            "holding_1", "holding", "printed", ["https://example.org/print"] * 2,
            creator_id="person_1", all_related_people_ids=["person_1", "person_2", "person_3"],
            institution_name_s="Example Library", siglum_s="GB-Test",
            shelfmark_s="Mus. 1",
        ),
        record(
            "holding_2", "holding", "manuscript", ["https://example.org/ms"],
            creator_id="person_1", all_related_people_ids=["person_1", "person_2"],
        ),
        record(
            "holding_3", "holding", "composite", ["https://example.org/composite"],
            creator_id="person_2", all_related_people_ids=["person_1", "person_2"],
        ),
        record(
            "holding_4", "holding", "manuscript", ["https://example.org/owner"],
            all_related_people_ids=["person_3"],
        ),
        record(
            "holding_5", "holding", "manuscript", ["https://example.org/missing"],
            all_related_people_ids=["person_99"],
        ),
        record(
            "source_1", "source", "printed", ["https://example.org/source-only"],
            creator_id="person_4", all_related_people_ids=["person_4"],
        ),
        record(
            "holding_external", "holding", "printed", ["https://example.org/external"],
            creator_id="person_4", all_related_people_ids=["person_4"], project_s="diamm",
        ),
    ]
    return indexed_records


@pytest.mark.endpoint
def test_people_hierarchy(client, solr, people_records):
    original = deepcopy(people_records)
    _, directory = client.get("/iiif/collections/people/")
    assert directory.status == 200
    assert [item["id"].split("/")[-2] for item in directory.json["items"]] == ["1", "2", "3", "99"]
    assert directory.json["partOf"][0]["id"].endswith("/info.json")
    _, person = client.get("/iiif/collections/people/1/")
    assert person.status == 200
    assert person.json["label"] == {"none": ["Composer (1700–1780)"]}
    assert person.json["homepage"][0]["id"].endswith("/people/1")
    assert [item["id"].split("/")[-2] for item in person.json["items"]] == ["composer", "other"]
    _, role = client.get("/iiif/collections/people/1/composer/")
    assert role.status == 200
    assert [item["id"].split("/")[-2] for item in role.json["items"]] == ["prints", "manuscripts"]
    _, prints = client.get("/iiif/collections/people/1/composer/prints/")
    assert prints.status == 200
    assert prints.json["items"] == [{
        "id": "https://example.org/print", "type": "Manifest",
        "label": {"none": ["Example Library (GB-Test), Mus. 1"]},
    }]
    assert prints.json["partOf"][0]["id"].endswith("/people/1/composer/")
    _, other = client.get("/iiif/collections/people/1/other/other/")
    assert [item["id"] for item in other.json["items"]] == ["https://example.org/composite"]
    assert people_records == original


@pytest.mark.endpoint
def test_creator_is_excluded_from_other_for_the_same_holding(client, solr, people_records):
    _, resp = client.get("/iiif/collections/people/1/other/prints/")
    assert resp.status == 404
    _, resp = client.get("/iiif/collections/people/2/other/prints/")
    assert resp.status == 200
    assert [item["id"] for item in resp.json["items"]] == ["https://example.org/print"]
    _, resp = client.get("/iiif/collections/people/3/")
    assert [item["id"].split("/")[-2] for item in resp.json["items"]] == ["other"]


@pytest.mark.endpoint
def test_person_authority_fallback_and_inherited_people(client, solr, people_records):
    _, resp = client.get("/iiif/collections/people/99/")
    assert resp.status == 200
    assert resp.json["label"] == {"none": ["RISM person 99"]}
    _, resp = client.get("/iiif/collections/people/99/other/manuscripts/")
    assert [item["id"] for item in resp.json["items"]] == ["https://example.org/missing"]
    _, resp = client.get("/iiif/collections/people/4/")
    assert resp.status == 404


@pytest.mark.endpoint
def test_empty_people_directory(client, solr, indexed_records):
    _, resp = client.get("/iiif/collections/people/")
    assert resp.status == 200
    assert resp.json["items"] == []


@pytest.mark.endpoint
@pytest.mark.parametrize("total", [250, 251, 501])
def test_people_manifest_subdivision_and_deduplication(client, solr, indexed_records, total):
    urls = [f"https://example.org/{i}" for i in range(total)]
    indexed_records[:] = [
        record(
            "holding_1", "holding", "printed", urls[:250] + [urls[0]],
            creator_id="person_1", all_related_people_ids=["person_1", "person_2"],
        ),
        record(
            "holding_2", "holding", "printed", [urls[0]] + urls[250:],
            creator_id="person_1", all_related_people_ids=["person_1", "person_2"],
        ),
    ]
    for role, ident in [("composer", "1"), ("other", "2")]:
        path = f"/iiif/collections/people/{ident}/{role}/prints/"
        _, resp = client.get(path)
        assert resp.status == 200
        if total <= 250:
            assert [item["id"] for item in resp.json["items"]] == urls
            _, resp = client.get(path + "1/")
            assert resp.status == 404
        else:
            assert len(resp.json["items"]) == (total + 249) // 250
            actual = []
            for number in range(1, len(resp.json["items"]) + 1):
                _, child = client.get(path + f"{number}/")
                assert child.status == 200
                assert len(child.json["items"]) <= 250
                assert child.json["partOf"][0]["id"] == resp.json["id"]
                actual.extend(item["id"] for item in child.json["items"])
            assert actual == urls


@pytest.mark.endpoint
def test_paged_directory_uses_bulk_authorities_for_the_selected_page(client, solr, indexed_records):
    people = [f"person_{i}" for i in range(251)]
    indexed_records[:] = [
        record("holding_1", "holding", "printed", ["https://example.org/m"], all_related_people_ids=people),
        *[{"id": ident, "type": "person", "name_s": ident} for ident in people],
    ]
    _, root = client.get("/iiif/collections/people/")
    assert root.status == 200
    assert len(root.json["items"]) == 2
    assert root.json["items"][0]["id"].endswith("/people/pages/1/")
    assert solr.await_count == 1
    ids = []
    for page in [1, 2]:
        _, resp = client.get(f"/iiif/collections/people/pages/{page}/")
        assert resp.status == 200
        assert resp.json["partOf"][0]["id"] == root.json["id"]
        ids.extend(item["id"].split("/")[-2] for item in resp.json["items"])
    assert ids == sorted(str(i) for i in range(251))
    assert solr.await_count == 5  # One facet + one bulk authority query per page.
    _, resp = client.get("/iiif/collections/people/pages/3/")
    assert resp.status == 404


@pytest.mark.endpoint
def test_print_identifier_fallback(client, solr, people_records):
    holding = next(doc for doc in people_records if doc["id"] == "holding_1")
    del holding["shelfmark_s"]
    holding["holding_id"] = "holding_10"
    _, resp = client.get("/iiif/collections/people/1/composer/prints/")
    assert resp.status == 200
    assert resp.json["items"][0]["label"] == {"none": ["Example Library (GB-Test), holding_10"]}


@pytest.mark.endpoint
@pytest.mark.parametrize("suffix", [
    "555/", "1/unknown/", "1/composer/unknown/", "1/composer/prints/0/",
    "1/composer/prints/01/", "1/composer/prints/no/", "1/composer/prints/999/",
    "pages/0/", "pages/01/", "pages/no/", "pages/1/",
])
def test_people_unknown_collections(client, solr, people_records, suffix):
    _, resp = client.get("/iiif/collections/people/" + suffix)
    assert resp.status == 404
    assert isinstance(resp.json["message"], str)


@pytest.mark.endpoint
def test_people_forwarding_negotiation_and_proxy_headers(client, solr, people_records):
    headers = {
        "X-Forwarded-Host": "rism.online", "X-Forwarded-Proto": "https",
        "Accept": "application/json", "X-API-Accept-Language": "de",
    }
    _, resp = client.get("/iiif/collections/people/1/composer/prints/", headers=headers)
    assert resp.status == 200
    assert resp.json["id"] == "https://rism.online/iiif/collections/people/1/composer/prints/"
    assert "de" in resp.json["label"]
    assert resp.headers["content-type"].startswith("application/json")
    assert "vary" not in resp.headers
    assert "cache-control" not in resp.headers
    assert not any(name.lower().startswith("access-control-") for name in resp.headers)
    _, resp = client.get("/iiif/collections/people/1/", headers={"Accept": "text/html"})
    assert resp.status == 406
    _, resp = client.options("/iiif/collections/people/1/")
    assert resp.status == 204
    _, resp = client.head("/iiif/collections/people/1/")
    assert resp.status == 200
    assert not resp.body


@pytest.mark.endpoint
def test_people_backend_error(client, solr, people_records):
    solr.side_effect = SolrError("unavailable")
    _, resp = client.get("/iiif/collections/people/")
    assert resp.status == 503


@pytest.mark.endpoint
@pytest.mark.parametrize("source_type", ["composite", "unspecified", None])
def test_people_other_material_types(client, solr, indexed_records, source_type):
    indexed_records[:] = [
        record(
            "holding_1", "holding", source_type, ["https://example.org/other"],
            all_related_people_ids=["person_1"],
        )
    ]
    _, role = client.get("/iiif/collections/people/1/other/")
    assert role.status == 200
    assert len(role.json["items"]) == 1
    assert role.json["items"][0]["id"].endswith("/people/1/other/other/")
    _, material = client.get("/iiif/collections/people/1/other/other/")
    assert material.status == 200
    assert [item["id"] for item in material.json["items"]] == ["https://example.org/other"]


@pytest.mark.endpoint
def test_same_manifest_can_appear_in_different_roles_and_for_different_people(
    client, solr, indexed_records,
):
    url = "https://example.org/shared"
    indexed_records[:] = [
        record(
            "holding_1", "holding", "manuscript", [url, url],
            creator_id="person_1", all_related_people_ids=["person_1", "person_2"],
        ),
        record(
            "holding_2", "holding", "manuscript", [url, url],
            creator_id="person_2", all_related_people_ids=["person_1", "person_2"],
        ),
    ]
    for ident, role in [("1", "composer"), ("1", "other"), ("2", "composer"), ("2", "other")]:
        _, resp = client.get(f"/iiif/collections/people/{ident}/{role}/manuscripts/")
        assert resp.status == 200
        assert [item["id"] for item in resp.json["items"]] == [url]


@pytest.mark.unit
def test_people_verification_matches_independent_fixture_data(app, solr, people_records):
    from scripts.verify_iiif_collections import verify_people

    req = SimpleNamespace(
        app=app, headers={}, scheme="https", host="rism.online",
        ctx=SimpleNamespace(translations=app.ctx.translations),
    )
    holdings = [
        doc for doc in people_records
        if doc["type"] == "holding" and "project_s" not in doc
    ]
    result = asyncio.run(verify_people(req, holdings, None))
    assert result["eligible_people"] == 4
    assert result["people_verified"] == 4
    assert result["holding_person_fields_available"] is True
