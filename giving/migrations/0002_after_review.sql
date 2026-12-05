-- SPDX-License-Identifier: AGPL-3.0-or-later
--
-- Migration 0002: the schema changes decided after the Phase 1 reviews
-- (giving/docs/build-notes/DECISIONS-AFTER-REVIEW.md, contract-gaps.md section 4,
-- fix-foundations.md). 0001 is frozen; everything here is additive or tightening.
--
-- Same rules as 0001 (docs/dev/database-changes.md): every new church table has tenant_id,
-- unique (tenant_id, id), composite foreign keys, row-level security ENABLED and FORCED with
-- the tenant_isolation policy, an index on tenant_id and every foreign key, only the grants it
-- needs, no plain-text identity or free words. Every new SECURITY DEFINER function is owned by
-- giving_owner, fixes search_path, is not executable by PUBLIC and is granted to giving_app.

-- =======================================================================================
-- 1. Sign-in (decisions 20, 21, 22)
-- =======================================================================================

-- "Code confirmed" is its own column, apart from step-up (decision 20, review auth M6).
alter table sessions add column code_confirmed_at timestamptz;
alter table sessions add constraint sessions_code_confirmed_after_created
  check (code_confirmed_at is null or code_confirmed_at >= created_at);
alter table sessions add constraint sessions_only_users_confirm_codes
  check (subject_kind = 'user' or code_confirmed_at is null);
update sessions set code_confirmed_at = stepped_up_at
  where stepped_up_at is not null and code_confirmed_at is null;
-- A stepped-up session has confirmed a code.
alter table sessions add constraint sessions_step_up_needs_a_confirmed_code
  check (stepped_up_at is null or code_confirmed_at is not null);

-- Five wrong codes lock the user for 15 minutes (decision 21).
alter table users add column totp_failures integer not null default 0
  check (totp_failures >= 0);
alter table users add column totp_locked_until timestamptz;

-- Asking for a sign-in link writes a request; a worker does the rest (decision 22), so the
-- request does the same work whether or not the email is known. Only the email's blind index
-- is kept, never the address.
create table sign_in_requests (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  kind text not null check (kind in ('giver', 'user')),
  email_bidx bytea not null check (length(email_bidx) = 32),
  email_bidx_key_version integer not null check (email_bidx_key_version > 0),
  requested_at timestamptz not null,
  status text not null default 'queued' check (status in ('queued', 'processed', 'set_aside')),
  processed_at timestamptz,
  unique (tenant_id, id),
  check ((status = 'queued') = (processed_at is null)),
  check (processed_at is null or processed_at >= requested_at)
);
create index sign_in_requests_tenant_id on sign_in_requests (tenant_id);
create index sign_in_requests_queued on sign_in_requests (tenant_id, requested_at)
  where status = 'queued';
comment on table sign_in_requests is
  'Queued sign-in link requests (decision 22): kind and the email''s blind index only.';

-- =======================================================================================
-- 2. The audit log: inserted only through a database function (decision 17)
-- =======================================================================================

-- The database's own time of each entry. Not part of the hash (the 0001 chain stays valid);
-- compared with occurred_at it shows any entry the program backdated.
alter table audit_log add column recorded_at timestamptz;
update audit_log set recorded_at = occurred_at where recorded_at is null;
alter table audit_log alter column recorded_at set not null;

-- How far before the church's latest entry a new entry's time may be. The program passes its
-- own clock's time (decision D8); the database refuses a backdated one and stamps its own.
create function audit_backdate_allowance() returns interval
  language sql immutable parallel safe
  as $$ select interval '5 minutes' $$;

