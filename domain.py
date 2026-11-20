"""The harness vocabulary: every closed set of names, and the allocation state machine.

Pure data. No I/O, clocks, signals, subprocesses, or provider SDKs (enforced by
test_architecture.py). Members are ``StrEnum`` so they serialize to the same JSON
strings the journal and results have always used; comparing a member with a saved
string still works. Write the member, never the bare string: the architecture test
rejects phase and cleanup-outcome string literals outside this module.
"""

from enum import StrEnum


class Provider(StrEnum):
    TESSER = "tesser"
    MODAL = "modal"
    E2B = "e2b"
    NAMESPACE = "namespace"


class Workload(StrEnum):
    ONE = "one"
    TEN = "ten"
    TOKEN = "token"
    CORES = "cores"
    DISK = "disk"
    NET = "net"
    INSTALL = "install"


class Scenario(StrEnum):
    STANDARD = "standard"
    RESUME = "resume"
    BURST = "burst"


class Phase(StrEnum):
    """Durable allocation phase. Only ``allocation.Allocation`` may change it."""

    CREATE_PENDING = "create_pending"
    ALLOCATED = "allocated"
    CLEANUP_CONFIRMED = "cleanup_confirmed"
    RESULT_COMMITTED = "result_committed"


# The only legal phase edges. ALLOCATED -> ALLOCATED re-records the same box ID
# (recovery rediscovers it); Allocation.allocated rejects a changed ID.
TRANSITIONS: dict[Phase, frozenset[Phase]] = {
    Phase.CREATE_PENDING: frozenset({Phase.ALLOCATED, Phase.CLEANUP_CONFIRMED}),
    Phase.ALLOCATED: frozenset({Phase.ALLOCATED, Phase.CLEANUP_CONFIRMED}),
    Phase.CLEANUP_CONFIRMED: frozenset({Phase.RESULT_COMMITTED}),
    Phase.RESULT_COMMITTED: frozenset(),
}

# Cleanup is proven for these phases; nothing may launch past any other phase.
CLEANUP_PROVEN = frozenset({Phase.CLEANUP_CONFIRMED, Phase.RESULT_COMMITTED})


class Cleanup(StrEnum):
    """What a box's cleanup established, as saved in a result row's ``cleanup``."""

    REMOVED = "removed"
    FAILED = "failed"
    CREATION_UNCONFIRMED = "creation_unconfirmed"
    EXISTING_BOX_KEPT = "existing_box_kept"
    NOT_RUN = "not_run"


# A saved row with one of these outcomes blocks every later launch until resolved.
CLEANUP_WARNINGS = frozenset({Cleanup.FAILED, Cleanup.CREATION_UNCONFIRMED})


class Outcome(StrEnum):
    """The terminal fact an operator attests to in a cleanup receipt."""

    REMOVED = "removed"
    ABSENT = "absent"
    TERMINAL = "terminal"


# Schema-1 receipts predate TERMINAL.
LEGACY_OUTCOMES = frozenset({Outcome.REMOVED, Outcome.ABSENT})

# How each provider sleeps and wakes; None means resume is unsupported.
RESUME_SUPPORT: dict[Provider, str | None] = {
    Provider.TESSER: "sleep_wake",
    Provider.MODAL: "experimental_pause_resume",
    Provider.E2B: "pause_connect",
    Provider.NAMESPACE: None,
}

PROVIDERS = tuple(member.value for member in Provider)
WORKLOADS = tuple(member.value for member in Workload)
SCENARIOS = tuple(member.value for member in Scenario)
