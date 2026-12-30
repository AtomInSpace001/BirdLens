"""Emails the owner when something breaks (settings.ALERT_EMAIL): a page that failed,
or a free service that has refused LeBird. Without it the only sign is in the log.

An alert says what broke and where in the code, never who it happened to or what they
were looking for: pages are named by their route, and addresses' search words and email
addresses are taken out of the error's own text.

The same problem is emailed once an hour however often it happens, and at most
MOST_A_DAY alerts go out a day, so a bad evening can't fill an inbox or use up the
email service's allowance. The log has every one.
"""
import hashlib
import logging
import re
import threading
import time
import traceback

from django.conf import settings
from django.core.mail import send_mail
from django.db import connections

HOUR, DAY = 3600, 24 * 3600
MOST_A_DAY = 30

_QUERY = re.compile(r"\?[^\s'\"<>)]+")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")


def private(text: str) -> str:
    """Without the search words of any web address in it, or anyone's email address."""
    return _EMAIL.sub("(an email address)", _QUERY.sub("?…", text))


class EmailAlerts(logging.Handler):
    def __init__(self, level=logging.ERROR):
        super().__init__(level)
        self._sent = {}    # when this worker last sent each problem, in case the shared counts can't be reached
        self._lock = threading.Lock()

    def filter(self, record):
        # What Django turned away, nearly always a bot trying its luck: nothing is broken
        return not record.name.startswith("django.security.") and super().filter(record)

    def emit(self, record):
        try:
            if not settings.ALERT_EMAIL:
                return
            problem, body = self._describe(record)
            # A number in it, such as minutes to wait, doesn't make it a new problem
            if self._just_sent(re.sub(r"\d+", "#", problem)):
                return
            # Not while the visitor waits for their error page. Not a daemon, so an alert
            # sent as LeBird stops still goes
            threading.Thread(target=self._send, args=(problem, body), name="alert").start()
        except Exception:   # an alert must never be what breaks a page
            self.handleError(record)

    def _describe(self, record) -> tuple[str, str]:
        said = record.getMessage()
        request = getattr(record, "request", None)
        route = None
        if request is not None:
            match = getattr(request, "resolver_match", None)
            route = "/" + match.route if match else "(no such page)"
            # Its address can hold a bird, or the secret part of an emailed link
            said = said.replace(getattr(request, "path", "") or "\0", route)
        problem = private(said).strip().splitlines()[0][:150] if said.strip() else record.name
        lines = [private(said)]
        if record.exc_info and record.exc_info[1]:
            error = record.exc_info[1]
            lines += ["", private("".join(traceback.format_exception(error)))]
            problem = f"{type(error).__name__}: {problem}"[:150]
        lines += ["", "The same problem won't be emailed again for an hour. The site's log has every one."]
        return problem, "\n".join(lines)

    def _just_sent(self, problem: str) -> bool:
        now = time.monotonic()
        with self._lock:
            self._sent = {key: when for key, when in self._sent.items() if now - when < HOUR}
            if problem in self._sent:
                return True
            self._sent[problem] = now
        return False

    def _send(self, problem: str, body: str) -> None:
        try:
            if self._enough_sent(problem):
                return
            send_mail(f"LeBird: {problem}", body, None, [settings.ALERT_EMAIL])
        except Exception as error:
            # A warning, as an error would come straight back here
            logging.getLogger(__name__).warning("An alert couldn't be emailed: %s", private(str(error)))
        finally:
            connections.close_all()   # this thread's own

    def _enough_sent(self, problem: str) -> bool:
        """Whether another worker has just sent it, or enough have gone today."""
        from core.limits import count   # logging is set up before the caches it counts in
        its_key = hashlib.sha256(problem.encode()).hexdigest()[:24]
        try:
            return count(f"alert:{its_key}", HOUR) > 1 or count("alerts", DAY) > MOST_A_DAY
        except Exception:   # the database may be what's broken
            return False
