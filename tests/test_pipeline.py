import datetime as dt

from tracker import pipeline
from tracker.models import DocLink, Item, Posting

TODAY = dt.date(2026, 10, 30)
AGENDA_URL = "https://www.cde.ca.gov/be/ag/ag/nov2026.asp"
REPORT_URL = "https://www.cde.ca.gov/be/ag/ag/item05.pdf"


def nov_meeting(**overrides):
    p = Posting(
        external_key="2026-11-05",
        title="November 5-6, 2026 State Board Meeting",
        meeting_date=dt.date(2026, 11, 5),
        url=AGENDA_URL,
        items=[
            Item("Approval of minutes", number="1"),
            Item("Appeal of a petition denial", number="5",
                 description="Hearing on the Acme Academy appeal."),
        ],
        documents=[DocLink(REPORT_URL, "Item 5 staff report", item_index=1)],
    )
    for k, v in overrides.items():
        setattr(p, k, v)
    return p


def run_once(conn, fetcher, postings, agency="sbe", today=TODAY):
    return pipeline.run_agency(conn, fetcher, agency, lambda f: postings, today)


def status(conn, posting_id):
    return conn.execute("select status from posting_status where id = %s",
                        (posting_id,)).fetchone()[0]


def add_user(conn, email="a@example.org"):
    return conn.execute("insert into auth.users (email) values (%s) returning id",
                        (email,)).fetchone()[0]


def mark_succeeded_before(conn, agency="sbe"):
    conn.execute("update agencies set last_success_at = now() - interval '1 day' where id = %s",
                 (agency,))


def test_new_posting_is_stored_matched_and_flagged(conn, fetcher):
    mark_succeeded_before(conn)
    fetcher.pages[REPORT_URL] = ("<html><body><main>The charter school appeal under SB 740."
                                 "</main></body></html>", "text/html")
    r = run_once(conn, fetcher, [nov_meeting()])
    assert r.ok and len(r.new) == 1
    pid = r.new[0]
    assert status(conn, pid) == "new"
    rows = conn.execute(
        """select k.term, m.source from matches m join keywords k on k.id = m.keyword_id
           where m.posting_id = %s""", (pid,)).fetchall()
    assert set(rows) == {("SB 740", "document"), ("charter", "document")}
    assert conn.execute("select count(*) from posting_events where posting_id = %s",
                        (pid,)).fetchone()[0] == 1


def test_unchanged_rerun_creates_no_event(conn, fetcher):
    mark_succeeded_before(conn)
    fetcher.pages[REPORT_URL] = ("report v1", "text/plain")
    run_once(conn, fetcher, [nov_meeting()])
    r = run_once(conn, fetcher, [nov_meeting()])
    assert r.unchanged == 1 and not r.new and not r.updated
    assert conn.execute("select count(*) from posting_events").fetchone()[0] == 1


def test_review_then_revised_document_shows_updated(conn, fetcher, monkeypatch):
    monkeypatch.setattr(pipeline, "DOC_RECHECK_HOURS", 0)
    mark_succeeded_before(conn)
    fetcher.pages[REPORT_URL] = ("report v1", "text/plain")
    pid = run_once(conn, fetcher, [nov_meeting()]).new[0]
    uid = add_user(conn)
    conn.execute("insert into reviews (posting_id, user_id) values (%s, %s)", (pid, uid))
    conn.commit()
    assert status(conn, pid) == "reviewed"
    who = conn.execute("select last_reviewed_by_email from posting_status where id = %s",
                       (pid,)).fetchone()[0]
    assert who == "a@example.org"

    fetcher.pages[REPORT_URL] = ("report v2 adds a charter item", "text/plain")
    r = run_once(conn, fetcher, [nov_meeting()])
    assert r.updated == [pid]
    assert status(conn, pid) == "updated"
    assert conn.execute("select matched_keywords from posting_status where id = %s",
                        (pid,)).fetchone()[0] == ["charter"]


def test_new_agenda_item_is_an_update(conn, fetcher):
    mark_succeeded_before(conn)
    pid = run_once(conn, fetcher, [nov_meeting(documents=[])]).new[0]
    more = nov_meeting(documents=[])
    more.items.append(Item("Charter revocation hearing", number="12"))
    r = run_once(conn, fetcher, [more])
    assert r.updated == [pid]
    assert conn.execute("select count(*) from items where posting_id = %s",
                        (pid,)).fetchone()[0] == 3
    assert conn.execute("select count(*) from matches where posting_id = %s and source = 'item'",
                        (pid,)).fetchone()[0] == 1


