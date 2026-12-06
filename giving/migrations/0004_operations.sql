-- SPDX-License-Identifier: AGPL-3.0-or-later
--
-- Migration 0004: what the operations layer (I1, giving/src/giving/ops) and the follow-ups left
-- by the integration needed (giving/docs/build-notes/integration-seams.md sections 6 and 7;
-- giving/docs/build-notes/i1-ops.md). 0001 to 0003 are frozen; everything here is additive,
-- or replaces a function with one that allows exactly one more thing.
--
-- Safe while the previous program is still running (ENGINEERING-STANDARDS 3.3 item 11): new
-- columns have defaults the old program never reads, the new switch row is read by the old
-- program's switch reader as an unknown name and ignored, and the replaced functions refuse
-- nothing the old program does. Same rules as before (docs/dev/database-changes.md): row-level
-- security ENABLED and FORCED on the new table, every function fixes its search_path and is
-- not executable by PUBLIC, only the grants each table needs.

-- =======================================================================================
-- 1. A payment that needed the giver and later succeeds (or fails) moves its attempt too
-- =======================================================================================

-- contracts.ledger.ATTEMPT_TRANSITIONS (a test compares the two). New: requires_action ->
-- succeeded (the giver authenticated late and the money was taken: the gift is recorded
-- succeeded and its attempt with it), requires_action -> failed (the processor canceled that
-- payment: it can never take money now). A payment that failed is not final at the processor
-- (lead decision after I1-ops). Integration-seams section 6 item 2.
create or replace function attempt_transition_allowed(from_status text, to_status text)
  returns boolean
  language sql immutable parallel safe
  set search_path = pg_catalog, pg_temp
  as $$
    select (from_status, to_status) in (
      ('started', 'succeeded'), ('started', 'processing'), ('started', 'requires_action'),
      ('started', 'failed'), ('started', 'unknown'), ('started', 'not_sent'),
      ('started', 'expired'),
      ('unknown', 'succeeded'), ('unknown', 'processing'), ('unknown', 'requires_action'),
      ('unknown', 'failed'), ('unknown', 'not_sent'),
      ('processing', 'succeeded'), ('processing', 'failed'),
      ('requires_action', 'succeeded'), ('requires_action', 'failed')
    )
  $$;

-- 0001's guard, with one change: a finished attempt never changes, except that an attempt
-- that ended requires_action **carrying a payment** may move once more, to succeeded or
-- failed, through that same payment (the request columns are still frozen above it).
create or replace function gift_attempts_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    gift record;
    last_no integer;
  begin
    if tg_op = 'DELETE' then
      raise exception 'attempts are never deleted' using errcode = 'P0001';
    end if;
    if tg_op = 'INSERT' then
      if new.status <> 'started' then
        raise exception 'an attempt is written as started, before the processor is asked'
          using errcode = 'P0001';
      end if;
      select g.status, g.total_cents, g.provider_account_id into gift from public.gifts g
        where g.tenant_id = new.tenant_id and g.id = new.gift_id
        for update;
      if gift.status not in ('created', 'pending', 'failed') then
        raise exception 'a % gift takes no new attempt', gift.status using errcode = 'P0001';
      end if;
      if new.amount_cents <> gift.total_cents
         or new.provider_account_id is distinct from gift.provider_account_id then
        raise exception 'an attempt asks for exactly the gift''s total on the gift''s account'
          using errcode = 'P0001';
      end if;
      select max(a.attempt_no) into last_no from public.gift_attempts a
        where a.tenant_id = new.tenant_id and a.gift_id = new.gift_id;
      if new.attempt_no <> coalesce(last_no, 0) + 1 then
        raise exception 'attempt numbers run 1, 2, 3 ...; this one must be %',
          coalesce(last_no, 0) + 1
          using errcode = 'P0001';
      end if;
      return new;
    end if;
    if new.tenant_id is distinct from old.tenant_id
       or new.gift_id is distinct from old.gift_id
       or new.attempt_no is distinct from old.attempt_no
       or new.kind is distinct from old.kind
       or new.provider_account_id is distinct from old.provider_account_id
       or new.amount_cents is distinct from old.amount_cents
       or new.idempotency_key is distinct from old.idempotency_key
       or new.started_at is distinct from old.started_at
       or (old.payment_ref is not null and new.payment_ref is distinct from old.payment_ref)
       or (old.checkout_ref is not null
           and new.checkout_ref is distinct from old.checkout_ref) then
      raise exception 'an attempt''s request never changes once written'
        using errcode = 'P0001';
    end if;
    if new.status is distinct from old.status
       and not public.attempt_transition_allowed(old.status, new.status) then
      raise exception 'attempt status cannot move from % to %', old.status, new.status
        using errcode = 'P0001';
    end if;
    if old.status not in ('started', 'unknown', 'processing')
       and to_jsonb(new) is distinct from to_jsonb(old)
       and not (old.status = 'requires_action' and old.payment_ref is not null
                and new.status in ('succeeded', 'failed')) then
      raise exception 'a finished attempt never changes' using errcode = 'P0001';
    end if;
    return new;
  end
  $$;

