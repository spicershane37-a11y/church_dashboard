-- SPDX-License-Identifier: AGPL-3.0-or-later
--
-- Migration 0011: the join of hardening fixes A and B
-- (giving/docs/build-notes/hardening/join-A-B.md). 0001 to 0010 are frozen. Everything here
-- is additive.
--
-- Safe while the previous program is still running (ENGINEERING-STANDARDS 3.3 item 11): one
-- new table the old program never reads, and new nullable columns it never writes.
-- Same rules as before (docs/dev/database-changes.md).

-- =======================================================================================
-- 1. Gifts in someone else's name (R3 F6)
-- =======================================================================================

-- The give page takes any email address. A gift or repeating gift set up there with no
-- signed-in session of that giver is attached to the address only as "unconfirmed": it is
-- charged (the payer agreed) and receipted to the address, with a link to confirm it and a
-- plain "This was not me" link. Until the address's owner confirms it, Manage My Giving shows
-- it only as "Is this yours?", it cannot be changed from there, and it is left off that
-- giver's year-end statement. "Not mine" detaches it: it is never shown or counted as that
-- giver's again, and a repeating gift is stopped.
--
-- One row per one-time gift (gift_id) or per repeating gift (schedule_id: its gifts follow
-- it). A gift or schedule with no row was not set up on the give page by someone else (made
-- before this migration, or by a later charge of a schedule): it counts as confirmed.
create table gift_claims (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  giver_id uuid not null,
  gift_id uuid,
  schedule_id uuid,
  status text not null default 'unconfirmed'
    check (status in ('unconfirmed', 'confirmed', 'not_mine')),
  created_at timestamptz not null,
  decided_at timestamptz,
  -- How the address's owner answered: from the emailed link, or signed in. 'session' at
  -- creation: the giver was signed in when the gift was set up.
  decided_by text check (decided_by in ('link', 'session')),
  unique (tenant_id, id),
  unique (tenant_id, gift_id),
  unique (tenant_id, schedule_id),
  foreign key (tenant_id, giver_id) references givers (tenant_id, id),
  foreign key (tenant_id, gift_id) references gifts (tenant_id, id),
  foreign key (tenant_id, giver_id, schedule_id) references schedules (tenant_id, giver_id, id),
  constraint gift_claims_one_subject check ((gift_id is null) <> (schedule_id is null)),
  constraint gift_claims_decided_together
    check ((status = 'unconfirmed') = (decided_at is null)
           and (decided_at is null) = (decided_by is null))
);
create index gift_claims_tenant_giver_schedule on gift_claims (tenant_id, giver_id, schedule_id);
comment on table gift_claims is
  'Whether the owner of the address a gift was given under confirmed it (R3 F6, migration 0011).';

-- An answer is given once: unconfirmed to confirmed or not_mine, nothing else changes; never
-- deleted.
create function gift_claims_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if tg_op = 'DELETE' then
      raise exception 'a claim is never deleted' using errcode = 'P0001';
    end if;
    if new.id is distinct from old.id or new.tenant_id is distinct from old.tenant_id
       or new.giver_id is distinct from old.giver_id or new.gift_id is distinct from old.gift_id
       or new.schedule_id is distinct from old.schedule_id
       or new.created_at is distinct from old.created_at then
      raise exception 'a claim names its gift and giver for good' using errcode = 'P0001';
    end if;
    if old.status <> 'unconfirmed' then
      raise exception 'a claim is answered once' using errcode = 'P0001';
    end if;
    return new;
  end
  $$;
create trigger gift_claims_guard
  before update or delete on gift_claims
  for each row execute function gift_claims_guard();
create trigger gift_claims_no_truncate
  before truncate on gift_claims
  for each statement execute function refuse_change();

alter table gift_claims enable row level security;
alter table gift_claims force row level security;
create policy tenant_isolation on gift_claims
  using (tenant_id = app_tenant_id()) with check (tenant_id = app_tenant_id());

revoke all on gift_claims from public;
grant select, insert on gift_claims to giving_app;
grant update (status, decided_at, decided_by) on gift_claims to giving_app;

-- How a gift stands for the giver it was given under: its schedule's claim, else its own,
-- else 'confirmed' (no claim).
create function gift_claim_status(p_gift uuid) returns text
  language sql stable
  set search_path = pg_catalog, public, pg_temp
  as $$
    select coalesce(
      (select c.status from public.gifts g
         join public.gift_claims c on c.tenant_id = g.tenant_id and c.schedule_id = g.schedule_id
        where g.id = p_gift),
      (select c.status from public.gift_claims c where c.gift_id = p_gift),
      'confirmed')
  $$;

-- =======================================================================================
-- 2. Invented givers against the small-group rule (R3 F5)
-- =======================================================================================

-- The card or bank fingerprint the processor reported for the money of a succeeded gift,
-- as a keyed hash under the church's index key (vault blind index, purpose
-- payer.fingerprint), with that key's version. Never the processor's value itself. The
-- small-group rule counts people as the smaller of distinct givers and distinct payers
-- (authz.people). Set once, with the move to succeeded; never changed.
alter table gifts add column payer_key bytea check (length(payer_key) = 32);
alter table gifts add column payer_key_version integer check (payer_key_version > 0);
alter table gifts add constraint gifts_payer_key_together
  check ((payer_key is null) = (payer_key_version is null));

create function gifts_payer_key_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if old.payer_key is not null and (new.payer_key is distinct from old.payer_key
        or new.payer_key_version is distinct from old.payer_key_version) then
      raise exception 'a gift''s payer is recorded once' using errcode = 'P0001';
    end if;
    return new;
  end
  $$;
create trigger gifts_payer_key_guard
  before update on gifts
  for each row execute function gifts_payer_key_guard();

-- Each church user's email address as a giver's would be indexed (vault blind index,
-- purpose giver.email, under the church's index key), so the small-group rule can leave out
-- of its count any giver who is the church's own officer, steward or bookkeeper.
alter table users add column giver_email_bidx bytea check (length(giver_email_bidx) = 32);
alter table users add column giver_email_bidx_key_version integer
  check (giver_email_bidx_key_version > 0);
alter table users add constraint users_giver_email_bidx_together
  check ((giver_email_bidx is null) = (giver_email_bidx_key_version is null));

-- =======================================================================================
-- Grants
-- =======================================================================================

revoke all on function gift_claims_guard(), gift_claim_status(uuid), gifts_payer_key_guard()
  from public;
grant execute on function gift_claim_status(uuid) to giving_app;
