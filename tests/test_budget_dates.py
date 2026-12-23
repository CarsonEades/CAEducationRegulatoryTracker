"""Hearing and publication dates that listings leave out or word unusually, and agenda layouts
added in December 2026. The cases are real ones from the committee, DOF and LAO sites."""

import datetime as dt
from pathlib import Path

from tests.test_budget_scrapers import FIX, parse
from tests.test_pipeline import add_user, mark_succeeded_before
from tracker import pipeline
from tracker.agenda import split_agenda
from tracker.models import DocLink, Posting
from tracker.scrapers.common import printed_date
from tracker.scrapers.lao import LAOBudget
from tracker.scrapers.legislature import is_agenda, parse_hearings, resolve_date

DEC = dt.date(2026, 12, 23)
MIGRATION = Path(__file__).parent.parent / "supabase/migrations/20261223000001_agenda_items_and_dates.sql"


def page(body: str) -> bytes:
    return f"<main><article><div class='text-long'>{body}</div></article></main>".encode()


def test_yearless_past_hearings_stay_in_the_past():
    # In December, May 28, 2027 is closer than May 28, 2026.
    for today in (dt.date(2026, 11, 13), DEC, dt.date(2027, 4, 1)):
        _, ps = parse("sbud_sub1", "sbud/sub1-agendas.html", today)
        assert {"2026-05-20", "2026-05-21", "2026-05-28"} <= set(ps)
        assert not [k for k in ps if k.startswith("2027")]


def test_resolve_date():
    assert resolve_date("May", 28, None, DEC, "Thursday") == dt.date(2026, 5, 28)
    assert resolve_date("March", 3, None, DEC, "Wednesday") == dt.date(2027, 3, 3)  # upcoming
    assert resolve_date("May", 28, None, DEC, past=True) == dt.date(2026, 5, 28)
    assert resolve_date("January", 12, None, DEC) == dt.date(2027, 1, 12)
    assert resolve_date("May", 28, 2025, DEC, "Thursday") == dt.date(2025, 5, 28)  # a year given wins


def test_date_after_other_words_and_second_line_details():
    _, ps = parse("sbud_sub5", "sbud/sub5-agendas.html", DEC)
    oct21 = ps["2026-10-21"]  # "Informational Hearing - Wednesday, October 21, 2026 at 1:00 p.m. - ..."
    assert oct21.title == "October 21, 2026 hearing: Informational Hearing"
    assert oct21.start_time == dt.time(13) and oct21.location.startswith("Compton Courthouse")
    assert [(d.label, d.agenda) for d in oct21.documents] == [("Hearing Agenda", True), ("LAO Handout", False)]
    assert ps["2026-09-23"].title.endswith("(cancelled)") and not ps["2026-09-23"].documents

    h, = parse_hearings(page(
        "<h3>Past Agendas:</h3><p><b>Monday, April 6, 2026</b></p><p>Joint Hearing - Sub 3 and Sub 1 "
        "- 2:30 p.m. or Upon Adjournment - State Capitol, room 127</p>"
        "<ul><li><a href='/media/1'>Hearing Agenda</a></li></ul>"), "https://x.gov/", DEC)
    assert (h.subject, h.start_time, h.location) == (
        "Joint Hearing - Sub 3 and Sub 1", dt.time(14, 30), "State Capitol, room 127")


def test_dates_in_ordinary_text_are_not_hearings():
    assert parse_hearings(page("<p>Requests are due by Friday, March 5, 2027.</p>"), "https://x.gov/", DEC) == []


def test_links_without_a_date_are_reported():
    unplaced: list[str] = []
    hs = parse_hearings(page(
        "<h3>Next Hearing:</h3><p><a href='/media/1'>Hearing Agenda</a></p>"
        "<h2>2026 Agendas</h2><p>September 2026 Hearing</p><ul><li><a href='/media/2'>Agenda</a></li></ul>"
        "<h3>Reports:</h3><p><a href='/media/3'>Overview of the Budget</a></p>"), "https://x.gov/", DEC, unplaced)
    assert hs == [] and unplaced == ["Hearing Agenda", "September 2026 Hearing: Agenda"]


def test_split_link_labels_are_joined():
    h, = parse_hearings(page("<h2>2026 Agendas</h2><li><a href='/media/8047'>A</a>"
                             "<a href='/media/8048'>pril 15 - Sub 2 Agenda: on DDS</a></li>"),
                        "https://x.gov/", DEC)
    assert h.date == dt.date(2026, 4, 15)
    assert h.links == [("April 15 - Sub 2 Agenda: on DDS", "https://x.gov/media/8048")]


