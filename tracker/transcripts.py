"""Legislative hearing transcripts, from the captions published with the hearing videos.

Both houses run the same system. An archive lists every video, newest first (the Assembly 12
to a page, the Senate 100). Each video's own page has a link to its captions, a WebVTT file on
vod.assembly.ca.gov or vod.senate.ca.gov, and the player's id. Adding
`?time[<player id>]=<seconds>` to that page's address starts the video at that moment (it's
what the player's own "copy URL at current time" does).

Captions usually appear the same evening or the next day, sometimes after the video. So a new
video starts as "pending" and is looked at again until its captions are there.

Loading 2026 is spread over several runs: each reads a few more archive pages and up to
CAPTIONS_PER_RUN captions per house, newest first. Hearings from that first load, and later ones
without a keyword hit, are stored as "already posted", so only hits need review or send email.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import html
import json
import logging
import re
from dataclasses import dataclass
from urllib.parse import quote, urljoin

import psycopg
from bs4 import BeautifulSoup

from tracker.http import BlockedError, Fetcher, FetchError
from tracker.scrapers.common import clean, text

log = logging.getLogger(__name__)

HOUSES = {
    "asm_video": "https://www.assembly.ca.gov/events/past",
    "sen_video": "https://www.senate.ca.gov/media-archive",
}
START = dt.date(2026, 1, 1)      # nothing older is loaded
CAPTIONS_PER_RUN = 50            # per house; two requests each
BACKFILL_PAGES = 8               # more archive pages read per run while loading history
MAX_NEW_PAGES = 20               # a busy day fills several of the Assembly's 12-row pages
LATE_DAYS = 10                   # once a day, look this far back for videos posted late
RECHECK_DAYS = 7                 # captions are sometimes corrected in the first days
GIVE_UP_DAYS = 21                # no captions by then: "missing"
ALERT_DAYS = 45                  # an older hearing's captions turning up isn't news
# The free database holds 500 MB, shared with the other trackers: warn, then stop adding.
WARN_BYTES, STOP_BYTES = 400_000_000, 460_000_000

SEGMENT_CHARS = 3000
OVERLAP_CHARS = 150
CUE = re.compile(r"(?:(\d+):)?(\d\d):(\d\d)[.,]\d+\s+-->")
CAPTION_HREF = re.compile(r"https?://vod\.[a-z]+\.ca\.gov/videos/(?!.*/?thumbnails/)[^\"<>]+\.vtt", re.I)


@dataclass
class Video:
    key: str
    title: str
    date: dt.date
    url: str


@dataclass
class Segment:
    body: str
    own_len: int
    marks: list[int]


# --- reading the sites -----------------------------------------------------

def parse_listing(page: bytes, base: str) -> list[Video]:
    soup = BeautifulSoup(page, "html.parser")
    videos = []
    for row in soup.select("table tr"):
        when = row.find("time")
        cell = row.select_one("td.views-field-title")
        link = next((a for a in row.find_all("a", href=True)
                     if a["href"].startswith("/media/") and "format=audio" not in a["href"]), None)
        if not when or not cell or not link:
            continue
        path = link["href"].split("?")[0]
        videos.append(Video(path.rsplit("/", 1)[-1], html.unescape(text(cell)),
                            dt.date.fromisoformat(when["datetime"][:10]), urljoin(base, path)))
    return videos


def read_listing(fetcher: Fetcher, agency_id: str, page: int) -> list[Video]:
    base = HOUSES[agency_id]
    return parse_listing(fetcher.get(base + (f"?page={page}" if page else "")).content, base)


def parse_video_page(page: bytes) -> tuple[str | None, str | None]:
    """(player id, captions address) from a video's own page."""
    body = page.decode("utf-8", errors="replace")
    player = re.search(r'id="(media-element-\d+)"', body)
    captions = CAPTION_HREF.search(body)
    return (player[1] if player else None,
            quote(html.unescape(captions[0]), safe=":/%") if captions else None)


