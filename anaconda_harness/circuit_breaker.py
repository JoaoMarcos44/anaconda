"""In-process circuit: three consecutive transient failures, then a 60-second wait.

After the wait, one already-authorized request is admitted as a probe. A
successful probe closes the circuit; a transient failure starts a new wait.
Results from the current cycle count in completion order; older cycles cannot
change the state. No request is retried or created by the circuit itself.

The adapters' provider_calls field counts entries into native prompt capture;
it does not prove that the remote service was contacted or billed the request.
"""

from contextlib import contextmanager
import math
from threading import Lock
import time

from .review import ProviderError


FAILURE_THRESHOLD = 3
RECOVERY_SECONDS = 60.0
TRANSIENT_FAILURES = {"timeout", "rate_limit", "rate_limited", "service_unavailable", "network_error"}


class CircuitBreaker:
    def __init__(self, *, clock=None):
        self._clock = clock if clock is not None else time.monotonic
        self._lock = Lock()
        self._failures = 0
        self._opened_until = None
        self._probing = False
        self._generation = 0

    def _admit(self):
        with self._lock:
            probe = self._opened_until is not None
            if probe and (self._clock() < self._opened_until or self._probing):
                wait = max(1, math.ceil(self._opened_until - self._clock()))
                raise ProviderError("circuit_open", f"O provedor falhou {FAILURE_THRESHOLD} vezes seguidas, e insistir agora só gastaria o seu limite. Espere {wait} s e tente de novo.")
            if probe:
                self._probing = True
            return self._generation, probe

    def _finish(self, ticket, outcome):
        generation, probe = ticket
        with self._lock:
            # Ignore prior cycles, but process current results in completion order.
            if generation != self._generation:
                return
            if probe:
                self._probing = False
                if outcome == "success":
                    self._opened_until = None
                    self._failures = 0
                    self._generation += 1
                elif outcome == "transient":
                    self._opened_until = self._clock() + RECOVERY_SECONDS
                    self._generation += 1
                return
            if outcome == "cancelled":
                return
            if outcome != "transient":
                self._failures = 0
                return
            self._failures += 1
            if self._failures >= FAILURE_THRESHOLD:
                self._opened_until = self._clock() + RECOVERY_SECONDS
                self._generation += 1

    @contextmanager
    def call(self):
        ticket = self._admit()
        try:
            yield
        except ProviderError as exc:
            outcome = ("transient" if exc.kind in TRANSIENT_FAILURES or getattr(exc, "transient", False) is True else
                       "cancelled" if exc.kind == "interrupted" else "other")
            self._finish(ticket, outcome)
            raise
        except BaseException:
            self._finish(ticket, "cancelled")
            raise
        else:
            self._finish(ticket, "success")
