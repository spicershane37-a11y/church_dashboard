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
--   * tenants: a service_tx sees every church; a tenant_tx sees only its own row; neither can
--     insert a church or change its status directly. Those go through the two SECURITY
--     DEFINER functions create_tenant() and set_tenant_status() (decision D31).
--   * service_switches can be read in any transaction and changed only in a service_tx.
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

-- Functions are not callable by PUBLIC by default: every grant of EXECUTE is explicit, so a
-- later SECURITY DEFINER function cannot be called by anyone by accident (review L6).
alter default privileges revoke execute on functions from public;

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
  -- contracts.reasons.SwitchReason: a code, never free text (decision D27).
  reason_code text
    check (reason_code in ('incident', 'maintenance', 'church_request', 'security_review',
                           'test', 'resolved')),
  changed_at timestamptz not null,
  -- Who changed it: an operator or system label, never a person's name.
  changed_by text not null check (changed_by ~ '^[a-z][a-z0-9_.-]{0,63}$')
);
comment on table service_switches is
  'The service-wide off switches (S21). Readable in any transaction; changed only in '
  'service_tx.';

insert into service_switches (name, is_off, reason_code, changed_at, changed_by) values
  ('all_giving', false, null, now(), 'migration'),
  ('recurring_runs', false, null, now(), 'migration');

-- ---------------------------------------------------------------------------------------
-- Church settings and keys
-- ---------------------------------------------------------------------------------------

-- An IANA time zone name the database knows (review L10).
create function valid_time_zone(tz text) returns boolean
  language sql stable parallel safe
  set search_path = pg_catalog, pg_temp
  as $$
    select tz ~ '^[A-Za-z_]+(/[A-Za-z0-9_+-]+)*$'
       and exists (select 1 from pg_timezone_names where name = tz)
  $$;

-- A settings JSON object of the current version (contracts.settings.SETTINGS_JSON_VERSION).
create function settings_json_ok(j jsonb) returns boolean
  language sql immutable parallel safe
  as $$ select jsonb_typeof(j) = 'object' and j -> 'version' = '1'::jsonb $$;

-- contracts.settings.Limits: 0 < min <= max <= $1,000,000; 0 < ceiling <= $1,000,000.
create function settings_limits_ok(j jsonb) returns boolean
  language sql immutable parallel safe
  as $$
    select coalesce(
      jsonb_typeof(j -> 'min_gift_cents') = 'number'
      and jsonb_typeof(j -> 'max_gift_cents') = 'number'
      and jsonb_typeof(j -> 'daily_run_ceiling_cents') = 'number'
      and (j ->> 'min_gift_cents')::bigint > 0
      and (j ->> 'max_gift_cents')::bigint >= (j ->> 'min_gift_cents')::bigint
      and (j ->> 'max_gift_cents')::bigint <= 100000000
      and (j ->> 'daily_run_ceiling_cents')::bigint between 1 and 100000000,
      false)
  $$;

-- contracts.authz.MIN_SMALL_GROUP_THRESHOLD: no church may hide groups smaller than 3 less.
create function settings_policy_ok(j jsonb) returns boolean
  language sql immutable parallel safe
  as $$
    select coalesce(jsonb_typeof(j -> 'small_group_threshold') = 'number'
                    and (j ->> 'small_group_threshold')::integer between 3 and 100, false)
  $$;

create table tenant_settings (
  tenant_id uuid primary key references tenants (id),
  time_zone text not null check (valid_time_zone(time_zone)),
  -- Each JSON object is the to_json() of one contracts type (decision D26).
  profile jsonb not null check (settings_json_ok(profile)),             -- ChurchProfile
  policy jsonb not null
    check (settings_json_ok(policy) and settings_policy_ok(policy)),    -- authz.ChurchPolicy
  features jsonb not null check (settings_json_ok(features)),           -- Features
  fee_rates jsonb not null check (settings_json_ok(fee_rates)),         -- FeeRates
  limits jsonb not null
    check (settings_json_ok(limits) and settings_limits_ok(limits)),    -- Limits
  giving_enabled boolean not null default false,
  recurring_paused boolean not null default false,
  updated_at timestamptz not null
);
comment on table tenant_settings is
  'One row per church, made by create_tenant(): profile, privacy policy, feature switches, '
  'fee rates and limits (typed JSON, contracts.settings), time zone, the church off switch '
  'and the recurring pause.';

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
  -- The catch-up job's place in the processor's event list (review M5): the id of the last
  -- event it has seen, and when it last reached the end.
  events_cursor text check (length(events_cursor) between 1 and 200),
  events_caught_up_at timestamptz,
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
      and capabilities -> 'can_create_payments' = 'true'::jsonb
      and capabilities_probed_at is not null,
      false)
  ),
  -- FakeProvider exists for tests and development: it is never a live account (review L5).
  constraint provider_accounts_fake_is_test_only check (processor <> 'fake' or mode = 'test'),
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

-- The key version inside a sealed value (contracts.vault.Sealed.encode: one format byte 1,
-- then the key version as four bytes big-endian), or NULL if it is not a sealed value.
create function sealed_key_version(sealed bytea) returns integer
  language sql immutable parallel safe
  as $$
    select case when length(sealed) >= 1 + 4 + 12 + 16 and get_byte(sealed, 0) = 1
           then ('x' || encode(substring(sealed from 2 for 4), 'hex'))::bit(32)::integer end
  $$;

create table payment_methods (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  giver_id uuid not null,
  processor_ref text not null check (length(processor_ref) between 1 and 200),
  kind text not null check (kind in ('card', 'bank')),
  card_brand text
    check (card_brand in ('visa', 'mastercard', 'amex', 'discover', 'diners', 'jcb',
                          'unionpay', 'other')),
  -- A bank's name is sealed (purpose payment_method.bank_name), never plain (D27).
  bank_name_sealed bytea,
  last4 text check (last4 ~ '^[0-9]{4}$'),
  funding text not null default 'unknown' check (funding in ('debit', 'credit', 'unknown')),
  mandate_ref text check (length(mandate_ref) between 1 and 200),
  status text not null default 'active'
    check (status in ('pending_verification', 'active', 'blocked', 'removed')),
  created_at timestamptz not null,
  updated_at timestamptz not null,
  unique (tenant_id, id),
  -- Giver-scoped key: rows that name a payment method name it with its giver (D30).
  unique (tenant_id, giver_id, id),
  unique (tenant_id, processor_ref),
  foreign key (tenant_id, giver_id) references givers (tenant_id, id),
  check (kind = 'card' or (funding = 'unknown' and card_brand is null)),
  check (kind = 'bank' or bank_name_sealed is null),
  check (kind = 'card' or status <> 'active' or mandate_ref is not null)
);
comment on table payment_methods is
  'Saved methods: processor reference, card brand, last four, debit or credit, a sealed '
  'bank name. Never the number.';

