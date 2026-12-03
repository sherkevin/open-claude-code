"""D03-02 销售合同、区域和交付口径的本地合成检查。

This is a local contract check, not customer acceptance. It does not call a
model, an MCP server, the network or a customer account. All dataset codes,
fields and values below are invented. The test reuses only the host's existing
strict count/matrix projections to check that a contract result cannot be
presented as an order result and that region/delivery columns are bound
exactly. No customer schema, field or value is copied or inferred.
"""
from __future__ import annotations

import copy
import json

from app.huawi_aggregate_receipt import count_receipt_metadata, project_count_receipt
from app.huawi_matrix_projection import matrix_receipt_metadata, project_matrix_result
from app.runtime import result_fact_metadata

CONTRACT = "SYNTH_CONTRACT_V1"
ORDER = "SYNTH_SALES_ORDER_V1"

CONTRACT_QUERY = {
    "dataset": CONTRACT,
    "select": [
        {"field": "contract_code"},
        {"field": "region_code"},
        {"field": "delivery_region_code"},
        {"field": "delivery_date"},
    ],
    "filters": [{"field": "region_code", "op": "eq", "value": "SYNTH-R1"}],
    "group_by": [],
    "order_by": [],
    "page": 1,
    "rows": 20,
}

CONTRACT_COLUMNS = [
    {"name": "contract_code", "label": "合同编号", "type": "string"},
    {"name": "region_code", "label": "客户区域编码", "type": "string"},
    {"name": "delivery_region_code", "label": "送货区域编码", "type": "string"},
    {"name": "delivery_date", "label": "交付日期", "type": "string"},
]

CONTRACT_ROWS = [
    ["SYNTH-CT-001", "SYNTH-R1", "SYNTH-DR-01", "2027-01-15"],
    ["SYNTH-CT-002", "SYNTH-R1", "SYNTH-DR-02", "2027-02-01"],
]

COUNT_QUERY = {
    "dataset": CONTRACT,
    "select": [{"field": "*", "aggregate": "count", "alias": "contract_count"}],
    "filters": [],
    "group_by": [],
    "order_by": [],
    "page": 1,
    "rows": 20,
}

FILTERED_COUNT_QUERY = {
    **copy.deepcopy(COUNT_QUERY),
    "filters": [{"field": "region_code", "op": "eq", "value": "SYNTH-R1"}],
}

COUNT_COLUMNS = [
    {"name": "contract_count", "label": "合同记录数", "type": "integer"},
]

FAILURE = {"isError": True, "content": [{"type": "text", "text": "QUERY_EXECUTION_FAILED"}]}


def contract_payload(data=None, **overrides):
    value = {
        "dataset": CONTRACT,
        "columns": copy.deepcopy(CONTRACT_COLUMNS),
        "data": copy.deepcopy(CONTRACT_ROWS) if data is None else data,
        "rows": 20,
        "page": 1,
        "has_more": False,
    }
    value.update(overrides)
    return value


def count_payload(dataset=CONTRACT, value=3):
    return {
        "dataset": dataset,
        "columns": copy.deepcopy(COUNT_COLUMNS),
        "data": [[value]],
        "rows": 20,
        "page": 1,
        "has_more": False,
    }


def envelope(value):
    return {"content": [], "structuredContent": copy.deepcopy(value)}


def test_contract_count_is_not_an_order_count():
    receipt = project_count_receipt(copy.deepcopy(COUNT_QUERY), envelope(count_payload()))
    assert receipt is not None
    assert receipt["dataset"] == CONTRACT
    assert receipt["counts"] == [
        {"alias": "contract_count", "field": "*", "aggregate": "count", "value": 3}
    ]

    zero = count_receipt_metadata(
        copy.deepcopy(COUNT_QUERY), envelope(count_payload(value=0)), []
    )
    assert zero["count_receipt"]["counts"][0]["value"] == 0
    assert zero["business_result"]["rows"] == [{"contract_count": 0}]

    order_reply = envelope(count_payload(dataset=ORDER, value=9))
    assert project_count_receipt(copy.deepcopy(COUNT_QUERY), order_reply) is None
    meta = result_fact_metadata(True, order_reply, [], copy.deepcopy(COUNT_QUERY))
    assert "count_receipt" not in meta
    assert "business_result" not in meta
    assert "matrix_receipt" not in meta

    order_query = copy.deepcopy(COUNT_QUERY)
    order_query["dataset"] = ORDER
    assert project_count_receipt(order_query, envelope(count_payload())) is None


