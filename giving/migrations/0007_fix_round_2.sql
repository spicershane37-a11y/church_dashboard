-- SPDX-License-Identifier: AGPL-3.0-or-later
--
-- Migration 0007: the second fix round (giving/docs/build-notes/fix-round-2.md). 0001 to
-- 0006 are frozen; everything here is additive.
--
-- Safe while the previous program is still running (ENGINEERING-STANDARDS 3.3 item 11): the
-- new tables are read and written only by the new program; the old program keeps writing
-- what it wrote before. Same rules as before (docs/dev/database-changes.md).

-- =======================================================================================
-- 1. Totals snapshots align with deposits (fix-round-2 C1)
-- =======================================================================================

-- Which pulled payout each totals snapshot counted, year by year. A snapshot counts only
-- money paid out in deposits already pulled (authz.totals): its window is a set of whole
-- payouts, so no deposit straddles two windows. A payout is counted once for each year it
-- holds money of, by the first snapshot of that year that counted it; never changed.
create table totals_payouts (
  tenant_id uuid not null references tenants (id),
  snapshot_id uuid not null,
  payout_id uuid not null,
  year integer not null check (year between 2000 and 2200),
  unique (tenant_id, payout_id, year),
  foreign key (tenant_id, snapshot_id) references totals_snapshots (tenant_id, id),
  foreign key (tenant_id, payout_id) references payouts (tenant_id, id)
);
create index totals_payouts_tenant_id on totals_payouts (tenant_id);
create index totals_payouts_snapshot on totals_payouts (tenant_id, snapshot_id);
comment on table totals_payouts is
  'The payouts each totals snapshot counted, by year (authz.totals; migration 0007).';

create trigger totals_payouts_append_only before update or delete on totals_payouts
  for each row execute function refuse_change();
create trigger totals_payouts_no_truncate before truncate on totals_payouts
  for each statement execute function refuse_change();

alter table totals_payouts enable row level security;
alter table totals_payouts force row level security;
create policy tenant_isolation on totals_payouts
  using (tenant_id = app_tenant_id()) with check (tenant_id = app_tenant_id());

revoke all on totals_payouts from public;
grant select, insert on totals_payouts to giving_app;

-- =======================================================================================
-- 2. Late money on a gift closed "outcome never confirmed" (fix-round-2 C2; rule R4)
-- =======================================================================================

-- 0004's list, with one move more: not_sent -> succeeded. A charge whose answer was lost
-- and that the processor could not find within the window is closed not_sent and its gift
-- failed with no retry (decision 2). If its payment later shows taken (an event, the
-- catch-up, the held-payments job or an officer asking the processor), the money is
-- recorded through that attempt (contracts.ledger.ATTEMPT_TRANSITIONS; a test compares).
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
      ('requires_action', 'succeeded'), ('requires_action', 'failed'),
      ('not_sent', 'succeeded')
    )
  $$;

-- 0004's guard, with one change: a not_sent attempt may move once, to succeeded, naming
-- the payment that took the money, and only while its gift is failed (so a gift paid by
-- another attempt meanwhile never takes this money: that is an unmatched payment). Never a
-- new charge: an attempt row is still written only as started.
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
    if old.status = 'not_sent' and new.status = 'succeeded' then
      if new.payment_ref is null then
        raise exception 'an attempt never confirmed succeeds only naming its payment'
          using errcode = 'P0001';
      end if;
      select g.status into gift from public.gifts g
        where g.tenant_id = new.tenant_id and g.id = new.gift_id;
      if gift.status <> 'failed' then
        raise exception 'an attempt never confirmed succeeds only while its gift is failed'
          using errcode = 'P0001';
      end if;
    end if;
    if old.status not in ('started', 'unknown', 'processing')
       and to_jsonb(new) is distinct from to_jsonb(old)
       and not (old.status = 'requires_action' and old.payment_ref is not null
                and new.status in ('succeeded', 'failed'))
       and not (old.status = 'not_sent' and new.status = 'succeeded') then
      raise exception 'a finished attempt never changes' using errcode = 'P0001';
    end if;
    return new;
  end
  $$;

-- =======================================================================================
-- 3. Rate-limit buckets kept for their own window (fix-round-2 C3)
-- =======================================================================================

-- When a bucket may be deleted: two of its own limit's windows after its window started
-- (auth.ratelimit). Before, every bucket of a scope was kept for two of that scope's
-- longest windows, so one daily limit kept every hourly bucket for two days. Buckets
-- written before this migration have none and are kept as before.
alter table rate_buckets add column keep_until timestamptz;
alter table rate_buckets_global add column keep_until timestamptz;
alter table rate_buckets add constraint rate_buckets_keep_after_start
  check (keep_until is null or keep_until > window_start);
alter table rate_buckets_global add constraint rate_buckets_global_keep_after_start
  check (keep_until is null or keep_until > window_start);
create index rate_buckets_keep_until on rate_buckets (tenant_id, keep_until);
create index rate_buckets_global_keep_until on rate_buckets_global (keep_until);

-- =======================================================================================
-- 4. Policy proposals: their own table, written only through database functions
--    (fix-round-2 C4; screens note decision 1)
-- =======================================================================================

