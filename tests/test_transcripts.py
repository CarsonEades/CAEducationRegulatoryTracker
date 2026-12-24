"""Hearing transcripts. Fixtures are trimmed from the real archive pages, video pages and a
Senate caption file (tests/fixtures/transcripts/)."""

import datetime as dt
from pathlib import Path

import pytest

from tests.test_notify import set_prefs
from tests.test_pipeline import add_user
from tracker import notify, pipeline, transcripts as tr

FIX = Path(__file__).parent / "fixtures/transcripts"
ASM, SEN = tr.HOUSES["asm_video"], tr.HOUSES["sen_video"]
TODAY = dt.date(2027, 1, 13)


def test_listings_and_video_pages():
    asm = tr.parse_listing((FIX / "asm-listing.html").read_bytes(), ASM)
    assert len(asm) == 12 and asm[0] == tr.Video(
        "assembly-floor-session-20261207", "Assembly Floor Session", dt.date(2026, 12, 7),
        "https://www.assembly.ca.gov/media/assembly-floor-session-20261207")
    sen = tr.parse_listing((FIX / "sen-listing.html").read_bytes(), SEN)
    assert len(sen) == 12 and sen[1].title == "Senate Health Committee"
    assert not any("?" in v.url for v in sen)  # not the audio links
    assert tr.parse_video_page((FIX / "asm-video.html").read_bytes()) == (
        "media-element-8637", "https://vod.assembly.ca.gov/videos/2026/20261027_Privacy_and_Consumer_Protection.vtt")
    assert tr.parse_video_page((FIX / "sen-video.html").read_bytes()) == (
        "media-element-18703", "https://vod.senate.ca.gov/videos/2026/20261021_BudgetSubcmte_5.vtt")
    # Not the video-thumbnail track, and file names can have spaces.
    assert tr.parse_video_page(b'"https://vod.senate.ca.gov/videos/2026/thumbnails/x/masterVTT.vtt"')[1] is None
    assert tr.parse_video_page(b'"https://vod.senate.ca.gov/videos/2026/Sporting Events_2.vtt"')[1].endswith(
        "Sporting%20Events_2.vtt")


def test_captions_and_segments():
    cues = tr.parse_vtt((FIX / "captions.vtt").read_bytes())
    assert cues[0] == (14, "THE SENATE BUDGET SUBCOMMITTEE.")
    assert (5872, "WE ARE ACTIVELY LOOKING FOR A SITE") in cues
    segs = tr.segments(cues)
    assert " ".join(s.body[:s.own_len] for s in segs) == " ".join(line for _, line in cues)
    assert all(s.own_len < len(s.body) for s in segs[:-1]) and segs[-1].own_len == len(segs[-1].body)
    at = {second: s.body[offset:] for s in segs for offset, second in zip(s.marks[::2], s.marks[1::2])}
    assert at[5872].startswith("WE ARE ACTIVELY LOOKING")
    assert tr.parse_vtt(b"WEBVTT\n\n") == [] and tr.parse_vtt(b"<html>nope</html>") == []
    assert tr.parse_vtt(b"WEBVTT\n\n01:05.500 --> 01:06.000\n<c>Q&amp;A</c>\n") == [(65, "Q&A")]


def test_watch_url():
    assert tr.watch_url("https://www.senate.ca.gov/media/x", "media-element-1", 5877) == \
        "https://www.senate.ca.gov/media/x?time%5Bmedia-element-1%5D=5872"
    assert tr.watch_url("https://x", "p", 2).endswith("=0") and tr.watch_url("https://x", None, 9) == "https://x"


# --- a pretend archive ------------------------------------------------------

def vtt(*lines):
    """Lines as (second, words)."""
    out = "WEBVTT\n\n"
    for s, words in lines:
        out += f"{s // 3600:02}:{s // 60 % 60:02}:{s % 60:02}.100 --> 09:00:00.000\n{words}\n\n"
    return out


