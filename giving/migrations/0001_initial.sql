-- SPDX-License-Identifier: AGPL-3.0-or-later
--
-- Migration 0001: the whole schema of this build (BUILD.md section 5). Frozen after Phase 0.
--
-- Run by the migration runner (giving.db.migrate) as giving_owner, which owns every object.
-- The running program logs in as giving_app, which owns nothing, is not a superuser, has no
-- BYPASSRLS, and gets only the grants listed at the end of this file.
--
-- Church separation (decision D9, ENGINEERING-STANDARDS S1, S2):
--   * Every church table has tenant_id, row-level security ENABLED and FORCED, and one policy
--     "tenant_isolation" for every command:
--         tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid
--     With no church set the comparison is NULL, so nothing is visible and nothing can be
--     written: the database fails closed.
--   * tenants and service_switches are visible only when app.scope is 'service' and no church
--     is set: that is giving.db.service_tx, and nothing else. A tenant_tx cannot see them.
--   * References between church tables are composite (tenant_id, id) foreign keys, so a row
--     can never point at another church's row, even though foreign key checks are not
--     subject to row-level security.
--
-- Times are timestamptz with no defaults: the program passes every time from its injected
-- Clock (decision D8). Money is bigint cents (decision D7).

-- ---------------------------------------------------------------------------------------
-- Schema privileges
-- ---------------------------------------------------------------------------------------

revoke all on schema public from public;
grant usage on schema public to giving_app;

-- No temporary tables: a temporary table can shadow a real one in an unqualified query.
do $$
begin
  execute format('revoke temporary on database %I from public', current_database());
end
$$;

-- ---------------------------------------------------------------------------------------
-- Shared helper functions
-- ---------------------------------------------------------------------------------------

-- The church this transaction works for, or NULL. Used by every tenant_isolation policy.
create function app_tenant_id() returns uuid
  language sql stable parallel safe
  as $$ select nullif(current_setting('app.tenant_id', true), '')::uuid $$;

-- True only inside giving.db.service_tx.
create function app_is_service() returns boolean
  language sql stable parallel safe
  as $$
    select coalesce(current_setting('app.scope', true), '') = 'service'
       and nullif(current_setting('app.tenant_id', true), '') is null
  $$;

-- Raise for any UPDATE, DELETE or TRUNCATE on an append-only table.
create function refuse_change() returns trigger
  language plpgsql
  as $$
  begin
    raise exception 'table % is append-only: % refused', tg_table_name, tg_op
      using errcode = 'P0001';
  end
  $$;

-- ---------------------------------------------------------------------------------------
-- Global tables (no tenant_id)
-- ---------------------------------------------------------------------------------------

create table tenants (
  id uuid primary key default gen_random_uuid(),
  slug text not null unique
    check (slug ~ '^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$'),
  display_name text not null check (length(display_name) between 1 and 200),
  status text not null default 'pending'
    check (status in ('pending', 'active', 'suspended', 'closed')),
  created_at timestamptz not null,
  updated_at timestamptz not null,
  check (updated_at >= created_at)
);
comment on table tenants is
  'The churches. Visible only through service_tx (app.scope = service, no church set).';

create table service_switches (
  name text primary key check (name in ('all_giving', 'recurring_runs')),
  is_off boolean not null,
  reason text,
  changed_at timestamptz not null,
  changed_by text not null check (length(changed_by) between 1 and 200)
);
comment on table service_switches is
  'The service-wide off switches (S21). Visible only through service_tx.';

insert into service_switches (name, is_off, reason, changed_at, changed_by) values
  ('all_giving', false, null, now(), 'migration 0001'),
  ('recurring_runs', false, null, now(), 'migration 0001');

-- ---------------------------------------------------------------------------------------
-- Church settings and keys
-- ---------------------------------------------------------------------------------------

create table tenant_settings (
  tenant_id uuid primary key references tenants (id),
  time_zone text not null check (length(time_zone) between 1 and 64),
  profile jsonb not null default '{}' check (jsonb_typeof(profile) = 'object'),
  policy jsonb not null default '{}' check (jsonb_typeof(policy) = 'object'),
  features jsonb not null default '{}' check (jsonb_typeof(features) = 'object'),
  fee_rates jsonb not null default '{}' check (jsonb_typeof(fee_rates) = 'object'),
  min_gift_cents bigint not null default 500 check (min_gift_cents > 0),
  max_gift_cents bigint not null check (max_gift_cents >= min_gift_cents),
  daily_run_ceiling_cents bigint not null check (daily_run_ceiling_cents > 0),
  giving_enabled boolean not null default false,
  recurring_paused boolean not null default false,
  updated_at timestamptz not null
);
comment on table tenant_settings is
  'One row per church: profile, privacy policy (contracts.authz.ChurchPolicy JSON), feature '
  'switches, fee rates, limits, time zone, the church off switch and the recurring pause.';

create table tenant_keys (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  kind text not null check (kind in ('seal', 'index')),
  version integer not null check (version > 0),
  kek_id text not null check (length(kek_id) between 1 and 200),
  kek_version integer not null check (kek_version > 0),
  wrapped_key bytea not null check (length(wrapped_key) between 1 and 4096),
  created_at timestamptz not null,
  retired_at timestamptz,
  unique (tenant_id, kind, version),
  unique (tenant_id, id),
  check (retired_at is null or retired_at >= created_at)
);
comment on table tenant_keys is
  'Per-church data keys, wrapped by the KeyVault master key (D13). Never stored unwrapped.';

