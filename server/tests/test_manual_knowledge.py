"""Offline checks with a synthetic FAQ and an explicitly approved revision."""

import hashlib
from dataclasses import replace

import pytest

from app.db import uid
from app.manual_knowledge import ApprovedManual, lookup_manual
from app.security import AppError
from test_knowledge_evidence import login, system


SYSTEM = "演示台"
QUESTION = "如何在演示台查看样卡？"
OTHER_QUESTION = "如何在演示台关闭样卡？"
ANSWER = "1. 在合成查看页选择蓝色样卡。\n2. 确认样卡编号完整后打开预览。"
OTHER_ANSWER = "1. 此段只描述另一个合成功能。"
COMPANY_TEXT = "1. 这是公司资料里的同题段落。"
FILENAME = "演示参考.md"
MANUAL = f"## {QUESTION}\n\n{ANSWER}\n\n## 其他测试主题\n\n{OTHER_ANSWER}\n".encode()


def prepare(service, user, kb_ids, question=QUESTION):
    assistant = service.save_assistant(
        {"name": "合成手册测试", "connections": [], "knowledge_base_ids": kb_ids}, user=user
    )
    conversation = service.create_conversation({"assistant_id": assistant["id"], "title": "合成测试"}, user)
    run, _ = service.prepare_run(
        conversation["id"], {"text": question, "file_ids": [], "client_request_id": uid()}, user
    )
    return assistant["id"], run["run_id"]


def approved_document(service, owner, content=MANUAL, system_name=SYSTEM):
    kb = service.knowledge.save({"name": "隔离手册测试"}, owner)
    doc = service.knowledge.upload(kb["id"], owner, FILENAME, content)
    assert doc["status"] == "ready"
    return ApprovedManual(kb["id"], doc["id"], doc["version"], doc["sha256"], system_name)


def assert_insufficient(result, records):
    assert set(result) == {"status", "message"}
    assert result["status"] == "insufficient_evidence"
    assert "当前资料不足以确认" in result["message"]
    assert any(word in result["message"] for word in ("模块", "目标", "功能", "系统"))
    assert not records
    for unrelated in (ANSWER, OTHER_ANSWER, COMPANY_TEXT, FILENAME):
        assert unrelated not in result["message"]


def test_approved_steps_are_public_but_locators_stay_internal(system):
    client, service, users = system
    owner = users["owner"]
    manual = approved_document(service, owner)
    company_kb = service.knowledge.save({"name": "合成公司资料"}, owner)
    # Same filename and headings, both inside and outside the manual's collection.
    for kb_id in (manual.kb_id, company_kb["id"]):
        company = f"## {QUESTION}\n\n{COMPANY_TEXT}\n\n## {OTHER_QUESTION}\n\n{COMPANY_TEXT}"
        service.knowledge.upload(kb_id, owner, FILENAME, company.encode())
    _, run_id = prepare(service, owner, [company_kb["id"], manual.kb_id])
    records = []
    result = lookup_manual(
        service.knowledge, owner, run_id, QUESTION.replace("？", "?"), [manual],
        system=SYSTEM, record_evidence=records.append,
    )
    assert set(result) == {"status", "message"}
    assert result["status"] == "found"
    message = result["message"]
    assert message.splitlines()[0].startswith(f"【{SYSTEM}｜") and message.splitlines()[0].endswith("】")
    for required in (SYSTEM, "查看样卡", ANSWER):
        assert required in message
    for hidden in (FILENAME, COMPANY_TEXT, OTHER_ANSWER, manual.sha256, manual.document_id,
                   manual.kb_id, "/api/", "[[source:", "引用", "来源", "页码", "片段"):
        assert hidden not in message

    record, = records
    assert set(record) == {"run_id", "kb_id", "document_id", "version", "sha256", "section", "start", "end"}
    assert record["run_id"] == run_id and record["kb_id"] == manual.kb_id
    assert record["document_id"] == manual.document_id and record["version"] == manual.version
    assert record["section"] == QUESTION
    login(client, "owner")
    url = f"/api/v1/knowledge-documents/{record['document_id']}/content?version={record['version']}"
    original = client.get(url)
    assert original.status_code == 200 and original.content == MANUAL
    assert record["sha256"] == hashlib.sha256(original.content).hexdigest()
    assert original.content.decode()[record["start"]:record["end"]] == ANSWER
    public_sources = client.get(f"/api/v1/runs/{run_id}/sources")
    assert public_sources.status_code == 200 and public_sources.json() == []

    # Only the company documents have an exact heading for this different operation.
    records.clear()
    missing = lookup_manual(service.knowledge, owner, run_id, OTHER_QUESTION, [manual], record_evidence=records.append)
    assert_insufficient(missing, records)
    other_system = lookup_manual(
        service.knowledge, owner, run_id, QUESTION, [manual], system="第二合成系统", record_evidence=records.append,
    )
    assert_insufficient(other_system, records)


