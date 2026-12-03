"""Private, version-pinned, read-only manual search for an assistant's official knowledge."""
import hashlib
import json
import re
import sqlite3
from contextlib import closing

from pydantic import BaseModel, ConfigDict, Field

from .db import now
from .security import AppError

NAME = "manual_search"
TOOL = "mcp__workspace__manual_search"
SOURCE_RESOURCE = "manual_source"
SCHEMA = """
CREATE TABLE IF NOT EXISTS manual_search_bindings(
  user_id TEXT NOT NULL, assistant_id TEXT NOT NULL, document_id TEXT NOT NULL,
  kb_id TEXT NOT NULL, version INTEGER NOT NULL, sha256 TEXT NOT NULL,
  system TEXT NOT NULL, changed_at TEXT NOT NULL, PRIMARY KEY(user_id,assistant_id,document_id)
);
CREATE TABLE IF NOT EXISTS manual_search_hits(
  run_id TEXT NOT NULL, call_id TEXT NOT NULL, position INTEGER NOT NULL, document_id TEXT NOT NULL,
  version INTEGER NOT NULL, sha256 TEXT NOT NULL, chunk_id TEXT NOT NULL, page INTEGER NOT NULL,
  start INTEGER NOT NULL, end INTEGER NOT NULL, excerpt_sha256 TEXT NOT NULL,
  PRIMARY KEY(run_id,call_id,position)
);
"""


class ManualBinding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    system: str = Field(min_length=1, max_length=80)
    version: int = Field(ge=1)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


def _private_assistant(service, aid, user):
    assistant = service.usable_assistant(aid, user)
    if not user["enabled"] or assistant["scope"] != "private" or assistant["owner_id"] != user["id"]:
        raise AppError(403, "MANUAL_SCOPE_DENIED", "仅支持本人私有助手和本人私有手册")
    return assistant


def bind(service, user, aid, did, request):
    with service.db.transaction():
        assistant = _private_assistant(service, aid, user)
        if request is None:
            service.db.execute("DELETE FROM manual_search_bindings WHERE user_id=? AND assistant_id=? AND document_id=?",
                               (user["id"], aid, did))
            return
        system = request.system.strip()
        if not system or not re.fullmatch(r"[\w\u3400-\u9fff （）()-]{1,80}", system):
            raise AppError(422, "MANUAL_INVALID", "请输入业务系统名称")
        version = service.knowledge.version(did, request.version, user)
        kb = service.knowledge.require(version["kb_id"], user)
        if (not kb["enabled"] or kb["scope"] != "private" or kb["owner_id"] != user["id"]
                or kb["id"] not in json.loads(assistant["knowledge_base_ids"])):
            raise AppError(403, "MANUAL_SCOPE_DENIED", "请先将本人的私有手册知识库绑定到该助手")
        if (version["status"] != "ready" or version["version"] != version["current_version"]
                or version["sha256"] != request.sha256):
            raise AppError(409, "MANUAL_VERSION_CHANGED", "手册版本或索引已经变化，请重新核对")
        _verify_bytes(service, version)
        service.db.execute(
            "INSERT INTO manual_search_bindings VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(user_id,assistant_id,document_id) "
            "DO UPDATE SET kb_id=excluded.kb_id,version=excluded.version,sha256=excluded.sha256,system=excluded.system,"
            "changed_at=excluded.changed_at WHERE (version,sha256,system)!=(excluded.version,excluded.sha256,excluded.system)",
            (user["id"], aid, did, kb["id"], version["version"], request.sha256, system, now()))
        return {"document_id": did, "version": version["version"], "sha256": request.sha256, "system": system}


def _verify_bytes(service, version):
    digest = hashlib.sha256()
    with service.knowledge.content_path(version).open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != version["sha256"]:
        raise AppError(409, "MANUAL_VERSION_CHANGED", "手册原件与登记版本不一致")


def registered(service, user, aid):
    return bool(service.db.one("SELECT 1 FROM manual_search_bindings WHERE user_id=? AND assistant_id=? LIMIT 1",
                               (user["id"], aid)))


def arguments(data):
    if (not isinstance(data, dict) or set(data) - {"query","system","top_k"}
            or not isinstance(data.get("query"), str) or not 1 <= len(data["query"].strip()) <= 500
            or not isinstance(data.get("system",""), str) or len(data.get("system","")) > 80
            or type(data.get("top_k",3)) is not int or not 1 <= data.get("top_k",3) <= 5):
        raise AppError(422, "MANUAL_INVALID", "请输入手册问题，可选系统及 1 至 5 条结果")
    return data


