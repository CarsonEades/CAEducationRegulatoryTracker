-- Fixes from a review of all three trackers.

-- A word boundary (\y) needs a letter or digit on one side, so a keyword that starts or ends
-- with punctuation ("Acme, Inc.", "U.S.") never matched. Only ask for one next to a letter or digit.
create or replace function public.keyword_pattern(term text, match_type text) returns text
language sql immutable as $$
  select case match_type
    when 'regex' then term
    else case when trim(term) ~ '^\w' then '\y' else '' end
      || regexp_replace(
           regexp_replace(trim(term), '([.^$*+?()\[\]{}|\\])', '\\\1', 'g'),
           '\s+', '\\s+', 'g')
      || case when trim(term) !~ '\w$' then ''
              when match_type = 'word' then '(s|es|''s)?\y'
              else '\y' end
  end
$$;

-- The index search that narrows down which transcript segments could mention a keyword. The
-- search index reads the "12" of "K-12" (and "1234" of "AB-1234") as minus 12, so a number is
-- looked for both ways. Parts with punctuation inside are left to the exact match that follows.
create or replace function public.transcript_filter(term text) returns tsquery
language plpgsql immutable set search_path = public as $$
declare
  part text; piece tsquery; q tsquery;
begin
  foreach part in array regexp_split_to_array(trim(term), '[-\s]+') loop
    part := regexp_replace(part, '^[^[:alnum:]]+|[^[:alnum:]]+$', '', 'g');
    piece := case when part ~ '^[0-9]+$' then to_tsquery('simple', part) || format('''-%s''', part)::tsquery
                  when part ~ '^[[:alnum:]]+$' then plainto_tsquery('english', part) end;
    if numnode(piece) > 0 then
      q := case when q is null then piece else q && piece end;
    end if;
  end loop;
  return q;
end $$;

-- As before, except for how q is set.
create or replace function public.rematch_transcripts(p_posting_ids bigint[], p_keyword_ids bigint[],
                                           p_full_scan boolean default false) returns void
language plpgsql security definer set search_path = public as $$
declare
  k record; s record;
  pat text; q tsquery;
  pos int; at_s int; last_s int; last_posting bigint;
begin
  delete from transcript_hits h
  where (p_posting_ids is null or h.posting_id = any (p_posting_ids))
    and (p_keyword_ids is null or h.keyword_id = any (p_keyword_ids));
  delete from matches m
  where m.source = 'transcript'
    and (p_posting_ids is null or m.posting_id = any (p_posting_ids))
    and (p_keyword_ids is null or m.keyword_id = any (p_keyword_ids));

  create temporary table if not exists hit_counts (posting_id bigint, keyword_id bigint, n int);
  truncate hit_counts;

  for k in select * from keywords kw where kw.active and kw.program = 'transcripts'
             and (p_keyword_ids is null or kw.id = any (p_keyword_ids)) loop
    pat := transcript_pattern(k.term, k.match_type);
    -- Narrow down with the index first; every match has all of the keyword's words in it.
    q := case when k.match_type <> 'regex' then transcript_filter(k.term) end;
    if q is null or numnode(q) = 0 then
      if p_posting_ids is null and not p_full_scan then
        update keywords set needs_transcript_scan = true where id = k.id;
        continue;
      end if;
      q := null;
    end if;
    last_posting := null;
    for s in
      select g.posting_id, g.own_len, g.body, g.marks
      from transcript_segments g join postings p on p.id = g.posting_id
      where (p_posting_ids is null or g.posting_id = any (p_posting_ids))
        and (k.agency_id is null or p.agency_id = k.agency_id)
        and (q is null or to_tsvector('english', g.body) @@ q)
      order by g.posting_id, g.position
    loop
      if last_posting is distinct from s.posting_id then
        last_posting := s.posting_id; last_s := null;
      end if;
      pos := regexp_instr(s.body, pat, 1, 1, 0, 'i');
      while pos > 0 and pos <= s.own_len loop
        at_s := transcript_second(s.marks, pos - 1);
        insert into hit_counts values (s.posting_id, k.id, 1);
        if last_s is null or at_s > last_s + 30 then
          insert into transcript_hits (posting_id, keyword_id, start_s, snippet)
          values (s.posting_id, k.id, at_s, trim(
            case when pos > 100 then '…' else '' end || substr(s.body, greatest(pos - 100, 1), 260)
            || case when length(s.body) > pos + 160 then '…' else '' end));
          last_s := at_s;
        end if;
        pos := regexp_instr(s.body, pat, pos + 1, 1, 0, 'i');
      end loop;
    end loop;
  end loop;

  insert into matches (keyword_id, posting_id, source, hit_count, snippet)
  select c.keyword_id, c.posting_id, 'transcript', sum(c.n),
         (select h.snippet from transcript_hits h where h.posting_id = c.posting_id
            and h.keyword_id = c.keyword_id order by h.start_s limit 1)
  from hit_counts c group by 1, 2;
  truncate hit_counts;
