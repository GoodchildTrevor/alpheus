"""Tests of the VK API client against a fake HTTP transport."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qsl

import httpx
import pytest

from alpheus import config
from alpheus.exceptions import ConfigError, VkApiError
from alpheus.settings import load_settings
from alpheus.vk.client import VkClient, open_client

Handler = Callable[[httpx.Request], httpx.Response]


def run_with_client(handler: Handler, action: Callable[[VkClient], Awaitable[Any]]) -> Any:
    """Run an action with a VK client whose HTTP requests go to ``handler``.

    :param handler: Function that answers every HTTP request.
    :param action: Coroutine function that uses the client.
    :return: The result of the action.
    """

    async def scenario() -> Any:
        """Open the fake HTTP client, run the action and close the client.

        :return: The result of the action.
        """
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(base_url=config.VK_API_URL, transport=transport) as http:
            return await action(VkClient("secret-token", http))

    return asyncio.run(scenario())


def form_of(request: httpx.Request) -> dict[str, str]:
    """Decode the form body of a request.

    :param request: Request made by the client.
    :return: Form fields of the request.
    """
    return dict(parse_qsl(request.content.decode()))


def ok(response: Any) -> httpx.Response:
    """Build a successful VK answer.

    :param response: Value of the ``response`` field.
    :return: HTTP response with that answer.
    """
    return httpx.Response(200, json={"response": response})


def vk_error(code: int, message: str) -> httpx.Response:
    """Build a VK error answer.

    :param code: VK error code.
    :param message: VK error text.
    :return: HTTP response with that error.
    """
    return httpx.Response(200, json={"error": {"error_code": code, "error_msg": message}})


def test_call_sends_token_in_body_not_in_address(no_sleep: list[float]) -> None:
    """Keep the token out of the request address and pause after the call.

    :param no_sleep: Recorded pauses.
    """
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Record the request and answer with a fixed value.

        :param request: Request made by the client.
        :return: Successful answer.
        """
        requests.append(request)
        return ok({"count": 0})

    result = run_with_client(handler, lambda client: client.call("wall.get", owner_id=-10))

    (request,) = requests
    assert result == {"count": 0}
    assert request.method == "POST"
    assert request.url.path == "/method/wall.get"
    assert "secret-token" not in str(request.url)
    assert form_of(request) == {
        "owner_id": "-10",
        "access_token": "secret-token",
        "v": config.VK_API_VERSION,
    }
    assert no_sleep.count(config.VK_REQUEST_PAUSE_SECONDS) == 1


def test_call_raises_vk_error(no_sleep: list[float]) -> None:
    """Turn a VK error answer into an exception with its code.

    :param no_sleep: Recorded pauses.
    """
    with pytest.raises(VkApiError, match="Access denied") as error:
        run_with_client(lambda request: vk_error(15, "Access denied"), lambda c: c.call("wall.get"))

    assert error.value.code == 15


def test_call_repeats_after_too_many_requests(no_sleep: list[float]) -> None:
    """Repeat a call that VK rejected as too frequent.

    :param no_sleep: Recorded pauses.
    """
    answers = [vk_error(6, "Too many requests"), vk_error(6, "Too many requests"), ok("done")]

    result = run_with_client(lambda request: answers.pop(0), lambda c: c.call("groups.get"))

    assert result == "done"
    assert answers == []
    assert no_sleep.count(config.VK_TOO_MANY_REQUESTS_PAUSE_SECONDS) == 2


