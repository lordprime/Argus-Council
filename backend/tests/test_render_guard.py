"""The JavaScript renderer holds a page's WebSockets to the same egress policy as its requests.

These tests drive the guard wiring with stand-in Playwright objects, so they need no browser.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from argus.tools import web

_ADDRESSES = {
    "public.example": ["93.184.216.34"],
    "intranet.example": ["10.0.0.7"],
    "metadata.example": ["169.254.169.254"],
}


async def _resolver(host: str) -> list[str]:
    if host in _ADDRESSES:
        return _ADDRESSES[host]
    if re.fullmatch(r"[\d.]+", host):
        return [host]
    raise OSError("unknown host")


class _Socket:
    def __init__(self, url: str) -> None:
        self.url = url
        self.connected = False
        self.closed: tuple[int | None, str | None] | None = None

    def connect_to_server(self) -> None:
        self.connected = True

    async def close(self, *, code: int | None = None, reason: str | None = None) -> None:
        self.closed = (code, reason)


class _Context:
    def __init__(self) -> None:
        self.routes: list[tuple[Any, Any]] = []
        self.socket_routes: list[tuple[Any, Any]] = []

    async def route(self, pattern: Any, handler: Any) -> None:
        self.routes.append((pattern, handler))

    async def route_web_socket(self, pattern: Any, handler: Any) -> None:
        self.socket_routes.append((pattern, handler))


@pytest.mark.parametrize(
    ("url", "block_private", "allowed"),
    [
        ("wss://public.example/feed", True, True),
        ("ws://public.example:8080/feed", True, True),
        ("WSS://public.example/feed", True, True),
        ("ws://intranet.example/feed", True, False),
        ("ws://127.0.0.1:6379/", True, False),
        ("wss://metadata.example/latest", True, False),
        # Link-local (cloud metadata) stays refused even where private networks are allowed.
        ("ws://169.254.169.254/", False, False),
        ("ws://intranet.example/feed", False, True),
        ("ws://unknown.example/", True, False),
        ("ws://user:pw@public.example/", True, False),
        ("wss://public.example\\@127.0.0.1/", True, False),
        ("ftp://public.example/", True, False),
    ],
)
async def test_check_subresource_holds_sockets_to_the_address_rule(url, block_private, allowed):
    if allowed:
        await web.check_subresource(url, block_private=block_private, resolver=_resolver)
    else:
        with pytest.raises(web.FetchBlocked):
            await web.check_subresource(url, block_private=block_private, resolver=_resolver)


async def test_install_guards_routes_every_websocket():
    ctx = _Context()
    await web.install_guards(ctx, lambda: None, allow_domains=["*"], block_private=True, resolver=_resolver)
    assert len(ctx.routes) == 1
    assert len(ctx.socket_routes) == 1
    pattern, handler = ctx.socket_routes[0]
    assert pattern.search("wss://anything.example/x") and pattern.search("ws://10.0.0.1/")

    blocked = _Socket("ws://intranet.example/admin")
    await handler(blocked)
    assert blocked.connected is False
    assert blocked.closed is not None and blocked.closed[0] == 1008

    allowed = _Socket("wss://public.example/live")
    await handler(allowed)
    assert allowed.connected is True
    assert allowed.closed is None


async def test_install_guards_fails_closed_without_socket_routing():
    class _OldContext:
        def __init__(self) -> None:
            self.routes: list[Any] = []

        async def route(self, pattern: Any, handler: Any) -> None:
            self.routes.append(pattern)

    ctx = _OldContext()
    with pytest.raises(web.FetchBlocked):
        await web.install_guards(
            ctx, lambda: None, allow_domains=["*"], block_private=True, resolver=_resolver
        )
    assert ctx.routes == []


class _Request:
    def __init__(self, url: str, *, navigation: bool = False, frame: Any = None) -> None:
        self.url = url
        self.frame = frame
        self._navigation = navigation

    def is_navigation_request(self) -> bool:
        return self._navigation


class _Route:
    def __init__(self, request: _Request) -> None:
        self.request = request
        self.outcome: str | None = None

    async def continue_(self) -> None:
        self.outcome = "continue"

    async def abort(self) -> None:
        self.outcome = "abort"


async def test_request_guard_keeps_navigation_and_subresource_rules():
    main = object()
    guard = web.request_guard(
        lambda: main, allow_domains=["public.example"], block_private=True, resolver=_resolver
    )

    async def outcome(req: _Request) -> str | None:
        route = _Route(req)
        await guard(route)
        return route.outcome

    assert await outcome(_Request("https://public.example/", navigation=True, frame=main)) == "continue"
    # The main frame may not navigate off the allowed domains ...
    assert await outcome(_Request("https://93.184.216.34/", navigation=True, frame=main)) == "abort"
    # ... while subresources are held only to the private-address rule.
    assert await outcome(_Request("https://93.184.216.34/app.js")) == "continue"
    assert await outcome(_Request("http://10.0.0.7/secret")) == "abort"
    assert await outcome(_Request("data:text/plain,hi")) == "continue"
