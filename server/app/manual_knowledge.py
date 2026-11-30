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
    r"[《》〈〉\[\]<>`#]|https?://|/api/|(?:来源|手册|页码|检索|引用|参见|参阅|详见|数据库字段|工具参数|错误栈)"
    r"|第\s*[一二三四五六七八九十百零〇\d]+\s*[页頁]|\b(?:pp?\.|pages?)\s*\d+"
    r"|\b(?:source|manual_search|top_k|traceback|sha256)\b"
    r"|\b\w+_\w+\b|\.(?:pdf|md|docx?)\b", re.IGNORECASE,
)
_NUMBERED = re.compile(r"([1-9][0-9]{0,2})[.)、][ \t]*(\S.*)")
_SHARED_HEADING = re.compile(
    r"通用|共通|公共|全局|前提|前置|先决|须知|必读|总则|注意事项|适用范围|统一要求|"
    r"\b(?:global|prerequisites?|general requirements)\b", re.IGNORECASE,
)
_SHARED_SCOPE = re.compile(r"(?:所有|全部|任[一何]|各项|每[个项次])(?:的)?(?:操作|流程|模块|步骤)")
_UNFINISHED = re.compile(
    r"(?:待|尚待|有待)(?:补充|补全|完善|编写)|(?:步骤|流程|操作)(?:待填写|待确认|暂缺|省略|未定|未提供)"
    r"|占位(?:符)?|\b(?:TODO|TBD|FIXME|placeholder)\b|\.{3}|…", re.IGNORECASE,
)

# A negative statement about procedure information is not itself a step.
# Match the two concepts within a clause, irrespective of modifier or word order.
_GUIDANCE = re.compile(r"步骤|说明|流程|指引|指南|方法|细则|指示|指导|资料|细节|详情|内容|正文|教程|操作路径|操作文档")
_ABSENCE = re.compile(
    r"没有|缺少|缺乏|欠缺|缺失|暂缺|空缺|不详|不完整|未明确|未定|不足以|"
    r"无(?!须|需|误|关|论|线|效)|(?:正在|尚在|仍在)(?:编写|编制|拟定|制定|整理)|"
    r"(?:未|暂不)(?:曾|能|予以)?(?:给出|提供|列出|记录|编写|载明|描述|制定|确定|公布|整理|编制|说明|补充)"
)
_EMPTY_STEP = re.compile(
    r"(?:(?:目前|当前|暂时|仍然|此处|本项)\s*)?(?:暂无|尚无|未有|没有|无|略|同上|待定|暂缺|不详|"
    r"待补|待续|未提供|未给出|待更新|后续更新|敬请期待|N/?A|TBA)[\s。.!！]*", re.IGNORECASE,
)
_ACTION = re.compile(r"点击|单击|选择|选中|填写|输入|保存|提交|打开|新建|新增|创建|查看|核对|确认|复核|检查|登记|联系|上传|记录到")


def _sections(text, query):
    headings = list(_HEADING.finditer(text))
    if not headings:
        return
    matches = []
    standalone = not _COMPLEX.search(text) and not text[:headings[0].start()].strip()
    for index, heading in enumerate(headings):
        title = re.sub(r"[ \t]+#+[ \t]*$", "", heading[2]).strip()
        end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        body = text[heading.end():end]
        if len(heading[1]) != len(headings[0][1]):
            standalone = False
        if _key(title) == query:
            start = heading.end() + len(body) - len(body.lstrip())
            matches.append((title, start, body.strip()))
        elif (_SHARED_HEADING.search(title) or _SHARED_SCOPE.search(body)
              or (not title.endswith(("？", "?")) and any(
                  not _NUMBERED.fullmatch(line.strip()) for line in body.splitlines() if line.strip()
              ))):
            # A sibling may qualify the whole procedure. Its content would
            # fall outside the single contiguous span recorded for this answer.
            standalone = False
    # Include every exact heading in disambiguation, even when its surrounding
    # document cannot safely supply steps. Never emit such an entry as an answer.
    for title, start, body in matches:
        yield title, start, body if standalone else None


def _missing_guidance(body):
    for line in body.splitlines():
        text = re.sub(r"^\s*\d+[.)、]\s*", "", line)
        for sentence in re.split(r"[。；;！!？?]", text):
            clauses = re.split(r"[，,]", sentence)
            for i, clause in enumerate(clauses):
                missing = _ABSENCE.search(clause)
                subject = _GUIDANCE.search(clause)
                if not missing or not subject:
                    continue
                # Only exempt an explicit data condition with an action, or a
                # named field value used as the object of an instruction.
                tail = clause[max(missing.end(), subject.end()):]
                if (i + 1 < len(clauses) and
                        (clause.lstrip().startswith(("如果", "若", "如", "当")) or clause.rstrip().endswith("时"))
                        and _ACTION.search(clauses[i + 1])):
                    continue
                remainder = clause[missing.end():]
                condition = re.search(r"(?:时|则|情况下)", remainder)
                if condition and _ACTION.search(remainder[condition.end():]):
                    continue
                prefix = clause[:min(subject.start(), missing.start())]
                if _ACTION.search(prefix) and (tail.startswith(("的", "”", "」")) or "是否" in prefix):
                    continue
                return True
    return False


def _procedure(system, title, body, filename):
    # Only emit a complete, consecutive sequence. Do not discard unmatched
    # lines: a discarded condition could change the meaning of a procedure.
    visible = f"{system}\n{title}\n{body}"
    if (len(body) > 24000 or _PRIVATE.search(visible) or _UNFINISHED.search(body) or _missing_guidance(body)
            or Path(filename).stem.casefold() in visible.casefold()):
        return None
    lines = []
    steps = 0
    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        numbered = _NUMBERED.fullmatch(line)
        if numbered and int(numbered[1]) == steps + 1:
            instruction = numbered[2]
            if not any(c.isalnum() for c in instruction) or _EMPTY_STEP.fullmatch(instruction):
                return None
            steps += 1
            lines.append(f"{steps}. {instruction}")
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
        if body is None:
            return insufficient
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
