-- Legislative hearing transcripts: the captions the Assembly and Senate publish with their
-- hearing videos, searchable, with a link to the moment in the video for every match.
--
-- A third program, 'transcripts'. Each hearing video is a posting (so reviews, notes and
-- emails work as they do elsewhere); its text is in transcript_segments.

alter table public.agencies drop constraint agencies_program_check,
  add constraint agencies_program_check check (program in ('education', 'budget', 'transcripts'));
alter table public.keywords drop constraint keywords_program_check,
  add constraint keywords_program_check check (program in ('education', 'budget', 'transcripts')),
  -- A regular expression can't use the search index, so matching it against every transcript
  -- is too slow for the dashboard; the next scheduled check does it.
  add column needs_transcript_scan boolean not null default false;
alter table public.matches drop constraint matches_source_check,
  add constraint matches_source_check check (source in ('title', 'item', 'document', 'transcript'));

create table public.transcripts (
  posting_id  bigint primary key references public.postings (id) on delete cascade,
  status      text not null default 'pending' check (status in ('pending', 'ready', 'missing')),
  player_id   text,          -- the video player's id on the page; timestamp links need it
  caption_url text,
  video_url   text,
  sha256      text,
  duration_s  int,
  attempts    int not null default 0,
  checked_at  timestamptz,
  ready_at    timestamptz
);
create index on public.transcripts (status);

-- About 3,000 characters (three minutes) each. `body` ends with the first words of the next
-- segment, so a phrase across the boundary is found; only its first own_len characters are
-- this segment's own. `marks` is [offset, second, offset, second, ...]: when each line starts.
create table public.transcript_segments (
  id         bigint generated always as identity primary key,
  posting_id bigint not null references public.postings (id) on delete cascade,
  position   int not null,
  own_len    int not null,
  body       text not null,
  marks      int[] not null,
  unique (posting_id, position)
);
create index transcript_segments_search on public.transcript_segments
  using gin (to_tsvector('english', body));

-- Where each keyword was said. Mentions within 30 seconds of the last are one hit.
create table public.transcript_hits (
  id         bigint generated always as identity primary key,
  posting_id bigint not null references public.postings (id) on delete cascade,
  keyword_id bigint not null references public.keywords (id) on delete cascade,
  start_s    int not null,
  snippet    text not null
);
create index on public.transcript_hits (posting_id, start_s);
create index on public.transcript_hits (keyword_id);

alter table public.transcripts         enable row level security;
alter table public.transcript_segments enable row level security;
alter table public.transcript_hits     enable row level security;
create policy "team read" on public.transcripts         for select to authenticated using (true);
create policy "team read" on public.transcript_segments for select to authenticated using (true);
create policy "team read" on public.transcript_hits     for select to authenticated using (true);

-- The second at which the character at `pos` (0-based) was said.
create function public.transcript_second(marks int[], pos int) returns int
language sql immutable as $$
  select coalesce((select marks[i * 2] from generate_series(1, cardinality(marks) / 2) i
                   where marks[i * 2 - 1] <= pos order by i desc limit 1), marks[2])
$$;

-- As keyword_pattern, but a space also matches a hyphen: captions write both
-- "NONCLASSROOM-BASED" and "NONCLASSROOM BASED".
create function public.transcript_pattern(term text, match_type text) returns text
language sql immutable as $$
  select case when match_type = 'regex' then term
    else replace(public.keyword_pattern(replace(term, '-', ' '), match_type), '\s+', '[-\s]+') end
$$;

