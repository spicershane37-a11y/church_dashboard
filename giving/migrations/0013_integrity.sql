-- SPDX-License-Identifier: AGPL-3.0-or-later
--
-- Migration 0013: every fact security depends on is authenticated at its origin
-- (giving/docs/build-notes/hardening/CONFIRM-2.md, fix-integrity.md). 0001 to 0012 are
-- frozen; this file adds columns, tables and rules.
--
-- The threat: someone with the program's database login (giving_app), or the database's
-- owner or superuser, but not the master keys. They can write rows; they cannot make the
-- keyed MACs (vault.integrity.row_mac) the program now writes beside every row a security
-- decision depends on, and checks every time it uses one. A row whose MAC does not check is
-- refused, recorded (integrity_events) and alerted.
--
-- Not safe while the previous program is still running: sessions, sign-in links and stop
-- links made before it carry no row MAC and stop working (people sign in again; a change
-- still open can be stopped on the screens, and new alerts carry new links). After
-- migrating, run `giving upgrade-integrity` once, with the master keys, before starting the
-- program: it gives the rows that exist now their MACs (trusting the database as it stands
-- at that moment; fix-integrity.md, "Migration 0013").

-- =======================================================================================
-- 1. Row MACs: one column per protected table (37 bytes: format, key version, MAC)
-- =======================================================================================

create function row_mac_shape(mac bytea) returns boolean
  language sql immutable parallel safe
  set search_path = pg_catalog, pg_temp
  as $$ select mac is null or (length(mac) = 37 and get_byte(mac, 0) = 2) $$;
revoke all on function row_mac_shape(bytea) from public;
grant execute on function row_mac_shape(bytea) to giving_app;

alter table sessions add column row_mac bytea check (row_mac_shape(row_mac));
alter table login_tokens add column row_mac bytea check (row_mac_shape(row_mac));
alter table stop_tokens add column row_mac bytea check (row_mac_shape(row_mac));
alter table users add column row_mac bytea check (row_mac_shape(row_mac));
alter table user_roles add column row_mac bytea check (row_mac_shape(row_mac));
alter table outbox_emails add column row_mac bytea check (row_mac_shape(row_mac));
alter table outbox_deliveries add column row_mac bytea check (row_mac_shape(row_mac));
alter table outbox_deliveries alter column key_version drop not null;
alter table outbox_deliveries alter column mac drop not null;
alter table account_activations add column row_mac bytea check (row_mac_shape(row_mac));
alter table account_activations alter column key_version drop not null;
alter table account_activations alter column mac drop not null;
alter table audit_anchors add column row_mac bytea check (row_mac_shape(row_mac));
alter table audit_anchors alter column key_version drop not null;
alter table audit_anchors alter column mac drop not null;

-- The contact address, and the change that set it (null: set when the church was made).
alter table tenant_settings add column contact_change uuid;
alter table tenant_settings add column contact_mac bytea check (row_mac_shape(contact_mac));

-- A change and each step of it: who proposed it, in which session, and who had to be told
-- then (the officers and the contact address at that moment); who approved it, in which
-- session; that it took effect.
alter table church_changes add column proposed_session uuid;
alter table church_changes add column recipients text check (length(recipients) <= 20000);
alter table church_changes add column proposal_mac bytea check (row_mac_shape(proposal_mac));
alter table church_changes add column approved_session uuid;
alter table church_changes add column approval_mac bytea check (row_mac_shape(approval_mac));
alter table church_changes add column applied_mac bytea check (row_mac_shape(applied_mac));

-- The program's login writes the MAC column of rows it writes itself; a row the database's
-- own functions write gets its MAC once, through a function, never changed after.
grant update (row_mac) on users to giving_app;
grant update (row_mac) on sessions to giving_app;
grant update (contact_change, contact_mac) on tenant_settings to giving_app;
grant update (row_mac) on outbox_emails to giving_app;

