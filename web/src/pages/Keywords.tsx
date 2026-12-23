import { useState } from "react";
import { supabase } from "../supabase";
import type { Agency, Keyword, Program } from "../types";
import { must, useLoad } from "../util";

const TYPE_HELP: Record<Keyword["match_type"], string> = {
  word: "Whole word, plurals included (charter → charters)",
  phrase: "Exact words in order",
  regex: "Regular expression (advanced)",
};

const SCOPE_LABEL = { "": "Education and budget", education: "Education only", budget: "Budget only",
  transcripts: "Hearing transcripts" } as const;

export default function Keywords({ program }: { program: Program }) {
  const [term, setTerm] = useState("");
  const [scope, setScope] = useState<"" | Program>(program === "education" ? "" : program);
  const [matchType, setMatchType] = useState<Keyword["match_type"]>("word");
  const [agencyId, setAgencyId] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const { data, error, reload } = useLoad(async () => {
    const [kw, ag, m] = await Promise.all([
      supabase.from("keywords").select("*").order("term"),
      supabase.from("agencies").select("*").order("name"),
      supabase.rpc("keyword_posting_counts"),
    ]);
    // Counted in the database; the counts are left out until that function exists.
    const postings = new Map<number, number>(m.error ? []
      : (m.data as { keyword_id: number; postings: number }[]).map((r) => [r.keyword_id, r.postings]));
    return { keywords: must(kw) as Keyword[], agencies: must(ag) as Agency[], postings };
  }, []);

  async function add(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    setErr(null);
    // Saving also searches every stored agenda, so this can take a few seconds.
    const row: Record<string, unknown> = { term: term.trim(), match_type: matchType, agency_id: agencyId || null };
    if (hasProgram) row.program = scope || null;
    const { error } = await supabase.from("keywords").insert(row);
    setSaving(false);
    if (error) setErr(error.message);
    else { setTerm(""); reload(); }
  }
  async function update(k: Keyword, patch: Partial<Keyword>) {
    const { error } = await supabase.from("keywords").update(patch).eq("id", k.id);
    if (error) alert(error.message); else reload();
  }
  async function remove(k: Keyword) {
    if (!confirm(`Delete keyword "${k.term}"?`)) return;
    const { error } = await supabase.from("keywords").delete().eq("id", k.id);
    if (error) alert(error.message); else reload();
  }

  if (error) return <p className="error">{error}</p>;
  if (!data) return null;
  // The program column arrives with the budget migration.
  const hasProgram = data.agencies.some((a) => a.program !== undefined);
  // "Education and budget" keywords don't apply to transcripts, which have their own list.
  const applies = (a: Agency, only: "" | Program | null | undefined) =>
    only ? (a.program ?? "education") === only : a.program !== "transcripts";
  const shown = data.keywords.filter((k) => (k.program === "transcripts") === (program === "transcripts"));
  const agencyOptions = (only: "" | Program | null | undefined) => data.agencies
    .filter((a) => applies(a, only))
    .map((a) => <option key={a.id} value={a.id}>{a.name}</option>);

  return (
    <>
      <h1>Keywords</h1>
      {program !== "transcripts" && <p className="muted">
        Keywords are matched against titles, agenda items and the text of linked documents. A keyword can
        apply to the education agencies, the budget, or both, and optionally to a single source. New keywords
        also search everything already collected.
      </p>}
      <p>
        {program === "transcripts" ? (
          <>These are the <b>transcript keywords</b>. A new hearing that mentions one is flagged and emailed. Adding a keyword also finds it in
            every hearing already loaded, without sending email about those.
            Exact phrases work best: spoken hearings mention “charter” in many other ways. Regular expressions are
            applied at the next scheduled check rather than right away.</>
        ) : <>Hearing transcripts have their own list: open <a href="#/transcripts">Transcripts</a>, then Keywords.</>}
      </p>
      <form className="keyword-form" onSubmit={add}>
        <input placeholder="e.g. charter, Prop 39, Acme Academy" value={term}
               onChange={(e) => setTerm(e.target.value)} required />
        <select value={matchType} onChange={(e) => setMatchType(e.target.value as Keyword["match_type"])}
                title={TYPE_HELP[matchType]}>
          <option value="word">Word</option>
          <option value="phrase">Exact phrase</option>
          <option value="regex">Regex</option>
        </select>
        {hasProgram && (
          <select value={scope} onChange={(e) => { setScope(e.target.value as "" | Program); setAgencyId(""); }}>
            {Object.entries(SCOPE_LABEL).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        )}
        <select value={agencyId} onChange={(e) => setAgencyId(e.target.value)}>
          <option value="">All sources</option>
          {agencyOptions(scope)}
        </select>
        <button disabled={saving}>{saving ? "Searching…" : "Add keyword"}</button>
      </form>
      <p className="muted small-text">{TYPE_HELP[matchType]}</p>
      {err && <p className="error">{err}</p>}

      <table>
        <thead><tr><th>Keyword</th><th>Type</th>{hasProgram && <th>Applies to</th>}<th>Source</th><th>Postings matched</th><th>Active</th><th /></tr></thead>
        <tbody>
          {shown.map((k) => (
            <tr key={k.id} className={k.active ? "" : "inactive"}>
              <td><code>{k.term}</code></td>
              <td>{k.match_type}</td>
              {hasProgram && (
                <td>
                  <select value={k.program ?? ""} onChange={(e) => update(k, { program: (e.target.value || null) as Program | null, agency_id: null })}>
                    {Object.entries(SCOPE_LABEL).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                  </select>
                </td>
              )}
              <td>
                <select value={k.agency_id ?? ""} onChange={(e) => update(k, { agency_id: e.target.value || null })}>
                  <option value="">All sources</option>
                  {data.agencies.filter((a) => applies(a, k.program))
                    .map((a) => <option key={a.id} value={a.id}>{a.short_name}</option>)}
                </select>
              </td>
              <td>{data.postings.get(k.id) ?? 0}</td>
              <td><input type="checkbox" checked={k.active} onChange={(e) => update(k, { active: e.target.checked })} /></td>
              <td><button className="link danger" onClick={() => remove(k)}>Delete</button></td>
            </tr>
          ))}
        </tbody>
      </table>
      {shown.length === 0 && <p className="empty">No keywords yet.</p>}
    </>
  );
}