create table provider_accounts (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  processor text not null check (processor in ('fake', 'stripe')),
  mode text not null check (mode in ('test', 'live')),
  account_ref text,
  key_sealed bytea not null,
  webhook_secret_sealed bytea,
  credential_version integer not null default 1 check (credential_version > 0),
  capabilities jsonb not null default '{}' check (jsonb_typeof(capabilities) = 'object'),
  capabilities_probed_at timestamptz,
  status text not null default 'pending' check (status in ('pending', 'active', 'disabled')),
  created_at timestamptz not null,
  updated_at timestamptz not null,
  unique (tenant_id, id),
  -- Decision D12: an active account's key, as last probed, is restricted and cannot refund,
  -- pay out, transfer or edit a bank account. Applies in test mode too (stricter than
  -- BUILD.md section 5, which names live mode).
  -- coalesce(..., false): a missing key makes the comparison NULL, and a CHECK that is NULL
  -- passes, so absence must count as unsafe.
  constraint provider_accounts_active_key_is_safe check (
    status <> 'active' or coalesce(
      capabilities -> 'can_refund' = 'false'::jsonb
      and capabilities -> 'can_payout' = 'false'::jsonb
      and capabilities -> 'can_transfer' = 'false'::jsonb
      and capabilities -> 'can_edit_bank' = 'false'::jsonb
      and capabilities ->> 'key_kind' = 'restricted'
      and capabilities_probed_at is not null,
      false)
  ),
  -- A live account must have been probed as live, and a test account as test.
  constraint provider_accounts_mode_matches_probe check (
    status <> 'active'
    or coalesce(capabilities -> 'livemode' = to_jsonb(mode = 'live'), false)
  )
);
create unique index provider_accounts_one_active on provider_accounts (tenant_id)
  where status = 'active';
comment on table provider_accounts is
  'The church''s processor account: sealed restricted key and webhook secret, probed '
  'capabilities (contracts.provider.Capabilities JSON).';

-- ---------------------------------------------------------------------------------------
-- Funds, givers, payment methods, authorizations, schedules
-- ---------------------------------------------------------------------------------------

create table funds (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  name text not null check (length(name) between 1 and 100 and name = btrim(name)),
  description text check (length(description) <= 1000),
  status text not null default 'active' check (status in ('active', 'archived')),
  created_at timestamptz not null,
  updated_at timestamptz not null,
  unique (tenant_id, id)
);
create unique index funds_name_unique_per_church on funds (tenant_id, lower(name));

create table givers (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  processor_customer_ref text,
  email_bidx bytea not null check (length(email_bidx) = 32),
  email_bidx_key_version integer not null check (email_bidx_key_version > 0),
  identity_sealed bytea not null,
  status text not null default 'active' check (status in ('active', 'disabled', 'erased')),
  created_at timestamptz not null,
  updated_at timestamptz not null,
  unique (tenant_id, id),
  unique (tenant_id, email_bidx),
  unique (tenant_id, processor_customer_ref)
);
comment on table givers is
  'Givers: random id, sealed name and email (D13, D14), keyed-hash email for look-up.';

create table payment_methods (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  giver_id uuid not null,
  processor_ref text not null,
  kind text not null check (kind in ('card', 'bank')),
  brand text check (length(brand) <= 100),
  last4 text check (last4 ~ '^[0-9]{4}$'),
  funding text not null default 'unknown' check (funding in ('debit', 'credit', 'unknown')),
  mandate_ref text,
  status text not null default 'active' check (status in ('active', 'blocked', 'removed')),
  created_at timestamptz not null,
  updated_at timestamptz not null,
  unique (tenant_id, id),
  unique (tenant_id, processor_ref),
  foreign key (tenant_id, giver_id) references givers (tenant_id, id),
  check (kind = 'card' or funding = 'unknown')
);
comment on table payment_methods is
  'Saved methods: processor reference, brand, last four, debit or credit. Never the number.';

create table authorizations (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  giver_id uuid not null,
  payment_method_id uuid,
  kind text not null
    check (kind in ('recurring_bank', 'recurring_card', 'one_time_bank', 'saved_bank')),
  wording_version text not null check (length(wording_version) between 1 and 100),
  text_shown text not null check (length(text_shown) between 1 and 20000),
  text_sha256 bytea not null,
  accepted_at timestamptz not null,
  revoked_at timestamptz,
  revoked_reason text check (length(revoked_reason) <= 500),
  unique (tenant_id, id),
  foreign key (tenant_id, giver_id) references givers (tenant_id, id),
  foreign key (tenant_id, payment_method_id) references payment_methods (tenant_id, id),
  -- The hash is of exactly the text stored, byte for byte (UTF-8).
  check (text_sha256 = sha256(convert_to(text_shown, 'UTF8'))),
  check (revoked_at is null or revoked_at >= accepted_at),
  check (revoked_reason is null or revoked_at is not null)
);
comment on table authorizations is
  'What each giver agreed to, with the exact wording shown. Append-only; revoked_at may be '
  'set once.';

create function authorizations_guard() returns trigger
  language plpgsql
  as $$
  begin
    if tg_op = 'UPDATE'
       and old.revoked_at is null
       and new.revoked_at is not null
       and (to_jsonb(new) - 'revoked_at' - 'revoked_reason')
           = (to_jsonb(old) - 'revoked_at' - 'revoked_reason') then
      return new;
    end if;
    raise exception 'authorizations are append-only; only setting revoked_at once is allowed'
      using errcode = 'P0001';
  end
  $$;
