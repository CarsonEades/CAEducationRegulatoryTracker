"""Two hearings by one committee on one day keep their own records, whatever the page's order.
Based on Assembly Budget Sub 1's April 6, 2026 page (tests/fixtures/abgt/sub1-april-6.html)."""

import datetime as dt
from itertools import permutations

from tests.conftest import ROOT
from tests.test_pipeline import add_user, mark_succeeded_before
from tracker import pipeline
from tracker.scrapers import get_scraper

URL = "https://abgt.assembly.ca.gov/x"
TODAY = dt.date(2026, 4, 5)
JOINT, REGULAR = "8031", "8029"


def entry(line, *links):
    return f"<p>{line}</p><ul>" + "".join(f'<li><a href="/media/{m}">{t}</a></li>' for t, m in links) + "</ul>"


TK = entry("April 6, 2026 - 9:00 a.m.", ("Hearing Agenda: TK", "1"))
UC = entry("April 6, 2026 - 1:30 p.m.", ("Hearing Agenda: UC", "2"))


def check(conn, fetcher, *entries):
    html = "<main><h2>2026 Agendas</h2>" + "".join(entries) + "</main>"
    scraper = get_scraper("abgt_sub1")
    r = pipeline.run_agency(conn, fetcher, "abgt_sub1", lambda f: scraper.parse(html.encode(), URL, TODAY), TODAY)
    assert r.ok, r.error
    return r


def records(conn):
    """{agenda or None: posting id}"""
    return {u and u.rsplit("/", 1)[1]: i for i, u in conn.execute(
        """select p.id, (select d.url from documents d where d.posting_id = p.id order by d.id limit 1)
           from postings p order by p.id""")}


def test_real_page_in_any_order(conn, fetcher):
    page = (ROOT / "tests/fixtures/abgt/sub1-april-6.html").read_text()
    body = page.split("</h2>", 1)[1].removesuffix("</main>")
    first, second = (e + "</ul>" for e in body.split("</ul>")[:2])
    mark_succeeded_before(conn, "abgt_sub1")
    assert len(check(conn, fetcher, first, second).new) == 2
    before = records(conn)
    assert set(before) == {JOINT, REGULAR}
    r = check(conn, fetcher, second, first)
    assert records(conn) == before and not r.new and not r.updated


def test_second_hearing_listed_above_the_first(conn, fetcher):
    mark_succeeded_before(conn, "abgt_sub1")
    check(conn, fetcher, TK)
    tk = records(conn)["1"]
    conn.execute("insert into posting_notes (posting_id, user_id, body) values (%s, %s, 'about TK')",
                 (tk, add_user(conn)))
    conn.execute("insert into calendar_hearings (posting_id) values (%s)", (tk,))
    r = check(conn, fetcher, UC, TK)
    assert len(r.new) == 1 and not r.updated
    title, = conn.execute("""select p.title from postings p join posting_notes n on n.posting_id = p.id
                             join calendar_hearings c on c.posting_id = p.id""").fetchone()
    assert title.endswith(": TK")
    assert records(conn) == {"1": tk, "2": r.new[0]}


def test_order_and_removal(conn, fetcher):
    mark_succeeded_before(conn, "abgt_sub1")
    third = entry("April 6, 2026", ("Hearing Agenda: CSU", "3"))
    check(conn, fetcher, TK, UC, third)
    before = records(conn)
    for order in permutations([TK, UC, third]):
        r = check(conn, fetcher, *order)
        assert records(conn) == before and not r.new and not r.updated
    r = check(conn, fetcher, UC)  # the others are taken off the page
    assert records(conn) == before and not r.updated
    r = check(conn, fetcher, third, TK, UC)
    assert records(conn) == before and not r.new and not r.updated


def test_only_hearing_that_day_with_a_replaced_agenda_is_a_revision(conn, fetcher):
    mark_succeeded_before(conn, "abgt_sub1")
    check(conn, fetcher, TK)
    r = check(conn, fetcher, entry("April 6, 2026", ("Hearing Agenda: Revised", "9")))
    assert len(r.updated) == 1 and not r.new


def test_replaced_agendas_on_a_two_hearing_day(conn, fetcher):
    mark_succeeded_before(conn, "abgt_sub1")
    check(conn, fetcher, TK, UC)
    before = records(conn)
    # New files at new links, same subject or time: still recognized, though the order changed.
    r = check(conn, fetcher, entry("April 6, 2026 - 1:30 p.m.", ("Hearing Agenda", "22")),
              entry("April 6, 2026", ("Hearing Agenda: TK", "11")))
    assert records(conn) == {"11": before["1"], "22": before["2"]} and not r.new
    # Nothing in common with either: its own record, and the others are left alone.
    r = check(conn, fetcher, entry("April 6, 2026 - 4:00 p.m.", ("Hearing Agenda: Libraries", "33")),
              entry("April 6, 2026", ("Hearing Agenda: TK", "11")))
    assert len(r.new) == 1 and not r.updated
    assert records(conn) == {"11": before["1"], "22": before["2"], "33": r.new[0]}


def test_agenda_posted_after_the_hearing_is_announced(conn, fetcher):
    mark_succeeded_before(conn, "abgt_sub1")
    check(conn, fetcher, entry("April 6, 2026"), UC)
    before = records(conn)
    r = check(conn, fetcher, UC, entry("April 6, 2026", ("Hearing Agenda: TK", "1")))
    assert records(conn) == {"1": before[None], "2": before["2"]} and not r.new


def test_shared_handout_does_not_confuse_them(conn, fetcher):
    mark_succeeded_before(conn, "abgt_sub1")
    share = ("LAO Handout", "5")
    a = entry("April 6, 2026", ("Hearing Agenda: TK", "1"), share)
    b = entry("April 6, 2026", ("Hearing Agenda: UC", "2"), share)
    check(conn, fetcher, a, b)
    before = records(conn)
    r = check(conn, fetcher, b, a)
    assert records(conn) == before and not r.new and not r.updated


def test_cancelled_hearing_keeps_its_record(conn, fetcher):
    mark_succeeded_before(conn, "abgt_sub1")
    check(conn, fetcher, TK, UC)
    before = records(conn)
    r = check(conn, fetcher, UC, entry("April 6, 2026 - 9:00 a.m. - CANCELLED"))
    assert r.updated == [before["1"]] and not r.new