create function payment_methods_guard() returns trigger
  language plpgsql
  as $$
  begin
    if tg_op = 'DELETE' then
      raise exception 'payment methods are never deleted; mark them removed'
        using errcode = 'P0001';
    end if;
    if new.tenant_id is distinct from old.tenant_id
       or new.giver_id is distinct from old.giver_id
       or new.kind is distinct from old.kind
       or new.processor_ref is distinct from old.processor_ref
       or (old.status = 'removed' and new.status <> 'removed') then
      raise exception 'a payment method''s giver, kind and reference never change, and'
                      ' removed is final'
        using errcode = 'P0001';
    end if;
    return new;
  end
  $$;
create trigger payment_methods_guard
  before update or delete on payment_methods
  for each row execute function payment_methods_guard();

create table authorizations (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  giver_id uuid not null,
  -- May be set once, from NULL, when the method becomes known after the giver accepted.
  payment_method_id uuid,
  -- The schedule this permission is for (required for the recurring kinds).
  schedule_id uuid,
  kind text not null
    check (kind in ('recurring_bank', 'recurring_card', 'one_time_bank', 'saved_bank')),
  wording_version text not null check (wording_version ~ '^[a-z0-9][a-z0-9._-]{0,99}$'),
  -- The exact text shown, sealed (purpose authorization.text; decision D27), the key
  -- version that sealed it, and the SHA-256 of the UTF-8 plaintext (computed by the
  -- program before sealing; P05 tests it equals what was rendered, byte for byte).
  text_sealed bytea not null,
  text_key_version integer not null check (text_key_version > 0),
  text_sha256 bytea not null check (length(text_sha256) = 32),
  accepted_at timestamptz not null,
  revoked_at timestamptz,
  revoked_reason_code text
    check (revoked_reason_code in ('giver_stopped', 'giver_changed_method',
                                   'giver_changed_gift', 'schedule_cancelled',
                                   'payment_method_blocked', 'payment_method_removed',
                                   'church_closed')),
  unique (tenant_id, id),
  unique (tenant_id, giver_id, id),
  foreign key (tenant_id, giver_id) references givers (tenant_id, id),
  foreign key (tenant_id, giver_id, payment_method_id)
    references payment_methods (tenant_id, giver_id, id),
  check (sealed_key_version(text_sealed) = text_key_version),
  check (revoked_at is null or revoked_at >= accepted_at),
  check ((revoked_at is null) = (revoked_reason_code is null)),
  check (kind not in ('recurring_bank', 'recurring_card') or schedule_id is not null)
);
comment on table authorizations is
  'What each giver agreed to: the exact wording shown, sealed, with its hash and version. '
  'Append-only; payment_method_id may be set once from NULL, and revoked_at once.';

create function authorizations_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    method_kind text;
  begin
    if tg_op = 'DELETE' then
      raise exception 'authorizations are append-only' using errcode = 'P0001';
    end if;
    if tg_op = 'UPDATE' and not (
         (to_jsonb(new) - 'revoked_at' - 'revoked_reason_code' - 'payment_method_id')
           = (to_jsonb(old) - 'revoked_at' - 'revoked_reason_code' - 'payment_method_id')
         and (new.payment_method_id is not distinct from old.payment_method_id
              or old.payment_method_id is null)
         and ((new.revoked_at is not distinct from old.revoked_at
               and new.revoked_reason_code is not distinct from old.revoked_reason_code)
              or old.revoked_at is null)) then
      raise exception 'authorizations are append-only; only naming the payment method once'
                      ' and revoking once are allowed'
        using errcode = 'P0001';
    end if;
    if new.payment_method_id is not null then
      select m.kind into method_kind from public.payment_methods m
        where m.tenant_id = new.tenant_id and m.id = new.payment_method_id;
      if method_kind is distinct from
           (case when new.kind = 'recurring_card' then 'card' else 'bank' end) then
        raise exception 'an authorization of kind % cannot name a % payment method',
          new.kind, method_kind
          using errcode = 'P0001';
      end if;
    end if;
    return new;
  end
  $$;
create trigger authorizations_guard
  before insert or update or delete on authorizations
  for each row execute function authorizations_guard();
create trigger authorizations_no_truncate
  before truncate on authorizations
  for each statement execute function refuse_change();

create table schedules (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  giver_id uuid not null,
  fund_id uuid not null,
  -- NULL only while pending_setup (or cancelled before set-up finished): decision D28.
  payment_method_id uuid,
  authorization_id uuid,
  amount_cents bigint not null check (amount_cents > 0),
  -- Cover the fee: fixed when the giver sets the schedule up (it is in the authorization
  -- they accept) and changed only when they change the schedule (review M11).
  cover_fee boolean not null default false,
  fee_cover_cents bigint not null default 0 check (fee_cover_cents >= 0),
  fee_rate_pct_bp integer check (fee_rate_pct_bp between 0 and 9999),
  fee_rate_fixed_cents bigint check (fee_rate_fixed_cents >= 0),
  fee_rate_cap_cents bigint check (fee_rate_cap_cents >= 0),
  method_kind text check (method_kind in ('card', 'bank')),
  cadence text not null check (cadence in ('weekly', 'biweekly', 'semimonthly', 'monthly')),
  anchor_weekday smallint check (anchor_weekday between 1 and 7),
  anchor_day_1 smallint check (anchor_day_1 between 1 and 31),
  anchor_day_2 smallint check (anchor_day_2 between 1 and 31),
  start_date date not null,
  next_due_date date,
  status text not null default 'pending_setup'
    check (status in ('pending_setup', 'active', 'paused', 'cancelled', 'blocked')),
  created_at timestamptz not null,
  updated_at timestamptz not null,
  cancelled_at timestamptz,
  unique (tenant_id, id),
  unique (tenant_id, giver_id, id),
  foreign key (tenant_id, giver_id) references givers (tenant_id, id),
  foreign key (tenant_id, fund_id) references funds (tenant_id, id),
  foreign key (tenant_id, giver_id, payment_method_id)
    references payment_methods (tenant_id, giver_id, id),
  foreign key (tenant_id, giver_id, authorization_id)
    references authorizations (tenant_id, giver_id, id),
  check (cover_fee or fee_cover_cents = 0),
  check (fee_cover_cents <= amount_cents),
  check ((fee_rate_pct_bp is null) = (fee_rate_fixed_cents is null)),
  check (fee_rate_cap_cents is null or fee_rate_pct_bp is not null),
  check (not cover_fee or (fee_rate_pct_bp is not null and method_kind is not null)),
  check (
    (cadence in ('weekly', 'biweekly')
      and anchor_weekday is not null and anchor_day_1 is null and anchor_day_2 is null
      and anchor_weekday = extract(isodow from start_date))
    or (cadence = 'monthly'
      and anchor_weekday is null and anchor_day_1 is not null and anchor_day_2 is null)
    or (cadence = 'semimonthly'
      and anchor_weekday is null and anchor_day_1 is not null and anchor_day_2 is not null
      and anchor_day_1 < anchor_day_2)
  ),
  check (next_due_date is null or next_due_date >= start_date),
  check ((status = 'cancelled') = (cancelled_at is not null)),
  check (status not in ('active', 'paused', 'blocked')
         or (payment_method_id is not null and authorization_id is not null))
);
comment on table schedules is
  'Recurring gifts. Made pending_setup before the hosted page; active once the method and '
  'authorization exist (decision D28).';

