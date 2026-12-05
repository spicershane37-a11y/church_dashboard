-- SPDX-License-Identifier: AGPL-3.0-or-later
--
-- Migration 0003: what the integration of the eleven fix-phase packages needed
-- (giving/docs/build-notes/integration-seams.md). 0001 and 0002 are frozen; everything here
-- is additive or tightening.
--
-- Same rules as 0001 and 0002 (docs/dev/database-changes.md): every new church table has
-- tenant_id, unique (tenant_id, id), composite foreign keys, row-level security ENABLED and
-- FORCED with the tenant_isolation policy, an index on tenant_id and every foreign key, only
-- the grants it needs. Every new function fixes its search_path and is not executable by
-- PUBLIC.

-- =======================================================================================
-- 1. Re-sealing under a church's newer seal key
-- =======================================================================================

-- A stored sealed value may be replaced only by one sealed under the church's current seal
-- key, newer than the one it replaces (a key rotation's re-seal, vault/rotation.py). The
-- database cannot see the plain text, so it cannot prove the words are the same; it can
-- prove the change is a step forward to the current key and nothing else about the row
-- moved (the callers' guards below), and the resealers compare and swap.
create function sealed_value_upgrade(tenant uuid, old_value bytea, new_value bytea)
  returns boolean
  language sql stable
  set search_path = pg_catalog, public, pg_temp
  as $$
    select old_value is not null and new_value is not null
       and public.sealed_key_version(old_value) is not null
       and public.sealed_key_version(new_value) > public.sealed_key_version(old_value)
       and public.sealed_key_version(new_value) = (
         select max(k.version) from public.tenant_keys k
         where k.tenant_id = tenant and k.kind = 'seal')
  $$;

-- =======================================================================================
-- 2. Deposit acknowledgement notes: written once, re-sealed on key rotation (decision 8)
-- =======================================================================================

-- 0001: no line of a signed month changes. Now: except a re-seal of its note, which changes
-- nothing but the note's key.
create or replace function payout_lines_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    arrival date;
  begin
    perform public.lock_church_payouts(new.tenant_id);
    if tg_op = 'UPDATE'
       and new.ack_note_sealed is distinct from old.ack_note_sealed
       and to_jsonb(new) - 'ack_note_sealed' = to_jsonb(old) - 'ack_note_sealed'
       and public.sealed_value_upgrade(old.tenant_id, old.ack_note_sealed, new.ack_note_sealed)
    then
      return new;
    end if;
    select p.arrival_date into arrival from public.payouts p
      where p.tenant_id = new.tenant_id and p.id = new.payout_id;
    if arrival is not null and public.month_is_signed(new.tenant_id, arrival) then
      raise exception 'the month of this payout is signed off; its lines cannot change'
        using errcode = 'P0001';
    end if;
    return new;
  end
  $$;

create or replace function payout_lines_ack_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if old.ack_code is not null and (new.ack_code is distinct from old.ack_code
         or new.ack_by is distinct from old.ack_by or new.ack_at is distinct from old.ack_at
         or (new.ack_note_sealed is distinct from old.ack_note_sealed
             and not public.sealed_value_upgrade(old.tenant_id, old.ack_note_sealed,
                                                 new.ack_note_sealed))) then
      raise exception 'a deposit line is acknowledged once' using errcode = 'P0001';
    end if;
    return new;
  end
  $$;

create or replace function payout_status_changes_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if tg_op = 'DELETE' then
      raise exception 'a payout status change is never deleted' using errcode = 'P0001';
    end if;
    if old.ack_code is not null
       and to_jsonb(new) - 'ack_note_sealed' = to_jsonb(old) - 'ack_note_sealed'
       and public.sealed_value_upgrade(old.tenant_id, old.ack_note_sealed, new.ack_note_sealed)
    then
      return new;  -- a re-seal of the note under the current key
    end if;
    if old.ack_code is not null
       or new.tenant_id is distinct from old.tenant_id or new.id is distinct from old.id
       or new.payout_id is distinct from old.payout_id
       or new.from_status is distinct from old.from_status
       or new.to_status is distinct from old.to_status
       or new.seen_at is distinct from old.seen_at then
      raise exception 'a payout status change is only acknowledged, once' using errcode = 'P0001';
    end if;
    return new;
  end
  $$;

-- =======================================================================================
-- 3. The outbox: a recipient wiped for an erased giver, or re-sealed; a finished row stays
--    finished (review notify N6, N16)
-- =======================================================================================

create function outbox_emails_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if old.status <> 'queued' and new.status is distinct from old.status then
      raise exception 'an email that was sent, given up or cancelled stays so'
        using errcode = 'P0001';
    end if;
    if new.recipient_sealed is distinct from old.recipient_sealed
       and not (new.status = 'cancelled' and old.status in ('queued', 'cancelled'))
       and not public.sealed_value_upgrade(old.tenant_id, old.recipient_sealed,
                                           new.recipient_sealed) then
      raise exception 'an email''s recipient changes only to wipe a cancelled one or re-seal it'
        using errcode = 'P0001';
    end if;
    return new;
  end
  $$;
create trigger outbox_emails_guard
  before update on outbox_emails
  for each row execute function outbox_emails_guard();

-- =======================================================================================
-- 4. A disabled user is never brought back; a new invitation makes a fresh account
--    (lead decision at the integration)
-- =======================================================================================

alter table users drop constraint users_tenant_id_email_bidx_key;
create unique index users_email_once_while_not_disabled
  on users (tenant_id, email_bidx) where status <> 'disabled';
create index users_email_bidx on users (tenant_id, email_bidx);

create or replace function users_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if old.totp_last_step is not null
       and (new.totp_last_step is null or new.totp_last_step < old.totp_last_step) then
      raise exception 'the last accepted authenticator step only goes up' using errcode = 'P0001';
    end if;
    if new.tenant_id is distinct from old.tenant_id then
      raise exception 'a user''s church never changes' using errcode = 'P0001';
    end if;
    if old.status = 'disabled' and new.status <> 'disabled' then
      raise exception 'a disabled user is never brought back; invite them again'
        using errcode = 'P0001';
    end if;
    return new;
  end
  $$;

-- =======================================================================================
-- 5. The last payout pull of each processor account (review reconcile F5): month sign-off
--    needs a complete pull after the month settled, even for a month with no payout.
--    Replaces the payouts.updated_at stand-in.
-- =======================================================================================

create table payout_pulls (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  provider_account_id uuid not null,
  -- The pull asked the processor for payouts arriving from this day on.
  pulled_from date not null,
  finished_at timestamptz not null,
  unique (tenant_id, id),
  foreign key (tenant_id, provider_account_id) references provider_accounts (tenant_id, id)
);
create index payout_pulls_tenant_id on payout_pulls (tenant_id);
create index payout_pulls_account on payout_pulls (tenant_id, provider_account_id, finished_at);
comment on table payout_pulls is
  'One row per processor account each time a payout pull read every payout of it without '
  'a failure (reconcile). Append-only.';
create trigger payout_pulls_append_only
  before update or delete on payout_pulls
  for each row execute function refuse_change();
create trigger payout_pulls_no_truncate
  before truncate on payout_pulls
  for each statement execute function refuse_change();

alter table payout_pulls enable row level security;
alter table payout_pulls force row level security;
create policy tenant_isolation on payout_pulls
  using (tenant_id = app_tenant_id()) with check (tenant_id = app_tenant_id());

-- =======================================================================================
-- 6. A stuck catch-up of one processor account is its own kind (webhooks shared problem 5)
-- =======================================================================================

alter table stuck_items drop constraint stuck_items_kind_check;
alter table stuck_items add constraint stuck_items_kind_check
  check (kind in ('checkout_expiry', 'scheduled_gift', 'unknown_attempt', 'provider_event',
                  'payout', 'outbox_email', 'statement', 'sign_in_request',
                  'events_catch_up'));

-- =======================================================================================
-- 7. Grants
-- =======================================================================================

revoke all on payout_pulls from public;
grant select, insert on payout_pulls to giving_app;

grant update (recipient_sealed) on outbox_emails to giving_app;

revoke all on function sealed_value_upgrade(uuid, bytea, bytea), outbox_emails_guard()
  from public;
grant execute on function sealed_value_upgrade(uuid, bytea, bytea) to giving_app;
grant execute on function outbox_emails_guard() to giving_app;