def test_contract_business_key_binds_exactly():
    projection = project_matrix_result(
        copy.deepcopy(CONTRACT_QUERY), envelope(contract_payload())
    )
    assert projection is not None
    assert projection["dataset"] == CONTRACT
    assert [column["name"] for column in projection["columns"]] == [
        "contract_code",
        "region_code",
        "delivery_region_code",
        "delivery_date",
    ]
    assert projection["rows"][0] == {
        "contract_code": "SYNTH-CT-001",
        "region_code": "SYNTH-R1",
        "delivery_region_code": "SYNTH-DR-01",
        "delivery_date": "2027-01-15",
    }

    meta = result_fact_metadata(
        True, envelope(contract_payload()), [], copy.deepcopy(CONTRACT_QUERY)
    )
    assert meta["matrix_receipt"]["dataset"] == CONTRACT
    assert meta["business_result"]["rows"][0]["contract_code"] == "SYNTH-CT-001"

    order_key = contract_payload()
    order_key["columns"][0]["name"] = "order_code"
    assert project_matrix_result(
        copy.deepcopy(CONTRACT_QUERY), envelope(order_key)
    ) is None

    customer_region = contract_payload()
    customer_region["columns"][1]["name"] = "customer_region_code"
    assert project_matrix_result(
        copy.deepcopy(CONTRACT_QUERY), envelope(customer_region)
    ) is None

    extra = contract_payload()
    extra["columns"].append({"name": "internal_note", "label": "内部备注", "type": "string"})
    assert project_matrix_result(copy.deepcopy(CONTRACT_QUERY), envelope(extra)) is None


def test_region_filter_is_marked_unverified_and_empty_is_not_zero():
    projection = project_matrix_result(
        copy.deepcopy(CONTRACT_QUERY), envelope(contract_payload())
    )
    assert projection["filtered"] is True
    assert projection["scope_verified"] is False
    assert projection["global_coverage"] is False
    assert projection["complete"] is None
    assert projection["pagination_completeness"] == "requires_separate_proof"

    meta = result_fact_metadata(
        True, envelope(contract_payload()), [], copy.deepcopy(CONTRACT_QUERY)
    )
    assert meta["matrix_receipt"]["filtered"] is True
    assert meta["matrix_receipt"]["scope_verified"] is False
    assert "SYNTH-R1" not in json.dumps(meta["matrix_receipt"], ensure_ascii=False)

    empty = envelope(contract_payload(data=[], total=0))
    empty_projection = project_matrix_result(copy.deepcopy(CONTRACT_QUERY), empty)
    assert empty_projection["classification"] == "valid_empty_result"
    assert empty_projection["empty"] is True
    assert empty_projection["zero_cell_count"] == 0
    empty_meta = result_fact_metadata(True, empty, [], copy.deepcopy(CONTRACT_QUERY))
    assert empty_meta["business_result"]["rows"] == []
    assert "count_receipt" not in empty_meta

    assert project_matrix_result(copy.deepcopy(CONTRACT_QUERY), FAILURE) is None
    failed_meta = result_fact_metadata(True, FAILURE, [], copy.deepcopy(CONTRACT_QUERY))
    assert "matrix_receipt" not in failed_meta
    assert "business_result" not in failed_meta
    assert "count_receipt" not in failed_meta


def test_delivery_columns_do_not_substitute_order_or_customer_region():
    projection = project_matrix_result(
        copy.deepcopy(CONTRACT_QUERY), envelope(contract_payload())
    )
    assert projection["rows"][1] == {
        "contract_code": "SYNTH-CT-002",
        "region_code": "SYNTH-R1",
        "delivery_region_code": "SYNTH-DR-02",
        "delivery_date": "2027-02-01",
    }

    substitutes = [
        (2, "order_region_code"),
        (2, "delivery_region"),
        (3, "order_date"),
    ]
    for index, name in substitutes:
        payload = contract_payload()
        payload["columns"][index]["name"] = name
        assert project_matrix_result(
            copy.deepcopy(CONTRACT_QUERY), envelope(payload)
        ) is None

    missing_delivery = contract_payload()
    missing_delivery["columns"].pop(2)
    assert project_matrix_result(
        copy.deepcopy(CONTRACT_QUERY), envelope(missing_delivery)
    ) is None


def test_filtered_contract_count_binds_request_digest_not_order_scope():
    receipt = project_count_receipt(
        copy.deepcopy(FILTERED_COUNT_QUERY), envelope(count_payload())
    )
    assert receipt is not None
    assert receipt["dataset"] == CONTRACT
    assert receipt["requested_filter_count"] == 1
    assert receipt["applied_filters_status"] == "not_reported"
    assert receipt["scope_verified"] is False
    assert len(receipt["request_sha256"]) == 64
    assert "SYNTH-R1" not in json.dumps(receipt, ensure_ascii=False)

    order_reply = envelope(count_payload(dataset=ORDER, value=9))
    assert project_count_receipt(
        copy.deepcopy(FILTERED_COUNT_QUERY), order_reply
    ) is None
    meta = result_fact_metadata(
        True, order_reply, [], copy.deepcopy(FILTERED_COUNT_QUERY)
    )
    assert "count_receipt" not in meta
    assert "business_result" not in meta