end $$;

-- Search made a highlighted excerpt of every matching document before keeping the best 200, which
-- for a common word took far longer than the dashboard's time limit. Pick the best matches first
-- (up to three per posting, which is what the dashboard shows), then make excerpts of only those.
create or replace function public.search_all(q text, p_agency_id text default null,
                                  p_from date default null, p_to date default null,
                                  p_program text default null)
returns table (posting_id bigint, source text, item_id bigint, document_id bigint,
               headline text, rank real)
language sql stable security invoker set search_path = public as $$
  with query as (select websearch_to_tsquery('english', q) as tsq),
  hits (posting_id, source, item_id, document_id, rank) as (
    select p.id, 'title'::text, null::bigint, null::bigint, ts_rank(p.search, query.tsq)
    from postings p, query where p.search @@ query.tsq
    union all
    select i.posting_id, 'item', i.id, null, ts_rank(i.search, query.tsq)
    from items i, query where i.search @@ query.tsq
    union all
    select d.posting_id, 'document', null, d.id, ts_rank(d.search, query.tsq)
    from documents d, query where d.search @@ query.tsq
  ),
  numbered as (
    select h.*, row_number() over (partition by h.posting_id order by h.rank desc) as n
    from hits h
    join postings p on p.id = h.posting_id
    join agencies a on a.id = p.agency_id
    where (p_agency_id is null or p.agency_id = p_agency_id)
      and (p_program is null or a.program = p_program)
      and (p_from is null or p.meeting_date >= p_from)
      and (p_to is null or p.meeting_date <= p_to)
  ),
  best as materialized (
    select * from numbered where n <= 3 order by rank desc limit 100
  )
  select b.posting_id, b.source, b.item_id, b.document_id,
         case b.source
           when 'title' then (select ts_headline('english', p.title, query.tsq)
                              from postings p where p.id = b.posting_id)
           when 'item' then (select ts_headline('english', concat_ws(' ', i.number, i.title, i.description),
                                                query.tsq, 'MaxFragments=2')
                             from items i where i.id = b.item_id)
           else (select ts_headline('english', coalesce(d.text, d.label, ''), query.tsq, 'MaxFragments=2')
                 from documents d where d.id = b.document_id)
         end, b.rank
  from best b, query
  order by b.rank desc
$$;

-- Supabase lets the API roles run every new function, and "revoke ... from public" doesn't undo
-- that. These two rewrite the matches table and scan everything, so nobody should be able to
-- call them through the API. (Saving a keyword still runs them, from its trigger.)
revoke all on function public.rematch(bigint[], bigint[]) from public, anon, authenticated;
revoke all on function public.rematch_transcripts(bigint[], bigint[], boolean) from public, anon, authenticated;
revoke all on function public.transcript_stats() from anon;

-- Look again for the keywords these changes affect.
select public.rematch(null, array_agg(id)) from public.keywords
  where active and match_type <> 'regex'
    and (trim(term) ~ '^\W|\W$' or (program = 'transcripts' and term ~ '\d'))
  having count(*) > 0;

-- A site error on the first try used to mark an older hearing as never captioned. Try those once more.
update public.transcripts set status = 'pending', checked_at = null
  where status = 'missing' and attempts <= 1;
