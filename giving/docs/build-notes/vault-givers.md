# P02 hand-back: key vault and givers (`vault/`, `givers/`)

Builder: one Claude Opus session, 2026-12-05, Phase 1, in its own worktree on branch
`worktree-agent-a9e80b57210bdbf04` (not pushed; no pull request). The worktree had been
cut from `main` (before `giving/` existed); its branch had no commits of its own and its
tip was an ancestor of `claude/inspiring-gates-79ar6p`, so the branch pointer was moved
forward to `77ed73f` (the Phase 1 brief) before any work. No merge or rebase of any work.
Nothing outside the worktree was read from disk or changed.

Specification: BUILD.md section 6 "P02", `docs/dev/package-contracts.md` "P02",
`contracts/vault.py`, `contracts/givers.py`.

## 1. What was built, file by file

**`src/giving/vault/`** (the only writer of `tenant_keys`)

| File | What it does |
|---|---|
| `crypto.py` | The cryptography with no database: AES-256-GCM `seal_with_key` / `open_with_key` (AAD = `aad_for`, fresh random nonce), HMAC-SHA256 `index_with_key` over `index_message`, `new_data_key`. `SealedValueDoesNotOpen` (an `InvalidInput`). |
| `local.py` | `LocalKeyVault`: versioned master keys; wraps 32-byte data keys with AES-256-GCM, AAD `giving-wrap-v1\|kek_id\|kek_version\|tenant`; `service_mac` from an HKDF-derived key; `from_spec("1:<base64>,2:<base64>")`, `generate_spec`; `repr` hides keys; cannot be pickled or copied; refuses short or patterned master keys. `WrappedKeyDoesNotOpen`. |
| `keys.py` | `tenant_keys` repository: `ensure_church_keys` (version 1 of each family, idempotent), `add_key_version` (new current key, older ones retired but still opening), `current_version`, `current_key`, `load_key`, `list_keys`; the per-church advisory lock `giving.vault.keys:<tenant>` (exclusive `lock_church_keys`, shared `share_church_keys`). `NoDataKey` (a `NotFound`). |
| `sealing.py` | The contract functions `seal`, `open_sealed`, `blind_index`, plus `blind_index_versioned` (index and its key version, for `*_bidx_key_version`). |
| `rotation.py` | `rotate_seal_key` (stage 1), `reseal_step` / `reseal_all` (stage 2, batched, resumable), `rotate_index_key` (one transaction, refuses to leave any indexed row on an old version), `rotation_status` (values per key version for every sealed and indexed column), the `Resealer` and `Reindexer` protocols, `SEALED_COLUMNS`, `INDEXED_COLUMNS`. |
| `__init__.py` | Re-exports the above. |

**`src/giving/givers/`** (the only writer of `givers` and `payment_methods`)

| File | What it does |
|---|---|
| `identity.py` | Pure checks: `clean_email`, `clean_name`, `identity_bytes` / `parse_identity` (the sealed JSON; `{}` is erased), `check_ref`, `check_last4`. Error messages never repeat the value. |
| `api.py` | `Givers`, the `GiversApi` implementation, and all the package's SQL. `church_of(conn)` reads the church from the transaction. `METHOD_TRANSITIONS`. |
| `rotation.py` | `GIVER_RESEALERS` (`givers.identity_sealed`, `payment_methods.bank_name_sealed`) and `GIVER_REINDEXERS` (`givers.email_bidx`). |

**Tests** (all fake data; 160 tests)

| File | What it proves |
|---|---|
| `tests/unit/vault/test_vault_crypto.py` | Hypothesis: round trip; will not open as another church, another purpose, another key; any changed byte, truncation or extension refused; indexes deterministic, case- and space-insensitive, per key and per purpose. |
| `tests/unit/vault/test_vault_local.py` | Wrap/unwrap only for the same church and vault; any changed byte, label or size refused; master version bound in; master-key rotation; `service_mac`; the setting parser and its refusals (never repeating the key); no repr, pickle or copy of keys. |
| `tests/unit/givers/test_givers_identity.py` | Email and name rules (Hypothesis over any text), the sealed format, references and last four (`fullmatch`, ASCII digits only). |
| `tests/integration/vault/test_vault_keys_and_sealing.py` | Keys made once and stored only wrapped; A's value will not open as B, nor in B's transaction; A's wrapped key copied over B's will not unwrap; other purposes and every single-bit change refused; nothing sealed before keys exist; per-church indexes; retirement; two workers making first keys or a new version at once. |
| `tests/integration/vault/test_vault_rotation.py` | Column lists equal the schema; seal rotation re-seals everything and loses nothing; **interrupted after 0, 1, 2 ... key unwraps, then resumed, nothing is lost** (until a run completes uncrashed); two rotations before re-sealing; an erasure racing a re-seal batch is not undone; index rotation re-indexes every giver at once, rolls back whole on a crash, refuses to strand `users` rows, and a giver created during it is indexed under the new key. |
| `tests/integration/vault/test_vault_lookup_race.py` | A sign-in lookup racing an index rotation still finds the giver. |
| `tests/integration/givers/test_givers_api.py` | Every `GiversApi` method, success and refusal: one giver per address (also two at once), case-insensitive lookup, no plain text in the row, two churches apart, identity only with an allowing un-redacted decision, customer reference set once, erasure, methods (idempotent, bank name sealed, verification, another giver's or customer's method refused, every bad field, every status move against `METHOD_TRANSITIONS`). |
| `tests/security/vault/test_vault_no_secrets_in_logs.py` | All loggers at DEBUG through a full round trip (keys, givers, methods, a sealed processor key, six refusals, both rotations, erasure): no name, email, bank name, processor key, master key or data key (raw, hex, base64) in any log record or error message. |
| `tests/integration/vault/support.py` | Fake decisions and payment-method states, `FailingVault` (crashes after N unwraps, from outside the code). |

