"""P2-003ae: same-host delayed exit proof and exact durable claim release.

When a native runtime close cannot prove exit, the manager already keeps the
exact runtime/process pair.  This slice also keeps the exact ``WriterClaim``
bound to that same runtime, so a later attempt can release only that claim
after the same runtime's own ``require_process_reaped`` proof passes.  A failed
or ambiguous release must retain the fence and refuse runtime creation.

All tests use the real SQLite ``Database`` (WAL, ``BEGIN IMMEDIATE``) and
injected runtimes.  Process identity is an in-process sentinel object; no PID,
clock, live registry, host restart or flag change is ever treated as proof.
No Harness child, job, PTY, shell, model or network call is made.
"""
from __future__ import annotations

import asyncio
import dataclasses

import pytest

from app import native_jobs_admission as admission
from app import native_jobs_writer_lifecycle as lifecycle
from app.native_jobs_deployment_mode import MODE_DURABLE
from app.native_jobs_writer_lifecycle import (
    ERROR_CONFLICT,
    ERROR_UNRESOLVED,
    acquire_durable_claim,
)
from app.runtime import RunManager, SessionActor
from app.security import AppError
from test_native_jobs_writer_lifecycle import (
    CONVERSATION,
    FakeRuntime,
    bootstrap,
    open_database,
    raw_admission,
    service_for,
    stop_actor,
)


def manager_for(db, mode, factory, runtime_type="harness"):
    return RunManager(
        service_for(db, mode, runtime_type), runtime_factory=factory)


def fresh_actor(manager, conversation_id=CONVERSATION):
    return manager.actor_for(conversation_id)


async def close_unproven(actor):
    with pytest.raises(AppError) as error:
        await actor._close_runtime(require_reaped=False)
    assert error.value.code == "EXECUTION_RUNTIME_UNCLEAN"