def test_first_run_baselines_past_meetings_but_not_upcoming(conn, fetcher):
    past = nov_meeting(external_key="2026-09-10", meeting_date=dt.date(2026, 9, 10),
                       title="September meeting", documents=[])
    upcoming = nov_meeting(documents=[])
    r = run_once(conn, fetcher, [past, upcoming])
    assert len(r.new) == 1  # only the upcoming meeting is announced
    by_title = dict(conn.execute("select title, status from posting_status").fetchall())
    assert by_title == {"September meeting": "baseline", upcoming.title: "new"}
    assert conn.execute("select count(*) from posting_events").fetchone()[0] == 1


def test_document_fetch_failure_keeps_last_good_copy(conn, fetcher, monkeypatch):
    monkeypatch.setattr(pipeline, "DOC_RECHECK_HOURS", 0)
    mark_succeeded_before(conn)
    fetcher.pages[REPORT_URL] = ("charter report", "text/plain")
    pid = run_once(conn, fetcher, [nov_meeting()]).new[0]
    del fetcher.pages[REPORT_URL]
    r = run_once(conn, fetcher, [nov_meeting()])
    assert r.unchanged == 1
    text, err = conn.execute("select text, fetch_error from documents where posting_id = %s",
                             (pid,)).fetchone()
    assert text == "charter report" and "404" in err


def test_recent_documents_are_not_rechecked_every_run(conn, fetcher):
    mark_succeeded_before(conn)
    fetcher.pages[REPORT_URL] = ("v1", "text/plain")
    other = "https://www.cde.ca.gov/be/ag/ag/item06.pdf"
    run_once(conn, fetcher, [nov_meeting()])
    fetcher.requests.clear()
    fetcher.pages[other] = ("item six", "text/plain")
    p = nov_meeting()
    p.documents.append(DocLink(other, "Item 6"))
    r = run_once(conn, fetcher, [p])
    assert fetcher.requests == [other]  # only the new link is downloaded
    assert len(r.updated) == 1
    conn.execute("update documents set fetched_at = now() - interval '13 hours'")
    fetcher.requests.clear()
    run_once(conn, fetcher, [p])
    assert sorted(fetcher.requests) == sorted([REPORT_URL, other])


def test_old_meetings_do_not_redownload_documents(conn, fetcher):
    mark_succeeded_before(conn)
    old = nov_meeting(external_key="2026-01-08", meeting_date=dt.date(2026, 1, 8))
    fetcher.pages[REPORT_URL] = ("v1", "text/plain")
    run_once(conn, fetcher, [old])
    fetcher.requests.clear()
    run_once(conn, fetcher, [old])
    assert fetcher.requests == []


def test_new_keyword_searches_existing_postings_with_agency_scope(conn, fetcher):
    mark_succeeded_before(conn)
    mark_succeeded_before(conn, "calpers")
    run_once(conn, fetcher, [nov_meeting(documents=[])])
    run_once(conn, fetcher, [nov_meeting(documents=[], external_key="x")], agency="calpers")
    conn.execute("insert into keywords (term, match_type, agency_id) values ('Acme', 'word', 'sbe')")
    rows = conn.execute(
        """select p.agency_id from matches m join keywords k on k.id = m.keyword_id
           join postings p on p.id = m.posting_id where k.term = 'Acme'""").fetchall()
    assert rows == [("sbe",)]


def test_scraper_errors_and_empty_pages_count_as_failures(conn, fetcher):
    def boom(f):
        raise RuntimeError("layout changed")

    r = pipeline.run_agency(conn, fetcher, "sbe", boom, TODAY)
    assert not r.ok and r.consecutive_failures == 1
    conn.execute("update agencies set last_posting_count = 4, consecutive_failures = 0 "
                 "where id = 'sbe'")
    r = run_once(conn, fetcher, [])
    assert not r.ok and "found no postings" in r.error
    run_once(conn, fetcher, [nov_meeting(documents=[])])
    assert conn.execute("select consecutive_failures, last_error from agencies where id = 'sbe'"
                        ).fetchone() == (0, None)


def test_full_text_search(conn, fetcher):
    mark_succeeded_before(conn)
    fetcher.pages[REPORT_URL] = ("Facilities funding for charter schools", "text/plain")
    pid = run_once(conn, fetcher, [nov_meeting()]).new[0]
    rows = conn.execute("select posting_id, source from search_all('facilities funding')").fetchall()
    assert rows == [(pid, "document")]
    assert conn.execute("select count(*) from search_all('facilities', 'calpers')").fetchone()[0] == 0


def test_run_skips_agencies_without_scrapers(conn, fetcher, monkeypatch):
    monkeypatch.setattr(pipeline, "get_scraper", lambda agency_id: None)
    results = pipeline.run(conn, fetcher, ["fppc"], today=TODAY)
    assert results[0].skipped and results[0].error == "scraper not built yet"


