-- One row per server-verified placement. A client can submit its own row but cannot mint or score one.
create table public.brickshift_profiles (
  user_id uuid primary key default auth.uid() references auth.users(id) on delete cascade,
  handle text not null check (handle ~ '^[A-Za-z0-9_-]{3,24}$')
);
create unique index brickshift_handle_unique on public.brickshift_profiles (lower(handle));

create table public.brickshift_runs (
  id uuid primary key,
  user_id uuid not null references public.brickshift_profiles(user_id) on delete cascade,
  scene_version text not null check (length(trim(scene_version)) > 0),
  frames integer not null check (frames > 0),
  fps integer not null check (fps = 30),
  artifact_sha256 jsonb not null check (
    jsonb_typeof(artifact_sha256) = 'object'
    and artifact_sha256 ?& array['trajectory.parquet','front.mp4','handeye.mp4']
    and (artifact_sha256 - array['trajectory.parquet','front.mp4','handeye.mp4']) = '{}'::jsonb
    and coalesce(artifact_sha256->>'trajectory.parquet','') ~ '^[0-9a-f]{64} 'ready' check (status in ('ready','pending','accepted','rejected')),
  created_at timestamptz not null default now(),
  submitted_at timestamptz,
  reviewed_at timestamptz,
  rejection_reason text,
  check ((status = 'ready') = (submitted_at is null)),
  check ((status in ('accepted','rejected')) = (reviewed_at is not null)),
  check ((status = 'rejected') = (rejection_reason is not null)),
  check (rejection_reason is null or length(trim(rejection_reason)) between 1 and 500)
);
create index brickshift_runs_owner on public.brickshift_runs (user_id, created_at desc);
create index brickshift_runs_review_queue on public.brickshift_runs (submitted_at, id) where status = 'pending';

alter table public.brickshift_profiles enable row level security;
alter table public.brickshift_runs enable row level security;
revoke all on public.brickshift_profiles, public.brickshift_runs from public, anon, authenticated, service_role;
grant select on public.brickshift_profiles, public.brickshift_runs to authenticated, service_role;
grant insert (handle), update (handle) on public.brickshift_profiles to authenticated;
create policy brickshift_profile_read on public.brickshift_profiles for select to authenticated
  using (user_id = (select auth.uid()));
create policy brickshift_profile_create on public.brickshift_profiles for insert to authenticated
  with check (user_id = (select auth.uid()));
create policy brickshift_profile_rename on public.brickshift_profiles for update to authenticated
  using (user_id = (select auth.uid())) with check (user_id = (select auth.uid()));
create policy brickshift_run_read on public.brickshift_runs for select to authenticated
  using (user_id = (select auth.uid()));

insert into storage.buckets (id, name, public)
values ('brickshift-recordings','brickshift-recordings',false),
       ('brickshift-datasets','brickshift-datasets',false);
-- Only the simulator/worker writes. The shared export bucket has no client policies.
create policy brickshift_recording_read on storage.objects for select to authenticated
  using (bucket_id = 'brickshift-recordings' and (storage.foldername(name))[1] = (select auth.uid())::text);

create function public.brickshift_register_run(p_id uuid, p_user_id uuid, p_frames integer, p_fps integer, p_scene_version text, p_sha256 jsonb)
returns void language plpgsql security definer set search_path = '' as $$
begin
  insert into public.brickshift_runs(id,user_id,frames,fps,scene_version,artifact_sha256)
  values (p_id,p_user_id,p_frames,p_fps,p_scene_version,p_sha256)
  on conflict (id) do nothing;
  if not exists (
    select 1 from public.brickshift_runs
    where id=p_id and user_id=p_user_id and frames=p_frames and fps=p_fps and scene_version=p_scene_version and artifact_sha256=p_sha256
  ) then raise exception 'Run ID already registered with different metadata'; end if;
end;
$$;

create function public.brickshift_submit_run(p_id uuid)
returns text language plpgsql security definer set search_path = '' as $$
declare
  r public.brickshift_runs;
  prefix text;
begin
  select * into r from public.brickshift_runs where id=p_id and user_id=auth.uid() for update;
  if not found then raise exception 'Run unavailable'; end if;
  if r.status <> 'ready' then return r.status; end if;
  prefix := r.user_id::text || '/' || r.id::text || '/';
  if (select count(*) from storage.objects where bucket_id='brickshift-recordings'
      and name in (prefix || 'trajectory.parquet', prefix || 'front.mp4', prefix || 'handeye.mp4')) <> 3
  then raise exception 'Uploads are incomplete'; end if;
  update public.brickshift_runs set status='pending', submitted_at=now() where id=p_id;
  return 'pending';
end;
$$;

-- The validator calls this only after decoding both videos and checking the trajectory.
create function public.brickshift_review_run(p_id uuid, p_accepted boolean, p_reason text default null)
returns text language plpgsql security definer set search_path = '' as $$
declare
  current_status text;
  target text := case when p_accepted then 'accepted' else 'rejected' end;
begin
  if p_accepted is null or (p_accepted and p_reason is not null) or
     (not p_accepted and coalesce(length(trim(p_reason)),0) not between 1 and 500)
  then raise exception 'Invalid review outcome'; end if;
  select status into current_status from public.brickshift_runs where id=p_id for update;
  if not found then raise exception 'Run unavailable'; end if;
  if current_status=target then return target; end if;
  if current_status <> 'pending' then raise exception 'Run is not pending review'; end if;
  update public.brickshift_runs set status=target, rejection_reason=p_reason, reviewed_at=now() where id=p_id;
  return target;
end;
$$;

-- The only public read path exposes aggregate counts and public handles.
create function public.brickshift_leaderboard()
returns jsonb language sql stable security definer set search_path = '' as $$
  with counts as (
    select p.user_id, p.handle, count(r.id) as demos,
           coalesce(sum(r.frames::numeric / r.fps / 60),0) as minutes
    from public.brickshift_profiles p
    left join public.brickshift_runs r on r.user_id=p.user_id and r.status='accepted'
    group by p.user_id,p.handle
  ), ranked as (
    select *, rank() over(order by demos desc) as place from counts
  ), entries as (
    select *, jsonb_build_object('rank',case when demos > 0 then place end,
           'handle',handle,'demos',demos,'minutes',round(minutes,2)) as entry from ranked
  ), top_players as (
    select * from entries where demos > 0 order by place,lower(handle) limit 50
  )
  select jsonb_build_object(
    'leaders',coalesce((select jsonb_agg(entry order by place,lower(handle)) from top_players),'[]'::jsonb),
    'mine',(select entry from entries where user_id=auth.uid()),
    'total',(select coalesce(sum(demos),0) from counts));
$$;

revoke all on function public.brickshift_register_run(uuid,uuid,integer,integer,text,jsonb),
  public.brickshift_review_run(uuid,boolean,text), public.brickshift_submit_run(uuid),
  public.brickshift_leaderboard() from public, anon, authenticated, service_role;
grant execute on function public.brickshift_register_run(uuid,uuid,integer,integer,text,jsonb),
  public.brickshift_review_run(uuid,boolean,text) to service_role;
grant execute on function public.brickshift_submit_run(uuid) to authenticated;
grant execute on function public.brickshift_leaderboard() to anon, authenticated, service_role;

    and coalesce(artifact_sha256->>'front.mp4','') ~ '^[0-9a-f]{64} 'ready' check (status in ('ready','pending','accepted','rejected')),
  created_at timestamptz not null default now(),
  submitted_at timestamptz,
  reviewed_at timestamptz,
  rejection_reason text,
  check ((status = 'ready') = (submitted_at is null)),
  check ((status in ('accepted','rejected')) = (reviewed_at is not null)),
  check ((status = 'rejected') = (rejection_reason is not null)),
  check (rejection_reason is null or length(trim(rejection_reason)) between 1 and 500)
);
create index brickshift_runs_owner on public.brickshift_runs (user_id, created_at desc);
create index brickshift_runs_review_queue on public.brickshift_runs (submitted_at, id) where status = 'pending';