-- A MAC column of these tables is set once, from empty, and nothing else changes with it.
create function row_mac_set_once() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if old.row_mac is null and new.row_mac is not null
       and to_jsonb(new) - 'row_mac' = to_jsonb(old) - 'row_mac' then
      return new;
    end if;
    raise exception 'a row''s MAC is written once' using errcode = '42501';
  end
  $$;
revoke all on function row_mac_set_once() from public;
grant execute on function row_mac_set_once() to giving_app;

-- 0012's append-only guards stay for every other change; the MAC is the one thing added.
drop trigger outbox_deliveries_append_only on outbox_deliveries;
create trigger outbox_deliveries_append_only before delete on outbox_deliveries
  for each row execute function refuse_change();
create trigger outbox_deliveries_mac_once before update on outbox_deliveries
  for each row execute function row_mac_set_once();
grant update (row_mac) on outbox_deliveries to giving_app;
drop trigger account_activations_append_only on account_activations;
create trigger account_activations_append_only before delete on account_activations
  for each row execute function refuse_change();
create trigger account_activations_mac_once before update on account_activations
  for each row execute function row_mac_set_once();
grant update (row_mac) on account_activations to giving_app;

-- stop_tokens: 0012's guard, and the MAC set once by the program.
create or replace function stop_tokens_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if tg_op = 'UPDATE' and old.row_mac is null and new.row_mac is not null
       and to_jsonb(new) - 'row_mac' = to_jsonb(old) - 'row_mac' then
      return new;
    end if;
    if tg_op <> 'UPDATE' or current_user <> 'giving_owner' or old.used_at is not null
       or new.used_at is null
       or (new.tenant_id, new.id, new.token_mac, new.change_id, new.recipient, new.created_at,
           new.row_mac)
          is distinct from
          (old.tenant_id, old.id, old.token_mac, old.change_id, old.recipient, old.created_at,
           old.row_mac)
    then
      raise exception 'a stop link is used once, by its own function' using errcode = '42501';
    end if;
    return new;
  end
  $$;
grant update (row_mac) on stop_tokens to giving_app;

-- =======================================================================================
-- 2. Rows that failed their check (giving.integrity.events)
-- =======================================================================================

-- One row per protected row found failing its MAC: by table and key only (no value). The
-- program refuses the row, records it here once and alerts every officer and the contact
-- address. Append-only.
create table integrity_events (
  tenant_id uuid not null references tenants (id),
  id uuid not null,
  ref text not null check (ref ~ '^[a-z_]+\.[0-9a-f/a-z_-]{1,60}$'),
  purpose text not null check (purpose ~ '^[a-z_.]{1,40}$'),
  seen_at timestamptz not null,
  row_mac bytea check (row_mac_shape(row_mac)),
  primary key (tenant_id, id),
  unique (tenant_id, ref)
);
comment on table integrity_events is
  'Protected rows that failed their MAC (giving.integrity.events; migration 0013).';
create index integrity_events_tenant_id on integrity_events (tenant_id);
create trigger integrity_events_append_only before update or delete on integrity_events
  for each row execute function refuse_change();
create trigger integrity_events_no_truncate before truncate on integrity_events
  for each statement execute function refuse_change();
alter table integrity_events enable row level security;
alter table integrity_events force row level security;
create policy tenant_isolation on integrity_events
  using (tenant_id = app_tenant_id()) with check (tenant_id = app_tenant_id());
revoke all on integrity_events from public;
grant select, insert on integrity_events to giving_app;

-- =======================================================================================
-- 3. Roles: the MAC of each role row; a new officer's start on the database's clock
-- =======================================================================================

-- The program writes the MAC of a role row role_grant just wrote, in the same transaction
-- (authz.roles). Once only; the program's login has no other write on user_roles.
create function user_role_seal(p_user uuid, p_role text, p_mac bytea) returns void
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    update public.user_roles set row_mac = p_mac
      where tenant_id = public.app_tenant_id() and user_id = p_user and role = p_role
        and row_mac is null;
    if not found then
      raise exception 'a role''s MAC is written once' using errcode = '42501';
    end if;
  end
  $$;