@pytest.mark.parametrize("with_company_document", [False, True], ids=["empty", "company-only"])
def test_without_approved_manual_returns_no_steps(system, with_company_document):
    _, service, users = system
    owner = users["owner"]
    kb = service.knowledge.save({"name": "合成资料"}, owner)
    if with_company_document:
        service.knowledge.upload(kb["id"], owner, FILENAME, f"## {QUESTION}\n\n{COMPANY_TEXT}".encode())
    _, run_id = prepare(service, owner, [kb["id"]])
    records = []
    result = lookup_manual(service.knowledge, owner, run_id, QUESTION, [], record_evidence=records.append)
    assert_insufficient(result, records)


def test_heading_with_only_a_description_cannot_supply_steps(system):
    _, service, users = system
    owner = users["owner"]
    manual = approved_document(service, owner, f"## {QUESTION}\n\n本页介绍演示台。".encode())
    _, run_id = prepare(service, owner, [manual.kb_id])
    records = []
    result = lookup_manual(service.knowledge, owner, run_id, QUESTION, [manual], record_evidence=records.append)
    assert_insufficient(result, records)
    assert "本页介绍" not in result["message"]


def test_user_scope_unbound_manual_and_revocation(system):
    client, service, users = system
    owner, peer = users["owner"], users["peer"]
    manual = approved_document(service, owner)
    assistant_id, run_id = prepare(service, owner, [manual.kb_id])
    _, unbound_run = prepare(service, owner, [])
    records = []
    with pytest.raises(AppError):
        lookup_manual(service.knowledge, peer, run_id, QUESTION, [manual], record_evidence=records.append)
    with pytest.raises(AppError):
        lookup_manual(service.knowledge, owner, unbound_run, QUESTION, [manual], record_evidence=records.append)
    login(client, "peer")
    for endpoint in ("content", "chunks"):
        url = f"/api/v1/knowledge-documents/{manual.document_id}/{endpoint}?version={manual.version}"
        assert client.get(url).status_code == 404

    service.save_assistant({"knowledge_base_ids": []}, assistant_id, user=owner)
    with pytest.raises(AppError):
        lookup_manual(service.knowledge, owner, run_id, QUESTION, [manual], record_evidence=records.append)
    assert not records


def test_binding_must_match_document_hash_collection_and_snapshot_version(system):
    _, service, users = system
    owner = users["owner"]
    manual = approved_document(service, owner)
    other_kb = service.knowledge.save({"name": "另一合成库"}, owner)
    _, run_id = prepare(service, owner, [manual.kb_id, other_kb["id"]])
    records = []
    for invalid in (replace(manual, sha256="0" * 64), replace(manual, kb_id=other_kb["id"])):
        with pytest.raises(AppError):
            lookup_manual(service.knowledge, owner, run_id, QUESTION, [invalid], record_evidence=records.append)

    revised = service.knowledge.upload(
        manual.kb_id, owner, FILENAME, MANUAL.replace(ANSWER.encode(), OTHER_ANSWER.encode()), manual.document_id
    )
    newer = replace(manual, version=revised["version"], sha256=revised["sha256"])
    with pytest.raises(AppError):
        lookup_manual(service.knowledge, owner, run_id, QUESTION, [newer], record_evidence=records.append)
    assert not records


def test_same_faq_in_two_systems_requires_a_system_then_uses_its_steps(system):
    _, service, users = system
    owner = users["owner"]
    question = "如何查看合成样卡？"
    first_steps = "1. 选择琥珀色测试卡。"
    second_steps = "1. 选择靛蓝色测试卡。"
    first = approved_document(service, owner, f"## {question}\n\n{first_steps}".encode(), "第一合成台")
    second = approved_document(service, owner, f"## {question}\n\n{second_steps}".encode(), "第二合成台")
    _, run_id = prepare(service, owner, [first.kb_id, second.kb_id], question)
    records = []
    ambiguous = lookup_manual(
        service.knowledge, owner, run_id, question, [first, second], record_evidence=records.append,
    )
    assert set(ambiguous) == {"status", "message"} and ambiguous["status"] != "found"
    assert "系统" in ambiguous["message"]
    assert first_steps not in ambiguous["message"] and second_steps not in ambiguous["message"]
    assert not records

    specific = lookup_manual(
        service.knowledge, owner, run_id, question, [first, second], system=second.system, record_evidence=records.append,
    )
    assert specific["status"] == "found"
    assert second_steps in specific["message"] and first_steps not in specific["message"]
    assert second.system in specific["message"]
    record, = records
    assert record["document_id"] == second.document_id and record["sha256"] == second.sha256


def test_audit_failure_does_not_release_a_successful_answer(system):
    _, service, users = system
    owner = users["owner"]
    manual = approved_document(service, owner)
    _, run_id = prepare(service, owner, [manual.kb_id])
    attempted = []

    def unavailable(record):
        attempted.append(record["document_id"])
        raise OSError("synthetic local audit unavailable")

    try:
        result = lookup_manual(service.knowledge, owner, run_id, QUESTION, [manual], record_evidence=unavailable)
    except (AppError, OSError):
        pass
    else:
        assert result["status"] != "found"
        assert ANSWER not in result["message"]
    assert attempted == [manual.document_id]