alter table public.brickshift_profiles enable row level security;
alter table public.brickshift_runs enable row level security;
revoke all on public.brickshift_profiles, public.brickshift_runs from public, anon, authenticated, service_role;
grant select on public.brickshift_profiles, public.brickshift_runs to authenticated, service_role;
grant insert (handle), update (handle) on public.brickshift_profiles to authenticated;
create policy brickshift_profile_read on public.brickshift_profiles for select to authenticated
  using (user_id = (select auth.uid()));
create policy brickshift_profile_create on public.brickshift_profiles for insert to authenticated
  with check (user_id = (select auth.uid()));
create policy brickshift_profile_rename on public.brickshift_profiles for update to authenticated
  using (user_id = (select auth.uid())) with check (user_id = (select auth.uid()));
create policy brickshift_run_read on public.brickshift_runs for select to authenticated
  using (user_id = (select auth.uid()));

insert into storage.buckets (id, name, public)
values ('brickshift-recordings','brickshift-recordings',false),
       ('brickshift-datasets','brickshift-datasets',false);
-- Only the simulator/worker writes. The shared export bucket has no client policies.
create policy brickshift_recording_read on storage.objects for select to authenticated
  using (bucket_id = 'brickshift-recordings' and (storage.foldername(name))[1] = (select auth.uid())::text);

