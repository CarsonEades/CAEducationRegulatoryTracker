import { Fragment, useEffect, useMemo, useState } from "react";
import { supabase } from "../supabase";
import type { Keyword, PostingRow } from "../types";
import { Highlight, fmtDate, keywordRegex, must, useLoad } from "../util";

const HOUSE: Record<string, string> = { asm_video: "Assembly", sen_video: "Senate" };

export interface Transcript {
  status: "pending" | "ready" | "missing";
  player_id: string | null;
  caption_url: string | null;
}
interface Segment { position: number; own_len: number; body: string; marks: number[] }
interface SearchRow { posting_id: number; start_s: number; headline: string; total_hearings: number }
interface HitRow { id: number; keyword_id: number; start_s: number; snippet: string }

export function clock(s: number): string {
  return `${Math.floor(s / 3600)}:${String(Math.floor(s / 60) % 60).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}

/** The hearing's video page, starting a few seconds before the moment. This is the address the
 *  legislature's own player makes with "copy URL at current time"; it jumps once you press play. */
function watchUrl(page: string | null, player: string | null | undefined, s: number): string {
  if (!page) return "#";
  return player ? `${page}?time%5B${player}%5D=${Math.max(s - 5, 0)}` : page;
}

export function Watch({ page, player, at }: { page: string | null; player?: string | null; at: number }) {
  return (
    <a className="watch" href={watchUrl(page, player, at)} target="_blank" rel="noreferrer"
       title="Opens the hearing video. Press play and it jumps to this moment.">▶ Watch at {clock(at)}</a>
  );
}

// Matches come marked with <b>…</b>; render those as <mark> without trusting other HTML.
function Headline({ html }: { html: string }) {
  return <>{html.split(/<\/?b>/).map((t, i) => (i % 2 ? <mark key={i}>{t}</mark> : <Fragment key={i}>{t}</Fragment>))}</>;
}

/** Until the first check after the transcripts update, the tables aren't there. */
export function setupMessage(error: string): string {
  return /does not exist|schema cache|could not find|violates check/i.test(error)
    ? "Transcripts aren't set up yet. They'll appear after the next scheduled check." : error;
}

const NOTE = "Transcripts are the legislature's own captions. They contain mistakes, especially in names and "
  + "bill numbers, and don't say who is speaking, so check the video before quoting.";

export default function Transcripts() {
  const [q, setQ] = useState("");
  const [house, setHouse] = useState("");
  const [title, setTitle] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [found, setFound] = useState<{
    q: string; total: number; hearings: { p: PostingRow; player: string | null; rows: SearchRow[] }[];
  } | null>(null);

  const setup = useLoad(async () => {
    const [committees, stats] = await Promise.all([
      supabase.rpc("transcript_committees"), supabase.rpc("transcript_stats"),
    ]);
    return {
      committees: must(committees) as { agency_id: string; title: string; hearings: number }[],
      stats: must(stats) as { agency_id: string; ready: number; pending: number; oldest: string | null }[],
    };
  }, []);

  async function search(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    try {
      const rows = must(await supabase.rpc("search_transcripts", {
        q, p_agency_id: house || null, p_title: title || null, p_from: from || null, p_to: to || null,
      })) as SearchRow[];
      const ids = [...new Set(rows.map((r) => r.posting_id))];
      const [postings, players] = ids.length ? await Promise.all([
        supabase.from("posting_status").select("*").in("id", ids),
        supabase.from("transcripts").select("posting_id, player_id").in("posting_id", ids),
      ]) : [{ data: [], error: null }, { data: [], error: null }];
      const byId = new Map((must(postings as any) as PostingRow[]).map((p) => [p.id, p]));
      const player = new Map((must(players as any) as { posting_id: number; player_id: string | null }[])
        .map((t) => [t.posting_id, t.player_id]));
      setFound({
        q, total: rows[0]?.total_hearings ?? 0,
        hearings: ids.filter((id) => byId.has(id)).map((id) => ({
          p: byId.get(id)!, player: player.get(id) ?? null, rows: rows.filter((r) => r.posting_id === id),
        })),
      });
    } catch (e) {
      setErr(setupMessage(String((e as Error).message)));
    }
    setBusy(false);
  }

  const ready = (setup.data?.stats ?? []).reduce((n, s) => n + s.ready, 0);
  const pending = (setup.data?.stats ?? []).reduce((n, s) => n + s.pending, 0);
  const oldest = (setup.data?.stats ?? []).map((s) => s.oldest).filter(Boolean).sort()[0];
  const titles = [...new Set((setup.data?.committees ?? [])
    .filter((c) => !house || c.agency_id === house).map((c) => c.title))].sort();

  return (
    <>
      <h1>Search hearing transcripts</h1>
      <form className="search-form" onSubmit={search}>
        <input placeholder='e.g. "charter school", facilities funding, "SB 740"' value={q}
               onChange={(e) => setQ(e.target.value)} required aria-label="Search for" />
        <select value={house} onChange={(e) => { setHouse(e.target.value); setTitle(""); }} aria-label="House">
          <option value="">Both houses</option>
          {Object.entries(HOUSE).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
        </select>
        <select className="committee" value={title} onChange={(e) => setTitle(e.target.value)} aria-label="Committee">
          <option value="">All committees and floor sessions</option>
          {titles.map((t) => <option key={t}>{t}</option>)}
        </select>
        <label>From <input type="date" value={from} onChange={(e) => setFrom(e.target.value)} /></label>
        <label>To <input type="date" value={to} onChange={(e) => setTo(e.target.value)} /></label>
        <button disabled={busy}>{busy ? "Searching…" : "Search"}</button>
      </form>
      <p className="muted small-text">
        Finds hearings where all your words are said within a few minutes of each other. Use quotes for an exact
        phrase and - to leave a word out.{" "}
        {setup.data && ready > 0 && <>{ready.toLocaleString()} hearings are searchable{oldest && <>, back to {fmtDate(oldest)}</>}
          {pending > 0 && <>; {pending.toLocaleString()} more are waiting for captions or still loading</>}. </>}
        {NOTE}
      </p>
      {setup.error && <p className="warning">{setupMessage(setup.error)}</p>}
      {err && <p className="error">{err}</p>}

      {found && found.hearings.length === 0 && <p className="empty">No hearings mention that.</p>}
      {found && found.hearings.length > 0 && (
        <p>
          <b>{found.total.toLocaleString()} hearing{found.total === 1 ? "" : "s"}</b>
          {found.total > found.hearings.length && <>, showing the {found.hearings.length} most recent. Narrow the
            dates or committee to see others</>}.
        </p>
      )}
      <ul className="postings">
        {found?.hearings.map(({ p, player, rows }) => <Result key={p.id} p={p} player={player} rows={rows} />)}
      </ul>
    </>
  );
}

function Result({ p, player, rows }: { p: PostingRow; player: string | null; rows: SearchRow[] }) {
  const [all, setAll] = useState(false);
  const shown = all ? rows : rows.slice(0, 3);
  return (
    <li>
      <div className="row-main">
        <span className="badge agency">{HOUSE[p.agency_id]}</span>
        <a href={`#/posting/${p.id}/${rows[0].start_s}`} className="title">{p.title}</a>
        <span className="muted">{fmtDate(p.meeting_date)}</span>
      </div>
      {shown.map((r, i) => (
        <blockquote key={i} className="transcript-text">
          <Headline html={r.headline} />
          <div className="moment">
            <Watch page={p.url} player={player} at={r.start_s} />{" "}
            <a href={`#/posting/${p.id}/${r.start_s}`}>Read in transcript</a>
          </div>
        </blockquote>
      ))}
      {rows.length > shown.length && (
        <button className="link" onClick={() => setAll(true)}>Show {rows.length - shown.length} more in this hearing</button>
      )}
    </li>
  );
}