-- =======================================================================================
-- 2. When a church first became active (integration-seams section 7; P01 shared problem 2)
-- =======================================================================================

-- Set once, by set_tenant_status, the first time the church becomes active; never changed or
-- cleared. The jobs that could touch money skip a church that was never active
-- (TenancyApi.churches_for_jobs), which 0001 to 0003 could only guess from updated_at.
alter table tenants add column activated_at timestamptz;
alter table tenants add constraint tenants_activated_after_created
  check (activated_at is null or activated_at >= created_at);

-- Churches that already moved: as the old guess did (a church that is not pending, or that
-- ever moved, may have money in flight; visiting one too many is safe, too few is not).
update tenants set activated_at = updated_at
  where activated_at is null and (status <> 'pending' or updated_at <> created_at);

create function tenants_activated_at_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if old.activated_at is not null
       and new.activated_at is distinct from old.activated_at then
      raise exception 'when a church first became active never changes' using errcode = 'P0001';
    end if;
    return new;
  end
  $$;
create trigger tenants_activated_at_guard
  before update on tenants
  for each row execute function tenants_activated_at_guard();

-- 0002's set_tenant_status, which now also stamps activated_at the first time.
create or replace function set_tenant_status(p_tenant uuid, p_status text, p_at timestamptz)
  returns void
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    current_status text;
    saved text := coalesce(current_setting('app.tenant_id', true), '');
    ready boolean;
  begin
    if not (public.app_is_service() or p_tenant = public.app_tenant_id()) then
      raise exception 'no such church' using errcode = 'P0002';
    end if;
    select t.status into current_status from public.tenants t where t.id = p_tenant for update;
    if current_status is null then
      raise exception 'no such church' using errcode = 'P0002';
    end if;
    if not public.tenant_transition_allowed(current_status, p_status) then
      raise exception 'church status cannot move from % to %', current_status, p_status
        using errcode = 'P0001';
    end if;
    if not public.app_is_service()
       and (current_status, p_status) not in (('pending', 'active'), ('active', 'pending')) then
      raise exception 'only the operator moves a church from % to %', current_status, p_status
        using errcode = '42501';
    end if;
    if p_status = 'active' then
      perform set_config('app.tenant_id', p_tenant::text, true);
      ready := public.church_ready_to_activate(p_tenant, p_at);
      perform set_config('app.tenant_id', saved, true);
      if not ready then
        raise exception 'a church becomes active only with a verified, safe processor account,'
                        ' a complete profile, its data keys and an active officer'
          using errcode = 'P0001';
      end if;
    end if;
    update public.tenants
      set status = p_status, updated_at = p_at,
          activated_at = coalesce(activated_at, case when p_status = 'active' then p_at end)
      where id = p_tenant;
  end
  $$;