create function public.brickshift_register_run(p_id uuid, p_user_id uuid, p_frames integer, p_fps integer, p_scene_version text, p_sha256 jsonb)
returns void language plpgsql security definer set search_path = '' as $$
begin
  insert into public.brickshift_runs(id,user_id,frames,fps,scene_version,artifact_sha256)
  values (p_id,p_user_id,p_frames,p_fps,p_scene_version,p_sha256)
  on conflict (id) do nothing;
  if not exists (
    select 1 from public.brickshift_runs
    where id=p_id and user_id=p_user_id and frames=p_frames and fps=p_fps and scene_version=p_scene_version and artifact_sha256=p_sha256
  ) then raise exception 'Run ID already registered with different metadata'; end if;
end;
$$;

create function public.brickshift_submit_run(p_id uuid)
returns text language plpgsql security definer set search_path = '' as $$
declare
  r public.brickshift_runs;
  prefix text;
begin
  select * into r from public.brickshift_runs where id=p_id and user_id=auth.uid() for update;
  if not found then raise exception 'Run unavailable'; end if;
  if r.status <> 'ready' then return r.status; end if;
  prefix := r.user_id::text || '/' || r.id::text || '/';
  if (select count(*) from storage.objects where bucket_id='brickshift-recordings'
      and name in (prefix || 'trajectory.parquet', prefix || 'front.mp4', prefix || 'handeye.mp4')) <> 3
  then raise exception 'Uploads are incomplete'; end if;
  update public.brickshift_runs set status='pending', submitted_at=now() where id=p_id;
  return 'pending';
end;
$$;

-- The validator calls this only after decoding both videos and checking the trajectory.
create function public.brickshift_review_run(p_id uuid, p_accepted boolean, p_reason text default null)
returns text language plpgsql security definer set search_path = '' as $$
declare
  current_status text;
  target text := case when p_accepted then 'accepted' else 'rejected' end;
begin
  if p_accepted is null or (p_accepted and p_reason is not null) or
     (not p_accepted and coalesce(length(trim(p_reason)),0) not between 1 and 500)
  then raise exception 'Invalid review outcome'; end if;
  select status into current_status from public.brickshift_runs where id=p_id for update;
  if not found then raise exception 'Run unavailable'; end if;
  if current_status=target then return target; end if;
  if current_status <> 'pending' then raise exception 'Run is not pending review'; end if;
  update public.brickshift_runs set status=target, rejection_reason=p_reason, reviewed_at=now() where id=p_id;
  return target;
end;
$$;

-- The only public read path exposes aggregate counts and public handles.
create function public.brickshift_leaderboard()
returns jsonb language sql stable security definer set search_path = '' as $$
  with counts as (
    select p.user_id, p.handle, count(r.id) as demos,
           coalesce(sum(r.frames::numeric / r.fps / 60),0) as minutes
    from public.brickshift_profiles p
    left join public.brickshift_runs r on r.user_id=p.user_id and r.status='accepted'
    group by p.user_id,p.handle
  ), ranked as (
    select *, rank() over(order by demos desc) as place from counts
  ), entries as (
    select *, jsonb_build_object('rank',case when demos > 0 then place end,
           'handle',handle,'demos',demos,'minutes',round(minutes,2)) as entry from ranked
  ), top_players as (
    select * from entries where demos > 0 order by place,lower(handle) limit 50
  )
  select jsonb_build_object(
    'leaders',coalesce((select jsonb_agg(entry order by place,lower(handle)) from top_players),'[]'::jsonb),
    'mine',(select entry from entries where user_id=auth.uid()),
    'total',(select coalesce(sum(demos),0) from counts));
$$;