## 2. What was not built, and why

- **Re-sealing other packages' columns.** One writer per table: `provider_accounts` (P04),
  `users` (P09) and `outbox_emails.params_sealed` (P11) must be re-sealed by those packages'
  own `Resealer`s, and `users.email_bidx` by P09's `Reindexer`. The protocols are in
  `vault.rotation`; `reseal_all` and `rotate_index_key` take them as arguments.
- **A command to run rotation** (`ops`, Phase 2 / I1): it should call `rotate_seal_key`
  then `reseal_all(... resealers=every package's)`, print `rotation_status`, and for index
  keys `rotate_index_key(... reindexers=every package's)`.
- **A cloud key service** (`KeyVault` for production): not in this build (D13).
- **Destroying old keys.** Not possible yet; see contract problem 2.

## 3. Contract problems

1. **Nobody makes a church's first data keys.** `create_tenant` does not, `TenancyApi.create_church`
   runs in service scope (which cannot write `tenant_keys`), and `seal` / `blind_index` take no
   time while `tenant_keys.created_at` has no default. **What I did:** `vault.ensure_church_keys(conn,
   tenant_id, vault=, at=)` (idempotent, safe concurrently). `GiversApi` methods that take `at` call it
   themselves. `seal` without a key raises `NoDataKey` (a `NotFound`). **Integrator:** call it in a
   `tenant_tx` right after `create_church`, before P04 seals a processor key.
2. **"Re-seal everything" cannot be done.** `authorizations.text_sealed` (no update grant, and
   `text_key_version` is checked against it), `audit_log.reason_sealed` (insert only),
   `statements.content_sealed` and `outbox_emails.recipient_sealed` (no update grant) can never be
   rewritten, so an old seal key is needed as long as those rows are kept: a retired key still
   opens. `tenant_keys.wrapped_key` cannot be updated either (only `retired_at`), so a data key can
   never be re-wrapped under a new master key; a master-key version can be dropped only when every
   data key it wrapped is unneeded, which with append-only tables is never. **What I did:** rotation
   re-seals everything that may be rewritten and `rotation_status` shows, per column, what still sits
   under each version. A later migration could add re-wrapping (an update grant on `wrapped_key`,
   `kek_id`, `kek_version`), which would make master-key rotation complete.
3. **`Resealer` / `Reindexer` are not in `contracts/`.** Other packages must supply them, so they
   belong in `contracts.vault`. They are `Protocol`s in `vault.rotation`, so another package can
   satisfy them structurally without importing P02; Phase 2 should move them into the contract.
4. **A `Decision` does not name what it was made for.** `read_identity` can check that a decision
   allows and does not redact identity, but not that it was decided for *this* giver; a caller could
   pass a decision made for another resource. The caller must pass the decision for
   `Resource(GIVER_RECORD, owner_giver_id=giver_id)`. Suggest the `Decision` carry its resource.
5. **No lock name for keys in `LockName`.** I use the transaction-level advisory lock
   `giving.vault.keys:<tenant uuid>` (hashed with `hashtextextended(..., 0)`). `LockName` should list
   it so no job reuses it.
6. **`tenant_keys` has no trigger.** `giving_app` may update `retired_at` freely, so a retired key
   could be un-retired, or the current key retired, by any code. P02 only ever sets it on older
   versions under the lock. A trigger ("`retired_at` set once, never on the newest version") would
   make it a database rule.
7. **`users.email_bidx` (P09) is under the same index key.** Until P09 supplies a `Reindexer`,
   `rotate_index_key` refuses with `Conflict` for any church with users (tested), rather than lock
   them out. `rate_buckets.bucket_key` (`IndexPurpose.RATE_LIMIT`) simply stops matching after an
   index rotation and expires.
