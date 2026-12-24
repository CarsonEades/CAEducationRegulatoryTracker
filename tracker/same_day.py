"""Tell apart two hearings by one committee on the same day.

A committee's page gives a hearing no id, so it's stored under its date, with "-2" and so on for
more that day. Which is which can't come from their order on the page: a second hearing listed
above the first would take over its record, with the team's notes, reviews and calendar entry.
So each listed hearing is matched to a stored one by what it is, and only then gets its key.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

import psycopg

from tracker.models import Posting


@dataclass(eq=False)
class _Hearing:
    agendas: set[str]
    documents: set[str]
    subject: str | None
    time: object
    key: str | None = None            # stored hearings
    posting: Posting | None = None    # listed ones


def _subject(title: str) -> str | None:
    """'April 6, 2026 hearing: X (cancelled)' -> 'x'. None if the title is only the date."""
    _, sep, subject = title.removesuffix(" (cancelled)").partition(": ")
    return " ".join(subject.lower().split()) if sep else None


def match_same_day(conn: psycopg.Connection, agency_id: str, postings: list[Posting]) -> None:
    """Set external_key on postings that have a day_key."""
    days: dict[str, list[Posting]] = defaultdict(list)
    for p in postings:
        if p.day_key:
            days[p.day_key].append(p)
    if not days:
        return
    stored: dict[str, list[_Hearing]] = defaultdict(list)
    for key, title, time, url, documents in conn.execute(
            """select p.external_key, p.title, p.start_time, p.url,
                      array(select d.url from documents d where d.posting_id = p.id)
               from postings p where p.agency_id = %s order by p.id""", (agency_id,)):
        # A hearing without an agenda has the committee page's address, which isn't a document.
        stored[key[:10]].append(_Hearing({url} & set(documents), set(documents), _subject(title), time, key))
    for day, listed in days.items():
        _assign(day, [_Hearing({d.url for d in p.documents if d.agenda}, {d.url for d in p.documents},
                               _subject(p.title), p.start_time, posting=p) for p in listed], stored[day])


def _assign(day: str, listed: list[_Hearing], stored: list[_Hearing]) -> None:
    used = {s.key for s in stored}
    if len(listed) == 1 and len(stored) == 1:
        # The only hearing that day: whatever changed, it's the same one, revised.
        listed[0].posting.external_key = stored[0].key
        return

    left, free = list(listed), list(stored)

    def pair(same) -> None:
        """Match where `same` picks out one stored hearing for one listed one, both ways."""
        for x in list(left):
            found = [s for s in free if same(x, s)]
            if len(found) == 1 and sum(same(y, found[0]) for y in left) == 1:
                x.posting.external_key = found[0].key
                left.remove(x)
                free.remove(found[0])

    def differ(a, b) -> bool:
        return a is not None and b is not None and a != b

    pair(lambda x, s: bool(x.agendas & s.agendas))
    pair(lambda x, s: bool(x.agendas & s.documents or s.agendas & x.documents))
    pair(lambda x, s: bool(x.documents & s.documents))
    pair(lambda x, s: x.subject is not None and x.subject == s.subject and not differ(x.time, s.time))
    pair(lambda x, s: x.time is not None and x.time == s.time and not differ(x.subject, s.subject))
    if len(left) == 1 and len(free) == 1:
        # The one left over, if it was announced before its agenda and nothing contradicts it.
        x, s = left[0], free[0]
        if not s.documents and not differ(x.subject, s.subject) and not differ(x.time, s.time):
            x.posting.external_key = s.key
            left.remove(x)

    for x in left:  # not seen before
        n = 1
        while (key := day if n == 1 else f"{day}-{n}") in used:
            n += 1
        used.add(key)
        x.posting.external_key = key
