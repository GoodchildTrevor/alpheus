"""Small asynchronous client for the VK API methods the collector needs."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx

from alpheus import config
from alpheus.exceptions import ConfigError, VkApiError
from alpheus.settings import Settings


class VkClient:
    """Caller of VK API methods with one user token."""

    def __init__(self, token: str, http: httpx.AsyncClient) -> None:
        self._token = token
        self._http = http

    async def call(self, method: str, **params: Any) -> Any:
        """Call one API method and return the ``response`` part of the answer.

        The token travels in the request body, not in the address, so it cannot end up
        in logs of request addresses. After every call the client pauses to stay under
        the per-second limit, and it repeats a call that VK rejected as too frequent.

        :param method: Method name, for example ``wall.get``.
        :param params: Parameters of the method.
        :return: The ``response`` value of the answer.
        :raises VkApiError: If VK answers with an error.
        :raises httpx.HTTPError: If the request fails at the network or HTTP level.
        """
        payload = {**params, "access_token": self._token, "v": config.VK_API_VERSION}
        attempts_left = config.VK_TOO_MANY_REQUESTS_RETRIES
        while True:
            response = await self._http.post(method, data=payload)
            response.raise_for_status()
            body = response.json()
            await asyncio.sleep(config.VK_REQUEST_PAUSE_SECONDS)

            error = body.get("error")
            if error is None:
                return body["response"]

            code = error.get("error_code", 0)
            if code == config.VK_ERROR_TOO_MANY_REQUESTS and attempts_left > 0:
                attempts_left -= 1
                await asyncio.sleep(config.VK_TOO_MANY_REQUESTS_PAUSE_SECONDS)
                continue
            raise VkApiError(code, error.get("error_msg", "unknown error"))

    async def get_groups(self) -> list[dict[str, Any]]:
        """Load every community the token's account is a member of.

        :return: Community objects with at least ``id``, ``name`` and ``screen_name``.
        :raises VkApiError: If VK answers with an error.
        :raises httpx.HTTPError: If a request fails at the network or HTTP level.
        """
        groups: list[dict[str, Any]] = []
        while True:
            page = await self.call(
                "groups.get", extended=1, count=config.VK_GROUPS_PAGE_SIZE, offset=len(groups)
            )
            items = page.get("items", [])
            groups.extend(items)
            if not items or len(groups) >= page.get("count", 0):
                return groups

    async def get_group(self, ref: str) -> dict[str, Any] | None:
        """Look up one community by its id or short name.

        Works with any token, including an app's service key.

        :param ref: Numeric id or short name, for example ``1``, ``club1`` or ``apiclub``.
        :return: The community object, or ``None`` when VK knows no such community.
        :raises VkApiError: If VK answers with another error.
        :raises httpx.HTTPError: If the request fails at the network or HTTP level.
        """
        try:
            answer = await self.call("groups.getById", group_ids=ref)
        except VkApiError as err:
            # VK reports an unknown community as an invalid parameter.
            if err.code == config.VK_ERROR_INVALID_PARAMETER:
                return None
            raise
        groups = answer.get("groups", [])
        return groups[0] if groups else None

    async def get_wall(self, owner_id: int, *, count: int, offset: int = 0) -> list[dict[str, Any]]:
        """Load one page of a wall, newest posts first (a pinned post comes before them).

        :param owner_id: Id of the wall owner; negative for a community.
        :param count: Number of posts to load.
        :param offset: Number of newest posts to skip.
        :return: Post objects.
        :raises VkApiError: If VK answers with an error.
        :raises httpx.HTTPError: If the request fails at the network or HTTP level.
        """
        page = await self.call(
            "wall.get", owner_id=owner_id, count=count, offset=offset, filter=config.VK_WALL_FILTER
        )
        return page.get("items", [])


@asynccontextmanager
async def open_client(settings: Settings) -> AsyncIterator[VkClient]:
    """Create a VK client and close its HTTP connections at the end.

    :param settings: Runtime settings with the VK token.
    :return: Async iterator that yields the client.
    :raises ConfigError: If the token is missing.
    """
    if not settings.vk_token:
        raise ConfigError(f"The VK token is missing: set {config.ENV_VK_TOKEN}")
    # VK is a Russian service and needs no VPN: the connection is direct, and the proxy
    # variables of the environment are ignored (their port can be stale, see rss.feeds).
    async with httpx.AsyncClient(
        base_url=config.VK_API_URL, timeout=config.VK_REQUEST_TIMEOUT_SECONDS, trust_env=False
    ) as http:
        yield VkClient(settings.vk_token, http)
