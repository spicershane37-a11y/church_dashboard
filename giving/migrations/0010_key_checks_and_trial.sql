-- SPDX-License-Identifier: AGPL-3.0-or-later
--
-- Migration 0010: hardening fix B (giving/docs/build-notes/hardening/fix-B.md). 0001 to 0008
-- are frozen; 0009 is fix builder A's. Everything here is additive.
--
-- Safe while the previous program is still running (ENGINEERING-STANDARDS 3.3 item 11): two
-- new service-scope tables that the old program never reads or writes.
-- Same rules as before (docs/dev/database-changes.md).

-- =======================================================================================
-- 1. Master key checks (fix B item 4; R4 finding 6)
-- =======================================================================================

-- One row per master key version the program has ever been given: a value derived from
-- that master key (HKDF, its own label, vault.local.LocalKeyVault.key_check) that proves
-- the key is the same one next time without revealing it. Every command and the web
-- process compare the master keys they were given with these rows before doing anything
-- (vault.keycheck.check_master_keys), so a mistyped key is refused instead of wrapping a
-- church's new keys under it. Written once, never changed: a wrong row would have to be
-- removed by the owner, by hand, on purpose.
create table master_key_checks (
  kek_version integer primary key check (kek_version between 1 and 2147483647),
  check_value bytea not null check (length(check_value) = 32),
  recorded_at timestamptz not null
);
comment on table master_key_checks is
  'A check value for each master key version, to refuse a wrong master key (vault.keycheck).';

alter table master_key_checks enable row level security;
alter table master_key_checks force row level security;
create policy service_only on master_key_checks
  using (app_is_service()) with check (app_is_service());
create trigger master_key_checks_append_only
  before update or delete on master_key_checks
  for each row execute function refuse_change();
create trigger master_key_checks_no_truncate
  before truncate on master_key_checks
  for each statement execute function refuse_change();

revoke all on master_key_checks from public;
grant select, insert on master_key_checks to giving_app;

-- =======================================================================================
-- 2. Practice (trial) or real: decided once per database (fix B item 3)
-- =======================================================================================

-- The first program to open a database records whether it runs in practice mode
-- (GIVING_ENVIRONMENT=trial, pretend money on the built-in pretend processor) or not. From
-- then on a practice database is never opened by a real program, and a real database is
-- never opened in practice mode (ops.installation). One row, never changed.
create table installation (
  id smallint primary key check (id = 1),
  mode text not null check (mode in ('trial', 'real')),
  recorded_at timestamptz not null
);
comment on table installation is
  'Whether this database is a practice (trial) copy or a real one; set once (ops.installation).';

alter table installation enable row level security;
alter table installation force row level security;
create policy service_only on installation
  using (app_is_service()) with check (app_is_service());
create trigger installation_append_only
  before update or delete on installation
  for each row execute function refuse_change();
create trigger installation_no_truncate
  before truncate on installation
  for each statement execute function refuse_change();

revoke all on installation from public;
grant select, insert on installation to giving_app;
