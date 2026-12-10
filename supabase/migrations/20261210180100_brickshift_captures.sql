-- A submitted capture is the trusted workcell's verified numerical trajectory. The worker
-- reconstructs camera views from the same pre-action poses and stages the three artifacts.
create table public.brickshift_captures (
  id uuid primary key,
  user_id uuid not null references public.brickshift_profiles(user_id) on delete cascade,
  frames integer not null check (frames > 0),
  source_sha256 text not null check (source_sha256 ~ '^[0-9a-f]{64}$'),
  scene_version text not null,
  created_at timestamptz not null default now(),
  finished_at timestamptz,
  error text
);
create index brickshift_captures_queue on public.brickshift_captures (created_at, id) where finished_at is null;
alter table public.brickshift_captures enable row level security;
revoke all on public.brickshift_captures from public, anon, authenticated, service_role;
grant select on public.brickshift_captures to authenticated, service_role;
grant insert on public.brickshift_captures to service_role;
create policy brickshift_capture_owner on public.brickshift_captures for select to authenticated
  using (user_id=(select auth.uid()));

create function public.brickshift_finish_capture(p_id uuid, p_error text default null)
returns void language plpgsql security definer set search_path='' as $$
declare
  capture public.brickshift_captures;
  prefix text;
begin
  select * into strict capture from public.brickshift_captures where id=p_id for update;
  if capture.finished_at is not null then return; end if;
  if p_error is null then
    prefix := capture.user_id::text || '/' || capture.id::text || '/';
    if (select count(*) from storage.objects where bucket_id='brickshift-recordings' and
      name in (prefix || 'front.mp4', prefix || 'handeye.mp4', prefix || 'trajectory.parquet')) <> 3
      then raise exception 'Uploads are incomplete'; end if;
    update public.brickshift_runs set status='pending',submitted_at=now()
      where id=p_id and user_id=capture.user_id and frames=capture.frames and status='ready';
    if not found and not exists (select 1 from public.brickshift_runs where id=p_id and user_id=capture.user_id and status<>'ready')
      then raise exception 'Prepared run missing'; end if;
  end if;
  update public.brickshift_captures set finished_at=now(), error=left(p_error,500) where id=p_id;
end;
$$;
revoke all on function public.brickshift_finish_capture(uuid,text) from public, anon, authenticated;
grant execute on function public.brickshift_finish_capture(uuid,text) to service_role;
