"""Text normalization for word-based matching: tokens reduced to lemmas with pymorphy3."""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

from alpheus import config
from alpheus.exceptions import ConfigError

# Words of letters, optionally joined by hyphens ("северо-запад"); digits are left out.
_WORD_PATTERN = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)*")
# Links and @mentions carry no words of the post. A hashtag keeps its word: "#концерт" -> концерт.
_NOISE_PATTERN = re.compile(r"https?://\S+|www\.\S+|@\w+")


@lru_cache(maxsize=1)
def _analyzer() -> Any:
    """Load the pymorphy3 analyzer once; loading the dictionaries takes about a second.

    :return: A ``pymorphy3.MorphAnalyzer``.
    :raises ConfigError: If pymorphy3 is not installed.
    """
    try:
        import pymorphy3
    except ImportError as err:
        raise ConfigError("pymorphy3 is not installed: run `pip install pymorphy3`") from err
    return pymorphy3.MorphAnalyzer()


@lru_cache(maxsize=config.LEMMA_CACHE_SIZE)
def _lemma(word: str) -> str:
    """Return the dictionary form of one lowercase word.

    :param word: Lowercase word.
    :return: Its most likely lemma, with "ё" written as "е".
    """
    parses = _analyzer().parse(word)
    lemma = parses[0].normal_form if parses else word
    return lemma.replace("ё", "е")


def lemmatize(text: str) -> list[str]:
    """Split a text into words and reduce each word to its lemma.

    Links, @mentions, digits and words shorter than ``config.LEMMA_MIN_WORD_LENGTH`` are
    dropped. Latin words pass through in lowercase.

    :param text: Post text.
    :return: Lemmas in the order of the words.
    :raises ConfigError: If pymorphy3 is not installed.
    """
    cleaned = _NOISE_PATTERN.sub(" ", text)
    return [
        _lemma(word.lower())
        for word in _WORD_PATTERN.findall(cleaned)
        if len(word) >= config.LEMMA_MIN_WORD_LENGTH
    ]
