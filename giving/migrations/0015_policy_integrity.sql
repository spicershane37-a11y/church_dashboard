-- SPDX-License-Identifier: AGPL-3.0-or-later
--
-- Migration 0015: the last rows a security decision reads that carried no MAC
-- (giving/docs/build-notes/hardening/fix-integrity-2.md, item 2). 0001 to 0014 are frozen.
--
-- * The church's privacy policy (tenant_settings.policy: who may see givers' names, the
--   small-group threshold) and the proposals that change it (policy_proposals). The
--   program's login can call policy_propose and policy_decide itself, naming any two
--   officers, and the policy changed in that statement; the owner can write the policy
--   directly. Now the policy carries a MAC the program writes where it set the policy (the
--   church's making, one officer's narrowing in a signed-in, stepped-up session, a second
--   officer's approval, the job after the wait), and the program uses a policy only when its
--   MAC checks; otherwise the church runs on the narrowest policy and everyone is told.
--   Each step of a proposal carries its own MAC (who, in which session, what, when).
-- * The lists migrations wrote, which the owner could add to: the accounts in use before
--   0012 (an account listed there is charged without an activation), the values sealed
--   before 0013 (a value listed there opens where it is listed), and where each church's
--   record starts to need MACs (audit_rules_from, audit_all_macs_from). `giving
--   upgrade-integrity` gives the rows that exist when it runs a MAC (as it does every other
--   row); a row without one is not used.
--
-- Not safe while the previous program is still running (it writes no policy MAC). After
-- migrating, run `giving upgrade-integrity` for every church, program stopped.

-- =======================================================================================
-- 1. The policy and its proposals
-- =======================================================================================

alter table tenant_settings add column policy_set_by text
  check (policy_set_by ~ '^[a-z]+(:[0-9a-f-]{1,36})*$');
alter table tenant_settings add column policy_mac bytea check (row_mac_shape(policy_mac));
grant update (policy_set_by, policy_mac) on tenant_settings to giving_app;

alter table policy_proposals add column proposed_session uuid;
alter table policy_proposals add column proposal_mac bytea check (row_mac_shape(proposal_mac));
alter table policy_proposals add column decided_session uuid;
alter table policy_proposals add column decision_mac bytea check (row_mac_shape(decision_mac));
alter table policy_proposals add column applied_mac bytea check (row_mac_shape(applied_mac));

-- Each step's MAC is written once, by the program, in the step's own transaction.
create function policy_proposal_seal(p_seq bigint, p_step text, p_session uuid, p_mac bytea)
  returns void
  language plpgsql security definer
  set search_path = pg_catalog, public, pg_temp
  as $$
  begin
    if p_step = 'proposed' then
      update public.policy_proposals set proposed_session = p_session, proposal_mac = p_mac
        where tenant_id = public.app_tenant_id() and seq = p_seq and proposal_mac is null;
    elsif p_step = 'decided' then
      update public.policy_proposals set decided_session = p_session, decision_mac = p_mac
        where tenant_id = public.app_tenant_id() and seq = p_seq and decision_mac is null
          and status in ('approved', 'withdrawn');
    else
      update public.policy_proposals set applied_mac = p_mac
        where tenant_id = public.app_tenant_id() and seq = p_seq and applied_mac is null
          and status = 'applied' and p_step = 'applied';
    end if;
    if not found then
      raise exception 'a proposal''s step is sealed once' using errcode = '42501';
    end if;
  end
  $$;
revoke all on function policy_proposal_seal(bigint, text, uuid, bytea) from public;
grant execute on function policy_proposal_seal(bigint, text, uuid, bytea) to giving_app;

-- =======================================================================================
-- 2. The lists migrations wrote: a MAC each, written once by upgrade-integrity
-- =======================================================================================

alter table accounts_before_0012 add column row_mac bytea check (row_mac_shape(row_mac));
alter table sealed_before_0013 add column row_mac bytea check (row_mac_shape(row_mac));
alter table audit_rules_from add column row_mac bytea check (row_mac_shape(row_mac));
alter table audit_all_macs_from add column row_mac bytea check (row_mac_shape(row_mac));
grant update (row_mac) on accounts_before_0012, sealed_before_0013, audit_rules_from,
  audit_all_macs_from to giving_app;
create trigger accounts_before_0012_row_mac_set_once before update on accounts_before_0012
  for each row execute function row_mac_set_once();
create trigger sealed_before_0013_row_mac_set_once before update on sealed_before_0013
  for each row execute function row_mac_set_once();
create trigger audit_rules_from_row_mac_set_once before update on audit_rules_from
  for each row execute function row_mac_set_once();
create trigger audit_all_macs_from_row_mac_set_once before update on audit_all_macs_from
  for each row execute function row_mac_set_once();

-- An integrity event names a row of these lists too (their names hold digits).
alter table integrity_events drop constraint integrity_events_ref_check;
alter table integrity_events add constraint integrity_events_ref_check
  check (ref ~ '^[a-z][a-z0-9_]*\.[0-9a-f/a-z_-]{1,60}$');
