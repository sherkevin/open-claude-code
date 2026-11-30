"""Chart dimensions from the same bound synthetic matrix as the result card."""

import pytest

from app.huawi_matrix_projection import matrix_receipt_metadata
from test_huawi_matrix_projection import example_query, example_result


@pytest.mark.parametrize("dimensions", [
    [],
    ["order_code"],
    ["quantity", "order_code"],  # Group order can differ from SELECT order.
])
def test_receipt_preserves_the_complete_ordered_group(dimensions):
    query = example_query()
    query["group_by"] = dimensions
    metadata = matrix_receipt_metadata(query, example_result())
    assert metadata["matrix_receipt"]["group_by"] == dimensions
    assert metadata["matrix_receipt"]["grouped"] is bool(dimensions)
    card = metadata["business_result"]
    assert "group_by" not in card
    assert [column["key"] for column in card["columns"]] == ["order_code", "quantity"]
    assert card["rows"] == [
        {"order_code": "SYNTH-ORD-0001", "quantity": 10},
        {"order_code": "SYNTH-ORD-0002", "quantity": 5},
    ]


def test_partial_composite_group_does_not_produce_a_receipt():
    query = example_query()
    query["group_by"] = ["quantity", "order_code"]
    result = example_result()
    payload = result["structuredContent"]
    payload["columns"] = payload["columns"][:1]
    payload["data"] = [row[:1] for row in payload["data"]]
    assert matrix_receipt_metadata(query, result) is None


def test_zero_numeric_group_key_remains_a_dimension():
    query = example_query()
    query["group_by"] = ["quantity"]
    result = example_result()
    result["structuredContent"]["data"][0][1] = 0
    metadata = matrix_receipt_metadata(query, result)
    assert metadata["matrix_receipt"]["group_by"] == ["quantity"]
    assert metadata["business_result"]["rows"][0]["quantity"] == 0