def bindings_for_run(service, user, aid, run_id):
    service.policy.require("agent.knowledge_tools")
    service.policy.require("knowledge.read")
    service.policy.require("knowledge.search")
    assistant = _private_assistant(service, aid, user)
    run = service.require("runs", run_id, user)
    if (run["user_id"] != user["id"] or json.loads(run.get("execution_meta") or "{}").get("recovery_mode") == "answer_only"):
        raise AppError(403, "MANUAL_SCOPE_DENIED", "本次任务不能读取手册")
    snapshot = json.loads(run.get("capability_snapshot") or "{}")
    if snapshot.get("id") != aid:
        raise AppError(403, "MANUAL_SCOPE_DENIED", "本次任务没有绑定该助手")
    links = service.db.all("SELECT * FROM manual_search_bindings WHERE user_id=? AND assistant_id=? "
                           "AND changed_at<=? ORDER BY document_id", (user["id"], aid, run["created_at"]))
    current = set(json.loads(assistant["knowledge_base_ids"])) & set(snapshot.get("knowledge_base_ids", []))
    links = [item for item in links if item["kb_id"] in current]
    if not links:
        raise AppError(403, "MANUAL_SCOPE_DENIED", "本次任务没有可用的私有手册，请检查绑定")
    service.knowledge._official_search_user(sorted({row["kb_id"] for row in links}), user, run_id)
    for row in links:
        version = service.knowledge.version(row["document_id"], row["version"], user)
        pinned = service.db.one("SELECT version FROM knowledge_run_documents WHERE run_id=? AND document_id=?",
                                (run_id, row["document_id"]))
        kb = service.knowledge.require(row["kb_id"], user)
        if (not pinned or pinned["version"] != row["version"] or version["current_version"] != row["version"]
                or row["kb_id"] != version["kb_id"] or version["sha256"] != row["sha256"]
                or version["status"] != "ready" or kb["scope"] != "private" or kb["owner_id"] != user["id"]):
            raise AppError(409, "MANUAL_VERSION_CHANGED", "手册或其可见范围已经变化，请重新核对")
    # The Harness rechecks this permission at dispatch and before it accepts a result.
    # Any earlier hit in this run must still refer to the same approved document.
    allowed = {(row["document_id"], row["version"], row["sha256"]) for row in links}
    for hit in service.db.all("SELECT DISTINCT document_id,version,sha256 FROM manual_search_hits WHERE run_id=?", (run_id,)):
        if (hit["document_id"], hit["version"], hit["sha256"]) not in allowed:
            raise AppError(409, "MANUAL_VERSION_CHANGED", "查询使用的手册已撤销，请重新开始任务")
    return links


def require_source_binding(service, user, run, assistant, kb, version, sha256):
    """Recheck a recorded manual source without requiring a still-active run."""
    for feature in ("agent.knowledge_tools", "knowledge.read", "knowledge.search"):
        service.policy.require(feature)
    snapshot = json.loads(run.get("capability_snapshot") or "{}")
    if (run["user_id"] != user["id"] or assistant["scope"] != "private"
            or assistant["owner_id"] != user["id"] or kb["scope"] != "private" or kb["owner_id"] != user["id"]
            or snapshot.get("id") != assistant["id"] or kb["id"] not in snapshot.get("knowledge_base_ids", [])
            or version["version"] != version["current_version"] or version["status"] != "ready"
            or version["sha256"] != sha256 or not service.db.one(
                "SELECT 1 FROM manual_search_bindings b JOIN knowledge_run_documents d "
                "ON d.document_id=b.document_id AND d.version=b.version "
                "WHERE b.user_id=? AND b.assistant_id=? AND b.kb_id=? AND b.document_id=? "
                "AND b.version=? AND b.sha256=? AND b.changed_at<=? AND d.run_id=?",
                (user["id"], assistant["id"], kb["id"], version["document_id"], version["version"],
                 sha256, run["created_at"], run["id"]))):
        raise AppError(404, "SOURCE_UNAVAILABLE", "该手册来源已不在当前授权范围内")


def _tokens(text):
    text = text.lower()
    cjk = "".join(re.findall(r"[\u3400-\u9fff]", text))
    grams = [cjk[i:i+2] for i in range(len(cjk)-1)]
    return grams + re.findall(r"[a-z0-9_]{2,}", text)


