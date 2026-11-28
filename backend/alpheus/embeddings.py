"""Text embeddings from an OpenAI-compatible API, such as LiteLLM in front of Ollama."""

from __future__ import annotations

import math
from collections.abc import Sequence
from types import TracebackType

import httpx

from alpheus import config
from alpheus.exceptions import ConfigError, EmbeddingsError
from alpheus.settings import Settings


class EmbeddingsClient:
    """Asynchronous client of the ``POST /embeddings`` endpoint.

    The connection is direct: the API runs in the home network, and a system proxy (set
    for Telegram) must not carry these requests, so proxy variables are ignored.
    """

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Prepare the HTTP client.

        :param base_url: Base URL of the API, for example ``http://host:4000/v1``.
        :param model: Model name as the API knows it.
        :param api_key: Bearer key of the API; ``None`` when the API needs none.
        :param transport: HTTP transport for tests; ``None`` for the network.
        """
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._model = model
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers=headers,
            timeout=config.EMBEDDINGS_TIMEOUT_SECONDS,
            trust_env=False,
            transport=transport,
        )

    async def __aenter__(self) -> EmbeddingsClient:
        """Return the client for use in ``async with``.

        :return: This client.
        """
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Close the HTTP connections.

        :param exc_type: Type of the exception that ended the block, if any.
        :param exc: The exception, if any.
        :param traceback: Its traceback, if any.
        """
        await self._http.aclose()

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Return one vector per text, in the order of the texts.

        Long texts are cut to ``config.EMBEDDINGS_MAX_TEXT_CHARS`` characters; texts are
        sent in batches of ``config.EMBEDDINGS_BATCH_SIZE``.

        :param texts: Texts to embed; none may be empty.
        :return: Vectors, one per text.
        :raises ValueError: If a text is empty (the API rejects empty input).
        :raises EmbeddingsError: If the API cannot be reached or its answer is unusable.
        """
        if any(not text.strip() for text in texts):
            raise ValueError("Empty texts cannot be embedded")
        vectors: list[list[float]] = []
        for start in range(0, len(texts), config.EMBEDDINGS_BATCH_SIZE):
            batch = [
                text[: config.EMBEDDINGS_MAX_TEXT_CHARS]
                for text in texts[start : start + config.EMBEDDINGS_BATCH_SIZE]
            ]
            vectors.extend(await self._embed_batch(batch))
        return vectors

    async def _embed_batch(self, batch: list[str]) -> list[list[float]]:
        """Send one batch of texts.

        :param batch: Texts of the batch.
        :return: Vectors of the batch, in the order of the texts.
        :raises EmbeddingsError: If the API cannot be reached or its answer is unusable.
        """
        try:
            response = await self._http.post(
                config.EMBEDDINGS_PATH, json={"model": self._model, "input": batch}
            )
        except httpx.HTTPError as err:
            raise EmbeddingsError(f"The embeddings API cannot be reached: {err}") from err
        if response.status_code != httpx.codes.OK:
            raise EmbeddingsError(
                f"The embeddings API answered {response.status_code}: "
                f"{response.text[: config.EMBEDDINGS_ERROR_TEXT_CHARS]}"
            )
        try:
            items = sorted(response.json()["data"], key=lambda item: item["index"])
            vectors = [[float(value) for value in item["embedding"]] for item in items]
        except (ValueError, KeyError, TypeError) as err:
            raise EmbeddingsError("The embeddings API answer has no data[].embedding") from err
        if len(vectors) != len(batch):
            raise EmbeddingsError(
                f"The embeddings API returned {len(vectors)} vectors for {len(batch)} texts"
            )
        return vectors


def create_embeddings_client(
    settings: Settings, transport: httpx.AsyncBaseTransport | None = None
) -> EmbeddingsClient:
    """Create an embeddings client from the settings.

    :param settings: Runtime settings with the embeddings API address.
    :param transport: HTTP transport for tests; ``None`` for the network.
    :return: A new client; use it in ``async with``.
    :raises ConfigError: If the API address is not set.
    """
    if not settings.embeddings_url:
        raise ConfigError(
            f"The embeddings API address is missing: set {config.ENV_EMBEDDINGS_URL}, "
            "for example http://host:4000/v1"
        )
    return EmbeddingsClient(
        settings.embeddings_url, settings.embeddings_model, settings.embeddings_key, transport
    )


async def check_embeddings(
    settings: Settings, transport: httpx.AsyncBaseTransport | None = None
) -> tuple[int, float, float]:
    """Embed ``config.EMBEDDINGS_CHECK_TEXTS`` and compare them.

    The first two texts tell one event in different words, the third is about something
    else, so a working model gives the first pair a clearly higher similarity.

    :param settings: Runtime settings with the embeddings API address.
    :param transport: HTTP transport for tests; ``None`` for the network.
    :return: Vector size, similarity of the retellings, similarity of the unrelated pair.
    :raises ConfigError: If the API address is not set.
    :raises EmbeddingsError: If the API cannot be reached or its answer is unusable.
    """
    async with create_embeddings_client(settings, transport) as client:
        first, retelling, other = await client.embed(config.EMBEDDINGS_CHECK_TEXTS)
    return len(first), cosine_similarity(first, retelling), cosine_similarity(first, other)


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    """Return the cosine similarity of two vectors of the same length.

    :param left: First vector.
    :param right: Second vector.
    :return: Similarity from -1 to 1; 0 if a vector is all zeros.
    :raises ValueError: If the vectors differ in length.
    """
    if len(left) != len(right):
        raise ValueError("Vectors of different length cannot be compared")
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    norm = math.sqrt(sum(a * a for a in left)) * math.sqrt(sum(b * b for b in right))
    return dot / norm if norm else 0.0
