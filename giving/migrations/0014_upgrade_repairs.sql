-- SPDX-License-Identifier: AGPL-3.0-or-later
--
-- Migration 0014: the rows earlier migrations meant to write on an upgrade, written
-- (giving/docs/build-notes/hardening/fix-integrity-2.md, item 1). 0001 to 0013 are frozen.
--
-- Row security binds the owner too (FORCE), and three statements of earlier migrations ran
-- with no church set, so on a database that already held churches they did less than they
-- meant. A fresh install holds no church when they run, so it never saw this; no real
-- install exists yet, so this is about every future upgrade:
--
-- * 0009 set provider_accounts.activated_at for every account active or disabled before it:
--   it saw no account and set nothing. Such an account then counts as never activated: the
--   church "never had an account", so a new account could be made active at once (mode
--   'first'), and 0012 below did not list it.
-- * 0012 listed every account in use (accounts_before_0012): it saw no account and listed
--   none, so an account in use before 0012 was refused as unconfirmed and no gift could be
--   taken on it.
-- * 0012 recorded, per church, the first entry of the record that must carry a MAC
--   (audit_rules_from): it saw no entry and recorded 1 for every church, so every entry the
--   older program wrote without a MAC failed the record.
--
-- 0002 cannot run at all on a database that already holds a record entry or a role (its
-- updates see no row, then "set not null" finds the nulls and the migration stops, rolled
-- back, nothing changed): an install made at 0001 alone cannot be upgraded. None exists:
-- 0002 was written before any install could be made.
--
-- This migration does, church by church with the church set, what those statements meant,
-- as of the moment each earlier migration ran (schema_migrations.applied_at, the program's
-- clock): a row a later program wrote is never taken for one an older program wrote. It
-- changes nothing for a church made after them, and nothing on a fresh install.

-- The check that an active church keeps an active account runs at each statement here, while
-- the church is set (deferred to the commit it would run with no church set, and see none).
set constraints provider_accounts_keep_church_usable immediate;

do $$
declare
  m9 timestamptz := (select applied_at from schema_migrations where version = 9);
  m12 timestamptz := (select applied_at from schema_migrations where version = 12);
  t record;
begin
  -- The owner sees every church (the tenants policy definer_functions), not their rows.
  for t in select id, created_at from tenants where created_at <= m12 order by id loop
    perform set_config('app.tenant_id', t.id::text, true);
    -- 0009: an account active or disabled before 0009 was activated then; its first
    -- activation time is the older guess, no later than 0009 ran.
    update provider_accounts
      set activated_at = greatest(created_at, least(updated_at, m9))
      where tenant_id = t.id and activated_at is null and status in ('active', 'disabled')
        and created_at <= m9;
    -- 0012: the accounts in use before 0012 (activated by then, by no activation that 0012
    -- or later recorded).
    insert into accounts_before_0012 (tenant_id, account_id, account_ref)
      select a.tenant_id, a.id, a.account_ref from provider_accounts a
      where a.tenant_id = t.id and a.activated_at is not null and a.activated_at <= m12
        and not exists (select 1 from account_activations v
                        where v.tenant_id = a.tenant_id and v.account_id = a.id)
      on conflict do nothing;
    -- 0012: the record needs MACs from the first entry written after 0012 ran.
    update audit_rules_from
      set from_seq = 1 + (select coalesce(max(a.seq), 0) from audit_log a
                          where a.tenant_id = t.id and a.occurred_at <= m12)
      where tenant_id = t.id and from_seq = 1;
  end loop;
  perform set_config('app.tenant_id', '', true);
end
$$;
