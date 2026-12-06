"""Synthetic contract tests only; do not use real customer result data."""
import copy
import json
import unittest

from app.huawi_aggregate_receipt import (
    count_receipt_absence, count_receipt_metadata, count_result_card,
    project_count_receipt)
from app.business_results import count_presentation_receipt, project_business_result


def example():
    q = {
        "dataset": "synthetic_table",
        "select": [
            {"field": "*", "aggregate": "count", "alias": "cnt"},
            {"field": "item", "aggregate": "count_distinct", "alias": "kinds"},
        ],
    }
    r = {"structuredContent": {
        "dataset": "synthetic_table", "columns": ["cnt", "kinds"],
        "data": [[17, 5]], "rows": 20, "page": 1, "has_more": False,
    }}
    return q, r


class CountReceiptTests(unittest.TestCase):
    def test_baseline_schema_gap(self):
        q, r = example()
        self.assertIsNone(project_business_result(r))
        self.assertIsNotNone(project_business_result({"structuredContent": {
            "columns": ["cnt"], "rows": [{"cnt": 17}], "total_rows": 1,
        }}))

    def test_positional_counts(self):
        q, r = example()
        out = project_count_receipt(q, r)
        self.assertEqual([x["value"] for x in out["counts"]], [17, 5])
        self.assertEqual(out["page_size"], 20)
        self.assertEqual(out["returned_aggregate_rows"], 1)
        self.assertIs(out["scope_verified"], False)

    def test_named_columns_and_row(self):
        q, r = example()
        p = r["structuredContent"]
        p["columns"] = [{"key": "kinds", "label": "ignored"}, {"key": "cnt"}]
        p["data"] = [{"cnt": 17, "kinds": 5}]
        out = project_count_receipt(q, r)
        self.assertEqual([x["alias"] for x in out["counts"]], ["kinds", "cnt"])
        self.assertEqual([x["value"] for x in out["counts"]], [5, 17])
        self.assertNotIn("ignored", str(out))

    def test_observed_matrix_contract(self):
        q, r = example()
        r["structuredContent"]["columns"] = [
            {"name": "kinds", "label": "Synthetic display label", "type": "int"},
            {"name": "cnt", "label": "Synthetic count", "type": "int"},
        ]
        r["structuredContent"]["data"] = [[5, 17]]
        receipt = project_count_receipt(q, r)
        self.assertEqual([(x["alias"], x["value"]) for x in receipt["counts"]],
                         [("kinds", 5), ("cnt", 17)])
        self.assertFalse(receipt["scope_verified"])
        self.assertNotIn("Synthetic display label", str(receipt))

    def test_observed_matrix_malformed_columns_rejected(self):
        q, r = example()
        valid = [{"name": "cnt", "label": "Count", "type": "int"},
                 {"name": "kinds", "label": "Distinct", "type": "int"}]
        for invalid in (
            [{"name": "cnt", "label": "Count", "type": "int", "key": "other"}, valid[1]],
            [{"name": "cnt", "label": {}, "type": "int"}, valid[1]],
            [valid[0], {"name": "cnt", "label": "Duplicate", "type": "int"}],
            [valid[0], {"name": "not_requested", "label": "Other", "type": "int"}],
        ):
            r["structuredContent"]["columns"] = invalid
            self.assertIsNone(project_count_receipt(q, r))

    def test_zero_cells_not_empty(self):
        q, r = example()
        r["structuredContent"]["data"] = [[0, 0]]
        self.assertEqual([x["value"] for x in project_count_receipt(q, r)["counts"]], [0, 0])
        r["structuredContent"]["data"] = []
        self.assertIsNone(project_count_receipt(q, r))

    def test_total_not_count(self):
        q, r = example()
        r["structuredContent"]["total"] = 1
        self.assertEqual(project_count_receipt(q, r)["counts"][0]["value"], 17)
        for total in (0, 17, True, "1", None):
            with self.subTest(total=total):
                r["structuredContent"]["total"] = total
                self.assertIsNone(project_count_receipt(q, r))

    def test_unsafe_or_ambiguous_requests(self):
        q, r = example()
        changes = [
            ("dataset", "other"),
            ("dataset", "invalid table"),
            ("group_by", ["item"]),
            ("filters", [{"field": "item"}]),
            ("filters", None),
            ("filters", {}),
            ("filters", ()),
            ("group_by", None),
            ("order_by", "item"),
            ("order_by", ["item"]),
            ("page", 2),
            ("page", True),
            ("rows", 1),
            ("include_total", "true"),
            ("secret", "synthetic-only"),
            ("select", []),
            ("select", [{"field": "*", "aggregate": "sum", "alias": "cnt"}]),
            ("select", [{"field": "*", "aggregate": "count_distinct", "alias": "cnt"}]),
            ("select", [{"field": "*", "aggregate": "count"}]),
            ("select", [{"field": "*", "aggregate": "count", "alias": "cnt"}] * 2),
            ("select", [{"field": "*", "aggregate": "count", "alias": "__proto__"}]),
            ("select", [{"field": "*", "aggregate": "count", "alias": "cnt", "extra": 1}]),
        ]
        for key, val in changes:
            with self.subTest(key=key, val=val):
                a = copy.deepcopy(q)
                a[key] = val
                self.assertIsNone(project_count_receipt(a, r))

    def test_unsafe_or_ambiguous_payloads(self):
        q, r = example()
        cases = [
            ("dataset", "other"),
            ("has_more", True),
            ("has_more", 0),
            ("has_more", None),
            ("page", 2),
            ("page", True),
            ("rows", 0),
            ("rows", True),
            ("rows", 1001),
            ("rows", [{"cnt": 17}]),
            ("truncated", True),
            ("extra_data", "synthetic-only"),
            ("columns", ["cnt", "cnt"]),
            ("columns", ["cnt", "other"]),
            ("columns", [{"name": "cnt"}, {"name": "kinds"}]),
            ("columns", ["cnt"]),
            ("data", [[17, 5], [23, 1]]),
            ("data", [[17]]),
            ("data", [[17, 5, 23]]),
            ("data", [{"cnt": 17}]),
            ("data", [{"cnt": 17, "kinds": 5, "detail": "synthetic-only"}]),
            ("data", [[-1, 5]]),
            ("data", [[True, 5]]),
            ("data", [[17.0, 5]]),
            ("data", [["17", 5]]),
            ("data", [[9_007_199_254_740_992, 5]]),
            ("data", [[None, 5]]),
            ("data", ["truncated"]),
        ]
        for key, val in cases:
            with self.subTest(key=key, val=val):
                x = copy.deepcopy(r)
                x["structuredContent"][key] = val
                self.assertIsNone(project_count_receipt(q, x))

    def test_error_envelopes(self):
        q, r = example()
        for change in ({"isError": True}, {"is_error": True}, {"structured_content": {}}, {"isError": 0}):
            with self.subTest(change=change):
                self.assertIsNone(project_count_receipt(q, {**r, **change}))

    def test_result_card_reuses_canonical_projection_without_tool_labels(self):
        q, r = example()
        r["structuredContent"]["columns"] = [
            {"name": "kinds", "label": "Synthetic hidden label", "type": "int"},
            {"name": "cnt", "label": "Synthetic hidden count", "type": "int"},
        ]
        r["structuredContent"]["data"] = [[5, 17]]
        aggregate = count_receipt_metadata(q, r, ["host_source"])
        card = aggregate["business_result"]
        self.assertEqual(card["schema_version"], "business-result/v1")
        self.assertEqual([column["key"] for column in card["columns"]], ["kinds", "cnt"])
        self.assertEqual(card["rows"], [{"kinds": 5, "cnt": 17}])
        self.assertEqual(card["returned_rows"], 1)
        self.assertIsNone(card["total_rows"])
        self.assertIsNone(card["complete"])
        self.assertEqual(card["source_ids"], ["host_source"])
        self.assertTrue(card["warnings"])
        self.assertNotIn("Synthetic hidden", str(card))

    def test_zero_cells_are_reported_and_empty_data_is_not(self):
        q, r = example()
        r["structuredContent"]["data"] = [[0, 0]]
        aggregate = count_receipt_metadata(q, r)
        self.assertEqual(aggregate["business_result"]["rows"], [{"cnt": 0, "kinds": 0}])
        r["structuredContent"]["data"] = []
        self.assertIsNone(count_receipt_metadata(q, r))

    def test_canonical_table_projection_still_wins(self):
        q, _ = example()
        canonical = {"structuredContent": {
            "table": {"columns": [{"key": "cnt", "label": "Count"}],
                      "rows": [{"cnt": 17}]},
        }}
        self.assertIsNotNone(project_business_result(canonical))
        self.assertIsNone(count_receipt_metadata(q, canonical))

    def test_count_presentation_states_values_and_limits(self):
        q, r = example()
        text = count_presentation_receipt(project_count_receipt(q, r))
        self.assertIn("cnt=17", text)
        self.assertIn("kinds=5", text)
        self.assertIn("不能把本次返回数扩大为全公司范围", text)
        self.assertIn("不能把返回的指标改成另一种统计口径", text)
        self.assertIn("不要伪造引用", text)
        self.assertNotIn("已验证", text)

    def test_result_card_rejects_a_tampered_receipt(self):
        q, r = example()
        receipt = project_count_receipt(q, r)
        for change in ({"counts": []}, {"counts": [{"alias": "cnt"}]},
                       {"counts": [{"alias": "cnt", "aggregate": "sum", "value": 17}]}):
            with self.subTest(change=change):
                self.assertIsNone(count_result_card({**receipt, **change}))


