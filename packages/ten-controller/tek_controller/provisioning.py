"""Controller-side guest provisioning flow (await_guest runtimes).

Separated from Tk so the whole flow is unit-testable: send one signed request,
then poll the runtime until the guest is actually booting. A 202 response only
means "accepted", never "the guest OS is ready".
"""
from __future__ import annotations

import time

from .connect import ConnectError, fetch_status, provision_guest
from .crypto import make_cookie_value

TERMINAL_GUEST_STATES = {"booting", "ready"}
FAILED_STATES = {"failed", "stopped", "expired"}
COOKIE_TTL_S = 900
_GIB = 1024 ** 3


def max_guest_disk_gb(environment) -> float | None:
    """Largest guest disk this host can grant.

    Mirrors ``tek_runtime.plan.make_plan`` exactly: 80 % of the free scratch
    space, rounded to 0.1 GB. Returns None when the host did not report its
    disk size, so the dialog simply omits the hint and leaves validation to
    the runtime.
    """
    if environment is None:
        return None
    free = environment.resources.get("disk_free_bytes")
    if not isinstance(free, int) or isinstance(free, bool) or free <= 0:
        return None
    return round(free / _GIB * 0.80, 1)


class Provisioner:
    def __init__(
        self,
        secret: bytes,
        host: str,
        session_cookie: str | None = None,
        *,
        session_id: str = "",
        scheme: str = "https",
        provision=provision_guest,
        status=fetch_status,
        sleep=time.sleep,
        monotonic=time.monotonic,
    ) -> None:
        self.secret = secret
        self.host = host
        self.session_cookie = session_cookie
        self.session_id = session_id
        self.scheme = scheme
        self._provision = provision
        self._status = status
        self._sleep = sleep
        self._monotonic = monotonic

    def _cookie(self) -> str:
        """Mint a fresh cookie per request.

        A large ISO download can outlast the 15-minute cookie; reusing one
        static cookie would turn a slow boot into a spurious AUTH_FAILED.
        """
        if self.session_id:
            return make_cookie_value(
                self.secret, self.session_id, int(time.time()) + COOKIE_TTL_S,
            )
        if self.session_cookie:
            return self.session_cookie
        raise ConnectError("NOT_READY", "No session cookie or session id is available.")

    def run(
        self,
        payload: dict,
        *,
        on_progress=None,
        timeout_s: float = 1800,
        poll_s: float = 5.0,
    ) -> dict:
        """Provision and wait for the guest to boot. Returns the last status."""
        def progress(text: str) -> None:
            if on_progress is not None:
                on_progress(text)

        progress("Sending the signed guest configuration…")
        accepted = self._provision(
            self.secret, self.host, self._cookie(), payload,
            scheme=self.scheme,
        )
        guest = accepted.get("guest") or payload.get("name") or "guest"
        progress(f"Accepted: {guest}. Preparing ISO and starting QEMU…")

        deadline = self._monotonic() + timeout_s
        while True:
            if self._monotonic() > deadline:
                raise ConnectError(
                    "PROVISION_TIMEOUT",
                    f"The guest did not start within {int(timeout_s)} s. "
                    "Check the runtime output; a large ISO download can be slow.",
                )
            self._sleep(poll_s)
            status = self._status(
                self.secret, self.host, self._cookie(), scheme=self.scheme,
            )
            state = str(status.get("state", ""))
            guest_state = str(status.get("guest_state", ""))
            if state in FAILED_STATES or guest_state in FAILED_STATES:
                failure = status.get("failure") or {}
                raise ConnectError(
                    "PROVISION_FAILED",
                    failure.get("message")
                    or f"The runtime reported {guest_state or state} while starting the guest.",
                )
            if guest_state in TERMINAL_GUEST_STATES and not status.get("awaiting_provision"):
                progress(f"Guest is {guest_state}. You can open the display now.")
                return status
            progress(f"Runtime is preparing the guest ({guest_state or state or 'working'})…")