revoke all on function public.brickshift_register_run(uuid,uuid,integer,integer,text,jsonb),
  public.brickshift_review_run(uuid,boolean,text), public.brickshift_submit_run(uuid),
  public.brickshift_leaderboard() from public, anon, authenticated, service_role;
grant execute on function public.brickshift_register_run(uuid,uuid,integer,integer,text,jsonb),
  public.brickshift_review_run(uuid,boolean,text) to service_role;
grant execute on function public.brickshift_submit_run(uuid) to authenticated;
grant execute on function public.brickshift_leaderboard() to anon, authenticated, service_role;

    and coalesce(artifact_sha256->>'handeye.mp4','') ~ '^[0-9a-f]{64} 'ready' check (status in ('ready','pending','accepted','rejected')),
  created_at timestamptz not null default now(),
  submitted_at timestamptz,
  reviewed_at timestamptz,
  rejection_reason text,
  check ((status = 'ready') = (submitted_at is null)),
  check ((status in ('accepted','rejected')) = (reviewed_at is not null)),
  check ((status = 'rejected') = (rejection_reason is not null)),
  check (rejection_reason is null or length(trim(rejection_reason)) between 1 and 500)
);
create index brickshift_runs_owner on public.brickshift_runs (user_id, created_at desc);
create index brickshift_runs_review_queue on public.brickshift_runs (submitted_at, id) where status = 'pending';

alter table public.brickshift_profiles enable row level security;
alter table public.brickshift_runs enable row level security;
revoke all on public.brickshift_profiles, public.brickshift_runs from public, anon, authenticated, service_role;
grant select on public.brickshift_profiles, public.brickshift_runs to authenticated, service_role;
grant insert (handle), update (handle) on public.brickshift_profiles to authenticated;
create policy brickshift_profile_read on public.brickshift_profiles for select to authenticated
  using (user_id = (select auth.uid()));
create policy brickshift_profile_create on public.brickshift_profiles for insert to authenticated
  with check (user_id = (select auth.uid()));
create policy brickshift_profile_rename on public.brickshift_profiles for update to authenticated
  using (user_id = (select auth.uid())) with check (user_id = (select auth.uid()));
create policy brickshift_run_read on public.brickshift_runs for select to authenticated
  using (user_id = (select auth.uid()));

insert into storage.buckets (id, name, public)
values ('brickshift-recordings','brickshift-recordings',false),
       ('brickshift-datasets','brickshift-datasets',false);
-- Only the simulator/worker writes. The shared export bucket has no client policies.
create policy brickshift_recording_read on storage.objects for select to authenticated
  using (bucket_id = 'brickshift-recordings' and (storage.foldername(name))[1] = (select auth.uid())::text);

create function public.brickshift_register_run(p_id uuid, p_user_id uuid, p_frames integer, p_fps integer, p_scene_version text, p_sha256 jsonb)
returns void language plpgsql security definer set search_path = '' as $$
begin
  insert into public.brickshift_runs(id,user_id,frames,fps,scene_version,artifact_sha256)
  values (p_id,p_user_id,p_frames,p_fps,p_scene_version,p_sha256)
  on conflict (id) do nothing;
  if not exists (
    select 1 from public.brickshift_runs
    where id=p_id and user_id=p_user_id and frames=p_frames and fps=p_fps and scene_version=p_scene_version and artifact_sha256=p_sha256
  ) then raise exception 'Run ID already registered with different metadata'; end if;
end;
$$;

create function public.brickshift_submit_run(p_id uuid)
returns text language plpgsql security definer set search_path = '' as $$
declare
  r public.brickshift_runs;
  prefix text;
begin
  select * into r from public.brickshift_runs where id=p_id and user_id=auth.uid() for update;
  if not found then raise exception 'Run unavailable'; end if;
  if r.status <> 'ready' then return r.status; end if;
  prefix := r.user_id::text || '/' || r.id::text || '/';
  if (select count(*) from storage.objects where bucket_id='brickshift-recordings'
      and name in (prefix || 'trajectory.parquet', prefix || 'front.mp4', prefix || 'handeye.mp4')) <> 3
  then raise exception 'Uploads are incomplete'; end if;
  update public.brickshift_runs set status='pending', submitted_at=now() where id=p_id;
  return 'pending';
end;
$$;

