-- SPDX-License-Identifier: AGPL-3.0-or-later
--
-- Migration 0009: hardening fix A, "who can do what alone"
-- (giving/docs/build-notes/hardening/fix-A.md). 0001 to 0008 are frozen; this file adds
-- rules and tables. Same rules as before (docs/dev/database-changes.md).
--
-- Not safe while the previous program is still running, by intent: the old program
-- activates processor accounts, writes the privacy policy and grants officers directly, and
-- each of those is now refused unless it goes through the rules below. Stop the old program,
-- migrate, start the new one.

-- =======================================================================================
-- 0. Small helpers
-- =======================================================================================

-- Canonical audit data (contracts.audit.canonical_json) of code and id values only: keys in
-- the order given (callers give them sorted), every value a string of letters, digits and
-- - _ . : (checked), no spaces, so the audit_log CHECK holds.
create function audit_codes_json(p_keys text[], p_values text[]) returns text
  language plpgsql immutable
  set search_path = pg_catalog, pg_temp
  as $$
  declare
    out text := '{';
    i integer;
  begin
    if coalesce(array_length(p_keys, 1), 0) <> coalesce(array_length(p_values, 1), 0) then
      raise exception 'audit data needs one value per key' using errcode = 'P0001';
    end if;
    for i in 1 .. coalesce(array_length(p_keys, 1), 0) loop
      if p_values[i] !~ '^[A-Za-z0-9_.:-]{1,200}$' or p_keys[i] !~ '^[a-z_]{1,64}$' then
        raise exception 'audit data here is codes and ids only' using errcode = 'P0001';
      end if;
      if i > 1 then
        out := out || ',';
      end if;
      out := out || '"' || p_keys[i] || '":"' || p_values[i] || '"';
    end loop;
    return out || '}';
  end
  $$;

-- =======================================================================================
-- 1. The audit log: no entry far in the future, and one bad entry cannot lock the log
--    (fix A item 7; review R2 F6)
-- =======================================================================================

-- How far after the database's own clock an entry may be dated. The program passes its own
-- clock's time; a time beyond this is refused, so a clock that jumped forward cannot write
-- an entry that would make every later, correctly dated entry look backdated. A self-hoster
-- whose program clock runs ahead of the database's may raise it (as the owner, by replacing
-- this function); the test suite does, because its clocks are fake.
create function audit_future_allowance() returns interval
  language sql immutable parallel safe
  as $$ select interval '5 minutes' $$;

