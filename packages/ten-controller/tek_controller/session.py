"""Controller-side session state machine.

These six states are the Controller's view. They map onto the runtime lifecycle in
``docs/architecture.md`` section 6:

    Idle       <- created, ended
    Preparing  <- preparing, booting
    Connecting <- ready (viewer attaching)
    Running    <- connected
    Stopping   <- exporting, shutting down
    Failed     <- lost, failed

Pure Python: no Tk imports, so the transitions are unit-testable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum


class SessionState(StrEnum):
    IDLE = "Idle"
    PREPARING = "Preparing"
    CONNECTING = "Connecting"
    RUNNING = "Running"
    DISCONNECTED = "Disconnected"
    RECOVERING = "Recovering"
    STOPPING = "Stopping"
    STOPPED = "Stopped"
    FAILED = "Failed"
    EXPIRED = "Expired"


class InvalidTransition(RuntimeError):
    def __init__(self, source: SessionState, target: SessionState) -> None:
        super().__init__(f"{source.value} cannot transition to {target.value}")
        self.source = source
        self.target = target


ALLOWED_TRANSITIONS: dict[SessionState, frozenset[SessionState]] = {
    SessionState.IDLE: frozenset({SessionState.PREPARING, SessionState.FAILED}),
    SessionState.PREPARING: frozenset(
        {SessionState.CONNECTING, SessionState.IDLE, SessionState.FAILED}
    ),
    SessionState.CONNECTING: frozenset(
        {SessionState.RUNNING, SessionState.DISCONNECTED, SessionState.IDLE, SessionState.FAILED}
    ),
    SessionState.RUNNING: frozenset({
        SessionState.DISCONNECTED, SessionState.RECOVERING,
        SessionState.STOPPING, SessionState.FAILED, SessionState.EXPIRED,
    }),
    SessionState.DISCONNECTED: frozenset({
        SessionState.CONNECTING, SessionState.RECOVERING, SessionState.STOPPING,
        SessionState.IDLE, SessionState.FAILED, SessionState.EXPIRED,
    }),
    SessionState.RECOVERING: frozenset({
        SessionState.RUNNING, SessionState.DISCONNECTED,
        SessionState.STOPPING, SessionState.FAILED,
    }),
    SessionState.STOPPING: frozenset({
        SessionState.STOPPED, SessionState.IDLE, SessionState.FAILED,
    }),
    SessionState.STOPPED: frozenset({
        SessionState.CONNECTING, SessionState.DISCONNECTED,
        SessionState.IDLE, SessionState.FAILED,
    }),
    SessionState.FAILED: frozenset({SessionState.IDLE}),
    SessionState.EXPIRED: frozenset({SessionState.IDLE, SessionState.FAILED}),
}

STATE_ORDER: tuple[SessionState, ...] = (
    SessionState.IDLE,
    SessionState.PREPARING,
    SessionState.CONNECTING,
    SessionState.RUNNING,
    SessionState.DISCONNECTED,
    SessionState.RECOVERING,
    SessionState.STOPPING,
    SessionState.STOPPED,
    SessionState.FAILED,
    SessionState.EXPIRED,
)

STATE_HINTS: dict[SessionState, str] = {
    SessionState.IDLE: "No session. Nothing is running and nothing is reserved.",
    SessionState.PREPARING: "Preparing the session. No runtime link is established yet.",
    SessionState.CONNECTING: "Descriptor accepted. Attaching the viewer.",
    SessionState.RUNNING: "The runtime is ready and the guest display is available.",
    SessionState.DISCONNECTED: "The runtime is unreachable. This does not prove the VM stopped.",
    SessionState.RECOVERING: "Reconnecting to the existing runtime session.",
    SessionState.STOPPING: "Shutting down. The guest disk is being finalized.",
    SessionState.STOPPED: "The guest VM is stopped. The runtime may still allow disk export.",
    SessionState.FAILED: "The session stopped without completing.",
    SessionState.EXPIRED: "The session expired. Derived credentials are no longer valid.",
}


@dataclass(frozen=True, slots=True)
class SessionEvent:
    at: datetime
    state: SessionState
    message: str


@dataclass
class SessionModel:
    state: SessionState = SessionState.IDLE
    session_id: str | None = None
    failure_code: str | None = None
    failure_reason: str | None = None
    events: list[SessionEvent] = field(default_factory=list)

    def transition(self, target: SessionState, message: str) -> None:
        if target not in ALLOWED_TRANSITIONS[self.state]:
            raise InvalidTransition(self.state, target)

        if target is not SessionState.FAILED:
            self.failure_code = None
            self.failure_reason = None

        self.state = target
        self._record(message)

    def fail(self, code: str, reason: str) -> None:
        self.failure_code = code
        self.failure_reason = reason
        self.state = SessionState.FAILED
        self._record(f"{code}: {reason}")

    def bind_session(self, session_id: str) -> None:
        self.session_id = session_id

    def clear_session(self) -> None:
        self.session_id = None
        self.failure_code = None
        self.failure_reason = None

    def _record(self, message: str) -> None:
        self.events.append(
            SessionEvent(
                at=datetime.now(UTC),
                state=self.state,
                message=message,
            )
        )
