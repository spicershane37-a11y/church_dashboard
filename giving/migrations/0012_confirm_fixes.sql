-- SPDX-License-Identifier: AGPL-3.0-or-later
--
-- Migration 0012: the fixes after the confirming review
-- (giving/docs/build-notes/hardening/CONFIRM.md, fix-confirm.md). 0001 to 0011 are frozen;
-- this file adds rules and tables. Same rules as before (docs/dev/database-changes.md), with
-- one deliberate exception to rule 8: the waits on sensitive changes are counted with the
-- database's own clock (db_now), not with a time the program passes in (CONFIRM N11).
--
-- Not safe while the previous program is still running, by intent: the old program removes
-- and disables officers at once, applies an approved contact address at once and stores
-- unkeyed session hashes; each of those is now refused or no longer accepted. Stop the old
-- program, migrate, start the new one. Every session and sign-in link made before this
-- migration stops working (they were stored unkeyed): people sign in again.

-- =======================================================================================
-- 0. The database's clock
-- =======================================================================================

-- The one clock every wait below is counted with. In production it is the database
-- server's own clock. (The test suite replaces it, as the owner, with one that follows its
-- fake clock; nothing in the program can, since only the owner may replace a function.)
create function db_now() returns timestamptz
  language sql volatile parallel safe
  as $$ select clock_timestamp() $$;

comment on function audit_future_allowance() is
  'How far after the database clock an audit entry may be dated: 5 minutes. Changed only by '
  'a migration (a later numbered file); the program''s login cannot replace it. A program '
  'whose clock runs ahead must have its clock fixed, not this raised (CONFIRM N11).';

-- =======================================================================================
-- 1. Who may be the second person (CONFIRM N1)
-- =======================================================================================

-- Whether p_a and p_b are linked, directly or through a chain of other people, by one of
-- them having invited, granted a role to, or reset the authenticator of the other, at or
-- after p_since, as the church's record shows. The relation is symmetric and transitive:
-- a "second officer" brought in by the proposer, or who brought the proposer in, or who is
-- linked to the proposer through someone else, is not a second person.
create function officers_related(p_a uuid, p_b uuid, p_since timestamptz) returns boolean
  language sql stable
  set search_path = pg_catalog, public, pg_temp
  as $$
    with recursive edges as (
      select a.actor_id::uuid as x, a.subject_id::uuid as y
      from public.audit_log a
      where a.tenant_id = public.app_tenant_id()
        and a.subject_kind = 'user' and a.actor_kind = 'user'
        and a.occurred_at >= p_since
        and a.actor_id ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        and a.subject_id ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        and (a.action in ('role.granted', 'user.authenticator_reset')
             or (a.action = 'manage_users' and a.data::jsonb ->> 'change' = 'invited'))
    ),
    linked (x, y) as (
      select x, y from edges union select y, x from edges
    ),
    reach (u) as (
      select p_a
      union
      select l.y from linked l join reach r on l.x = r.u
    )
    select p_a is not null and p_b is not null and p_a <> p_b
       and exists (select 1 from reach where u = p_b)
  $$;

-- An active officer at p_at, by the program's clock and the database's both: a grant takes
-- effect only once both have reached its time (CONFIRM N11).
create or replace function is_active_officer(p_user uuid, p_at timestamptz) returns boolean
  language sql stable
  set search_path = pg_catalog, public, pg_temp
  as $$
    select exists (
      select 1 from public.user_roles r join public.users u
        on u.tenant_id = r.tenant_id and u.id = r.user_id
      where r.tenant_id = public.app_tenant_id() and r.user_id = p_user
        and r.role = 'officer' and r.effective_at <= least(p_at, public.db_now())
        and u.status = 'active')
  $$;

-- An officer eligible to be the second person on p_proposer's change: not the proposer; an
-- active officer for at least 7 days; and not linked to the proposer within the last 90
-- days (officers_related). Times by the earlier of the two clocks.
create or replace function officer_eligible(p_candidate uuid, p_proposer uuid, p_at timestamptz)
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
           and r.role = 'officer'
           and r.effective_at <= least(p_at, public.db_now()) - interval '7 days'
           and u.status = 'active')
       and not public.officers_related(p_candidate, p_proposer,
                                       least(p_at, public.db_now()) - interval '90 days')
  $$;

-- =======================================================================================
-- 2. Roles (CONFIRM N2, N6, N11)
-- =======================================================================================

