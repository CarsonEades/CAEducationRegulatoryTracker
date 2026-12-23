"""Fair Political Practices Commission monthly hearings.

The hearings page has a calendar for one year, whose dates link to agendas once they're
posted, and a "View current agenda" button. In December the calendar switches to the new year
with no agendas linked yet, which leaves only the button. Its agenda is dated from the "Event
Details" box on the agenda page.
"""

from __future__ import annotations

import datetime as dt
import re

from bs4 import BeautifulSoup

from tracker.http import Fetcher
from tracker.models import DocLink, Item, Posting
from tracker.scrapers import register
from tracker.scrapers.base import Scraper
from tracker.scrapers.common import clean, is_document, long_date, needs_details, parse_long_date, text

LISTING = "https://www.fppc.ca.gov/about-fppc/commission-hearings/"
# "Type Commission Hearing Date Thursday, December 03, 2026 Time 10:00 AM"
EVENT_DATE = re.compile(r"\bDate\s+(?:\w+day,\s+)?(\w+\s+\d{1,2},\s+\d{4})\s+Time\b")
ITEM_START = re.compile(r"^(\d+)\.\s+(.*)$", re.S)


@register
class FPPC(Scraper):
    agency_id = "fppc"

    def fetch(self, fetcher: Fetcher, today: dt.date | None = None) -> list[Posting]:
        today = today or dt.date.today()
        postings = []
        for url, label in self.parse_listing(fetcher.get(LISTING).content):
            page: bytes | None = None
            past = False
            if not label:  # only the "current agenda" button links it
                page = fetcher.get(url).content
                date = self.agenda_date(page)
                if date is None:
                    self.warnings.append(f"couldn't find the hearing date on {url}")
                    continue
                label = long_date(date)
                past = date < today
            p = Posting(
                # e.g. "2026/oct-2026-agenda"
                external_key="/".join(url.rstrip("/").lower().rsplit("/", 2)[-2:]),
                title=f"Commission Hearing - {label}",
                meeting_date=parse_long_date(label),
                url=url,
            )
            if needs_details(p.meeting_date, today):
                p.items, p.documents = self.parse_agenda(page or fetcher.get(url).content, url)
                # A hearing that's over and off the calendar: leave it as stored, if it is.
                p.partial = past
            else:
                p.partial = True
            postings.append(p)
        return postings

    def parse_listing(self, html: bytes) -> list[tuple[str, str]]:
        """(agenda URL, date label) for each hearing with a posted agenda. The label is empty for
        a current agenda that the calendar doesn't link."""
        soup = BeautifulSoup(html, "html.parser")
        main = soup.find("main") or soup
        out: dict[str, str] = {}
        for a in main.find_all("a", href=True):
            if "/events/commission-hearings/" not in a["href"]:
                continue
            url = self.absolute(LISTING, a["href"])
            label = text(a)
            if parse_long_date(label):
                out[url] = label
            else:
                out.setdefault(url, "")  # "View current agenda": dated by its own link if listed
        return list(out.items())

    @staticmethod
    def agenda_date(html: bytes) -> dt.date | None:
        soup = BeautifulSoup(html, "html.parser")
        m = EVENT_DATE.search(text(soup.find("main") or soup))
        return parse_long_date(m[1]) if m else None

    def parse_agenda(self, html: bytes, url: str) -> tuple[list[Item], list[DocLink]]:
        soup = BeautifulSoup(html, "html.parser")
        items: list[Item] = []
        docs: list[DocLink] = []
        seen: set[str] = set()
        for block in soup.select("main .rich-text"):
            for el in block.find_all(["h2", "h3", "p", "ul"], recursive=False):
                if el.name == "ul":
                    for a in el.find_all("a", href=True):
                        if is_document(a["href"]):
                            docs.append(DocLink(self.absolute(url, a["href"]), text(a) or None,
                                                item_index=len(items) - 1 if items else None))
                    continue
                m = ITEM_START.match(text(el))
                if not m:
                    continue
                number, rest = m[1], clean(m[2])
                if number in seen:
                    # The section heading came first; this paragraph is the item itself.
                    if items and items[-1].number == number and el.name == "p":
                        items[-1].description = rest
                    continue
                seen.add(number)
                if el.name == "p":
                    title, description = _split_first_sentence(rest)
                else:
                    title, description = rest, ""
                items.append(Item(title=title, number=number, description=description or None))
        return items, docs


def _split_first_sentence(s: str) -> tuple[str, str]:
    """Title is everything before "Staff:", or else the first sentence. A period
    after "No" ("FPPC Case No. 20/945") doesn't end a sentence."""
    if " Staff:" in s:
        title, _, rest = s.partition(" Staff:")
        return title.strip(), "Staff:" + rest
    m = re.match(r"(.+?(?<!\bNo)\.)\s+(.*)$", s, re.S)
    return (m[1], m[2]) if m else (s, "")