create trigger authorizations_append_only
  before update or delete on authorizations
  for each row execute function authorizations_guard();
create trigger authorizations_no_truncate
  before truncate on authorizations
  for each statement execute function refuse_change();

create table schedules (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  giver_id uuid not null,
  fund_id uuid not null,
  payment_method_id uuid not null,
  authorization_id uuid not null,
  amount_cents bigint not null check (amount_cents > 0),
  cover_fee boolean not null default false,
  fee_cover_cents bigint not null default 0 check (fee_cover_cents >= 0),
  cadence text not null check (cadence in ('weekly', 'biweekly', 'semimonthly', 'monthly')),
  anchor_weekday smallint check (anchor_weekday between 1 and 7),
  anchor_day_1 smallint check (anchor_day_1 between 1 and 31),
  anchor_day_2 smallint check (anchor_day_2 between 1 and 31),
  start_date date not null,
  next_due_date date,
  status text not null default 'active'
    check (status in ('active', 'paused', 'cancelled', 'blocked')),
  created_at timestamptz not null,
  updated_at timestamptz not null,
  cancelled_at timestamptz,
  unique (tenant_id, id),
  foreign key (tenant_id, giver_id) references givers (tenant_id, id),
  foreign key (tenant_id, fund_id) references funds (tenant_id, id),
  foreign key (tenant_id, payment_method_id) references payment_methods (tenant_id, id),
  foreign key (tenant_id, authorization_id) references authorizations (tenant_id, id),
  check (cover_fee or fee_cover_cents = 0),
  check (
    (cadence in ('weekly', 'biweekly')
      and anchor_weekday is not null and anchor_day_1 is null and anchor_day_2 is null)
    or (cadence = 'monthly'
      and anchor_weekday is null and anchor_day_1 is not null and anchor_day_2 is null)
    or (cadence = 'semimonthly'
      and anchor_weekday is null and anchor_day_1 is not null and anchor_day_2 is not null
      and anchor_day_1 < anchor_day_2)
  ),
  check (next_due_date is null or next_due_date >= start_date),
  check ((status = 'cancelled') = (cancelled_at is not null))
);

-- ---------------------------------------------------------------------------------------
-- Gifts, attempts, events, adjustments
-- ---------------------------------------------------------------------------------------

create table gifts (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  giver_id uuid not null,
  fund_id uuid not null,
  schedule_id uuid,
  due_date date,
  amount_cents bigint not null check (amount_cents > 0),
  fee_cover_cents bigint not null default 0 check (fee_cover_cents >= 0),
  total_cents bigint generated always as (amount_cents + fee_cover_cents) stored,
  payment_method_id uuid,
  method_kind text check (method_kind in ('card', 'bank')),
  checkout_ref text,
  payment_ref text,
  status text not null default 'created'
    check (status in
      ('created', 'pending', 'processing', 'succeeded', 'failed', 'unknown', 'cancelled')),
  effective_date date,
  succeeded_at timestamptz,
  created_at timestamptz not null,
  updated_at timestamptz not null,
  unique (tenant_id, id),
  -- Decision D18, M3: a schedule cannot have two gifts for the same date.
  constraint gifts_one_per_schedule_and_date unique (schedule_id, due_date),
  unique (tenant_id, checkout_ref),
  unique (tenant_id, payment_ref),
  foreign key (tenant_id, giver_id) references givers (tenant_id, id),
  foreign key (tenant_id, fund_id) references funds (tenant_id, id),
  foreign key (tenant_id, schedule_id) references schedules (tenant_id, id),
  foreign key (tenant_id, payment_method_id) references payment_methods (tenant_id, id),
  check ((schedule_id is null) = (due_date is null)),
  -- succeeded_at records that the gift has succeeded; succeeded is final, so it never clears.
  check ((status = 'succeeded') = (succeeded_at is not null)),
  check (status <> 'succeeded' or effective_date is not null)
);
comment on column gifts.effective_date is
  'The date used on statements, in the church''s time zone (CPA rule for bank gifts).';

-- The gift status machine, generated from contracts.ledger.GIFT_TRANSITIONS (a test
-- compares the two).
create function gift_transition_allowed(from_status text, to_status text) returns boolean
  language sql immutable parallel safe
  as $$
    select (from_status, to_status) in (
      ('created', 'pending'), ('created', 'processing'), ('created', 'succeeded'),
      ('created', 'failed'), ('created', 'unknown'), ('created', 'cancelled'),
      ('pending', 'processing'), ('pending', 'succeeded'), ('pending', 'failed'),
      ('pending', 'unknown'), ('pending', 'cancelled'),
      ('processing', 'succeeded'), ('processing', 'failed'),
      ('failed', 'pending'), ('failed', 'processing'), ('failed', 'succeeded'),
      ('failed', 'unknown'), ('failed', 'cancelled'),
      ('unknown', 'pending'), ('unknown', 'processing'), ('unknown', 'succeeded'),
      ('unknown', 'failed'), ('unknown', 'cancelled')
    )
  $$;