interface Passage { at: number; text: string }

/** Lines grouped into passages of about 20 seconds, each with its own time. */
function passages(segments: Segment[]): Passage[] {
  const out: Passage[] = [];
  for (const s of segments) {
    for (let i = 0; i < s.marks.length; i += 2) {
      const end = i + 2 < s.marks.length ? s.marks[i + 2] : s.own_len;
      const line = s.body.slice(s.marks[i], end).trim();
      const last = out[out.length - 1];
      if (last && s.marks[i + 1] - last.at < 20 && s.marks[i + 1] >= last.at) last.text += " " + line;
      else out.push({ at: s.marks[i + 1], text: line });
    }
  }
  return out;
}

/** The transcript part of a hearing's page: keyword mentions, then the full text. */
export function TranscriptView({ p, keywords, at }: { p: PostingRow; keywords: Keyword[]; at?: number }) {
  const [find, setFind] = useState("");
  const { data, error } = useLoad(async () => {
    const [t, segs, hits] = await Promise.all([
      supabase.from("transcripts").select("*").eq("posting_id", p.id).single(),
      supabase.from("transcript_segments").select("position, own_len, body, marks").eq("posting_id", p.id).order("position"),
      supabase.from("transcript_hits").select("*").eq("posting_id", p.id).order("start_s"),
    ]);
    return { t: must(t) as Transcript, lines: passages(must(segs) as Segment[]), hits: must(hits) as HitRow[] };
  }, [p.id]);

  const target = useMemo(() => {
    if (at === undefined || !data) return -1;
    let n = -1;
    data.lines.forEach((l, i) => { if (l.at <= at) n = i; });
    return n;
  }, [at, data]);
  useEffect(() => {
    if (target >= 0) document.getElementById(`t-${target}`)?.scrollIntoView({ block: "center" });
  }, [target]);

  if (error) return <p className="error">{error}</p>;
  if (!data) return null;
  const { t, lines, hits } = data;
  if (t.status !== "ready") {
    return (
      <p className="empty">
        {t.status === "missing" ? "The legislature hasn't published captions for this hearing."
          : "Captions for this hearing haven't been read yet. They're usually published by the next day."}{" "}
        {p.url && <a href={p.url} target="_blank" rel="noreferrer">Watch the video ↗</a>}
      </p>
    );
  }
  const byId = new Map(keywords.map((k) => [k.id, k]));
  const patterns = [...new Set(hits.map((h) => h.keyword_id))].map((id) => byId.get(id))
    .filter((k): k is Keyword => !!k).map((k) => keywordRegex(k, true));
  const wanted = find.trim() ? keywordRegex({ term: find, match_type: "phrase" }, true) : null;
  const shown = lines.map((l, i) => ({ ...l, i }))
    .filter((l) => { if (!wanted) return true; wanted.lastIndex = 0; return wanted.test(l.text); });

  return (
    <>
      {hits.length > 0 && (
        <section>
          <h2>Keyword mentions <span className="count">{hits.length}</span></h2>
          <ul className="matches">
            {hits.map((h) => (
              <li key={h.id}>
                <span className="badge kw">{byId.get(h.keyword_id)?.term}</span>{" "}
                <Watch page={p.url} player={t.player_id} at={h.start_s} />{" "}
                <a href={`#/posting/${p.id}/${h.start_s}`}>Read in transcript</a>
                <blockquote className="transcript-text"><Highlight text={h.snippet} patterns={patterns} /></blockquote>
              </li>
            ))}
          </ul>
        </section>
      )}
      <section>
        <h2>Transcript</h2>
        <p className="muted small-text">{NOTE} Click a time to watch from there (press play once the page opens).</p>
        <input className="find" placeholder="Find in this hearing" value={find} onChange={(e) => setFind(e.target.value)}
               aria-label="Find in this hearing" />
        {wanted && <span className="muted"> {shown.length} passage{shown.length === 1 ? "" : "s"}</span>}
        <ol className="transcript">
          {shown.map((l) => (
            <li key={l.i} id={`t-${l.i}`} className={l.i === target ? "target" : ""}>
              <a href={watchUrl(p.url, t.player_id, l.at)} target="_blank" rel="noreferrer"
                 aria-label={`Watch at ${clock(l.at)}`}>{clock(l.at)}</a>
              <span><Highlight text={l.text} patterns={wanted ? [wanted] : patterns} /></span>
            </li>
          ))}
        </ol>
      </section>
    </>
  );
}

/** On the health page: how much is loaded, and how full the database is. */
export function TranscriptStats() {
  const { data } = useLoad(async () => must(await supabase.rpc("transcript_stats")) as {
    agency_id: string; ready: number; pending: number; missing: number; oldest: string | null;
    newest: string | null; database_bytes: number;
  }[], []);
  if (!data?.length) return null;
  const mb = Math.round(data[0].database_bytes / 1e6);
  return (
    <section className="review-box">
      {data.map((s) => (
        <p key={s.agency_id}>
          <b>{HOUSE[s.agency_id]}:</b> {s.ready} transcripts searchable
          {s.oldest && <> ({fmtDate(s.oldest)} to {fmtDate(s.newest)})</>}, {s.pending} waiting for captions or still
          loading, {s.missing} never captioned.
        </p>
      ))}
      <p>
        <b>Database:</b> {mb} MB of the free plan's 500 MB, shared by all three trackers.
        {mb > 400 && " It's getting full: new transcripts stop at 460 MB."}
      </p>
      <progress max={500} value={mb} aria-label="Database space used" />
    </section>
  );
}