def test_call_gives_up_after_the_allowed_repeats(no_sleep: list[float]) -> None:
    """Stop repeating when VK keeps rejecting the call.

    :param no_sleep: Recorded pauses.
    """
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Count the request and reject it as too frequent.

        :param request: Request made by the client.
        :return: "Too many requests" error.
        """
        calls.append(request)
        return vk_error(config.VK_ERROR_TOO_MANY_REQUESTS, "Too many requests")

    with pytest.raises(VkApiError) as error:
        run_with_client(handler, lambda client: client.call("groups.get"))

    assert error.value.code == config.VK_ERROR_TOO_MANY_REQUESTS
    assert len(calls) == config.VK_TOO_MANY_REQUESTS_RETRIES + 1


def test_get_groups_reads_all_pages(
    no_sleep: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Follow the pages of ``groups.get`` until every community is loaded.

    :param no_sleep: Recorded pauses.
    :param monkeypatch: Pytest helper used to shrink the page size.
    """
    monkeypatch.setattr(config, "VK_GROUPS_PAGE_SIZE", 2)
    groups = [{"id": 1}, {"id": 2}, {"id": 3}]
    offsets: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Answer one page of the community list.

        :param request: Request made by the client.
        :return: The page that starts at the requested offset.
        """
        form = form_of(request)
        offsets.append(form["offset"])
        start = int(form["offset"])
        return ok({"count": len(groups), "items": groups[start : start + int(form["count"])]})

    result = run_with_client(handler, lambda client: client.get_groups())

    assert result == groups
    assert offsets == ["0", "2"]


def test_get_group_returns_the_community(no_sleep: list[float]) -> None:
    """Read the community from the ``groups`` part of the ``groups.getById`` answer.

    :param no_sleep: Recorded pauses.
    """
    forms: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Record the form and answer like API version 5.199 does.

        :param request: Request made by the client.
        :return: An answer with one community.
        """
        forms.append(form_of(request))
        return ok({"groups": [{"id": 1, "name": "VK API"}], "profiles": []})

    result = run_with_client(handler, lambda client: client.get_group("apiclub"))

    assert result == {"id": 1, "name": "VK API"}
    assert forms[0]["group_ids"] == "apiclub"


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (vk_error(config.VK_ERROR_INVALID_PARAMETER, "group_ids is undefined"), None),
        (ok({"groups": [], "profiles": []}), None),
    ],
)
def test_unknown_group_is_none(
    no_sleep: list[float], answer: httpx.Response, expected: None
) -> None:
    """Treat VK's "invalid parameter" error and an empty answer as "no such community".

    :param no_sleep: Recorded pauses.
    :param answer: What VK answers.
    :param expected: The expected result.
    """
    result = run_with_client(lambda request: answer, lambda client: client.get_group("nope"))

    assert result is expected


def test_get_group_passes_other_errors_on(no_sleep: list[float]) -> None:
    """Raise every VK error other than "invalid parameter".

    :param no_sleep: Recorded pauses.
    """
    answer = vk_error(config.VK_ERROR_AUTH_FAILED, "User authorization failed")

    with pytest.raises(VkApiError) as error:
        run_with_client(lambda request: answer, lambda client: client.get_group("apiclub"))

    assert error.value.code == config.VK_ERROR_AUTH_FAILED


def test_get_wall_asks_for_owner_posts(no_sleep: list[float]) -> None:
    """Pass the owner, the paging values and the "owner" filter to ``wall.get``.

    :param no_sleep: Recorded pauses.
    """
    forms: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Record the form and answer with one post.

        :param request: Request made by the client.
        :return: A wall page with one post.
        """
        forms.append(form_of(request))
        return ok({"count": 1, "items": [{"id": 5}]})

    result = run_with_client(handler, lambda client: client.get_wall(-10, count=50, offset=100))

    assert result == [{"id": 5}]
    assert forms[0]["owner_id"] == "-10"
    assert forms[0]["count"] == "50"
    assert forms[0]["offset"] == "100"
    assert forms[0]["filter"] == config.VK_WALL_FILTER


def test_open_client_requires_token() -> None:
    """Refuse to create a client without a token."""

    async def scenario() -> None:
        """Try to open a client with settings that have no token."""
        async with open_client(load_settings({config.ENV_DATABASE_URL: "sqlite://"})):
            pass

    with pytest.raises(ConfigError, match=config.ENV_VK_TOKEN):
        asyncio.run(scenario())
