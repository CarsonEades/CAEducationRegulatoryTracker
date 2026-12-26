import psycopg
import pytest

from tests.test_pipeline import add_user, mark_succeeded_before, nov_meeting, run_once


def as_user(conn, uid):
    conn.execute("set local role authenticated")
    conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (str(uid),))


def test_team_member_can_read_review_and_edit_keywords(conn, fetcher):
    mark_succeeded_before(conn)
    pid = run_once(conn, fetcher, [nov_meeting(documents=[])]).new[0]
    alice = add_user(conn, "alice@example.org")
    conn.commit()
    as_user(conn, alice)
    assert conn.execute("select status from posting_status where id = %s", (pid,)).fetchone()[0] == "new"
    conn.execute("insert into reviews (posting_id, note) values (%s, 'looks fine')", (pid,))
    conn.execute("insert into keywords (term) values ('Acme')")
    assert conn.execute("select count(*) from matches m join keywords k on k.id = m.keyword_id "
                        "where k.term = 'Acme'").fetchone()[0] == 1
    conn.execute("update user_prefs set email_mode = 'daily' where user_id = %s", (alice,))
    assert conn.execute("select status, last_reviewed_by_email from posting_status where id = %s",
                        (pid,)).fetchone() == ("reviewed", "alice@example.org")


def test_cannot_review_as_someone_else(conn, fetcher):
    mark_succeeded_before(conn)
    pid = run_once(conn, fetcher, [nov_meeting(documents=[])]).new[0]
    alice, bob = add_user(conn, "alice@example.org"), add_user(conn, "bob@example.org")
    conn.commit()
    as_user(conn, alice)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("insert into reviews (posting_id, user_id) values (%s, %s)", (pid, bob))


def test_cannot_change_someone_elses_prefs_or_scraper_data(conn):
    alice, bob = add_user(conn, "alice@example.org"), add_user(conn, "bob@example.org")
    conn.commit()
    as_user(conn, alice)
    conn.execute("update user_prefs set email_mode = 'immediate' where user_id = %s", (bob,))
    conn.execute("update agencies set name = 'x'")
    conn.execute("reset role")
    assert conn.execute("select email_mode from user_prefs where user_id = %s", (bob,)).fetchone()[0] == "none"
    assert conn.execute("select count(*) from agencies where name = 'x'").fetchone()[0] == 0


def test_matching_functions_cannot_be_called_through_the_api(conn):
    for role in ("anon", "authenticated"):
        for f in ("rematch(bigint[], bigint[])", "rematch_transcripts(bigint[], bigint[], boolean)"):
            assert not conn.execute("select has_function_privilege(%s, %s, 'execute')", (role, f)).fetchone()[0]
    allowed = "select has_function_privilege(%s, 'transcript_stats()', 'execute')"
    assert conn.execute(allowed, ("authenticated",)).fetchone()[0]
    assert not conn.execute(allowed, ("anon",)).fetchone()[0]


# --- security review of Dec 24, 2026 -----------------------------------------

def refused(conn, sql, *args):
    """True if the current role may not do this. Leaves the transaction usable."""
    try:
        with conn.transaction():
            conn.execute(sql, args)
    except psycopg.errors.InsufficientPrivilege:
        return True
    return False


def test_signed_out_visitors_can_only_reach_the_calendar_feed(conn):
    callable_by_anon = {f for (f,) in conn.execute(
        """select p.proname from pg_proc p where p.pronamespace = 'public'::regnamespace
           and has_function_privilege('anon', p.oid, 'execute')""")}
    assert callable_by_anon == {"calendar_ics"}
    assert conn.execute("""select count(*) from pg_class where relnamespace = 'public'::regnamespace
                           and relkind = 'r' and not relrowsecurity""").fetchone()[0] == 0
    # Also for functions a later migration adds.
    conn.execute("create function added_later() returns int language sql as 'select 1'")
    assert not conn.execute("select has_function_privilege('anon', 'added_later()', 'execute')").fetchone()[0]
    add_user(conn, "alice@example.org")
    tables = [t for (t,) in conn.execute("select relname from pg_class where relnamespace = 'public'::regnamespace "
                                         "and relkind in ('r', 'v')")]
    conn.execute("set local role anon")
    for t in tables:
        assert refused(conn, f"select * from {t}") or not conn.execute(f"select 1 from {t} limit 1").fetchone(), t


