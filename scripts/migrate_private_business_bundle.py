"""Owner-authenticated, bounded migration of reviewed private business rules.

No database access, browser automation, credential files, impersonation, MCP
dispatch or business actions. Only existing authenticated API routes are used.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

import httpx

MARKER = "\n\n<!-- kaiwu-reviewed-private-default-rules:"
ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
SHA = re.compile(r"^[a-f0-9]{64}$")


class MigrationError(RuntimeError):
    pass


def check(condition, message):
    if not condition:
        raise MigrationError(message)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def request(client, method, path, expected=200, payload=None):
    # Never print response bodies, cookies, transport configuration or credentials.
    try:
        kwargs = {} if payload is None else {"json": payload}
        response = client.request(method, path, **kwargs)
    except httpx.HTTPError as exc:
        raise MigrationError(f"{method} {path}: transport error; check server state before retrying") from exc
    check(response.status_code == expected,
          f"{method} {path}: HTTP {response.status_code}; no automatic retry")
    return response.json()


def resource_id(value):
    check(isinstance(value, str) and ID.fullmatch(value), "Invalid resource identifier")
    return value


def private(row, owner, label):
    check(row.get("scope") == "private" and row.get("owner_id") == owner
          and row.get("can_edit") is True, f"{label}: owner/private scope mismatch")
    check(row.get("enabled") is True, f"{label}: disabled")


def skill_exact(row, spec, owner):
    private(row, owner, "Skill")
    check(row.get("name") == spec["name"], "Skill name mismatch")
    check(row.get("required_tools") == [] and row.get("resources") == {},
          "Skill requests tools or resources")
    body = row.get("instructions")
    check(isinstance(body, str) and digest(body) == spec["body_sha256"],
          "Skill body differs; refusing overwrite")
    return body


def load_plan(path):
    plan = json.loads(path.read_text(encoding="utf-8"))
    check(set(plan) == {"username", "assistant_id", "assistant_base_revision",
                        "assistant_base_sha256", "connection_id", "connection_revision",
                        "existing_skill_ids", "skills"}, "Invalid manifest keys")
    resource_id(plan["assistant_id"])
    resource_id(plan["connection_id"])
    for name in ("assistant_base_revision", "connection_revision"):
        check(type(plan[name]) is int and plan[name] >= 1, f"Invalid {name}")
    check(isinstance(plan["username"], str) and plan["username"], "Invalid username")
    check(SHA.fullmatch(plan["assistant_base_sha256"]), "Invalid base hash")
    check(isinstance(plan["existing_skill_ids"], list), "Invalid existing bindings")
    for item in plan["existing_skill_ids"]:
        resource_id(item)
    check(isinstance(plan["skills"], list) and 1 <= len(plan["skills"]) <= 32,
          "Require 1–32 reviewed skills")
    names = set()
    for spec in plan["skills"]:
        check(set(spec) <= {"name", "id", "body_sha256", "markdown", "default"}
              and {"name", "body_sha256", "default"} <= set(spec), "Invalid skill spec")
        check(isinstance(spec["name"], str) and 1 <= len(spec["name"]) <= 100
              and spec["name"] not in names, "Duplicate or invalid skill name")
        names.add(spec["name"])
        check(SHA.fullmatch(spec["body_sha256"]) and type(spec["default"]) is bool,
              "Invalid reviewed skill metadata")
        if spec.get("id"):
            resource_id(spec["id"])
        else:
            # Explicitly reviewed Markdown asset, not arbitrary directory scanning.
            check(isinstance(spec.get("markdown"), str), "New skill needs reviewed Markdown")
    return plan


def invariant(assistant):
    # Every field other than instructions, bindings to reviewed skills, and revision
    # must be preserved. The actual service also checks edit rights and CAS.
    return {k: assistant.get(k) for k in (
        "id", "name", "description", "scope", "owner_id", "enabled", "access",
        "connections", "knowledge_base_ids", "web_search_enabled", "capabilities",
        "default_model_id", "default_reasoning_level")}


def apply_bundle(client, plan, *, prefix="/api/v1", apply=False, rollback=False):
    check(not (apply and rollback), "Choose apply or rollback")
    def req(method, route, expected=200, payload=None):
        return request(client, method, prefix + route, expected, payload)
    user = req("GET", "/auth/me")
    check(user.get("username") == plan["username"] and user.get("role") == "member",
          "Sign in as the exact intended member, not an administrator")
    owner = resource_id(user.get("id"))
    aid = resource_id(plan["assistant_id"])
    cid = resource_id(plan["connection_id"])
    assistant = req("GET", f"/assistants/{aid}")
    private(assistant, owner, "Assistant")
    conn = req("GET", f"/connections/{cid}")
    private(conn, owner, "Connection")
    check(conn.get("revision") == plan["connection_revision"]
          and conn.get("status") == "connected", "Connection revision or readiness differs")
    check({"describe", "query"} <= {t["name"] for t in conn.get("tools", [])},
          "Read-only tool catalog missing")
    bindings = assistant.get("connections", [])
    check(len(bindings) == 1 and bindings[0]["connection_id"] == cid
          and set(bindings[0]["allowed_tools"]) == {"describe", "query"}
          and bindings[0]["auto_approved_tools"] == [], "Assistant not manual read-only")
    original = assistant["instructions"]
    base = original.split(MARKER, 1)[0]
    check(digest(base) == plan["assistant_base_sha256"], "Assistant base instructions changed")
    # Check all existing or new assets before any write.
    known = req("GET", "/skills") if any(not x.get("id") for x in plan["skills"]) else []
    resolved = []
    pending = []
    for spec in plan["skills"]:
        if spec.get("id"):
            row = req("GET", f"/skills/{resource_id(spec['id'])}")
        else:
            matches = [r for r in known if r.get("scope") == "private"
                       and r.get("owner_id") == owner and r.get("name") == spec["name"]]
            check(len(matches) <= 1, "Ambiguous existing Skill name")
            row = matches[0] if matches else None
        if row is not None:
            body = skill_exact(row, spec, owner)
            resolved.append((spec, row, body))
        else:
            # Match the native Markdown import's constrained format and body hash.
            markdown = spec["markdown"].replace("\r\n", "\n").lstrip("\ufeff")
            check(markdown.startswith("---\n") and "\n---\n" in markdown[4:],
                  "New skill needs explicit simple front matter")
            header, body = markdown[4:].split("\n---\n", 1)
            check(header.splitlines()[0] == f"name: {spec['name']}"
                  and all(line.startswith(("name: ", "description: ")) for line in header.splitlines()),
                  "Only name and description metadata are accepted")
            body = body.strip()
            check(digest(body) == spec["body_sha256"], "Reviewed Markdown hash mismatch")
            resolved.append((spec, None, body))
            pending.append(spec["name"])
    defaults = [(spec["body_sha256"], body) for spec, _, body in resolved if spec["default"]]
    section = "\n\n".join(f"### 已审核只读规则 ({sha})\n\n{body}" for sha, body in defaults)
    desired = base
    if defaults:
        # The newer rule set takes priority over earlier query-discovery wording,
        # but never over tool permissions, user scope, or manual approval.
        desired += (MARKER + digest(section) + " -->\n"
                    "以下为最新版已审核只读业务规则；业务规则冲突时以本段为准，"
                    "不扩大工具、数据和审批权限。\n\n" + section)
    check(len(desired) <= 20000, "Assistant default rules exceed service limit")
    existing = list(plan["existing_skill_ids"])
    configured = list(assistant.get("skill_ids", []))
    already_ids = [row["id"] for _, row, _ in resolved if row is not None]
    wanted_known = list(dict.fromkeys(existing + already_ids))
    if rollback:
        if original == base and configured == existing:
            return {"status": "already_at_base", "assistant_id": aid,
                    "assistant_revision": assistant["revision"]}
        check(not pending and original == desired and configured == wanted_known
              and assistant["revision"] == plan["assistant_base_revision"] + 1,
              "Rollback target no longer matches the applied revision")
        req("PATCH", f"/assistants/{aid}", payload={
            "expected_revision": assistant["revision"], "instructions": base, "skill_ids": existing})
        restored = req("GET", f"/assistants/{aid}")
        private(restored, owner, "Assistant")
        check(restored["revision"] == assistant["revision"] + 1
              and restored["instructions"] == base and restored["skill_ids"] == existing
              and invariant(restored) == invariant(assistant), "Rollback readback differs")
        # Imported assets remain private and are never automatically deleted.
        return {"status": "rolled_back", "assistant_id": aid,
                "assistant_revision": restored["revision"], "skill_ids": existing,
                "instructions_sha256": digest(base), "readback_verified": True}
    if original == desired and not pending and configured == wanted_known:
        return {"status": "already_applied", "assistant_id": aid,
                "assistant_revision": assistant["revision"], "skill_ids": configured,
                "instructions_sha256": digest(desired), "connection_revision": conn["revision"]}
    check(assistant["revision"] == plan["assistant_base_revision"]
          and original == base and configured == existing, "Assistant revision or bindings changed")
    result = {"status": "preview", "assistant_id": aid,
              "assistant_revision": assistant["revision"], "connection_revision": conn["revision"],
              "verified_skill_ids": already_ids, "create_skill_names": pending,
              "instructions_sha256": digest(desired), "instructions_characters": len(desired),
              "preserved_existing_skills": existing}
    if not apply:
        return result
    # The Skill endpoint has no expected_revision and imports have no idempotency
    # key. Never update an existing conflicting Skill; never retry an uncertain POST.
    # Run only one migration for this owner at a time. Each POST is independently
    # read back; failure leaves newly created private, unbound assets intact.
    created = []
    ids = []
    for spec, row, _ in resolved:
        if row is None:
            row = req("POST", "/skills/import", 201,
                      {"markdown": spec["markdown"], "name": spec["name"], "scope": "private"})
            created.append(row["id"])
        sid = resource_id(row["id"])
        fresh = req("GET", f"/skills/{sid}")
        skill_exact(fresh, spec, owner)
        ids.append(sid)
    before = req("GET", f"/assistants/{aid}")
    check(before["revision"] == assistant["revision"]
          and invariant(before) == invariant(assistant)
          and before["instructions"] == original
          and before["skill_ids"] == configured, "Concurrent assistant edit")
    conn2 = req("GET", f"/connections/{cid}")
    private(conn2, owner, "Connection")
    check(conn2["revision"] == conn["revision"] and conn2["status"] == "connected",
          "Connection changed during migration")
    wanted = list(dict.fromkeys(existing + ids))
    updated = req("PATCH", f"/assistants/{aid}", payload={
        "expected_revision": assistant["revision"], "instructions": desired, "skill_ids": wanted})
    after = req("GET", f"/assistants/{aid}")
    private(after, owner, "Assistant")
    check(updated["revision"] == after["revision"] == assistant["revision"] + 1
          and after["instructions"] == desired and after["skill_ids"] == wanted
          and invariant(after) == invariant(assistant), "Independent assistant readback differs")
    return {**result, "status": "applied", "assistant_revision": after["revision"],
            "skill_ids": wanted, "created_skill_ids": created, "readback_verified": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--base-url", default="https://flintw.com/project/kaiwu")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--apply", action="store_true", help="Apply after review; default is read-only preview")
    action.add_argument("--rollback", action="store_true", help="Restore unchanged applied assistant to its prior rules")
    parser.add_argument("--receipt", type=Path, help="Write only a non-secret result receipt (new file)")
    args = parser.parse_args()
    try:
        plan = load_plan(args.manifest)
        parsed = urlsplit(args.base_url)
        check(parsed.scheme == "https" and bool(parsed.hostname) and not parsed.username
              and not parsed.password and not parsed.query and not parsed.fragment,
              "Use the intended HTTPS workbench URL")
        # Password is entered by the actual account owner in their terminal; it
        # is never a command-line argument, a file, or an automation input.
        check(sys.stdin.isatty(), "Interactive terminal required for owner sign-in")
        print(f"Sign in to {args.base_url} as {plan['username']}.")
        if args.receipt:
            check(not args.receipt.exists(), "Receipt already exists; inspect instead of overwriting")
        password = getpass.getpass("Member password (not stored): ")
        with httpx.Client(base_url=args.base_url.rstrip("/") + "/", timeout=15,
                          follow_redirects=False, trust_env=False) as client:
            try:
                request(client, "POST", "api/v1/auth/login",
                        payload={"username": plan["username"], "password": password})
            finally:
                del password
            try:
                # Relative URLs keep the configured deployment subpath.
                result = apply_bundle(client, plan, prefix="api/v1", apply=args.apply, rollback=args.rollback)
                output = json.dumps(result, ensure_ascii=False, indent=2)
                if args.receipt:
                    import os
                    fd = os.open(args.receipt, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, "w", encoding="utf-8") as stream:
                        stream.write(output + "\n")
                print(output)
            finally:
                # Revoke this newly created session only; do not touch browser sessions.
                try:
                    request(client, "POST", "api/v1/auth/logout")
                except MigrationError:
                    print("Warning: API session logout not confirmed", file=sys.stderr)
    except (MigrationError, ValueError, OSError, KeyError, TypeError) as exc:
        # Use controlled errors only. A malformed manifest must not dump values.
        print(str(exc) if isinstance(exc, MigrationError) else "Invalid manifest or local input",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
