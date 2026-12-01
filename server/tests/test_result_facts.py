from app.runtime import SOURCE_ID_LIMIT, result_fact_metadata, tool_result_metadata


def test_result_fact_metadata_projects_allowlisted_structured_scope():
    result = {
        "structuredContent": {
            "business_domain": "库存",
            "business_process": "出库",
            "business_object": "订单",
            "metrics": ["数量"],
            "fields": ["order_id", "status"],
            "filters": {"factory": "F01", "status": "open", "password": "must be redacted"},
            "time_range": "2026-11-01/2026-11-14",
            "aggregation": "count",
            "row_count": 18,
            "page": 1,
            "page_size": 20,
            "cache_hit": True,
            "cache_key": "scope:abc123",
            "api_token": "must be redacted",
            "returned_rows": 18,
            "original_rows": 240,
            "records": [{"secret": "must not be copied"}],
        }
    }
    value = result_fact_metadata(True, result, [{"id": "source_1"}])
    assert value["source_ids"] == ["source_1"]
    facts = value["result_facts"]
    assert facts["fields"] == ["order_id", "status"]
    assert facts["business_domain"] == "库存"
    assert facts["business_process"] == "出库"
    assert facts["business_object"] == "订单"
    assert facts["metrics"] == ["数量"]
    assert facts["filters"] == {"factory": "F01", "status": "open", "password": "redacted"}
    assert facts["row_count"] == 18
    assert facts["cache_hit"] is True
    assert facts["cache_key"].startswith("opaque:")
    assert "api_token" not in facts
    assert facts["filters"]["password"] == "redacted"
    assert "records" not in facts
    assert "secret" not in str(facts)


def test_result_fact_metadata_marks_missing_scope_as_unknown_and_failure_is_empty():
    value = result_fact_metadata(True, {"structuredContent": {"row_count": 0}}, [])
    facts = value["result_facts"]
    assert facts["row_count"] == 0
    assert facts["fields"] == "unknown"
    assert facts["filters"] == "unknown"
    assert facts["cache_hit"] == "unknown"
    assert result_fact_metadata(False, {"structuredContent": {"row_count": 9}}, []) == {
        "source_ids": [], "result_facts": {}
    }


def test_result_fact_metadata_accepts_source_id_projection_from_harness():
    value = result_fact_metadata(True, {"structuredContent": {}}, ["source_1"])
    assert value["source_ids"] == ["source_1"]
    assert value["result_facts"]["source_count"] == 1


def _ids(count):
    return [f"source_{index}" for index in range(1, count + 1)]


def test_source_ids_below_limit_is_not_flagged_as_truncated():
    value = tool_result_metadata(True, _ids(29))
    assert len(value["source_ids"]) == 29
    assert value["result_facts"]["source_count"] == 29
    assert "source_ids_truncated" not in value["result_facts"]


def test_source_ids_exactly_at_limit_is_not_flagged_as_truncated():
    # Exactly 30 is the case that must stay distinguishable from "31 and lost one".
    value = tool_result_metadata(True, _ids(30))
    assert value["source_ids"] == _ids(30)
    assert value["result_facts"]["source_count"] == 30
    assert "source_ids_truncated" not in value["result_facts"]


def test_source_ids_over_limit_sets_the_truncation_signal():
    value = tool_result_metadata(True, _ids(31))
    assert value["source_ids"] == _ids(30)
    assert value["result_facts"]["source_count"] == 30
    assert value["result_facts"]["source_ids_truncated"] is True
    # The dropped ID stays out of the projection entirely.
    assert "source_31" not in str(value)


def test_invalid_source_ids_never_count_as_truncation():
    # 30 valid IDs plus junk: the junk is not a valid 31st entry.
    sources = [{"id": "source_1"} for _ in range(SOURCE_ID_LIMIT)]
    sources += [{"id": "bad/id"}, {"id": 9}, None, {}, {"id": "x" * 101}]
    value = tool_result_metadata(True, sources)
    assert value["result_facts"]["source_count"] == SOURCE_ID_LIMIT
    assert "source_ids_truncated" not in value["result_facts"]


def test_truncation_signal_survives_invalid_entries_between_valid_ones():
    # 30 valid, then junk, then a valid 31st: still truncated.
    sources = _ids(30) + [{"id": "bad id"}, {"id": "source_31"}]
    value = tool_result_metadata(True, sources)
    assert value["result_facts"]["source_ids_truncated"] is True
    assert value["source_ids"] == _ids(30)


def test_source_ids_never_exceed_the_limit_whatever_the_input():
    mixed = _ids(30) + [{"id": f"bad/{index}"} for index in range(5)] + _ids(45)[30:]
    for sources in (_ids(29), _ids(30), _ids(31), mixed, [{"id": "bad/id"}] * 80, []):
        value = tool_result_metadata(True, sources)
        assert len(value["source_ids"]) <= SOURCE_ID_LIMIT
        if not value["source_ids"]:
            assert value["result_facts"] == {}


def test_truncation_signal_reaches_the_completion_projection():
    # The events a run publishes come from result_fact_metadata, not the
    # helper directly, so the signal has to survive that path too.
    value = result_fact_metadata(True, {"structuredContent": {"row_count": 2}}, _ids(31))
    facts = value["result_facts"]
    assert facts["source_count"] == 30
    assert facts["source_ids_truncated"] is True
    assert facts["row_count"] == 2

    untruncated = result_fact_metadata(True, {"structuredContent": {}}, _ids(30))
    assert "source_ids_truncated" not in untruncated["result_facts"]