def test_team_can_still_use_what_the_dashboard_needs(conn):
    alice = add_user(conn, "alice@example.org")
    as_user(conn, alice)
    for call in ("search_all('x')", "search_transcripts('x')", "transcript_committees()", "transcript_stats()",
                 "keyword_posting_counts()"):
        conn.execute(f"select * from {call}")
    assert len(conn.execute("insert into calendar_feeds (user_id) values (%s) returning token",
                            (alice,)).fetchone()[0]) == 64
    conn.execute("update profiles set display_name = '  Alice   A ' where id = %s", (alice,))
    assert conn.execute("select display_name from profiles").fetchone()[0] == "Alice A"


def test_removing_a_team_member(conn, fetcher):
    mark_succeeded_before(conn)
    pid = run_once(conn, fetcher, [nov_meeting(documents=[])]).new[0]
    bob = add_user(conn, "bob@example.org")
    conn.execute("insert into reviews (posting_id, user_id) values (%s, %s)", (pid, bob))
    conn.execute("insert into posting_notes (posting_id, user_id, body) values (%s, %s, 'keep me')", (pid, bob))
    conn.execute("insert into keywords (term, created_by) values ('Acme', %s)", (bob,))
    token = conn.execute("insert into calendar_feeds (user_id) values (%s) returning token", (bob,)).fetchone()[0]
    assert conn.execute("select calendar_ics(%s)", (token,)).fetchone()[0]
    conn.execute("delete from auth.users where id = %s", (bob,))
    assert conn.execute("select calendar_ics(%s)", (token,)).fetchone()[0] is None
    assert conn.execute("select count(*) from profiles").fetchone()[0] == 0
    # What they did for the team stays, and nothing goes back to "New".
    assert conn.execute("select status, note_count from posting_status where id = %s", (pid,)).fetchone() == ("reviewed", 1)
    assert conn.execute("select body, user_id from posting_notes").fetchone() == ("keep me", None)
    assert conn.execute("select count(*) from keywords where term = 'Acme'").fetchone()[0] == 1


def test_member_cannot_redirect_alerts_impersonate_or_backdate(conn, fetcher):
    mark_succeeded_before(conn)
    pid = run_once(conn, fetcher, [nov_meeting(documents=[])]).new[0]
    alice, bob = add_user(conn, "alice@example.org"), add_user(conn, "bob@example.org")
    conn.execute("update profiles set display_name = 'Bob B' where id = %s", (bob,))
    conn.commit()
    as_user(conn, alice)
    assert refused(conn, "update profiles set email = 'x@evil.example' where id = %s", alice)
    for name in ("bob b", " BOB@example.org "):
        with pytest.raises(psycopg.errors.RaiseException, match="already uses that name"), conn.transaction():
            conn.execute("update profiles set display_name = %s where id = %s", (name, alice))
    assert refused(conn, "insert into calendar_feeds (user_id, token) values (%s, '1')", alice)
    assert refused(conn, "insert into posting_notes (posting_id, body, created_at) values (%s, 'x', '2020-01-01')", pid)
    assert refused(conn, "insert into reviews (posting_id, reviewed_at) values (%s, '2030-01-01')", pid)
    assert refused(conn, "insert into posting_notes (posting_id, user_id, body) values (%s, null, 'x')", pid)
    conn.execute("insert into posting_notes (posting_id, body) values (%s, 'fine')", (pid,))
    conn.execute("update posting_notes set body = 'edited', edited_at = now()")
    conn.execute("reset role")
    conn.execute("update auth.users set email = 'alice@new.example' where id = %s", (alice,))
    assert conn.execute("select email from profiles where id = %s", (alice,)).fetchone()[0] == "alice@new.example"