alter table authorizations
  add foreign key (tenant_id, giver_id, schedule_id)
  references schedules (tenant_id, giver_id, id);

-- contracts.ledger.SCHEDULE_TRANSITIONS (a test compares the two).
create function schedule_transition_allowed(from_status text, to_status text)
  returns boolean
  language sql immutable parallel safe
  as $$
    select (from_status, to_status) in (
      ('pending_setup', 'active'), ('pending_setup', 'cancelled'),
      ('active', 'paused'), ('active', 'blocked'), ('active', 'cancelled'),
      ('paused', 'active'), ('paused', 'blocked'), ('paused', 'cancelled'),
      ('blocked', 'active'), ('blocked', 'cancelled')
    )
  $$;

create function schedules_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if tg_op = 'DELETE' then
      raise exception 'schedules are never deleted; cancel them' using errcode = 'P0001';
    end if;
    if tg_op = 'INSERT' and new.status <> 'pending_setup' then
      raise exception 'a schedule starts as pending_setup' using errcode = 'P0001';
    end if;
    if tg_op = 'UPDATE' then
      if new.tenant_id is distinct from old.tenant_id
         or new.giver_id is distinct from old.giver_id
         or new.created_at is distinct from old.created_at then
        raise exception 'a schedule''s church and giver never change' using errcode = 'P0001';
      end if;
      if new.status is distinct from old.status
         and not public.schedule_transition_allowed(old.status, new.status) then
        raise exception 'schedule status cannot move from % to %', old.status, new.status
          using errcode = 'P0001';
      end if;
      if old.status = 'cancelled' then
        raise exception 'a cancelled schedule never changes' using errcode = 'P0001';
      end if;
    end if;
    -- M9 in the database: an active schedule's method is usable and its authorization is
    -- this schedule's, for this method, and not revoked.
    if new.status = 'active' and not exists (
         select 1
         from public.authorizations a
         join public.payment_methods m
           on m.tenant_id = a.tenant_id and m.id = new.payment_method_id
         where a.tenant_id = new.tenant_id and a.id = new.authorization_id
           and a.schedule_id = new.id
           and a.payment_method_id = new.payment_method_id
           and a.revoked_at is null
           and a.kind in ('recurring_card', 'recurring_bank')
           and m.status = 'active') then
      raise exception 'an active schedule needs an active payment method and this'
                      ' schedule''s unrevoked authorization for it'
        using errcode = 'P0001';
    end if;
    return new;
  end
  $$;
