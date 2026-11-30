"""People Collections selected entirely from indexed holding relationships."""

import json

from sanic.exceptions import NotFound
from small_asc.client import SolrError

from search_server.helpers.formatters import (
    format_institution_label,
    format_person_label,
)
from search_server.helpers.identifiers import get_identifier
from search_server.resources.iiif import collections as common

RELATIONSHIPS = {"composer": "records.composer", "other": "records.other"}
PRINT_FIELDS = common.MANIFEST_FIELDS + [
    "institution_id",
    "institution_name_s",
    "city_s",
    "holding_id",
]


def relationship_filters(person_id: str, relationship: str) -> list[str]:
    if relationship not in RELATIONSHIPS:
        raise NotFound("Unknown IIIF person relationship")
    ident = json.dumps(f"person_{person_id}")
    if relationship == "composer":
        return [f"creator_id:{ident}"]
    return [f"all_related_people_ids:{ident}", f"-creator_id:{ident}"]


def selection(
    person_id: str, relationship: str, material: str | None = None
) -> list[str]:
    return common.selection(material) + relationship_filters(person_id, relationship)


async def people_ids() -> list[str]:
    result = await common.SolrConnection.search(
        {
            "query": "*:*",
            "filter": common.ELIGIBLE_HOLDING_FILTERS,
            "limit": 0,
            "facet": {
                name: {"type": "terms", "field": field, "limit": -1, "mincount": 1}
                for name, field in (
                    ("creators", "creator_id"),
                    ("people", "all_related_people_ids"),
                )
            },
        }
    )
    if not common.check_complete(result):
        raise SolrError("Solr returned partial IIIF people results")
    if not result.hits:
        return []
    facets = result.raw_response["facets"]
    return sorted(
        {
            bucket["val"].removeprefix("person_")
            for name in ("creators", "people")
            for bucket in facets[name]["buckets"]
        }
    )


async def person_labels(ids: list[str]) -> dict[str, dict]:
    labels = {ident: {"none": [f"RISM person {ident}"]} for ident in ids}
    for start in range(0, len(ids), common.QUERY_PAGE_SIZE):
        batch = ids[start : start + common.QUERY_PAGE_SIZE]
        filters = [
            "type:person",
            "-project_s:*",
            "id:("
            + " OR ".join(json.dumps(f"person_{ident}") for ident in batch)
            + ")",
        ]
        async for doc in common.documents(
            filters, ["id", "name_s", "date_statement_s"]
        ):
            if doc.get("name_s"):
                labels[doc["id"].removeprefix("person_")] = {
                    "none": [format_person_label(doc)]
                }
    return labels


def person_reference(req, person_id: str, label: dict) -> dict:
    return {
        "id": get_identifier(req, "iiif.person", person_id=person_id).rstrip("/") + "/",
        "type": "Collection",
        "label": label,
    }


def relationship_reference(req, person_id: str, relationship: str) -> dict:
    return {
        "id": get_identifier(
            req,
            "iiif.person_relationship",
            person_id=person_id,
            relationship=relationship,
        ).rstrip("/")
        + "/",
        "type": "Collection",
        "label": req.ctx.translations[RELATIONSHIPS[relationship]],
    }


def material_reference(
    req, person_id: str, relationship: str, material: str, total: int | None = None
) -> dict:
    return {
        "id": get_identifier(
            req,
            "iiif.person_material",
            person_id=person_id,
            relationship=relationship,
            material=material,
        ).rstrip("/")
        + "/",
        "type": "Collection",
        "label": common.material_label(req, material, total),
    }