-- Append one entry to the church's chain. The church is the transaction's own
-- (app_tenant_id()); seq, prev_hash and hash are computed by the audit_log_chain trigger
-- under the church's lock; recorded_at is the database's clock. Returns seq and the hashes so
-- the writer can check them against contracts.audit.
create function append_audit(
  p_tenant uuid, p_occurred_at timestamptz, p_actor_kind text, p_actor_id text, p_action text,
  p_subject_kind text, p_subject_id text, p_reason_code text, p_reason_sealed bytea,
  p_data text
) returns table (seq bigint, prev_hash bytea, hash bytea)
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    church uuid := public.app_tenant_id();
    latest timestamptz;
  begin
    if church is null or p_tenant is distinct from church then
      raise exception 'an audit entry is written in its church''s own transaction'
        using errcode = '42501';
    end if;
    perform pg_advisory_xact_lock(hashtextextended('giving.audit_log:' || church::text, 0));
    select max(a.occurred_at) into latest from public.audit_log a where a.tenant_id = church;
    if latest is not null and p_occurred_at < latest - public.audit_backdate_allowance() then
      raise exception 'an audit entry cannot be dated before the church''s latest entry'
        using errcode = 'P0001';
    end if;
    return query
      insert into public.audit_log as l (tenant_id, occurred_at, recorded_at, actor_kind,
                                         actor_id, action, subject_kind, subject_id,
                                         reason_code, reason_sealed, data)
      values (church, p_occurred_at, clock_timestamp(), p_actor_kind, p_actor_id, p_action,
              p_subject_kind, p_subject_id, p_reason_code, p_reason_sealed, p_data)
      returning l.seq, l.prev_hash, l.hash;
  end
  $$;

-- =======================================================================================
-- 3. Roles: written only through database functions that audit in the same statement
--    (decision 16, review authz F5, F6)
-- =======================================================================================

alter table user_roles add column effective_at timestamptz;
update user_roles set effective_at = granted_at where effective_at is null;
alter table user_roles alter column effective_at set not null;
alter table user_roles add constraint user_roles_effective_after_granted
  check (effective_at >= granted_at);
-- A steward role takes effect only 24 hours after it is granted (decision 16).
alter table user_roles add constraint user_roles_steward_waits_a_day
  check (role <> 'steward' or effective_at >= granted_at + interval '24 hours');

