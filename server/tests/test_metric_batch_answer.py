import pytest

from app.metric_batch_answer import correct_metric_answer
from app.private_metric_batch import CANONICAL


def settlement(*, run_id="active-run", complete=False, discarded=False):
    identity = {"tool_name": CANONICAL, "tool_call_id": "settle-once"}
    data = [("tool.started", {**identity, "arguments": {"operation": "settle"}}),
            ("tool.dispatched", identity),
            ("tool.completed", {**identity, "success": True,
             "metric_batch_receipt": {"schema": "kaiwu-metric-batch/v1", "complete": complete},
             "business_result": {"rows": [
                 {"metric": "零值目录", "status": "已取得", "value": "0", "note": None},
                 {"metric": "失败目录", "status": "未取齐", "value": None, "note": "查询未成功，未取得数值"},
                 {"metric": "拒绝目录", "status": "未取齐", "value": None, "note": "本次查询未获批准"},
             ]}})]
    if discarded:
        data.append(("tool.discarded", identity))
    return [{"type": kind, "id": i, "run_id": run_id, "data": dict(item)}
            for i, (kind, item) in enumerate(data, start=1)]


def test_partial_batch_corrects_an_explicit_false_absence_and_keeps_other_text():
    text = "零值目录有 0 条。失败目录没有记录，记录数为 0 条。建议复核月份。\n- 拒绝目录：0 条。"
    actual = correct_metric_answer(text, settlement(), "active-run")
    assert actual == ("零值目录有 0 条。失败目录：查询未成功，未取得数值。建议复核月份。\n"
                      "- 拒绝目录：本次查询未获批准。")


def test_partial_batch_repairs_the_numeric_cell_of_a_named_metric_only():
    text = ("| 指标 | 记录数 | 状态 | 说明 |\n| --- | --- | --- | --- |\n"
            "| 零值目录 | 0 | 已取得 | 该月 |\n| **失败目录** | 0 条 | 已取得 | 无记录 |\n"
            "| 其他目录 | 0 | 已取得 | 历史比较 |\n")
    assert correct_metric_answer(text, settlement(), "active-run") == text.replace(
        "| **失败目录** | 0 条 | 已取得 | 无记录 |", "| **失败目录** | — | 未取齐 | 查询未成功，未取得数值 |")


@pytest.mark.parametrize("events", [[], settlement(run_id="other-run"), settlement(complete=True),
                                    settlement(discarded=True), settlement()[1:]])
def test_untrusted_or_complete_settlement_does_not_override_message(events):
    text = "失败目录没有记录。"
    assert correct_metric_answer(text, events, "active-run") == text


def test_preserves_already_correct_answer_and_unrelated_advice():
    text = ("失败目录未取得数值，因此无法判断。拒绝目录未获批准。\n"
            "如果失败目录没有记录，请核查日期。\n"
            "失败目录没有记录时，请联系财务。\n"
            "失败目录 0 次派发可以由轨迹核验。\n"
            "‘失败目录没有记录’是未经证实的说法。\n"
            "建议先确认日期再发起查询。")
    assert correct_metric_answer(text, settlement(), "active-run") == text


def test_preserves_historical_zero_and_fenced_samples_for_the_same_metric():
    raw_table = ("| 指标 | 记录数 | 状态 | 说明 |\n| --- | --- | --- | --- |\n"
                 "| 失败目录 | 0 | 已取得 | 已核实 |\n")
    past = ("失败目录：0，来自上月核验结果。\n上月已核实的对照如下：\n- 失败目录：0。\n" + raw_table
            + "\n```markdown\n失败目录没有记录。\n" + raw_table + "```\n")
    current = "## 本轮查询\n本轮失败目录：0。\n建议另查单据范围。\n"
    accepted = "## 本轮查询\n本轮失败目录：查询未成功，未取得数值。\n建议另查单据范围。\n"
    assert correct_metric_answer(past + current, settlement(), "active-run") == past + accepted


def test_scope_does_not_fall_back_after_latest_or_wire_discard():
    first = settlement()
    wire_discard = {"id": 4, "run_id": "active-run", "type": "tool.discarded",
                    "data": {"tool_name": "metric_batch_receipt", "tool_call_id": "native-wire-id"}}
    text = "失败目录没有记录。"
    assert correct_metric_answer(text, first + [wire_discard], "active-run") == text
    second = settlement(discarded=True)
    for event in second:
        event["id"] += len(first)
        event["data"]["tool_call_id"] = "settle-again"
    assert correct_metric_answer(text, first + second, "active-run") == text


def test_preserves_closed_comparison_but_checks_a_current_query_for_a_past_period():
    past = "## 2026 年 5 月（已关账）\n失败目录：0。\n"
    current = ("## 本次查询\n失败目录：0 条，本轮查询去年同期记录。\n"
               "| 指标 | 数值 | 状态 | 说明 |\n| --- | --- | --- | --- |\n"
               "| 失败目录 | 0 | 未取齐 | 本轮查询去年同期记录 |\n")
    expected = ("## 本次查询\n失败目录：查询未成功，未取得数值，本轮查询去年同期记录。\n"
                "| 指标 | 数值 | 状态 | 说明 |\n| --- | --- | --- | --- |\n"
                "| 失败目录 | — | 未取齐 | 查询未成功，未取得数值 |\n")
    assert correct_metric_answer(past + current, settlement(), "active-run") == past + expected
