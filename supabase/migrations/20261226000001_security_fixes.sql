-- Fixes from the security review of Dec 24, 2026.

-- 1. Removing someone from the team (Authentication > Users > Delete) failed if they had ever
-- reviewed something or added a keyword, so their account and private calendar link lived on.
-- Now it works; their reviews, notes and keywords stay, without a name. (Their calendar link,
-- email settings and profile go with the account.)
alter table public.reviews
  alter column user_id drop not null,
  drop constraint reviews_user_id_fkey,
  add constraint reviews_user_id_fkey foreign key (user_id) references auth.users (id) on delete set null,
  drop constraint reviews_profile_fk,
  add constraint reviews_profile_fk foreign key (user_id) references public.profiles (id) on delete set null;
alter table public.posting_notes
  alter column user_id drop not null,
  drop constraint posting_notes_user_id_fkey,
  add constraint posting_notes_user_id_fkey foreign key (user_id) references public.profiles (id) on delete set null;
alter table public.keywords
  drop constraint keywords_created_by_fkey,
  add constraint keywords_created_by_fkey foreign key (created_by) references auth.users (id) on delete set null;

-- 2. People could change the address in their own profile, which is where their emails go, and
-- take a teammate's name. The address now only follows the sign-in account.
revoke insert, update, delete on public.profiles from anon, authenticated;
grant update (display_name) on public.profiles to authenticated;

update public.profiles p set email = u.email from auth.users u
  where u.id = p.id and u.email is not null and p.email is distinct from u.email;

create function public.sync_profile_email() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  update profiles set email = new.email where id = new.id and new.email is not null;
  return new;
end $$;
do $$ begin
  create trigger on_auth_user_email_changed
    after update of email on auth.users
    for each row execute function public.sync_profile_email();
exception when insufficient_privilege then
  -- The sign-in tables belong to Supabase. Without this, a changed sign-in address has to be
  -- copied to the profile by hand; that's no reason to stop every check.
  raise notice 'could not add on_auth_user_email_changed';
end $$;

create function public.check_display_name() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  new.display_name := nullif(trim(regexp_replace(new.display_name, '\s+', ' ', 'g')), '');
  if exists (select 1 from profiles p where p.id <> new.id
             and lower(new.display_name) in (lower(p.display_name), lower(p.email))) then
    raise exception 'Someone on the team already uses that name.';
  end if;
  return new;
end $$;
create trigger check_display_name
  before update of display_name on public.profiles
  for each row when (new.display_name is distinct from old.display_name)
  execute function public.check_display_name();

-- 3. Only the columns the dashboard fills in: no choosing an easy-to-guess calendar token, and no
-- backdating notes or reviews.
revoke insert, update on public.calendar_feeds, public.posting_notes, public.reviews from anon, authenticated;
grant insert (user_id) on public.calendar_feeds to authenticated;
grant insert (posting_id, user_id, body), update (body, edited_at) on public.posting_notes to authenticated;
grant insert (posting_id, user_id, note) on public.reviews to authenticated;

-- 4. Without signing in, only the calendar feed can be called. (Supabase lets the API roles run
-- every new function, and some of these could be made to work for seconds at a time.)
revoke execute on all functions in schema public from public, anon;
grant execute on function public.calendar_ics(text, text) to anon, authenticated;
grant execute on function
  public.search_all(text, text, date, date, text),
  public.search_transcripts(text, text, text, date, date, int),
  public.transcript_second(int[], int),
  public.transcript_committees(), public.transcript_stats(), public.keyword_posting_counts()
  to authenticated;
-- The same for functions added later.
alter default privileges revoke execute on functions from public;
alter default privileges in schema public revoke execute on functions from anon;