-- The audit data of a role entry, in contracts.audit.canonical_json form (sorted keys).
create function role_audit_data(p_role text, p_effective_at timestamptz) returns text
  language sql immutable parallel safe
  as $$
    select case when p_effective_at is null then '{"role":"' || p_role || '"}'
           else '{"effective_at":"'
                || to_char(p_effective_at at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
                || '","role":"' || p_role || '"}' end
  $$;

-- Grant a role and write role.granted in the same statement. effective_at later than p_at
-- (a steward) is recorded in the entry. A steward grant must come from another user who is
-- an effective officer at p_at.
create function role_grant(
  p_user uuid, p_role text, p_granted_by uuid, p_actor_kind text, p_actor_id text,
  p_effective_at timestamptz, p_at timestamptz
) returns bigint
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    entry bigint;
  begin
    if public.app_tenant_id() is null then
      raise exception 'roles are changed in the church''s own transaction' using errcode = '42501';
    end if;
    if p_role = 'steward' and not exists (
         select 1 from public.user_roles r join public.users u
           on u.tenant_id = r.tenant_id and u.id = r.user_id
         where r.tenant_id = public.app_tenant_id() and r.user_id = p_granted_by
           and r.user_id <> p_user and r.role = 'officer' and r.effective_at <= p_at
           and u.status = 'active') then
      raise exception 'a steward is made only by another active officer' using errcode = '42501';
    end if;
    insert into public.user_roles (tenant_id, user_id, role, granted_at, granted_by, effective_at)
      values (public.app_tenant_id(), p_user, p_role, p_at, p_granted_by, p_effective_at);
    select a.seq into entry from public.append_audit(
      public.app_tenant_id(), p_at, p_actor_kind, p_actor_id, 'role.granted', 'user', p_user::text, null, null,
      public.role_audit_data(p_role, case when p_effective_at > p_at then p_effective_at end)
    ) a;
    return entry;
  end
  $$;

-- Remove a role and write role.removed (or role.grant_cancelled for a grant that has not yet
-- taken effect) in the same statement. Never removes the church's last active officer.
create function role_remove(
  p_user uuid, p_role text, p_actor_kind text, p_actor_id text, p_at timestamptz
) returns bigint
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    removed_effective timestamptz;
    entry bigint;
  begin
    if public.app_tenant_id() is null then
      raise exception 'roles are changed in the church''s own transaction' using errcode = '42501';
    end if;
    delete from public.user_roles r
      where r.tenant_id = public.app_tenant_id() and r.user_id = p_user and r.role = p_role
      returning r.effective_at into removed_effective;
    if removed_effective is null then
      raise exception 'the user does not hold that role' using errcode = 'P0002';
    end if;
    if p_role = 'officer' and removed_effective <= p_at and not exists (
         select 1 from public.user_roles r join public.users u
           on u.tenant_id = r.tenant_id and u.id = r.user_id
         where r.tenant_id = public.app_tenant_id() and r.role = 'officer'
           and r.effective_at <= p_at and u.status = 'active') then
      raise exception 'a church always keeps at least one active officer' using errcode = 'P0001';
    end if;
    select a.seq into entry from public.append_audit(
      public.app_tenant_id(), p_at, p_actor_kind, p_actor_id,
      case when removed_effective > p_at then 'role.grant_cancelled' else 'role.removed' end,
      'user', p_user::text, null, null, public.role_audit_data(p_role, null)
    ) a;
    return entry;
  end
  $$;

-- =======================================================================================
-- 4. Churches: status, first keys, activation (decisions 26, 27; review tenancy T6)
-- =======================================================================================

-- A church's first data keys, wrapped by the KeyVault, made in the same transaction as
-- create_tenant (service scope). Does nothing if the church already has keys.
create function add_first_church_keys(
  p_tenant uuid, p_kek_id text, p_kek_version integer, p_seal_wrapped bytea,
  p_index_wrapped bytea, p_at timestamptz
) returns void
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    saved text := coalesce(current_setting('app.tenant_id', true), '');
  begin
    if not public.app_is_service() then
      raise exception 'first keys are made only with the church, in service scope'
        using errcode = '42501';
    end if;
    perform 1 from public.tenants t where t.id = p_tenant;
    if not found then
      raise exception 'no such church' using errcode = 'P0002';
    end if;
    perform set_config('app.tenant_id', p_tenant::text, true);
    if not exists (select 1 from public.tenant_keys k where k.tenant_id = p_tenant) then
      insert into public.tenant_keys (tenant_id, kind, version, kek_id, kek_version,
                                      wrapped_key, created_at)
        values (p_tenant, 'seal', 1, p_kek_id, p_kek_version, p_seal_wrapped, p_at),
               (p_tenant, 'index', 1, p_kek_id, p_kek_version, p_index_wrapped, p_at);
    end if;
    perform set_config('app.tenant_id', saved, true);
  end
  $$;

-- Whether a church may be active: an active processor account (safe by its CHECK, with a
-- webhook secret), a complete profile, both kinds of data key, and an active officer.
create function church_ready_to_activate(p_tenant uuid, p_at timestamptz) returns boolean
  language sql stable
  set search_path = pg_catalog, public, pg_temp
  as $$
    select exists (select 1 from public.provider_accounts a
                   where a.tenant_id = p_tenant and a.status = 'active')
       and exists (select 1 from public.tenant_settings s
                   where s.tenant_id = p_tenant
                     and coalesce(length(s.profile ->> 'legal_name') > 0
                                  and jsonb_array_length(s.profile -> 'address_lines') > 0
                                  and length(s.profile ->> 'phone') > 0
                                  and length(s.profile ->> 'contact_email') > 0, false))
       and exists (select 1 from public.tenant_keys k
                   where k.tenant_id = p_tenant and k.kind = 'seal' and k.retired_at is null)
       and exists (select 1 from public.tenant_keys k
                   where k.tenant_id = p_tenant and k.kind = 'index' and k.retired_at is null)
       and exists (select 1 from public.user_roles r join public.users u
                     on u.tenant_id = r.tenant_id and u.id = r.user_id
                   where r.tenant_id = p_tenant and r.role = 'officer'
                     and r.effective_at <= p_at and u.status = 'active')
  $$;

-- Replaces 0001's set_tenant_status. In service scope: any allowed move. In a church's own
-- transaction: only pending -> active and active -> pending (review T6). 'active' needs
-- church_ready_to_activate (decisions 26, 27).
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
    update public.tenants set status = p_status, updated_at = p_at where id = p_tenant;
  end
  $$;

-- Fee rates within the limits of decision 10 (contracts.settings.FeeRates).
alter table tenant_settings add constraint tenant_settings_fee_rates_within_limits check (
  coalesce((fee_rates -> 'card' ->> 'pct_bp')::integer <= 500
           and (fee_rates -> 'card' ->> 'fixed_cents')::bigint <= 100
           and (fee_rates -> 'bank' ->> 'pct_bp')::integer <= 200
           and coalesce((fee_rates -> 'bank' ->> 'cap_cents')::bigint, 0) <= 1000, false)
);
alter table rate_check add constraint rate_check_entered_rate_within_limits check (
  coalesce(expected_card_pct_bp, 0) <= 500 and coalesce(expected_card_fixed_cents, 0) <= 100
);

-- =======================================================================================
-- 5. Data keys (contract-gaps 61, 62; review vault-givers 3.6)
-- =======================================================================================

-- A key version is added only as the next number of its kind; retired_at is set once, never
-- on the newest version of its kind, and never cleared; a key may be re-wrapped under a new
-- master key (wrapped_key, kek_id, kek_version) and nothing else changes.
create function tenant_keys_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    newest integer;
  begin
    if tg_op = 'DELETE' then
      raise exception 'data keys are never deleted' using errcode = 'P0001';
    end if;
    -- Two writers adding the same next version are kept apart by unique (tenant_id, kind,
    -- version); P02 also holds the church's key lock (LockName.VAULT_KEYS) while it does.
    select max(k.version) into newest from public.tenant_keys k
      where k.tenant_id = new.tenant_id and k.kind = new.kind;
    if tg_op = 'INSERT' then
      if new.version <> coalesce(newest, 0) + 1 then
        raise exception 'a data key version is the next number of its kind' using errcode = 'P0001';
      end if;
      if new.retired_at is not null then
        raise exception 'a new data key is not retired' using errcode = 'P0001';
      end if;
      return new;
    end if;
    if new.id is distinct from old.id or new.tenant_id is distinct from old.tenant_id
       or new.kind is distinct from old.kind or new.version is distinct from old.version
       or new.created_at is distinct from old.created_at then
      raise exception 'a data key''s church, kind, version and time never change'
        using errcode = 'P0001';
    end if;
    if old.retired_at is not null and new.retired_at is distinct from old.retired_at then
      raise exception 'a retired data key stays retired' using errcode = 'P0001';
    end if;
    if old.retired_at is null and new.retired_at is not null and old.version = newest then
      raise exception 'the newest data key of a kind cannot be retired' using errcode = 'P0001';
    end if;
    return new;
  end
  $$;
create trigger tenant_keys_guard
  before insert or update or delete on tenant_keys
  for each row execute function tenant_keys_guard();
create trigger tenant_keys_no_truncate
  before truncate on tenant_keys
  for each statement execute function refuse_change();

-- =======================================================================================
-- 6. Processor accounts (decision 29, contract-gaps 14)
-- =======================================================================================

alter table provider_accounts add constraint provider_accounts_active_has_webhook_secret
  check (status <> 'active' or webhook_secret_sealed is not null);
-- Every money route refused by the probe (contracts.provider.ALL_MONEY_ROUTES).
alter table provider_accounts add constraint provider_accounts_active_refused_every_route
  check (status <> 'active' or coalesce(capabilities -> 'refused_routes' @> '[
    "account_update", "application_fee_refund", "balance_transfer", "bank_account",
    "charge_refund", "charge_update", "issuing", "payout", "refund", "topup", "transfer",
    "treasury_outbound_payment", "treasury_outbound_transfer"]'::jsonb, false));

-- =======================================================================================
-- 7. Schedules: the set-up page (contract-gaps 15)
-- =======================================================================================

alter table schedules add column setup_checkout_ref text
  check (length(setup_checkout_ref) between 1 and 200);
alter table schedules add column setup_provider_account_id uuid;
alter table schedules add constraint schedules_setup_page_together
  check ((setup_checkout_ref is null) = (setup_provider_account_id is null));
alter table schedules add constraint schedules_setup_account
  foreign key (tenant_id, setup_provider_account_id) references provider_accounts (tenant_id, id);
alter table schedules add constraint schedules_setup_checkout_ref_unique
  unique (tenant_id, setup_checkout_ref);
create index schedules_setup_provider_account on schedules (tenant_id, setup_provider_account_id);

create function schedules_setup_checkout_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if (new.setup_checkout_ref is distinct from old.setup_checkout_ref
        or new.setup_provider_account_id is distinct from old.setup_provider_account_id)
       and (old.setup_checkout_ref is not null or old.status <> 'pending_setup') then
      raise exception 'a schedule names its set-up page once, while it is being set up'
        using errcode = 'P0001';
    end if;
    return new;
  end
  $$;
create trigger schedules_setup_checkout_guard
  before update on schedules
  for each row execute function schedules_setup_checkout_guard();

-- =======================================================================================
-- 8. Reason codes and vocabularies (contracts.reasons, contracts.states, contracts.email)
-- =======================================================================================

alter table gift_events drop constraint gift_events_reason_code_check;
alter table gift_events add constraint gift_events_reason_code_check
  check (reason_code in ('gift_created', 'checkout_opened', 'checkout_expired',
                         'processor_accepted', 'payment_succeeded', 'payment_failed',
                         'outcome_unknown', 'resolver_found_payment', 'resolver_not_sent',
                         'giver_cancelled', 'schedule_cancelled', 'payment_method_blocked',
                         'not_wanted_at_charge_time', 'switched_off', 'over_daily_ceiling',
                         'person_decided', 'outcome_never_confirmed', 'retry_expired'));

alter table unmatched_payments drop constraint unmatched_payments_reason_code_check;
alter table unmatched_payments add constraint unmatched_payments_reason_code_check
  check (reason_code in ('duplicate_payment', 'unknown_reference', 'amount_differs',
                         'gift_cancelled', 'method_kind_differs'));
-- "Kept as new gift" is removed until a flow makes a real gift of it (decision 36).
alter table unmatched_payments drop constraint unmatched_payments_resolution_code_check;
alter table unmatched_payments add constraint unmatched_payments_resolution_code_check
  check (resolution_code in ('refunded_by_church', 'not_a_gift'));

-- An unmatched payment is decided once (contract-gaps 65).
create function unmatched_payments_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if tg_op = 'DELETE' then
      raise exception 'unmatched payments are never deleted' using errcode = 'P0001';
    end if;
    if old.status = 'resolved' then
      raise exception 'an unmatched payment is decided once' using errcode = 'P0001';
    end if;
    if new.tenant_id is distinct from old.tenant_id or new.id is distinct from old.id
       or new.provider_account_id is distinct from old.provider_account_id
       or new.payment_ref is distinct from old.payment_ref
       or new.amount_cents is distinct from old.amount_cents
       or new.claimed_gift_id is distinct from old.claimed_gift_id
       or new.reason_code is distinct from old.reason_code
       or new.seen_at is distinct from old.seen_at then
      raise exception 'only the decision on an unmatched payment is recorded later'
        using errcode = 'P0001';
    end if;
    return new;
  end
  $$;
create trigger unmatched_payments_guard
  before update or delete on unmatched_payments
  for each row execute function unmatched_payments_guard();

alter table provider_events drop constraint provider_events_outcome_check;
alter table provider_events add constraint provider_events_outcome_check
  check (outcome in ('received', 'applied', 'ignored', 'retry_later', 'failed', 'skipped'));

alter table outbox_emails drop constraint outbox_emails_kind_check;
alter table outbox_emails add constraint outbox_emails_kind_check
  check (kind in ('gift_receipt', 'gift_failed', 'schedule_confirmation', 'schedule_changed',
                  'schedule_cancelled', 'payment_method_blocked', 'year_end_statement',
                  'corrected_statement', 'giver_sign_in_link', 'user_sign_in_link',
                  'officer_alert', 'audit_monthly_summary', 'operator_access_notice',
                  'gift_not_confirmed', 'gift_skipped', 'statement_resend', 'audit_digest'));

-- =======================================================================================
-- 9. Deposits: line categories and an officer's acknowledgement (decision 8)
-- =======================================================================================

alter table payout_lines drop constraint payout_lines_category_check;
alter table payout_lines add constraint payout_lines_category_check
  check (category in ('charge', 'refund', 'refund_failure', 'dispute', 'dispute_reversal',
                      'return', 'fee', 'adjustment', 'reserve', 'payout', 'payout_reversal',
                      'other'));

alter table payout_lines add column ack_code text
  check (ack_code in ('processor_reserve', 'processor_adjustment', 'payout_resent',
                      'payout_failed', 'fees_billed_separately', 'other'));
alter table payout_lines add column ack_note_sealed bytea;
alter table payout_lines add column ack_by uuid;
alter table payout_lines add column ack_at timestamptz;
alter table payout_lines add constraint payout_lines_ack_all_or_none
  check ((ack_code is null) = (ack_note_sealed is null)
         and (ack_code is null) = (ack_by is null)
         and (ack_code is null) = (ack_at is null));
alter table payout_lines add constraint payout_lines_ack_by_user
  foreign key (tenant_id, ack_by) references users (tenant_id, id);
create index payout_lines_ack_by on payout_lines (tenant_id, ack_by);

-- An acknowledgement is made once (the 0001 guard already refuses any change in a signed
-- month).
create function payout_lines_ack_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if old.ack_code is not null and (new.ack_code is distinct from old.ack_code
         or new.ack_note_sealed is distinct from old.ack_note_sealed
         or new.ack_by is distinct from old.ack_by or new.ack_at is distinct from old.ack_at) then
      raise exception 'a deposit line is acknowledged once' using errcode = 'P0001';
    end if;
    return new;
  end
  $$;
create trigger payout_lines_ack_guard
  before update on payout_lines
  for each row execute function payout_lines_ack_guard();

-- A payout whose processor status changes after its month was signed (decision 8): the
-- signed month itself never changes (0001), so the change is recorded here, alerted, and
-- reopens the question until an officer acknowledges it.
create table payout_status_changes (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  payout_id uuid not null,
  from_status text not null
    check (from_status in ('pending', 'in_transit', 'paid', 'failed', 'canceled')),
  to_status text not null
    check (to_status in ('pending', 'in_transit', 'paid', 'failed', 'canceled')),
  seen_at timestamptz not null,
  ack_code text
    check (ack_code in ('processor_reserve', 'processor_adjustment', 'payout_resent',
                        'payout_failed', 'fees_billed_separately', 'other')),
  ack_note_sealed bytea,
  ack_by uuid,
  ack_at timestamptz,
  unique (tenant_id, id),
  unique (tenant_id, payout_id, to_status),
  foreign key (tenant_id, payout_id) references payouts (tenant_id, id),
  foreign key (tenant_id, ack_by) references users (tenant_id, id),
  check (from_status <> to_status),
  check ((ack_code is null) = (ack_note_sealed is null)
         and (ack_code is null) = (ack_by is null)
         and (ack_code is null) = (ack_at is null)),
  check (ack_at is null or ack_at >= seen_at)
);
create index payout_status_changes_tenant_id on payout_status_changes (tenant_id);
create index payout_status_changes_payout on payout_status_changes (tenant_id, payout_id);
create index payout_status_changes_ack_by on payout_status_changes (tenant_id, ack_by);

create function payout_status_changes_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if tg_op = 'DELETE' then
      raise exception 'a payout status change is never deleted' using errcode = 'P0001';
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
create trigger payout_status_changes_guard
  before update or delete on payout_status_changes
  for each row execute function payout_status_changes_guard();
create trigger payout_status_changes_no_truncate
  before truncate on payout_status_changes
  for each statement execute function refuse_change();

-- =======================================================================================
-- 10. The rate check counts each payment once (contract-gaps 32, decision 9)
-- =======================================================================================

create table rate_check_payments (
  tenant_id uuid not null references tenants (id),
  payment_ref text not null check (length(payment_ref) between 1 and 200),
  counted_at timestamptz not null,
  primary key (tenant_id, payment_ref)
);
create trigger rate_check_payments_append_only
  before update or delete on rate_check_payments
  for each row execute function refuse_change();
create trigger rate_check_payments_no_truncate
  before truncate on rate_check_payments
  for each statement execute function refuse_change();

alter table rate_check add column last_counted_payment_ref text
  check (length(last_counted_payment_ref) between 1 and 200);

-- =======================================================================================
-- 11. Items set aside after repeated failures (R1, R2; contracts.stuck)
-- =======================================================================================

create table stuck_items (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  kind text not null
    check (kind in ('checkout_expiry', 'scheduled_gift', 'unknown_attempt', 'provider_event',
                    'payout', 'outbox_email', 'statement', 'sign_in_request')),
  subject_id text not null check (subject_id ~ '^[A-Za-z0-9_.:-]{1,200}$'),
  status text not null default 'failing' check (status in ('failing', 'set_aside', 'resolved')),
  tries integer not null check (tries > 0),
  last_error_code text not null check (last_error_code ~ '^[a-z][a-z0-9_.]{0,99}$'),
  first_failed_at timestamptz not null,
  last_failed_at timestamptz not null,
  set_aside_at timestamptz,
  resolved_at timestamptz,
  unique (tenant_id, id),
  unique (tenant_id, kind, subject_id),
  check (last_failed_at >= first_failed_at),
  check ((status = 'set_aside') = (set_aside_at is not null and resolved_at is null)),
  check ((status = 'resolved') = (resolved_at is not null))
);
create index stuck_items_tenant_id on stuck_items (tenant_id);
create index stuck_items_set_aside on stuck_items (tenant_id) where status = 'set_aside';

-- =======================================================================================
-- 12. Totals: published snapshots of the standard breakdown (decision 12; ADR 0035)
-- =======================================================================================

-- One published snapshot of one church-year. Screens show only these; a new one is published
-- only when at least the church's threshold of distinct givers has something recorded since
-- the previous one (contracts.authz.TotalsApi gives the full rule and why it is safe).
create table totals_snapshots (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  year integer not null check (year between 2000 and 2200),
  seq integer not null check (seq > 0),
  watermark_at timestamptz not null,
  published_at timestamptz not null,
  unique (tenant_id, id),
  unique (tenant_id, year, seq),
  check (published_at >= watermark_at)
);
create index totals_snapshots_tenant_id on totals_snapshots (tenant_id);

-- Each cell of a snapshot: fund (null for all funds) by year, quarter or month. A hidden cell
-- has no figure. No giver ids or counts are stored.
create table totals_snapshot_cells (
  tenant_id uuid not null references tenants (id),
  snapshot_id uuid not null,
  fund_id uuid,
  quarter smallint check (quarter between 1 and 4),
  month smallint check (month between 1 and 12),
  hidden boolean not null,
  net_cents bigint,
  foreign key (tenant_id, snapshot_id) references totals_snapshots (tenant_id, id),
  foreign key (tenant_id, fund_id) references funds (tenant_id, id),
  check (hidden = (net_cents is null)),
  check (month is null or quarter = (month - 1) / 3 + 1)
);
create unique index totals_snapshot_cells_one_per_cell on totals_snapshot_cells
  (tenant_id, snapshot_id, coalesce(fund_id, '00000000-0000-0000-0000-000000000000'::uuid),
   coalesce(quarter, 0), coalesce(month, 0));
create index totals_snapshot_cells_tenant_id on totals_snapshot_cells (tenant_id);
create index totals_snapshot_cells_snapshot on totals_snapshot_cells (tenant_id, snapshot_id);
create index totals_snapshot_cells_fund on totals_snapshot_cells (tenant_id, fund_id);

do $$
declare
  t text;
begin
  foreach t in array array['totals_snapshots', 'totals_snapshot_cells'] loop
    execute format('create trigger %I before update or delete on %I'
                   ' for each row execute function refuse_change()', t || '_append_only', t);
    execute format('create trigger %I before truncate on %I'
                   ' for each statement execute function refuse_change()',
                   t || '_no_truncate', t);
  end loop;
end
$$;

-- =======================================================================================
-- 13. Row-level security on every new table
-- =======================================================================================

do $$
declare
  t text;
begin
  foreach t in array array[
    'sign_in_requests', 'payout_status_changes', 'rate_check_payments', 'stuck_items',
    'totals_snapshots', 'totals_snapshot_cells'
  ] loop
    execute format('alter table %I enable row level security', t);
    execute format('alter table %I force row level security', t);
    execute format(
      'create policy tenant_isolation on %I'
      ' using (tenant_id = app_tenant_id()) with check (tenant_id = app_tenant_id())',
      t);
  end loop;
end
$$;

-- =======================================================================================
-- 14. Grants
-- =======================================================================================

revoke all on sign_in_requests, payout_status_changes, rate_check_payments, stuck_items,
  totals_snapshots, totals_snapshot_cells from public;

-- The program writes roles and audit entries only through the functions above.
revoke insert, update, delete on user_roles from giving_app;
revoke insert, update, delete on audit_log from giving_app;

grant update (code_confirmed_at) on sessions to giving_app;
grant update (wrapped_key, kek_id, kek_version) on tenant_keys to giving_app;
grant update (ack_code, ack_note_sealed, ack_by, ack_at) on payout_lines to giving_app;
grant update (last_counted_payment_ref) on rate_check to giving_app;
grant select, insert, update (status, processed_at), delete on sign_in_requests to giving_app;
grant select, insert, update (ack_code, ack_note_sealed, ack_by, ack_at)
  on payout_status_changes to giving_app;
grant select, insert on rate_check_payments to giving_app;
grant select, insert, update (status, tries, last_error_code, last_failed_at, set_aside_at,
  resolved_at) on stuck_items to giving_app;
grant select, insert on totals_snapshots to giving_app;
grant select, insert on totals_snapshot_cells to giving_app;

-- Functions: none callable by PUBLIC; the program may call those it needs.
revoke all on function audit_backdate_allowance(), append_audit(uuid, timestamptz, text, text,
  text, text, text, text, bytea, text), role_audit_data(text, timestamptz),
  role_grant(uuid, text, uuid, text, text, timestamptz, timestamptz),
  role_remove(uuid, text, text, text, timestamptz),
  add_first_church_keys(uuid, text, integer, bytea, bytea, timestamptz),
  church_ready_to_activate(uuid, timestamptz), tenant_keys_guard(),
  schedules_setup_checkout_guard(), unmatched_payments_guard(), payout_lines_ack_guard(),
  payout_status_changes_guard() from public;
grant execute on function append_audit(uuid, timestamptz, text, text, text, text, text, text,
  bytea, text) to giving_app;
grant execute on function role_grant(uuid, text, uuid, text, text, timestamptz, timestamptz)
  to giving_app;
grant execute on function role_remove(uuid, text, text, text, timestamptz) to giving_app;
grant execute on function add_first_church_keys(uuid, text, integer, bytea, bytea, timestamptz)
  to giving_app;
grant execute on function church_ready_to_activate(uuid, timestamptz) to giving_app;
grant execute on function audit_backdate_allowance() to giving_app;
grant execute on function role_audit_data(text, timestamptz) to giving_app;
grant execute on function tenant_keys_guard(), schedules_setup_checkout_guard(),
  unmatched_payments_guard(), payout_lines_ack_guard(), payout_status_changes_guard()
  to giving_app;
