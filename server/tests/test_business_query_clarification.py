"""Synthetic host-side clarification and prompt-contract regression."""
import sqlite3
from types import SimpleNamespace

import pytest

from app.conversation_interactions import require_resolved_question
from app.security import AppError
from app.workspace_tools import business_query_guidance


def service_with_questions(*records):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE conversation_interactions(id,run_id,kind,status)")
    conn.executemany("INSERT INTO conversation_interactions VALUES (?,?,?,?)", records)
    return SimpleNamespace(db=SimpleNamespace(one=lambda sql,args:conn.execute(sql,args).fetchone()))


@pytest.mark.parametrize("status", ["pending", "expired", "cancelled"])
def test_unconfirmed_question_denies_query_in_same_run(status):
    service = service_with_questions(("q1","active","question",status))
    with pytest.raises(AppError) as err:
        require_resolved_question(service, "active")
    assert err.value.code == "QUERY_CLARIFICATION_REQUIRED"
    require_resolved_question(service, "new-run")


def test_answered_question_or_plan_does_not_grant_or_block_query():
    service = service_with_questions(("q1","active","question","answered"),("p1","active","plan","pending"))
    assert require_resolved_question(service, "active") is None


def test_multiple_questions_require_all_answers():
    service = service_with_questions(("q1","active","question","answered"),("q2","active","question","expired"))
    with pytest.raises(AppError):
        require_resolved_question(service,"active")


def test_guidance_does_not_force_unnecessary_ask_and_preserves_scope():
    for can_ask in (True,False):
        text=business_query_guidance(can_ask)
        assert "明确时直接查询" in text
        assert "确认前可查目录和字段" in text
        assert "保留仍有效的原筛选" in text
        assert "分别查询、分别报告" in text
        assert ("调用 ask_user" in text) is can_ask
        assert "不能把用户回答当作额外工具授权" in text


@pytest.mark.parametrize("question,expected", [
    ("在我当前账号全部可见审核状态、不限日期，应收相关单据有多少条？这里的口径可能是客户来款，也可能是其他应收单（发票）。只需要计数，不读取明细。", True),
    ("不确定是其他应收单还是客户来款，想知道条数。", True),
    ("请分别统计客户来款和其他应收单（发票）各有多少条单据。", False),
    ("客户来款有多少条单据？", False),
    ("客户来款可能是已审核，其他应收单是已开票，各有多少条？", False),
    ("比较客户来款和其他应收单的业务定义。", False),
])
def test_explicit_receivable_alternatives_are_narrow(question, expected):
    from app.conversation_interactions import explicit_receivable_alternatives
    assert explicit_receivable_alternatives(question) is expected


def test_owner_choice_is_exact_and_guard_enforces_scope():
    from app.conversation_interactions import receivable_choice, require_confirmed_receivable_dataset
    chosen, label = receivable_choice("客户来款；保持全部可见审核状态、不限日期，只统计单据数。")
    assert chosen == {"fin_arm_receive"} and label == "客户来款"
    assert receivable_choice("可能是客户来款") is None
    assert receivable_choice("客户来款，改成所有账套") is None
    assert receivable_choice("两种分别统计")[0] == {"fin_arm_receive", "fin_arm_other"}
    require_confirmed_receivable_dataset(chosen, {"dataset": "fin_arm_receive"})
    with pytest.raises(AppError, match="只可查询"):
        require_confirmed_receivable_dataset(chosen, {"dataset": "fin_arm_other"})
    with pytest.raises(AppError, match="只可查询"):
        require_confirmed_receivable_dataset(chosen, {"metrics": [
            {"query": {"dataset": "fin_arm_receive"}}, {"query": {"dataset": "fin_arm_other"}}
        ]}, batch=True)
    require_confirmed_receivable_dataset(None, {"dataset": "other_unrelated"})


@pytest.mark.parametrize("arguments,batch", [
    ({"metrics": None}, True), ({"metrics": {}}, True),
    ({"metrics": [{"query": {"dataset": []}}]}, True),
    ({"dataset": ["fin_arm_receive"]}, False),
])
def test_bad_confirmed_scope_arguments_fail_closed(arguments, batch):
    from app.conversation_interactions import require_confirmed_receivable_dataset
    with pytest.raises(AppError, match="只可查询"):
        require_confirmed_receivable_dataset({"fin_arm_receive"}, arguments, batch=batch)