8. **`GiversApi` methods take no `tenant_id`.** The church is read from the transaction
   (`select id from tenants`, which a church transaction sees as its own row only, D31); anything else
   (a service transaction) is refused with `InvalidInput`.

## 4. Assumptions other packages must share

- **Church keys:** see problem 1. Data keys come in `seal` and `index` families; the current key is
  the newest unretired version; retired keys still open.
- **Errors:** a value that will not open (wrong church, purpose, version, or tampered) raises
  `vault.SealedValueDoesNotOpen` (an `InvalidInput`); a wrapped key that will not open,
  `vault.WrappedKeyDoesNotOpen` (an `InvalidInput`); no key, `vault.NoDataKey` (a `NotFound`).
- **Locks:** code that writes a sealed or indexed column it will want re-sealed safely may hold
  `vault.keys.share_church_keys(conn, tenant_id)`; rotation holds it exclusively. P02 holds it for
  creating, finding and erasing givers. Another package's value sealed during a re-seal may stay under
  the old key; it still opens, `rotation_status` shows it, and running `reseal_all` again fixes it.
- **Identity:** `givers.identity_sealed` is `{"email": ..., "name": ...}` (sorted keys, no spaces,
  UTF-8); erased is `{}`. Emails are stored as given (NFC, trimmed, case kept) and indexed with
  `normalize_for_index`. P09 should use the same rules for `users`.
- **`find_or_create_by_email`** never changes an existing giver's name, and returns a `disabled` giver
  as it is: the caller checks `status`. **`find_by_email`** returns `None` for an unusable address, an
  unknown one, or a church with no keys (P09 must still answer the person the same either way; the
  early `None` for an unusable address is faster than a look-up).
- **`read_identity`** raises `NotFound` for an erased giver.
- **`erase`** seals `{}`, replaces `email_bidx` with random bytes (the address no longer finds the
  row; a later gift with it makes a new giver), clears the giver's sealed bank names, sets `erased`.
  Twice is a no-op.
- **`save_payment_method`** refuses (`InvalidInput`) an unusable method, a card with a bank name, a
  bank with a brand or card funding, a verified bank without its mandate, bad references, a bank name
  outside 1 to 200 characters; refuses (`Conflict`) a giver who is not `active`, a method whose
  `customer_ref` differs from the giver's, and a known method reference belonging to another giver or
  kind. Seen again it answers the same, except a `pending_verification` bank seen verified becomes
  `active` (taking the mandate if it had none).
- **`set_payment_method_status`** follows `givers.api.METHOD_TRANSITIONS`: pending to active, blocked
  or removed; active to blocked or removed; blocked to removed only; removed is final; the same status
  is a no-op; a bank becomes active only with its mandate. P06 blocks schedules itself afterwards.