def test_late_document_with_new_keyword_hit_flags_update(conn, fetcher):
    mark_succeeded_before(conn)
    pid = run_once(conn, fetcher, [nov_meeting()]).new[0]  # report not downloadable yet
    uid = add_user(conn)
    conn.execute("insert into reviews (posting_id, user_id) values (%s, %s)", (pid, uid))
    conn.commit()
    fetcher.pages[REPORT_URL] = ("Staff recommend denying the charter petition.", "text/plain")
    r = run_once(conn, fetcher, [nov_meeting()])
    assert r.updated == [pid]
    assert status(conn, pid) == "updated"


def test_late_document_without_new_hits_is_not_a_change(conn, fetcher):
    mark_succeeded_before(conn)
    pid = run_once(conn, fetcher, [nov_meeting()]).new[0]
    fetcher.pages[REPORT_URL] = ("Routine minutes.", "text/plain")
    r = run_once(conn, fetcher, [nov_meeting()])
    assert r.unchanged == 1 and not r.updated
    text, = conn.execute("select text from documents where posting_id = %s", (pid,)).fetchone()
    assert text == "Routine minutes."  # stored and searchable all the same


def test_nul_characters_in_text_are_dropped(conn, fetcher):
    mark_succeeded_before(conn)
    fetcher.pages[REPORT_URL] = ("charter\x00 report", "text/plain")
    p = nov_meeting()
    p.items[0].title = "Approval\x00 of minutes"
    pid = run_once(conn, fetcher, [p]).new[0]
    assert conn.execute("select text from documents where posting_id = %s", (pid,)).fetchone()[0] == "charter report"
    assert conn.execute("select title from items where posting_id = %s and position = 0",
                        (pid,)).fetchone()[0] == "Approval of minutes"


def test_rarely_checked_agency_waits_between_checks(conn, fetcher, monkeypatch):
    monkeypatch.setattr(pipeline, "CHECK_EVERY_HOURS", {"sbe": 6.0})  # a float, as the setting is read
    calls = []

    class Fake:
        def fetch(self, f):
            calls.append(1)
            return [nov_meeting(documents=[])]

    monkeypatch.setattr(pipeline, "get_scraper", lambda a: Fake())
    monkeypatch.setattr("tracker.paced.CDE_AGENCIES", {})
    pipeline.run(conn, fetcher, ["sbe"], today=TODAY)
    r = pipeline.run(conn, fetcher, ["sbe"], today=TODAY)[0]
    assert calls == [1] and r.skipped and "every 6 hours" in r.note
    conn.execute("update agencies set last_checked_at = now() - interval '7 hours' where id = 'sbe'")
    pipeline.run(conn, fetcher, ["sbe"], today=TODAY)
    assert calls == [1, 1]


def test_partial_listing_leaves_stored_posting_alone(conn, fetcher):
    mark_succeeded_before(conn)
    pid = run_once(conn, fetcher, [nov_meeting(documents=[])]).new[0]
    bare = Posting(external_key="2026-11-05", title="November meeting", partial=True)
    r = run_once(conn, fetcher, [bare])
    assert r.unchanged == 1 and not r.updated
    assert conn.execute("select count(*) from items where posting_id = %s", (pid,)).fetchone()[0] == 2
    assert conn.execute("select title from postings where id = %s", (pid,)).fetchone()[0] \
        == "November 5-6, 2026 State Board Meeting"


def test_check_every_hours_setting(monkeypatch):
    monkeypatch.setenv("CHECK_EVERY_HOURS", "eaap=6, ccee=4.5,bogus,x=abc")
    assert pipeline._check_every_hours() == {"eaap": 6.0, "ccee": 4.5}
    monkeypatch.setenv("CHECK_EVERY_HOURS", "")
    assert pipeline._check_every_hours() == {}


def test_versions_record_what_a_posting_looked_like_when_reviewed(conn, fetcher, monkeypatch):
    monkeypatch.setattr(pipeline, "DOC_RECHECK_HOURS", 0)
    mark_succeeded_before(conn)
    fetcher.pages[REPORT_URL] = ("report v1", "text/plain")
    pid = run_once(conn, fetcher, [nov_meeting()]).new[0]
    conn.commit()
    uid = add_user(conn)
    conn.execute("insert into reviews (posting_id, user_id) values (%s, %s)", (pid, uid))
    conn.commit()

    fetcher.pages[REPORT_URL] = ("report v2 adds a charter item", "text/plain")
    more = nov_meeting()
    more.items.append(Item("Charter revocation hearing", number="12"))
    assert run_once(conn, fetcher, [more]).updated == [pid]
    conn.commit()  # snapshots are taken at commit, after items and matches are rebuilt

    versions = conn.execute(
        """select v.snapshot from posting_versions v
           where v.posting_id = %s order by v.changed_at""", (pid,)).fetchall()
    assert len(versions) == 2
    reviewed = conn.execute(
        """select v.snapshot from posting_versions v join posting_status s on s.id = v.posting_id
           where v.posting_id = %s and v.changed_at <= s.last_reviewed_at
           order by v.changed_at desc limit 1""", (pid,)).fetchone()[0]
    assert [i["number"] for i in reviewed["items"]] == ["1", "5"]
    assert reviewed["keyword_hits"] == []
    now = versions[-1][0]
    assert [i["number"] for i in now["items"]] == ["1", "5", "12"]
    assert now["documents"][0]["sha256"] != reviewed["documents"][0]["sha256"]
    assert {(h["term"], h["source"]) for h in now["keyword_hits"]} == {
        ("charter", "item"), ("charter", "document")}


