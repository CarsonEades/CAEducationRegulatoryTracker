-- Which version of the agenda-reading rules (tracker/agenda.py, AGENDA_VERSION) a posting's
-- items came from. When the rules improve, stored agendas are read again.
alter table public.postings add column items_version int not null default 1;

-- Two Senate subcommittee pages list last May's hearings without a year ("Thursday, May
-- 28th"). From mid-November 2026 the tracker took those as May 2027, and stored each one a
-- second time as a new, upcoming hearing. Remove the copies, moving anything the team added
-- to them (reviews, notes, calendar entries) to the real hearing. A copy without a real
-- counterpart is left alone.
create temporary table wrong_year on commit drop as
  select wrong.id as wrong_id, hearing.id as real_id
  from public.postings wrong
  join public.postings hearing on hearing.agency_id = wrong.agency_id
   and hearing.external_key = '2026' || substr(wrong.external_key, 5)
  where wrong.agency_id in ('sbud_sub1', 'sbud_sub2')
    and wrong.external_key in ('2027-05-20', '2027-05-21', '2027-05-28');

update public.reviews r set posting_id = w.real_id from wrong_year w where r.posting_id = w.wrong_id;
update public.posting_notes n set posting_id = w.real_id from wrong_year w where n.posting_id = w.wrong_id;
insert into public.calendar_hearings (posting_id, added_by, added_at)
  select w.real_id, c.added_by, c.added_at
  from public.calendar_hearings c join wrong_year w on w.wrong_id = c.posting_id
  on conflict (posting_id) do nothing;
delete from public.postings p using wrong_year w where p.id = w.wrong_id;
