-- SPDX-License-Identifier: AGPL-3.0-or-later
--
-- Migration 0016: each church's protected state as one signed set (fix-integrity-2.md items
-- 5 and CONFIRM-3 Y1 to Y4). 0001 to 0015 are frozen.
--
-- A row MAC shows that a row the program wrote is unchanged; it cannot show that a row is
-- missing (a deleted officer role, a deleted newer contact change) or that a complete older
-- row was put back (a disabled officer's earlier status, a lapsed change revived, the account
-- a church moved away from). So the program keeps, per church, a manifest of that state:
-- every user's status, every role, the contact address and the change that set it, the
-- privacy policy, the account gifts go to, every change and policy proposal with its state.
-- It carries a version that only moves forward and a MAC over the version and the content,
-- written by the program in the same transaction as every change it makes to that state
-- (integrity.manifest). Before each security decision the program compares the rows with the
-- manifest; any difference holds changes and giving and is alerted to the officers and the
-- contact address as the last manifest whose MAC checks names them.
--
-- What it cannot show (stated in security-model.md): the owner putting back the church's
-- whole protected state together with an older manifest, all consistent. Only the weekly
-- digest, kept off the server, shows that (it carries the manifest's version and
-- fingerprint; `verify-audit --expect-manifest`).

create table church_manifests (
  tenant_id uuid primary key references tenants (id),
  version bigint not null check (version > 0),
  content text not null check (length(content) <= 2000000),
  updated_at timestamptz not null,
  row_mac bytea not null check (row_mac_shape(row_mac))
);
comment on table church_manifests is
  'Each church''s protected state, signed (integrity.manifest; migration 0016).';

create function church_manifests_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if tg_op = 'DELETE' or new.tenant_id <> old.tenant_id or new.version <> old.version + 1 then
      raise exception 'a church''s manifest only moves forward, one version at a time'
        using errcode = 'P0001';
    end if;
    return new;
  end
  $$;
create trigger church_manifests_guard before update or delete on church_manifests
  for each row execute function church_manifests_guard();
create trigger church_manifests_no_truncate before truncate on church_manifests
  for each statement execute function refuse_change();
alter table church_manifests enable row level security;
alter table church_manifests force row level security;
create policy tenant_isolation on church_manifests
  using (tenant_id = app_tenant_id()) with check (tenant_id = app_tenant_id());
revoke all on church_manifests from public;
grant select, insert, update on church_manifests to giving_app;
revoke all on function church_manifests_guard() from public;
grant execute on function church_manifests_guard() to giving_app;


-- =======================================================================================
-- The contact address's stop holds a change only on signed inputs (CONFIRM-3 Y5)
-- =======================================================================================

-- As 0013's, with p_may_hold: the program passes true only when the church's manifest (which
-- signs every change's state, its stops and whether it is held) matches the rows. Otherwise
-- the contact address's stop cancels the change, whatever override_from or earlier rows say.
create function church_change_stop(p_token_mac bytea, p_at timestamptz, p_may_hold boolean)
  returns uuid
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
    if by_contact and change.override_from is not null and p_may_hold then
      return null;
    end if;
    update public.stop_tokens set used_at = now_ where tenant_id = church and id = token.id;
    if by_contact and change.status = 'approved' and p_may_hold then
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
revoke all on function church_change_stop(bytea, timestamptz, boolean) from public;
grant execute on function church_change_stop(bytea, timestamptz, boolean) to giving_app;

-- =======================================================================================
-- Recovering a church whose manifest no longer matches (CONFIRM-3 Y9)
-- =======================================================================================

-- The operator's request, with the master keys, to accept the church's rows as they stand
-- (`giving recover-integrity`): every officer and the contact address are told at once; the
-- second run, at least 72 hours later by both clocks, cancels every open change and signs the
-- rows. One open request per church, under a MAC the program writes.
create table integrity_recoveries (
  tenant_id uuid primary key references tenants (id),
  requested_at timestamptz not null,
  row_mac bytea not null check (row_mac_shape(row_mac))
);
comment on table integrity_recoveries is
  'An operator''s open request to accept a church''s rows as they stand (ops.recover; 0016).';
alter table integrity_recoveries enable row level security;
alter table integrity_recoveries force row level security;
create policy tenant_isolation on integrity_recoveries
  using (tenant_id = app_tenant_id()) with check (tenant_id = app_tenant_id());
revoke all on integrity_recoveries from public;
grant select, insert, delete on integrity_recoveries to giving_app;