create function gifts_guard() returns trigger
  language plpgsql
  as $$
  begin
    if tg_op = 'INSERT' then
      if new.status = 'succeeded' then
        raise exception 'a gift cannot be created as succeeded' using errcode = 'P0001';
      end if;
      return new;
    end if;
    if tg_op = 'DELETE' then
      raise exception 'gifts are never deleted' using errcode = 'P0001';
    end if;
    -- M2, M3: once succeeded, the money facts of a gift never change.
    if old.succeeded_at is not null and (
         new.amount_cents is distinct from old.amount_cents
         or new.fee_cover_cents is distinct from old.fee_cover_cents
         or new.fund_id is distinct from old.fund_id
         or new.giver_id is distinct from old.giver_id
         or new.succeeded_at is distinct from old.succeeded_at
         or new.effective_date is distinct from old.effective_date
         or new.payment_ref is distinct from old.payment_ref) then
      raise exception 'gift % has succeeded; its amounts, fund and giver cannot change', old.id
        using errcode = 'P0001';
    end if;
    if new.tenant_id is distinct from old.tenant_id
       or new.schedule_id is distinct from old.schedule_id
       or new.due_date is distinct from old.due_date then
      raise exception 'a gift''s church, schedule and due date never change'
        using errcode = 'P0001';
    end if;
    if new.status is distinct from old.status
       and not gift_transition_allowed(old.status, new.status) then
      raise exception 'gift status cannot move from % to %', old.status, new.status
        using errcode = 'P0001';
    end if;
    return new;
  end
  $$;
create trigger gifts_guard
  before insert or update or delete on gifts
  for each row execute function gifts_guard();
create trigger gifts_no_truncate
  before truncate on gifts
  for each statement execute function refuse_change();

create table gift_attempts (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  gift_id uuid not null,
  attempt_no integer not null check (attempt_no > 0),
  idempotency_key text not null unique,
  payment_ref text,
  status text not null default 'started'
    check (status in ('started', 'succeeded', 'processing', 'requires_action', 'failed',
                      'unknown', 'not_sent')),
  failure_code text check (length(failure_code) <= 100),
  processor_code text check (length(processor_code) <= 100),
  started_at timestamptz not null,
  finished_at timestamptz,
  unique (tenant_id, id),
  unique (gift_id, attempt_no),
  foreign key (tenant_id, gift_id) references gifts (tenant_id, id),
  -- Decision D18: the request label is derived from the attempt row only
  -- (contracts.ledger.idempotency_key_for).
  check (idempotency_key = 'gift-' || gift_id::text || '-attempt-' || attempt_no::text),
  check (finished_at is null or finished_at >= started_at),
  check ((status in ('failed', 'requires_action')) = (failure_code is not null))
);

create table gift_events (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  gift_id uuid not null,
  from_status text
    check (from_status in
      ('created', 'pending', 'processing', 'succeeded', 'failed', 'unknown', 'cancelled')),
  to_status text not null
    check (to_status in
      ('created', 'pending', 'processing', 'succeeded', 'failed', 'unknown', 'cancelled')),
  occurred_at timestamptz not null,
  reason text not null check (length(reason) between 1 and 500),
  attempt_id uuid,
  provider_event_id text,
  unique (tenant_id, id),
  foreign key (tenant_id, gift_id) references gifts (tenant_id, id),
  foreign key (tenant_id, attempt_id) references gift_attempts (tenant_id, id),
  check (from_status is distinct from to_status),
  check (from_status is not null or to_status = 'created'
         or to_status in ('pending', 'processing'))
);
comment on table gift_events is 'Every gift status change: from, to, when, why. Append-only.';
create trigger gift_events_append_only
  before update or delete on gift_events
  for each row execute function refuse_change();
create trigger gift_events_no_truncate
  before truncate on gift_events
  for each statement execute function refuse_change();

create table adjustments (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  gift_id uuid not null,
  kind text not null check (kind in ('refund', 'dispute', 'dispute_reversal', 'return')),
  amount_cents bigint not null,
  processor_ref text not null check (length(processor_ref) between 1 and 200),
  occurred_at timestamptz not null,
  recorded_at timestamptz not null,
  effective_date date not null,
  unique (tenant_id, id),
  unique (tenant_id, processor_ref),
  foreign key (tenant_id, gift_id) references gifts (tenant_id, id),
  -- contracts.ledger.ADJUSTMENT_SIGN
  check ((kind = 'dispute_reversal' and amount_cents > 0)
         or (kind <> 'dispute_reversal' and amount_cents < 0))
);
comment on table adjustments is
  'Refunds, disputes, dispute reversals and returns learned from the processor (D20). '
  'Signed cents. Append-only; never edits the gift.';
create trigger adjustments_append_only
  before update or delete on adjustments
  for each row execute function refuse_change();
create trigger adjustments_no_truncate
  before truncate on adjustments
  for each statement execute function refuse_change();

-- ---------------------------------------------------------------------------------------
-- Processor events, payouts, reconciliation
-- ---------------------------------------------------------------------------------------

create table provider_events (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  provider_account_id uuid not null,
  event_id text not null check (length(event_id) between 1 and 200),
  type text not null check (length(type) between 1 and 200),
  object_kind text not null
    check (object_kind in ('checkout', 'payment', 'payment_method', 'refund', 'dispute',
                           'payout', 'other')),
  object_ref text not null check (length(object_ref) between 1 and 200),
  livemode boolean not null,
  received_at timestamptz not null,
  processed_at timestamptz,
  outcome text not null default 'received'
    check (outcome in ('received', 'applied', 'ignored', 'retry_later', 'failed')),
  tries integer not null default 0 check (tries >= 0),
  unique (tenant_id, id),
  unique (tenant_id, event_id),
  foreign key (tenant_id, provider_account_id) references provider_accounts (tenant_id, id)
);
comment on table provider_events is
  'Processor events received: id, type, object reference. Never the body (D15).';