-- The validator calls this only after decoding both videos and checking the trajectory.
create function public.brickshift_review_run(p_id uuid, p_accepted boolean, p_reason text default null)
returns text language plpgsql security definer set search_path = '' as $$
declare
  current_status text;
  target text := case when p_accepted then 'accepted' else 'rejected' end;
begin
  if p_accepted is null or (p_accepted and p_reason is not null) or
     (not p_accepted and coalesce(length(trim(p_reason)),0) not between 1 and 500)
  then raise exception 'Invalid review outcome'; end if;
  select status into current_status from public.brickshift_runs where id=p_id for update;
  if not found then raise exception 'Run unavailable'; end if;
  if current_status=target then return target; end if;
  if current_status <> 'pending' then raise exception 'Run is not pending review'; end if;
  update public.brickshift_runs set status=target, rejection_reason=p_reason, reviewed_at=now() where id=p_id;
  return target;
end;
$$;

-- The only public read path exposes aggregate counts and public handles.
create function public.brickshift_leaderboard()
returns jsonb language sql stable security definer set search_path = '' as $$
  with counts as (
    select p.user_id, p.handle, count(r.id) as demos,
           coalesce(sum(r.frames::numeric / r.fps / 60),0) as minutes
    from public.brickshift_profiles p
    left join public.brickshift_runs r on r.user_id=p.user_id and r.status='accepted'
    group by p.user_id,p.handle
  ), ranked as (
    select *, rank() over(order by demos desc) as place from counts
  ), entries as (
    select *, jsonb_build_object('rank',case when demos > 0 then place end,
           'handle',handle,'demos',demos,'minutes',round(minutes,2)) as entry from ranked
  ), top_players as (
    select * from entries where demos > 0 order by place,lower(handle) limit 50
  )
  select jsonb_build_object(
    'leaders',coalesce((select jsonb_agg(entry order by place,lower(handle)) from top_players),'[]'::jsonb),
    'mine',(select entry from entries where user_id=auth.uid()),
    'total',(select coalesce(sum(demos),0) from counts));
$$;

revoke all on function public.brickshift_register_run(uuid,uuid,integer,integer,text,jsonb),
  public.brickshift_review_run(uuid,boolean,text), public.brickshift_submit_run(uuid),
  public.brickshift_leaderboard() from public, anon, authenticated, service_role;
grant execute on function public.brickshift_register_run(uuid,uuid,integer,integer,text,jsonb),
  public.brickshift_review_run(uuid,boolean,text) to service_role;
grant execute on function public.brickshift_submit_run(uuid) to authenticated;
grant execute on function public.brickshift_leaderboard() to anon, authenticated, service_role;
),
  status text not null default 'ready' check (status in ('ready','pending','accepted','rejected')),
  created_at timestamptz not null default now(),
  submitted_at timestamptz,
  reviewed_at timestamptz,
  rejection_reason text,
  check ((status = 'ready') = (submitted_at is null)),
  check ((status in ('accepted','rejected')) = (reviewed_at is not null)),
  check ((status = 'rejected') = (rejection_reason is not null)),
  check (rejection_reason is null or length(trim(rejection_reason)) between 1 and 500)
);
create index brickshift_runs_owner on public.brickshift_runs (user_id, created_at desc);
create index brickshift_runs_review_queue on public.brickshift_runs (submitted_at, id) where status = 'pending';

alter table public.brickshift_profiles enable row level security;
alter table public.brickshift_runs enable row level security;
revoke all on public.brickshift_profiles, public.brickshift_runs from public, anon, authenticated, service_role;
grant select on public.brickshift_profiles, public.brickshift_runs to authenticated, service_role;
grant insert (handle), update (handle) on public.brickshift_profiles to authenticated;
create policy brickshift_profile_read on public.brickshift_profiles for select to authenticated
  using (user_id = (select auth.uid()));
create policy brickshift_profile_create on public.brickshift_profiles for insert to authenticated
  with check (user_id = (select auth.uid()));
create policy brickshift_profile_rename on public.brickshift_profiles for update to authenticated
  using (user_id = (select auth.uid())) with check (user_id = (select auth.uid()));
create policy brickshift_run_read on public.brickshift_runs for select to authenticated
  using (user_id = (select auth.uid()));

insert into storage.buckets (id, name, public)
values ('brickshift-recordings','brickshift-recordings',false),
       ('brickshift-datasets','brickshift-datasets',false);