-- =======================================================================================
-- 3. A processor account whose payouts cannot be listed is its own kind of stuck item
-- =======================================================================================

-- contracts.stuck.StuckKind.PAYOUT_ACCOUNT (integration-seams section 7). Reconcile used
-- 'payout' with the subject 'account:<id>'; such rows move to the new kind. And
-- StuckKind.OPS_JOB: an operations job (giving.ops.jobs) that failed for one church, its
-- subject the job's name, so one failing church is counted and set aside like any item (R1, R2).
alter table stuck_items drop constraint stuck_items_kind_check;
alter table stuck_items add constraint stuck_items_kind_check
  check (kind in ('checkout_expiry', 'scheduled_gift', 'unknown_attempt', 'provider_event',
                  'payout', 'outbox_email', 'statement', 'sign_in_request',
                  'events_catch_up', 'payout_account', 'ops_job'));
-- Row security binds the owner too, so each church's rows are moved with that church set.
do $$
declare
  t uuid;
begin
  for t in select id from tenants loop
    perform set_config('app.tenant_id', t::text, true);
    update stuck_items set kind = 'payout_account', subject_id = substr(subject_id, 9)
      where kind = 'payout' and subject_id like 'account:%';
  end loop;
  perform set_config('app.tenant_id', '', true);
end
$$;

-- =======================================================================================
-- 4. The outgoing-mail off switch, service-wide and per church (ENGINEERING-STANDARDS S21)
-- =======================================================================================

-- contracts.states.GlobalSwitch.OUTGOING_MAIL: the jobs that send mail (outbox delivery,
-- the sign-in queue) do nothing while it is off; what is queued stays queued.
alter table service_switches drop constraint service_switches_name_check;
alter table service_switches add constraint service_switches_name_check
  check (name in ('all_giving', 'recurring_runs', 'outgoing_mail'));
-- Rows of this table are made only by migrations, as giving_owner (giving_app may not insert).
create policy owner_adds_switches on service_switches for insert to giving_owner
  with check (true);
insert into service_switches (name, is_off, reason_code, changed_at, changed_by)
  values ('outgoing_mail', false, null, now(), 'migration')
  on conflict (name) do nothing;

-- The church's own: TenantSettings.mail_paused (written only by P01, like its other switches).
alter table tenant_settings add column mail_paused boolean not null default false;
grant update (mail_paused) on tenant_settings to giving_app;

-- =======================================================================================
-- 5. The state of each operations job (ops.jobs; the readiness page reads it)
-- =======================================================================================

-- One row per job, across churches: whether a runner holds it now, and how its last run
-- ended. The runner's advisory lock (contracts.scheduler.LockName.OPS_JOB) decides who runs;
-- running_since only shows it. Service scope only; no church data.
create table job_state (
  job text primary key check (job ~ '^[a-z][a-z0-9_]{0,63}$'),
  running_since timestamptz,
  last_started_at timestamptz not null,
  last_finished_at timestamptz,
  last_outcome text check (last_outcome in ('ok', 'failed')),
  last_ok_at timestamptz,
  churches_visited integer not null default 0 check (churches_visited >= 0),
  churches_failed integer not null default 0 check (churches_failed >= 0),
  check (churches_failed <= churches_visited),
  check ((last_outcome is null) = (last_finished_at is null)),
  check (last_ok_at is null or last_outcome is not null)
);
comment on table job_state is
  'Each operations job: whether it is running and how its last run ended (ops.jobs).';

alter table job_state enable row level security;
alter table job_state force row level security;
create policy service_only on job_state
  using (app_is_service()) with check (app_is_service());

revoke all on job_state from public;
grant select, insert, update on job_state to giving_app;

-- New functions are callable by giving_app only (0001's rule for every function).
revoke all on function tenants_activated_at_guard() from public;