def parse_vtt(data: bytes) -> list[tuple[int, str]]:
    """(second, line) for each caption."""
    cues: list[tuple[int, str]] = []
    second: int | None = None
    lines: list[str] = []

    def flush() -> None:
        line = clean(html.unescape(re.sub(r"<[^>]+>", "", " ".join(lines)))).replace("\x00", "")
        if second is not None and line and (not cues or cues[-1][1] != line):
            cues.append((second, line))

    for raw in data.decode("utf-8-sig", errors="replace").splitlines():
        m = CUE.match(raw.strip())
        if m:
            flush()
            second, lines = int(m[1] or 0) * 3600 + int(m[2]) * 60 + int(m[3]), []
        elif raw.strip() and second is not None:
            lines.append(raw)
        elif not raw.strip():
            flush()
            lines = []
            second = None
    flush()
    return cues


def segments(cues: list[tuple[int, str]]) -> list[Segment]:
    groups: list[list[tuple[int, str]]] = [[]]
    size = 0
    for cue in cues:
        if size > SEGMENT_CHARS:
            groups.append([])
            size = 0
        groups[-1].append(cue)
        size += len(cue[1]) + 1
    out = []
    for n, group in enumerate(groups):
        marks, length = [], 0
        for second, line in group:
            marks += [length, second]
            length += len(line) + 1
        body = " ".join(line for _, line in group)
        if not body:
            continue
        own = len(body)
        if n + 1 < len(groups):
            following = " ".join(line for _, line in groups[n + 1][:12])[:OVERLAP_CHARS]
            body += " " + following.rsplit(" ", 1)[0]
        out.append(Segment(body, own, marks))
    return out


def watch_url(page_url: str, player_id: str | None, second: int) -> str:
    """The video's page, starting a few seconds before the moment."""
    if not player_id:
        return page_url
    return f"{page_url}?time%5B{player_id}%5D={max(second - 5, 0)}"


# --- storing ---------------------------------------------------------------

def _state(conn, agency_id: str) -> dict:
    row = conn.execute("select value from crawl_state where key = %s",
                       (f"transcripts:{agency_id}",)).fetchone()
    return row[0] if row else {}


def _save_state(conn, agency_id: str, state: dict) -> None:
    conn.execute("""insert into crawl_state (key, value) values (%s, %s)
                    on conflict (key) do update set value = excluded.value, updated_at = now()""",
                 (f"transcripts:{agency_id}", json.dumps(state)))


