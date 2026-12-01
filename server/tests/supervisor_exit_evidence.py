"""P2-003q/P2-003r: Linux-only, ownership-scoped supervised-exit evidence helpers.

Test support only.  This module is not imported by ``app``, does not enable any
product mode, and does not change product stop semantics.  It makes the E12
question falsifiable without a synthetic boolean or a bare PID.

Identity
--------
A :class:`ProcessIdentity` binds a PID to the kernel's per-process start time
(``/proc/<pid>/stat`` field 22) and the current boot id
(``/proc/sys/kernel/random/boot_id``).  It also carries a random ownership
token that the fixture places in an exact argv element, plus the process group
and session ids observed at capture.  A PID without these fields is never
accepted as evidence.

Proof
-----
:func:`evaluate_stop_proof` reports ``proven=True`` only when every sampled
identity is ``EXITED`` or ``PID_REUSED`` on the same boot, and the boot id was
readable before and after.  ``ALIVE``, ``ZOMBIE``, ``UNVERIFIED``, ``UNKNOWN``,
a missing identity and a boot change are all "not proven".

Scope
-----
Every proof has ``covers_all_writers=False`` and names only the owned fixture
processes it observed.  It is not a deployment-wide quiescence proof.
:class:`IsolatedHostSupervisor` demonstrates a bounded process-group stop; it
is not a production supervisor and does not use cgroups, namespaces, systemd,
ptrace, eBPF or kernel audit.

Signal safety
-------------
Only two module functions call the kernel signal API:
:func:`_send_signal` (one captured PID) and :func:`_send_group_signal` (the
captured host process group).  :func:`terminate_owned` refuses to call
``_send_signal`` unless a fresh observation still shows the exact boot id,
start time and ownership token.  The supervisor sends to the group only while
the live host or a verified owned group member still exists, so a reaped or
reused PGID is never signalled.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

_PROC_ROOT = Path("/proc")
_PR_GET_CHILD_SUBREAPER = 37
_PR_SET_CHILD_SUBREAPER = 36
_TOKEN_RE = re.compile(r"^[0-9a-f]{32}$")
_BOOT_RE = re.compile(r"^[0-9a-fA-F-]{8,64}$")
_IDENTITY_FIELDS = frozenset({
    "pid", "start_ticks", "boot_id", "token", "pgid", "sid"})


class SupervisorEvidenceError(RuntimeError):
    """Base error for the isolated evidence helpers."""


class IdentityError(SupervisorEvidenceError):
    """A process identity could not be captured completely."""


class NotOwnedError(SupervisorEvidenceError):
    """The process is not verifiably the one this fixture started."""


class SupervisorError(SupervisorEvidenceError):
    """The isolated fixture host could not be started or stopped safely."""


# ---------------------------------------------------------------------------
# Kernel process identity
# ---------------------------------------------------------------------------

def _positive_int(value, label: str, *, allow_zero: bool = False) -> int:
    if type(value) is not int or value < 0 or (value == 0 and not allow_zero):
        raise ValueError(f"{label} must be a positive integer")
    return value


def _token(value) -> str:
    if type(value) is not str or not _TOKEN_RE.fullmatch(value):
        raise ValueError("ownership token must be 32 lowercase hex characters")
    return value


def _boot(value) -> str:
    if type(value) is not str or not _BOOT_RE.fullmatch(value):
        raise ValueError("boot id must be a non-empty hex/uuid string")
    return value


def read_boot_id(proc_root: Path = _PROC_ROOT) -> str | None:
    """Return the current boot id, or ``None`` when it is unreadable."""
    try:
        value = (Path(proc_root) / "sys/kernel/random/boot_id").read_text(
            encoding="utf-8", errors="strict").strip()
    except (OSError, UnicodeError):
        return None
    return value or None


@dataclass(frozen=True)
class StatSnapshot:
    """The subset of ``/proc/<pid>/stat`` used by this probe."""

    pid: int
    state: str
    ppid: int
    pgid: int
    sid: int
    start_ticks: int


def _parse_stat(pid: int, raw: str) -> StatSnapshot:
    # ``comm`` is parenthesised and may itself contain spaces or ')', so split
    # on the last ')' and index fields from field 3 (state).
    try:
        head, tail = raw.rsplit(")", 1)
    except ValueError as exc:
        raise IdentityError("malformed /proc/<pid>/stat: no comm terminator") from exc
    try:
        head_pid = int(head.split(" ", 1)[0])
    except (IndexError, ValueError) as exc:
        raise IdentityError("malformed /proc/<pid>/stat: pid field") from exc
    if head_pid != pid:
        raise IdentityError("malformed /proc/<pid>/stat: pid mismatch")
    fields = tail.split()
    if len(fields) < 20 or len(fields[0]) != 1:
        raise IdentityError("malformed /proc/<pid>/stat: short field list")
    try:
        return StatSnapshot(
            pid=pid,
            state=fields[0],
            ppid=int(fields[1]),
            pgid=int(fields[2]),
            sid=int(fields[3]),
            start_ticks=int(fields[19]),
        )
    except (IndexError, ValueError) as exc:
        raise IdentityError("malformed /proc/<pid>/stat fields") from exc


def read_stat(pid: int, proc_root: Path = _PROC_ROOT) -> StatSnapshot | None:
    """Read one stat snapshot without reaping or signalling anything."""
    _positive_int(pid, "pid")
    try:
        raw = (Path(proc_root) / str(pid) / "stat").read_text(
            encoding="utf-8", errors="strict")
    except (FileNotFoundError, ProcessLookupError):
        return None
    return _parse_stat(pid, raw)


def read_cmdline(pid: int, proc_root: Path = _PROC_ROOT) -> tuple[bytes, ...] | None:
    """Return exact argv elements, or ``None`` when the process is gone."""
    _positive_int(pid, "pid")
    try:
        raw = (Path(proc_root) / str(pid) / "cmdline").read_bytes()
    except (FileNotFoundError, ProcessLookupError):
        return None
    if not raw:
        return ()
    return tuple(part for part in raw.split(b"\0") if part)


@dataclass(frozen=True)
class ProcessIdentity:
    """A real OS process incarnation, not a bare PID.

    ``start_ticks`` is the kernel start time since boot; ``boot_id`` prevents
    mixing evidence across reboots; ``token`` is the fixture's ownership
    marker in argv; ``pgid``/``sid`` bind the captured group membership.
    """

    pid: int
    start_ticks: int
    boot_id: str
    token: str
    pgid: int
    sid: int

    def __post_init__(self):
        _positive_int(self.pid, "pid")
        _positive_int(self.start_ticks, "start ticks", allow_zero=True)
        _positive_int(self.pgid, "pgid")
        _positive_int(self.sid, "sid")
        _boot(self.boot_id)
        _token(self.token)

    def as_dict(self) -> dict:
        return {
            "pid": self.pid,
            "start_ticks": self.start_ticks,
            "boot_id": self.boot_id,
            "token": self.token,
            "pgid": self.pgid,
            "sid": self.sid,
        }

    @classmethod
    def from_dict(cls, payload) -> "ProcessIdentity":
        if type(payload) is not dict or set(payload) != _IDENTITY_FIELDS:
            raise ValueError(
                "process identity must contain exactly: "
                + ", ".join(sorted(_IDENTITY_FIELDS)))
        return cls(
            pid=payload["pid"],
            start_ticks=payload["start_ticks"],
            boot_id=payload["boot_id"],
            token=payload["token"],
            pgid=payload["pgid"],
            sid=payload["sid"],
        )


def capture_identity(pid: int, token: str,
                     proc_root: Path = _PROC_ROOT) -> ProcessIdentity:
    """Capture an identity only when the exact ownership token is in argv.

    Reading is race-prone by nature: a process that exits between the stat read
    and the cmdline read raises :class:`IdentityError` instead of guessing.
    """
    _positive_int(pid, "pid")
    _token(token)
    boot_id = read_boot_id(proc_root)
    if boot_id is None:
        raise IdentityError("boot identity is unreadable")
    stat = read_stat(pid, proc_root)
    if stat is None:
        raise IdentityError("process is not present")
    arguments = read_cmdline(pid, proc_root)
    if arguments is None:
        raise IdentityError("process command line is unreadable")
    if token.encode("ascii") not in arguments:
        raise NotOwnedError(
            "process does not carry the fixture ownership token in argv")
    return ProcessIdentity(
        pid=pid,
        start_ticks=stat.start_ticks,
        boot_id=boot_id,
        token=token,
        pgid=stat.pgid,
        sid=stat.sid,
    )


# ---------------------------------------------------------------------------
# Observation and proof
# ---------------------------------------------------------------------------

class ObservedState(str, Enum):
    ALIVE = "alive"
    EXITED = "exited"
    PID_REUSED = "pid_reused"
    ZOMBIE = "zombie"
    UNVERIFIED = "unverified"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Observation:
    identity: ProcessIdentity
    state: ObservedState
    observed_boot_id: str | None
    observed_at: float
    current_ppid: int | None = None
    current_pgid: int | None = None
    current_sid: int | None = None
    detail: str | None = None

    @property
    def stopped(self) -> bool:
        return self.state in (ObservedState.EXITED, ObservedState.PID_REUSED)

    @property
    def surviving(self) -> bool:
        return not self.stopped

    def as_dict(self) -> dict:
        return {
            "identity": self.identity.as_dict(),
            "state": self.state.value,
            "observed_boot_id": self.observed_boot_id,
            "observed_at": self.observed_at,
            "current_ppid": self.current_ppid,
            "current_pgid": self.current_pgid,
            "current_sid": self.current_sid,
            "detail": self.detail,
        }


def _observation(identity: ProcessIdentity, state: ObservedState,
                 boot: str | None, *, detail: str | None = None,
                 stat: StatSnapshot | None = None) -> Observation:
    return Observation(
        identity=identity,
        state=state,
        observed_boot_id=boot,
        observed_at=time.time(),
        current_ppid=stat.ppid if stat is not None else None,
        current_pgid=stat.pgid if stat is not None else None,
        current_sid=stat.sid if stat is not None else None,
        detail=detail,
    )


def observe(identity: ProcessIdentity,
            proc_root: Path = _PROC_ROOT) -> Observation:
    """Classify one captured incarnation without reaping or signalling it.

    ``EXITED`` requires a healthy procfs so that a missing ``/proc`` mount is
    reported as ``UNKNOWN`` rather than "everything died".  ``PID_REUSED``
    proves only that the captured incarnation is gone; it says nothing about
    the new owner of that PID and is never signalled.
    """
    if not isinstance(identity, ProcessIdentity):
        raise TypeError("an exact ProcessIdentity is required")
    try:
        boot = read_boot_id(proc_root)
    except OSError:
        boot = None
    if boot is None:
        return _observation(identity, ObservedState.UNKNOWN, None,
                            detail="boot-id-unreadable")
    if boot != identity.boot_id:
        return _observation(identity, ObservedState.UNKNOWN, boot,
                            detail="boot-id-changed")
    try:
        stat = read_stat(identity.pid, proc_root)
    except OSError as exc:
        return _observation(
            identity, ObservedState.UNKNOWN, boot,
            detail=f"stat-unreadable:{exc.errno}")
    if stat is None:
        try:
            self_stat = read_stat(os.getpid(), proc_root)
        except OSError:
            self_stat = None
        if self_stat is None:
            return _observation(identity, ObservedState.UNKNOWN, boot,
                                detail="procfs-unavailable")
        return _observation(identity, ObservedState.EXITED, boot)
    if stat.start_ticks != identity.start_ticks:
        return _observation(
            identity, ObservedState.PID_REUSED, boot,
            detail=f"start-ticks-changed:{stat.start_ticks}", stat=stat)
    if stat.state in ("Z", "X"):
        return _observation(
            identity, ObservedState.ZOMBIE, boot,
            detail=f"state:{stat.state}", stat=stat)
    try:
        arguments = read_cmdline(identity.pid, proc_root)
    except OSError as exc:
        return _observation(
            identity, ObservedState.UNKNOWN, boot,
            detail=f"cmdline-unreadable:{exc.errno}", stat=stat)
    if arguments is None:
        return _observation(identity, ObservedState.UNKNOWN, boot,
                            detail="cmdline-missing", stat=stat)
    if identity.token.encode("ascii") not in arguments:
        return _observation(identity, ObservedState.UNVERIFIED, boot,
                            detail="ownership-token-missing", stat=stat)
    return _observation(identity, ObservedState.ALIVE, boot, stat=stat)


@dataclass(frozen=True)
class StopProof:
    """Evidence about only the listed owned fixture processes."""

    proven: bool
    reasons: tuple[str, ...]
    identities: tuple[ProcessIdentity, ...]
    observations: tuple[Observation, ...]
    boot_id_before: str | None
    boot_id_after: str | None
    covers_all_writers: bool = False

    def __post_init__(self):
        if self.proven != (not self.reasons):
            raise ValueError("proven must exactly reflect the absence of reasons")
        if self.covers_all_writers is not False:
            raise ValueError("a sampled proof may not claim all writers")

    @property
    def scope(self) -> str:
        return "sampled-owned-fixture-processes"

    def as_dict(self) -> dict:
        return {
            "proven": self.proven,
            "reasons": list(self.reasons),
            "scope": self.scope,
            "covers_all_writers": self.covers_all_writers,
            "boot_id_before": self.boot_id_before,
            "boot_id_after": self.boot_id_after,
            "identities": [item.as_dict() for item in self.identities],
            "observations": [item.as_dict() for item in self.observations],
        }


def evaluate_stop_proof(identities,
                        proc_root: Path = _PROC_ROOT) -> StopProof:
    """Return a scoped proof; never accepts a PID or a boolean as evidence."""
    if isinstance(identities, ProcessIdentity):
        raise TypeError("identities must be an iterable of ProcessIdentity")
    materialized = tuple(identities)
    for item in materialized:
        if not isinstance(item, ProcessIdentity):
            raise TypeError(
                "a bare PID or synthetic value is not process identity evidence")
    reasons: list[str] = []
    try:
        boot_before = read_boot_id(proc_root)
    except OSError:
        boot_before = None
    if not materialized:
        reasons.append("IDENTITY_MISSING")
    if boot_before is None:
        reasons.append("BOOT_ID_UNREADABLE")
    boots = {item.boot_id for item in materialized}
    if len(boots) > 1:
        reasons.append("MIXED_BOOT_IDENTITY")
    elif boots and boot_before is not None and next(iter(boots)) != boot_before:
        reasons.append("BOOT_ID_CHANGED")
    observations = tuple(observe(item, proc_root) for item in materialized)
    for observed in observations:
        if observed.state is ObservedState.ALIVE:
            reasons.append(f"STILL_LIVE:{observed.identity.pid}")
        elif observed.state is ObservedState.ZOMBIE:
            reasons.append(f"UNREAPED_ZOMBIE:{observed.identity.pid}")
        elif observed.state is ObservedState.UNVERIFIED:
            reasons.append(f"IDENTITY_UNVERIFIED:{observed.identity.pid}")
        elif observed.state is ObservedState.UNKNOWN:
            reasons.append(
                f"OBSERVATION_UNKNOWN:{observed.identity.pid}:"
                f"{observed.detail or 'unknown'}")
    try:
        boot_after = read_boot_id(proc_root)
    except OSError:
        boot_after = None
    if boot_after is None:
        reasons.append("BOOT_ID_UNREADABLE")
    elif boot_after != boot_before:
        reasons.append("BOOT_ID_CHANGED")
    unique = tuple(dict.fromkeys(reasons))
    return StopProof(
        proven=not unique,
        reasons=unique,
        identities=materialized,
        observations=observations,
        boot_id_before=boot_before,
        boot_id_after=boot_after,
    )


def reap_if_child(pid: int, proc_root: Path = _PROC_ROOT) -> int | None:
    """Reap exactly ``pid`` if it is our child; never reap ``-1``."""
    _positive_int(pid, "pid")
    try:
        waited, status = os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        return None
    return status if waited == pid else None


def wait_for_stop(identities, *, timeout: float = 3.0, interval: float = 0.02,
                  on_zombie=None,
                  proc_root: Path = _PROC_ROOT) -> StopProof:
    """Poll a proof, optionally reaping known zombie children, until bounded."""
    materialized = tuple(identities)
    deadline = time.monotonic() + timeout
    while True:
        proof = evaluate_stop_proof(materialized, proc_root)
        if proof.proven:
            return proof
        if on_zombie is not None:
            for observed in proof.observations:
                if observed.state is ObservedState.ZOMBIE:
                    on_zombie(observed.identity.pid)
        if time.monotonic() >= deadline:
            return proof
        time.sleep(interval)


# ---------------------------------------------------------------------------
# Signal gateway and verified termination
# ---------------------------------------------------------------------------

def _send_signal(pid: int, sig: int) -> None:
    """The only single-process signal gateway; callers must verify identity."""
    os.kill(pid, sig)


def _send_group_signal(pgid: int, sig: int) -> None:
    """The only process-group signal gateway; callers must verify membership."""
    os.killpg(pgid, sig)


def terminate_owned(identity: ProcessIdentity, *, timeout: float = 2.0,
                    proc_root: Path = _PROC_ROOT) -> Observation:
    """Kill one captured incarnation after a fresh identity check.

    ``UNVERIFIED``/``UNKNOWN`` identities are refused rather than signalled.
    ``PID_REUSED`` and ``EXITED`` need no signal.  ``ZOMBIE`` is reaped only if
    it is our child.
    """
    if not isinstance(identity, ProcessIdentity):
        raise TypeError("an exact ProcessIdentity is required")
    observed = observe(identity, proc_root)
    if observed.state in (ObservedState.EXITED, ObservedState.PID_REUSED):
        return observed
    if observed.state is ObservedState.ZOMBIE:
        reap_if_child(identity.pid, proc_root)
    elif observed.state is ObservedState.ALIVE:
        confirmed = observe(identity, proc_root)
        if confirmed.state is not ObservedState.ALIVE:
            observed = confirmed
        else:
            try:
                _send_signal(identity.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except PermissionError as exc:
                raise NotOwnedError(
                    "permission denied for the captured process identity") from exc
    else:
        raise NotOwnedError(
            f"refusing to signal {observed.state.value}: "
            f"{observed.detail or 'identity unverified'}")
    proof = wait_for_stop(
        (identity,), timeout=timeout, on_zombie=reap_if_child,
        proc_root=proc_root)
    return proof.observations[0]


# ---------------------------------------------------------------------------
# Child-subreaper support for deterministic orphan reaping in the probe
# ---------------------------------------------------------------------------

@contextmanager
def child_subreaper():
    """Mark this test process as a child subreaper and restore it afterwards.

    Without this, a reparented fixture child may be reaped by PID 1.  With it,
    the probe reaps only PIDs it already holds as ``ProcessIdentity`` values
    (``waitpid(pid, WNOHANG)``), never ``waitpid(-1)``.
    """
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        libc.prctl.restype = ctypes.c_int
        value = ctypes.c_int(0)
        if libc.prctl(_PR_GET_CHILD_SUBREAPER, ctypes.byref(value),
                      0, 0, 0) != 0:
            yield False
            return
        previous = value.value
        if libc.prctl(_PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
            yield False
            return
    except (AttributeError, OSError):
        yield False
        return
    try:
        yield True
    finally:
        try:
            libc.prctl(_PR_SET_CHILD_SUBREAPER, previous, 0, 0, 0)
        except (AttributeError, OSError):
            pass


# ---------------------------------------------------------------------------
# Isolated fixture host supervisor
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SupervisorReceipt:
    host_identity: ProcessIdentity
    host_only: bool
    host_exit_status: int | None
    group_signals: tuple[str, ...]
    direct_signals: tuple[str, ...]
    pre_kill_observations: tuple[Observation, ...]
    proof: StopProof
    elapsed_ms: int

    def as_dict(self) -> dict:
        return {
            "host_identity": self.host_identity.as_dict(),
            "host_only": self.host_only,
            "host_exit_status": self.host_exit_status,
            "group_signals": list(self.group_signals),
            "direct_signals": list(self.direct_signals),
            "pre_kill_observations": [
                item.as_dict() for item in self.pre_kill_observations],
            "proof": self.proof.as_dict(),
            "elapsed_ms": self.elapsed_ms,
        }


def fixture_environment(root: Path) -> dict[str, str]:
    """Minimal fixture environment: no host credentials or module path."""
    root = Path(root)
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(root),
        "TMPDIR": str(root),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "NO_COLOR": "1",
    }


class IsolatedHostSupervisor:
    """One real fixture host in its own session/process group.

    The host starts only its own fixture children.  ``stop_group`` sends a
    bounded TERM then KILL to the host's captured process group; ``stop_host_only``
    kills only the host to demonstrate that host exit is not child-stop
    evidence.  Neither path looks at processes outside the captured identities.
    """

    SCENARIOS = frozenset({"simple", "full", "escaped", "zombie"})

    def __init__(self, root, *, host_script, child_script, scenario: str,
                 grace_seconds: float = 0.35, kill_seconds: float = 3.0,
                 ready_timeout: float = 15.0):
        if scenario not in self.SCENARIOS:
            raise ValueError(f"unknown fixture scenario: {scenario!r}")
        if not (0 <= grace_seconds <= 5):
            raise ValueError("grace_seconds must be between 0 and 5")
        if not (0.1 <= kill_seconds <= 30):
            raise ValueError("kill_seconds must be between 0.1 and 30")
        if not (0.1 <= ready_timeout <= 60):
            raise ValueError("ready_timeout must be between 0.1 and 60")
        self.root = Path(root)
        self.host_script = Path(host_script)
        self.child_script = Path(child_script)
        self.scenario = scenario
        self.grace_seconds = float(grace_seconds)
        self.kill_seconds = float(kill_seconds)
        self.ready_timeout = float(ready_timeout)
        self.token = ""
        self.popen = None
        self.host: ProcessIdentity | None = None
        self.children: tuple[ProcessIdentity, ...] = ()
        self.children_by_mode: dict[str, ProcessIdentity] = {}
        self.group_signals: list[str] = []
        self.direct_signals: list[str] = []
        self.started = False
        self._log = None

    # -- startup -----------------------------------------------------------

    def start(self) -> "IsolatedHostSupervisor":
        if self.started:
            raise SupervisorError("fixture host already started")
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.token = secrets.token_hex(16)
        self._log = (self.root / "host.log").open("ab", buffering=0)
        try:
            self.popen = subprocess.Popen(
                [sys.executable, "-I", str(self.host_script), str(self.root),
                 self.token, self.scenario, str(self.child_script)],
                cwd=str(self.root),
                env=fixture_environment(self.root),
                stdin=subprocess.DEVNULL,
                stdout=self._log,
                stderr=self._log,
                close_fds=True,
                start_new_session=True,
            )
        except BaseException:
            self._close_log()
            raise
        try:
            self._wait_ready()
            stored_host = ProcessIdentity.from_dict(self._read_json("host.json"))
            if stored_host.pid != self.popen.pid:
                raise SupervisorError(
                    "fixture host identity does not match the spawned process")
            captured_host = capture_identity(self.popen.pid, self.token)
            self._require_same_identity(stored_host, captured_host, "host")
            if not (captured_host.pgid == captured_host.sid == captured_host.pid):
                raise SupervisorError(
                    "fixture host is not its own session and process-group leader")
            self.host = captured_host
            # From here on the host is owned and must be stopped even if the
            # child inventory below fails verification.
            self.started = True
            children: list[ProcessIdentity] = []
            by_mode: dict[str, ProcessIdentity] = {}
            entries = self._read_json("children.json")
            if type(entries) is not list:
                raise SupervisorError("children.json is not a list")
            for entry in entries:
                if (type(entry) is not dict
                        or set(entry) != {"mode", "identity_file", "expect"}):
                    raise SupervisorError("children.json entry shape is invalid")
                mode = entry["mode"]
                if type(mode) is not str or mode in by_mode:
                    raise SupervisorError(
                        "children.json modes must be unique strings")
                identity = ProcessIdentity.from_dict(
                    self._read_json(entry["identity_file"]))
                self._verify_child(identity, entry["expect"], mode)
                children.append(identity)
                by_mode[mode] = identity
                # Publish incrementally so cleanup after a later failure still
                # knows every identity that was already verified.
                self.children = tuple(children)
            self.children_by_mode = by_mode
            return self
        except BaseException:
            # A partially started fixture must not outlive the failed start.
            self.cleanup()
            raise

    def _wait_ready(self) -> None:
        ready = self.root / "ready.json"
        deadline = time.monotonic() + self.ready_timeout
        while not ready.exists():
            if self.popen.poll() is not None:
                raise SupervisorError(
                    "fixture host exited before ready "
                    f"(status {self.popen.returncode}): {self._log_tail()}")
            if time.monotonic() >= deadline:
                raise SupervisorError(
                    "fixture host did not become ready: " + self._log_tail())
            time.sleep(0.01)

    def _read_json(self, name: str):
        try:
            return json.loads(
                (self.root / name).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SupervisorError(
                f"fixture control file {name} is unreadable") from exc

    def _log_tail(self, limit: int = 2000) -> str:
        try:
            text = (self.root / "host.log").read_text(
                encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return text[-limit:]

    @staticmethod
    def _require_same_identity(stored: ProcessIdentity,
                               captured: ProcessIdentity, label: str) -> None:
        changed = [
            field for field in _IDENTITY_FIELDS
            if getattr(stored, field) != getattr(captured, field)
        ]
        if changed:
            raise SupervisorError(
                f"{label} identity changed between file and /proc: "
                + ", ".join(sorted(changed)))

    def _verify_child(self, identity: ProcessIdentity, expect, mode: str) -> None:
        observed = observe(identity)
        if expect == "alive":
            if observed.state is not ObservedState.ALIVE:
                raise SupervisorError(
                    f"fixture child {mode} is not verifiably alive: "
                    f"{observed.state.value} {observed.detail or ''}")
            captured = capture_identity(identity.pid, self.token)
            self._require_same_identity(identity, captured, f"child {mode}")
            return
        if expect == "exited":
            if observed.state not in (
                    ObservedState.EXITED, ObservedState.PID_REUSED):
                raise SupervisorError(
                    f"fixture child {mode} did not exit as expected: "
                    f"{observed.state.value}")
            return
        if expect == "zombie":
            deadline = time.monotonic() + self.ready_timeout
            while observed.state is not ObservedState.ZOMBIE:
                if observed.state in (
                        ObservedState.EXITED, ObservedState.PID_REUSED):
                    raise SupervisorError(
                        f"fixture child {mode} was reaped before observation")
                if time.monotonic() >= deadline:
                    raise SupervisorError(
                        f"fixture child {mode} never became an observable zombie: "
                        f"{observed.state.value}")
                time.sleep(0.01)
                observed = observe(identity)
            return
        raise SupervisorError(f"unknown child expectation: {expect!r}")

    # -- stop paths --------------------------------------------------------

    def _wait_host(self, timeout: float) -> bool:
        if self.popen.poll() is not None:
            return True
        try:
            self.popen.wait(timeout=timeout)
            return True
        except subprocess.TimeoutExpired:
            return False

    def _group_has_owned_member(self) -> bool:
        if self.popen is not None and self.popen.poll() is None:
            try:
                if os.getpgid(self.host.pid) == self.host.pgid:
                    return True
            except ProcessLookupError:
                pass
        for identity in self.children:
            if identity.pgid != self.host.pgid:
                continue
            observed = observe(identity)
            if observed.state is ObservedState.ZOMBIE:
                reap_if_child(identity.pid)
                continue
            if observed.state is ObservedState.ALIVE:
                try:
                    if os.getpgid(identity.pid) == self.host.pgid:
                        return True
                except ProcessLookupError:
                    continue
        return False

    def _signal_group(self, sig: int) -> bool:
        if not self._group_has_owned_member():
            return False
        try:
            _send_group_signal(self.host.pgid, sig)
        except ProcessLookupError:
            return False
        except PermissionError as exc:
            raise SupervisorError(
                "permission denied for the fixture process group") from exc
        self.group_signals.append(signal.Signals(sig).name)
        return True

    def _receipt(self, *, host_only: bool, started_at: float,
                 pre_kill: tuple[Observation, ...],
                 direct_signals: tuple[str, ...],
                 timeout: float) -> SupervisorReceipt:
        proof = wait_for_stop(
            (self.host, *self.children), timeout=timeout,
            on_zombie=reap_if_child)
        return SupervisorReceipt(
            host_identity=self.host,
            host_only=host_only,
            host_exit_status=self.popen.returncode,
            group_signals=tuple(self.group_signals),
            direct_signals=direct_signals,
            pre_kill_observations=pre_kill,
            proof=proof,
            elapsed_ms=int((time.monotonic() - started_at) * 1000),
        )

    def stop_group(self) -> SupervisorReceipt:
        """Bounded supervisor stop: TERM group, grace, KILL group if needed."""
        if not self.started or self.host is None or self.popen is None:
            raise SupervisorError("fixture host is not started")
        started_at = time.monotonic()
        self._signal_group(signal.SIGTERM)
        self._wait_host(self.grace_seconds)
        pre_kill = tuple(observe(item) for item in self.children)
        self._signal_group(signal.SIGKILL)
        self._wait_host(self.kill_seconds)
        direct: list[str] = []
        if self.popen.poll() is None:
            observed = observe(self.host)
            if observed.state is ObservedState.ALIVE:
                _send_signal(self.host.pid, signal.SIGKILL)
                direct.append("SIGKILL")
            self._wait_host(self.kill_seconds)
        return self._receipt(
            host_only=False, started_at=started_at, pre_kill=pre_kill,
            direct_signals=tuple(direct), timeout=self.kill_seconds)

    def stop_host_only(self) -> SupervisorReceipt:
        """Kill only the host PID; children are deliberately left untouched."""
        if not self.started or self.host is None or self.popen is None:
            raise SupervisorError("fixture host is not started")
        observed = observe(self.host)
        if observed.state is not ObservedState.ALIVE:
            raise SupervisorError(
                "fixture host is not verifiably alive before host-only kill")
        started_at = time.monotonic()
        try:
            _send_signal(self.host.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self._wait_host(self.kill_seconds)
        return self._receipt(
            host_only=True, started_at=started_at, pre_kill=(),
            direct_signals=("SIGKILL",), timeout=self.grace_seconds)

    # -- bounded cleanup ---------------------------------------------------

    def cleanup(self) -> list[str]:
        """Stop only this fixture's owned processes; never raise."""
        failures: list[str] = []
        popen = self.popen
        if self.host is None:
            if popen is not None and popen.poll() is None:
                # The host was started with start_new_session=True, so while it
                # is alive its pid is its process group.  Kill that group to
                # cover children started just before identity verification.
                try:
                    if os.getpgid(popen.pid) == popen.pid:
                        _send_group_signal(popen.pid, signal.SIGKILL)
                        self.group_signals.append("SIGKILL")
                except (OSError, ProcessLookupError):
                    pass
                try:
                    popen.kill()
                    popen.wait(timeout=2)
                except (OSError, subprocess.TimeoutExpired):
                    failures.append("unstarted-host-still-running")
            self._close_log()
            return failures
        if popen is not None and popen.poll() is None:
            try:
                self.stop_group()
            except Exception as exc:  # cleanup must continue to identity kills
                failures.append(f"stop-group:{type(exc).__name__}:{exc}")
        for identity in (self.host, *self.children):
            observed = observe(identity)
            if observed.state is ObservedState.ALIVE:
                try:
                    terminate_owned(identity, timeout=1.5)
                except Exception as exc:
                    failures.append(
                        f"terminate:{identity.pid}:{type(exc).__name__}:{exc}")
            elif observed.state is ObservedState.ZOMBIE:
                reap_if_child(identity.pid)
        proof = wait_for_stop(
            (self.host, *self.children), timeout=1.5,
            on_zombie=reap_if_child)
        if not proof.proven:
            failures.append("survivors:" + ",".join(proof.reasons))
        self._close_log()
        return failures

    def _close_log(self) -> None:
        if self._log is not None and not self._log.closed:
            self._log.close()

    def __enter__(self) -> "IsolatedHostSupervisor":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.cleanup()