def search(service, user, aid, run_id, call_id, data):
    args = arguments(data)
    system = args.get("system", "").strip().casefold()
    terms = list(dict.fromkeys(_tokens(args["query"])))
    empty = {"status": "insufficient_evidence", "results": [], "message": "当前资料不足以确认。请说明具体系统、模块或操作目标。"}
    with service.db.transaction():
        links = [r for r in bindings_for_run(service, user, aid, run_id) if not system or r["system"].casefold() == system]
        if not links or not terms:
            return empty
        # Native manual_search uses quoted Chinese bigrams and Latin tokens with FTS5 BM25.
        # Index only approved revisions in this request. No other user's text influences ranking.
        with closing(sqlite3.connect(":memory:")) as index:
            index.execute("CREATE VIRTUAL TABLE matches USING fts5(tokens)")
            chunks = []
            for link in links:
                version = service.knowledge.version(link["document_id"], link["version"], user)
                _verify_bytes(service, version)
                rows = service.db.all("SELECT id,page,start,end,text FROM knowledge_chunks WHERE document_id=? "
                                      "AND version=? ORDER BY page,start", (link["document_id"], link["version"]))
                for row in rows:
                    chunks.append((link, version, row))
                    index.execute("INSERT INTO matches(rowid,tokens) VALUES(?,?)", (len(chunks)," ".join(_tokens(row["text"]))))
            query = " OR ".join('"' + t + '"' for t in terms)
            hits = index.execute("SELECT rowid FROM matches WHERE matches MATCH ? ORDER BY bm25(matches),rowid LIMIT ?",
                                 (query,args.get("top_k",3))).fetchall()
        results = []
        for key, in hits:
            binding, version, row = chunks[key-1]
            excerpt = row["text"][:1200]
            if not excerpt.strip():
                continue
            end = row["start"] + len(excerpt)
            service.db.execute("INSERT INTO manual_search_hits VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                               (run_id, call_id, len(results) + 1, binding["document_id"], binding["version"], binding["sha256"],
                                row["id"], row["page"], row["start"], end, hashlib.sha256(excerpt.encode()).hexdigest()))
            source = service.evidence.register(
                run_id, "knowledge", version["name"],
                {"page": row["page"] if version["mime_type"] == "application/pdf" else None,
                 "sha256": binding["sha256"], "version": binding["version"], "chunk_id": row["id"],
                 "start": row["start"], "end": end},
                excerpt, resource_type=SOURCE_RESOURCE, resource_id=binding["kb_id"],
                document_id=binding["document_id"], document_version=binding["version"], tool_name=TOOL)
            # The model can quote an opaque marker without receiving the private document locator.
            results.append({"system": binding["system"], "excerpt": excerpt,
                            "source_id": source["id"], "citation": f"[[source:{source['id']}]]"})
        return {"status":"found","results":results} if results else empty

def require_readable_history(service, conversation_id, user_id, candidate_runs):
    """A resumed or seeded native chat must not reuse material that has since been revoked."""
    hits = service.db.all(candidate_runs + """
        SELECT DISTINCT h.document_id,h.version,h.sha256 FROM candidate_runs r JOIN manual_search_hits h ON h.run_id=r.run_id
        """, {"conversation": conversation_id, "user": user_id})
    if not hits:
        return
    try:
        user = service.require("users", user_id)
        conv = service.require("conversations", conversation_id, user)
        assistant = _private_assistant(service, conv["assistant_id"], user)
        for hit in hits:
            grant = service.db.one("SELECT * FROM manual_search_bindings WHERE user_id=? AND assistant_id=? AND document_id=? "
                                   "AND version=? AND sha256=?", (user_id,assistant["id"],hit["document_id"],hit["version"],hit["sha256"]))
            if not grant or grant["kb_id"] not in json.loads(assistant["knowledge_base_ids"]):
                raise AppError(403, "MANUAL_SCOPE_DENIED", "")
            kb = service.knowledge.require(grant["kb_id"], user)
            version = service.knowledge.version(hit["document_id"], hit["version"], user)
            if (not kb["enabled"] or kb["scope"]!="private" or kb["owner_id"] != user_id or version["status"]!="ready"
                    or version["current_version"] != hit["version"] or version["sha256"] != hit["sha256"]):
                raise AppError(403, "MANUAL_SCOPE_DENIED", "")
    except AppError as exc:
        if exc.status not in (403,404,409):
            raise
        raise AppError(409,"BUSINESS_CONTEXT_REQUIRES_NEW_CONVERSATION","这段对话使用的手册已变更。请新建对话继续。") from None
