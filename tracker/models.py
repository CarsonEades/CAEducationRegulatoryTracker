"""What a scraper returns. Scrapers only describe listings; the pipeline
downloads documents, detects changes, and stores everything."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field


@dataclass
class DocLink:
    url: str
    label: str | None = None
    # Index into Posting.items when the document belongs to one agenda item.
    item_index: int | None = None
    # A hearing agenda whose text lists the agenda items (budget committees post agendas
    # only as PDFs). The pipeline fills Posting.items from it when the scraper gives none.
    agenda: bool = False


@dataclass
class Item:
    title: str
    number: str | None = None
    description: str | None = None


@dataclass
class Posting:
    # Stable within the agency across runs (e.g. the meeting date or agenda URL).
    external_key: str
    title: str
    kind: str = "meeting"  # meeting | opinion | initiative | publication
    # For meetings, the meeting date; for publications, the publication or release date.
    meeting_date: dt.date | None = None
    url: str | None = None
    items: list[Item] = field(default_factory=list)
    documents: list[DocLink] = field(default_factory=list)
    # Listed, but its detail page wasn't re-read this run (an older meeting).
    # A stored posting is left as it is; a new one is stored from the listing.
    partial: bool = False
    # Hearing time (Pacific) and place, when the listing gives them; used by the calendar.
    start_time: dt.time | None = None
    location: str | None = None
    # When the listing gives no date: how many characters at the start of the first document
    # to look in for a printed one ("January 9, 2026" under a report's title). 0 = don't.
    date_from_text: int = 0
    # Set when external_key is only a date ("2026-04-06") plus the order on the page ("-2") for a
    # second hearing that day. The pipeline then finds the stored hearing by what it is
    # (tracker/same_day.py), since the order can change.
    day_key: str | None = None