class Archive:
    """Serves listings, video pages and captions for one house through the fake fetcher."""

    def __init__(self, fetcher, base=ASM):
        self.f, self.base, self.rows = fetcher, base, []
        self.host = base.split("/")[2]

    def add(self, key, title, date, captions=None):
        self.rows.append((key, title, date))
        self.captions(key, captions)
        self.publish()

    def captions(self, key, body):
        vod = f"https://{self.host.replace('www', 'vod')}/videos/2027/{key}.vtt"
        link = f'<a href="{vod}">Captions</a>' if body else ""
        self.f.pages[f"https://{self.host}/media/{key}"] = (f'<div id="media-element-7"></div>{link}', "text/html")
        if body:
            self.f.pages[vod] = (body, "text/vtt")

    def publish(self, per_page=3):
        rows = sorted(self.rows, key=lambda r: r[2], reverse=True)
        for n in range(0, len(rows) + per_page, per_page):
            url = self.base + (f"?page={n // per_page}" if n else "")
            self.f.pages[url] = ("<table>" + "".join(
                f'<tr><td><time datetime="{d}T00:00:00-08:00"></time></td>'
                f'<td class="views-field-title">{t}</td><td><a href="/media/{k}">watch</a></td></tr>'
                for k, t, d in rows[n:n + per_page]) + "</table>", "text/html")


def run(conn, fetcher, agency="asm_video", today=TODAY):
    r, = pipeline.run(conn, fetcher, [agency], today=today)
    assert r.ok, r.error
    return r


def due(conn):
    conn.execute("update transcripts set checked_at = now() - interval '2 days'")
    conn.commit()


CHARTER = vtt((10, "GOOD MORNING."), (60, "THE NEXT ITEM IS CHARTER"), (62, "SCHOOLS AND THEIR FUNDING."),
              (70, "CHARTER SCHOOLS AGAIN."), (200, "A CHARTER BUS ARRIVED."), (400, "MORE ON CHARTER SCHOOL LAW"))


def test_history_loads_quietly_then_new_hits_alert(conn, fetcher, monkeypatch):
    a = Archive(fetcher)
    a.add("old", "Assembly Education Committee", dt.date(2026, 3, 4), CHARTER)
    a.add("before-start", "Assembly Rules Committee", dt.date(2025, 12, 30), CHARTER)
    r = run(conn, fetcher)
    assert not r.new and "1 transcripts read, 1 searchable, 0 waiting" in r.note
    assert conn.execute("select status, matched_keywords, match_count from posting_status").fetchall() == [
        ("baseline", ["charter school"], 3)]
    hits = conn.execute("select start_s from transcript_hits order by 1").fetchall()
    assert hits == [(60,), (400,)]  # 70 is within 30 seconds of the first; the bus isn't a hit

    a.add("new", "Assembly Education Committee", TODAY, CHARTER)
    a.add("dull", "Assembly Rules Committee", TODAY, vtt((5, "NOTHING TO SEE")))
    r = run(conn, fetcher)
    assert len(r.new) == 1
    assert dict(conn.execute("select external_key, status from posting_status").fetchall()) == {
        "old": "baseline", "new": "new", "dull": "baseline"}
    due(conn)
    assert not run(conn, fetcher).new

    sent = []
    monkeypatch.setattr(notify, "send_email", lambda to, subj, body: sent.append(body) or True)
    set_prefs(conn, add_user(conn, "t@example.org"), email_mode="daily", programs=["transcripts"])
    set_prefs(conn, add_user(conn, "e@example.org"), email_mode="daily", programs=["education"])
    assert notify.send_user_alerts(conn, "daily") == 1
    assert "Watch at 0:01:00" in sent[0] and "/media/new?time%5Bmedia-element-7%5D=55" in sent[0]
    assert "THE NEXT ITEM IS CHARTER SCHOOLS" in sent[0] and "Rules" not in sent[0]


def test_captions_that_come_later_or_change(conn, fetcher):
    a = Archive(fetcher)
    a.add("h", "Assembly Education Committee", TODAY, None)
    assert "0 searchable, 1 waiting" in run(conn, fetcher).note
    a.captions("h", vtt((5, "WELCOME")))
    assert not run(conn, fetcher).new  # read on the next run, no keyword
    a.captions("h", CHARTER)  # corrected a day later
    assert not run(conn, fetcher).new  # not looked at again so soon
    due(conn)
    assert len(run(conn, fetcher).new) == 1
    assert conn.execute("select count(*) from transcript_segments").fetchone()[0] == 1