def test_delayed_proof_after_actor_retirement_releases_exact_claim(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        calls = []

        def factory(*_args):
            calls.append("factory")
            return FakeRuntime(calls, prove=False)

        manager = manager_for(db, MODE_DURABLE, factory)

        async def scenario():
            actor = SessionActor(manager, CONVERSATION)
            try:
                await actor.ensure_runtime()
                runtime = actor.runtime
                claim = actor.durable_claim
                assert claim is not None and claim.generation == 1
                await close_unproven(actor)

                fence = manager.native_runtime_fences[CONVERSATION]
                assert fence.runtime is runtime
                assert fence.process is runtime.owned_process
                assert fence.claim is claim
                assert raw_admission(db)["state"] == "active"
            finally:
                # Retirement must not drop the exact claim from the manager.
                await stop_actor(actor)

            assert CONVERSATION not in manager.actors
            fence = manager.native_runtime_fences[CONVERSATION]
            assert fence.claim is claim

            # The same exact runtime now proves its own process exited.
            runtime.prove = True
            successor = fresh_actor(manager)
            try:
                await successor.ensure_runtime()
                assert manager.native_runtime_fences.get(CONVERSATION) is None
                row = raw_admission(db)
                assert (row["state"], row["generation"]) == ("active", 2)
                assert calls.count("factory") == 2
                assert calls.count("connect") == 2
                assert successor.durable_claim is not None
                assert successor.durable_claim.generation == 2
                assert successor.durable_runtime is successor.runtime

                successor.runtime.prove = True
                await successor._close_runtime(require_reaped=False)
                row = raw_admission(db)
                assert (row["state"], row["generation"]) == ("released", 2)
            finally:
                await stop_actor(successor)

        asyncio.run(scenario())
    finally:
        db.close()


def test_same_actor_retry_reconciles_only_the_proven_released_claim(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        calls = []

        def factory(*_args):
            calls.append("factory")
            return FakeRuntime(calls, prove=False)

        manager = manager_for(db, MODE_DURABLE, factory)

        async def scenario():
            actor = SessionActor(manager, CONVERSATION)
            try:
                await actor.ensure_runtime()
                runtime = actor.runtime
                original = actor.durable_claim
                await close_unproven(actor)
                assert manager.native_runtime_fences[CONVERSATION].claim is original
                assert actor.durable_claim is original

                runtime.prove = True
                await actor.ensure_runtime()
                assert manager.native_runtime_fences.get(CONVERSATION) is None
                assert actor.durable_claim is not None
                assert actor.durable_claim is not original
                assert actor.durable_claim.generation == 2
                assert actor.durable_runtime is actor.runtime
                assert raw_admission(db)["generation"] == 2
                assert calls.count("factory") == 2
            finally:
                await stop_actor(actor)

        asyncio.run(scenario())
    finally:
        db.close()


def test_release_failure_retains_fence_then_exact_retry_succeeds(
        tmp_path, monkeypatch):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        calls = []

        def factory(*_args):
            calls.append("factory")
            return FakeRuntime(calls, prove=False)

        manager = manager_for(db, MODE_DURABLE, factory)
        real_release = lifecycle.release_durable_claim
        state = {"fail": True}

        def flaky_release(*args, **kwargs):
            if state["fail"]:
                raise AppError(503, "RELEASE_FAILED", "synthetic release failure")
            return real_release(*args, **kwargs)

        monkeypatch.setattr(lifecycle, "release_durable_claim", flaky_release)

        async def scenario():
            actor = SessionActor(manager, CONVERSATION)
            try:
                await actor.ensure_runtime()
                runtime = actor.runtime
                claim = actor.durable_claim
                await close_unproven(actor)
                runtime.prove = True

                # The proof passes, but the exact release fails: the fence and
                # the active admission stay and creation is refused.
                with pytest.raises(AppError) as blocked:
                    await actor.ensure_runtime()
                assert blocked.value.code == ERROR_UNRESOLVED
                assert manager.native_runtime_fences[CONVERSATION].claim is claim
                assert raw_admission(db)["state"] == "active"
                assert calls.count("factory") == 1

                # The same proof still holds; the exact retry succeeds.
                state["fail"] = False
                await actor.ensure_runtime()
                assert manager.native_runtime_fences.get(CONVERSATION) is None
                assert raw_admission(db)["generation"] == 2
                assert raw_admission(db)["state"] == "active"
                assert calls.count("factory") == 2
            finally:
                await stop_actor(actor)

        asyncio.run(scenario())
    finally:
        db.close()


def test_ambiguous_release_outcome_retains_fence_and_refuses_creation(
        tmp_path, monkeypatch):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        calls = []

        def factory(*_args):
            calls.append("factory")
            return FakeRuntime(calls, prove=False)

        manager = manager_for(db, MODE_DURABLE, factory)
        monkeypatch.setattr(
            lifecycle, "release_durable_claim",
            lambda *_args, **_kwargs: admission.ReleaseResult(
                CONVERSATION, "absent", 0))

        async def scenario():
            actor = SessionActor(manager, CONVERSATION)
            try:
                await actor.ensure_runtime()
                runtime = actor.runtime
                claim = actor.durable_claim
                await close_unproven(actor)
                runtime.prove = True

                with pytest.raises(AppError) as blocked:
                    await actor.ensure_runtime()
                assert blocked.value.code == ERROR_UNRESOLVED
                assert manager.native_runtime_fences[CONVERSATION].claim is claim
                assert actor.durable_claim is claim
                assert raw_admission(db)["state"] == "active"
                assert calls.count("factory") == 1
            finally:
                await stop_actor(actor)

        asyncio.run(scenario())
    finally:
        db.close()


def test_committed_release_with_lost_reply_is_retried_exactly(
        tmp_path, monkeypatch):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        calls = []

        def factory(*_args):
            calls.append("factory")
            return FakeRuntime(calls, prove=False)

        manager = manager_for(db, MODE_DURABLE, factory)
        real_release = lifecycle.release_durable_claim
        state = {"first": True}

        def commit_then_fail(*args, **kwargs):
            result = real_release(*args, **kwargs)
            if state["first"]:
                state["first"] = False
                raise AppError(503, "RELEASE_REPLY_LOST", "reply lost")
            return result

        monkeypatch.setattr(
            lifecycle, "release_durable_claim", commit_then_fail)

        async def scenario():
            actor = SessionActor(manager, CONVERSATION)
            try:
                await actor.ensure_runtime()
                runtime = actor.runtime
                claim = actor.durable_claim
                await close_unproven(actor)
                runtime.prove = True

                # The exact release committed but the caller saw a failure.
                # The fence is retained even though the row is now released.
                with pytest.raises(AppError) as blocked:
                    await actor.ensure_runtime()
                assert blocked.value.code == ERROR_UNRESOLVED
                assert manager.native_runtime_fences[CONVERSATION].claim is claim
                assert raw_admission(db)["state"] == "released"
                assert raw_admission(db)["generation"] == 1
                assert actor.durable_claim is claim
                assert calls.count("factory") == 1

                # The exact retry observes the same released claim, forgets the
                # fence and claims the next generation.
                await actor.ensure_runtime()
                assert manager.native_runtime_fences.get(CONVERSATION) is None
                assert (raw_admission(db)["state"],
                        raw_admission(db)["generation"]) == ("active", 2)
                assert calls.count("factory") == 2
            finally:
                await stop_actor(actor)

        asyncio.run(scenario())
    finally:
        db.close()


@pytest.mark.parametrize("outcome", ["stale", "foreign-token", "foreign-host"])
def test_stale_foreign_and_mismatched_claim_identity_is_refused(
        tmp_path, outcome):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        calls = []

        def factory(*_args):
            calls.append("factory")
            return FakeRuntime(calls, prove=False)

        manager = manager_for(db, MODE_DURABLE, factory)

        async def scenario():
            actor = SessionActor(manager, CONVERSATION)
            try:
                await actor.ensure_runtime()
                runtime = actor.runtime
                claim = actor.durable_claim
                await close_unproven(actor)

                fence = manager.native_runtime_fences[CONVERSATION]
                if outcome == "stale":
                    fence.claim = dataclasses.replace(
                        claim, generation=claim.generation + 1)
                elif outcome == "foreign-token":
                    fence.claim = dataclasses.replace(
                        claim, owner_token="forged-owner-token")
                else:
                    fence.claim = dataclasses.replace(
                        claim, host_instance="foreign-host")
                runtime.prove = True

                with pytest.raises(AppError) as blocked:
                    await actor.ensure_runtime()
                assert blocked.value.code == ERROR_UNRESOLVED
                assert manager.native_runtime_fences[CONVERSATION] is fence
                assert raw_admission(db)["state"] == "active"
                assert raw_admission(db)["generation"] == 1
                assert calls.count("factory") == 1
                # An inexact claim is never reconciled into the actor.
                assert actor.durable_claim is claim
            finally:
                await stop_actor(actor)

        asyncio.run(scenario())
    finally:
        db.close()


@pytest.mark.parametrize("kind", ["false", "async", "changed-identity"])
def test_false_async_or_changed_proof_never_releases(tmp_path, monkeypatch, kind):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        calls = []
        release_calls = []

        def factory(*_args):
            calls.append("factory")
            return FakeRuntime(calls, prove=False)

        manager = manager_for(db, MODE_DURABLE, factory)
        real_release = lifecycle.release_durable_claim

        def spy_release(*args, **kwargs):
            release_calls.append(args)
            return real_release(*args, **kwargs)

        monkeypatch.setattr(lifecycle, "release_durable_claim", spy_release)

        async def scenario():
            actor = SessionActor(manager, CONVERSATION)
            try:
                await actor.ensure_runtime()
                runtime = actor.runtime
                claim = actor.durable_claim
                await close_unproven(actor)

                if kind == "false":
                    runtime.prove = True
                    runtime.prove_result = False
                elif kind == "async":
                    runtime.prove = True

                    def async_proof():
                        return asyncio.sleep(0)

                    runtime.require_process_reaped = async_proof
                else:
                    runtime.prove = True
                    runtime.owned_process = object()

                with pytest.raises(AppError) as blocked:
                    await actor.ensure_runtime()
                assert blocked.value.code == "EXECUTION_RUNTIME_UNCLEAN"
                assert manager.native_runtime_fences[CONVERSATION].claim is claim
                assert raw_admission(db)["state"] == "active"
                assert release_calls == []
                assert calls.count("factory") == 1
            finally:
                await stop_actor(actor)

        asyncio.run(scenario())
    finally:
        db.close()


def test_unknown_process_fence_never_releases_an_adopted_claim(tmp_path, monkeypatch):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        calls = []
        release_calls = []
        real_release = lifecycle.release_durable_claim

        service = service_for(db, MODE_DURABLE)

        def spy_release(*args, **kwargs):
            release_calls.append(args)
            return real_release(*args, **kwargs)

        monkeypatch.setattr(lifecycle, "release_durable_claim", spy_release)

        manager = manager_for(db, MODE_DURABLE, lambda *_: FakeRuntime(calls))
        claim = acquire_durable_claim(service, CONVERSATION, fence=2)
        runtime = FakeRuntime(calls, owns_process=False)
        manager.fence_native_runtime(CONVERSATION, runtime, claim)

        async def scenario():
            actor = SessionActor(manager, CONVERSATION)
            try:
                with pytest.raises(AppError) as blocked:
                    await actor.ensure_runtime()
                assert blocked.value.code == "EXECUTION_RUNTIME_UNCLEAN"
            finally:
                await stop_actor(actor)

        asyncio.run(scenario())
        assert release_calls == []
        assert raw_admission(db)["state"] == "active"
        assert calls.count("factory") == 0
    finally:
        db.close()


def test_cross_host_restart_has_no_fence_and_active_row_blocks_creation(tmp_path):
    path = tmp_path / "app.sqlite3"
    left_db = open_database(path)
    right_db = open_database(path)
    try:
        bootstrap(left_db, MODE_DURABLE)
        left_calls, right_calls = [], []

        def left_factory(*_args):
            left_calls.append("factory")
            return FakeRuntime(left_calls, prove=False)

        def right_factory(*_args):
            right_calls.append("factory")
            return FakeRuntime(right_calls)

        left_manager = manager_for(left_db, MODE_DURABLE, left_factory)

        async def scenario():
            left = SessionActor(left_manager, CONVERSATION)
            try:
                await left.ensure_runtime()
                left_runtime = left.runtime
                await close_unproven(left)
                assert left_manager.native_runtime_fences[CONVERSATION].claim is \
                    left.durable_claim
                assert raw_admission(left_db)["state"] == "active"
            finally:
                await stop_actor(left)

            # A "restarted host" has no in-memory fence, claim or process
            # identity.  The active row alone must keep creation refused.
            right_manager = manager_for(right_db, MODE_DURABLE, right_factory)
            right = SessionActor(right_manager, CONVERSATION)
            try:
                with pytest.raises(AppError) as blocked:
                    await right.ensure_runtime()
                assert blocked.value.code == ERROR_CONFLICT
                assert right_calls == []
                assert right_manager.native_runtime_fences == {}
                assert raw_admission(right_db)["state"] == "active"
            finally:
                await stop_actor(right)

            # The original host still retains the exact proof relationship;
            # none of this is an automatic cross-host recovery.
            left_runtime.prove = True
            assert left_manager.require_native_runtime_clear(CONVERSATION) is not None

        asyncio.run(scenario())
    finally:
        left_db.close()
        right_db.close()


def test_concurrent_attempts_do_not_duplicate_generation_or_factory(tmp_path):
    path = tmp_path / "app.sqlite3"
    left_db = open_database(path)
    right_db = open_database(path)
    try:
        bootstrap(left_db, MODE_DURABLE)
        left_calls, right_calls = [], []

        def left_factory(*_args):
            left_calls.append("factory")
            return FakeRuntime(left_calls, prove=False)

        def right_factory(*_args):
            right_calls.append("factory")
            return FakeRuntime(right_calls)

        left_manager = manager_for(left_db, MODE_DURABLE, left_factory)
        right_manager = manager_for(right_db, MODE_DURABLE, right_factory)

        async def scenario():
            left = SessionActor(left_manager, CONVERSATION)
            try:
                await left.ensure_runtime()
                runtime = left.runtime
                await close_unproven(left)
                assert left_manager.native_runtime_fences[CONVERSATION].claim is \
                    left.durable_claim

                right = SessionActor(right_manager, CONVERSATION)
                try:
                    runtime.prove = True
                    results = await asyncio.gather(
                        left.ensure_runtime(),
                        right.ensure_runtime(),
                        return_exceptions=True,
                    )
                    errors = [value for value in results
                              if isinstance(value, Exception)]
                    assert len(errors) == 1, results
                    assert errors[0].code == ERROR_CONFLICT

                    # Exactly one retry acquired the next generation and built
                    # a runtime; the other was refused before its factory.
                    row = raw_admission(right_db)
                    assert (row["state"], row["generation"]) == ("active", 2)
                    assert left_calls.count("factory") + right_calls.count(
                        "factory") == 2
                    winners = [actor for actor in (left, right)
                               if actor.durable_claim is not None]
                    assert len(winners) == 1
                    winner = winners[0]
                    assert winner.durable_claim.generation == 2
                    assert winner.durable_runtime is winner.runtime

                    winner.runtime.prove = True
                    await winner._close_runtime(require_reaped=False)
                    assert raw_admission(right_db)["state"] == "released"
                    assert raw_admission(right_db)["generation"] == 2
                finally:
                    await stop_actor(right)
            finally:
                await stop_actor(left)

        asyncio.run(scenario())
    finally:
        left_db.close()
        right_db.close()


def test_normal_close_regression_and_sdk_switch_never_rebinds_claim(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        calls = []

        def factory(*_args):
            calls.append("factory")
            return FakeRuntime(calls, prove=False)

        async def scenario():
            manager = manager_for(db, MODE_DURABLE, factory)
            actor = SessionActor(manager, CONVERSATION)
            try:
                # Normal proven close: no fence, exact release, next generation.
                await actor.ensure_runtime()
                actor.runtime.prove = True
                await actor._close_runtime(require_reaped=False)
                assert manager.native_runtime_fences == {}
                assert (raw_admission(db)["state"],
                        raw_admission(db)["generation"]) == ("released", 1)

                await actor.ensure_runtime()
                assert raw_admission(db)["generation"] == 2
                assert raw_admission(db)["state"] == "active"

                # Unproven close, then the exact process proof arrives while the
                # operator switches the conversation to the SDK executor.
                runtime = actor.runtime
                claim = actor.durable_claim
                runtime.prove = False
                await close_unproven(actor)
                assert manager.native_runtime_fences[CONVERSATION].claim is claim

                runtime.prove = True
                actor.service.runtime_config = lambda _: {
                    "runtime_type": "claude",
                    "fingerprint": "sdk-after-durable",
                    "mcp_inventory": [],
                }
                await actor.ensure_runtime()

                # The prior claim was released exactly once and never rebound
                # to the SDK runtime.
                assert manager.native_runtime_fences.get(CONVERSATION) is None
                assert (raw_admission(db)["state"],
                        raw_admission(db)["generation"]) == ("released", 2)
                assert actor.durable_claim is None
                assert actor.durable_runtime is None
                assert actor.runtime is not runtime

                sdk_runtime = actor.runtime
                sdk_runtime.prove = True
                await actor._close_runtime(require_reaped=False)
                # The SDK close has no claim to release and cannot advance the
                # released generation.
                assert (raw_admission(db)["state"],
                        raw_admission(db)["generation"]) == ("released", 2)
            finally:
                await stop_actor(actor)

        asyncio.run(scenario())
    finally:
        db.close()


def test_controller_foreign_conversation_claim_cannot_be_released(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        calls = []
        manager = manager_for(db, MODE_DURABLE, lambda *_: FakeRuntime(calls))

        async def scenario():
            actor = SessionActor(manager, CONVERSATION)
            other = SessionActor(manager, "other-conversation")
            try:
                await actor.ensure_runtime()
                await other.ensure_runtime()
                runtime = actor.runtime
                runtime.prove = False
                await close_unproven(actor)
                fence = manager.native_runtime_fences[CONVERSATION]
                # A valid but unrelated claim must not be released by this proof.
                fence.claim = other.durable_claim
                runtime.prove = True
                with pytest.raises(AppError):
                    await actor.ensure_runtime()
                assert raw_admission(db, "other-conversation")["state"] == "active"
                assert manager.native_runtime_fences[CONVERSATION] is fence
            finally:
                await stop_actor(actor)
                await stop_actor(other)

        asyncio.run(scenario())
    finally:
        db.close()
