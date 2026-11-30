"""Authority Collection discovery, using the same holdings as the IIIF API."""

import json

from small_asc.client import SolrError

from search_server.helpers.identifiers import get_identifier, strip_prefix
from search_server.helpers.solr_connection import SolrConnection
from search_server.resources.iiif.collections import (
    ELIGIBLE_HOLDING_FILTERS,
    check_complete,
)

IIIF_COLLECTION_TYPE = "http://iiif.io/api/presentation/3#Collection"


async def eligible_authority_ids(record_type: str, client=None) -> set[str]:
    """Bulk eligibility for export: one facet query per authority worker."""
    fields = (
        ["institution_id"]
        if record_type == "institution"
        else ["creator_id", "all_related_people_ids"]
    )
    result = await SolrConnection.search(
        {
            "query": "*:*",
            "filter": ELIGIBLE_HOLDING_FILTERS,
            "limit": 0,
            "facet": {
                field: {"type": "terms", "field": field, "limit": -1, "mincount": 1}
                for field in fields
            },
        },
        client=client,
    )
    if not check_complete(result):
        raise SolrError("Incomplete IIIF authority eligibility")
    facets = result.raw_response["facets"]
    return {
        bucket["val"] for field in fields for bucket in facets[field]["buckets"]
    }


async def authority_collection(
    obj: dict, context: dict, record_type: str
) -> dict | None:
    """Return a reference only for a nonempty RISM authority Collection."""
    if not context.get("direct_request") or "project_s" in obj:
        return None

    ident = obj["id"]
    eligible = context.get("iiif_eligible_ids")

    if eligible is not None:
        available = ident in eligible
    else:
        filters = ELIGIBLE_HOLDING_FILTERS.copy()
        quoted = json.dumps(ident)
        if record_type == "institution":
            filters.append(f"institution_id:{quoted}")
        else:
            filters.append(f"(creator_id:{quoted} OR all_related_people_ids:{quoted})")
        result = await SolrConnection.search(
            {"query": "*:*", "filter": filters, "limit": 0},
            client=context.get("client"),
        )
        if not check_complete(result):
            raise SolrError("Incomplete IIIF authority eligibility")
        available = result.hits > 0

    if not available:
        return None

    route = "iiif.institution" if record_type == "institution" else "iiif.person"

    return {
        "id": get_identifier(
            context["request"], route, **{f"{record_type}_id": strip_prefix(ident)}
        ).rstrip("/")
        + "/",
        "type": IIIF_COLLECTION_TYPE,
        "label": {"en": ["Browse digitized sources"]},
    }