-- 0009's role_grant with three changes:
-- * the operator may add an officer only while the church has no officer account at all
--   (none active and none invited, whatever its role's time): a new church's second
--   operator officer before the first signs in is refused (N6);
-- * the 24 and 72 hours count from the later of the program's clock and the database's
--   (N11);
-- * the steward rule is written out here (it used officer_eligible, which is now the
--   stricter second-person rule): an officer of at least 7 days, who did not bring the
--   grantee in, and was not brought in by them, within 30 days.
create or replace function role_grant(
  p_user uuid, p_role text, p_granted_by uuid, p_actor_kind text, p_actor_id text,
  p_effective_at timestamptz, p_at timestamptz
) returns bigint
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    entry bigint;
    clock timestamptz := greatest(p_at, public.db_now());
  begin
    if public.app_tenant_id() is null then
      raise exception 'roles are changed in the church''s own transaction' using errcode = '42501';
    end if;
    if p_role = 'officer' and p_actor_kind = 'operator' and exists (
         select 1 from public.user_roles r join public.users u
           on u.tenant_id = r.tenant_id and u.id = r.user_id
         where r.tenant_id = public.app_tenant_id() and r.role = 'officer'
           and u.status in ('active', 'invited')) then
      raise exception 'the church has an officer account: officers invite officers'
        using errcode = '42501';
    end if;
    if p_role = 'officer' and public.church_had_officer() then
      if p_actor_kind = 'operator' then
        if p_effective_at < clock + interval '72 hours' then
          raise exception 'an officer the operator adds takes effect after 72 hours'
            using errcode = '42501';
        end if;
      else
        if not public.is_active_officer(p_granted_by, p_at) or p_granted_by = p_user then
          raise exception 'an officer is made by another active officer' using errcode = '42501';
        end if;
        if p_effective_at < clock + interval '24 hours' then
          raise exception 'a new officer takes effect after 24 hours' using errcode = '42501';
        end if;
      end if;
    end if;
    if p_role = 'steward' and not exists (
         select 1 from public.user_roles r join public.users u
           on u.tenant_id = r.tenant_id and u.id = r.user_id
         where r.tenant_id = public.app_tenant_id() and r.user_id = p_granted_by
           and r.user_id <> p_user and r.role = 'officer'
           and r.effective_at <= least(p_at, public.db_now())
           and u.status = 'active') then
      raise exception 'a steward is made only by another active officer' using errcode = '42501';
    end if;
    if p_role = 'steward' and (
         not exists (
           select 1 from public.user_roles r
           where r.tenant_id = public.app_tenant_id() and r.user_id = p_granted_by
             and r.role = 'officer'
             and r.effective_at <= least(p_at, public.db_now()) - interval '7 days')
         or public.made_by_within(p_granted_by, p_user, least(p_at, public.db_now())
                                  - interval '30 days')
         or public.made_by_within(p_user, p_granted_by, least(p_at, public.db_now())
                                  - interval '30 days')) then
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

-- 0002's role_remove, except that an officer role already in effect is never removed here:
-- removing an officer (or lowering their role) is a change of kind 'officer_removal' that
-- waits 24 hours after everyone is told (church_change_propose_removal), or the officer's
-- own leaving (officer_self_removal). A grant not yet in effect is still cancelled here.
create or replace function role_remove(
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
    select r.effective_at into removed_effective from public.user_roles r
      where r.tenant_id = public.app_tenant_id() and r.user_id = p_user and r.role = p_role;
    if removed_effective is null then
      raise exception 'the user does not hold that role' using errcode = 'P0002';
    end if;
    if p_role = 'officer' and removed_effective <= greatest(p_at, public.db_now()) then
      raise exception 'an officer is removed only through a change everyone is told of'
        using errcode = '42501';
    end if;
    delete from public.user_roles r
      where r.tenant_id = public.app_tenant_id() and r.user_id = p_user and r.role = p_role;
    select a.seq into entry from public.append_audit(
      public.app_tenant_id(), p_at, p_actor_kind, p_actor_id,
      case when removed_effective > p_at then 'role.grant_cancelled' else 'role.removed' end,
      'user', p_user::text, null, null, public.role_audit_data(p_role, null)
    ) a;
    return entry;
  end
  $$;

-- 0003's users_guard, and: a user holding an officer role is disabled only inside the
-- database's own change functions (which run as the owner), never by the program's login
-- directly (CONFIRM N2).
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
    if new.status = 'disabled' and old.status <> 'disabled'
       and current_user <> 'giving_owner'
       and exists (select 1 from public.user_roles r
                   where r.tenant_id = old.tenant_id and r.user_id = old.id
                     and r.role = 'officer' and r.effective_at <= public.db_now()) then
      raise exception 'an officer is disabled only through a change everyone is told of'
        using errcode = '42501';
    end if;
    return new;
  end
  $$;

-- =======================================================================================
-- 3. Changes: officers removed, the contact address, the waits (CONFIRM N1, N2, N11, N12)
-- =======================================================================================

alter table church_changes drop constraint church_changes_kind_check;
alter table church_changes add constraint church_changes_kind_check
  check (kind in ('processor_account', 'contact_email', 'officer_removal'));
alter table church_changes drop constraint church_changes_mode_check;
alter table church_changes add constraint church_changes_mode_check
  check (mode in ('first', 'same_account', 'two_officer', 'wait', 'self'));
alter table church_changes drop constraint church_changes_check1;
alter table church_changes drop constraint church_changes_check2;
alter table church_changes add column subject_user uuid;
alter table church_changes add column removal text
  check (removal in ('disable', 'remove_role'));
alter table church_changes add constraint church_changes_subject_user_fk
  foreign key (tenant_id, subject_user) references users (tenant_id, id);
create index church_changes_subject_user on church_changes (tenant_id, subject_user);
alter table church_changes add constraint church_changes_modes_by_kind
  check ((kind <> 'contact_email' or mode in ('two_officer', 'wait'))
         and (kind <> 'officer_removal' or mode in ('wait', 'self'))
         and (mode <> 'self' or kind = 'officer_removal'));
alter table church_changes add constraint church_changes_contact_names_address
  check (kind <> 'contact_email' or jsonb_typeof(payload -> 'contact_email') = 'string');
alter table church_changes add constraint church_changes_removal_names_user
  check ((kind = 'officer_removal') = (subject_user is not null and removal is not null));
drop index church_changes_one_open;
create unique index church_changes_one_open on church_changes
  (tenant_id, kind, coalesce(subject_user, '00000000-0000-0000-0000-000000000000'::uuid))
  where status in ('pending', 'approved');

-- Evidence that an email was really handed to the mail sender (CONFIRM N12, N3 c): the
-- sender writes one row, with the database's time and a MAC under the church's own key
-- (only the key vault can make one), in the same transaction as it marks the email sent.
-- The waits below count from these times. The program's login can insert a row, but not
-- with a MAC that checks: the change-applying job checks every MAC before it lets a change
-- take effect, and the account a change makes active cannot be charged without the job's
-- own activation MAC (section 5).
create table outbox_deliveries (
  tenant_id uuid not null references tenants (id),
  outbox_id uuid not null,
  sent_at timestamptz not null,
  key_version integer not null check (key_version > 0),
  mac bytea not null check (length(mac) = 32),
  primary key (tenant_id, outbox_id),
  foreign key (tenant_id, outbox_id) references outbox_emails (tenant_id, id)
);
comment on table outbox_deliveries is
  'When each email was handed to the mail sender, with the sender''s keyed MAC '
  '(notify.delivery; migration 0012). Append-only.';
create index outbox_deliveries_tenant_id on outbox_deliveries (tenant_id);

create function outbox_deliveries_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if not exists (select 1 from public.outbox_emails o
                   where o.tenant_id = new.tenant_id and o.id = new.outbox_id
                     and o.status = 'sent') then
      raise exception 'a delivery is recorded for an email marked sent' using errcode = 'P0001';
    end if;
    if abs(extract(epoch from new.sent_at - public.db_now())) > 60 then
      raise exception 'a delivery is recorded at the database''s time' using errcode = 'P0001';
    end if;
    return new;
  end
  $$;
create trigger outbox_deliveries_guard before insert on outbox_deliveries
  for each row execute function outbox_deliveries_guard();
create trigger outbox_deliveries_append_only before update or delete on outbox_deliveries
  for each row execute function refuse_change();
create trigger outbox_deliveries_no_truncate before truncate on outbox_deliveries
  for each statement execute function refuse_change();
alter table outbox_deliveries enable row level security;
alter table outbox_deliveries force row level security;
create policy tenant_isolation on outbox_deliveries
  using (tenant_id = app_tenant_id()) with check (tenant_id = app_tenant_id());
revoke all on outbox_deliveries from public;
grant select, insert on outbox_deliveries to giving_app;

-- The "Stop this change" links (CONFIRM N1, N2): one random token per recipient of each
-- alert that carries one, stored only as a keyed MAC (the service key). It works without
-- signing in, once, while the change is open. Using it cancels the change
-- (church_change_stop).
create table stop_tokens (
  tenant_id uuid not null references tenants (id),
  id uuid not null default gen_random_uuid(),
  token_mac bytea not null check (length(token_mac) = 32),
  change_id uuid not null,
  recipient text not null
    check (recipient ~ '^(contact|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$'),
  created_at timestamptz not null,
  used_at timestamptz,
  primary key (tenant_id, id),
  unique (tenant_id, token_mac),
  foreign key (tenant_id, change_id) references church_changes (tenant_id, id)
);
comment on table stop_tokens is
  'The stop links in change alerts, as keyed MACs (web.routes.stop; migration 0012).';
create index stop_tokens_tenant_id on stop_tokens (tenant_id);
create index stop_tokens_change on stop_tokens (tenant_id, change_id);

-- A token is marked used once, only by church_change_stop; never deleted.
create function stop_tokens_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if tg_op <> 'UPDATE' or current_user <> 'giving_owner' or old.used_at is not null
       or new.used_at is null
       or (new.tenant_id, new.id, new.token_mac, new.change_id, new.recipient, new.created_at)
          is distinct from
          (old.tenant_id, old.id, old.token_mac, old.change_id, old.recipient, old.created_at)
    then
      raise exception 'a stop link is used once, by its own function' using errcode = '42501';
    end if;
    return new;
  end
  $$;
create trigger stop_tokens_guard before update or delete on stop_tokens
  for each row execute function stop_tokens_guard();
create trigger stop_tokens_no_truncate before truncate on stop_tokens
  for each statement execute function refuse_change();
alter table stop_tokens enable row level security;
alter table stop_tokens force row level security;
create policy tenant_isolation on stop_tokens
  using (tenant_id = app_tenant_id()) with check (tenant_id = app_tenant_id());
revoke all on stop_tokens from public;
grant select, insert on stop_tokens to giving_app;

-- The alerts that announce a change: those whose copies must all have been handed to the
-- mail sender before its wait starts.
create function church_change_alert_codes(p_kind text, p_approved boolean) returns text[]
  language sql immutable
  set search_path = pg_catalog, pg_temp
  as $$
    select case p_kind
      when 'processor_account' then
        case when p_approved then array['account_change_proposed', 'account_change_approved']
             else array['account_change_proposed'] end
      when 'contact_email' then
        case when p_approved then array['contact_change_proposed', 'contact_change_approved']
             else array['contact_change_proposed'] end
      else array['officer_removal_proposed'] end
  $$;

-- When every copy of every alert announcing the change was handed to the mail sender (the
-- latest such time), or null while any copy is still queued, was given up or cancelled, or
-- no copy went to the church's contact address. Only rows the sender recorded count
-- (outbox_deliveries): a row merely marked sent does not.
create function church_change_announced_at(p_id uuid) returns timestamptz
  language plpgsql stable
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    c record;
    code text;
    prefix text;
    latest timestamptz;
    t timestamptz;
  begin
    select * into c from public.church_changes ch
      where ch.tenant_id = public.app_tenant_id() and ch.id = p_id;
    if c.id is null then
      return null;
    end if;
    foreach code in array public.church_change_alert_codes(c.kind, c.approved_at is not null)
    loop
      prefix := 'officer_alert:' || code || ':' || p_id::text || ':';
      if not exists (
           select 1 from public.outbox_emails o join public.outbox_deliveries d
             on d.tenant_id = o.tenant_id and d.outbox_id = o.id
           where o.tenant_id = c.tenant_id and o.kind = 'officer_alert'
             and left(o.dedupe_key, length(prefix)) = prefix
             and right(o.dedupe_key, 8) = ':contact') then
        return null;
      end if;
      if exists (
           select 1 from public.outbox_emails o left join public.outbox_deliveries d
             on d.tenant_id = o.tenant_id and d.outbox_id = o.id
           where o.tenant_id = c.tenant_id and o.kind = 'officer_alert'
             and left(o.dedupe_key, length(prefix)) = prefix and d.outbox_id is null) then
        return null;
      end if;
      select max(d.sent_at) into t from public.outbox_emails o join public.outbox_deliveries d
        on d.tenant_id = o.tenant_id and d.outbox_id = o.id
      where o.tenant_id = c.tenant_id and o.kind = 'officer_alert'
        and left(o.dedupe_key, length(prefix)) = prefix;
      latest := greatest(latest, t);
    end loop;
    return latest;
  end
  $$;

-- When an open change may take effect, by the database's clock, or null while it cannot
-- (not yet approved, not yet announced, or held by another change):
--
-- * a new processor account: 72 hours after its alerts were delivered when an eligible
--   second officer approved it, 7 days when nobody could; at least 14 days when an officer
--   was removed within the 30 days before it was proposed (or since); never while a change
--   of the contact address is open, and not sooner than 30 days after the contact address
--   last changed;
-- * the contact address: 7 days after its alerts were delivered, approved or not;
-- * removing or disabling an officer: 24 hours after its alerts were delivered;
-- * a church's first account, a new key for the same account, and an officer's own leaving:
--   at once.
create function church_change_due_at(p_id uuid) returns timestamptz
  language plpgsql stable
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    c record;
    announced timestamptz;
    due timestamptz;
    contact_at timestamptz;
  begin
    select * into c from public.church_changes ch
      where ch.tenant_id = public.app_tenant_id() and ch.id = p_id;
    if c.id is null or c.status not in ('pending', 'approved') then
      return null;
    end if;
    if c.mode in ('first', 'same_account', 'self') then
      return c.effective_at;
    end if;
    if c.mode = 'two_officer' and c.status <> 'approved' then
      return null;
    end if;
    announced := public.church_change_announced_at(p_id);
    if announced is null then
      return null;
    end if;
    due := announced + case
      when c.kind = 'processor_account' and c.mode = 'two_officer' then interval '72 hours'
      when c.kind = 'officer_removal' then interval '24 hours'
      else interval '7 days' end;
    if c.kind = 'processor_account' then
      if exists (select 1 from public.church_changes o
                 where o.tenant_id = c.tenant_id and o.kind = 'contact_email'
                   and o.status in ('pending', 'approved')) then
        return null;
      end if;
      if exists (select 1 from public.church_changes o
                 where o.tenant_id = c.tenant_id and o.kind = 'officer_removal'
                   and o.status = 'applied'
                   and o.applied_at >= c.proposed_at - interval '30 days') then
        due := greatest(due, announced + interval '14 days');
      end if;
      select max(o.applied_at) into contact_at from public.church_changes o
        where o.tenant_id = c.tenant_id and o.kind = 'contact_email' and o.status = 'applied';
      if contact_at is not null then
        due := greatest(due, contact_at + interval '30 days');
      end if;
    end if;
    return greatest(due, c.effective_at);
  end
  $$;

-- Officers removed or disabled in the last 30 days (by a change, or by leaving): they are
-- still told of changes to where the money goes and to the contact address, with the stop
-- link (CONFIRM N2).
create function recently_removed_officers() returns setof uuid
  language sql stable
  set search_path = pg_catalog, public, pg_temp
  as $$
    select distinct c.subject_user from public.church_changes c
    where c.tenant_id = public.app_tenant_id() and c.kind = 'officer_removal'
      and c.status = 'applied' and c.applied_at >= public.db_now() - interval '30 days'
  $$;

-- Lapse what has passed its time: a change still waiting for its second officer after 7
-- days, and any change still open when it expires.
create or replace function church_changes_lapse(p_at timestamptz) returns void
  language sql
  set search_path = pg_catalog, public, pg_temp
  as $$
    update public.church_changes set status = 'lapsed'
      where tenant_id = public.app_tenant_id() and status in ('pending', 'approved')
        and mode in ('two_officer', 'wait') and expires_at <= public.db_now()
  $$;

-- Propose a change of the processor account or of the contact address (0009's function,
-- with the database's clock for every time it stores). An officer's removal is proposed
-- with church_change_propose_removal.
create or replace function church_change_propose(
  p_kind text, p_mode text, p_by uuid, p_actor_kind text, p_actor_id text,
  p_account uuid, p_contact_email text, p_at timestamptz
) returns uuid
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    church uuid := public.app_tenant_id();
    change_id uuid := gen_random_uuid();
    now_ timestamptz := public.db_now();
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
      raise exception 'no such kind of change here' using errcode = 'P0001';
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
                             when 'wait' then now_ + interval '7 days'
                             else now_ end;
    expires := case p_mode when 'two_officer' then now_ + interval '7 days'
                           when 'wait' then now_ + interval '90 days'
                           else now_ + interval '1 day' end;
    select a.seq into entry from public.append_audit(
      church, p_at, p_actor_kind, p_actor_id, 'change.proposed', 'church_change',
      change_id::text, null, null,
      public.audit_codes_json(array['change_id', 'kind', 'mode'],
                              array[change_id::text, p_kind, p_mode])
    ) a;
    insert into public.church_changes (tenant_id, id, seq, kind, mode, proposed_by, proposed_at,
                                       account_id, from_account_id, account_ref, payload,
                                       effective_at, expires_at)
      values (church, change_id, entry, p_kind, p_mode, p_by, now_, p_account, from_account,
              ref,
              case when p_kind = 'contact_email'
                   then jsonb_build_object('contact_email', p_contact_email)
                   else '{}'::jsonb end,
              effective, expires);
    return change_id;
  end
  $$;

-- Propose disabling another officer, or removing their officer role (CONFIRM N2): it takes
-- effect 24 hours after every officer (the one affected too) and the contact address were
-- told, and any officer may cancel it meanwhile. Writes change.proposed.
create function church_change_propose_removal(
  p_user uuid, p_removal text, p_by uuid, p_actor_kind text, p_actor_id text,
  p_at timestamptz
) returns uuid
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    church uuid := public.app_tenant_id();
    change_id uuid := gen_random_uuid();
    now_ timestamptz := public.db_now();
    entry bigint;
  begin
    if church is null then
      raise exception 'a change is made in the church''s own transaction' using errcode = '42501';
    end if;
    perform public.church_changes_lapse(p_at);
    if p_removal not in ('disable', 'remove_role') then
      raise exception 'an officer is disabled or loses the officer role' using errcode = 'P0001';
    end if;
    if not public.is_active_officer(p_by, p_at) or p_by = p_user then
      raise exception 'another active officer proposes an officer''s removal'
        using errcode = '42501';
    end if;
    if not exists (select 1 from public.user_roles r
                   where r.tenant_id = church and r.user_id = p_user and r.role = 'officer'
                     and r.effective_at <= greatest(p_at, now_)) then
      raise exception 'the user is not an officer' using errcode = 'P0002';
    end if;
    select a.seq into entry from public.append_audit(
      church, p_at, p_actor_kind, p_actor_id, 'change.proposed', 'church_change',
      change_id::text, null, null,
      public.audit_codes_json(array['change_id', 'kind', 'mode'],
                              array[change_id::text, 'officer_removal', 'wait'])
    ) a;
    insert into public.church_changes (tenant_id, id, seq, kind, mode, proposed_by, proposed_at,
                                       subject_user, removal, effective_at, expires_at)
      values (church, change_id, entry, 'officer_removal', 'wait', p_by, now_, p_user,
              p_removal, now_ + interval '24 hours', now_ + interval '90 days');
    return change_id;
  end
  $$;

-- Approve (an eligible second officer) or cancel (any active officer, until it takes
-- effect). An approval never applies anything at once any more: a processor account then
-- waits 72 hours and a contact address 7 days, both after the approval's alerts were
-- delivered (church_change_due_at).
create or replace function church_change_decide(
  p_id uuid, p_status text, p_by uuid, p_actor_kind text, p_actor_id text, p_at timestamptz
) returns bigint
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    church uuid := public.app_tenant_id();
    now_ timestamptz := public.db_now();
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
        set status = 'approved', approved_by = p_by, approved_at = now_,
            effective_at = now_ + case change.kind when 'processor_account'
                                      then interval '72 hours' else interval '7 days' end,
            expires_at = greatest(change.expires_at, now_ + interval '90 days')
        where tenant_id = church and id = p_id;
    elsif p_status = 'cancelled' then
      update public.church_changes
        set status = 'cancelled', cancelled_by = p_by, cancelled_at = now_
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

-- 0009's drop, with the database's clock.
create or replace function church_change_drop(p_id uuid, p_reason text, p_at timestamptz)
  returns bigint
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
    update public.church_changes set status = 'cancelled', cancelled_at = public.db_now()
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

-- Remove an officer inside a change (the caller holds the change's row): at least one other
-- active officer must remain.
create function officer_removal_do(p_user uuid, p_removal text, p_at timestamptz)
  returns void
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    church uuid := public.app_tenant_id();
  begin
    -- One removal at a time per church, so two officers leaving at once cannot leave none.
    perform pg_advisory_xact_lock(hashtextextended('giving.officer_removal:' || church::text, 0));
    perform 1 from public.users u where u.tenant_id = church and u.id = p_user for update;
    if not exists (select 1 from public.user_roles r
                   where r.tenant_id = church and r.user_id = p_user and r.role = 'officer') then
      raise exception 'the user is no longer an officer' using errcode = 'P0001';
    end if;
    if not exists (
         select 1 from public.user_roles r join public.users u
           on u.tenant_id = r.tenant_id and u.id = r.user_id
         where r.tenant_id = church and r.role = 'officer' and r.user_id <> p_user
           and r.effective_at <= public.db_now() and u.status = 'active') then
      raise exception 'a church always keeps at least one active officer' using errcode = 'P0001';
    end if;
    if p_removal = 'disable' then
      update public.users set status = 'disabled', updated_at = p_at
        where tenant_id = church and id = p_user;
    else
      delete from public.user_roles r
        where r.tenant_id = church and r.user_id = p_user and r.role = 'officer';
      perform public.append_audit(
        church, p_at, 'system', 'giving', 'role.removed', 'user', p_user::text, null, null,
        public.role_audit_data('officer', null));
    end if;
  end
  $$;

-- Make a change take effect once church_change_due_at says its time has come, by the
-- database's clock. The checks of church_change_propose are made again.
create or replace function church_change_apply(p_id uuid, p_at timestamptz) returns bigint
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    church uuid := public.app_tenant_id();
    now_ timestamptz := public.db_now();
    change record;
    due timestamptz;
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
               or (change.status = 'pending' and change.mode <> 'two_officer')) then
      raise exception 'only a change whose time has come takes effect' using errcode = 'P0001';
    end if;
    due := public.church_change_due_at(p_id);
    if due is null or due > now_ or change.expires_at <= now_ then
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
        set status = 'active', activated_at = coalesce(activated_at, now_), updated_at = p_at
        where tenant_id = church and id = change.account_id;
    elsif change.kind = 'contact_email' then
      update public.tenant_settings
        set profile = jsonb_set(profile, '{contact_email}', change.payload -> 'contact_email'),
            updated_at = p_at
        where tenant_id = church;
    else
      perform public.officer_removal_do(change.subject_user, change.removal, p_at);
    end if;
    update public.church_changes
      set status = 'applied', applied_at = now_, effective_at = least(due, now_)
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

-- An officer leaves, or gives up the officer role, themselves: at once (everyone is told
-- by the program), recorded as an applied change so the 30-day rules see it. The caller
-- names the officer as the actor; at least one other active officer must remain.
create function officer_self_removal(
  p_user uuid, p_removal text, p_actor_kind text, p_actor_id text, p_at timestamptz
) returns uuid
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    church uuid := public.app_tenant_id();
    change_id uuid := gen_random_uuid();
    now_ timestamptz := public.db_now();
    entry bigint;
  begin
    if church is null then
      raise exception 'a change is made in the church''s own transaction' using errcode = '42501';
    end if;
    if p_actor_kind <> 'user' or p_actor_id is distinct from p_user::text
       or p_removal not in ('disable', 'remove_role') then
      raise exception 'an officer removes only themselves here' using errcode = '42501';
    end if;
    if not exists (select 1 from public.user_roles r
                   where r.tenant_id = church and r.user_id = p_user and r.role = 'officer'
                     and r.effective_at <= greatest(p_at, now_)) then
      raise exception 'the user is not an officer' using errcode = 'P0002';
    end if;
    perform public.officer_removal_do(p_user, p_removal, p_at);
    select a.seq into entry from public.append_audit(
      church, p_at, p_actor_kind, p_actor_id, 'change.applied', 'church_change',
      change_id::text, null, null,
      public.audit_codes_json(array['change_id', 'kind', 'mode'],
                              array[change_id::text, 'officer_removal', 'self'])
    ) a;
    insert into public.church_changes (tenant_id, id, seq, kind, mode, proposed_by, proposed_at,
                                       subject_user, removal, status, effective_at, applied_at,
                                       expires_at)
      values (church, change_id, entry, 'officer_removal', 'self', p_user, now_, p_user,
              p_removal, 'applied', now_, now_, now_ + interval '1 day');
    return change_id;
  end
  $$;

-- A "Stop this change" link was used (CONFIRM N1, N2): the change it names is cancelled if
-- it is still open, and the token is used up. Returns the change's id, or null for a token
-- that is unknown, used, past its time, or whose change is no longer open (the caller gives
-- the same answer for all of these). Writes change.stopped.
create function church_change_stop(p_token_mac bytea, p_at timestamptz) returns uuid
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    church uuid := public.app_tenant_id();
    now_ timestamptz := public.db_now();
    token record;
    change record;
  begin
    if church is null then
      raise exception 'a change is stopped in the church''s own transaction'
        using errcode = '42501';
    end if;
    perform public.church_changes_lapse(p_at);
    select * into token from public.stop_tokens t
      where t.tenant_id = church and t.token_mac = p_token_mac for update;
    if token.id is null or token.used_at is not null
       or token.created_at < now_ - interval '90 days' then
      return null;
    end if;
    select * into change from public.church_changes c
      where c.tenant_id = church and c.id = token.change_id for update;
    if change.status not in ('pending', 'approved') then
      return null;
    end if;
    update public.stop_tokens set used_at = now_ where tenant_id = church and id = token.id;
    update public.church_changes set status = 'cancelled', cancelled_at = now_
      where tenant_id = church and id = change.id;
    perform public.append_audit(
      church, p_at, 'system', 'stop_link', 'change.stopped', 'church_change', change.id::text,
      null, null,
      public.audit_codes_json(array['by', 'change_id', 'kind'],
                              array[case when token.recipient = 'contact' then 'contact'
                                         else 'officer' end,
                                    change.id::text, change.kind]));
    return change.id;
  end
  $$;

-- A privacy change left to wait takes effect no sooner than 7 days by the database's clock
-- either (CONFIRM N11): its time is set from the later clock, and it is applied only once
-- the database's clock has reached it.
create function policy_proposals_clock_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if tg_op = 'INSERT' and new.mode = 'wait' then
      new.effective_at := greatest(new.effective_at, public.db_now() + interval '7 days');
      new.expires_at := greatest(new.expires_at, new.effective_at + interval '7 days');
    end if;
    if tg_op = 'UPDATE' and new.status = 'applied' and old.status <> 'applied'
       and old.effective_at > public.db_now() then
      raise exception 'only a waiting proposal whose time has come is applied'
        using errcode = 'P0001';
    end if;
    return new;
  end
  $$;
create trigger policy_proposals_clock_guard before insert or update on policy_proposals
  for each row execute function policy_proposals_clock_guard();

-- =======================================================================================
-- 4. An account is used for gifts only with the job's own MAC (CONFIRM N3 b)
-- =======================================================================================

-- One row each time a change makes an account active, with a MAC under the church's own
-- key over (church, account, processor account id, change, activation time). The provider
-- factory checks it every time it opens the account's key: an account made active by
-- writing the database (or by calling the change functions with made-up evidence) has no
-- MAC that checks and is never charged.
create table account_activations (
  tenant_id uuid not null references tenants (id),
  id uuid not null default gen_random_uuid(),
  account_id uuid not null,
  change_id uuid not null,
  account_ref text check (account_ref ~ '^[A-Za-z0-9_.:-]{1,200}$'),
  activated_at timestamptz not null,
  key_version integer not null check (key_version > 0),
  mac bytea not null check (length(mac) = 32),
  created_at timestamptz not null,
  primary key (tenant_id, id),
  unique (tenant_id, account_id, change_id),
  foreign key (tenant_id, account_id) references provider_accounts (tenant_id, id),
  foreign key (tenant_id, change_id) references church_changes (tenant_id, id)
);
comment on table account_activations is
  'The keyed MAC of each account activation (providers.activation; migration 0012).';
create index account_activations_tenant_id on account_activations (tenant_id);
create index account_activations_change on account_activations (tenant_id, change_id);
create trigger account_activations_append_only before update or delete on account_activations
  for each row execute function refuse_change();
create trigger account_activations_no_truncate before truncate on account_activations
  for each statement execute function refuse_change();
alter table account_activations enable row level security;
alter table account_activations force row level security;
create policy tenant_isolation on account_activations
  using (tenant_id = app_tenant_id()) with check (tenant_id = app_tenant_id());
revoke all on account_activations from public;
grant select, insert on account_activations to giving_app;

-- Accounts made active before this migration have no activation MAC; the factory accepts
-- these (and only these) by this list, which only a migration writes.
create table accounts_before_0012 (
  tenant_id uuid not null references tenants (id),
  account_id uuid not null,
  account_ref text,
  primary key (tenant_id, account_id),
  foreign key (tenant_id, account_id) references provider_accounts (tenant_id, id)
);
comment on table accounts_before_0012 is
  'Accounts already in use when migration 0012 ran (providers.factory). Written only here.';
insert into accounts_before_0012 (tenant_id, account_id, account_ref)
  select tenant_id, id, account_ref from provider_accounts where activated_at is not null;
alter table accounts_before_0012 enable row level security;
alter table accounts_before_0012 force row level security;
create policy tenant_isolation on accounts_before_0012
  using (tenant_id = app_tenant_id()) with check (tenant_id = app_tenant_id());
revoke all on accounts_before_0012 from public;
grant select on accounts_before_0012 to giving_app;

-- =======================================================================================
-- 5. The record's newest entry, sealed (CONFIRM N4)
-- =======================================================================================

-- One row per church: the newest entry the program wrote, its hash and how many entries
-- carry a MAC, under a MAC of the church's audit key. Updated with every entry the program
-- writes. A record cut from the end, or a MAC removed, no longer matches it; the anchor
-- itself cannot be rewritten without the key vault.
create table audit_anchors (
  tenant_id uuid primary key references tenants (id),
  seq bigint not null check (seq > 0),
  entry_hash bytea not null check (length(entry_hash) = 32),
  mac_count bigint not null check (mac_count > 0),
  key_version integer not null check (key_version > 0),
  mac bytea not null check (length(mac) = 32),
  updated_at timestamptz not null
);
comment on table audit_anchors is
  'The newest MACed audit entry of each church, under the audit key (audit.macs; 0012).';

create function audit_anchors_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if tg_op = 'DELETE' or new.tenant_id <> old.tenant_id or new.seq < old.seq
       or new.mac_count < old.mac_count then
      raise exception 'a church''s record anchor only moves forward' using errcode = 'P0001';
    end if;
    return new;
  end
  $$;
create trigger audit_anchors_guard before update or delete on audit_anchors
  for each row execute function audit_anchors_guard();
create trigger audit_anchors_no_truncate before truncate on audit_anchors
  for each statement execute function refuse_change();
alter table audit_anchors enable row level security;
alter table audit_anchors force row level security;
create policy tenant_isolation on audit_anchors
  using (tenant_id = app_tenant_id()) with check (tenant_id = app_tenant_id());
revoke all on audit_anchors from public;
grant select, insert, update on audit_anchors to giving_app;

-- The first entry of each church existing now that is under the anchor rules: entries
-- before it were written by an older program, some without a MAC. A church made later has
-- no row (all its entries are under the rules).
create table audit_rules_from (
  tenant_id uuid primary key references tenants (id),
  from_seq bigint not null check (from_seq > 0)
);
comment on table audit_rules_from is
  'Where each church''s record starts to need MACs and an anchor (migration 0012 only).';
insert into audit_rules_from (tenant_id, from_seq)
  select t.id, coalesce((select max(a.seq) from audit_log a where a.tenant_id = t.id), 0) + 1
  from tenants t;
alter table audit_rules_from enable row level security;
alter table audit_rules_from force row level security;
create policy tenant_isolation on audit_rules_from
  using (tenant_id = app_tenant_id()) with check (tenant_id = app_tenant_id());
revoke all on audit_rules_from from public;
grant select on audit_rules_from to giving_app;

-- =======================================================================================
-- Grants
-- =======================================================================================

revoke all on function db_now(), officers_related(uuid, uuid, timestamptz),
  officer_removal_do(uuid, text, timestamptz),
  church_change_alert_codes(text, boolean), church_change_announced_at(uuid),
  church_change_due_at(uuid), recently_removed_officers(),
  church_change_propose_removal(uuid, text, uuid, text, text, timestamptz),
  officer_self_removal(uuid, text, text, text, timestamptz),
  church_change_stop(bytea, timestamptz),
  outbox_deliveries_guard(), stop_tokens_guard(), policy_proposals_clock_guard(),
  audit_anchors_guard()
  from public;
grant execute on function db_now(), officers_related(uuid, uuid, timestamptz),
  church_change_announced_at(uuid), church_change_due_at(uuid), recently_removed_officers(),
  church_change_alert_codes(text, boolean),
  church_change_propose_removal(uuid, text, uuid, text, text, timestamptz),
  officer_self_removal(uuid, text, text, text, timestamptz),
  church_change_stop(bytea, timestamptz),
  outbox_deliveries_guard(), stop_tokens_guard(), policy_proposals_clock_guard(),
  audit_anchors_guard()
  to giving_app;