revoke all on function user_role_seal(uuid, text, bytea) from public;
grant execute on function user_role_seal(uuid, text, bytea) to giving_app;

-- 0012's role_grant, with one change (CONFIRM-2 X5): an officer who waits gets their start
-- from the database's own clock, 24 hours (72 for the operator's) after the later of the
-- program's time and the database's; the program sends none (null) and the function never
-- refuses a start for being a moment too early. Before, the program sent "its time plus 24
-- hours", read when the request began, and the database, reading its clock later, refused
-- every officer an officer invited.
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
    effective timestamptz := coalesce(p_effective_at, p_at);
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
        effective := greatest(effective, clock + interval '72 hours');
      else
        if not public.is_active_officer(p_granted_by, p_at) or p_granted_by = p_user then
          raise exception 'an officer is made by another active officer' using errcode = '42501';
        end if;
        effective := greatest(effective, clock + interval '24 hours');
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
      values (public.app_tenant_id(), p_user, p_role, p_at, p_granted_by, effective);
    select a.seq into entry from public.append_audit(
      public.app_tenant_id(), p_at, p_actor_kind, p_actor_id, 'role.granted', 'user',
      p_user::text, null, null,
      public.role_audit_data(p_role, case when effective > p_at then effective end)
    ) a;
    return entry;
  end
  $$;

-- =======================================================================================
-- 4. Sealed values bound to their row (vault.sealing; format 2)
-- =======================================================================================

-- A sealed value's format byte is now 1 (sealed before this migration, bound to the church
-- and purpose only) or 2 (bound to its table, column and row too). The key version is read
-- the same way from both.
create or replace function sealed_key_version(sealed bytea) returns integer
  language sql immutable parallel safe
  as $$
    select case when length(sealed) >= 1 + 4 + 12 + 16 and get_byte(sealed, 0) in (1, 2)
           then ('x' || encode(substring(sealed from 2 for 4), 'hex'))::bit(32)::integer end
  $$;

-- A stored value may also be replaced by the same value re-sealed bound to its row (format
-- 1 to format 2) under the current key. The database cannot read either; the program
-- opens a format-2 value only in its own row and column, so a value put there any other way
-- does not open.
create or replace function sealed_value_upgrade(tenant uuid, old_value bytea, new_value bytea)
  returns boolean
  language sql stable
  set search_path = pg_catalog, public, pg_temp
  as $$
    select old_value is not null and new_value is not null
       and public.sealed_key_version(old_value) is not null
       and (public.sealed_key_version(new_value) > public.sealed_key_version(old_value)
            or (get_byte(old_value, 0) = 1 and get_byte(new_value, 0) = 2
                and public.sealed_key_version(new_value)
                    >= public.sealed_key_version(old_value)))
       and public.sealed_key_version(new_value) = (
         select max(k.version) from public.tenant_keys k
         where k.tenant_id = tenant and k.kind = 'seal')
  $$;

-- Every value sealed before this migration, where it was and the SHA-256 of its exact
-- bytes. Written only here: a format-1 value opens only in the row and column listed for
-- it, with the same bytes, so copying one to another row (CONFIRM-2 X2) gets nothing.
create table sealed_before_0013 (
  tenant_id uuid not null references tenants (id),
  tbl text not null,
  col text not null,
  row_ref text not null,
  digest bytea not null,
  primary key (tenant_id, tbl, col, row_ref)
);
comment on table sealed_before_0013 is
  'Format-1 sealed values as migration 0013 found them (vault.sealing). Written only here.';