class CountReceiptAbsenceTests(unittest.TestCase):
    def filtered(self):
        q, r = example()
        q["filters"] = [{"field": "synthetic_status", "op": "eq",
                         "value": "SYNTH-STATUS-VALUE"}]
        return q, r

    def test_filtered_count_is_explicitly_unavailable_without_a_card(self):
        q, r = self.filtered()
        self.assertIsNone(project_count_receipt(q, r))
        self.assertIsNone(count_receipt_metadata(q, r))
        absence = count_receipt_absence(q, r)
        self.assertEqual(absence["schema_version"], "huawi-count-receipt-absence/v1")
        self.assertEqual(absence["status"], "unavailable")
        self.assertEqual(
            absence["reason"],
            "filtered_count_requires_call_bound_execution_evidence")
        self.assertIs(absence["filters_present"], True)
        self.assertIs(absence["executed_filter_evidence"], False)
        self.assertIs(absence["business_result_emitted"], False)
        self.assertNotIn("business_result", absence)
        self.assertNotIn("counts", absence)

    def test_absence_does_not_copy_request_or_result_values(self):
        q, r = self.filtered()
        q["dataset"] = "synthetic_dataset_name"
        q["select"] = [{"field": "*", "aggregate": "count", "alias": "sample_count"}]
        r = {"structuredContent": {
            "dataset": q["dataset"],
            "columns": [{"name": "sample_count", "label": "Synthetic label", "type": "int"}],
            "data": [[15]], "rows": 20, "page": 1, "has_more": True,
        }}
        self.assertIsNone(project_count_receipt(q, r))
        rendered = json.dumps(count_receipt_absence(q, r), ensure_ascii=False)
        for value in ("synthetic_dataset_name", "sample_count", "Synthetic label",
                      "synthetic_status", "SYNTH-STATUS-VALUE", "15"):
            self.assertNotIn(value, rendered)

    def test_reported_filtered_count_requires_single_typed_complete_cell(self):
        q, r = filtered_payload()
        result = r["structuredContent"]
        result["columns"][0]["label"] = "Count"
        digest = project_count_receipt(q, r)["request_sha256"]
        reordered = {key: q[key] for key in reversed(q)}
        self.assertEqual(project_count_receipt(reordered, r)["request_sha256"], digest)
        changed = copy.deepcopy(q)
        changed["filters"][0]["value"] = "other"
        self.assertNotEqual(project_count_receipt(changed, r)["request_sha256"], digest)
        for update in ({"has_more": True}, {"data": []}, {"data": [[False]]},
                       {"data": [[0], [0]]}, {"truncated": True}, {"total": 0},
                       {"dataset": "different"}, {"applied_filters": []},
                       {"columns": [{"name": "other", "label": "Count", "type": "int"}]}):
            with self.subTest(update=update):
                self.assertIsNone(project_count_receipt(q, {"structuredContent": {**result, **update}}))
        self.assertIsNone(project_count_receipt(q, {**r, "isError": True}))
        for invalid in ({"op": "eq", "value": "other"}, {"field": "status", "op": "eq"}):
            self.assertIsNone(project_count_receipt({**q, "filters": [invalid]}, r))

    def test_absence_is_none_when_a_receipt_or_canonical_card_exists(self):
        q, r = example()
        self.assertIsNotNone(project_count_receipt(q, r))
        self.assertIsNone(count_receipt_absence(q, r))
        canonical = {"structuredContent": {
            "table": {"columns": [{"key": "cnt", "label": "Count"}],
                      "rows": [{"cnt": 17}]},
        }}
        self.assertIsNone(count_receipt_absence(q, canonical))

    def test_absence_distinguishes_grouping_and_ordering(self):
        q, r = self.filtered()
        q.pop("filters")
        q["group_by"] = ["item"]
        self.assertEqual(count_receipt_absence(q, r)["reason"],
                         "grouped_count_requires_grouped_result_contract")
        q.pop("group_by")
        q["order_by"] = [{"field": "cnt", "direction": "asc"}]
        self.assertEqual(count_receipt_absence(q, r)["reason"],
                         "ordered_count_not_bound_by_count_receipt")

    def test_absence_returns_none_for_unbound_or_malformed_inputs(self):
        q, r = example()
        plain = copy.deepcopy(q)
        plain["select"] = [{"field": "item"}]
        self.assertIsNone(count_receipt_absence(plain, r))
        unknown = copy.deepcopy(q)
        unknown["secret"] = "synthetic-only"
        self.assertIsNone(count_receipt_absence(unknown, r))
        self.assertIsNone(count_receipt_absence(q, {"content": []}))
        self.assertIsNone(count_receipt_absence(q, {**r, "isError": True}))
        wrong = copy.deepcopy(r)
        wrong["structuredContent"]["dataset"] = "other"
        self.assertIsNone(count_receipt_absence(q, wrong))
        malformed_filters = copy.deepcopy(q)
        malformed_filters["filters"] = "synthetic-only"
        self.assertIsNone(count_receipt_absence(malformed_filters, r))

    def test_unfiltered_non_projected_result_has_generic_incomplete_reason(self):
        q, r = example()
        r["structuredContent"]["data"] = []
        self.assertIsNone(project_count_receipt(q, r))
        self.assertEqual(count_receipt_absence(q, r)["reason"],
                         "count_result_evidence_incomplete")

    def test_observed_filtered_count_chain_emits_no_card(self):
        # Reproduces the observed event chain with synthetic values: the
        # canonical table, exact count and matrix paths all decline, so the
        # completion event has no business_result/count_receipt/matrix_receipt.
        from app.huawi_matrix_projection import matrix_receipt_metadata
        q, r = self.filtered()
        self.assertIsNone(project_business_result(r))
        self.assertIsNone(count_receipt_metadata(q, r))
        self.assertIsNone(matrix_receipt_metadata(q, r))
        self.assertEqual(
            count_receipt_absence(q, r)["reason"],
            "filtered_count_requires_call_bound_execution_evidence")


