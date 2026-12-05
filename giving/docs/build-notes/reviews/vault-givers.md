# Review: P02 Key vault and givers (`vault/`, `givers/`)

Reviewer: adversarial review session, 2026-12-05, tree `claude/inspiring-gates-79ar6p`.
Method: read BUILD.md (sections 1, 4, 5, 6 P02), `package-contracts.md`, `contracts/vault.py`,
`contracts/givers.py`, `contracts/authz.py` (`Decision`), ENGINEERING-STANDARDS 3 and 4, the hand-back,
all of `vault/`, `givers/` and their 160 tests. Experiments ran on a scratch copy of `giving/` with a
throwaway PostgreSQL 16 on port 55402 (stopped and removed afterwards). Scratch material:
`/tmp/claude-0/s/782697927357/scratchpad/review-vault-givers/` (`mutate.py`, the removal harness;
`giving/tests/integration/vault/test_review_p02.py`, the demonstrations).

Baseline: `pytest tests/unit/vault tests/unit/givers tests/integration/vault tests/integration/givers
tests/security/vault` = 160 passed; `--cov=giving.vault --cov=giving.givers --cov-branch` = 546 statements,
124 branches, 100%. Both hand-back claims hold.

## Findings

| ID | Sev | What | Evidence | Fix | D/S |
|---|---|---|---|---|---|
| F1 | HIGH | The identity gate is advisory. `read_identity` checks only `decision.allowed` and `redact`; `Decision` is a public frozen dataclass anyone can construct, and it names no giver, church or action. A hand-made `Decision(effect=ALLOW)` opens any giver's name and email; a decision made for giver X opens giver Y. Today's callers (`authz/guard.py:124-147`, `notify/outbox.py:284-294`) build decision and giver id from the same value, so nothing leaks *now*; the one control BUILD.md names for "who may see a giver" depends on every future caller being right. | `givers/api.py:200`; `contracts/authz.py:280-298`; demo `test_hand_made_decision_opens_identity` passes | `Decision` carries the `Resource` (tenant, `owner_giver_id`) and `Action` it was made for, and a proof that `authz.decide` made it (a private constructor token, or a `service_mac` over the fields). `read_identity` checks `resource.owner_giver_id == giver_id`, `tenant == church_of(conn)`, and that the action reveals identity. Contract change (Phase 2), as the hand-back's problem 4 says, plus forgeability. | Demonstrated (mechanism) |
| F2 | MEDIUM | Erasure racing a saved bank account leaves an erased giver with a sealed bank name and an **active** method. `save_payment_method` checks `giver.status` with a plain read (`get_giver`, no row lock), then seals and inserts; an `erase` that commits in between clears only rows that already exist. | `givers/api.py:293-295` vs `:273-277`; demo `test_erase_racing_save_payment_method_leaves_bank_name_for_erased_giver` passes (row has `bank_name_sealed is not null`, giver `erased`) | `save_payment_method`: `select ... from givers ... for share` (or `for update`) before the status check; `erase`: `for update` on the giver row first. READ COMMITTED then makes erase's later `update payment_methods` see the committed method. | Demonstrated |
| F3 | MEDIUM | Another customer's card is accepted when the giver has no customer yet or the state carries no `customer_ref`; `set_customer_ref` later never checks existing methods. Result: active method of customer X on a giver whose customer is Y. Stripe should refuse an off-session charge with a mismatched customer, so expect a failed gift rather than a wrong charge, unless a caller passes the method's own customer. | `givers/api.py:296-301` (both must be non-null), `:222-243`; demo `test_card_of_other_customer_saved_before_customer_ref_set` passes | Store the method's `customer_ref` (or refuse when the giver has none and the state has one); in `set_customer_ref` refuse if any saved method names another customer. | Demonstrated (data); charge outcome suspected |
| F4 | MEDIUM | The rotation module says re-sealing is compare-and-swap. It is not: `ColumnResealer` updates by id unconditionally. P02's safety comes only from the exclusive key lock and P02's own writers taking the shared lock (and `save_payment_method` deliberately does not, `8f05ed5`). Other packages' writers (P04, P09, P11) do not take the shared lock; a `Resealer` they write from this pattern would overwrite a concurrent change with the old plaintext. | `vault/rotation.py:12-13` (claim) vs `givers/rotation.py:151-163` | Either make the update conditional (`... and {c} = %s` with the old bytes, count only rows updated) or correct the docstring and put "writers hold `share_church_keys` or the resealer does CAS" into the `Resealer` contract. | Demonstrated (code reading) |
| F5 | MEDIUM | The "no secret in logs or errors" test covers logs and six chosen refusals only (`str`/`repr`, not `__context__`). Adding the bank name to the bank-name-length refusal, or the whole `PaymentMethodState` plus bank name to the customer-mismatch `Conflict`, leaves all 160 tests green. | Removal M5, M22 below | Parametrise the security test over every raise site in `givers/` and `vault/` (each `InvalidInput`/`Conflict`/`PermissionDenied`), with secrets in every input, and search `str`, `repr`, `__cause__` and `__context__` chains. | Demonstrated |
| F6 | MEDIUM | Nothing tests the master-key wrap nonce. Replacing `secrets.token_bytes` in `LocalKeyVault.wrap` with twelve zero bytes (every data key of every church wrapped under one nonce with one master key: GCM key-stream and GHASH key recoverable) passes all 160 tests. The data-value nonce has a test (M1 fails). | Removal M2 | Unit test: two wraps of the same key for the same church differ in nonce and blob; a Hypothesis test that nonces never repeat across N wraps. | Demonstrated |
| F7 | MEDIUM | No key caching: every `seal`/`open_sealed`/`blind_index` unwraps the data key again. `reseal_step` costs 2 unwraps per value; `rotate_index_key` costs 1 + N unwraps (N givers) inside **one** transaction that holds the church's exclusive key lock, which blocks `find_by_email` (sign-in) and `find_or_create_by_email` (every first gift) until it ends. With the separate key service S6 requires, that is N network calls under the lock. | `vault/sealing.py:258,275,286`; `givers/rotation.py:173-200`; `vault/keys.py:56-66` | Unwrap each key version once per call (the reindexer and resealer already know `version`: load the old and new keys once, use `open_with_key`/`seal_with_key`). | Suspected (performance) |
| F8 | LOW | AAD binds church, purpose, version but not the row or column: within one church a sealed value moved between rows of the same purpose opens (giver A's identity on giver B's row sends B's receipts to A). `email_bidx` is not bound to the sealed identity either. Requires database write access. | `contracts/vault.py:137-139`; `vault/crypto.py:56` | Bind row id into the AAD for row-scoped purposes (contract change), or accept and document. | Suspected (design) |
| F9 | LOW | The wrap AAD omits the data key's kind and version (`giving-wrap-v1|kek_id|kek_version|tenant`); `giving_app` may INSERT into `tenant_keys`, so a seal key's blob inserted as an index key (or a later version) unwraps. Dropping `kek_id` from the AAD also passes every test (M17). | `vault/local.py:132-133`; grant `0001_initial.sql:1873` | Add kind and data-key version to the wrap AAD (needs `KeyVault.wrap` to take them: contract change). | Suspected |
| F10 | LOW | Re-indexing an erased giver is untested: computing the index of `""` instead of random bytes passes all tests (M12). With two erased givers that would also break the unique index mid-rotation. | Removal M12 | In `test_an_index_key_rotation_reindexes_every_giver_in_one_go`, erase two givers and assert neither post-rotation index equals `index_with_key(new_key, "")`. | Demonstrated (test gap) |
| F11 | LOW | One value that will not open (corrupt, wrong purpose) makes `reseal_all` raise on every run; rotation can never complete and there is no skip or report. | `givers/rotation.py:153-159`; `vault/rotation.py:360-363` | Catch `SealedValueDoesNotOpen` per row, record the id (no content) and continue; show it in `rotation_status`. | Suspected |
| F12 | LOW | `service_mac` is derived from the **current** master key: adding master version 2 silently changes every `rate_buckets_global` key, and two processes with different master specs disagree. | `vault/local.py:160-162` | Derive from a fixed version (the lowest, or a separate setting), or document the reset. | Suspected |
| F13 | LOW | `parse_identity` raises `from None`, but `__context__` still holds the `JSONDecodeError`/`UnicodeDecodeError`, whose `.doc`/`.object` is the opened plaintext. Error reporters that walk `__context__` capture it. Only on corrupt data. | `givers/identity.py:72-75` | Do not raise inside the `except`: set a flag in the handler and raise after it, so `__context__` is empty. | Suspected |
| F14 | LOW | S7 ("only the worker that talks to Stripe can unlock a key; every unlock logged") is not enforced at the vault: `open_sealed` opens `PROVIDER_API_KEY` for any caller and records nothing. Enforcement is P04's convention. | `vault/sealing.py:262-278` | Either a separate `open_provider_key` that audits, or a purpose allow-list per caller; at least a test that only `providers/` imports `open_sealed` with that purpose. | Suspected |
| F15 | LOW | Erasure is not crypto-shredding: the old ciphertext (backups, WAL, earlier outbox/statement rows) stays openable because church keys can never be destroyed (hand-back problem 2). Erasure also leaves methods `active` and `processor_customer_ref` set; whether schedules keep charging an erased giver is left to P06. | `givers/api.py:245-278` | Integrator decides: erase should block or remove methods and cancel schedules (P06), and the PLAN wording on erasure should state what backups keep. | Suspected |

Counts: BLOCKER 0, HIGH 1, MEDIUM 6, LOW 8.

## BUILD.md P02, line by line

| Must do / test | Verdict | Where |
|---|---|---|
| `LocalKeyVault` | Done | `vault/local.py:145-225` |
| Data key creation, wrapping, versions | Done | `vault/keys.py:128-183` |
| Rotation: re-seal everything for a church, resumable | Partly. P02's two columns only; P04/P09/P11 resealers not written; four append-only columns can never be re-sealed and data keys can never be re-wrapped under a new master key (hand-back problem 2, true). Resumable: yes for stage 2. | `vault/rotation.py`, `givers/rotation.py` |
| `seal`, `open_sealed`, `blind_index` | Done. Fresh 96-bit random nonce per seal; AAD = `giving-seal-v1|tenant|purpose|version`; HMAC-SHA256 over `purpose|NFC.strip.lower(value)`, per-church index key separate from the seal key. | `vault/crypto.py:49-80`, `vault/sealing.py` |
| Giver records: create, find by email via blind index | Done (upsert, shared lock) | `givers/api.py:136-185` |
| Read identity only through a function taking a `Decision` | Done literally; the gate is forgeable (F1) | `givers/api.py:197-220` |
| Test: A's value will not open as B / other purpose / after tampering | Done (unit Hypothesis + database) | `tests/unit/vault/test_vault_crypto.py`, `tests/integration/vault/test_vault_keys_and_sealing.py` |
| Test: rotation interrupted at any point resumes with nothing lost | Done for re-seal (crash after every unwrap count); index rotation is one transaction and its crash test exists | `tests/integration/vault/test_vault_rotation.py:233-259, 349-361` |
| Test: no plaintext identity or key ever reaches a log | Partly: logs covered; error messages only for six refusals (F5) | `tests/security/vault/test_vault_no_secrets_in_logs.py` |

## Removal experiments (scratch copy, `mutate.py`)

| # | Protection removed | Test run | Result |
|---|---|---|---|
| M1 | Seal nonce random (fixed zeros) | all P02 | Caught: `test_sealing_the_same_value_twice_gives_different_bytes` |
| **M2** | **Wrap nonce random (fixed zeros)** | all P02 | **All 160 passed** |
| M3 | Index purpose (always `giver.email`) | all P02 | Caught: `test_an_index_depends_on_the_key_and_the_purpose` |
| M4 | Key version in open AAD (always 1) | all P02 | Caught: `test_a_sealed_value_opens_to_what_was_sealed` |
| **M5** | **Bank-name refusal message repeats the bank name** | all P02 | **All 160 passed** |
| M6 | Erase seals a real identity instead of `{}` | all P02 | Caught: `test_an_erased_giver_cannot_be_found_or_read...` |
| M7 | `church_of` single-church check | all P02 | Caught: `test_a_method_cannot_be_pointed_at_a_service_transaction` |
| M8 | Erase clears bank names | all P02 | Caught: erasure test |
| M9 | Saved-again method: kind must match | all P02 | Caught: `test_a_method_cannot_be_moved_to_another_giver` |
| M10 | `set_customer_ref` savepoint | all P02 | Caught: `test_the_processor_customer_is_set_once` |
| M11 | `open_sealed` turns `NoDataKey` into `SealedValueDoesNotOpen` | all P02 | Caught: `test_a_value_sealed_for_one_church_will_not_open_for_another` |
| **M12** | **Reindexer: erased giver gets random bytes (replaced by index of `""`)** | all P02 | **All 160 passed** |
| M13 | `from_spec` refuses a repeated version | unit local | Caught |
| M14 | `find_by_email` early `None` with no keys | all P02 | Caught |
| M15 | Index normalisation | all P02 | Caught |
| M16 | Bank-name resealer | all P02 | Caught |
| **M17** | **`kek_id` in the wrap AAD** | all P02 | **All 160 passed** |
| M18 | Lock in `ensure_church_keys` | all P02 | Caught |
| M19 | Control characters refused in emails | unit identity + API | Caught |
| M20 | `reseal_all` loops until nothing is left | all P02 | Caught |
| M21 | Seal logs plaintext at DEBUG | security test | Caught |
| **M22** | **Customer-mismatch `Conflict` carries `PaymentMethodState` and bank name** | all P02 | **All 160 passed** |

The builder's own table (hand-back section 5) was not re-run in full; M6, M8, M9, M18 overlap it and agree.
Tests asserting on mocks or with no assertion: none found. `pytest.raises` breadth: tests use
`InvalidInput`/`Conflict`/`PermissionDenied`/`NotFound`, not bare `Exception`; the security test uses
`GivingError`, which is broad but there the point is the message.

## Contract problems and work-arounds (hand-back section 3)

1. **First keys.** Work-around safe. Nobody calls `ensure_church_keys` yet (grep: only `vault/`, `givers/`);
   P04 sealing a processor key on a new church fails with `NoDataKey` until the integrator calls it.
2. **Cannot re-seal everything / re-wrap.** True. Master-key rotation is incomplete; a compromised church
   key can never be retired from use. Needs a migration (update grant on `wrapped_key`, `kek_id`,
   `kek_version`) and a re-wrap function.
3. **`Resealer`/`Reindexer` not in contracts.** True; move them, with the locking/CAS rule from F4.
4. **`Decision` unbound.** True and understated: also forgeable (F1).
5. **No `LockName` entry.** True; add `giving.vault.keys`.
6. **`tenant_keys` has no trigger.** True; also `giving_app` may INSERT any version (F9). Add a trigger:
   `retired_at` set once and never on the newest version; inserts only `max(version)+1`.
7. **`users.email_bidx`.** Refusal tested and works (Conflict, nothing changed).
8. **`church_of`.** Safe: a church transaction sees one `tenants` row; a service transaction with exactly
   one church would pass `church_of` but row security still hides church tables.

## For the integrator

P02 needs from others:
- Call `ensure_church_keys(conn, tenant, vault=, at=)` in a `tenant_tx` right after `create_church`.
- P04, P09, P11: a `Resealer` each for `provider_accounts.key_sealed`/`webhook_secret_sealed`,
  `users.identity_sealed`/`totp_secret_sealed`, `outbox_emails.params_sealed`; P09 a `Reindexer` for
  `users.email_bidx` (until then index rotation refuses for any church with users). Their writers must hold
  `share_church_keys` or their resealers must compare-and-swap (F4).
- P10/authz: a `Decision` bound to its resource and not constructible outside `authz` (F1).
- P06: decide what erasure does to methods and schedules (F15); P02's `erase` leaves methods active.
- P05/P06: always charge with the giver's `processor_customer_ref`, never the method's (F3).
- Phase 2: `GIVING_MASTER_KEYS` in `core.config`; one `LocalKeyVault` per process; a rotation command
  (`rotate_seal_key` -> commit -> `reseal_all(all resealers)` -> print `rotation_status`; index:
  `rotate_index_key(all reindexers)`), run off-hours because of F7.
- Migration: re-wrap grant and the `tenant_keys` trigger (problems 2, 6).

Others need from P02: `Givers` as `GiversApi`; `seal`/`open_sealed`/`blind_index`; errors
`SealedValueDoesNotOpen`, `WrappedKeyDoesNotOpen` (`InvalidInput`), `NoDataKey` (`NotFound`);
identity JSON format and email normalisation rules (P09 must match them for `users`).

## What held up

- AES-256-GCM with a fresh `secrets.token_bytes(12)` nonce per seal and per wrap; no counter, no reuse path
  in code; re-seal always makes a new nonce. Per-church data keys, separate seal and index families.
- AAD binds church, purpose and key version; the version in the header is the one bound; wrong version,
  wrong church and tampering all raise the same `SealedValueDoesNotOpen` with no detail.
- Wrap binds `kek_id`, master version and church; unwrap length-checks first.
- Blind index: HMAC-SHA256, per-church key, purpose-prefixed message, normalisation shared with
  `clean_email`; 32-byte output, unique per church.
- Key versions: current = highest unretired; `add_key_version` under an exclusive advisory lock; retired
  keys still open; two workers at once tested.
- Rotation: stage 2 batches commit independently and resume from the data itself; tested crash after every
  unwrap count. Index rotation is one transaction and refuses to strand `users`.
- No key or plaintext in any `repr` (`LocalKeyVault`, `WrappedKey`, `Sealed`, `DataKeyInfo.wrapped`,
  `GiverIdentity`, `PaymentMethodState.bank_name`); vault refuses pickle/copy; logs carry ids only; error
  messages name fields, never values (as of this tree).
- All SQL parameterised; dynamic identifiers via `psycopg.sql.Identifier` from fixed tuples. Every query
  filters `tenant_id` and runs in the caller's `tenant_tx`.
- Two first gifts from one address make one giver (upsert); method upsert refuses another giver's method;
  `METHOD_TRANSITIONS` matches the database trigger.
- Coverage 100% line and branch, confirmed.