create trigger schedules_guard
  before insert or update or delete on schedules
  for each row execute function schedules_guard();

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
  -- The processor account the gift is taken on (review M14). Never changes.
  provider_account_id uuid not null,
  amount_cents bigint not null check (amount_cents > 0),
  fee_cover_cents bigint not null default 0 check (fee_cover_cents >= 0),
  total_cents bigint generated always as (amount_cents + fee_cover_cents) stored,
  -- The rate the covered fee was worked out with, for the church's books (review H7).
  fee_rate_pct_bp integer check (fee_rate_pct_bp between 0 and 9999),
  fee_rate_fixed_cents bigint check (fee_rate_fixed_cents >= 0),
  fee_rate_cap_cents bigint check (fee_rate_cap_cents >= 0),
  payment_method_id uuid,
  method_kind text check (method_kind in ('card', 'bank')),
  -- What the processor reported about the card used (review H5); NULL for bank gifts.
  funding text check (funding in ('debit', 'credit', 'unknown')),
  card_brand text
    check (card_brand in ('visa', 'mastercard', 'amex', 'discover', 'diners', 'jcb',
                          'unionpay', 'other')),
  checkout_ref text check (length(checkout_ref) between 1 and 200),
  payment_ref text check (length(payment_ref) between 1 and 200),
  status text not null default 'created'
    check (status in
      ('created', 'pending', 'processing', 'succeeded', 'failed', 'unknown', 'cancelled')),
  -- A failed gift that will be tried again on this date (church time zone); NULL when no
  -- more tries will be made (review M4).
  next_attempt_on date,
  effective_date date,
  succeeded_at timestamptz,
  created_at timestamptz not null,
  updated_at timestamptz not null,
  unique (tenant_id, id),
  -- Decision D18, M3: a schedule cannot have two gifts for the same date.
  constraint gifts_one_per_schedule_and_date unique (tenant_id, schedule_id, due_date),
  unique (tenant_id, checkout_ref),
  unique (tenant_id, payment_ref),
  foreign key (tenant_id, giver_id) references givers (tenant_id, id),
  foreign key (tenant_id, fund_id) references funds (tenant_id, id),
  foreign key (tenant_id, giver_id, schedule_id) references schedules (tenant_id, giver_id, id),
  foreign key (tenant_id, giver_id, payment_method_id)
    references payment_methods (tenant_id, giver_id, id),
  foreign key (tenant_id, provider_account_id) references provider_accounts (tenant_id, id),
  check ((schedule_id is null) = (due_date is null)),
  -- succeeded_at records that the gift has succeeded; succeeded is final, so it never clears.
  check ((status = 'succeeded') = (succeeded_at is not null)),
  check (status <> 'succeeded'
         or (effective_date is not null and method_kind is not null and payment_ref is not null)),
  check (fee_cover_cents <= amount_cents),
  check ((fee_rate_pct_bp is null) = (fee_rate_fixed_cents is null)),
  check (fee_rate_cap_cents is null or fee_rate_pct_bp is not null),
  -- A covered fee is worked out for one method, chosen before the hosted page (H7).
  check (fee_cover_cents = 0 or (fee_rate_pct_bp is not null and method_kind is not null)),
  check (method_kind = 'card' or (funding is null and card_brand is null)),
  check (next_attempt_on is null or status = 'failed')
);
comment on column gifts.effective_date is
  'The date used on statements, in the church''s time zone, from '
  'contracts.ledger.effective_date_for (set by the ledger when the gift succeeds).';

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
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    sched record;
    method_kind text;
  begin
    if tg_op = 'DELETE' then
      raise exception 'gifts are never deleted' using errcode = 'P0001';
    end if;
    if tg_op = 'INSERT' then
      if new.status <> 'created' then
        raise exception 'a gift is created as created, with its first event'
          using errcode = 'P0001';
      end if;
      if new.schedule_id is not null then
        select s.fund_id, s.status, s.start_date into sched from public.schedules s
          where s.tenant_id = new.tenant_id and s.giver_id = new.giver_id
            and s.id = new.schedule_id;
        if not found then
          return new;  -- the foreign key reports it, saying nothing about other rows
        end if;
        if sched.fund_id is distinct from new.fund_id then
          raise exception 'a scheduled gift goes to its schedule''s fund' using errcode = 'P0001';
        end if;
        -- Only an active schedule gets gifts, except the first gift of one being set up,
        -- which is due on its start date (decision D28).
        if not (sched.status = 'active'
                or (sched.status = 'pending_setup' and new.due_date = sched.start_date)) then
          raise exception 'a % schedule takes no gift for %', sched.status, new.due_date
            using errcode = 'P0001';
        end if;
      end if;
    else
      if new.tenant_id is distinct from old.tenant_id
         or new.schedule_id is distinct from old.schedule_id
         or new.due_date is distinct from old.due_date
         or new.provider_account_id is distinct from old.provider_account_id
         or new.created_at is distinct from old.created_at then
        raise exception 'a gift''s church, schedule, due date and processor account never'
                        ' change'
          using errcode = 'P0001';
      end if;
      -- Decision D29: once anything has been asked of the processor, the money, the fund
      -- and the giver of a gift are fixed.
      if old.status <> 'created' and (
           new.amount_cents is distinct from old.amount_cents
           or new.fee_cover_cents is distinct from old.fee_cover_cents
           or new.fee_rate_pct_bp is distinct from old.fee_rate_pct_bp
           or new.fee_rate_fixed_cents is distinct from old.fee_rate_fixed_cents
           or new.fee_rate_cap_cents is distinct from old.fee_rate_cap_cents
           or new.fund_id is distinct from old.fund_id
           or new.giver_id is distinct from old.giver_id) then
        raise exception 'gift % has left created; its amounts, fund and giver cannot change',
          old.id
          using errcode = 'P0001';
      end if;
      -- Decision D32: while a charge may still be in flight, the resolver rebuilds the
      -- identical request from this row, so the method it names cannot change.
      if old.status in ('processing', 'unknown')
         and new.payment_method_id is distinct from old.payment_method_id then
        raise exception 'gift % has a charge in flight; its payment method cannot change',
          old.id
          using errcode = 'P0001';
      end if;
      -- M2, M3, M13: once succeeded, nothing about how it was paid changes.
      if old.succeeded_at is not null and (
           new.succeeded_at is distinct from old.succeeded_at
           or new.effective_date is distinct from old.effective_date
           or new.payment_ref is distinct from old.payment_ref
           or new.checkout_ref is distinct from old.checkout_ref
           or new.payment_method_id is distinct from old.payment_method_id
           or new.method_kind is distinct from old.method_kind
           or new.funding is distinct from old.funding
           or new.card_brand is distinct from old.card_brand) then
        raise exception 'gift % has succeeded; how it was paid cannot change', old.id
          using errcode = 'P0001';
      end if;
      if new.status is distinct from old.status
         and not public.gift_transition_allowed(old.status, new.status) then
        raise exception 'gift status cannot move from % to %', old.status, new.status
          using errcode = 'P0001';
      end if;
    end if;
    if new.payment_method_id is not null and new.method_kind is not null then
      select m.kind into method_kind from public.payment_methods m
        where m.tenant_id = new.tenant_id and m.id = new.payment_method_id;
      if method_kind is distinct from new.method_kind then
        raise exception 'a gift paid by % cannot use a % payment method', new.method_kind,
          method_kind
          using errcode = 'P0001';
      end if;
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
  kind text not null check (kind in ('checkout', 'saved_charge')),
  provider_account_id uuid not null,
  -- What was asked for: always the gift's total (a trigger checks). Review B6.
  amount_cents bigint not null check (amount_cents > 0),
  idempotency_key text not null,
  checkout_ref text check (length(checkout_ref) between 1 and 200),
  payment_ref text check (length(payment_ref) between 1 and 200),
  status text not null default 'started'
    check (status in ('started', 'succeeded', 'processing', 'requires_action', 'failed',
                      'unknown', 'not_sent', 'expired')),
  failure_code text
    check (failure_code in ('insufficient_funds', 'generic_decline', 'do_not_honor',
                            'try_again_later', 'processing_error', 'expired_card',
                            'incorrect_details', 'lost_or_stolen', 'fraud_suspected',
                            'authentication_required', 'card_not_supported', 'account_closed',
                            'no_account', 'invalid_account', 'debit_not_authorized',
                            'authorization_revoked', 'payment_stopped', 'account_frozen',
                            'other')),
  processor_code text check (processor_code ~ '^[A-Za-z0-9_./:-]{1,100}$'),
  started_at timestamptz not null,
  finished_at timestamptz,
  -- The resolver's bookkeeping for an unknown attempt (review M4).
  next_check_at timestamptz,
  check_count integer not null default 0 check (check_count >= 0),
  needs_person boolean not null default false,
  unique (tenant_id, id),
  unique (tenant_id, gift_id, id),
  unique (tenant_id, gift_id, attempt_no),
  unique (tenant_id, idempotency_key),
  foreign key (tenant_id, gift_id) references gifts (tenant_id, id),
  foreign key (tenant_id, provider_account_id) references provider_accounts (tenant_id, id),
  -- Decision D18: the request label is derived from the attempt row only
  -- (contracts.ledger.idempotency_key_for).
  check (idempotency_key = 'gift-' || gift_id::text || '-attempt-' || attempt_no::text),
  check (finished_at is null or finished_at >= started_at),
  check ((status in ('started', 'unknown', 'processing')) = (finished_at is null)),
  check ((status in ('failed', 'requires_action')) = (failure_code is not null)),
  check (kind = 'checkout' or (status <> 'expired' and checkout_ref is null)),
  check (next_check_at is null or status = 'unknown'),
  check (not needs_person or status = 'unknown')
);
comment on table gift_attempts is
  'One row per try at charging a gift, written before the processor is asked. At most one '
  'open (started, unknown, processing) per gift (decision D29).';
-- Decision D29, review B6: a second attempt while one is still open could charge twice.
create unique index gift_attempts_one_open on gift_attempts (tenant_id, gift_id)
  where status in ('started', 'unknown', 'processing');

-- contracts.ledger.ATTEMPT_TRANSITIONS (a test compares the two).
create function attempt_transition_allowed(from_status text, to_status text)
  returns boolean
  language sql immutable parallel safe
  as $$
    select (from_status, to_status) in (
      ('started', 'succeeded'), ('started', 'processing'), ('started', 'requires_action'),
      ('started', 'failed'), ('started', 'unknown'), ('started', 'not_sent'),
      ('started', 'expired'),
      ('unknown', 'succeeded'), ('unknown', 'processing'), ('unknown', 'requires_action'),
      ('unknown', 'failed'), ('unknown', 'not_sent'),
      ('processing', 'succeeded'), ('processing', 'failed')
    )
  $$;

