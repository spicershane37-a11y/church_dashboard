# Fix phase: P02 vault and givers, hand-back

Builder: the P02 fix session, 2026-12-06, worktree branch `worktree-agent-a5c20a398a1c4f187`
(from `9433a1f`; not pushed, no pull request). Inputs: `fix-phase-brief-per-package.md`
(P02 section), `DECISIONS-AFTER-REVIEW.md`, `reviews/vault-givers.md`, `fix-foundations.md`,
`docs/dev/package-contracts.md`, `contract-gaps.md` (items 3, 13, 39, 40, 61, 62),
ENGINEERING-STANDARDS 3.3.

Commits: `11c6e16` (package code and its tests), `7f3963e` (security tests), and this note.
Only `src/giving/vault/`, `src/giving/givers/`, `tests/{unit,integration,security}/vault/`,
`tests/{unit,integration}/givers/` and this note were changed.

## 1. The work list

### Findings (reviews/vault-givers.md)

| Item | Sev | Result | Test(s) |
|---|---|---|---|
| F1 identity gate advisory | HIGH | FIXED. `read_identity` calls `require_decision_for(decision, tenant_id=church_of(conn), actions={LOOK_UP_GIVER, SEND_MESSAGE}, kind=GIVER_RECORD, owner_giver_id=giver_id, unredacted={GIVER_NAME, GIVER_EMAIL})`. | `tests/integration/givers/test_givers_api.py::test_identity_stays_shut_without_a_decision_made_for_this_giver` (11 cases: deny, decided for giver X used on Y, the steward's look-up of X, another church, `VIEW_TOTALS` unredacted, a leader's real `VIEW_TOTALS`, a bookkeeper denied, the giver's own `VIEW_OWN_GIVING`, a gift resource, name withheld, email withheld), `..._opens_with_a_decision_made_for_this_giver` (real `decide` for SYSTEM/`SEND_MESSAGE` and steward/`LOOK_UP_GIVER`), `test_a_hand_made_or_re_pointed_decision_cannot_exist`; real stack: `tests/integration/givers/test_givers_after_review.py::test_the_stewards_look_up_through_the_real_authz_and_audit_opens_one_giver`, `::test_a_real_decision_for_one_giver_never_opens_another` |
| F2 erase races save | MEDIUM | FIXED. `save_payment_method` reads the giver `for share`; `erase` takes `for update` before touching methods. Found while fixing: `erase` must take the shared key lock **before** the row lock, or it deadlocks with a re-seal batch (which holds the key lock and then updates giver rows); `save_payment_method` likewise calls `ensure_church_keys` before its row lock. | `test_givers_after_review.py::test_a_method_saved_while_the_giver_is_being_erased_is_refused`, `::test_a_giver_erased_while_a_method_is_being_saved_loses_the_method`; the lock order: `test_vault_rotation.py::test_an_erasure_during_a_reseal_batch_is_not_undone` |
| F3 other customer's card | MEDIUM | FIXED (save half). A state naming a customer is refused unless it is the giver's own, including when the giver has none. `set_customer_ref` half: see section 3, item 1 (the invariant holds without it). | `test_givers_after_review.py::test_a_card_naming_a_customer_is_refused_while_the_giver_has_none`; `test_givers_api.py::test_another_customers_card_is_refused` |
| F4 resealer not CAS | MEDIUM | FIXED. `ColumnResealer` updates `... where id = %s and <column> = <old bytes>` and counts only rows changed. | `tests/integration/vault/test_vault_after_review.py::test_a_reseal_never_overwrites_a_value_changed_after_it_was_read` |
| F5 secrets in errors | MEDIUM | FIXED. Every raise site of both packages (45 sites, 47 cases) triggered with secrets in its inputs; `str`, `repr`, args, dataclass fields of args, attributes, `doc`/`object`, the `__cause__`/`__context__` chain searched; an AST scan keeps the cases equal to the raise sites in the code. | `tests/security/vault/test_vault_givers_errors_hold_no_secrets.py` (all) |
| F6 wrap nonce untested | MEDIUM | FIXED (tests). | `tests/unit/vault/test_vault_local.py::test_every_wrap_has_a_fresh_nonce`, `::test_wrap_nonces_never_repeat` (Hypothesis) |
| F7 no key caching | MEDIUM | FIXED. `vault.keys.KeyRing` unwraps each version once per call; both resealers and the reindexer use it with `open_with_key`/`seal_with_key`/`index_with_key`. A re-seal batch costs 2 unwraps per resealer, an index rotation 2 in all. | `test_vault_after_review.py::test_a_batch_unwraps_each_key_version_once`, `::test_a_key_ring_never_shows_its_keys` |
| F8 AAD not row-bound | LOW | ACCEPTED and documented (`vault/local.py` docstring): binding the row needs a format change of every stored value. | none (accepted) |
| F9 wrap AAD lacks kind/version | LOW | ACCEPTED and documented (same place); the 0002 guard refuses out-of-order versions. The wrap format is now pinned by a test, which closes M17. | `test_vault_local.py::test_the_wrap_format_is_fixed` |
| F10 erased-giver reindex untested | LOW | FIXED (test). | `test_vault_after_review.py::test_erased_givers_keep_random_indexes_through_an_index_rotation` |
| F11 one bad value stops rotation | LOW | FIXED. A value that will not open (not a sealed value, a version the church lacks, tampered, wrong purpose) is skipped, logged once per batch with row ids only, and the batch goes on past it (keyset loop). `rotation_status` shows stored bytes that are not a sealed value as version 0 and the rest under their old version. | `test_vault_after_review.py::test_values_that_will_not_open_are_skipped_and_the_rest_resealed` |
| F12 `service_mac` from current master | LOW | FIXED: derived from the lowest version held. Dropping that version resets the global rate buckets (documented). | `test_vault_local.py::test_the_service_mac_survives_adding_a_master_key` |
| F13 `__context__` holds plaintext | LOW | FIXED: the refusal is raised after a `contextlib.suppress`, so it has no context. | `tests/unit/givers/test_givers_identity.py::test_a_damaged_identity_refusal_carries_no_plaintext_in_its_chain`; F5 cases `identity-not-json`, `identity-not-utf8` |
| F14 `PROVIDER_API_KEY` openable by anyone | LOW | FIXED as the brief says: a source scan allows the purpose only in `providers/` and `contracts/vault.py`. | `tests/security/vault/test_vault_provider_key_purpose.py` |
| F15 erasure semantics | LOW | FIXED: `erase` sets every method `removed` and clears bank names; what backups keep is in the `vault/keys.py` docstring (no crypto-shredding: the church's keys still open a backup's copy until the backup expires). Cancelling schedules and queued email stays with the caller (I1), as the contract says. | `test_givers_after_review.py::test_erasure_removes_every_method_whatever_its_status` |

### Gaps and decisions

| Item | Result | Test(s) |
|---|---|---|
| Gap 3 / D26 `vault.first_church_keys` | FIXED. `first_church_keys(vault) -> FirstChurchKeys`: pure; one fresh seal and one fresh index key wrapped for the church; refuses (`InvalidInput`) if the vault's master version changed between the two wraps (the database stores one). Wire as `Tenancy(..., first_keys=first_church_keys(vault))`. | `test_vault_local.py::test_first_church_keys_are_two_fresh_keys_wrapped_for_the_church`, `::test_first_church_keys_refuse_two_keys_under_different_master_keys`; `test_vault_after_review.py::test_first_church_keys_are_what_the_database_stores_for_a_new_church` (through `add_first_church_keys`); real stack `::test_the_real_create_church_makes_first_keys_the_vault_opens` marked `xfail(strict=True, reason="needs tenancy fix ...")` (fails today with `NoDataKey`) |
| Gap 13 `payment_method_by_ref` | FIXED. `None` for an unknown reference, another church's, or one not shaped like a reference. | `test_givers_after_review.py::test_a_method_is_found_by_the_processors_reference` |
| Gap 39 `blind_index_versioned` | FIXED. Now returns `(index, version)` as `BlindIndexVersionedFunction` says (it returned `(version, index)`); `current_key` reads version and wrapped key in one statement. `sealing.py` assigns all four functions to their contract types, so mypy checks them. | `test_vault_after_review.py::test_the_versioned_index_is_the_index_and_the_current_version` |
| Gap 40 protocols in `contracts.vault` | FIXED. Local copies deleted; `vault.rotation` and `giving.vault` re-export them. | mypy (`GIVER_RESEALERS: tuple[Resealer, ...]`) |
| Gap 61 `rewrap_church_keys(conn, tenant, *, vault, at)` | FIXED. Under the exclusive key lock; re-wraps only keys the vault would now wrap differently; a second run re-wraps none. | `test_vault_after_review.py::test_a_new_master_key_rewraps_every_data_key_and_the_old_one_can_go` |
| Gap 62 add before retire | KEPT (`add_key_version`). | existing `test_vault_keys_and_sealing.py` tests |
| D33 micro-deposits | Unchanged: an unverified bank is saved `pending_verification`. | existing `test_givers_api.py::test_a_bank_account_awaiting_verification_becomes_active_when_verified` |

### FIX-PHASE markers

- `src/giving/givers/api.py` (class `Givers`): done, removed.
- `tests/integration/vault/support.py`: done, removed. The module-level decisions are gone;
  tests take `send_to(tenant, giver)` / `steward_looks_up(tenant, giver)` from the real
  `authz.decide`, or `tests.fixtures.strict.allowed_decision` bound to the giver.
- Left in place, not P02's: `FIX-PHASE(reconcile)` and `FIX-PHASE(auth)` in
  `src/giving/vault/rotation.py` (their resealer/reindexer).

## 2. Removal proofs (R7)

Harness: `/tmp/claude-0/s/782697927357/scratchpad/fix-vault-givers/mutate.py` (copies
`giving/` to the scratch folder, checks the named tests pass, applies one textual change,
runs them, restores). **28 removed, 28 caught, 0 survived**, including the review's five
survivors M2, M5, M12, M17 and M22:

F1 owner binding, church binding, action set, unredacted fields; F2 save `for share`, erase
`for update`, erase key lock before row lock; F15 methods removed; F3 customer while the giver
has none; gap 13 lookup and its unusable-reference `None`; F4 compare and swap; F11 skip,
keyset continuation, non-sealed bytes visited; F7 key ring cache; F10/M12 random index for
the erased; F6/M2 wrap nonce; F9/M17 `kek_id` in the wrap AAD; F12 lowest master version;
F13 raise outside `except`; F5/M5 bank name in a message; F5/M22 state and bank name in a
`Conflict`; F5 a new raise without a case; F14 purpose named outside `providers/`; gap 3
one master version; gap 61 skip of keys already re-wrapped; gap 39 the returned version.

Not provable by removal, and why:
- `save_payment_method` calling `ensure_church_keys` before its row lock: the deadlock it
  avoids needs a church with a giver and no keys, which `find_or_create_by_email` makes
  impossible; it only keeps one lock order for every P02 writer.
- `current_key` in one statement: the race it closes is between two statements under the
  caller's shared key lock, which already prevents it.

## 3. Shared problems (not edited; for the integrator or the foundations)

1. **`payment_methods` stores no customer.** The brief's second half of F3 ("in
   `set_customer_ref` refuse if a saved method names another customer") cannot be checked:
   nothing records a method's customer. The save rule makes it unnecessary (a saved method
   names no customer, or the giver's own, which is set once), so no vacuous check was added.
   If methods saved before this fix must be checked, migration 0003 needs
   `payment_methods.customer_ref`.
2. **`CHANGELOG.md`** is shared, so no entry was written. Proposed text: "Givers: a name is
   opened only with a decision made for that giver; erasing a giver removes their saved
   methods; a card of another processor customer is refused; key rotation skips values that
   will not open and never overwrites a concurrent change; a new master key can re-wrap a
   church's keys."
3. `docs/dev/package-contracts.md` wiring: `tenancy = Tenancy(...)` should show
   `first_keys=first_church_keys(vault)` (whatever keyword P01 chooses).

## 4. What other packages must now know

- **`blind_index_versioned` returns `(index, version)`** (it returned `(version, index)`).
  P09: unpack in that order and hold `share_church_keys` (`giving.vault.keys`) for the
  transaction.
- **`read_identity`** refuses (`PermissionDenied`) any decision not minted for that giver in
  this church for `LOOK_UP_GIVER` or `SEND_MESSAGE`, unredacted. The authz guard and notify
  already build the right resource; any new caller must do the same.
- **`save_payment_method` refuses a state whose `customer_ref` is set while the giver has
  no customer.** P05 must store the customer (`set_customer_ref`) before saving the method
  (decision 5 already creates it before the hosted page). P04: a state may carry
  `customer_ref=None`.
- **`erase` removes every method.** P06/I1 still cancel schedules and queued emails.
- **Resealers of other packages** (P04, P08, P09, P11) can copy `givers/rotation.py`:
  compare-and-swap update, skip values that will not open, `KeyRing`.
- **P01**: build `Tenancy` with `first_church_keys(vault)`; the xfail test above turns green
  (and must lose its mark) once `create_church` uses it and `build_real_stack` wires it.
- **Operators**: `rewrap_church_keys` per church after adding a master version, then drop
  the old version. Dropping the lowest version changes the service MAC (global rate buckets
  reset).

## 5. Checks

`bash scripts/check.sh` at the end (fresh PostgreSQL 16 on port 55502): ruff, ruff format,
mypy --strict (116 files), bandit, pip-audit (no known vulnerabilities): clean. **3465 passed,
1 xfailed** (the strict real-stack test waiting for P01), 0 failed; coverage **100% line and
branch** (9459 statements, 2240 branches); core/ and db/ alone 100%. P02's own suites: 247
tests. The two race tests and the rotation suite were run five times in a row, all green.
