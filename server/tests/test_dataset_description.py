from app.dataset_description import public_dataset_description


def describe(code, fields, available=True):
    return {"kind": "dataset", "code": code, "query_available": available, "fields": fields}


def receipt(code, *items):
    return public_dataset_description({"code": code}, {"structuredContent": {"items": list(items)}})


def test_distinguishes_denial_empty_and_missing_field_capabilities():
    data = receipt("demo_orders", describe("demo_orders", [
        {"name": "signed_on", "type": "date", "group": False, "sort": True, "select": True,
         "filter": ["eq", "gte", "lt"], "aggregate": [], "label": "fixture-suppressed-label",
         "example": "fixture-suppressed-value", "description": "fixture-suppressed-free-text"},
        {"name": "opaque_field", "type": "unrecognized-type", "group": "false",
         "filter": ["eq", "unrecognized-op"], "aggregate": {"count": "arbitrary-value"}},
    ]))
    assert data == {"schema_version": 1, "dataset": "demo_orders", "query_available": True,
                    "field_count": 2, "fields": [
                        {"name": "signed_on", "type": "date", "group": False, "sort": True, "select": True,
                         "filter": ["eq", "gte", "lt"], "aggregate": []},
                        {"name": "opaque_field"},
                    ]}


def test_ignores_another_dataset_and_requires_unique_exact_requested_dataset():
    wanted = describe("demo_orders", [{"name": "signed_on"}], available=False)
    other = describe("another_dataset", [{"name": "unrelated_field"}])
    assert receipt("demo_orders", other, wanted) == {
        "schema_version": 1, "dataset": "demo_orders", "query_available": False,
        "field_count": 1, "fields": [{"name": "signed_on"}],
    }
    assert receipt("demo_orders", other) is None
    assert receipt("demo_orders", wanted, wanted) is None
    assert public_dataset_description({"code": "demo_orders", "detail": True},
                                      {"structuredContent": {"items": [wanted]}}) is None
    assert receipt("demo_orders", {**wanted, "query_available": "false"}) is None


def test_bounds_receipt_without_confusing_missing_fields_with_no_support():
    fields = [{"name": f"field_{index}"} for index in range(70)]
    fields.insert(0, {"name": "unsafe invalid field"})
    data = receipt("demo_orders", describe("demo_orders", fields))
    assert data["field_count"] == 71
    assert len(data["fields"]) == 64
    assert data["fields"][-1] == {"name": "field_63"}
    assert receipt("demo_orders", describe("demo_orders", fields + [{"name": "field_5"}])) is None


def test_malformed_and_untyped_payloads_do_not_produce_receipts():
    for data in (None, {"content": [{"type": "text", "text": "signed_on=date"}]},
                 {"structuredContent": {"items": [{"kind": "dataset", "code": "demo_orders"}]}}):
        assert public_dataset_description({"code": "demo_orders"}, data) is None
