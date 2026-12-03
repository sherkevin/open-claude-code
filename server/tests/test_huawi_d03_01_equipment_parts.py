"""D03-01 设备备件：同对象同范围回执与零/失败分离的本地合成检查。

This is a local contract check, not customer acceptance. It does not call a
model, an MCP server, the network or a customer account. ``SYNTH_SPARE_PARTS_V1``
is invented for this test. The ``erp_inv_main_account`` case reuses only the
already observed inventory wire shape (``Unit_Name`` / ``Current_Qty``) to
check the host projection; it does not claim that the customer's spare-parts
object is the inventory main account, and no customer schema or value is
copied or inferred.
"""
from __future__ import annotations

import copy

from app.huawi_aggregate_receipt import count_receipt_metadata, project_count_receipt
from app.huawi_matrix_projection import matrix_receipt_metadata, project_matrix_result
from app.runtime import result_fact_metadata

DATASET = "SYNTH_SPARE_PARTS_V1"
ADJACENT_DATASET = "SYNTH_EQUIPMENT_V1"

SPARE_QUERY = {
    "dataset": DATASET,
    "select": [{"field": "part_code"}, {"field": "stock_qty"}],
    "filters": [],
    "group_by": [],
    "order_by": [],
    "page": 1,
    "rows": 20,
}

SPARE_COLUMNS = [
    {"name": "part_code", "label": "备件编码", "type": "string"},
    {"name": "stock_qty", "label": "现有量", "type": "number"},
]

COUNT_QUERY = {
    "dataset": DATASET,
    "select": [{"field": "*", "aggregate": "count", "alias": "part_count"}],
    "filters": [],
    "group_by": [],
    "order_by": [],
    "page": 1,
    "rows": 20,
}

COUNT_ZERO = {
    "dataset": DATASET,
    "columns": [{"name": "part_count", "label": "备件记录数", "type": "integer"}],
    "data": [[0]],
    "rows": 20,
    "page": 1,
    "has_more": False,
}

OBSERVED_STOCK_QUERY = {
    "dataset": "erp_inv_main_account",
    "select": [
        {"field": "Unit_Name", "alias": "unit_name"},
        {"field": "Current_Qty", "aggregate": "sum", "alias": "stock_qty_sum"},
    ],
    "filters": [],
    "group_by": ["Unit_Name"],
    "order_by": [],
    "page": 1,
    "rows": 20,
}

OBSERVED_STOCK_PAYLOAD = {
    "dataset": "erp_inv_main_account",
    "columns": [
        {"name": "unit_name", "label": "主计量单位", "type": "string"},
        {"name": "stock_qty_sum", "label": "sum(库存现有量)", "type": "decimal"},
    ],
    "data": [["SYNTH-UNIT-A", 0], ["SYNTH-UNIT-B", 12.5]],
    "rows": 20,
    "page": 1,
    "has_more": False,
}

FAILURE = {"isError": True, "content": [{"type": "text", "text": "QUERY_EXECUTION_FAILED"}]}


def spare_payload(data=None, **overrides):
    value = {
        "dataset": DATASET,
        "columns": copy.deepcopy(SPARE_COLUMNS),
        "data": [["SYNTH-PART-001", 0], ["SYNTH-PART-002", 5]] if data is None else data,
        "rows": 20,
        "page": 1,
        "has_more": False,
    }
    value.update(overrides)
    return value


def envelope(value):
    return {"content": [], "structuredContent": copy.deepcopy(value)}


def test_same_object_receipt_binds_dataset_fields_and_preserves_zero_stock():
    projection = project_matrix_result(copy.deepcopy(SPARE_QUERY), envelope(spare_payload()))
    assert projection is not None
    assert projection["dataset"] == DATASET
    assert projection["classification"] == "valid_table"
    assert projection["empty"] is False
    assert projection["zero_cell_count"] == 1
    assert projection["zero_kind"] == "zero_cells_present_not_empty"
    assert projection["scope_verified"] is False
    assert projection["complete"] is None

    meta = result_fact_metadata(True, envelope(spare_payload()), [], copy.deepcopy(SPARE_QUERY))
    assert meta["matrix_receipt"]["dataset"] == DATASET
    assert meta["matrix_receipt"]["returned_rows"] == 2
    assert meta["matrix_receipt"]["scope_verified"] is False
    assert meta["business_result"]["rows"] == [
        {"part_code": "SYNTH-PART-001", "stock_qty": 0},
        {"part_code": "SYNTH-PART-002", "stock_qty": 5},
    ]
    assert meta["business_result"]["total_rows"] is None
    assert meta["business_result"]["complete"] is None