def test_unchanged_rerun_adds_no_version(conn, fetcher):
    mark_succeeded_before(conn)
    pid = run_once(conn, fetcher, [nov_meeting(documents=[])]).new[0]
    conn.commit()
    run_once(conn, fetcher, [nov_meeting(documents=[])])
    conn.commit()
    assert conn.execute("select count(*) from posting_versions where posting_id = %s",
                        (pid,)).fetchone()[0] == 1


def test_revised_publication_is_downloaded_again(conn, fetcher):
    from tracker.http import BudgetExceeded

    mark_succeeded_before(conn, "dof_trailer_bills")
    url = "https://trailerbill.dof.ca.gov/public/pdf/1"

    def bill(day):
        return [Posting("tbl-1", "Trailer bill", kind="publication", meeting_date=dt.date(2026, 6, day),
                        documents=[DocLink(url)])]

    def stored():
        return conn.execute("select text from documents").fetchone()[0]

    def check(day):
        return run_once(conn, fetcher, bill(day), agency="dof_trailer_bills")

    fetcher.pages[url] = ("v1", "text/plain")
    check(1)
    fetcher.pages[url] = ("v2", "text/plain")
    check(2)  # within DOC_RECHECK_HOURS of the first download
    assert stored() == "v2"

    fetcher.pages[url] = ("v3", "text/plain")
    real_get = fetcher.get

    def over_limit(u):
        raise BudgetExceeded("document limit for the site reached this run")

    fetcher.get = over_limit
    check(3)
    assert stored() == "v2"
    fetcher.get = real_get
    check(3)  # the listing hasn't changed again, but the download is still owed
    assert stored() == "v3"
    fetcher.requests.clear()
    check(3)
    assert fetcher.requests == []


def test_keywords_with_punctuation_at_the_ends(conn):
    def found(term, kind, body):
        return conn.execute("select %s ~* keyword_pattern(%s, %s)", (body, term, kind)).fetchone()[0]

    assert found("Acme, Inc.", "word", "the Acme, Inc. appeal") and found("U.S.", "phrase", "the U.S. budget")
    assert found("(a)(1)", "phrase", "section 5(a)(1) of")
    assert found("charter", "word", "two charters") and not found("charter", "word", "chartered")
    assert not found("charter", "phrase", "charters")


def test_postings_before_a_failure_are_kept(conn, fetcher, monkeypatch):
    mark_succeeded_before(conn)
    conn.commit()
    real = pipeline.store_posting

    def store(conn, fetcher, agency_id, p, *a, **kw):
        if p.external_key == "bad":
            raise RuntimeError("odd posting")
        return real(conn, fetcher, agency_id, p, *a, **kw)

    monkeypatch.setattr(pipeline, "store_posting", store)
    r = run_once(conn, fetcher, [nov_meeting(documents=[]), nov_meeting(external_key="bad", documents=[])])
    assert not r.ok
    assert conn.execute("select count(*) from posting_events").fetchone()[0] == 1


def test_word_document_text_keeps_words_apart():
    import io
    import zipfile

    from tracker.documents import docx_text

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", "<w:pPr><w:tabs><w:tab w:val='left'/></w:tabs></w:pPr><w:t>Item 5</w:t><w:tab/>"
                   "<w:t>Char</w:t><w:t>ter</w:t><w:br/><w:t>Health &amp; Safety</w:t></w:p>")
    assert docx_text(buf.getvalue()).strip() == "Item 5 Charter Health & Safety"


def test_search_shows_the_best_three_hits_per_posting(conn, fetcher):
    mark_succeeded_before(conn)
    items = [Item(f"Charter item {n}", number=str(n)) for n in range(6)]
    pid = run_once(conn, fetcher, [nov_meeting(documents=[], items=items)]).new[0]
    rows = conn.execute("select posting_id, source, headline from search_all('charter')").fetchall()
    assert len(rows) == 3 and all(r[:2] == (pid, "item") and "<b>Charter</b>" in r[2] for r in rows)