def test_missing_captions_are_given_up_on(conn, fetcher):
    Archive(fetcher).add("h", "Assembly Rules Committee", TODAY - dt.timedelta(days=30), None)
    run(conn, fetcher)
    assert conn.execute("select status from transcripts").fetchone()[0] == "missing"


def test_history_is_spread_over_runs(conn, fetcher, monkeypatch):
    monkeypatch.setattr(tr, "BACKFILL_PAGES", 2)
    monkeypatch.setattr(tr, "CAPTIONS_PER_RUN", 5)
    a = Archive(fetcher)
    for n in range(20):
        a.add(f"h{n}", "Assembly Floor Session", dt.date(2026, 11, 1) - dt.timedelta(days=n), vtt((5, f"DAY {n}")))
    counts = []
    for n in range(4):
        run(conn, fetcher)
        counts.append(conn.execute("select count(*), count(*) filter (where status = 'ready') from transcripts").fetchone())
        a.add(f"n{n}", "Assembly Floor Session", dt.date(2026, 12, 1 + n), vtt((5, "NEW")))  # pages shift
    assert counts[0] == (9, 5) and counts[-1][0] == 23
    assert conn.execute("select count(*) from postings where external_key like 'h%%'").fetchone()[0] == 20


def test_joint_hearing_in_both_archives_is_kept_once(conn, fetcher):
    Archive(fetcher).add("a", "Joint Legislative Audit Committee", TODAY, CHARTER)
    s = Archive(fetcher, SEN)
    s.add("s", "Joint  Legislative Audit Committee", TODAY, CHARTER)
    s.add("s2", "Senate Rules Committee", TODAY, vtt((5, "HELLO")))
    run(conn, fetcher)
    run(conn, fetcher, "sen_video")
    assert {k for (k,) in conn.execute("select external_key from postings")} == {"a", "s2"}


def test_empty_archive_fails_and_full_database_stops(conn, fetcher, monkeypatch):
    fetcher.pages[ASM] = ("<main>new layout</main>", "text/html")
    r, = pipeline.run(conn, fetcher, ["asm_video"], today=TODAY)
    assert not r.ok and "layout" in r.error
    Archive(fetcher).add("h", "Assembly Rules Committee", TODAY, CHARTER)
    monkeypatch.setattr(tr, "STOP_BYTES", 1)
    monkeypatch.setattr(tr, "WARN_BYTES", 1)
    assert "no more transcripts" in run(conn, fetcher).note
    assert conn.execute("select count(*) from transcript_segments").fetchone()[0] == 0


@pytest.fixture
def one_hearing(conn, fetcher):
    # Filler makes the phrase straddle two segments.
    filler = [(n * 2, "WORDS ABOUT THE BUDGET AND THE STATE") for n in range(1, 82)]
    a = Archive(fetcher)
    a.add("h", "Assembly Education Committee", TODAY, vtt(
        *filler, (170, "NONCLASSROOM-BASED"), (172, "PROGRAMS"), (180, "THE SCHOOL"), (300, "PROP 98. AND THE END")))
    a.add("i", "Assembly Rules Committee", dt.date(2026, 5, 1), vtt((9, "THE SCHOOL BOARD")))
    run(conn, fetcher)
    return conn


def search(conn, q, **kw):
    args = "".join(f", {k} => %s" for k in kw)
    return conn.execute(f"select start_s, headline, total_hearings from search_transcripts(%s{args})",
                        (q, *kw.values())).fetchall()