-- Only the simulator/worker writes. The shared export bucket has no client policies.
create policy brickshift_recording_read on storage.objects for select to authenticated
  using (bucket_id = 'brickshift-recordings' and (storage.foldername(name))[1] = (select auth.uid())::text);

create function public.brickshift_register_run(p_id uuid, p_user_id uuid, p_frames integer, p_fps integer, p_scene_version text, p_sha256 jsonb)
returns void language plpgsql security definer set search_path = '' as $$
begin
  insert into public.brickshift_runs(id,user_id,frames,fps,scene_version,artifact_sha256)
  values (p_id,p_user_id,p_frames,p_fps,p_scene_version,p_sha256)
  on conflict (id) do nothing;
  if not exists (
    select 1 from public.brickshift_runs
    where id=p_id and user_id=p_user_id and frames=p_frames and fps=p_fps and scene_version=p_scene_version and artifact_sha256=p_sha256
  ) then raise exception 'Run ID already registered with different metadata'; end if;
end;
$$;

create function public.brickshift_submit_run(p_id uuid)
returns text language plpgsql security definer set search_path = '' as $$
declare
  r public.brickshift_runs;
  prefix text;
begin
  select * into r from public.brickshift_runs where id=p_id and user_id=auth.uid() for update;
  if not found then raise exception 'Run unavailable'; end if;
  if r.status <> 'ready' then return r.status; end if;
  prefix := r.user_id::text || '/' || r.id::text || '/';
  if (select count(*) from storage.objects where bucket_id='brickshift-recordings'
      and name in (prefix || 'trajectory.parquet', prefix || 'front.mp4', prefix || 'handeye.mp4')) <> 3
  then raise exception 'Uploads are incomplete'; end if;
  update public.brickshift_runs set status='pending', submitted_at=now() where id=p_id;
  return 'pending';
end;
$$;

-- The validator calls this only after decoding both videos and checking the trajectory.
create function public.brickshift_review_run(p_id uuid, p_accepted boolean, p_reason text default null)
returns text language plpgsql security definer set search_path = '' as $$
declare
  current_status text;
  target text := case when p_accepted then 'accepted' else 'rejected' end;
begin
  if p_accepted is null or (p_accepted and p_reason is not null) or
     (not p_accepted and coalesce(length(trim(p_reason)),0) not between 1 and 500)
  then raise exception 'Invalid review outcome'; end if;
  select status into current_status from public.brickshift_runs where id=p_id for update;
  if not found then raise exception 'Run unavailable'; end if;
  if current_status=target then return target; end if;
  if current_status <> 'pending' then raise exception 'Run is not pending review'; end if;
  update public.brickshift_runs set status=target, rejection_reason=p_reason, reviewed_at=now() where id=p_id;
  return target;
end;
$$;

-- The only public read path exposes aggregate counts and public handles.
create function public.brickshift_leaderboard()
returns jsonb language sql stable security definer set search_path = '' as $$
  with counts as (
    select p.user_id, p.handle, count(r.id) as demos,
           coalesce(sum(r.frames::numeric / r.fps / 60),0) as minutes
    from public.brickshift_profiles p
    left join public.brickshift_runs r on r.user_id=p.user_id and r.status='accepted'
    group by p.user_id,p.handle
  ), ranked as (
    select *, rank() over(order by demos desc) as place from counts
  ), entries as (
    select *, jsonb_build_object('rank',case when demos > 0 then place end,
           'handle',handle,'demos',demos,'minutes',round(minutes,2)) as entry from ranked
  ), top_players as (
    select * from entries where demos > 0 order by place,lower(handle) limit 50
  )
  select jsonb_build_object(
    'leaders',coalesce((select jsonb_agg(entry order by place,lower(handle)) from top_players),'[]'::jsonb),
    'mine',(select entry from entries where user_id=auth.uid()),
    'total',(select coalesce(sum(demos),0) from counts));
$$;

revoke all on function public.brickshift_register_run(uuid,uuid,integer,integer,text,jsonb),
  public.brickshift_review_run(uuid,boolean,text), public.brickshift_submit_run(uuid),
  public.brickshift_leaderboard() from public, anon, authenticated, service_role;
grant execute on function public.brickshift_register_run(uuid,uuid,integer,integer,text,jsonb),
  public.brickshift_review_run(uuid,boolean,text) to service_role;
grant execute on function public.brickshift_submit_run(uuid) to authenticated;
grant execute on function public.brickshift_leaderboard() to anon, authenticated, service_role;
