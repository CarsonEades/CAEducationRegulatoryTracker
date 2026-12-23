"""Legislative Analyst's Office: the budget index page (lao.ca.gov/Budget) and the
education policy area's publication list. One publication per LAO product; its HTML page (or
PDF, for handouts) is downloaded so the full text is searched.

The budget page lists some groups without a date: "California Spending Plan (Series)", "The May
Revision: LAO Analyses (Various)". Each links to a page of its own, which is read too; entries
there without a date get it from the publication itself (Posting.date_from_text)."""

from __future__ import annotations

import datetime as dt
import re

from bs4 import BeautifulSoup

from tracker.agencies import BY_ID
from tracker.http import Fetcher, FetchError
from tracker.models import DocLink, Item, Posting
from tracker.scrapers import register
from tracker.scrapers.base import Scraper
from tracker.scrapers.common import clean, parse_long_date, text

BASE = "https://www.lao.ca.gov"
PUBLICATION = re.compile(r"/Publications/(?:Detail|Report)/(\d+)", re.I)
# Handouts are often linked straight to a PDF: /handouts/education/2026/<name>.pdf
FILE = re.compile(r"(?:^|/)(?:handouts|reports|letters)/.*?([^/]+)\.(?:pdf|aspx|html?)$", re.I)
# The economy and tax blog: /LAOEconTax/Article/Detail/859
ARTICLE = re.compile(r"/LAOEconTax/Article/Detail/(\d+)", re.I)
SERIES = re.compile(r"\((?:series|various)\)\s*$", re.I)
# How far into a publication's page to look for its date (the page's menus come first).
DATE_WITHIN = 3000
SHORT_DATE = re.compile(r"\((\d{1,2})/(\d{1,2})/(\d{2,4})\)")
# Only publications from about the last year are listed; the pages go back decades.
HISTORY_DAYS = 365


def _short_date(s: str) -> dt.date | None:
    m = SHORT_DATE.search(s)
    if not m:
        return None
    year = int(m[3]) + (2000 if len(m[3]) == 2 else 0)
    try:
        return dt.date(year, int(m[1]), int(m[2]))
    except ValueError:
        return None


def _pub_id(href: str) -> str | None:
    if m := ARTICLE.search(href):
        return f"econtax-{m[1]}"
    m = PUBLICATION.search(href) or FILE.search(href)
    return m[1] if m else None


def _plain(s: str) -> str:
    return s.replace("’", "'").lower()


def _recent(date: dt.date | None, today: dt.date) -> bool:
    return date is not None and date >= today - dt.timedelta(days=HISTORY_DAYS)