def test_search_finds_the_moment(one_hearing):
    conn = one_hearing
    (at, headline, total), = search(conn, '"the end"')
    assert (at, total) == (300, 1) and "<b>END</b>" in headline
    assert [r[0] for r in search(conn, "nonclassroom programs")] == [170]
    assert len(search(conn, "school")) == 2 and search(conn, "school")[0][2] == 2  # newest hearing first
    assert search(conn, "school")[0][0] == 180
    assert [r[0] for r in search(conn, "school", p_title="Assembly Rules Committee")] == [9]
    assert search(conn, "school", p_agency_id="sen_video") == []
    assert len(search(conn, "school", p_from=dt.date(2026, 6, 1))) == 1
    assert search(conn, "xylophone") == []


def test_phrase_across_segments_found_once(conn, fetcher):
    line = "A" * 60
    cues = [(n, line) for n in range(1, 60)]
    n = next(i for i in range(1, 60) if (i * 61) > tr.SEGMENT_CHARS)
    cues[n - 1] = (n, "ENDS WITH CHARTER")
    cues.insert(n, (n + 1000, "SCHOOLS START"))
    segs = tr.segments(cues[:n] + cues[n:])
    Archive(fetcher).add("h", "Assembly Education Committee", TODAY, vtt(*cues))
    run(conn, fetcher)
    assert len(segs) > 1
    assert conn.execute("select count(*) from transcript_hits").fetchone()[0] == 1
    assert len(search(conn, '"charter schools"')) == 1


def test_keywords_added_later(one_hearing, fetcher):
    conn = one_hearing

    def add(term, kind="word", program="transcripts"):
        return conn.execute("insert into keywords (term, match_type, program) values (%s, %s, %s) returning id",
                            (term, kind, program)).fetchone()[0]

    def hits(k):
        return [s for (s,) in conn.execute("select start_s from transcript_hits where keyword_id = %s order by 1", (k,))]

    assert conn.execute("""select h.start_s from transcript_hits h join keywords k on k.id = h.keyword_id
                           where k.term = 'nonclassroom based'""").fetchone()[0] == 170  # hyphen or space
    assert hits(add("the end", "phrase")) == [300]
    assert hits(add("budget", "word", None)) == []  # "education and budget" keywords stay out
    pattern = add(r"prop\s+9\d", "regex")
    assert hits(pattern) == []  # too slow to do right away; the next check does it
    conn.commit()
    run(conn, fetcher)
    assert hits(pattern) == [300]
    conn.execute("update keywords set active = false where id = %s", (pattern,))
    assert hits(pattern) == []
    counts = dict(conn.execute("select * from keyword_posting_counts()").fetchall())
    assert pattern not in counts and max(counts.values()) == 1
    ready, pending = conn.execute("select ready, pending from transcript_stats()").fetchone()
    assert (ready, pending) == (2, 0)
    assert len(conn.execute("select * from transcript_committees()").fetchall()) == 2


def test_site_error_is_not_taken_for_missing_captions(conn, fetcher):
    from tracker.http import FetchError

    Archive(fetcher).add("h", "Assembly Rules Committee", TODAY - dt.timedelta(days=60), CHARTER)
    real_get = fetcher.get

    def flaky(url):
        if "/media/" in url:
            raise FetchError(f"HTTP 503 for {url}")
        return real_get(url)

    fetcher.get = flaky
    run(conn, fetcher)
    assert conn.execute("select status from transcripts").fetchone()[0] == "pending"
    fetcher.get = real_get
    due(conn)
    run(conn, fetcher)
    assert conn.execute("select status from transcripts").fetchone()[0] == "ready"


def test_keywords_with_numbers_and_punctuation(conn, fetcher):
    Archive(fetcher).add("h", "Assembly Education Committee", TODAY, vtt(
        (5, "THE K-12 BUDGET"), (100, "AB-1234 IS NEXT"), (200, "AB 740 TOO"), (300, "ACME, INC. SPOKE")))
    run(conn, fetcher)
    for term, at in [("K-12", 5), ("K 12", 5), ("AB 1234", 100), ("AB-740", 200), ("Acme, Inc.", 300)]:
        k, = conn.execute("insert into keywords (term, match_type, program) values (%s, 'phrase', 'transcripts') "
                          "returning id", (term,)).fetchone()
        assert conn.execute("select start_s from transcript_hits where keyword_id = %s", (k,)).fetchall() == [(at,)], term