-- 0002's function with two changes: an entry dated beyond audit_future_allowance() after the
-- database's clock is refused; and the "no backdating" comparison leaves out any entry that
-- was itself dated beyond that allowance when it was recorded (one written before this
-- migration), so such an entry can never lock the log.
create or replace function append_audit(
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
    if p_occurred_at > clock_timestamp() + public.audit_future_allowance() then
      raise exception 'an audit entry cannot be dated in the future' using errcode = 'P0001';
    end if;
    perform pg_advisory_xact_lock(hashtextextended('giving.audit_log:' || church::text, 0));
    select max(a.occurred_at) into latest from public.audit_log a
      where a.tenant_id = church
        and a.occurred_at <= a.recorded_at + public.audit_future_allowance();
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
-- 2. A keyed MAC on every audit entry (fix A item 7; review R3 F7)
-- =======================================================================================

-- Each church gets a third data key family, 'audit': an HMAC key wrapped by the master key
-- like the others (vault.keys). The program MACs each entry's hash with it
-- (audit.writer, audit.macs); someone with the database but not the master keys cannot
-- make a MAC, so cannot rebuild a chain that verify-audit accepts.
alter table tenant_keys drop constraint tenant_keys_kind_check;
alter table tenant_keys add constraint tenant_keys_kind_check
  check (kind in ('seal', 'index', 'audit'));

create table audit_macs (
  tenant_id uuid not null references tenants (id),
  seq bigint not null check (seq > 0),
  key_version integer not null check (key_version > 0),
  mac bytea not null check (length(mac) = 32),
  -- No foreign key to audit_log: the log's own append-only triggers must stay the first to
  -- refuse a change to it (a key would answer a truncate first). verify-audit checks that
  -- every MAC names an entry.
  primary key (tenant_id, seq)
);
create index audit_macs_tenant_id on audit_macs (tenant_id);
comment on table audit_macs is
  'HMAC-SHA256 of each audit entry''s hash under the church''s audit key (migration 0009).';

create trigger audit_macs_append_only before update or delete on audit_macs
  for each row execute function refuse_change();
create trigger audit_macs_no_truncate before truncate on audit_macs
  for each statement execute function refuse_change();

alter table audit_macs enable row level security;
alter table audit_macs force row level security;
create policy tenant_isolation on audit_macs
  using (tenant_id = app_tenant_id()) with check (tenant_id = app_tenant_id());

revoke all on audit_macs from public;
grant select, insert on audit_macs to giving_app;

-- =======================================================================================
-- 3. Who may act as the second person (fix A item 2; review R3 F2)
-- =======================================================================================

-- Whether p_actor invited p_subject, or granted p_subject any role, at or after p_since, as
-- the church's record shows (append-only, so it cannot be tidied away).
create function made_by_within(p_subject uuid, p_actor uuid, p_since timestamptz)
  returns boolean
  language sql stable
  set search_path = pg_catalog, public, pg_temp
  as $$
    select p_actor is not null and exists (
      select 1 from public.audit_log a
      where a.tenant_id = public.app_tenant_id()
        and a.subject_kind = 'user' and a.subject_id = p_subject::text
        and a.actor_kind = 'user' and a.actor_id = p_actor::text
        and a.occurred_at >= p_since
        and (a.action = 'role.granted'
             or (a.action = 'manage_users' and a.data::jsonb ->> 'change' = 'invited')))
  $$;

-- An officer eligible to be the second person on p_proposer's change at p_at: not the
-- proposer; an active officer whose officer role took effect at least 7 days before; and
-- not invited or given a role by the proposer within the last 30 days.
create function officer_eligible(p_candidate uuid, p_proposer uuid, p_at timestamptz)
  returns boolean
  language sql stable
  set search_path = pg_catalog, public, pg_temp
  as $$
    select p_candidate is not null
       and p_candidate is distinct from p_proposer
       and exists (
         select 1 from public.user_roles r join public.users u
           on u.tenant_id = r.tenant_id and u.id = r.user_id
         where r.tenant_id = public.app_tenant_id() and r.user_id = p_candidate
           and r.role = 'officer' and r.effective_at <= p_at - interval '7 days'
           and u.status = 'active')
       and not public.made_by_within(p_candidate, p_proposer, p_at - interval '30 days')
  $$;

-- Whether the church has an officer eligible to be the second person on p_proposer's
-- change. Without one, a sensitive change waits 7 days instead (fix A item 2).
create function has_eligible_officer(p_proposer uuid, p_at timestamptz) returns boolean
  language sql stable
  set search_path = pg_catalog, public, pg_temp
  as $$
    select exists (
      select 1 from public.user_roles r
      where r.tenant_id = public.app_tenant_id() and r.role = 'officer'
        and public.officer_eligible(r.user_id, p_proposer, p_at))
  $$;

-- Whether the church has ever had an officer (its record holds an officer grant).
create function church_had_officer() returns boolean
  language sql stable
  set search_path = pg_catalog, public, pg_temp
  as $$
    select exists (
      select 1 from public.audit_log a
      where a.tenant_id = public.app_tenant_id() and a.action = 'role.granted'
        and a.data::jsonb ->> 'role' = 'officer')
  $$;

-- =======================================================================================
-- 4. Roles (fix A items 2 and 3; reviews R3 F2, F3, R2 F1)
-- =======================================================================================

-- 0002's role_grant with the officer and steward rules of fix A:
--
-- * officer: the church's first officer ever takes effect at once. After that, an officer
--   is made only by an active officer and takes effect no sooner than 24 hours later (any
--   officer can cancel it meanwhile, role_remove); or, when the church has no active officer
--   at all, by the operator (recovery), taking effect no sooner than 72 hours later. The
--   operator is refused for a church that has an active officer: officers invite officers.
-- * steward: as before (another active officer, 24 hours), and the granter must be an
--   officer for at least 7 days, not made an officer or invited by the grantee within the
--   last 30 days, and must not have invited the grantee or given them a role within the
--   last 30 days (the sock-puppet rule, in both directions).
create or replace function role_grant(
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
    if p_role = 'officer' and public.church_had_officer() then
      if p_actor_kind = 'operator' then
        if exists (
             select 1 from public.user_roles r join public.users u
               on u.tenant_id = r.tenant_id and u.id = r.user_id
             where r.tenant_id = public.app_tenant_id() and r.role = 'officer'
               and r.effective_at <= p_at and u.status = 'active') then
          raise exception 'the church has an officer: officers invite officers'
            using errcode = '42501';
        end if;
        if p_effective_at < p_at + interval '72 hours' then
          raise exception 'an officer the operator adds takes effect after 72 hours'
            using errcode = '42501';
        end if;
      else
        if not public.is_active_officer(p_granted_by, p_at) or p_granted_by = p_user then
          raise exception 'an officer is made by another active officer' using errcode = '42501';
        end if;
        if p_effective_at < p_at + interval '24 hours' then
          raise exception 'a new officer takes effect after 24 hours' using errcode = '42501';
        end if;
      end if;
    end if;
    if p_role = 'steward' and not exists (
         select 1 from public.user_roles r join public.users u
           on u.tenant_id = r.tenant_id and u.id = r.user_id
         where r.tenant_id = public.app_tenant_id() and r.user_id = p_granted_by
           and r.user_id <> p_user and r.role = 'officer' and r.effective_at <= p_at
           and u.status = 'active') then
      raise exception 'a steward is made only by another active officer' using errcode = '42501';
    end if;
    if p_role = 'steward' and (
         not public.officer_eligible(p_granted_by, p_user, p_at)
         or public.made_by_within(p_user, p_granted_by, p_at - interval '30 days')) then
      raise exception 'a steward is made by an officer of at least 7 days who did not bring'
                      ' them in within 30 days' using errcode = '42501';
    end if;
    insert into public.user_roles (tenant_id, user_id, role, granted_at, granted_by, effective_at)
      values (public.app_tenant_id(), p_user, p_role, p_at, p_granted_by, p_effective_at);
    select a.seq into entry from public.append_audit(
      public.app_tenant_id(), p_at, p_actor_kind, p_actor_id, 'role.granted', 'user',
      p_user::text, null, null,
      public.role_audit_data(p_role, case when p_effective_at > p_at then p_effective_at end)
    ) a;
    return entry;
  end
  $$;

-- =======================================================================================
-- 5. The privacy policy is written only through these functions (fix A item 2; R2 F2)
-- =======================================================================================

-- Decision 18 in the database: a policy never takes settings, the off switch or roles from
-- officers.
alter table tenant_settings add constraint tenant_settings_policy_keeps_officer_floor
  check (not coalesce((policy -> 'narrow' -> 'officer')
                      ?| array['manage_settings', 'operate_switches', 'manage_users'], false));

-- The program's login no longer writes the policy itself.
revoke update (policy) on tenant_settings from giving_app;

-- The sensitive actions each role holds by default (authz.policy.SENSITIVE_ACTIONS within
-- contracts.authz.DEFAULT_PERMISSIONS; a test compares).
create function policy_default_sensitive(p_role text) returns text[]
  language sql immutable parallel safe
  as $$
    select case p_role
      when 'steward' then array['explain_unmatched_payment', 'look_up_giver',
                                'resend_statement', 'view_deposit_lines']
      when 'reviewer' then array['export_audit_log']
      when 'officer' then array['manage_users']
      else array[]::text[] end
  $$;

-- The (role, action) pairs among the sensitive actions that a policy gives (authz.policy
-- _holds): the default, plus widen, less narrow; the reviewer holds nothing while it is off.
create function policy_sensitive_held(p jsonb) returns table (role text, action text)
  language sql immutable
  set search_path = pg_catalog, public, pg_temp
  as $$
    select r.role, s.action
    from (values ('officer'), ('steward'), ('bookkeeper'), ('leader'), ('reviewer'))
           as r(role)
    cross join (values ('look_up_giver'), ('resend_statement'), ('view_deposit_lines'),
                       ('export_church_data'), ('explain_unmatched_payment'),
                       ('export_audit_log'), ('manage_users')) as s(action)
    where (s.action = any(public.policy_default_sensitive(r.role))
           or coalesce(p -> 'widen' -> r.role ? s.action, false))
      and not coalesce(p -> 'narrow' -> r.role ? s.action, false)
      and (r.role <> 'reviewer' or coalesce((p ->> 'reviewer_enabled')::boolean, false))
  $$;

-- Whether going from p_old to p_new needs a second officer (authz.policy
-- describe_policy_change): a sensitive action newly held, a lower small-group threshold, or
-- totals published more often.
create function policy_needs_second(p_old jsonb, p_new jsonb) returns boolean
  language sql immutable
  set search_path = pg_catalog, public, pg_temp
  as $$
    select exists (select role, action from public.policy_sensitive_held(p_new)
                   except select role, action from public.policy_sensitive_held(p_old))
        or (p_new ->> 'small_group_threshold')::integer
           < (p_old ->> 'small_group_threshold')::integer
        or (coalesce(p_new ->> 'totals_cadence', 'monthly') = 'per_deposit'
            and coalesce(p_old ->> 'totals_cadence', 'monthly') <> 'per_deposit')
  $$;

-- A change that needs no second officer, made directly (the caller writes settings.update in
-- the same transaction). One that needs a second officer is refused here.
create function policy_set(p_policy jsonb, p_at timestamptz) returns void
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    current jsonb;
  begin
    if public.app_tenant_id() is null then
      raise exception 'a policy is changed in the church''s own transaction'
        using errcode = '42501';
    end if;
    select s.policy into current from public.tenant_settings s
      where s.tenant_id = public.app_tenant_id() for update;
    if public.policy_needs_second(current, p_policy) then
      raise exception 'this change needs a second officer' using errcode = '42501';
    end if;
    update public.tenant_settings set policy = p_policy, updated_at = p_at
      where tenant_id = public.app_tenant_id();
  end
  $$;

-- Proposals now say how they are decided: by a second eligible officer ('two_officer'), or,
-- when the church has none, by waiting 7 days after every officer and the contact address
-- were told ('wait'), cancellable by any officer meanwhile.
alter table policy_proposals add column mode text not null default 'two_officer'
  check (mode in ('two_officer', 'wait'));
alter table policy_proposals add column effective_at timestamptz;
alter table policy_proposals add column applied_at timestamptz;
alter table policy_proposals drop constraint policy_proposals_status_check;
alter table policy_proposals add constraint policy_proposals_status_check
  check (status in ('pending', 'approved', 'withdrawn', 'lapsed', 'applied'));
alter table policy_proposals add constraint policy_proposals_wait_has_a_time
  check ((mode = 'wait') = (effective_at is not null));
alter table policy_proposals add constraint policy_proposals_applied_only_after_waiting
  check ((status = 'applied') = (applied_at is not null)
         and (status <> 'applied' or (mode = 'wait' and applied_at >= effective_at)));

drop function policy_propose(uuid, text, text, jsonb, text, timestamptz, text, timestamptz);

-- Propose: as 0007, with the mode. 'wait' only when no other officer is eligible; it takes
-- effect 7 days after it was proposed.
create function policy_propose(
  p_by uuid, p_actor_kind text, p_actor_id text, p_policy jsonb, p_base_hash text,
  p_expires_at timestamptz, p_data text, p_at timestamptz, p_mode text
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
    if not public.is_active_officer(p_by, p_at) then
      raise exception 'an active officer proposes a change' using errcode = '42501';
    end if;
    if p_mode = 'wait' and public.has_eligible_officer(p_by, p_at) then
      raise exception 'another officer can approve this: it is not left to wait'
        using errcode = '42501';
    end if;
    if p_mode = 'wait' and p_expires_at < p_at + interval '7 days' then
      raise exception 'a change left to wait lasts at least its 7 days' using errcode = 'P0001';
    end if;
    update public.policy_proposals set status = 'lapsed'
      where tenant_id = public.app_tenant_id() and status = 'pending' and expires_at <= p_at;
    select a.seq into entry from public.append_audit(
      public.app_tenant_id(), p_at, p_actor_kind, p_actor_id, 'policy.proposed', 'settings',
      public.app_tenant_id()::text, null, null, p_data
    ) a;
    insert into public.policy_proposals (tenant_id, seq, proposed_by, proposed_at, expires_at,
                                         policy, base_hash, mode, effective_at)
      values (public.app_tenant_id(), entry, p_by, p_at, p_expires_at, p_policy, p_base_hash,
              p_mode, case when p_mode = 'wait' then p_at + interval '7 days' end);
    return entry;
  end
  $$;

-- Approve or withdraw: as 0007, and an approval needs an eligible officer (not merely a
-- different one) and is applied to the policy here, in the same statement.
create or replace function policy_decide(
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
    if p_status = 'withdrawn' and not public.is_active_officer(p_by, p_at) then
      raise exception 'an active officer withdraws a proposal' using errcode = '42501';
    end if;
    if p_status = 'approved' and (
         proposal.mode <> 'two_officer'
         or p_by = proposal.proposed_by
         or not public.is_active_officer(proposal.proposed_by, p_at)
         or not public.officer_eligible(p_by, proposal.proposed_by, p_at)) then
      raise exception 'a proposal is approved by an eligible second officer, while its'
                      ' proposer is still an officer' using errcode = '42501';
    end if;
    update public.policy_proposals
      set status = p_status, decided_by = p_by, decided_at = p_at
      where tenant_id = public.app_tenant_id() and seq = p_seq;
    if p_status = 'approved' then
      update public.tenant_settings set policy = proposal.policy, updated_at = p_at
        where tenant_id = public.app_tenant_id();
    end if;
    select a.seq into entry from public.append_audit(
      public.app_tenant_id(), p_at, p_actor_kind, p_actor_id,
      case p_status when 'approved' then 'policy.approved' else 'policy.withdrawn' end,
      'settings', public.app_tenant_id()::text, null, null,
      '{"proposal_seq":' || p_seq::text || '}'
    ) a;
    return entry;
  end
  $$;

-- A proposal left to wait takes effect once its 7 days have passed (the change-applying
-- job calls this). Its proposer must still be an active officer.
create function policy_apply(p_seq bigint, p_at timestamptz) returns bigint
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    proposal record;
    entry bigint;
  begin
    if public.app_tenant_id() is null then
      raise exception 'a proposal is applied in the church''s own transaction'
        using errcode = '42501';
    end if;
    select * into proposal from public.policy_proposals
      where tenant_id = public.app_tenant_id() and seq = p_seq for update;
    if proposal.seq is null or proposal.status <> 'pending' or proposal.mode <> 'wait'
       or proposal.effective_at > p_at or proposal.expires_at <= p_at then
      raise exception 'only a waiting proposal whose time has come is applied'
        using errcode = 'P0001';
    end if;
    if not public.is_active_officer(proposal.proposed_by, p_at) then
      raise exception 'the officer who proposed this is no longer an officer'
        using errcode = 'P0001';
    end if;
    update public.policy_proposals set status = 'applied', applied_at = p_at
      where tenant_id = public.app_tenant_id() and seq = p_seq;
    update public.tenant_settings set policy = proposal.policy, updated_at = p_at
      where tenant_id = public.app_tenant_id();
    select a.seq into entry from public.append_audit(
      public.app_tenant_id(), p_at, 'system', 'giving', 'policy.applied',
      'settings', public.app_tenant_id()::text, null, null,
      '{"proposal_seq":' || p_seq::text || '}'
    ) a;
    return entry;
  end
  $$;

-- =======================================================================================
-- 6. Where the money goes, and the church's contact address (fix A items 1 and 2;
--    reviews R3 F1, F12, R2 F3)
-- =======================================================================================

-- When an account was first made active (null: never). A church "has had an account" once
-- any of its accounts has one. Accounts active or disabled before this migration count.
alter table provider_accounts add column activated_at timestamptz;
update provider_accounts set activated_at = updated_at where status in ('active', 'disabled');

-- A change to where the church's money goes, or to the church's contact address, proposed
-- by one officer and taking effect only by these rules (church_change_* below):
--
-- * 'first': the church's first processor account ever, at once;
-- * 'same_account': a new key for the account the church already uses (the probe found the
--   same processor account id), at once;
-- * 'two_officer': approved by an eligible second officer (officer_eligible); a processor
--   account then waits 72 hours more, a contact address takes effect at once;
-- * 'wait': when the church has no eligible second officer, 7 days after it was proposed.
--
-- Any active officer may cancel a change until it takes effect.
create table church_changes (
  tenant_id uuid not null references tenants (id),
  id uuid not null default gen_random_uuid(),
  seq bigint not null check (seq > 0),
  kind text not null check (kind in ('processor_account', 'contact_email')),
  mode text not null check (mode in ('first', 'same_account', 'two_officer', 'wait')),
  proposed_by uuid,
  proposed_at timestamptz not null,
  account_id uuid,
  from_account_id uuid,
  account_ref text check (account_ref ~ '^[A-Za-z0-9_.:-]{1,200}$'),
  payload jsonb not null default '{}' check (jsonb_typeof(payload) = 'object'),
  status text not null default 'pending'
    check (status in ('pending', 'approved', 'cancelled', 'applied', 'lapsed')),
  approved_by uuid,
  approved_at timestamptz,
  effective_at timestamptz,
  expires_at timestamptz not null,
  cancelled_by uuid,
  cancelled_at timestamptz,
  applied_at timestamptz,
  primary key (tenant_id, id),
  unique (tenant_id, seq),
  foreign key (tenant_id, proposed_by) references users (tenant_id, id),
  foreign key (tenant_id, approved_by) references users (tenant_id, id),
  foreign key (tenant_id, cancelled_by) references users (tenant_id, id),
  foreign key (tenant_id, account_id) references provider_accounts (tenant_id, id),
  foreign key (tenant_id, from_account_id) references provider_accounts (tenant_id, id),
  check ((kind = 'processor_account') = (account_id is not null)),
  check (kind = 'processor_account' or mode in ('two_officer', 'wait')),
  check (kind = 'processor_account' or jsonb_typeof(payload -> 'contact_email') = 'string'),
  check (expires_at > proposed_at),
  check ((approved_by is null) = (approved_at is null)),
  check (approved_by is null or (mode = 'two_officer' and approved_by <> proposed_by)),
  check ((cancelled_at is null) = (status <> 'cancelled')),
  check ((applied_at is null) = (status <> 'applied')),
  check (status <> 'applied' or (effective_at is not null and applied_at >= effective_at)),
  check (mode <> 'two_officer' or (approved_at is null) = (effective_at is null)),
  check (mode = 'two_officer' or effective_at is not null)
);
create unique index church_changes_one_open on church_changes (tenant_id, kind)
  where status in ('pending', 'approved');
create index church_changes_tenant_id on church_changes (tenant_id);
create index church_changes_proposed_by on church_changes (tenant_id, proposed_by);
create index church_changes_approved_by on church_changes (tenant_id, approved_by);
create index church_changes_cancelled_by on church_changes (tenant_id, cancelled_by);
create index church_changes_account on church_changes (tenant_id, account_id);
create index church_changes_from_account on church_changes (tenant_id, from_account_id);
comment on table church_changes is
  'Changes to where the money goes or to the contact address, and how each was decided '
  '(tenancy.changes; migration 0009). Written only through the church_change_* functions.';

alter table church_changes enable row level security;
alter table church_changes force row level security;
create policy tenant_isolation on church_changes
  using (tenant_id = app_tenant_id()) with check (tenant_id = app_tenant_id());

revoke all on church_changes from public;
grant select on church_changes to giving_app;

-- An account is made active, and its first-activation time set, only by
-- church_change_apply (which runs as the owner). The program's own login cannot do either,
-- whatever it writes in capabilities. An active account's processor id never changes.
create function provider_accounts_activation_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if current_user <> 'giving_owner' then
      if new.status = 'active' and (tg_op = 'INSERT' or old.status <> 'active') then
        raise exception 'an account becomes active only through a confirmed change'
          using errcode = '42501';
      end if;
      if new.activated_at is distinct from
           (case when tg_op = 'INSERT' then null else old.activated_at end) then
        raise exception 'only a confirmed change marks an account activated'
          using errcode = '42501';
      end if;
    end if;
    if tg_op = 'UPDATE' and old.status = 'active' and new.status = 'active'
       and old.account_ref is not null
       and new.account_ref is distinct from old.account_ref then
      raise exception 'an active account''s processor id never changes' using errcode = 'P0001';
    end if;
    return new;
  end
  $$;
create trigger provider_accounts_activation_guard
  before insert or update on provider_accounts
  for each row execute function provider_accounts_activation_guard();

-- The church's contact address, once set, changes only through church_change_apply.
create function tenant_settings_contact_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if current_user <> 'giving_owner'
       and old.profile ->> 'contact_email' is not null
       and new.profile ->> 'contact_email' is distinct from old.profile ->> 'contact_email' then
      raise exception 'the contact address changes only through a confirmed change'
        using errcode = '42501';
    end if;
    return new;
  end
  $$;
create trigger tenant_settings_contact_guard
  before update on tenant_settings
  for each row execute function tenant_settings_contact_guard();

-- Whether an account's stored probe says it is safe and can take gifts in its mode (the
-- provider_accounts CHECKs, as one test).
create function account_probed_safe(p_account uuid) returns boolean
  language sql stable
  set search_path = pg_catalog, public, pg_temp
  as $$
    select exists (
      select 1 from public.provider_accounts a
      where a.tenant_id = public.app_tenant_id() and a.id = p_account
        and a.webhook_secret_sealed is not null
        and a.capabilities_probed_at is not null
        and coalesce(a.capabilities -> 'can_refund' = 'false'::jsonb
                     and a.capabilities -> 'can_payout' = 'false'::jsonb
                     and a.capabilities -> 'can_transfer' = 'false'::jsonb
                     and a.capabilities -> 'can_edit_bank' = 'false'::jsonb
                     and a.capabilities ->> 'key_kind' = 'restricted'
                     and a.capabilities -> 'can_create_payments' = 'true'::jsonb
                     and a.capabilities -> 'livemode' = to_jsonb(a.mode = 'live'), false))
  $$;

-- The processor id of the account the church uses: its active account's, or, with none
-- active, the one most recently made active.
create function church_current_account_ref() returns text
  language sql stable
  set search_path = pg_catalog, public, pg_temp
  as $$
    select a.account_ref from public.provider_accounts a
    where a.tenant_id = public.app_tenant_id() and a.activated_at is not null
    order by (a.status = 'active') desc, a.activated_at desc, a.id
    limit 1
  $$;

-- Lapse what has passed its time: a change still waiting for its second officer.
create function church_changes_lapse(p_at timestamptz) returns void
  language sql
  set search_path = pg_catalog, public, pg_temp
  as $$
    update public.church_changes set status = 'lapsed'
      where tenant_id = public.app_tenant_id() and status = 'pending'
        and mode = 'two_officer' and expires_at <= p_at
  $$;

-- Propose a change; returns its id. Writes change.proposed. The mode is the caller's
-- choice, checked here against the rules above.
create function church_change_propose(
  p_kind text, p_mode text, p_by uuid, p_actor_kind text, p_actor_id text,
  p_account uuid, p_contact_email text, p_at timestamptz
) returns uuid
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    church uuid := public.app_tenant_id();
    change_id uuid := gen_random_uuid();
    ever boolean;
    ref text;
    from_account uuid;
    effective timestamptz;
    expires timestamptz;
    entry bigint;
  begin
    if church is null then
      raise exception 'a change is made in the church''s own transaction' using errcode = '42501';
    end if;
    perform public.church_changes_lapse(p_at);
    if p_mode not in ('first', 'same_account', 'two_officer', 'wait') then
      raise exception 'no such way to decide a change' using errcode = 'P0001';
    end if;
    if p_kind = 'processor_account' then
      select a.account_ref into ref from public.provider_accounts a
        where a.tenant_id = church and a.id = p_account and a.status = 'pending';
      if not found or not public.account_probed_safe(p_account) then
        raise exception 'only a pending account whose key was probed safe can be proposed'
          using errcode = 'P0001';
      end if;
      ever := exists (select 1 from public.provider_accounts a
                      where a.tenant_id = church and a.activated_at is not null);
      select a.id into from_account from public.provider_accounts a
        where a.tenant_id = church and a.status = 'active';
      if p_mode = 'first' and ever then
        raise exception 'the church has had an account: a new one needs the change rules'
          using errcode = '42501';
      end if;
      if p_mode = 'same_account' and (not ever or ref is null
                                      or ref is distinct from public.church_current_account_ref())
      then
        raise exception 'this key is not for the account the church uses'
          using errcode = '42501';
      end if;
    elsif p_kind = 'contact_email' then
      if p_mode not in ('two_officer', 'wait') or p_account is not null
         or p_contact_email is null then
        raise exception 'a contact address change names the new address only'
          using errcode = 'P0001';
      end if;
    else
      raise exception 'no such kind of change' using errcode = 'P0001';
    end if;
    if p_mode in ('first', 'same_account') then
      if p_by is not null and not public.is_active_officer(p_by, p_at) then
        raise exception 'an active officer proposes a change' using errcode = '42501';
      end if;
    elsif not public.is_active_officer(p_by, p_at) then
      raise exception 'an active officer proposes a change' using errcode = '42501';
    end if;
    if p_mode = 'wait' and public.has_eligible_officer(p_by, p_at) then
      raise exception 'another officer can approve this: it is not left to wait'
        using errcode = '42501';
    end if;
    effective := case p_mode when 'two_officer' then null
                             when 'wait' then p_at + interval '7 days'
                             else p_at end;
    expires := case p_mode when 'two_officer' then p_at + interval '7 days'
                           else coalesce(effective, p_at) + interval '30 days' end;
    select a.seq into entry from public.append_audit(
      church, p_at, p_actor_kind, p_actor_id, 'change.proposed', 'church_change',
      change_id::text, null, null,
      public.audit_codes_json(array['change_id', 'kind', 'mode'],
                              array[change_id::text, p_kind, p_mode])
    ) a;
    insert into public.church_changes (tenant_id, id, seq, kind, mode, proposed_by, proposed_at,
                                       account_id, from_account_id, account_ref, payload,
                                       effective_at, expires_at)
      values (church, change_id, entry, p_kind, p_mode, p_by, p_at, p_account, from_account,
              ref,
              case when p_kind = 'contact_email'
                   then jsonb_build_object('contact_email', p_contact_email)
                   else '{}'::jsonb end,
              effective, expires);
    return change_id;
  end
  $$;

-- Approve (an eligible second officer; a processor account then waits 72 hours) or cancel
-- (any active officer, until it takes effect). Writes change.approved or change.cancelled.
create function church_change_decide(
  p_id uuid, p_status text, p_by uuid, p_actor_kind text, p_actor_id text, p_at timestamptz
) returns bigint
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    church uuid := public.app_tenant_id();
    change record;
    entry bigint;
  begin
    if church is null then
      raise exception 'a change is decided in the church''s own transaction'
        using errcode = '42501';
    end if;
    perform public.church_changes_lapse(p_at);
    select * into change from public.church_changes c
      where c.tenant_id = church and c.id = p_id for update;
    if change.id is null or change.status not in ('pending', 'approved') then
      raise exception 'the change is no longer open' using errcode = 'P0001';
    end if;
    if not public.is_active_officer(p_by, p_at) then
      raise exception 'an active officer decides a change' using errcode = '42501';
    end if;
    if p_status = 'approved' then
      if change.status <> 'pending' or change.mode <> 'two_officer'
         or not public.is_active_officer(change.proposed_by, p_at)
         or not public.officer_eligible(p_by, change.proposed_by, p_at) then
        raise exception 'a change is approved by an eligible second officer, while its'
                        ' proposer is still an officer' using errcode = '42501';
      end if;
      update public.church_changes
        set status = 'approved', approved_by = p_by, approved_at = p_at,
            effective_at = case change.kind when 'processor_account'
                                then p_at + interval '72 hours' else p_at end,
            expires_at = greatest(change.expires_at, p_at + interval '30 days')
        where tenant_id = church and id = p_id;
    elsif p_status = 'cancelled' then
      update public.church_changes
        set status = 'cancelled', cancelled_by = p_by, cancelled_at = p_at
        where tenant_id = church and id = p_id;
    else
      raise exception 'a change is approved or cancelled' using errcode = 'P0001';
    end if;
    select a.seq into entry from public.append_audit(
      church, p_at, p_actor_kind, p_actor_id,
      case p_status when 'approved' then 'change.approved' else 'change.cancelled' end,
      'church_change', p_id::text, null, null,
      public.audit_codes_json(array['change_id', 'kind'], array[p_id::text, change.kind])
    ) a;
    return entry;
  end
  $$;

-- Withdraw a change the program found it cannot make (the key is no longer safe, or now
-- reaches another account): cancelled, by the system, with the reason as a code.
create function church_change_drop(p_id uuid, p_reason text, p_at timestamptz) returns bigint
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    church uuid := public.app_tenant_id();
    change record;
    entry bigint;
  begin
    if church is null then
      raise exception 'a change is dropped in the church''s own transaction'
        using errcode = '42501';
    end if;
    select * into change from public.church_changes c
      where c.tenant_id = church and c.id = p_id for update;
    if change.id is null or change.status not in ('pending', 'approved') then
      raise exception 'the change is no longer open' using errcode = 'P0001';
    end if;
    update public.church_changes set status = 'cancelled', cancelled_at = p_at
      where tenant_id = church and id = p_id;
    select a.seq into entry from public.append_audit(
      church, p_at, 'system', 'giving', 'change.cancelled', 'church_change', p_id::text,
      null, null,
      public.audit_codes_json(array['change_id', 'kind', 'reason'],
                              array[p_id::text, change.kind, p_reason])
    ) a;
    return entry;
  end
  $$;

-- Make a change take effect, once its time has come: the new account becomes the church's
-- active account (the previous one disabled), or the contact address is changed. Writes
-- change.applied. The checks of church_change_propose are made again.
create function church_change_apply(p_id uuid, p_at timestamptz) returns bigint
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    church uuid := public.app_tenant_id();
    change record;
    ref text;
    entry bigint;
  begin
    if church is null then
      raise exception 'a change is made in the church''s own transaction' using errcode = '42501';
    end if;
    select * into change from public.church_changes c
      where c.tenant_id = church and c.id = p_id for update;
    if change.id is null
       or not ((change.status = 'approved' and change.mode = 'two_officer')
               or (change.status = 'pending' and change.mode <> 'two_officer'))
       or change.effective_at > p_at or change.expires_at <= p_at then
      raise exception 'only a change whose time has come takes effect' using errcode = 'P0001';
    end if;
    if change.mode in ('two_officer', 'wait')
       and not public.is_active_officer(change.proposed_by, p_at) then
      raise exception 'the officer who proposed this is no longer an officer'
        using errcode = 'P0001';
    end if;
    if change.kind = 'processor_account' then
      select a.account_ref into ref from public.provider_accounts a
        where a.tenant_id = church and a.id = change.account_id and a.status = 'pending'
        for update;
      if not found or not public.account_probed_safe(change.account_id)
         or ref is distinct from change.account_ref then
        raise exception 'the account is no longer the one proposed, pending and safe'
          using errcode = 'P0001';
      end if;
      if change.mode = 'first' and exists (
           select 1 from public.provider_accounts a
           where a.tenant_id = church and a.activated_at is not null) then
        raise exception 'the church has had an account: a new one needs the change rules'
          using errcode = '42501';
      end if;
      if change.mode = 'same_account'
         and ref is distinct from public.church_current_account_ref() then
        raise exception 'this key is not for the account the church uses'
          using errcode = '42501';
      end if;
      update public.provider_accounts set status = 'disabled', updated_at = p_at
        where tenant_id = church and status = 'active' and id <> change.account_id;
      update public.provider_accounts
        set status = 'active', activated_at = coalesce(activated_at, p_at), updated_at = p_at
        where tenant_id = church and id = change.account_id;
    else
      update public.tenant_settings
        set profile = jsonb_set(profile, '{contact_email}', change.payload -> 'contact_email'),
            updated_at = p_at
        where tenant_id = church;
    end if;
    update public.church_changes set status = 'applied', applied_at = p_at
      where tenant_id = church and id = p_id;
    select a.seq into entry from public.append_audit(
      church, p_at, 'system', 'giving', 'change.applied', 'church_change', p_id::text,
      null, null,
      public.audit_codes_json(array['change_id', 'kind', 'mode'],
                              array[p_id::text, change.kind, change.mode])
    ) a;
    return entry;
  end
  $$;

-- =======================================================================================
-- 7. An unmatched payment the processor shows refunded in full (fix A item 4; R3 F4)
-- =======================================================================================

-- When a deposit holds the processor's refund line for an unmatched payment, of its whole
-- amount, the program records it resolved itself ('refund_seen'): the money went back to
-- the payer by the processor's own record, so nobody need decide, and one giver's second
-- payment can never block a church's sign-off. Only that resolution has no person.
alter table unmatched_payments drop constraint unmatched_payments_resolution_code_check;
alter table unmatched_payments add constraint unmatched_payments_resolution_code_check
  check (resolution_code in ('refunded_by_church', 'not_a_gift', 'refund_seen'));
alter table unmatched_payments drop constraint unmatched_payments_check2;
alter table unmatched_payments add constraint unmatched_payments_resolved_by_a_person
  check ((status = 'resolved' and resolution_code <> 'refund_seen') = (resolved_by is not null));

-- =======================================================================================
-- 8. Email: a repeating gift paused because the church changed its processor account
-- =======================================================================================

alter table outbox_emails drop constraint outbox_emails_kind_check;
alter table outbox_emails add constraint outbox_emails_kind_check
  check (kind in ('gift_receipt', 'gift_failed', 'schedule_confirmation', 'schedule_changed',
                  'schedule_cancelled', 'payment_method_blocked', 'year_end_statement',
                  'corrected_statement', 'giver_sign_in_link', 'user_sign_in_link',
                  'officer_alert', 'audit_monthly_summary', 'operator_access_notice',
                  'gift_not_confirmed', 'gift_skipped', 'statement_resend', 'audit_digest',
                  'schedule_paused'));

-- =======================================================================================
-- Grants
-- =======================================================================================

revoke all on function audit_codes_json(text[], text[]), audit_future_allowance(),
  made_by_within(uuid, uuid, timestamptz), officer_eligible(uuid, uuid, timestamptz),
  has_eligible_officer(uuid, timestamptz), church_had_officer(),
  policy_default_sensitive(text), policy_sensitive_held(jsonb),
  policy_needs_second(jsonb, jsonb), policy_set(jsonb, timestamptz),
  policy_propose(uuid, text, text, jsonb, text, timestamptz, text, timestamptz, text),
  policy_apply(bigint, timestamptz), provider_accounts_activation_guard(),
  tenant_settings_contact_guard(), account_probed_safe(uuid), church_current_account_ref(),
  church_changes_lapse(timestamptz),
  church_change_propose(text, text, uuid, text, text, uuid, text, timestamptz),
  church_change_decide(uuid, text, uuid, text, text, timestamptz),
  church_change_drop(uuid, text, timestamptz), church_change_apply(uuid, timestamptz)
  from public;
grant execute on function audit_future_allowance(), officer_eligible(uuid, uuid, timestamptz),
  made_by_within(uuid, uuid, timestamptz),
  has_eligible_officer(uuid, timestamptz), policy_needs_second(jsonb, jsonb),
  policy_set(jsonb, timestamptz),
  policy_propose(uuid, text, text, jsonb, text, timestamptz, text, timestamptz, text),
  policy_apply(bigint, timestamptz),
  church_change_propose(text, text, uuid, text, text, uuid, text, timestamptz),
  church_change_decide(uuid, text, uuid, text, text, timestamptz),
  church_change_drop(uuid, text, timestamptz), church_change_apply(uuid, timestamptz),
  church_current_account_ref(), church_had_officer()
  to giving_app;