@register
class LAOBudget(Scraper):
    """The current budget year's index: publications listed under subject headings,
    each with a short date: "Overview of the Governor's Budget (1/12/26)"."""
    agency_id = "lao_budget"

    def fetch(self, fetcher: Fetcher, today: dt.date | None = None) -> list[Posting]:
        today = today or dt.date.today()
        html = fetcher.get(BY_ID[self.agency_id].url).content
        postings = self.parse(html, today)
        seen = {p.external_key for p in postings}
        for name, url in self.series(html):
            try:
                found = self.parse(fetcher.get(url).content, today, series=name)
            except FetchError as e:  # one group failing shouldn't hide the rest
                self.warnings.append(f"{name}: {e}")
                continue
            postings += [p for p in found if p.external_key not in seen]
            seen |= {p.external_key for p in found}
        return postings

    def series(self, html: bytes) -> list[tuple[str, str]]:
        """Undated groups on the budget page: (name, address of the group's own page)."""
        soup = BeautifulSoup(html, "html.parser")
        out = []
        for li in (soup.find("main") or soup).find_all("li"):
            a = li.find("a", href=True)
            if a and "subjectarea=" in a["href"].lower() and SERIES.search(text(li)):
                out.append((text(a), self.absolute(BASE, a["href"])))
        return out

    def parse(self, html: bytes, today: dt.date, series: str | None = None) -> list[Posting]:
        """The publications on the budget page, or on the page of one of its series."""
        soup = BeautifulSoup(html, "html.parser")
        root = soup.find("main") or soup
        postings: dict[str, Posting] = {}
        if series:
            return self._parse_series(root, series, today)
        for li in root.find_all("li"):
            a = li.find("a", href=True)
            pub_id = _pub_id(a["href"]) if a else None
            if not pub_id or pub_id in postings:
                continue
            own = clean(" ".join(li.find_all(string=True, recursive=False)) + " "
                        + " ".join(text(e) for e in li.find_all("em", recursive=False)))
            date = _short_date(own)
            if not _recent(date, today):
                continue
            heading = li.find_previous(["h2", "h3", "h4"])
            url = self.absolute(BASE, a["href"])
            postings[pub_id] = Posting(
                external_key=pub_id,
                title=text(a),
                kind="publication",
                meeting_date=date,
                url=url,
                items=[Item(title=text(heading))] if heading and text(heading) else [],
                documents=[DocLink(url, "LAO publication")],
            )
        return list(postings.values())

    def _parse_series(self, root, series: str, today: dt.date) -> list[Posting]:
        postings: dict[str, Posting] = {}
        for a in root.find_all("a", href=True):
            pub_id = _pub_id(a["href"].split("#")[0])
            name = text(a)
            if not pub_id or pub_id in postings or not name or "#" in a["href"]:
                continue
            date = _short_date(text(a.parent))
            if date and not _recent(date, today):
                continue
            url = self.absolute(BASE, a["href"])
            postings[pub_id] = Posting(
                external_key=pub_id,
                # "Health" alone doesn't say what it is.
                title=name if date or _plain(name) == _plain(series) else f"{series}: {name}",
                kind="publication",
                meeting_date=date,
                url=url,
                items=[Item(title=series)],
                documents=[DocLink(url, "LAO publication")],
                date_from_text=0 if date else DATE_WITHIN,
            )
        return list(postings.values())


@register
class LAOEducation(Scraper):
    """The education policy area's publication list: type, title, formats, date and a
    one-sentence description per publication."""
    agency_id = "lao_education"

    def fetch(self, fetcher: Fetcher, today: dt.date | None = None) -> list[Posting]:
        return self.parse(fetcher.get(BY_ID[self.agency_id].url).content, today or dt.date.today())

    def parse(self, html: bytes, today: dt.date) -> list[Posting]:
        soup = BeautifulSoup(html, "html.parser")
        postings: dict[str, Posting] = {}
        for body in soup.select("div.media-body"):
            links = [a for a in body.find_all("a", href=True) if _pub_id(a["href"])]
            title = text(body.find(["h4", "h3"]))
            if not links or not title:
                continue
            # The publication number if any format's link has it (a PDF link listed first doesn't).
            numbered = [m[1] for link in links if (m := PUBLICATION.search(link["href"]))]
            pub_id = numbered[0] if numbered else _pub_id(links[0]["href"])
            p = body.find("p")
            summary = text(p)
            date = parse_long_date(summary.split(" - ", 1)[0], today) if summary else None
            if pub_id in postings or not _recent(date, today):
                continue
            description = clean(summary.split(" - ", 1)[1]) if " - " in summary else None
            kind = text(body.find("small"))
            # Prefer the HTML version for searching; PDFs are linked too.
            html_link = next((a for a in links if text(a).upper() == "HTML"), links[0])
            url = self.absolute(BASE, html_link["href"])
            postings[pub_id] = Posting(
                external_key=pub_id,
                title=title,
                kind="publication",
                meeting_date=date,
                url=url,
                items=[Item(title=description or title, number=kind or None)],
                documents=[DocLink(url, f"LAO {kind.lower() if kind else 'publication'}")],
            )
        return list(postings.values())