def _same_name(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def _add_videos(conn, agency_id: str, videos: list[Video]) -> int:
    """Store videos not seen before; returns how many. A joint hearing that's in the other
    house's archive under the same name is kept once."""
    added = 0
    for v in videos:
        if v.date < START:
            continue
        if conn.execute("select 1 from postings where agency_id = %s and external_key = %s",
                        (agency_id, v.key)).fetchone():
            continue
        if "joint" in v.title.lower() and any(
                _same_name(t) == _same_name(v.title) for (t,) in conn.execute(
                    """select p.title from postings p join transcripts t on t.posting_id = p.id
                       where p.agency_id <> %s and p.meeting_date = %s and t.status <> 'missing'""",
                    (agency_id, v.date))):
            continue
        (posting_id,) = conn.execute(
            """insert into postings (agency_id, kind, external_key, title, meeting_date, url,
                 content_hash, is_baseline)
               values (%s, 'meeting', %s, %s, %s, %s, '', true) returning id""",
            (agency_id, v.key, v.title, v.date, v.url)).fetchone()
        conn.execute("insert into transcripts (posting_id) values (%s)", (posting_id,))
        added += 1
    return added


def _read_archive(conn, fetcher, agency_id: str, today: dt.date) -> int:
    """New videos from the front of the archive, plus a few more pages of history until START.
    Returns how many videos the first page listed."""
    state = _state(conn, agency_id)
    daily = state.get("late_check") != today.isoformat()
    first = 0
    for page in range(MAX_NEW_PAGES):
        videos = read_listing(fetcher, agency_id, page)
        if page == 0:
            first = len(videos)
        added = _add_videos(conn, agency_id, videos)
        oldest = min((v.date for v in videos), default=START)
        if not videos or oldest < START or (
                not added and not (daily and oldest >= today - dt.timedelta(days=LATE_DAYS))):
            break
        if not state.get("history_done") and page + 1 >= max(state.get("next_page", 1), 1):
            state["next_page"] = page + 1
            break  # the rest is history, read below at its own pace
    state["late_check"] = today.isoformat()
    if first and not state.get("history_done"):
        for _ in range(BACKFILL_PAGES):
            page = state.get("next_page", 1)
            videos = read_listing(fetcher, agency_id, page)
            _add_videos(conn, agency_id, videos)
            state["next_page"] = page + 1
            if not videos or min(v.date for v in videos) < START:
                state["history_done"] = True
                break
    _save_state(conn, agency_id, state)
    conn.commit()
    return first


def _store_captions(conn, posting_id: int, date: dt.date, data: bytes, sha: str, today: dt.date,
                    history: bool) -> bool:
    """Replace a hearing's transcript and look for keywords. True if it's a new alert."""
    cues = parse_vtt(data)
    conn.execute("delete from transcript_segments where posting_id = %s", (posting_id,))
    for n, s in enumerate(segments(cues)):
        conn.execute("""insert into transcript_segments (posting_id, position, own_len, body, marks)
                        values (%s, %s, %s, %s, %s)""", (posting_id, n, s.own_len, s.body, s.marks))
    conn.execute("""update transcripts set status = 'ready', sha256 = %s, duration_s = %s,
                      checked_at = now(), ready_at = coalesce(ready_at, now())
                    where posting_id = %s""", (sha, cues[-1][0] if cues else None, posting_id))
    conn.execute("update postings set content_hash = %s, last_seen_at = now() where id = %s",
                 (sha, posting_id))
    conn.execute("select rematch(%s, null)", ([posting_id],))
    if history or date < today - dt.timedelta(days=ALERT_DAYS):
        return False
    # The first keyword hit in a recent hearing makes it "New" and puts it in the emails.
    alert = conn.execute(
        """update postings p set is_baseline = false, first_seen_at = now(), last_changed_at = now()
           where p.id = %s and p.is_baseline
             and exists (select 1 from transcript_hits h where h.posting_id = p.id)
           returning id""", (posting_id,)).fetchone()
    if alert:
        conn.execute("insert into posting_events (posting_id, kind, content_hash) values (%s, 'new', %s)",
                     (posting_id, sha))
    return bool(alert)


def run_house(conn: psycopg.Connection, fetcher: Fetcher, agency_id: str, today: dt.date):
    from tracker.pipeline import AgencyResult, EmptyResult, log_requests

    result = AgencyResult(agency_id, ok=True)
    log_start = len(getattr(fetcher, "log", []))
    try:
        listed = _read_archive(conn, fetcher, agency_id, today)
        if not listed:
            raise EmptyResult("found no videos in the archive; the page layout may have changed")
        loaded, errors = _read_captions(conn, fetcher, agency_id, today, result)
        _scan_keywords(conn)
        ready, pending, size = conn.execute(
            """select count(*) filter (where t.status = 'ready'), count(*) filter (where t.status = 'pending'),
                      pg_database_size(current_database())
               from transcripts t join postings p on p.id = t.posting_id where p.agency_id = %s""",
            (agency_id,)).fetchone()
        result.unchanged = ready - len(result.new)
        problems = []
        if errors:
            problems.append(f"{len(errors)} transcript(s) couldn't be read: {errors[0]}")
        if size > WARN_BYTES:
            problems.append(f"the database is {size / 1e6:.0f} MB of the free plan's 500 MB"
                            + ("; no more transcripts are being added" if size > STOP_BYTES else ""))
        conn.execute(
            """update agencies set last_checked_at = now(), last_success_at = now(), last_error = null,
                 consecutive_failures = 0, last_posting_count = %s, last_note = %s where id = %s""",
            (ready, "; ".join(problems) or None, agency_id))
        result.note = "; ".join([f"{loaded} transcripts read, {ready} searchable, {pending} waiting"]
                                + problems)
    except Exception as e:
        conn.rollback()
        log.exception("%s failed", agency_id)
        (result.consecutive_failures,) = conn.execute(
            """update agencies set last_checked_at = now(), last_error = %s,
                 consecutive_failures = consecutive_failures + 1
               where id = %s returning consecutive_failures""",
            (f"{type(e).__name__}: {e}"[:2000], agency_id)).fetchone()
        result.ok, result.error = False, str(e)
    log_requests(conn, fetcher, agency_id, log_start)
    conn.commit()
    return result


def _read_captions(conn, fetcher, agency_id: str, today: dt.date, result) -> tuple[int, list[str]]:
    size = conn.execute("select pg_database_size(current_database())").fetchone()[0]
    if size > STOP_BYTES:
        return 0, []
    # Hearings from before this tracker's first run are history: searchable, but not alerts.
    state = _state(conn, agency_id)
    began = dt.date.fromisoformat(state.setdefault("began", today.isoformat()))
    _save_state(conn, agency_id, state)
    waiting = conn.execute(
        """select p.id, p.url, p.meeting_date, t.status, t.sha256
           from transcripts t join postings p on p.id = t.posting_id
           where p.agency_id = %s and p.meeting_date <= %s and (
             (t.status = 'pending' and (t.checked_at is null or p.meeting_date > %s
                                        or t.checked_at < now() - interval '20 hours'))
             or (t.status = 'ready' and p.meeting_date > %s and t.checked_at < now() - interval '20 hours'))
           order by t.status, p.meeting_date desc, p.id limit %s""",
        (agency_id, today, today - dt.timedelta(days=3), today - dt.timedelta(days=RECHECK_DAYS),
         CAPTIONS_PER_RUN)).fetchall()
    loaded, errors = 0, []
    for posting_id, url, date, status, sha in waiting:
        failed = False
        try:
            player, captions = parse_video_page(fetcher.get(url).content)
            data = fetcher.get(captions).content if captions else b""
        except BlockedError as e:
            errors.append(str(e))
            break  # don't keep asking a site that's refusing
        except FetchError as e:
            player, captions, data = None, None, b""
            if "HTTP 404" not in str(e):  # not there yet is normal
                failed = True
                errors.append(str(e))
        conn.execute("""update transcripts set player_id = coalesce(%s, player_id), attempts = attempts + 1,
                          caption_url = coalesce(%s, caption_url), checked_at = now() where posting_id = %s""",
                     (player, captions, posting_id))
        new_sha = hashlib.sha256(data).hexdigest()
        if parse_vtt(data):
            if new_sha != sha:
                if _store_captions(conn, posting_id, date, data, new_sha, today, history=date < began):
                    result.new.append(posting_id)
                loaded += 1
        # A site error doesn't show that there are no captions, so that video is tried again.
        elif status == "pending" and not failed and date < today - dt.timedelta(days=GIVE_UP_DAYS):
            conn.execute("update transcripts set status = 'missing' where posting_id = %s", (posting_id,))
        conn.commit()
    return loaded, errors


def _scan_keywords(conn) -> None:
    """Match keywords that were too slow to look for when they were added (regular expressions)."""
    for (keyword_id,) in conn.execute("select id from keywords where needs_transcript_scan").fetchall():
        ids = [i for (i,) in conn.execute("select posting_id from transcripts where status = 'ready' order by 1")]
        for n in range(0, len(ids), 100):
            conn.execute("select rematch_transcripts(%s, %s, true)", (ids[n:n + 100], [keyword_id]))
        conn.execute("update keywords set needs_transcript_scan = false where id = %s", (keyword_id,))
        conn.commit()
