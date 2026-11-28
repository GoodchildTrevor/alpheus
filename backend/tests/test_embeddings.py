"""Tests of the embeddings client, its settings and the vector comparison."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from alpheus import config
from alpheus.events.embeddings import (
    EmbeddingsClient,
    check_embeddings,
    cosine_similarity,
    create_embeddings_client,
)
from alpheus.exceptions import ConfigError, EmbeddingsError
from alpheus.settings import load_settings

BASE_URL = "http://litellm.test:4000/v1"


def _settings(**extra: str):
    """Build settings with an embeddings address.

    :param extra: Additional environment variables.
    :return: Loaded settings.
    """
    env = {config.ENV_DATABASE_URL: "sqlite://", config.ENV_EMBEDDINGS_URL: BASE_URL, **extra}
    return load_settings(env)


def _fake_api(requests: list[httpx.Request]) -> httpx.MockTransport:
    """Answer like an OpenAI-compatible API, with items in reverse order.

    Each vector is ``[length of the text, index]``, so the order can be checked.

    :param requests: List that collects the requests.
    :return: Mock transport.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        texts = json.loads(request.content)["input"]
        data = [
            {"object": "embedding", "index": index, "embedding": [len(text), index]}
            for index, text in enumerate(texts)
        ]
        return httpx.Response(200, json={"object": "list", "data": data[::-1]})

    return httpx.MockTransport(handler)


async def _embed(transport: httpx.MockTransport, texts: list[str], api_key: str | None = None):
    """Embed texts with a client on the given transport.

    :param transport: Mock transport.
    :param texts: Texts to embed.
    :param api_key: Optional API key.
    :return: Vectors.
    """
    async with EmbeddingsClient(BASE_URL, "bge-m3", api_key, transport) as client:
        return await client.embed(texts)


def test_embed_keeps_order_batches_and_sends_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Send batches to /v1/embeddings with the key and return vectors in text order.

    :param monkeypatch: Pytest fixture that shrinks the batch size.
    """
    monkeypatch.setattr(config, "EMBEDDINGS_BATCH_SIZE", 2)
    requests: list[httpx.Request] = []
    texts = ["a", "bb", "ccc"]

    vectors = asyncio.run(_embed(_fake_api(requests), texts, api_key="sk-test"))

    assert vectors == [[1.0, 0.0], [2.0, 1.0], [3.0, 0.0]]
    assert [json.loads(r.content)["input"] for r in requests] == [["a", "bb"], ["ccc"]]
    assert all(str(r.url) == f"{BASE_URL}/embeddings" for r in requests)
    assert requests[0].headers["Authorization"] == "Bearer sk-test"
    assert json.loads(requests[0].content)["model"] == "bge-m3"


def test_embed_rejects_empty_text() -> None:
    """Refuse an empty text before any request, because the API rejects it."""
    with pytest.raises(ValueError):
        asyncio.run(_embed(_fake_api([]), ["ok", "  "]))


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(401, text="invalid key"), "401"),
        (httpx.Response(200, json={"error": "no data"}), "data"),
        (httpx.Response(200, json={"data": []}), "0 vectors"),
    ],
)
def test_bad_answers_raise_embeddings_error(response: httpx.Response, message: str) -> None:
    """Turn an error status or an unusable answer into EmbeddingsError.

    :param response: Answer of the fake API.
    :param message: Text the error must contain.
    """
    transport = httpx.MockTransport(lambda request: response)

    with pytest.raises(EmbeddingsError, match=message):
        asyncio.run(_embed(transport, ["text"]))


def test_unreachable_api_raises_embeddings_error() -> None:
    """Report a connection failure as EmbeddingsError."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(EmbeddingsError, match="cannot be reached"):
        asyncio.run(_embed(httpx.MockTransport(handler), ["text"]))


def test_settings_defaults_and_missing_address() -> None:
    """Use bge-m3 by default, keep the key out of repr, and require the address."""
    settings = _settings(**{config.ENV_EMBEDDINGS_KEY: "sk-secret"})

    assert settings.embeddings_model == config.DEFAULT_EMBEDDINGS_MODEL
    assert "sk-secret" not in repr(settings)
    with pytest.raises(ConfigError, match=config.ENV_EMBEDDINGS_URL):
        create_embeddings_client(load_settings({config.ENV_DATABASE_URL: "sqlite://"}))


def test_check_embeddings_compares_the_test_texts() -> None:
    """Return the vector size and the two similarities of the check texts."""

    def handler(request: httpx.Request) -> httpx.Response:
        vectors = [[1.0, 0.0], [0.8, 0.6], [0.0, 1.0]]
        data = [{"index": i, "embedding": v} for i, v in enumerate(vectors)]
        return httpx.Response(200, json={"data": data})

    size, same, other = asyncio.run(check_embeddings(_settings(), httpx.MockTransport(handler)))

    assert (size, round(same, 3), round(other, 3)) == (2, 0.8, 0.0)


def test_cosine_similarity() -> None:
    """Compare vectors by angle, not length; reject different lengths."""
    assert cosine_similarity([1, 0], [2, 0]) == pytest.approx(1.0)
    assert cosine_similarity([1, 0], [0, 3]) == pytest.approx(0.0)
    assert cosine_similarity([0, 0], [1, 1]) == 0.0
    with pytest.raises(ValueError):
        cosine_similarity([1], [1, 2])
