"""Shared synchronous requests.Session factory: connection pooling plus an identifying
User-Agent, used by connectors that talk to plain REST APIs directly (currently
ati.connectors.google_places).

Deliberately does NOT retry at the transport (urllib3) layer - retry lives solely in each
connector's application-level tenacity policy (see ati.connectors.base.default_retry_decorator),
which can distinguish "retry a 5xx" from "fail fast on a 4xx". Stacking a second, blind
retry-on-status layer here would silently multiply request counts and make that
distinction impossible to observe or test.
"""

from __future__ import annotations

import requests

from ati.config.constants import APP_DISPLAY_NAME

_USER_AGENT = f"{APP_DISPLAY_NAME} (internal lead-research tool; contact: Anmac Exports)"


def build_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": _USER_AGENT})
    return session