def test_only_web_links_are_fetched_or_stored(conn, fetcher):
    import httpx

    from tracker.http import FetchError, Fetcher, is_web_link
    from tracker.models import DocLink

    assert is_web_link("https://a.ca.gov/x.pdf") and is_web_link("HTTP://a.ca.gov") and is_web_link("https://8.8.8.8/")
    bad = ["javascript:alert(1)//x.pdf", "data:text/html,x", "file:///etc/passwd", "http://localhost/x",
           "http://127.0.0.1/x", "http://169.254.169.254/latest", "http://[::1]/", "http://metadata/", "", None]
    assert not any(is_web_link(u) for u in bad)

    seen = []

    def server(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://169.254.169.254/secret"})

    f = Fetcher(min_interval=0)
    f.client = httpx.Client(transport=httpx.MockTransport(server), follow_redirects=True,
                            event_hooks=f.client.event_hooks)
    with pytest.raises(FetchError, match="refused"):
        f.get("https://a.ca.gov/x")
    assert seen == ["https://a.ca.gov/x"]  # the redirect wasn't followed, or tried again

    mark_succeeded_before(conn)
    good = DocLink("https://a.ca.gov/ok.pdf", "ok")
    run_once(conn, fetcher, [nov_meeting(url="javascript:x", documents=[DocLink(bad[0], "bad"), good])])
    assert conn.execute("select url from documents").fetchall() == [(good.url,)]
    assert conn.execute("select url from postings").fetchone()[0] is None


def test_office_files_that_unzip_to_something_huge(monkeypatch):
    import io
    import zipfile

    from tracker import documents

    def office(**files):
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
            for name, size in files.items():
                z.writestr(name.replace("__", "/").replace("_xml", ".xml"), "A" * size)
        return b.getvalue()

    monkeypatch.setattr(documents, "MAX_UNZIPPED", 1000)
    monkeypatch.setattr(documents._unzip, "__defaults__", (1000,))
    assert documents.docx_text(office(word__document_xml=900)) == "A" * 900
    with pytest.raises(ValueError, match="too large"):
        documents.docx_text(office(word__document_xml=5000))
    with pytest.raises(ValueError, match="too large"):
        documents.pptx_text(office(ppt__slides__slide1_xml=700, ppt__slides__slide2_xml=700))


def test_email_problems_are_loud_but_do_not_name_people(conn, fetcher, monkeypatch, caplog, capsys):
    import httpx

    from tests.test_notify import set_prefs
    from tracker import cli, notify

    monkeypatch.setenv("RESEND_API_KEY", "k")
    monkeypatch.setenv("EMAIL_FROM", "t@example.org")
    monkeypatch.setattr(notify, "unsent", 0)
    monkeypatch.setattr(notify.httpx, "post", lambda *a, **k: httpx.Response(
        422, json={"name": "validation_error", "message": "bad address secret.person@example.org"}))
    mark_succeeded_before(conn)
    run_once(conn, fetcher, [nov_meeting(documents=[])])
    set_prefs(conn, add_user(conn, "secret.person@example.org"), email_mode="daily")
    assert notify.send_user_alerts(conn, "daily") == 0 and notify.unsent == 1
    assert cli.report_unsent() == 1
    logged = caplog.text + capsys.readouterr().out
    assert "422 validation_error" in logged and "::error title=Emails not sent" in logged
    assert "secret.person" not in logged
    monkeypatch.delenv("RESEND_API_KEY")
    cli.report_unsent()
    assert "Missing or empty repository secret: GMAIL_ADDRESS, GMAIL_APP_PASSWORD" in capsys.readouterr().out