create function gift_attempts_guard() returns trigger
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
       and to_jsonb(new) is distinct from to_jsonb(old) then
      raise exception 'a finished attempt never changes' using errcode = 'P0001';
    end if;
    return new;
  end
  $$;
create trigger gift_attempts_guard
  before insert or update or delete on gift_attempts
  for each row execute function gift_attempts_guard();
create trigger gift_attempts_no_truncate
  before truncate on gift_attempts
  for each statement execute function refuse_change();

create table gift_events (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  gift_id uuid not null,
  -- 1, 2, 3 ... per gift, set by the database (review M2).
  seq integer not null check (seq > 0),
  from_status text
    check (from_status in
      ('created', 'pending', 'processing', 'succeeded', 'failed', 'unknown', 'cancelled')),
  to_status text not null
    check (to_status in
      ('created', 'pending', 'processing', 'succeeded', 'failed', 'unknown', 'cancelled')),
  occurred_at timestamptz not null,
  -- contracts.reasons.GiftEventReason: a code, never free text (decision D27).
  reason_code text not null
    check (reason_code in ('gift_created', 'checkout_opened', 'checkout_expired',
                           'processor_accepted', 'payment_succeeded', 'payment_failed',
                           'outcome_unknown', 'resolver_found_payment', 'resolver_not_sent',
                           'giver_cancelled', 'schedule_cancelled', 'payment_method_blocked',
                           'not_wanted_at_charge_time', 'switched_off', 'over_daily_ceiling',
                           'person_decided')),
  attempt_id uuid,
  provider_event_id text check (length(provider_event_id) between 1 and 200),
  unique (tenant_id, id),
  unique (tenant_id, gift_id, seq),
  foreign key (tenant_id, gift_id) references gifts (tenant_id, id),
  -- The attempt named is one of this gift's attempts (review M3).
  foreign key (tenant_id, gift_id, attempt_id) references gift_attempts (tenant_id, gift_id, id),
  check (from_status is distinct from to_status),
  check ((seq = 1) = (from_status is null)),
  check (seq > 1 or to_status = 'created')
);
comment on table gift_events is
  'Every gift status change: from, to, when, why (a code). Append-only. The latest event''s '
  'to_status always equals the gift''s status when a transaction commits.';

-- Each event follows the one before it, by an allowed move (review M2).
create function gift_events_chain() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    last_seq integer;
    last_status text;
  begin
    perform 1 from public.gifts g
      where g.tenant_id = new.tenant_id and g.id = new.gift_id
      for update;
    select e.seq, e.to_status into last_seq, last_status from public.gift_events e
      where e.tenant_id = new.tenant_id and e.gift_id = new.gift_id
      order by e.seq desc
      limit 1;
    if last_seq is null then
      if new.from_status is not null or new.to_status <> 'created' then
        raise exception 'a gift''s first event is its creation' using errcode = 'P0001';
      end if;
    elsif new.from_status is distinct from last_status then
      raise exception 'event from % does not follow the gift''s last event (%)',
        new.from_status, last_status
        using errcode = 'P0001';
    elsif not public.gift_transition_allowed(new.from_status, new.to_status) then
      raise exception 'gift status cannot move from % to %', new.from_status, new.to_status
        using errcode = 'P0001';
    end if;
    if new.seq is not null and new.seq <> coalesce(last_seq, 0) + 1 then
      raise exception 'gift event seq must be %', coalesce(last_seq, 0) + 1
        using errcode = 'P0001';
    end if;
    new.seq := coalesce(last_seq, 0) + 1;
    return new;
  end
  $$;
create trigger gift_events_chain
  before insert on gift_events
  for each row execute function gift_events_chain();
create trigger gift_events_append_only
  before update or delete on gift_events
  for each row execute function refuse_change();
create trigger gift_events_no_truncate
  before truncate on gift_events
  for each statement execute function refuse_change();

-- At commit: a gift's status is its latest event's to_status (review M2). So a gift cannot
-- be created, or change status, without the event that records it.
create function gift_matches_its_events() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    gift_tenant uuid := new.tenant_id;
    -- gifts rows have no gift_id (the gift is new.id); gift_events rows do.
    gift uuid := coalesce((to_jsonb(new) ->> 'gift_id')::uuid, new.id);
    gift_status text;
    event_status text;
  begin
    select g.status into gift_status from public.gifts g
      where g.tenant_id = gift_tenant and g.id = gift;
    select e.to_status into event_status from public.gift_events e
      where e.tenant_id = gift_tenant and e.gift_id = gift
      order by e.seq desc
      limit 1;
    if gift_status is distinct from event_status then
      raise exception 'gift % is % but its last event says %', gift, gift_status,
        coalesce(event_status, 'nothing')
        using errcode = 'P0001';
    end if;
    return null;
  end
  $$;
create constraint trigger gifts_match_events
  after insert or update on gifts
  deferrable initially deferred
  for each row execute function gift_matches_its_events();
create constraint trigger gift_events_match_gift
  after insert on gift_events
  deferrable initially deferred
  for each row execute function gift_matches_its_events();

create table adjustments (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  gift_id uuid not null,
  kind text not null
    check (kind in ('refund', 'refund_reversal', 'dispute', 'dispute_reversal', 'return')),
  amount_cents bigint not null,
  -- refund, refund_reversal: the refund id; dispute, dispute_reversal: the dispute id;
  -- return: the payment id (contracts.ledger.AdjustmentKind).
  processor_ref text not null check (length(processor_ref) between 1 and 200),
  occurred_at timestamptz not null,
  recorded_at timestamptz not null,
  effective_date date not null,
  unique (tenant_id, id),
  -- Review H3: a dispute and its reversal share the dispute id; each is recorded once.
  unique (tenant_id, kind, processor_ref),
  foreign key (tenant_id, gift_id) references gifts (tenant_id, id),
  -- contracts.ledger.ADJUSTMENT_SIGN
  check ((kind in ('dispute_reversal', 'refund_reversal') and amount_cents > 0)
         or (kind not in ('dispute_reversal', 'refund_reversal') and amount_cents < 0))
);
comment on table adjustments is
  'Refunds, refund reversals, disputes, dispute reversals and returns learned from the '
  'processor (D20). Signed cents. Append-only; never edits the gift.';

-- Review L11: only a succeeded gift can be corrected, and never by more than its total.
create function adjustments_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    gift record;
  begin
    select g.status, g.total_cents into gift from public.gifts g
      where g.tenant_id = new.tenant_id and g.id = new.gift_id;
    if gift.status is distinct from 'succeeded' then
      raise exception 'only a succeeded gift can have an adjustment' using errcode = 'P0001';
    end if;
    if abs(new.amount_cents) > gift.total_cents then
      raise exception 'an adjustment cannot be larger than the gift' using errcode = 'P0001';
    end if;
    return new;
  end
  $$;
