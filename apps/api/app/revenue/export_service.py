from app.demo import demo_pipeline_query
from app.external import JsonMap
from app.records import records_by_type, records_from_query, string_field


def pipeline_export_snapshot(tenant_id: str) -> JsonMap:
    records = tuple(
        record
        for record in records_from_query(demo_pipeline_query(tenant_id))
        if string_field(record, "tenant_id") == tenant_id
    )
    exports = records_by_type(records, "export_job")
    export = next(
        (
            record
            for record in exports
            if string_field(record, "id") == "export_pipeline_snapshot"
        ),
        None,
    )
    if (
        export is None
        or string_field(export, "export_type") != "pipeline_snapshot"
        or string_field(export, "status") != "ready"
    ):
        raise RuntimeError("PIPELINE_EXPORT_NOT_READY")
    deals = records_by_type(records, "deal")
    return {
        "export": {
            "id": string_field(export, "id"),
            "exportType": string_field(export, "export_type"),
            "status": string_field(export, "status"),
            "recordCount": len(deals),
        },
        "rows": [
            {
                "id": string_field(deal, "id"),
                "name": string_field(deal, "name"),
                "stage": string_field(deal, "stage"),
                "status": string_field(deal, "status"),
                "owner": string_field(deal, "owner_name"),
                "closeDate": string_field(deal, "close_date"),
                "amountUsd": deal.get("amount_usd"),
            }
            for deal in deals
        ],
    }
