begin;

create table public.builder_day_contact_cards (
  slug text primary key,
  display_name text not null,
  introduction text not null,
  linkedin_url text not null check (linkedin_url like 'https://www.linkedin.com/in/%')
);
alter table public.builder_day_contact_cards enable row level security;
revoke all on public.builder_day_contact_cards from public, anon, authenticated;
grant select on public.builder_day_contact_cards to anon, authenticated;
create policy "Read Wilson's public contact card" on public.builder_day_contact_cards
  for select to anon, authenticated using (slug = 'wilson');

insert into public.builder_day_contact_cards (slug, display_name, introduction, linkedin_url)
values ('wilson', 'Wilson Tai', 'I work on robotics, AI, and the software that brings them together.',
        'https://www.linkedin.com/in/wilson-tai-azimorph/');

commit;