create trigger adjustments_guard
  before insert on adjustments
  for each row execute function adjustments_guard();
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
  type text not null check (type ~ '^[a-z0-9_.]{1,200}$'),
  object_kind text not null
    check (object_kind in ('checkout', 'payment', 'payment_method', 'refund', 'dispute',
                           'payout', 'other')),
  object_ref text not null check (length(object_ref) between 1 and 200),
  livemode boolean not null,
  -- When the processor says the event happened (ProviderEvent.created_at).
  created_at timestamptz not null,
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
  provider_account_id uuid not null,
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
  foreign key (tenant_id, provider_account_id) references provider_accounts (tenant_id, id),
  check (reconcile_status <> 'matched' or mismatch_cents = 0),
  check ((reconcile_status = 'pending') = (reconciled_at is null))
);
comment on table payouts is
  'Payouts to the church''s bank. A payout''s reference, amount, date and account never '
  'change; nothing about a payout, or its lines, changes once its month is signed off (H4).';

-- One lock per church shared by payouts, payout lines and month sign-off, so a payout
-- written in another open transaction cannot slip past a sign-off (review H4).
create function lock_church_payouts(church uuid) returns void
  language sql
  as $$ select pg_advisory_xact_lock(hashtextextended('giving.payouts:' || church::text, 0)) $$;

-- Volatile on purpose: called after taking the lock, it must see sign-offs committed while
-- it waited.
create function month_is_signed(church uuid, day date) returns boolean
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    return exists (select 1 from public.month_signoffs m
                   where m.tenant_id = church and m.month = date_trunc('month', day)::date);
  end
  $$;

create function payouts_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if tg_op = 'DELETE' then
      raise exception 'payouts are never deleted' using errcode = 'P0001';
    end if;
    perform public.lock_church_payouts(new.tenant_id);
    if tg_op = 'UPDATE' then
      if new.tenant_id is distinct from old.tenant_id
         or new.provider_account_id is distinct from old.provider_account_id
         or new.processor_payout_ref is distinct from old.processor_payout_ref
         or new.amount_cents is distinct from old.amount_cents
         or new.arrival_date is distinct from old.arrival_date
         or new.created_at is distinct from old.created_at then
        raise exception 'a payout''s reference, account, amount and date never change'
          using errcode = 'P0001';
      end if;
      if public.month_is_signed(old.tenant_id, old.arrival_date) then
        raise exception 'the month of this payout is signed off; it cannot change'
          using errcode = 'P0001';
      end if;
    elsif public.month_is_signed(new.tenant_id, new.arrival_date) then
      raise exception 'month % is signed off; a payout cannot be added to it',
        to_char(new.arrival_date, 'YYYY-MM')
        using errcode = 'P0001';
    end if;
    return new;
  end
  $$;
create trigger payouts_guard
  before insert or update or delete on payouts
  for each row execute function payouts_guard();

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

create function payout_lines_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    arrival date;
  begin
    perform public.lock_church_payouts(new.tenant_id);
    select p.arrival_date into arrival from public.payouts p
      where p.tenant_id = new.tenant_id and p.id = new.payout_id;
    if arrival is not null and public.month_is_signed(new.tenant_id, arrival) then
      raise exception 'the month of this payout is signed off; its lines cannot change'
        using errcode = 'P0001';
    end if;
    return new;
  end
  $$;
create trigger payout_lines_guard
  before insert or update on payout_lines
  for each row execute function payout_lines_guard();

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
    perform public.lock_church_payouts(new.tenant_id);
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
  -- The last accepted TOTP time step (RFC 6238 section 5.2): a code is accepted only for a
  -- later step, so the same code cannot be used twice (review H1). Only ever goes up.
  totp_last_step bigint check (totp_last_step > 0),
  status text not null default 'invited' check (status in ('invited', 'active', 'disabled')),
  created_at timestamptz not null,
  updated_at timestamptz not null,
  unique (tenant_id, id),
  unique (tenant_id, email_bidx),
  check (status <> 'active' or totp_secret_sealed is not null)
);
comment on table users is
  'Church people who are not acting as givers. Sealed identity and TOTP secret (D16).';

create function users_guard() returns trigger
  language plpgsql
  as $$
  begin
    if old.totp_last_step is not null
       and (new.totp_last_step is null or new.totp_last_step < old.totp_last_step) then
      raise exception 'the last accepted authenticator step only goes up' using errcode = 'P0001';
    end if;
    if new.tenant_id is distinct from old.tenant_id then
      raise exception 'a user''s church never changes' using errcode = 'P0001';
    end if;
    return new;
  end
  $$;
create trigger users_guard
  before update on users
  for each row execute function users_guard();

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
  foreign key (tenant_id, granted_by) references users (tenant_id, id),
  -- Decision D34: nobody makes themselves a steward; another officer must grant it.
  constraint user_roles_no_self_granted_steward
    check (role <> 'steward' or (granted_by is not null and granted_by <> user_id))
);