-- (Row security binds the owner too: each church's rows are read with that church set.)
do $$
declare
  c record;
  t uuid;
begin
  for t in select id from tenants loop
  perform set_config('app.tenant_id', t::text, true);
  for c in select * from (values
      ('provider_accounts', 'key_sealed', 'id'), ('provider_accounts', 'webhook_secret_sealed', 'id'),
      ('givers', 'identity_sealed', 'id'), ('payment_methods', 'bank_name_sealed', 'id'),
      ('authorizations', 'text_sealed', 'id'), ('users', 'identity_sealed', 'id'),
      ('users', 'totp_secret_sealed', 'id'), ('audit_log', 'reason_sealed', 'seq'),
      ('outbox_emails', 'recipient_sealed', 'id'), ('outbox_emails', 'params_sealed', 'id'),
      ('statements', 'content_sealed', 'id'), ('payout_lines', 'ack_note_sealed', 'id'),
      ('payout_status_changes', 'ack_note_sealed', 'id')) as v(tbl, col, pk)
  loop
    execute format(
      'insert into sealed_before_0013 (tenant_id, tbl, col, row_ref, digest)'
      ' select tenant_id, %L, %L, %I::text, sha256(%I) from %I where %I is not null',
      c.tbl, c.col, c.pk, c.col, c.tbl, c.col);
  end loop;
  end loop;
  perform set_config('app.tenant_id', '', true);
end
$$;
create index sealed_before_0013_tenant_id on sealed_before_0013 (tenant_id);
alter table sealed_before_0013 enable row level security;
alter table sealed_before_0013 force row level security;
create policy tenant_isolation on sealed_before_0013
  using (tenant_id = app_tenant_id()) with check (tenant_id = app_tenant_id());
revoke all on sealed_before_0013 from public;
grant select on sealed_before_0013 to giving_app;

-- =======================================================================================
-- 5. Changes: each step's MAC; another officer's reset is a change (X3); the contact
--    address's stop pauses, and three of them on an approved change hold it 30 days (X7)
-- =======================================================================================

alter table church_changes add column stopped_by text check (stopped_by in ('contact', 'officer'));
alter table church_changes add column override_from timestamptz;
alter table church_changes drop constraint church_changes_kind_check;
alter table church_changes add constraint church_changes_kind_check
  check (kind in ('processor_account', 'contact_email', 'officer_removal', 'officer_reset'));
alter table church_changes drop constraint church_changes_removal_check;
alter table church_changes add constraint church_changes_removal_check
  check (removal in ('disable', 'remove_role', 'reset'));
alter table church_changes drop constraint church_changes_modes_by_kind;
alter table church_changes add constraint church_changes_modes_by_kind
  check ((kind <> 'contact_email' or mode in ('two_officer', 'wait'))
         and (kind <> 'officer_removal' or mode in ('wait', 'self'))
         and (kind <> 'officer_reset' or mode = 'wait')
         and (mode <> 'self' or kind = 'officer_removal'));
alter table church_changes drop constraint church_changes_removal_names_user;
alter table church_changes add constraint church_changes_removal_names_user
  check ((kind in ('officer_removal', 'officer_reset'))
         = (subject_user is not null and removal is not null)
         and (kind <> 'officer_reset' or removal = 'reset')
         and (kind <> 'officer_removal' or removal <> 'reset'));

alter table stop_tokens drop constraint stop_tokens_recipient_check;
alter table stop_tokens add constraint stop_tokens_recipient_check
  check (recipient ~ '^(contact|contactp|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$');

-- The MAC of one step of a change (giving.integrity.changes), written once by the program in
-- the transaction that made the step: 'proposed' with the session and who had to be told,
-- 'approved' with the session, 'applied'.
create function church_change_seal(
  p_id uuid, p_step text, p_session uuid, p_recipients text, p_mac bytea
) returns void
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if p_step = 'proposed' then
      update public.church_changes
        set proposed_session = p_session, recipients = p_recipients, proposal_mac = p_mac
        where tenant_id = public.app_tenant_id() and id = p_id and proposal_mac is null;
    elsif p_step = 'approved' then
      update public.church_changes set approved_session = p_session, approval_mac = p_mac
        where tenant_id = public.app_tenant_id() and id = p_id and approval_mac is null
          and approved_by is not null;
    else
      update public.church_changes set applied_mac = p_mac
        where tenant_id = public.app_tenant_id() and id = p_id and applied_mac is null
          and status = 'applied' and p_step = 'applied';
    end if;
    if not found then
      raise exception 'a change''s step is sealed once' using errcode = '42501';
    end if;
  end
  $$;
revoke all on function church_change_seal(uuid, text, uuid, text, bytea) from public;
grant execute on function church_change_seal(uuid, text, uuid, text, bytea) to giving_app;

-- 0012's codes, and: an officer's reset (X3); a change held after three stops from the
-- contact address announces that too (X7).
create or replace function church_change_alert_codes(p_kind text, p_approved boolean) returns text[]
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
      when 'officer_reset' then array['officer_reset_proposed']
      else array['officer_removal_proposed'] end
  $$;

-- When every copy of the change's alerts that is not cancelled had a delivery recorded, and
-- one copy for the contact address did (null otherwise). Since migration 0013 the program
-- counts the wait itself, recipient by recipient, from deliveries whose MACs check
-- (tenancy.changes); this is the database's own, coarser check, which must agree too. A
-- copy the sender refused (a row the program did not queue) is cancelled and does not count.
-- The recipient is the key's fifth part, before any '.' (a copy queued again).
create or replace function church_change_announced_at(p_id uuid) returns timestamptz
  language plpgsql stable
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    c record;
    code text;
    prefix text;
    latest timestamptz;
    t timestamptz;
    codes text[];
  begin
    select * into c from public.church_changes ch
      where ch.tenant_id = public.app_tenant_id() and ch.id = p_id;
    if c.id is null then
      return null;
    end if;
    codes := public.church_change_alert_codes(c.kind, c.approved_at is not null);
    if c.override_from is not null then
      codes := codes || array['change_overriding_stops'];
    end if;
    foreach code in array codes loop
      prefix := 'officer_alert:' || code || ':' || p_id::text || ':';
      if not exists (
           select 1 from public.outbox_emails o join public.outbox_deliveries d
             on d.tenant_id = o.tenant_id and d.outbox_id = o.id
           where o.tenant_id = c.tenant_id and o.kind = 'officer_alert'
             and left(o.dedupe_key, length(prefix)) = prefix
             and split_part(split_part(o.dedupe_key, ':', 5), '.', 1) = 'contact') then
        return null;
      end if;
      if code = 'change_overriding_stops' then
        -- Sent every week: counted from the first week's copies, delivered.
        select min(d.sent_at) into t from public.outbox_emails o
          join public.outbox_deliveries d on d.tenant_id = o.tenant_id and d.outbox_id = o.id
        where o.tenant_id = c.tenant_id and o.kind = 'officer_alert'
          and left(o.dedupe_key, length(prefix)) = prefix;
        latest := greatest(latest, t);
        continue;
      end if;
      if exists (
           select 1 from public.outbox_emails o left join public.outbox_deliveries d
             on d.tenant_id = o.tenant_id and d.outbox_id = o.id
           where o.tenant_id = c.tenant_id and o.kind = 'officer_alert'
             and left(o.dedupe_key, length(prefix)) = prefix and o.status <> 'cancelled'
             and d.outbox_id is null) then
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

-- 0012's due time, and: an officer's reset waits 24 hours like a removal and counts like one
-- for the 14-day rule (X3); a change held after the contact address's third stop takes
-- effect no sooner than 30 days after that was announced (X7).
create or replace function church_change_due_at(p_id uuid) returns timestamptz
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
      when c.kind in ('officer_removal', 'officer_reset') then interval '24 hours'
      else interval '7 days' end;
    if c.override_from is not null then
      due := greatest(due, announced + interval '30 days');
    end if;
    if c.kind = 'processor_account' then
      if exists (select 1 from public.church_changes o
                 where o.tenant_id = c.tenant_id and o.kind = 'contact_email'
                   and o.status in ('pending', 'approved')) then
        return null;
      end if;
      if exists (select 1 from public.church_changes o
                 where o.tenant_id = c.tenant_id and o.kind in ('officer_removal', 'officer_reset')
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

-- Officers removed, disabled or reset by a change in the last 30 days (0012's, with resets).
create or replace function recently_removed_officers() returns setof uuid
  language sql stable
  set search_path = pg_catalog, public, pg_temp
  as $$
    select distinct c.subject_user from public.church_changes c
    where c.tenant_id = public.app_tenant_id()
      and c.kind in ('officer_removal', 'officer_reset')
      and c.status = 'applied' and c.applied_at >= public.db_now() - interval '30 days'
  $$;

-- Propose resetting another officer's authenticator (CONFIRM-2 X3): like a removal, it
-- takes effect 24 hours after everyone (the officer too) and the contact address were told,
-- and anyone can stop it. Writes change.proposed.
create function church_change_propose_reset(
  p_user uuid, p_by uuid, p_actor_kind text, p_actor_id text, p_at timestamptz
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
    if not public.is_active_officer(p_by, p_at) or p_by = p_user then
      raise exception 'another active officer proposes an officer''s reset' using errcode = '42501';
    end if;
    if not exists (select 1 from public.user_roles r join public.users u
                     on u.tenant_id = r.tenant_id and u.id = r.user_id
                   where r.tenant_id = church and r.user_id = p_user and r.role = 'officer'
                     and r.effective_at <= greatest(p_at, now_) and u.status <> 'disabled') then
      raise exception 'the user is not an officer' using errcode = 'P0002';
    end if;
    select a.seq into entry from public.append_audit(
      church, p_at, p_actor_kind, p_actor_id, 'change.proposed', 'church_change',
      change_id::text, null, null,
      public.audit_codes_json(array['change_id', 'kind', 'mode'],
                              array[change_id::text, 'officer_reset', 'wait'])
    ) a;
    insert into public.church_changes (tenant_id, id, seq, kind, mode, proposed_by, proposed_at,
                                       subject_user, removal, effective_at, expires_at)
      values (church, change_id, entry, 'officer_reset', 'wait', p_by, now_, p_user, 'reset',
              now_ + interval '24 hours', now_ + interval '90 days');
    return change_id;
  end
  $$;
revoke all on function church_change_propose_reset(uuid, uuid, text, text, timestamptz)
  from public;
grant execute on function church_change_propose_reset(uuid, uuid, text, text, timestamptz)
  to giving_app;

-- 0012's officer removal, and a reset: back to invited with no authenticator (the program
-- ends the officer's sessions and links in the same transaction). A reset officer keeps the
-- officer role and is still told of every change.
create or replace function officer_removal_do(p_user uuid, p_removal text, p_at timestamptz)
  returns void
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    church uuid := public.app_tenant_id();
  begin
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
    elsif p_removal = 'reset' then
      update public.users set status = 'invited', totp_secret_sealed = null, totp_failures = 0,
          totp_locked_until = null, updated_at = p_at
        where tenant_id = church and id = p_user and status <> 'disabled';
    else
      delete from public.user_roles r
        where r.tenant_id = church and r.user_id = p_user and r.role = 'officer';
      perform public.append_audit(
        church, p_at, 'system', 'giving', 'role.removed', 'user', p_user::text, null, null,
        public.role_audit_data('officer', null));
    end if;
  end
  $$;

-- A "Stop this change" link was used (0012's, CONFIRM-2 X7). From an officer (or former
-- officer): the change is cancelled. From the contact address: the change is cancelled
-- too, which pauses it (the officers may propose it again), unless it is the third time the
-- same change (same kind, same new account, address or officer) was approved by an eligible
-- second officer and then stopped from the contact address within 180 days: then it is
-- not cancelled but held, and takes effect no sooner than 30 days after everyone was told
-- (church_change_due_at), with an alert every week. A held change is still cancelled by an
-- officer's link or on the screens. Returns the change's id (or null, as in 0012).
create or replace function church_change_stop(p_token_mac bytea, p_at timestamptz) returns uuid
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    church uuid := public.app_tenant_id();
    now_ timestamptz := public.db_now();
    token record;
    change record;
    by_contact boolean;
    before integer;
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
    by_contact := token.recipient in ('contact', 'contactp');
    if by_contact and change.override_from is not null then
      return null;
    end if;
    update public.stop_tokens set used_at = now_ where tenant_id = church and id = token.id;
    if by_contact and change.status = 'approved' then
      select count(*) into before from public.church_changes o
        where o.tenant_id = church and o.kind = change.kind and o.id <> change.id
          and o.status = 'cancelled' and o.stopped_by = 'contact' and o.approved_by is not null
          and o.cancelled_at >= now_ - interval '180 days'
          and o.account_ref is not distinct from change.account_ref
          and o.payload is not distinct from change.payload
          and o.subject_user is not distinct from change.subject_user;
      if before >= 2 then
        update public.church_changes set override_from = now_
          where tenant_id = church and id = change.id;
        perform public.append_audit(
          church, p_at, 'system', 'stop_link', 'change.stopped', 'church_change',
          change.id::text, null, null,
          public.audit_codes_json(array['by', 'change_id', 'kind', 'held'],
                                  array['contact', change.id::text, change.kind, 'yes']));
        return change.id;
      end if;
    end if;
    update public.church_changes
      set status = 'cancelled', cancelled_at = now_,
          stopped_by = case when by_contact then 'contact' else 'officer' end
      where tenant_id = church and id = change.id;
    perform public.append_audit(
      church, p_at, 'system', 'stop_link', 'change.stopped', 'church_change', change.id::text,
      null, null,
      public.audit_codes_json(array['by', 'change_id', 'kind'],
                              array[case when by_contact then 'contact' else 'officer' end,
                                    change.id::text, change.kind]));
    return change.id;
  end
  $$;

-- =======================================================================================
-- 6. Every entry of the record carries the program's MAC (CONFIRM-2 X6)
-- =======================================================================================

-- From each church's next entry on, every entry must carry a MAC, those the database's own
-- functions write too: the program takes the church's audit lock before calling such a
-- function and MACs that call's entries in the same transaction
-- (audit.sealing_database_entries). An entry written by calling append_audit or a change
-- function directly has none, and verify-audit, the daily check and the change-applying job
-- refuse the record (fix-integrity item 8). A church made later has no row: all its entries.
create table audit_all_macs_from (
  tenant_id uuid primary key references tenants (id),
  from_seq bigint not null check (from_seq > 0)
);
comment on table audit_all_macs_from is
  'Where each church''s record starts to need a MAC on every entry (migration 0013 only).';
do $$
declare
  t uuid;
begin
  for t in select id from tenants loop
    perform set_config('app.tenant_id', t::text, true);
    insert into audit_all_macs_from (tenant_id, from_seq)
      select t, coalesce((select max(a.seq) from audit_log a where a.tenant_id = t), 0) + 1;
  end loop;
  perform set_config('app.tenant_id', '', true);
end
$$;
alter table audit_all_macs_from enable row level security;
alter table audit_all_macs_from force row level security;
create policy tenant_isolation on audit_all_macs_from
  using (tenant_id = app_tenant_id()) with check (tenant_id = app_tenant_id());
revoke all on audit_all_macs_from from public;
grant select on audit_all_macs_from to giving_app;