def test_is_agenda():
    assert is_agenda("Hearing Agenda - Part A") and is_agenda("June 11 Agenda [pdf]")
    assert not is_agenda("LAO Report on Proposal to Streamline Housing (Agenda Item One)")


def test_lao_series_and_blog_posts():
    may = {p.external_key: p for p in LAOBudget().parse(
        (FIX / "lao/may-revision.html").read_bytes(), DEC, series="The May Revision: LAO Analyses")}
    assert set(may) == {"5187", "econtax-859", "econtax-860", "MR-Prop98-Estimates-and-K14-Spending-Plan-051926"}
    assert may["econtax-859"].meeting_date == dt.date(2026, 5, 16)
    plan = {p.external_key: p for p in LAOBudget().parse(
        (FIX / "lao/spending-plan.html").read_bytes(), DEC, series="California Spending Plan")}
    assert len(plan) == 11  # sections of one report ("#cannabis-control") aren't separate
    assert plan["5210"].title == "California Spending Plan: Health"
    assert plan["5210"].meeting_date is None and plan["5210"].date_from_text
    assert [n for n, _ in LAOBudget().series((FIX / "lao/budget.html").read_bytes())] == [
        "California’s Fiscal Outlook", "The May Revision: LAO Analyses", "California Spending Plan"]


def test_printed_date():
    assert printed_date("HIGHLIGHTS\nJANUARY 9, 2026\nJESSE GABRIEL", 400, DEC) == dt.date(2026, 1, 9)
    assert printed_date("x" * 500 + "May 14, 2026", 400, DEC) is None
    assert printed_date("available until June 30, 2029", 400, DEC) is None
    assert printed_date("November 2026", 400, DEC) is None  # no day: don't guess
    assert printed_date(None, 400, DEC) is None


def numbers(text):
    return [(i.number, i.title) for i in split_agenda(text)]


def test_agenda_layouts():
    assert numbers("ITEMS TO BE HEARD\nItem Description Page\n2240 Department of Housing and Community Development\n"
                   "Issue 1\nHomeless Housing, Assistance and Prevention (HHAP) Program 2\nFunding Accountability\n"
                   "Subcommittee No. 7") == [
        ("2240 · Issue 1", "Homeless Housing, Assistance and Prevention (HHAP) Program Funding Accountability")]
    assert numbers("6100 California Department of Education\n5180 California Department of Social Services\n"
                   "Issue\nImpacts of Child Care Funding Withholding 2\nSubcommittee No. 7") == [
        ("Issue", "Impacts of Child Care Funding Withholding")]
    assert numbers("1021 O Street, Room 2100\nPART B\n1111 Bureau of Private Postsecondary Education\n"
                   "6120 California State Library\nPublic Comment") == [
        ("1111", "Bureau of Private Postsecondary Education"), ("6120", "California State Library")]
    assert numbers("Department Page\n0250 Judicial Branch 1\n0820 Department of Justice 7\nPublic Comment") == [
        ("0250", "Judicial Branch"), ("0820", "Department of Justice")]
    bills = split_agenda("1) AB 111 Gabriel Budget Act of 2026\n3) AB 126 Committee on Budget Education\n"
                         "10)AB 182 Pellerin and Wiener Statewide General Election\nBill No: AB 111\n"
                         "AB 999 Someone Not on the list")
    assert [(i.number, i.title, i.description) for i in bills] == [
        ("AB 111", "Budget Act of 2026", "Author: Gabriel"),
        ("AB 126", "Education", "Author: Committee on Budget"),
        ("AB 182", "Statewide General Election", "Author: Pellerin and Wiener")]
    assert numbers("Panel 1: Overview of State Requirements\n• Someone\nPanel 2: Local Perspectives") == [
        ("Panel 1", "Overview of State Requirements"), ("Panel 2", "Local Perspectives")]


AGENDA = "0250 Judicial Branch 1\n0820 Department of Justice 7\nPublic Comment\ncharter schools"


def hearing(text_url="https://sbud.senate.ca.gov/media/1", **kw):
    return Posting(external_key="2026-05-28", title="May 28, 2026 hearing", meeting_date=dt.date(2026, 5, 28),
                   documents=[DocLink(text_url, "Hearing Agenda", agenda=True)], partial=True, **kw)