-- A payment the processor reports that cannot be any gift's (review H8): for example the
-- second payment of a giver who paid twice in two browser tabs. The officers are alerted to
-- refund it in the processor's dashboard (D20) and record what they decided.
create table unmatched_payments (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants (id),
  provider_account_id uuid not null,
  payment_ref text not null check (length(payment_ref) between 1 and 200),
  amount_cents bigint not null check (amount_cents > 0),
  -- The gift its metadata names, if it names one of ours.
  claimed_gift_id uuid,
  reason_code text not null
    check (reason_code in ('duplicate_payment', 'unknown_reference', 'amount_differs')),
  seen_at timestamptz not null,
  status text not null default 'open' check (status in ('open', 'resolved')),
  resolution_code text
    check (resolution_code in ('refunded_by_church', 'kept_as_new_gift', 'not_a_gift')),
  resolved_at timestamptz,
  resolved_by uuid,
  unique (tenant_id, id),
  unique (tenant_id, payment_ref),
  foreign key (tenant_id, provider_account_id) references provider_accounts (tenant_id, id),
  foreign key (tenant_id, claimed_gift_id) references gifts (tenant_id, id),
  foreign key (tenant_id, resolved_by) references users (tenant_id, id),
  check ((status = 'resolved') = (resolved_at is not null)),
  check ((status = 'resolved') = (resolution_code is not null)),
  check ((status = 'resolved') = (resolved_by is not null)),
  check (resolved_at is null or resolved_at >= seen_at)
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
  -- Our id of the actor, or an operator/system label: never a name (decision D27).
  actor_id text not null
    check (actor_id ~ '^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
                      '|[a-z][a-z0-9_.-]{0,63})$'),
  action text not null check (action ~ '^[a-z][a-z0-9_.]{0,63}$'),
  subject_kind text not null check (subject_kind ~ '^[a-z][a-z0-9_.]{0,63}$'),
  -- Our id or the processor's id of the subject: no spaces, no @.
  subject_id text not null check (subject_id ~ '^[A-Za-z0-9_.:-]{1,200}$'),
  -- Why (contracts.reasons.AccessReason), and the person's own words sealed under the
  -- church's key (purpose audit.reason_note) when they gave any. Never plain text.
  reason_code text
    check (reason_code in ('giver_asked', 'fix_failed_gift', 'resend_statement',
                           'correct_record', 'board_review', 'legal_request',
                           'operator_emergency', 'other')),
  reason_sealed bytea,
  -- Canonical JSON of ids, codes, cents and booleans: no spaces and no @ anywhere, so no
  -- name or email can be put here (contracts.audit.canonical_json refuses them too).
  data text not null
    check (jsonb_typeof(data::jsonb) = 'object' and data !~ '[[:space:]@]'),
  prev_hash bytea not null check (length(prev_hash) = 32),
  hash bytea not null check (length(hash) = 32),
  primary key (tenant_id, seq),
  check (reason_sealed is null or reason_code is not null),
  check (reason_code is distinct from 'other' or reason_sealed is not null)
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
      || audit_field(new.reason_code)
      || audit_field(encode(new.reason_sealed, 'hex'))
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
  template_version text not null check (template_version ~ '^[a-z0-9][a-z0-9._-]{0,99}$'),
  recipient_sealed bytea not null,
  params_sealed bytea not null,
  -- contracts.email.dedupe_key_for: '<kind>:<id or code>[:...]', never an address.
  dedupe_key text not null
    check (dedupe_key ~ '^[a-z][a-z0-9_]{0,63}(:[A-Za-z0-9_.-]{1,64}){1,4}$'),
  status text not null default 'queued'
    check (status in ('queued', 'sent', 'failed', 'cancelled')),
  tries integer not null default 0 check (tries >= 0),
  last_error_code text check (last_error_code ~ '^[a-z][a-z0-9_.]{0,99}$'),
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
  -- How and when it went out (PLAN 4.5 "when and to which address"; review H2): by email,
  -- with the outbox row that carried it (whose sealed recipient is the address), or printed.
  sent_at timestamptz,
  delivery text check (delivery in ('email', 'print')),
  outbox_email_id uuid,
  unique (tenant_id, id),
  unique (tenant_id, giver_id, year, version),
  foreign key (tenant_id, giver_id) references givers (tenant_id, id),
  foreign key (tenant_id, outbox_email_id) references outbox_emails (tenant_id, id),
  check (sent_at is null or sent_at >= created_at),
  check ((sent_at is null) = (delivery is null)),
  check ((delivery = 'email') = (outbox_email_id is not null))
);
comment on table statements is
  'Year-end statements: a sealed copy of exactly what was sent. A correction is a new '
  'version. Rows never change except sent_at, delivery and outbox_email_id, set once.';

create function statements_guard() returns trigger
  language plpgsql
  as $$
  begin
    if tg_op = 'UPDATE'
       and old.sent_at is null
       and new.sent_at is not null
       and (to_jsonb(new) - 'sent_at' - 'delivery' - 'outbox_email_id')
           = (to_jsonb(old) - 'sent_at' - 'delivery' - 'outbox_email_id') then
      return new;
    end if;
    raise exception 'statements are kept as sent; only recording the sending once is allowed'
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

-- Rate limits that span churches (review M7): for example one network address trying cards
-- at many churches. The key is HMAC-SHA256 under a service-wide key from the KeyVault
-- (contracts.ratelimit), never the raw address. Service scope only; rows are short-lived.
create table rate_buckets_global (
  bucket_key bytea not null check (length(bucket_key) = 32),
  window_start timestamptz not null,
  hits integer not null default 0 check (hits >= 0),
  primary key (bucket_key, window_start)
);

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
  error_code text check (error_code ~ '^[a-z][a-z0-9_.]{0,99}$'),
  unique (tenant_id, id),
  check (finished_at is null or finished_at >= started_at),
  check ((outcome = 'running') = (finished_at is null))
);
-- Review M6: one running scheduler per church, whatever the advisory lock says.
create unique index scheduler_runs_one_running on scheduler_runs (tenant_id)
  where outcome = 'running';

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
create index authorizations_payment_method
  on authorizations (tenant_id, giver_id, payment_method_id);
create index authorizations_schedule on authorizations (tenant_id, giver_id, schedule_id);
create index schedules_fund on schedules (tenant_id, fund_id);
create index schedules_payment_method on schedules (tenant_id, giver_id, payment_method_id);
create index schedules_authorization on schedules (tenant_id, giver_id, authorization_id);
create index schedules_due on schedules (tenant_id, status, next_due_date);
create index gifts_fund on gifts (tenant_id, fund_id);
create index gifts_schedule on gifts (tenant_id, giver_id, schedule_id);
create index gifts_payment_method on gifts (tenant_id, giver_id, payment_method_id);
create index gifts_provider_account on gifts (tenant_id, provider_account_id);
create index gifts_status on gifts (tenant_id, status, next_attempt_on);
create index gifts_effective_date on gifts (tenant_id, effective_date);
create index gift_attempts_status on gift_attempts (tenant_id, status, next_check_at);
create index gift_attempts_provider_account on gift_attempts (tenant_id, provider_account_id);
create index gift_events_attempt on gift_events (tenant_id, gift_id, attempt_id);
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
create index unmatched_payments_account on unmatched_payments (tenant_id, provider_account_id);
create index unmatched_payments_gift on unmatched_payments (tenant_id, claimed_gift_id);
create index unmatched_payments_resolved_by on unmatched_payments (tenant_id, resolved_by);
create index unmatched_payments_open on unmatched_payments (tenant_id, status);
create index outbox_emails_due on outbox_emails (tenant_id, status, send_after);
create index statements_giver on statements (tenant_id, giver_id, year);
create index statements_outbox_email on statements (tenant_id, outbox_email_id);
create index payouts_provider_account on payouts (tenant_id, provider_account_id);
create index scheduler_runs_date on scheduler_runs (tenant_id, run_date);

-- ---------------------------------------------------------------------------------------
-- Creating a church and changing its status (decision D31; review B8)
--
-- giving_app cannot insert into tenants or change tenants.status. These two functions run
-- as giving_owner (SECURITY DEFINER) with a fixed search_path; EXECUTE is granted only to
-- giving_app. giving_owner is still bound by FORCE ROW LEVEL SECURITY, so to write one
-- church's rows they set app.tenant_id to that church for the statement and put the
-- caller's value back afterwards.
-- ---------------------------------------------------------------------------------------

-- contracts.states.TENANT_TRANSITIONS (a test compares the two).
create function tenant_transition_allowed(from_status text, to_status text) returns boolean
  language sql immutable parallel safe
  as $$
    select (from_status, to_status) in (
      ('pending', 'active'), ('pending', 'closed'),
      ('active', 'pending'), ('active', 'suspended'), ('active', 'closed'),
      ('suspended', 'active'), ('suspended', 'closed')
    )
  $$;