create table payouts (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  processor_payout_ref text not null check (length(processor_payout_ref) between 1 and 200),
  amount_cents bigint not null,
  arrival_date date not null,
  processor_status text not null
    check (processor_status in ('pending', 'in_transit', 'paid', 'failed', 'canceled')),
  reconcile_status text not null default 'pending'
    check (reconcile_status in ('pending', 'matched', 'mismatch')),
  mismatch_cents bigint not null default 0,
  reconciled_at timestamptz,
  created_at timestamptz not null,
  updated_at timestamptz not null,
  unique (tenant_id, id),
  unique (tenant_id, processor_payout_ref),
  check (reconcile_status <> 'matched' or mismatch_cents = 0),
  check ((reconcile_status = 'pending') = (reconciled_at is null))
);

create table payout_lines (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  payout_id uuid not null,
  processor_ref text not null check (length(processor_ref) between 1 and 200),
  category text not null
    check (category in ('charge', 'refund', 'dispute', 'dispute_reversal', 'return', 'fee',
                        'adjustment', 'payout', 'other')),
  gross_cents bigint not null,
  fee_cents bigint not null,
  net_cents bigint not null,
  payment_ref text,
  source_ref text,
  fee_billed_separately boolean not null default false,
  gift_id uuid,
  adjustment_id uuid,
  created_at timestamptz not null,
  unique (tenant_id, id),
  unique (tenant_id, processor_ref),
  foreign key (tenant_id, payout_id) references payouts (tenant_id, id),
  foreign key (tenant_id, gift_id) references gifts (tenant_id, id),
  foreign key (tenant_id, adjustment_id) references adjustments (tenant_id, id),
  check (net_cents = gross_cents - fee_cents),
  check (gift_id is null or adjustment_id is null)
);

create table month_signoffs (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  month date not null check (extract(day from month) = 1),
  signed_by uuid not null,
  signed_at timestamptz not null,
  totals jsonb not null check (jsonb_typeof(totals) = 'object'),
  unique (tenant_id, id),
  unique (tenant_id, month, signed_by)
);
comment on table month_signoffs is
  'Who signed off each month''s deposit check. Append-only. Refused while any payout '
  'arriving that month is pending or mismatched (M7).';

create function month_signoffs_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if exists (
      select 1 from public.payouts p
      where p.tenant_id = new.tenant_id
        and p.arrival_date >= new.month
        and p.arrival_date < (new.month + interval '1 month')
        and p.reconcile_status in ('mismatch', 'pending')
    ) then
      raise exception 'month % cannot be signed off: a payout is unchecked or does not match',
        to_char(new.month, 'YYYY-MM')
        using errcode = 'P0001';
    end if;
    return new;
  end
  $$;
create trigger month_signoffs_require_matched_payouts
  before insert on month_signoffs
  for each row execute function month_signoffs_guard();
create trigger month_signoffs_append_only
  before update or delete on month_signoffs
  for each row execute function refuse_change();
create trigger month_signoffs_no_truncate
  before truncate on month_signoffs
  for each statement execute function refuse_change();

-- ---------------------------------------------------------------------------------------
-- Church users, roles, sign-in
-- ---------------------------------------------------------------------------------------

create table users (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  email_bidx bytea not null check (length(email_bidx) = 32),
  email_bidx_key_version integer not null check (email_bidx_key_version > 0),
  identity_sealed bytea not null,
  totp_secret_sealed bytea,
  status text not null default 'invited' check (status in ('invited', 'active', 'disabled')),
  created_at timestamptz not null,
  updated_at timestamptz not null,
  unique (tenant_id, id),
  unique (tenant_id, email_bidx),
  check (status <> 'active' or totp_secret_sealed is not null)
);
comment on table users is
  'Church people who are not acting as givers. Sealed identity and TOTP secret (D16).';

alter table month_signoffs
  add foreign key (tenant_id, signed_by) references users (tenant_id, id);

create table user_roles (
  tenant_id uuid not null references tenants (id),
  user_id uuid not null,
  role text not null
    check (role in ('officer', 'steward', 'bookkeeper', 'leader', 'reviewer')),
  granted_at timestamptz not null,
  granted_by uuid,
  primary key (tenant_id, user_id, role),
  foreign key (tenant_id, user_id) references users (tenant_id, id),
  foreign key (tenant_id, granted_by) references users (tenant_id, id)
);

create table login_tokens (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  token_hash bytea not null unique check (length(token_hash) = 32),
  purpose text not null check (purpose in ('giver_sign_in', 'user_sign_in')),
  giver_id uuid,
  user_id uuid,
  created_at timestamptz not null,
  expires_at timestamptz not null,
  used_at timestamptz,
  unique (tenant_id, id),
  foreign key (tenant_id, giver_id) references givers (tenant_id, id),
  foreign key (tenant_id, user_id) references users (tenant_id, id),
  check (expires_at > created_at),
  check (used_at is null or used_at >= created_at),
  check ((purpose = 'giver_sign_in' and giver_id is not null and user_id is null)
         or (purpose = 'user_sign_in' and user_id is not null and giver_id is null))
);
comment on table login_tokens is
  'Single-use sign-in links. Only the SHA-256 of the token is stored, never the token.';

