"""Ad flags: rules that mark ad posts, and the reader's own verdicts."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable

from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.orm import Session

from alpheus import config
from alpheus.db.models import AdFlag, FeedItem

_RULES = tuple(
    (name, re.compile(pattern, re.IGNORECASE | re.MULTILINE))
    for name, pattern in config.AD_RULES
)


_LOOKALIKES = str.maketrans(config.AD_LOOKALIKE_LATIN, config.AD_LOOKALIKE_CYRILLIC)
# A word with at least one Cyrillic letter.
_CYRILLIC_WORD = re.compile(r"\w*[а-яё]\w*", re.IGNORECASE)


def unmask_lookalikes(text: str) -> str:
    """Read Latin look-alike letters as Cyrillic inside words that have Cyrillic letters.

    Words of Latin letters only ("erid", "sponsored") are left as they are.

    :param text: Post text.
    :return: The text with such letters replaced.
    """
    return _CYRILLIC_WORD.sub(lambda word: word.group(0).translate(_LOOKALIKES), text)


def match_ad_rule(text: str) -> str | None:
    """Find the first ad rule that matches a text.

    :param text: Post text; Latin look-alike letters in Russian words do not hide a match.
    :return: Name of the rule, or ``None`` if no rule matches.
    """
    unmasked = unmask_lookalikes(text)
    for name, pattern in _RULES:
        if pattern.search(unmasked):
            return name
    return None


def is_ad(flag: AdFlag | None) -> bool:
    """Tell whether an item counts as an ad.

    :param flag: Ad flag of the item, or ``None`` when it has none.
    :return: The reader's verdict when given, otherwise whether a rule matched.
    """
    if flag is None:
        return False
    if flag.user_verdict is not None:
        return flag.user_verdict
    return flag.rule is not None


def not_ad_condition() -> ColumnElement[bool]:
    """Build the SQL condition "this feed item is not an ad".

    The query must outer-join :class:`AdFlag`: an item without a flag is not an ad.

    :return: Condition for a ``WHERE`` clause.
    """
    return or_(
        AdFlag.item_id.is_(None),
        AdFlag.user_verdict.is_(False),
        and_(AdFlag.user_verdict.is_(None), AdFlag.rule.is_(None)),
    )


def flag_new_items(session: Session, items: Iterable[FeedItem]) -> int:
    """Apply the rules to items that were just stored (flushed, so they have ids).

    :param session: Open database session; the caller commits.
    :param items: New feed items.
    :return: Number of items marked as ads.
    """
    flagged = 0
    for item in items:
        rule = match_ad_rule(item.text)
        if rule is not None:
            session.add(AdFlag(item_id=item.id, rule=rule))
            flagged += 1
    session.flush()
    return flagged


def scan_all_items(session: Session) -> tuple[Counter[str], int]:
    """Apply the current rules to every stored item again.

    A changed rule set takes effect on old items too. The reader's verdicts stay; a flag
    with neither a matching rule nor a verdict is deleted.

    :param session: Open database session; the caller commits.
    :return: Number of matches per rule, and the number of items checked.
    """
    flags = {flag.item_id: flag for flag in session.scalars(select(AdFlag))}
    counts: Counter[str] = Counter()
    checked = 0
    for item_id, text in session.execute(select(FeedItem.id, FeedItem.text)):
        checked += 1
        rule = match_ad_rule(text)
        if rule is not None:
            counts[rule] += 1
        flag = flags.get(item_id)
        if flag is None:
            if rule is not None:
                session.add(AdFlag(item_id=item_id, rule=rule))
        elif rule is None and flag.user_verdict is None:
            session.delete(flag)
        else:
            flag.rule = rule
    session.flush()
    return counts, checked


def set_ad_verdict(session: Session, item_id: int, verdict: bool) -> AdFlag:
    """Record the reader's verdict on one item.

    :param session: Open database session; the caller commits.
    :param item_id: Id of the feed item.
    :param verdict: ``True`` if the item is an ad, ``False`` if it is not.
    :return: The item's flag after the change.
    :raises LookupError: If the item does not exist.
    """
    if session.get(FeedItem, item_id) is None:
        raise LookupError(f"Feed item {item_id} not found")
    flag = session.get(AdFlag, item_id)
    if flag is None:
        flag = AdFlag(item_id=item_id, rule=None)
        session.add(flag)
    flag.user_verdict = verdict
    session.flush()
    return flag