async def build_people(req, page: str | None = None) -> dict:
    number = common.page_number(page)
    ids = await people_ids()
    size = common.subdivision_size(req)
    directory = common.directory_reference(req, "people")
    reference = directory
    parent = common.root_reference(req)
    if number is not None:
        if len(ids) <= size or (number - 1) * size >= len(ids):
            raise NotFound("Unknown IIIF people directory subdivision")
        reference = common.numbered_reference(
            req,
            directory,
            number,
            len(ids),
            "iiif.people_page",
            {},
        )
        parent = directory
        ids = ids[(number - 1) * size : number * size]
    elif len(ids) > size:
        return common.collection(
            directory,
            [
                common.numbered_reference(
                    req,
                    directory,
                    number,
                    len(ids),
                    "iiif.people_page",
                    {},
                )
                for number in range(1, (len(ids) + size - 1) // size + 1)
            ],
            parent,
        )
    labels = await person_labels(ids)
    return common.collection(
        reference,
        [person_reference(req, ident, labels[ident]) for ident in ids],
        parent,
    )


async def person_relationships(person_id: str) -> dict[str, set[str]]:
    result = await common.SolrConnection.search(
        {
            "query": "*:*",
            "filter": common.ELIGIBLE_HOLDING_FILTERS,
            "limit": 0,
            "facet": {
                relationship: {
                    "type": "query",
                    "q": " AND ".join(relationship_filters(person_id, relationship)),
                    "facet": {
                        "materials": {
                            "type": "terms",
                            "field": "source_type_s",
                            "limit": -1,
                            "mincount": 1,
                            "missing": True,
                        }
                    },
                }
                for relationship in RELATIONSHIPS
            },
        }
    )
    if not common.check_complete(result):
        raise SolrError("Solr returned partial IIIF person results")
    if not result.hits:
        return {}
    relationships = {}
    for relationship in RELATIONSHIPS:
        facet = result.raw_response["facets"][relationship]
        if not facet["count"]:
            continue
        types = facet["materials"]
        materials = {
            {"printed": "prints", "manuscript": "manuscripts"}.get(term["val"], "other")
            for term in types["buckets"]
        }
        if types.get("missing", {}).get("count", 0):
            materials.add("other")
        relationships[relationship] = materials
    return relationships


async def build_person(req, person_id: str) -> dict:
    relationships = await person_relationships(person_id)
    if not relationships:
        raise NotFound("Unknown or empty IIIF person collection")
    labels = await person_labels([person_id])
    result = common.collection(
        person_reference(req, person_id, labels[person_id]),
        [
            relationship_reference(req, person_id, role)
            for role in RELATIONSHIPS
            if role in relationships
        ],
        common.directory_reference(req, "people"),
    )
    result["homepage"] = [
        {
            "id": get_identifier(req, "people.person", person_id=person_id),
            "type": "Text",
            "label": labels[person_id],
            "format": "text/html",
        }
    ]
    return result


async def build_relationship(req, person_id: str, relationship: str) -> dict:
    if relationship not in RELATIONSHIPS:
        raise NotFound("Unknown IIIF person relationship")
    relationships = await person_relationships(person_id)
    if relationship not in relationships:
        raise NotFound("Unknown or empty IIIF person relationship")
    labels = await person_labels([person_id])
    return common.collection(
        relationship_reference(req, person_id, relationship),
        [
            material_reference(
                req,
                person_id,
                relationship,
                material,
                len(
                    await common.manifest_items(
                        req, selection(person_id, relationship, material)
                    )
                ),
            )
            for material in common.MATERIALS
            if material in relationships[relationship]
        ],
        person_reference(req, person_id, labels[person_id]),
    )


def print_holding_label(doc: dict, translations: dict) -> dict:
    identifier = doc.get("shelfmark_s") or doc.get("holding_id") or doc["id"]
    return {"none": [f"{format_institution_label(doc)}, {identifier}"]}


async def build_material(
    req,
    person_id: str,
    relationship: str,
    material: str,
    page: str | None = None,
) -> dict:
    filters = selection(person_id, relationship, material)
    if material == "prints":
        items = await common.manifest_items(
            req, filters, PRINT_FIELDS, print_holding_label
        )
    else:
        items = await common.manifest_items(req, filters)
    if not items:
        raise NotFound("Unknown or empty IIIF person material collection")
    return common.collection_listing(
        req,
        material_reference(req, person_id, relationship, material, len(items)),
        items,
        relationship_reference(req, person_id, relationship),
        page,
        "iiif.person_subdivision",
        {"person_id": person_id, "relationship": relationship, "material": material},
        page_label=common.material_label(req, material),
    )
