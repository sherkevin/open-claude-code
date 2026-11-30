"""Synthetic procedures must retain their conditions and survive a final access check."""

import pytest

from app.manual_knowledge import lookup_manual
from app.security import AppError
from test_knowledge_evidence import system
from test_manual_knowledge import ANSWER, QUESTION, approved_document, assert_insufficient, prepare


@pytest.mark.parametrize("heading", ["", "# 合成样卡流程\n"], ids=["file-preamble", "parent-section"])
def test_never_release_steps_without_their_prerequisite(system, heading):
    _, service, users = system
    owner = users["owner"]
    condition = "前置条件：仅限已完成合成复核的样卡。"
    content = f"{heading}{condition}\n\n## {QUESTION}\n\n{ANSWER}\n"
    manual = approved_document(service, owner, content.encode())
    _, run_id = prepare(service, owner, [manual.kb_id])
    records = []

    result = lookup_manual(service.knowledge, owner, run_id, QUESTION, [manual], record_evidence=records.append)

    if result["status"] == "found":
        assert condition in result["message"] and ANSWER in result["message"]
        assert records
    else:
        assert_insufficient(result, records)


@pytest.mark.parametrize(
    "body",
    ["1. 打开合成样卡（见 P. 27）。", "    1. 这是缩进的合成代码示例。"],
    ids=["printed-page-reference", "indented-code-block"],
)
def test_never_release_unapproved_display_forms(system, body):
    _, service, users = system
    owner = users["owner"]
    manual = approved_document(service, owner, f"## {QUESTION}\n\n{body}\n".encode())
    _, run_id = prepare(service, owner, [manual.kb_id])
    records = []

    result = lookup_manual(service.knowledge, owner, run_id, QUESTION, [manual], record_evidence=records.append)

    assert_insufficient(result, records)
    assert body.strip() not in result["message"]
    assert "P. 27" not in result["message"]


@pytest.mark.parametrize("change", ["remove-run-pin", "reindex-version"])
def test_recheck_the_pinned_ready_version_after_audit(system, change):
    _, service, users = system
    owner = users["owner"]
    manual = approved_document(service, owner)
    _, run_id = prepare(service, owner, [manual.kb_id])
    audited = []

    def record_then_change(record):
        audited.append(record["document_id"])
        if change == "remove-run-pin":
            cursor = service.db.execute(
                "DELETE FROM knowledge_run_documents WHERE run_id=? AND document_id=?",
                (run_id, manual.document_id),
            )
        else:
            cursor = service.db.execute(
                "UPDATE knowledge_versions SET status='processing' WHERE document_id=? AND version=?",
                (manual.document_id, manual.version),
            )
        assert cursor.rowcount == 1

    try:
        result = lookup_manual(service.knowledge, owner, run_id, QUESTION, [manual], record_evidence=record_then_change)
    except AppError as error:
        assert error.status in {403, 404, 409}
        assert ANSWER not in error.message
    else:
        assert result["status"] == "insufficient_evidence"
        assert ANSWER not in result["message"]
    assert audited == [manual.document_id]


def test_original_must_match_the_approved_digest(system, tmp_path, monkeypatch):
    _, service, users = system
    owner = users["owner"]
    manual = approved_document(service, owner)
    _, run_id = prepare(service, owner, [manual.kb_id])
    different = tmp_path / "different-original.md"
    different.write_text(f"## {QUESTION}\n\n1. 不同版本的合成步骤。", encoding="utf-8")
    monkeypatch.setattr(service.knowledge, "content_path", lambda version: different)
    records = []
    with pytest.raises(AppError) as error:
        lookup_manual(service.knowledge, owner, run_id, QUESTION, [manual], record_evidence=records.append)
    assert error.value.code == "MANUAL_SOURCE_CHANGED"
    assert not records


@pytest.mark.parametrize(
    "chapter",
    [
        f"## {QUESTION}\n1. 打开样卡。\n\n## 通用要求\n1. 每项操作前须复核颜色。",
        f"## {QUESTION}\n1. 选择样卡。\n2. 操作流程待补充。",
        f"## {QUESTION}\n1. TODO",
        f"## {QUESTION}\n1. 选择样卡（《合成操作指南》第二章）。",
    ],
    ids=["following-prerequisite", "unfinished-second-step", "todo", "printed-book-title"],
)
def test_incomplete_or_private_procedure_returns_no_steps_or_locator(system, chapter):
    _, service, users = system
    owner = users["owner"]
    binding = approved_document(service, owner, chapter.encode())
    _, run_id = prepare(service, owner, [binding.kb_id])
    audit = []
    answer = lookup_manual(service.knowledge, owner, run_id, QUESTION, [binding], record_evidence=audit.append)
    assert_insufficient(answer, audit)
    assert "选择样卡" not in answer["message"] and "合成操作指南" not in answer["message"]


def test_nested_heading_still_counts_towards_system_ambiguity(system):
    _, service, users = system
    owner = users["owner"]
    chapter = f"## {QUESTION}\n1. 打开状态为待确认的样卡。"
    flat = approved_document(service, owner, chapter.encode(), "甲")
    nested = approved_document(service, owner, f"# 复核流程\n\n{chapter}".encode(), "乙")
    _, run_id = prepare(service, owner, [flat.kb_id, nested.kb_id])
    audit = []
    for bindings in ([flat, nested], [nested, flat]):
        answer = lookup_manual(service.knowledge, owner, run_id, QUESTION, bindings, record_evidence=audit.append)
        assert_insufficient(answer, audit)
        assert "系统" in answer["message"]
    reply = lookup_manual(service.knowledge, owner, run_id, QUESTION, [flat, nested],
                          system="甲", record_evidence=audit.append)
    assert "打开状态为待确认的样卡" in reply["message"]
    assert [entry["document_id"] for entry in audit] == [flat.document_id]


@pytest.mark.parametrize(
    "gap",
    [
        "暂无具体步骤。", "没有具体说明。", "缺少详细的操作步骤。", "尚无操作说明。",
        "未给出可执行的流程。", "暂时没有提供相关操作指引。", "本页并无进一步说明。",
        "具体步骤尚未列出。", "操作说明目前不完整。", "操作步骤未明确。",
        "暂未提供这一环节的具体步骤。", "此处尚未整理出操作步骤。", "暂无有效的步骤可供使用。",
        "暂无。", "暂无办理详情。", "目前尚无资料。", "此步骤正在编制中。",
    ],
)
def test_explicitly_missing_guidance_invalidates_the_whole_procedure(gap):
    from app.manual_knowledge import _procedure

    assert _procedure("演示系统", "如何登记？", f"1. 打开登记页。\n2. {gap}", "合成文档.md") is None


@pytest.mark.parametrize(
    "step",
    ["没有记录时，点击新建。", "如缺少必填字段，填写后保存。", "选择暂无说明的样卡。",
     "暂无库存时打开补货页。", "如没有具体说明，请点击帮助。", "查看缺少资料的样卡。"],
)
def test_missing_business_data_can_be_a_condition_for_an_explicit_action(step):
    from app.manual_knowledge import _procedure

    assert _procedure("演示系统", "如何登记？", f"1. {step}", "合成文档.md").endswith(f"1. {step}")