create table sessions (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  token_hash bytea not null unique check (length(token_hash) = 32),
  subject_kind text not null check (subject_kind in ('giver', 'user')),
  giver_id uuid,
  user_id uuid,
  created_at timestamptz not null,
  expires_at timestamptz not null,
  last_seen_at timestamptz not null,
  stepped_up_at timestamptz,
  revoked_at timestamptz,
  unique (tenant_id, id),
  foreign key (tenant_id, giver_id) references givers (tenant_id, id),
  foreign key (tenant_id, user_id) references users (tenant_id, id),
  check (expires_at > created_at),
  check ((subject_kind = 'giver' and giver_id is not null and user_id is null)
         or (subject_kind = 'user' and user_id is not null and giver_id is null)),
  check (subject_kind = 'user' or stepped_up_at is null)
);
comment on table sessions is 'Signed-in sessions. Only the SHA-256 of the token is stored.';

-- ---------------------------------------------------------------------------------------
-- The audit log: per church, gap-free, hash-chained, append-only (S14)
-- ---------------------------------------------------------------------------------------

create table audit_log (
  tenant_id uuid not null references tenants (id),
  seq bigint not null check (seq > 0),
  occurred_at timestamptz not null,
  actor_kind text not null
    check (actor_kind in ('giver', 'user', 'operator', 'system', 'anonymous')),
  actor_id text not null check (length(actor_id) between 1 and 200),
  action text not null check (action ~ '^[a-z][a-z0-9_.]{0,63}$'),
  subject_kind text not null check (subject_kind ~ '^[a-z][a-z0-9_.]{0,63}$'),
  subject_id text not null check (length(subject_id) between 1 and 200),
  reason text check (length(reason) <= 1000),
  data text not null check (jsonb_typeof(data::jsonb) = 'object'),
  prev_hash bytea not null check (length(prev_hash) = 32),
  hash bytea not null check (length(hash) = 32),
  primary key (tenant_id, seq)
);
comment on table audit_log is
  'Who did what, per church. seq has no gaps; hash = sha256(''giving-audit-v1'' || prev_hash '
  '|| payload), computed by audit_log_chain() exactly as contracts.audit.audit_payload. '
  'Append-only: giving_app has INSERT and SELECT only.';

-- Length-prefixed UTF-8 field, or FF FF FF FF for NULL (contracts.audit._field).
create function audit_field(value text) returns bytea
  language sql immutable parallel safe
  as $$
    select case when value is null then '\xffffffff'::bytea
           else int4send(octet_length(convert_to(value, 'UTF8')))
                || convert_to(value, 'UTF8') end
  $$;

create function audit_log_chain() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    last_seq bigint;
    last_hash bytea;
    payload bytea;
    expected bytea;
  begin
    -- One writer per church at a time, so seq has no gaps and the chain does not fork.
    perform pg_advisory_xact_lock(hashtextextended('giving.audit_log:' || new.tenant_id::text, 0));
    select a.seq, a.hash into last_seq, last_hash
      from public.audit_log a
      where a.tenant_id = new.tenant_id
      order by a.seq desc
      limit 1;
    if last_seq is null then
      last_seq := 0;
      last_hash := decode(repeat('00', 32), 'hex');
    end if;
    if new.seq is not null and new.seq <> last_seq + 1 then
      raise exception 'audit seq must be %, not %', last_seq + 1, new.seq
        using errcode = 'P0001';
    end if;
    if new.prev_hash is not null and new.prev_hash <> last_hash then
      raise exception 'audit prev_hash does not match the previous entry'
        using errcode = 'P0001';
    end if;
    new.seq := last_seq + 1;
    new.prev_hash := last_hash;
    payload := audit_field(new.tenant_id::text)
      || int8send(new.seq)
      || audit_field(to_char(new.occurred_at at time zone 'UTC',
                             'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'))
      || audit_field(new.actor_kind)
      || audit_field(new.actor_id)
      || audit_field(new.action)
      || audit_field(new.subject_kind)
      || audit_field(new.subject_id)
      || audit_field(new.reason)
      || audit_field(new.data);
    expected := sha256(convert_to('giving-audit-v1', 'UTF8') || last_hash || payload);
    if new.hash is not null and new.hash <> expected then
      raise exception 'audit hash does not match its contents' using errcode = 'P0001';
    end if;
    new.hash := expected;
    return new;
  end
  $$;
create trigger audit_log_chain
  before insert on audit_log
  for each row execute function audit_log_chain();
create trigger audit_log_append_only
  before update or delete on audit_log
  for each row execute function refuse_change();
create trigger audit_log_no_truncate
  before truncate on audit_log
  for each statement execute function refuse_change();

-- ---------------------------------------------------------------------------------------
-- Email outbox and statements
-- ---------------------------------------------------------------------------------------

