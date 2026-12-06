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

revoke all on function schedule_is_live(text) from public;
revoke all on function schedules_fund_guard() from public;
revoke all on function funds_archive_guard() from public;
grant execute on function schedule_is_live(text) to giving_app;