-- One church and its settings and rate-check rows, atomically, as 'pending'. Service scope
-- only (the operator's command line). Returns the new church's id.
create function create_tenant(
  p_slug text, p_display_name text, p_time_zone text, p_profile jsonb, p_policy jsonb,
  p_features jsonb, p_fee_rates jsonb, p_limits jsonb, p_at timestamptz
) returns uuid
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    new_id uuid;
    saved text := coalesce(current_setting('app.tenant_id', true), '');
  begin
    if not public.app_is_service() then
      raise exception 'a church is created only in service scope' using errcode = '42501';
    end if;
    insert into public.tenants (slug, display_name, status, created_at, updated_at)
      values (p_slug, p_display_name, 'pending', p_at, p_at)
      returning id into new_id;
    perform set_config('app.tenant_id', new_id::text, true);
    insert into public.tenant_settings (tenant_id, time_zone, profile, policy, features,
                                        fee_rates, limits, updated_at)
      values (new_id, p_time_zone, p_profile, p_policy, p_features, p_fee_rates, p_limits,
              p_at);
    insert into public.rate_check (tenant_id, updated_at) values (new_id, p_at);
    perform set_config('app.tenant_id', saved, true);
    return new_id;
  end
  $$;

-- Change a church's status. In service scope: any church. In a tenant_tx: only that church.
-- 'active' needs an active processor account (its CHECK proves the key safe and able to
-- take payments) and a complete church profile (contracts.settings.ChurchProfile).
create function set_tenant_status(p_tenant uuid, p_status text, p_at timestamptz)
  returns void
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    current_status text;
    saved text := coalesce(current_setting('app.tenant_id', true), '');
    usable boolean;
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
    if p_status = 'active' then
      perform set_config('app.tenant_id', p_tenant::text, true);
      select exists (
               select 1 from public.provider_accounts a
               where a.tenant_id = p_tenant and a.status = 'active')
         and exists (
               select 1 from public.tenant_settings s
               where s.tenant_id = p_tenant
                 and coalesce(length(s.profile ->> 'legal_name') > 0
                              and jsonb_array_length(s.profile -> 'address_lines') > 0
                              and length(s.profile ->> 'phone') > 0
                              and length(s.profile ->> 'contact_email') > 0, false))
        into usable;
      perform set_config('app.tenant_id', saved, true);
      if not usable then
        raise exception 'a church becomes active only with a verified, safe processor account'
                        ' and a complete profile'
          using errcode = 'P0001';
      end if;
    end if;
    update public.tenants set status = p_status, updated_at = p_at where id = p_tenant;
  end
  $$;

-- An active church always keeps an active processor account: checked when the transaction
-- commits, so an account can be replaced (old one disabled, new one activated) in one go.
create function provider_accounts_keep_church_usable() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if exists (select 1 from public.tenants t
               where t.id = new.tenant_id and t.status = 'active')
       and not exists (select 1 from public.provider_accounts a
                       where a.tenant_id = new.tenant_id and a.status = 'active') then
      raise exception 'an active church needs an active processor account; set the church to'
                      ' pending first'
        using errcode = 'P0001';
    end if;
    return null;
  end
  $$;
create constraint trigger provider_accounts_keep_church_usable
  after update on provider_accounts
  deferrable initially deferred
  for each row execute function provider_accounts_keep_church_usable();

-- ---------------------------------------------------------------------------------------
-- Row-level security: enabled AND forced on every table (D9, S1, S2)
-- ---------------------------------------------------------------------------------------

-- tenants: service_tx reads every church, a tenant_tx only its own row (decision D31).
-- Only service_tx may rename a church. Inserting a church and changing its status happen
-- only inside create_tenant() and set_tenant_status(), which run as giving_owner.
alter table tenants enable row level security;
alter table tenants force row level security;
create policy read_own_or_service on tenants for select
  using (app_is_service() or id = app_tenant_id());
create policy service_renames on tenants for update
  using (app_is_service()) with check (app_is_service());
create policy definer_functions on tenants for all to giving_owner
  using (true) with check (true);

-- service_switches: readable everywhere (require_giving_enabled reads them inside the
-- church's own transaction), changed only in service_tx.
alter table service_switches enable row level security;
alter table service_switches force row level security;
create policy readable_everywhere on service_switches for select using (true);
create policy service_changes on service_switches for update
  using (app_is_service()) with check (app_is_service());

-- schema_migrations is created by the runner before this file runs. Enabled, not forced:
-- the owner (the runner) reads and writes it; giving_app sees it only in service_tx.
alter table rate_buckets_global enable row level security;
alter table rate_buckets_global force row level security;
create policy service_only on rate_buckets_global
  using (app_is_service()) with check (app_is_service());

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
    'outbox_emails', 'statements', 'rate_check', 'rate_buckets', 'scheduler_runs',
    'unmatched_payments'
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
-- Every function, including create_tenant() and set_tenant_status(), is callable by
-- giving_app and by nobody else. Trigger functions cannot be called directly.
grant execute on all functions in schema public to giving_app;

grant select on schema_migrations to giving_app;
grant select, update (display_name, updated_at) on tenants to giving_app;
grant select, update (is_off, reason_code, changed_at, changed_by) on service_switches
  to giving_app;

-- tenant_settings and rate_check rows are made only by create_tenant().
grant select, update (time_zone, profile, policy, features, fee_rates, limits, giving_enabled,
  recurring_paused, updated_at) on tenant_settings to giving_app;
grant select, insert, update (retired_at) on tenant_keys to giving_app;
grant select, insert, update on provider_accounts to giving_app;
grant select, insert, update on funds to giving_app;
grant select, insert, update on givers to giving_app;
grant select, insert, update on payment_methods to giving_app;
grant select, insert, update (payment_method_id, revoked_at, revoked_reason_code)
  on authorizations to giving_app;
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
-- params_sealed may be overwritten (with a sealed empty object) once a message is sent or
-- given up, so a sign-in link's token does not outlive its use (contracts.email).
grant select, insert, update (status, tries, last_error_code, send_after, sent_at, params_sealed)
  on outbox_emails to giving_app;
grant select, insert, update (sent_at, delivery, outbox_email_id) on statements to giving_app;
grant select, update (state, applied_on, approved_on, verified_on, expected_card_pct_bp,
  expected_card_fixed_cents, clean_match_count, last_mismatch_at, last_mismatch_payment_ref,
  updated_at) on rate_check to giving_app;
grant select, insert, update, delete on rate_buckets to giving_app;
grant select, insert, update, delete on rate_buckets_global to giving_app;
grant select, insert, update (status, resolution_code, resolved_at, resolved_by)
  on unmatched_payments to giving_app;
grant select, insert, update on scheduler_runs to giving_app;