- **`set_customer_ref`**: same value again is fine; a different one, or one another giver holds, is
  `Conflict` (the caller's transaction carries on: a savepoint is used).
- **Master key setting** (Phase 2, `core.config`): `GIVING_MASTER_KEYS`, value in
  `LocalKeyVault.from_spec` format; `LocalKeyVault.generate_spec()` makes one.

## 5. The proofs

Each protection was removed in a scratch copy of `giving/` (one textual change, the named tests
run there with this worktree's virtual environment; script
`p02_vault_givers_remove.py` in the session scratchpad). Every named test failed, with the
two exceptions noted under the table.

| Protection removed (scratch copy) | Test that then fails |
|---|---|
| Seal and open: church not bound into the AAD | `test_a_sealed_value_will_not_open_as_another_church` (unit) |
| Seal and open: purpose not bound into the AAD | `test_a_sealed_value_will_not_open_under_another_purpose` (unit); `test_a_value_will_not_open_under_another_purpose` (database) |
| Seal and open: key version not bound into the AAD | `test_any_change_to_a_stored_sealed_value_is_noticed` |
| Wrap: church not bound into the wrapped key | `test_a_wrapped_key_will_not_open_for_another_church`; `test_a_church_key_copied_into_another_church_will_not_unwrap` |
| Wrap: master key version not bound in | `test_the_wrapped_master_version_is_bound_in` |
| Vault `repr` shows the master keys | `test_the_vault_never_shows_or_gives_up_its_master_key` |
| Vault can be pickled (`__reduce__` removed) | same |
| Patterned master key accepted | `test_a_bad_master_key_setting_is_refused_without_repeating_it` |
| `ensure_church_keys` without the church key lock | `test_two_workers_making_a_churchs_first_keys_do_not_collide` |
| `add_key_version` without the church key lock | `test_two_workers_adding_a_key_version_do_not_collide` |
| Old key version not retired | `test_a_new_key_version_retires_the_old_which_still_opens` |
| `reseal_step` without the exclusive key lock | `test_an_erasure_during_a_reseal_batch_is_not_undone` |
| `erase` without the shared key lock | same |
| Index rotation not refusing rows left on an old version | `test_an_index_rotation_refuses_to_leave_any_row_unfindable` |
| `find_or_create_by_email` without the shared key lock | `test_a_giver_made_during_an_index_rotation_is_still_found` |
| `find_by_email` without the shared key lock | `test_a_lookup_racing_an_index_rotation_still_finds_the_giver` |
| `read_identity` not checking the decision | `test_identity_stays_shut_without_a_decision_that_allows_it` |
| `read_identity` ignoring a name or email redaction | same, `[redact-name]`, `[redact-email]` |
| No upsert for two first gifts at once | `test_two_first_gifts_from_one_address_at_once_make_one_giver` |
| Erasure keeps the email index | `test_an_erased_giver_cannot_be_found_or_read_and_a_new_gift_makes_a_new_giver` |
| Erasure keeps sealed bank names | same |
| An erased giver may save a method | same |
| Customer reference can be replaced | `test_the_processor_customer_is_set_once` |
| Another customer's card accepted | `test_another_customers_card_is_refused` |
| A known method answered for another giver | `test_a_method_cannot_be_moved_to_another_giver` |
| A blocked method can become active again | `test_a_blocked_or_removed_method_never_becomes_usable_again` |
| A bank made active without its mandate (code check) | `test_a_bank_account_awaiting_verification_becomes_active_when_verified` (the database would refuse too, with a raw check error instead of `Conflict`) |
| An unusable method saved | `test_a_bad_card_is_refused[usable]` |
| Processor reference checked with `match`, not `fullmatch` | `test_processor_references_are_checked` |
| Control characters allowed in names | `test_names_are_trimmed_and_checked` |
| Reindexer leaves the old indexes | `test_an_index_key_rotation_reindexes_every_giver_in_one_go` |

Exceptions, kept honest:

- With the church removed from the seal AAD, the *database* test
  `test_a_value_sealed_for_one_church_will_not_open_for_another` still passes: each church's
  own data key already stops another church's value. The AAD binding is the second wall (for
  a data key that ever ended up shared) and is proved by the unit test above.
- The first run of the transitions experiment passed, because
  `test_a_method_moves_only_as_the_table_allows` reads `METHOD_TRANSITIONS` itself.
  `test_a_blocked_or_removed_method_never_becomes_usable_again` was added with the rule
  written out, and fails without it.

Two guards first written were removed rather than left untested (commit `8f05ed5`): a
key-version filter on the email look-up and a shared lock around sealing a bank name; neither
protected anything observable.

## 6. Check results and coverage

`bash scripts/check.sh` (its own throwaway PostgreSQL 16, Python 3.13.18), at the end:

```
== ruff check                     All checks passed!
== ruff format --check            160 files already formatted
== mypy --strict src              Success: no issues found in 55 source files
== bandit -q -r src               (no output)
== pip-audit                      No known vulnerabilities found
== pytest --cov --cov-branch      982 passed
                                  TOTAL 2593 statements, 0 missed, 442 branches, 0 partial: 100%
== core/ and db/ alone            TOTAL 351 statements, 0 missed, 84 branches, 0 partial: 100%
All checks passed.
```

P02's own tests: 160. `vault/` and `givers/`: 100% line and branch, with no
`# pragma: no cover`, no `# nosec`, no `type: ignore`, and no SQL built by string
formatting (table and column names in rotation go through `psycopg.sql.Identifier`).
No new dependency. No file outside `vault/`, `givers/`, P02's test folders and this note
was changed.

## 7. For the integrator

- Build one `LocalKeyVault.from_spec(<GIVING_MASTER_KEYS>)` at start-up and pass it everywhere a
  `vault` is asked for. Never log it (its `repr` is safe).
- After `TenancyApi.create_church`, open a `tenant_tx` for the new church and call
  `vault.ensure_church_keys(conn, tenant_id, vault=vault, at=clock.now())`.
- `Givers()` holds nothing; one instance serves every church. Wire it as `GiversApi` for P05, P06,
  P07, P09 and P11.
- Rotation command (I1): `rotate_seal_key` in one `tenant_tx`, commit, then
  `reseal_all(pool, tenant, vault=, resealers=GIVER_RESEALERS + P04's + P09's + P11's)`; print
  `rotation_status`. Index: `rotate_index_key(conn, tenant, vault=, reindexers=GIVER_REINDEXERS +
  P09's, at=)` in one `tenant_tx`.
- Call `read_identity` only with the `Decision` from `authz.decide` for that giver's record (problem
  4), and write the audit entry it asks for.
- Run tests: `.venv/bin/pytest -q tests/unit/vault tests/unit/givers tests/integration/vault
  tests/integration/givers tests/security/vault`.
