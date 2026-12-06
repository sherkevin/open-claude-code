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