-- A privacy change one officer proposed and a different officer must approve within its
-- lifetime (tenancy.admin). Its number is the seq of its policy.proposed entry in the
-- church's record, which the functions below write in the same statement; approval and
-- withdrawal write policy.approved / policy.withdrawn the same way. The database itself
-- refuses an approval by the proposer, and an approval unless both are active officers.
create table policy_proposals (
  tenant_id uuid not null references tenants (id),
  seq bigint not null check (seq > 0),
  proposed_by uuid not null,
  proposed_at timestamptz not null,
  expires_at timestamptz not null,
  policy jsonb not null check (jsonb_typeof(policy) = 'object'),
  base_hash text not null check (base_hash ~ '^[0-9a-f]{64}$'),
  status text not null default 'pending'
    check (status in ('pending', 'approved', 'withdrawn', 'lapsed')),
  decided_by uuid,
  decided_at timestamptz,
  primary key (tenant_id, seq),
  foreign key (tenant_id, proposed_by) references users (tenant_id, id),
  foreign key (tenant_id, decided_by) references users (tenant_id, id),
  check (expires_at > proposed_at),
  check ((status in ('approved', 'withdrawn')) = (decided_by is not null)),
  check ((decided_by is null) = (decided_at is null)),
  constraint policy_proposals_approver_is_not_proposer
    check (status <> 'approved' or decided_by <> proposed_by)
);
create unique index policy_proposals_one_pending on policy_proposals (tenant_id)
  where status = 'pending';
create index policy_proposals_tenant_id on policy_proposals (tenant_id);
create index policy_proposals_proposed_by on policy_proposals (tenant_id, proposed_by);
create index policy_proposals_decided_by on policy_proposals (tenant_id, decided_by);
comment on table policy_proposals is
  'Privacy changes waiting for a second officer (tenancy.admin; migration 0007).';

alter table policy_proposals enable row level security;
alter table policy_proposals force row level security;
create policy tenant_isolation on policy_proposals
  using (tenant_id = app_tenant_id()) with check (tenant_id = app_tenant_id());

-- Whether a user is an active officer of the transaction's church at p_at.
create function is_active_officer(p_user uuid, p_at timestamptz) returns boolean
  language sql stable
  set search_path = pg_catalog, public, pg_temp
  as $$
    select exists (
      select 1 from public.user_roles r join public.users u
        on u.tenant_id = r.tenant_id and u.id = r.user_id
      where r.tenant_id = public.app_tenant_id() and r.user_id = p_user
        and r.role = 'officer' and r.effective_at <= p_at and u.status = 'active')
  $$;

-- Propose: lapse what has expired, write policy.proposed, store the proposal under its seq.
create function policy_propose(
  p_by uuid, p_actor_kind text, p_actor_id text, p_policy jsonb, p_base_hash text,
  p_expires_at timestamptz, p_data text, p_at timestamptz
) returns bigint
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    entry bigint;
  begin
    if public.app_tenant_id() is null then
      raise exception 'a proposal is made in the church''s own transaction' using errcode = '42501';
    end if;
    update public.policy_proposals set status = 'lapsed'
      where tenant_id = public.app_tenant_id() and status = 'pending' and expires_at <= p_at;
    select a.seq into entry from public.append_audit(
      public.app_tenant_id(), p_at, p_actor_kind, p_actor_id, 'policy.proposed', 'settings',
      public.app_tenant_id()::text, null, null, p_data
    ) a;
    insert into public.policy_proposals (tenant_id, seq, proposed_by, proposed_at, expires_at,
                                         policy, base_hash)
      values (public.app_tenant_id(), entry, p_by, p_at, p_expires_at, p_policy, p_base_hash);
    return entry;
  end
  $$;

-- Approve or withdraw a pending proposal and write its entry. An approval needs a different
-- user, and the proposer and the approver both active officers now.
create function policy_decide(
  p_seq bigint, p_by uuid, p_actor_kind text, p_actor_id text, p_status text, p_at timestamptz
) returns bigint
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    proposal record;
    entry bigint;
  begin
    if public.app_tenant_id() is null then
      raise exception 'a proposal is decided in the church''s own transaction'
        using errcode = '42501';
    end if;
    if p_status not in ('approved', 'withdrawn') then
      raise exception 'a proposal is approved or withdrawn' using errcode = 'P0001';
    end if;
    select * into proposal from public.policy_proposals
      where tenant_id = public.app_tenant_id() and seq = p_seq for update;
    if proposal.seq is null or proposal.status <> 'pending' or proposal.expires_at <= p_at then
      raise exception 'the proposal is no longer pending' using errcode = 'P0001';
    end if;
    if p_status = 'approved' and (
         p_by = proposal.proposed_by
         or not public.is_active_officer(proposal.proposed_by, p_at)
         or not public.is_active_officer(p_by, p_at)) then
      raise exception 'a proposal is approved by a different active officer, while its'
                      ' proposer is still one' using errcode = '42501';
    end if;
    update public.policy_proposals
      set status = p_status, decided_by = p_by, decided_at = p_at
      where tenant_id = public.app_tenant_id() and seq = p_seq;
    select a.seq into entry from public.append_audit(
      public.app_tenant_id(), p_at, p_actor_kind, p_actor_id,
      case p_status when 'approved' then 'policy.approved' else 'policy.withdrawn' end,
      'settings', public.app_tenant_id()::text, null, null,
      '{"proposal_seq":' || p_seq::text || '}'
    ) a;
    return entry;
  end
  $$;

revoke all on policy_proposals from public;
grant select on policy_proposals to giving_app;
revoke all on function is_active_officer(uuid, timestamptz) from public;
revoke all on function policy_propose(uuid, text, text, jsonb, text, timestamptz, text,
  timestamptz) from public;
revoke all on function policy_decide(bigint, uuid, text, text, text, timestamptz) from public;
grant execute on function policy_propose(uuid, text, text, jsonb, text, timestamptz, text,
  timestamptz) to giving_app;
grant execute on function policy_decide(bigint, uuid, text, text, text, timestamptz)
  to giving_app;
grant execute on function is_active_officer(uuid, timestamptz) to giving_app;
