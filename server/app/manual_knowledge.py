"""Offline procedure lookup over explicitly approved manual revisions.

Trusted setup supplies the bindings and the private audit sink. This module is
not registered as a workspace tool and never creates a public source card.
"""

from dataclasses import dataclass
from pathlib import Path
import hashlib
import re

from .security import AppError


@dataclass(frozen=True)
class ApprovedManual:
    kb_id: str
    document_id: str
    version: int
    sha256: str
    system: str


def _key(text):
    return text.strip().rstrip("？?").rstrip()


_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+([^\r\n]+)", re.MULTILINE)
# These layouts can conceal headings in examples, HTML or other constructs.
# The local extractor only understands plain, numbered Markdown procedures.
_COMPLEX = re.compile(r"^(?: {4}|\t|[ \t]*(?:`{3}|~{3}|<|=+[ \t]*\r?$|-+[ \t]*\r?$))", re.MULTILINE)
_PRIVATE = re.compile(
    r"[\[\]<>`#]|https?://|/api/|(?:来源|手册|页码|检索|引用|数据库字段|工具参数|错误栈)"
    r"|第\s*[一二三四五六七八九十百零〇\d]+\s*[页頁]|\b(?:pp?\.|pages?)\s*\d+"
    r"|\b(?:source|manual_search|top_k|traceback|sha256)\b"
    r"|\b\w+_\w+\b|\.(?:pdf|md|docx?)\b", re.IGNORECASE,
)


def _sections(text, query):
    if _COMPLEX.search(text):
        return
    headings = list(_HEADING.finditer(text))
    # Mixed levels or introductory prose may put required conditions outside
    # the matching entry. Do not answer from an isolated part of that manual.
    if not headings or text[:headings[0].start()].strip():
        return
    if any(len(h[1]) != len(headings[0][1]) for h in headings):
        return
    for index, heading in enumerate(headings):
        title = re.sub(r"[ \t]+#+[ \t]*$", "", heading[2]).strip()
        if _key(title) != query:
            continue
        boundary = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        body = text[heading.end():boundary]
        start = heading.end() + len(body) - len(body.lstrip())
        yield title, start, body.strip()


def _procedure(system, title, body, filename):
    # Only emit a complete, consecutive sequence. Do not discard unmatched
    # lines: a discarded condition could change the meaning of a procedure.
    visible = f"{system}\n{title}\n{body}"
    if len(body) > 24000 or _PRIVATE.search(visible) or filename.casefold() in visible.casefold():
        return None
    lines = []
    steps = 0
    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        numbered = re.fullmatch(r"([1-9][0-9]{0,2})[.)、][ \t]*(\S.*)", line)
        if numbered and int(numbered[1]) == steps + 1:
            steps += 1
            lines.append(f"{steps}. {numbered[2]}")
        elif re.fullmatch(r"(?:注意(?:事项)?|前置条件|必填项)[：:][ \t]*\S.*", line):
            lines.append(line)
        else:
            return None
    return "\n".join([f"【{system}｜{title}】", *lines]) if steps else None


def _approved_text(knowledge, user, run_id, manual):
    pinned = knowledge.db.one(
        "SELECT version FROM knowledge_run_documents WHERE run_id=? AND document_id=?",
        (run_id, manual.document_id),
    )
    if not pinned or pinned["version"] != manual.version:
        raise AppError(409, "MANUAL_VERSION_UNAVAILABLE", "本次任务未固定该手册版本")
    version = knowledge.version(manual.document_id, manual.version, user)
    if version["kb_id"] != manual.kb_id or version["sha256"] != manual.sha256:
        raise AppError(409, "MANUAL_SOURCE_CHANGED", "文档与获准手册来源不一致")
    if version["status"] != "ready":
        raise AppError(409, "KNOWLEDGE_NOT_READY", "手册尚未完成索引")
    if Path(version["name"]).suffix.lower() != ".md":
        return version["name"], ""
    # The reviewed digest is for the original bytes. Match and cite those
    # bytes even if a derived text index is stale or has been rebuilt.
    raw = knowledge.content_path(version).read_bytes()
    if hashlib.sha256(raw).hexdigest() != manual.sha256:
        raise AppError(409, "MANUAL_SOURCE_CHANGED", "手册原文与获准版本不一致")
    encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    return version["name"], raw.decode(encoding)


def lookup_manual(knowledge, user, run_id, question, approved_manuals, *, record_evidence, system=None):
    """Answer from a unique FAQ entry. Only the private callback gets its locator."""
    if not run_id or not isinstance(question, str) or len(question) > 2000 or not _key(question):
        raise AppError(422, "INVALID_QUERY", "请输入有效的手册问题")
    for capability in ("agent.knowledge_tools", "knowledge.read", "knowledge.search"):
        knowledge.service.policy.require(capability)
    manuals = list(dict.fromkeys(m for m in approved_manuals if system is None or m.system == system))
    kb_ids = list(dict.fromkeys(m.kb_id for m in manuals))
    insufficient = {"status": "insufficient_evidence",
                    "message": "当前资料不足以确认。请说明具体系统、模块、单据或操作目标。"}
    match = None
    with knowledge.db.transaction():
        user = knowledge._official_search_user(kb_ids, user, run_id)
        for manual in manuals:
            filename, text = _approved_text(knowledge, user, run_id, manual)
            for title, start, body in _sections(text, _key(question)):
                if match is not None:
                    return {"status": "insufficient_evidence",
                            "message": "当前资料不足以确认唯一流程。请说明系统名称和具体模块。"}
                match = manual, title, start, body, filename, text
        if match is None:
            return insufficient
        manual, title, start, body, filename, original_text = match
        message = _procedure(manual.system, title, body, filename)
        if not message:
            return insufficient
        locator = {"run_id": run_id, "kb_id": manual.kb_id, "document_id": manual.document_id,
                   "version": manual.version, "sha256": manual.sha256, "section": title,
                   "start": start, "end": start + len(body)}

    # This record is for the trusted reviewer, never the public run source
    # registry, chat text, model context or tool result. A failed sink stops
    # delivery. Recheck scope after the callback, which may perform I/O.
    record_evidence(locator)
    with knowledge.db.transaction():
        user = knowledge._official_search_user([manual.kb_id], user, run_id)
        if _approved_text(knowledge, user, run_id, manual) != (filename, original_text):
            raise AppError(409, "MANUAL_SOURCE_CHANGED", "手册原文发生变化，请重新检索")
    return {"status": "found", "message": message}