def test_stored_agendas_are_read_again_quietly(conn, fetcher, monkeypatch):
    fetcher.pages["https://sbud.senate.ca.gov/media/1"] = (AGENDA, "text/plain")
    monkeypatch.setattr(pipeline, "split_agenda", lambda t: [])  # the old rules found nothing
    pipeline.run_agency(conn, fetcher, "sbud_sub5", lambda f: [hearing()], DEC)
    pid = conn.execute("update postings set items_version = 1, is_baseline = false returning id").fetchone()[0]
    conn.execute("insert into reviews (posting_id, user_id) values (%s, %s)", (pid, add_user(conn)))
    conn.commit()
    monkeypatch.undo()
    fetcher.requests.clear()
    p = hearing()
    p.title += ": Part B"  # the title is read better too
    r = pipeline.run_agency(conn, fetcher, "sbud_sub5", lambda f: [p], DEC)
    assert r.unchanged == 1 and fetcher.requests == []
    assert conn.execute("select number from items order by position").fetchall() == [("0250",), ("0820",)]
    assert conn.execute("select status, title from posting_status").fetchone() == (
        "reviewed", "May 28, 2026 hearing: Part B")
    assert conn.execute("select count(*) from posting_versions").fetchone()[0] == 1
    assert len(conn.execute("select snapshot from posting_versions").fetchone()[0]["items"]) == 2
    # Once is enough.
    monkeypatch.setattr(pipeline, "split_agenda", lambda t: 1 / 0)
    assert pipeline.run_agency(conn, fetcher, "sbud_sub5", lambda f: [hearing()], DEC).unchanged == 1


def test_real_agenda_change_still_flags_while_rereading(conn, fetcher, monkeypatch):
    url = "https://sbud.senate.ca.gov/media/1"
    fetcher.pages[url] = (AGENDA, "text/plain")
    mark_succeeded_before(conn, "sbud_sub5")
    monkeypatch.setattr(pipeline, "DOC_RECHECK_HOURS", 0)
    soon = dict(meeting_date=dt.date(2026, 12, 29), partial=False)
    p = hearing()
    p.__dict__.update(soon)
    pipeline.run_agency(conn, fetcher, "sbud_sub5", lambda f: [p], DEC)
    conn.execute("update postings set items_version = 1")
    fetcher.pages[url] = ("0250 Judicial Branch 1\n8140 State Public Defender 7", "text/plain")
    p = hearing()
    p.__dict__.update(soon)
    assert len(pipeline.run_agency(conn, fetcher, "sbud_sub5", lambda f: [p], DEC).updated) == 1


def test_undated_publication_takes_its_printed_date(conn, fetcher):
    url = "https://abgt.assembly.ca.gov/media/7938"

    def report(within):
        return Posting(external_key="media-7938", title="Highlights", kind="publication", url=url,
                       documents=[DocLink(url, "Highlights")], date_from_text=within)

    fetcher.pages[url] = ("HIGHLIGHTS\nJANUARY 9, 2026\n", "text/plain")
    pipeline.run_agency(conn, fetcher, "abgt_reports", lambda f: [report(0)], DEC)  # stored undated before
    date = lambda: conn.execute("select meeting_date, status from posting_status").fetchone()  # noqa: E731
    assert date() == (None, "baseline")
    for _ in range(2):
        assert pipeline.run_agency(conn, fetcher, "abgt_reports", lambda f: [report(400)], DEC).unchanged == 1
        assert date() == (dt.date(2026, 1, 9), "baseline")


def test_migration_removes_wrong_year_copies(conn):
    def add(agency, key):
        return conn.execute("""insert into postings (agency_id, external_key, title, meeting_date, content_hash)
                               values (%s, %s, 'h', %s, 'x') returning id""", (agency, key, key)).fetchone()[0]

    real, wrong = add("sbud_sub1", "2026-05-28"), add("sbud_sub1", "2027-05-28")
    alone, other = add("sbud_sub2", "2027-05-21"), add("sbud_sub3", "2027-05-28")
    uid = add_user(conn)
    conn.execute("insert into reviews (posting_id, user_id) values (%s, %s)", (wrong, uid))
    conn.execute("insert into posting_notes (posting_id, user_id, body) values (%s, %s, 'n')", (wrong, uid))
    conn.execute("insert into calendar_hearings (posting_id) values (%s)", (wrong,))
    conn.commit()
    conn.execute(MIGRATION.read_text().split("default 1;", 1)[1])
    conn.commit()
    assert {i for (i,) in conn.execute("select id from postings")} == {real, alone, other}
    for table in ("reviews", "posting_notes", "calendar_hearings"):
        assert conn.execute(f"select posting_id from {table}").fetchall() == [(real,)]
