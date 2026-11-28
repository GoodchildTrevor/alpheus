"""Tests of the lemmatizer; skipped until pymorphy3 is installed."""

from __future__ import annotations

import pytest

pytest.importorskip("pymorphy3")

from alpheus.feed.text_norm import lemmatize  # noqa: E402


def test_word_forms_share_one_lemma() -> None:
    """Reduce the forms of a noun to one lemma, so word matching sees one word."""
    assert lemmatize("концерт концерта концертом") == ["концерт"] * 3


def test_links_mentions_digits_and_short_words_are_dropped() -> None:
    """Keep only words: links, @mentions, digits and one-letter words go; hashtags keep the word."""
    text = "В Москве 12 декабря #концерт @band_news https://t.me/band/42"

    assert lemmatize(text) == ["москва", "декабрь", "концерт"]


def test_yo_and_latin_words() -> None:
    """Write ё as е and pass Latin words through in lowercase."""
    assert lemmatize("Ёлки Metallica") == ["елка", "metallica"]