create table outbox_emails (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  kind text not null
    check (kind in ('gift_receipt', 'gift_failed', 'schedule_confirmation', 'schedule_changed',
                    'schedule_cancelled', 'payment_method_blocked', 'year_end_statement',
                    'corrected_statement', 'giver_sign_in_link', 'user_sign_in_link',
                    'officer_alert', 'audit_monthly_summary', 'operator_access_notice')),
  template_version text not null check (length(template_version) between 1 and 100),
  recipient_sealed bytea not null,
  params_sealed bytea not null,
  dedupe_key text not null check (length(dedupe_key) between 1 and 300),
  status text not null default 'queued'
    check (status in ('queued', 'sent', 'failed', 'cancelled')),
  tries integer not null default 0 check (tries >= 0),
  last_error_code text check (length(last_error_code) <= 100),
  created_at timestamptz not null,
  send_after timestamptz not null,
  sent_at timestamptz,
  unique (tenant_id, id),
  unique (tenant_id, dedupe_key),
  check ((status = 'sent') = (sent_at is not null))
);

create table statements (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  giver_id uuid not null,
  year integer not null check (year between 2000 and 2200),
  version integer not null check (version > 0),
  total_cents bigint not null check (total_cents >= 0),
  content_sha256 bytea not null check (length(content_sha256) = 32),
  content_sealed bytea not null,
  created_at timestamptz not null,
  sent_at timestamptz,
  unique (tenant_id, id),
  unique (tenant_id, giver_id, year, version),
  foreign key (tenant_id, giver_id) references givers (tenant_id, id),
  check (sent_at is null or sent_at >= created_at)
);
comment on table statements is
  'Year-end statements: a sealed copy of exactly what was sent. A correction is a new '
  'version. Rows never change except sent_at, set once.';

create function statements_guard() returns trigger
  language plpgsql
  as $$
  begin
    if tg_op = 'UPDATE'
       and old.sent_at is null
       and new.sent_at is not null
       and (to_jsonb(new) - 'sent_at') = (to_jsonb(old) - 'sent_at') then
      return new;
    end if;
    raise exception 'statements are kept as sent; only setting sent_at once is allowed'
      using errcode = 'P0001';
  end
  $$;
create trigger statements_append_only
  before update or delete on statements
  for each row execute function statements_guard();
create trigger statements_no_truncate
  before truncate on statements
  for each statement execute function refuse_change();

-- ---------------------------------------------------------------------------------------
-- Rate check, rate limits, scheduler runs
-- ---------------------------------------------------------------------------------------

create table rate_check (
  tenant_id uuid primary key references tenants (id),
  state text not null default 'not_applied'
    check (state in ('not_applied', 'applied', 'church_says_approved', 'verified',
                     'mismatch')),
  applied_on date,
  approved_on date,
  verified_on date,
  expected_card_pct_bp integer check (expected_card_pct_bp between 0 and 9999),
  expected_card_fixed_cents bigint check (expected_card_fixed_cents >= 0),
  clean_match_count integer not null default 0 check (clean_match_count >= 0),
  last_mismatch_at timestamptz,
  last_mismatch_payment_ref text,
  updated_at timestamptz not null,
  check (state not in ('church_says_approved', 'verified', 'mismatch')
         or (expected_card_pct_bp is not null and expected_card_fixed_cents is not null)),
  check (state <> 'verified' or verified_on is not null)
);
comment on table rate_check is 'The nonprofit rate state (PLAN part 3).';

create table rate_buckets (
  tenant_id uuid not null references tenants (id),
  bucket_key bytea not null check (length(bucket_key) between 1 and 64),
  window_start timestamptz not null,
  hits integer not null default 0 check (hits >= 0),
  primary key (tenant_id, bucket_key, window_start)
);
comment on column rate_buckets.bucket_key is
  'A keyed hash of what is limited (an address, an email index), never the raw value.';

create table scheduler_runs (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  run_date date not null,
  started_at timestamptz not null,
  finished_at timestamptz,
  outcome text not null default 'running'
    check (outcome in ('running', 'completed', 'stopped_ceiling', 'stopped_switch',
                       'failed')),
  gifts_due integer not null default 0 check (gifts_due >= 0),
  gifts_charged integer not null default 0 check (gifts_charged >= 0),
  total_cents bigint not null default 0 check (total_cents >= 0),
  error_code text check (length(error_code) <= 100),
  unique (tenant_id, id),
  check (finished_at is null or finished_at >= started_at),
  check ((outcome = 'running') = (finished_at is null))
);

-- ---------------------------------------------------------------------------------------
-- Indexes: every tenant_id and every foreign key (BUILD.md section 5).
-- Composite (tenant_id, x) indexes serve both. Primary keys and unique constraints that
-- start with tenant_id already index it.
-- ---------------------------------------------------------------------------------------

