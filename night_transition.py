"""A single flight for a native sleep response, retained across reconnects."""
import time


class SleepTransition:
    def __init__(self):
        self.identity = None
        self.token = None
        self.started = 0.0
        self.attempts = 0
        self.pending = False
        self.origin = None

    @staticmethod
    def identity_of(s):
        return s.get("saveKey"), s.get("session"), s.get("year"), s.get("season"), s.get("day")

    def sync(self, s):
        # Session or day changes invalidate the old prompt's identity.
        # Runtime's existing new-day verification still gates normal work.
        identity = self.identity_of(s)
        if (self.pending and self.identity is not None and identity[:2] == self.identity[:2]
                and identity != self.identity):
            date = f"{s['year']}:{s['season']}:{s['day']}"
            if not s.get("ready") or (s.get("lastSaved") or {}).get("date") != date:
                return
        if identity != self.identity:
            self.identity = identity
            self.pending = False
            self.attempts = 0
            self.token = None

    def may_send(self, s, now=None):
        self.sync(s)
        now = time.monotonic() if now is None else now
        return bool(self.identity == self.identity_of(s) and s.get("sleepPrompt") is True and
                    self.attempts < 2 and
                    (not self.pending or (
                        (s.get("autoMenu") or {}).get("token") == self.token
                        and now - self.started >= 15)))

    def submit(self, s, now=None):
        if not self.may_send(s, now):
            return False
        self.attempts += 1
        self.origin = s
        self.token = (s.get("autoMenu") or {}).get("token")
        self.started = time.monotonic() if now is None else now
        self.pending = True
        return True

    def reject(self):
        # A matching explicit native rejection proves no input was admitted.
        self.pending = False