def test_other_object_and_unselected_columns_fail_closed():
    other = spare_payload(dataset=ADJACENT_DATASET)
    assert project_matrix_result(copy.deepcopy(SPARE_QUERY), envelope(other)) is None
    meta = result_fact_metadata(True, envelope(other), [], copy.deepcopy(SPARE_QUERY))
    assert "matrix_receipt" not in meta
    assert "business_result" not in meta
    assert "count_receipt" not in meta

    extra = spare_payload()
    extra["columns"].append({"name": "internal_note", "label": "内部备注", "type": "string"})
    assert project_matrix_result(copy.deepcopy(SPARE_QUERY), envelope(extra)) is None

    renamed = spare_payload()
    renamed["columns"][0]["name"] = "equipment_code"
    assert project_matrix_result(copy.deepcopy(SPARE_QUERY), envelope(renamed)) is None


def test_empty_page_and_failure_are_not_a_zero_stock_receipt():
    empty = envelope(spare_payload(data=[], total=0))
    projection = project_matrix_result(copy.deepcopy(SPARE_QUERY), empty)
    assert projection["classification"] == "valid_empty_result"
    assert projection["empty"] is True
    assert projection["zero_cell_count"] == 0
    meta = result_fact_metadata(True, empty, [], copy.deepcopy(SPARE_QUERY))
    assert meta["matrix_receipt"]["classification"] == "valid_empty_result"
    assert meta["matrix_receipt"]["returned_rows"] == 0
    assert meta["business_result"]["rows"] == []
    assert "count_receipt" not in meta

    assert project_matrix_result(copy.deepcopy(SPARE_QUERY), FAILURE) is None
    failed_meta = result_fact_metadata(True, FAILURE, [], copy.deepcopy(SPARE_QUERY))
    assert "matrix_receipt" not in failed_meta
    assert "business_result" not in failed_meta
    assert "count_receipt" not in failed_meta

    not_success = result_fact_metadata(False, envelope(spare_payload()), [], copy.deepcopy(SPARE_QUERY))
    assert "matrix_receipt" not in not_success
    assert "business_result" not in not_success


def test_ungrouped_count_zero_is_a_receipt_but_empty_and_failure_are_not():
    receipt = project_count_receipt(copy.deepcopy(COUNT_QUERY), envelope(COUNT_ZERO))
    assert receipt is not None
    assert receipt["dataset"] == DATASET
    assert receipt["counts"] == [
        {"alias": "part_count", "field": "*", "aggregate": "count", "value": 0}
    ]
    meta = count_receipt_metadata(copy.deepcopy(COUNT_QUERY), envelope(COUNT_ZERO), [])
    assert meta["count_receipt"]["counts"][0]["value"] == 0
    assert meta["business_result"]["rows"] == [{"part_count": 0}]

    empty = envelope({**COUNT_ZERO, "data": []})
    assert project_count_receipt(copy.deepcopy(COUNT_QUERY), empty) is None
    assert count_receipt_metadata(copy.deepcopy(COUNT_QUERY), empty, []) is None
    empty_meta = result_fact_metadata(True, empty, [], copy.deepcopy(COUNT_QUERY))
    assert "count_receipt" not in empty_meta
    assert empty_meta["count_receipt_absence"]["reason"] == "count_result_evidence_incomplete"

    assert project_count_receipt(copy.deepcopy(COUNT_QUERY), FAILURE) is None
    failure_meta = result_fact_metadata(True, FAILURE, [], copy.deepcopy(COUNT_QUERY))
    assert "count_receipt" not in failure_meta
    assert "business_result" not in failure_meta


def test_observed_stock_wire_shape_is_bound_and_zero_is_not_empty():
    projection = project_matrix_result(
        copy.deepcopy(OBSERVED_STOCK_QUERY), envelope(OBSERVED_STOCK_PAYLOAD)
    )
    assert projection is not None
    assert projection["stock_unit_sum"] is True
    assert projection["rows"][0] == {"unit_name": "SYNTH-UNIT-A", "stock_qty_sum": 0}
    assert projection["zero_cell_count"] == 1
    assert projection["empty"] is False
    assert projection["aggregate_value_verified"] is False

    meta = matrix_receipt_metadata(
        copy.deepcopy(OBSERVED_STOCK_QUERY), envelope(OBSERVED_STOCK_PAYLOAD)
    )
    assert meta["matrix_receipt"]["stock_unit_sum"] is True
    assert meta["matrix_receipt"]["dataset"] == "erp_inv_main_account"
    assert meta["business_result"]["rows"][0]["stock_qty_sum"] == 0
    assert meta["business_result"]["total_rows"] is None
    assert meta["business_result"]["complete"] is None

    scoped = copy.deepcopy(OBSERVED_STOCK_QUERY)
    scoped["filters"] = [{"field": "Unit_Name", "op": "eq", "value": "SYNTH-UNIT-A"}]
    assert project_matrix_result(scoped, envelope(OBSERVED_STOCK_PAYLOAD)) is None

    wrong_object = copy.deepcopy(OBSERVED_STOCK_PAYLOAD)
    wrong_object["dataset"] = "erp_inv_other_account"
    assert project_matrix_result(copy.deepcopy(OBSERVED_STOCK_QUERY), envelope(wrong_object)) is None