create index tenant_keys_tenant on tenant_keys (tenant_id, kind, version);
create index provider_accounts_tenant on provider_accounts (tenant_id);
create index funds_tenant on funds (tenant_id);
create index givers_tenant on givers (tenant_id);
create index payment_methods_giver on payment_methods (tenant_id, giver_id);
create index authorizations_giver on authorizations (tenant_id, giver_id);
create index authorizations_payment_method on authorizations (tenant_id, payment_method_id);
create index schedules_giver on schedules (tenant_id, giver_id);
create index schedules_fund on schedules (tenant_id, fund_id);
create index schedules_payment_method on schedules (tenant_id, payment_method_id);
create index schedules_authorization on schedules (tenant_id, authorization_id);
create index schedules_due on schedules (tenant_id, status, next_due_date);
create index gifts_giver on gifts (tenant_id, giver_id);
create index gifts_fund on gifts (tenant_id, fund_id);
create index gifts_schedule on gifts (tenant_id, schedule_id, due_date);
create index gifts_payment_method on gifts (tenant_id, payment_method_id);
create index gifts_status on gifts (tenant_id, status);
create index gifts_effective_date on gifts (tenant_id, effective_date);
create index gift_attempts_gift on gift_attempts (tenant_id, gift_id);
create index gift_attempts_status on gift_attempts (tenant_id, status);
create index gift_events_gift on gift_events (tenant_id, gift_id, occurred_at);
create index gift_events_attempt on gift_events (tenant_id, attempt_id);
create index adjustments_gift on adjustments (tenant_id, gift_id);
create index provider_events_account on provider_events (tenant_id, provider_account_id);
create index provider_events_outcome on provider_events (tenant_id, outcome);
create index payouts_arrival on payouts (tenant_id, arrival_date);
create index payout_lines_payout on payout_lines (tenant_id, payout_id);
create index payout_lines_gift on payout_lines (tenant_id, gift_id);
create index payout_lines_adjustment on payout_lines (tenant_id, adjustment_id);
create index payout_lines_payment_ref on payout_lines (tenant_id, payment_ref);
create index month_signoffs_signed_by on month_signoffs (tenant_id, signed_by);
create index users_tenant on users (tenant_id);
create index user_roles_user on user_roles (tenant_id, user_id);
create index user_roles_granted_by on user_roles (tenant_id, granted_by);
create index login_tokens_giver on login_tokens (tenant_id, giver_id);
create index login_tokens_user on login_tokens (tenant_id, user_id);
create index sessions_giver on sessions (tenant_id, giver_id);
create index sessions_user on sessions (tenant_id, user_id);
create index outbox_emails_due on outbox_emails (tenant_id, status, send_after);
create index statements_giver on statements (tenant_id, giver_id, year);
create index scheduler_runs_date on scheduler_runs (tenant_id, run_date);

-- ---------------------------------------------------------------------------------------
-- Row-level security: enabled AND forced on every table (D9, S1, S2)
-- ---------------------------------------------------------------------------------------

-- Global tables: only service_tx.
alter table tenants enable row level security;
alter table tenants force row level security;
create policy service_only on tenants
  using (app_is_service()) with check (app_is_service());

alter table service_switches enable row level security;
alter table service_switches force row level security;
create policy service_only on service_switches
  using (app_is_service()) with check (app_is_service());

-- schema_migrations is created by the runner before this file runs. Enabled, not forced:
-- the owner (the runner) reads and writes it; giving_app sees it only in service_tx.
alter table schema_migrations enable row level security;
create policy service_only on schema_migrations
  using (app_is_service()) with check (app_is_service());

-- Church tables: only the church set by tenant_tx.
do $$
declare
  t text;
begin
  foreach t in array array[
    'tenant_settings', 'tenant_keys', 'provider_accounts', 'funds', 'givers',
    'payment_methods', 'authorizations', 'schedules', 'gifts', 'gift_attempts',
    'gift_events', 'adjustments', 'provider_events', 'payouts', 'payout_lines',
    'month_signoffs', 'users', 'user_roles', 'login_tokens', 'sessions', 'audit_log',
    'outbox_emails', 'statements', 'rate_check', 'rate_buckets', 'scheduler_runs'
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

-- ---------------------------------------------------------------------------------------
-- Grants to giving_app: only what each table needs
-- ---------------------------------------------------------------------------------------

revoke all on all tables in schema public from public;
revoke all on all functions in schema public from public;
grant execute on function app_tenant_id(), app_is_service(), gift_transition_allowed(text, text),
  audit_field(text) to giving_app;

grant select on schema_migrations to giving_app;
grant select, insert, update (slug, display_name, status, updated_at) on tenants to giving_app;
grant select, update (is_off, reason, changed_at, changed_by) on service_switches to giving_app;

grant select, insert, update on tenant_settings to giving_app;
grant select, insert, update (retired_at) on tenant_keys to giving_app;
grant select, insert, update on provider_accounts to giving_app;
grant select, insert, update on funds to giving_app;
grant select, insert, update on givers to giving_app;
grant select, insert, update on payment_methods to giving_app;
grant select, insert, update (revoked_at, revoked_reason) on authorizations to giving_app;
grant select, insert, update on schedules to giving_app;
grant select, insert, update on gifts to giving_app;
grant select, insert, update on gift_attempts to giving_app;
grant select, insert on gift_events to giving_app;
grant select, insert on adjustments to giving_app;
grant select, insert, update on provider_events to giving_app;
grant select, insert, update on payouts to giving_app;
grant select, insert, update (gift_id, adjustment_id) on payout_lines to giving_app;
grant select, insert on month_signoffs to giving_app;
grant select, insert, update on users to giving_app;
grant select, insert, delete on user_roles to giving_app;
grant select, insert, update (used_at), delete on login_tokens to giving_app;
grant select, insert, update (last_seen_at, stepped_up_at, revoked_at, expires_at), delete
  on sessions to giving_app;
grant select, insert on audit_log to giving_app;
grant select, insert, update (status, tries, last_error_code, send_after, sent_at)
  on outbox_emails to giving_app;
grant select, insert, update (sent_at) on statements to giving_app;
grant select, insert, update on rate_check to giving_app;
grant select, insert, update, delete on rate_buckets to giving_app;
grant select, insert, update on scheduler_runs to giving_app;
