-- SPDX-License-Identifier: AGPL-3.0-or-later
--
-- Migration 0006: the follow-ups after the join of I1-web and I1-ops
-- (giving/docs/build-notes/followups.md). 0001 to 0005 are frozen; everything here is
-- additive.
--
-- Safe while the previous program is still running (ENGINEERING-STANDARDS 3.3 item 11): the
-- old program already refuses to archive a fund with live schedules and never writes a
-- schedule for an archived fund on purpose, so the triggers refuse only the race the old
-- program could lose; the new table is read and written only by the new program. Same rules
-- as before (docs/dev/database-changes.md).

-- =======================================================================================
-- 1. A fund and its live repeating gifts (decision 34; join note section 7 item 7)
-- =======================================================================================

-- A schedule is "live" while it may still take a gift: pending_setup, active or paused
-- (contracts.ledger / ledger.repository.LIVE_SCHEDULE_STATUSES).
create function schedule_is_live(status text) returns boolean
  language sql immutable parallel safe
  set search_path = pg_catalog, pg_temp
  as $$ select status in ('pending_setup', 'active', 'paused') $$;

-- A schedule that becomes live (written live, moved to live from cancelled or blocked, or
-- moved to another fund while live) needs an active fund. The fund row is locked FOR SHARE
-- first, so an archive of that fund running at the same moment either finished before (and
-- is seen here) or waits for this transaction (and then sees this schedule: the trigger
-- below reads with a fresh snapshot, the program's READ COMMITTED).
create function schedules_fund_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    fund_status text;
  begin
    if not schedule_is_live(new.status) then
      return new;
    end if;
    if tg_op = 'UPDATE' then
      if schedule_is_live(old.status) and old.fund_id = new.fund_id then
        return new;
      end if;
    end if;
    select f.status into fund_status from public.funds f
      where f.tenant_id = new.tenant_id and f.id = new.fund_id
      for share;
    if fund_status = 'archived' then
      raise exception 'a repeating gift cannot be live on an archived fund'
        using errcode = 'P0001';
    end if;
    return new;
  end
  $$;

create trigger schedules_fund_guard before insert or update of status, fund_id on schedules
  for each row execute function schedules_fund_guard();

-- A fund is archived only while no live schedule names it. The update holds the fund row's
-- lock, so a schedule being written for it either committed before (and is seen) or waits
-- for this transaction (and then sees the fund archived, above).
create function funds_archive_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if new.status = 'archived' and old.status <> 'archived' and exists (
      select 1 from public.schedules s
      where s.tenant_id = new.tenant_id and s.fund_id = new.id
        and schedule_is_live(s.status)
    ) then
      raise exception 'a fund with live repeating gifts cannot be archived'
        using errcode = 'P0001';
    end if;
    return new;
  end
  $$;

create trigger funds_archive_guard before update of status on funds
  for each row execute function funds_archive_guard();

-- =======================================================================================
-- 2. A deposit's split, decided once (decision 13; follow-ups note items 1 and 2)
-- =======================================================================================

-- Whether a payout is shown to officers and the bookkeeper by fund (and its corrections
-- apart or folded into the fund rows) or total only. Decided once by authz.deposits
-- .plan_splits when the payout is ready, with the threshold then in force, and never
-- changed: a split once hidden stays hidden and one once shown stays shown, so what was
-- shown is always taken into account (contracts.authz.DepositsApi). No giver ids, counts or
-- amounts are stored.
create table deposit_splits (
  tenant_id uuid not null references tenants (id),
  payout_id uuid not null,
  split text not null check (split in ('hidden', 'shown', 'shown_corrections_apart')),
  threshold integer not null check (threshold between 3 and 100),
  decided_at timestamptz not null,
  unique (tenant_id, payout_id),
  foreign key (tenant_id, payout_id) references payouts (tenant_id, id)
);
create index deposit_splits_tenant_id on deposit_splits (tenant_id);
create index deposit_splits_payout on deposit_splits (tenant_id, payout_id);
comment on table deposit_splits is
  'How each payout is shown to church screens, decided once (authz.deposits; migration 0006).';

create trigger deposit_splits_append_only before update or delete on deposit_splits
  for each row execute function refuse_change();
create trigger deposit_splits_no_truncate before truncate on deposit_splits
  for each statement execute function refuse_change();

alter table deposit_splits enable row level security;
alter table deposit_splits force row level security;
create policy tenant_isolation on deposit_splits
  using (tenant_id = app_tenant_id()) with check (tenant_id = app_tenant_id());

revoke all on deposit_splits from public;
grant select, insert on deposit_splits to giving_app;

revoke all on function schedule_is_live(text) from public;
revoke all on function schedules_fund_guard() from public;
revoke all on function funds_archive_guard() from public;
grant execute on function schedule_is_live(text) to giving_app;
