"""Temporary, sanitized tools/list tracing for diagnosing a client's tool catalog.

Off unless METRICER_RELAY_DISCOVERY_LOG_UNTIL holds a Unix time at most 48 hours ahead; it
stops by itself at that time. Each tools/list writes one JSON line to stderr (the journal):
time, client id, scopes, request path and the tool names actually returned. It never logs
tokens, headers, arguments, resource contents or any other request/response payload.
"""
from __future__ import annotations

import json
import logging
import sys
import time

from fastmcp.server.middleware import Middleware

ENV = 'METRICER_RELAY_DISCOVERY_LOG_UNTIL'
MAX_WINDOW = 48 * 3600
log = logging.getLogger('metricer_relay.discovery')


def window(environ) -> float | None:
    """The expiry when tracing is validly requested, else None (malformed or too long is refused)."""
    raw = environ.get(ENV)
    if not raw:
        return None
    try:
        until = float(raw)
    except ValueError:
        return None
    return until if time.time() < until <= time.time() + MAX_WINDOW else None


class DiscoveryLog(Middleware):
    def __init__(self, until: float):
        self.until = until
        if not log.handlers:
            handler = logging.StreamHandler(sys.stderr)
            handler.setFormatter(logging.Formatter('%(message)s'))
            log.addHandler(handler)
            log.setLevel(logging.INFO)
            log.propagate = False

    async def on_list_tools(self, context, call_next):
        tools = await call_next(context)
        if time.time() < self.until:
            from fastmcp.server.dependencies import get_access_token, get_http_request
            token = get_access_token()
            try:
                path = get_http_request().url.path
            except RuntimeError:
                path = None  # in-process client, no HTTP request
            log.info(json.dumps({'event': 'relay.discovery.tools_list',
                                 'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                                 'client_id': token.client_id if token else None,
                                 'scopes': sorted(token.scopes) if token else None,
                                 'path': path, 'tool_count': len(tools),
                                 'tools': sorted(t.name for t in tools)}))
        return tools