-- Find keywords in transcripts (null = all postings / all transcript keywords). Fills
-- transcript_hits, and one summary row per hearing and keyword in matches.
create function public.rematch_transcripts(p_posting_ids bigint[], p_keyword_ids bigint[],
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
    q := case when k.match_type <> 'regex' then plainto_tsquery('english', replace(k.term, '-', ' ')) end;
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
revoke all on function public.rematch_transcripts(bigint[], bigint[], boolean) from public;

-- rematch: keywords for "education and budget" (program null) don't apply to transcripts,
-- which have their own list; transcript keywords are looked for in transcripts.
create or replace function public.rematch(p_posting_ids bigint[], p_keyword_ids bigint[]) returns void
language plpgsql security definer set search_path = public as $$
begin
  delete from matches m
  where (p_posting_ids is null or m.posting_id = any (p_posting_ids))
    and (p_keyword_ids is null or m.keyword_id = any (p_keyword_ids));

  with kw as (
    select k.id, k.agency_id, k.program, keyword_pattern(k.term, k.match_type) as pat
    from keywords k
    where k.active and k.program is distinct from 'transcripts'
      and (p_keyword_ids is null or k.id = any (p_keyword_ids))
  ),
  scope as (
    select p.id as posting_id, kw.id as keyword_id, kw.pat
    from postings p
    join agencies a on a.id = p.agency_id and a.program <> 'transcripts'
    join kw on (kw.agency_id is null or kw.agency_id = p.agency_id)
           and (kw.program is null or kw.program = a.program)
    where p_posting_ids is null or p.id = any (p_posting_ids)
  )
  insert into matches (keyword_id, posting_id, item_id, document_id, source, hit_count, snippet)
  select s.keyword_id, s.posting_id, null::bigint, null::bigint, 'title',
         regexp_count(p.title, s.pat, 1, 'i'), match_snippet(p.title, s.pat)
  from scope s join postings p on p.id = s.posting_id
  where p.title ~* s.pat
  union all
  select s.keyword_id, s.posting_id, i.id, null::bigint, 'item',
         regexp_count(t.body, s.pat, 1, 'i'), match_snippet(t.body, s.pat)
  from scope s
  join items i on i.posting_id = s.posting_id
  cross join lateral (
    select concat_ws(' ', i.number, i.title, i.description) as body
  ) t
  where t.body ~* s.pat
  union all
  select s.keyword_id, s.posting_id, null::bigint, d.id, 'document',
         regexp_count(t.body, s.pat, 1, 'i'), match_snippet(t.body, s.pat)
  from scope s
  join documents d on d.posting_id = s.posting_id
  cross join lateral (
    select concat_ws(' ', d.label, d.text) as body
  ) t
  where t.body ~* s.pat;

  -- Also clears a keyword's hits when it's switched to another program or turned off.
  if p_keyword_ids is not null or p_posting_ids is null
     or exists (select 1 from transcripts t where t.posting_id = any (p_posting_ids)) then
    perform rematch_transcripts(p_posting_ids, p_keyword_ids);
  end if;
end $$;

-- Search every transcript: words, "exact phrases", -exclusions. Newest hearings first; up to
-- three moments per segment. `start_s` is when the quoted passage's first match was said.
create function public.search_transcripts(q text, p_agency_id text default null,
                                          p_title text default null, p_from date default null,
                                          p_to date default null, p_limit int default 200)
returns table (posting_id bigint, start_s int, headline text, total_hearings bigint)
language plpgsql stable security invoker set search_path = public as $$
#variable_conflict use_column
declare
  -- A variable rather than part of the query: only then is the search index used.
  tsq tsquery := websearch_to_tsquery('english', q);
begin
  return query
  with found as (
    select g.id, g.posting_id, g.position, p.meeting_date
    from transcript_segments g join postings p on p.id = g.posting_id
    where to_tsvector('english', g.body) @@ tsq
      and (p_agency_id is null or p.agency_id = p_agency_id)
      and (p_title is null or p.title = p_title)
      and (p_from is null or p.meeting_date >= p_from)
      and (p_to is null or p.meeting_date <= p_to)
  ),
  shown as (
    select f.posting_id, f.position, f.meeting_date, g.own_len, g.body, g.marks
    from (select * from found order by meeting_date desc, posting_id, position
          limit least(p_limit, 500)) f
    join transcript_segments g on g.id = f.id
  ),
  fragments as (
    select s.*, f.frag, f.n, replace(replace(f.frag, '<b>', ''), '</b>', '') as plain
    from shown s,
      regexp_split_to_table(ts_headline('english', s.body, tsq,
        'StartSel=<b>, StopSel=</b>, MaxFragments=3, MaxWords=35, MinWords=15, FragmentDelimiter=" ~~~ "'),
        ' ~~~ ') with ordinality f (frag, n)
  ),
  placed as (
    select f.*, strpos(f.body, f.plain) + greatest(strpos(f.frag, '<b>'), 1) - 2 as pos from fragments f
  )
  select p.posting_id, transcript_second(p.marks, p.pos), p.frag,
         (select count(distinct f.posting_id) from found f)
  from placed p
  where p.pos < p.own_len and strpos(p.frag, '<b>') > 0
  order by p.meeting_date desc, p.posting_id, p.position, p.n;
end $$;

-- For the committee filter, the health page and the Keywords page.
create function public.transcript_committees()
returns table (agency_id text, title text, hearings bigint)
language sql stable security invoker set search_path = public as $$
  select p.agency_id, p.title, count(*) from postings p join transcripts t on t.posting_id = p.id
  group by 1, 2 order by 1, 2
$$;

create function public.transcript_stats()
returns table (agency_id text, ready bigint, pending bigint, missing bigint, oldest date, newest date,
               database_bytes bigint)
language sql stable security definer set search_path = public as $$
  select p.agency_id, count(*) filter (where t.status = 'ready'), count(*) filter (where t.status = 'pending'),
         count(*) filter (where t.status = 'missing'),
         min(p.meeting_date) filter (where t.status = 'ready'), max(p.meeting_date) filter (where t.status = 'ready'),
         pg_database_size(current_database())
  from transcripts t join postings p on p.id = t.posting_id group by 1
$$;
revoke all on function public.transcript_stats() from public;
grant execute on function public.transcript_stats() to authenticated;

create function public.keyword_posting_counts()
returns table (keyword_id bigint, postings bigint)
language sql stable security invoker set search_path = public as $$
  select m.keyword_id, count(distinct m.posting_id) from matches m group by 1
$$;

-- Starter list; the team edits it on the Keywords page.
insert into public.keywords (term, match_type, program, created_by) values
  ('charter school', 'word', 'transcripts', null),
  ('Proposition 98', 'phrase', 'transcripts', null),
  ('Prop 98', 'phrase', 'transcripts', null),
  ('LCFF', 'word', 'transcripts', null),
  ('Local Control Funding Formula', 'phrase', 'transcripts', null),
  ('nonclassroom based', 'phrase', 'transcripts', null),
  ('non classroom based', 'phrase', 'transcripts', null);