if __name__ == "__main__":
    unittest.main()


def filtered_payload():
    q = {
        "dataset": "synthetic_table",
        "select": [{"field": "*", "aggregate": "count", "alias": "cnt"}],
        "filters": [{"field": "synthetic_status", "op": "eq",
                     "value": "SYNTH-STATUS-VALUE"}],
    }
    r = {"structuredContent": {
        "dataset": "synthetic_table", "columns": [{"name": "cnt", "type": "int"}],
        "data": [[15]], "rows": 20, "page": 1, "has_more": False,
    }}
    return q, r


class RuntimeAbsenceTests(unittest.TestCase):
    def test_filtered_count_completion_has_absence_and_no_card(self):
        from app.runtime import result_fact_metadata
        q, r = filtered_payload()
        data = result_fact_metadata(True, r, [], q)
        self.assertNotIn("business_result", data)
        self.assertNotIn("count_receipt", data)
        self.assertNotIn("matrix_receipt", data)
        self.assertEqual(
            data["count_receipt_absence"]["reason"],
            "filtered_count_requires_call_bound_execution_evidence")

    def test_completed_card_never_carries_the_absence_field(self):
        from app.runtime import result_fact_metadata
        q, r = example()
        data = result_fact_metadata(True, r, [], q)
        self.assertIn("count_receipt", data)
        self.assertNotIn("count_receipt_absence", data)

    def test_absence_does_not_leak_request_or_result_values(self):
        from app.runtime import result_fact_metadata
        q, r = filtered_payload()
        rendered = json.dumps(result_fact_metadata(True, r, [], q), ensure_ascii=False)
        for value in ("synthetic_table", "synthetic_status", "SYNTH-STATUS-VALUE", "15"):
            self.assertNotIn(value, rendered)


def test_model_absence_notice_accepts_only_known_host_reason_and_copies_no_values():
    from app.business_results import count_absence_presentation
    q, r = filtered_payload()
    absence = count_receipt_absence(q, r)
    assert absence is not None
    text = count_absence_presentation({**absence, "extra": "UNTRUSTED_PAYLOAD"})
    assert "无法核验筛选后的计数" in text and "写成零" in text
    assert all(value not in text for value in ["UNTRUSTED_PAYLOAD", "SYNTH-STATUS-VALUE", "synthetic_table", "15"])
    for value in [None, {}, {**absence, "reason": "ARBITRARY_REASON"}, {**absence, "reason": []}, {**absence, "business_result_emitted": True}]:
        assert count_absence_presentation(value) is None
