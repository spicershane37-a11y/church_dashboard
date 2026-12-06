# Hardening: fixes after the confirming review (DRAFT)

Fix builder, 2026-12-06, from `9f1a0e7` on `claude/inspiring-gates-79ar6p` (main checkout,
nothing pushed, no pull request, no real processor account touched, no email sent; every
processor call is `FakeProvider`, every email goes to the outbox or a mail file). Work list:
the findings N1 to N14 of `CONFIRM.md` and its 11 "partly fixed" originals. Items are in the
order of the brief.

Commits (oldest first): `8a0dd21` (the review's defect tests become collected tests, renames
only), `60a7d7b` (items 1, 2, 3), `a6dea2d` (item 4), `af60cae` (items 5 to 8), `8f9b27d`
(item 9, N13), `f4d6b97` (item 10: guides, security model, practice walk-through test),
`6d46f85` (older tests follow migration 0012; the waits each on their own), `4ec5973` (the
digest's verify-audit values; tests follow the digest to the contact address), `3794a2b`
(removal proof 7's test), `1d3200a` (`test_fixed_edges.py`: every refusal and fallback
of the new code; `ChurchRoles.remove_role` now refuses an officer in effect itself; code no
path reached removed), and this note.

## 1. N1: who may be the second person; the account-change waits; stop links

**Rule.** `officer_eligible(candidate, proposer, at)` (0012) is true only if the candidate
has been an officer in effect for 7 days **and** `officers_related(candidate, proposer,
least(at, db_now()) - 90 days)` is false. `officers_related` is a recursive walk over the
church's own record (`role.granted` by, `user.authenticator_reset` by, `manage_users`
invitation by), **undirected and transitive**: A brought in B, B reset C, so A and C are
linked. Only `church_change_decide` approves, and it asks `officer_eligible`.

**Account change** (`church_change_due_at`): due no sooner than
`church_change_announced_at` (the moment the **last** copy of the change's alert codes,
every officer's, every officer removed in the last 30 days and the contact address's
`:contact` copy, has a delivery record) plus 72 hours if an eligible officer approved, 7 days
otherwise (lapses as before); 14 days after announcement if any officer was removed within
30 days; never while a contact-address change is open (`null`); never sooner than 30 days
after a contact change took effect. A church with no contact address never gets one through.

**Stop links.** Every alert in `STOP_LINK_ALERTS` (account change proposed/approved,
contact change, officer removal) carries `/c/{slug}/stop/{token}`, a fresh 32-byte token per
recipient; the database stores only its keyed MAC (`stop_tokens`, guard: `used_at` set
only by `church_change_stop`, no deletes). GET shows a confirm page (no change on GET); POST
cancels the change, marks the token used and queues `CHANGE_STOPPED` to every officer,
recent former officer and the contact address. Valid for the change's whole life; used once;
same page for an unknown, used or finished token; limited per address (10/hour) and per
church (100/hour). Separation tables (`tests/separation/`) list the two routes; they are
checked for cross-church use, enumeration, rate limit and no leak.

**Contact address.** Never changes at once (even approved): 7 days after its alert (to the
old address, with a stop link) was delivered; approval only records the second person.

Tests: `tests/hardening_confirm/test_fixed_second_person.py`, `test_fixed_waits.py`,
`test_fixed_clock.py`; `tests/web/test_account_change.py`, `test_fix_a_edges.py`.

## 2. N2: removing, disabling or lowering an officer

**Rule.** `role_remove` refuses an officer role in effect; `users_guard` refuses disabling a
user who is an officer in effect (except the owner login, used only by migrations and
tests). The only ways: `church_change_propose_removal` (kind `officer_removal`, `removal` =
`remove_role` or `disable`) which waits 24 hours after every officer (the subject too) and
the contact address got the alert with its stop link, and which any officer, the subject
included, can cancel on the screen or by link; or `officer_self_removal` (the officer
themself, at once, announced to everyone after). Never the last active officer. Removed
officers (`recently_removed_officers()`, 30 days) keep getting account and contact alerts
with stop links. An account change within 30 days of a removal waits 14 days.

Tests: `test_fixed_second_person.py` (removal waits and tells, refusals, self-removal,
former officers told, 14-day wait), `test_fixed_edges.py` (each refusal; a former officer
who came back gets one copy; a former officer whose address will not open is recorded).

One behaviour note: a change of an at-once mode (a first account, a new key for the same
account) is never left open by the program. One left open by calling the database's functions
directly is now announced like any other by the change-applying job (before, it was skipped):
that only tells more people.

## 3. N11, N12: waits from real delivery, on the database's clock

**Rule.** Every wait above counts from `outbox_deliveries.sent_at`, a row the mail sender
writes when the sender really accepted the message, with a MAC under the church's audit key
(`vault.church_mac`, purpose `DELIVERY`); the database guard accepts it only for an outbox
row already `sent` and with `sent_at` within 60 seconds of `db_now()`; append-only. The job
that applies changes checks the MAC of every delivery the wait counts and, if one does not
check, does not apply and alerts (`DELIVERY_NOT_PROVEN`). While the mail switch holds or
sending fails, there is no delivery row: nothing progresses. All times in the change
functions are `db_now()` (`proposed_at`, `decided_at`, `applied_at`); `is_active_officer`
uses `least(at, db_now())`; `role_grant` waits from `greatest(at, db_now())`;
`policy_proposals_clock_guard` holds privacy waits to the database clock. The comment that
invited raising `audit_future_allowance` is replaced: it changes only by a migration.

Tests: `test_fixed_clock.py`, `test_fixed_waits.py`.

## 4. N3: the program's database login alone is not enough

- Sessions, sign-in links, stop links and confirm links are stored as `token_mac` (HMAC under
  a vault-held key, `auth/tokens.py`), not bare hashes: a row written by the database login
  opens nothing.
- An account is opened by `DefaultProviderFactory` only if it is `pending` or carries an
  activation MAC (`providers/activation.py`; table `account_activations`, append-only)
  written by the program when the change applied, or was in use before 0012
  (`accounts_before_0012`, written only by the migration). Otherwise `AccountNotConfirmed`,
  nothing charged, and the daily self-check alerts `ACCOUNT_NOT_CONFIRMED`.
- Delivery MAC evidence as in item 3.
- `docs/security-model.md` rewritten: "Who can do what alone" (below).

Tests: `test_fixed_db_login.py`, `tests/integration/auth/*`.

## 5. N4: audit anchor

`audit_anchors` (one row per church, forward-only guard) holds a MAC over (head seq, head
hash, count of MACed entries) under the audit key; the writer moves it with each sealed
entry. `verify-audit` reports `ANCHOR_BAD`, `ANCHOR_CUT`, `ANCHOR_LOST`, `MAC_MISSING`,
`MACS_FEWER`; `--expect-head SEQ:HASH` and `--expect-count N` compare with the weekly digest,
which now goes to the contact address too and says the head and the sealed count. Monthly
Check runbook step 7 says how. Inherent remainder: a superuser who kept an old anchor and
everything up to it can put that back; only the digest email outside the server shows it.

Tests: `test_fixed_audit_cut.py`, `tests/integration/audit/*`.

## 6. N5: "This was not me"

Stops only that gift and blocks only the card that gift used (`_DISOWNED_METHOD`). Unconfirmed
gifts in someone's name: 10 a day per email address (`UNCONFIRMED_GIFT_PER_EMAIL`). The
statement and Manage My Giving say how many gifts wait for confirmation. **Not done:** a limit
per payer fingerprint (see the end).

Tests: `test_fixed_not_mine.py`.

## 7. N6, N10: the operator

`invite-officer` refused if the church has any officer account active or invited
(`role_grant` refuses an operator grant then, in the database too). `create-church` needs
`--contact-email`, refused if it equals `GIVING_OPERATOR_EMAIL`; the officer's address may
not be the contact address. The command says who was told and prints the full sign-in
address. `operator.access` is written in every church a command touches (backup,
restore-check, run-job, resumed rotation); a command that cannot record it exits 1.

Tests: `test_fixed_operator.py`, `tests/ops/test_cli.py`.

## 8. N7: the backup login

`setup-database` revokes `pg_advisory*` functions from PUBLIC and grants them to the
program's login only; `giving_backup` gets connection limit 2,
`default_transaction_read_only`, `lock_timeout` 5 s, `idle_in_transaction_session_timeout`
10 min, `statement_timeout` 2 h. Other logins checked: the program's login (`giving_app`)
needs the locks; the owner is used only by migrations; no other login is made.

Tests: `test_fixed_backup_login.py`, `tests/ops/test_backup.py`.

## 9. N8, N13, N14

- N8: every church user's own gifts (not only staff roles) count as nobody toward the
  small-group rule (`authz/people.py`). `test_fixed_small_group.py`.
- N13: restore into `<name>_restoring`, drop a leftover, rename when complete; a new master
  key version must be confirmed with `confirm-master-key` before the program uses it.
  `tests/ops/test_backup.py`, `tests/integration/vault/test_vault_keycheck.py`.
- N14: repeating givers are asked to set up again 7 days after the change took effect, in the
  same mail that tells them it is complete (`send_after`). `test_fixed_second_person.py`.

## 10. N9: guides

`trial.md` and `install.md` turn giving on (the switches step); runbooks updated
(officer-changing, change-the-account, monthly-check, giver-stop-or-change,
something-looks-wrong, year-end, send-statement-again); `configure.md`, `keys.md`,
`backup-restore.md`, `run.md`, `upgrade.md`. `tests/ops/test_trial_walk_through.py` reads the
commands and screen steps from `trial.md` and runs them in order against a new, empty
database with the practice processor, ending with a receipt in the mail file.

## 11. The 11 partly fixed originals

| Original | Now |
|---|---|
| R2 F1 operator invite | Fixed: refused for any church with an officer account (N6). |
| R2 F11 smaller gaps | Partly: S20 signing, S18 scan scope still open (outside this list); removal proofs done for every new protection here. |
| R3 F1 one officer moves money | Fixed for one officer (N1, N2, N3). Two unlinked colluding officers remain: inherent, told at every step. |
| R3 F2 officer grants | Fixed in rule (symmetric, transitive, removals wait). Grants still wait 24 h on the database clock, not from proven delivery (see below). |
| R3 F3 operator makes themselves officer | Fixed for new churches too (N6). |
| R3 F5 deposit totals | Leaders and every church user fixed (N8); bank amount and several cards inherent (threat model T23). |
| R3 F7 superuser rewrites history | Anchor (N4); the kept-old-anchor case inherent, shown only by the digest email. |
| R4 3 trial | Fixed and run by a test (N9). |
| R4 8 sign-in address | Fixed: the CLI prints the full address. |
| R4 15 Monthly Check head | `verify-audit --expect-head/--expect-count`, digest to the contact address; a mail file on the server is not an anchor (said in the runbook). |
| R4 34 release, changelog | CHANGELOG entry added (below); a release process is the lead's. |

## Migration 0012 (`migrations/0012_confirm_fixes.sql`)

`db_now()`; comment on `audit_future_allowance`; `officers_related`; replaced
`is_active_officer`, `officer_eligible`, `role_grant`, `role_remove`, `users_guard`;
`church_changes`: kind `officer_removal`, mode `self`, columns `subject_user`, `removal`,
constraints, one open change per (church, kind, subject); tables `outbox_deliveries`,
`stop_tokens`, `account_activations`, `accounts_before_0012`, `audit_anchors`,
`audit_rules_from` (each RLS ENABLE + FORCE, tenant policy, revoked from PUBLIC, guards
append-only or forward-only, no truncate); functions `church_change_alert_codes`,
`church_change_announced_at`, `church_change_due_at`, `recently_removed_officers`,
`church_change_propose_removal`, `officer_removal_do`, `officer_self_removal`,
`church_change_stop`; replaced `church_changes_lapse`, `church_change_propose`,
`church_change_decide`, `church_change_drop`, `church_change_apply`; trigger
`policy_proposals_clock_guard`. Every function has its `search_path` fixed; those that write
protected tables are `security definer` owned by the owner login. Not safe with the old program running (it says so).

## Who can do what alone

| Who | Can alone | Cannot | The church is told |
|---|---|---|---|
| One officer (screens) | Propose; leave at once; stop any change | Move the money, add or remove an officer, change the contact address at once or without others told | Every step, every officer, recent former officers and the contact address, with stop links |
| Two colluding unlinked officers | Move the money after 72 h from proven delivery | Do it unseen or sooner | Every step, contact address too; givers asked to re-set up only 7 days later; Stripe's own mails; deposits stop |
| Program DB login, no keys | Stop or delay changes, withhold mail, read rows, forge job state | Make a session or link, start a wait, make an account the program charges, cut the record unseen | Changes that never happen; `ACCOUNT_NOT_CONFIRMED`, `DELIVERY_NOT_PROVEN` alerts; missing digest |
| DB superuser, no keys | All above; write any table; cut the record | Make any MAC: sessions, deliveries, activations, anchors | `verify-audit`, daily check, restore-check refuse a cut; only the digest email shows a restored old anchor |
| Operator with the master keys | Everything (inherent) | Nothing software can stop | Mails already delivered, Stripe's mails, the bank; this is said plainly in `security-model.md` |

## Removal proofs (R7)

Each protection removed in a copy under `/tmp/cfix-scratch/mut/` (never in the repository),
its tests run (`/tmp/cfix-scratch/mutate.py`). First run: 33 of 42 caught. The 9 not caught
were answered: tests strengthened (2: link at 40 days; 7, 8, 10, 11, 12: `test_fixed_waits.py`;
30: role settings reset by the fixture; 35: test at +73 h). Rerun of the nine: 2, 8, 10,
11, 12, 30, 35 caught; 7 was still masked by the contact-copy check, so `test_an_officers_copy_not_delivered_holds_the_change` was added and 7 is now
caught. **41 of 42 caught; the one left is equivalent:**

- 13 (stop token used once): the `used_at is null` check is redundant with the change's own
  status (a used token's change is already cancelled, and the function refuses a closed
  change). An equivalent removal; kept as a second guard.

All removals, final result (the one-line removal is in `mutate.py`):

| # | Protection removed | Result |
|---|---|---|
| 0 | transitive second-person rule (reach only direct links) | caught |
| 1 | symmetric second-person rule (one direction only) | caught |
| 2 | 90-day window (30 days) | caught |
| 3 | role_remove refuses an officer in effect | caught |
| 4 | users_guard refuses disabling an officer | caught |
| 5 | officer_self_removal checks the actor is the officer | caught |
| 6 | removal: the web asks for a change, not a direct disable | caught |
| 7 | announced: every copy delivered | caught |
| 8 | announced: the contact address's copy required | caught |
| 9 | due: 14 days after a removal | caught |
| 10 | due: no account change while a contact change is open | caught |
| 11 | due: 30 days after a contact change | caught |
| 12 | contact change waits 7 days (72 hours) | caught |
| 13 | stop token used once | not caught (equivalent) |
| 14 | stop link rate limit | caught |
| 15 | former officers are told | caught |
| 16 | the sender records deliveries | caught |
| 17 | the job checks delivery MACs | caught |
| 18 | the factory checks the activation MAC | caught |
| 19 | tokens stored keyed (bare hash instead) | caught |
| 20 | account changes ask givers 7 days later (N14) | caught |
| 21 | policy wait on the database's clock | caught |
| 22 | is_active_officer bounded by the database's clock | caught |
| 23 | role_grant waits from the later clock | caught |
| 24 | delivery records only for a sent email | caught |
| 25 | not mine blocks only the disowned gift's own card | caught |
| 26 | unconfirmed gifts limited per address | caught |
| 27 | statement says gifts wait | caught |
| 28 | every church user counts as nobody | caught |
| 29 | advisory locks revoked from PUBLIC | caught |
| 30 | backup login settings | caught |
| 31 | verifier: anchor checks | caught |
| 32 | verifier: every program entry has a MAC | caught |
| 33 | anchor only moves forward | caught |
| 34 | the writer moves the anchor | caught |
| 35 | operator refused while an officer is invited (database) | caught |
| 36 | operator refused while an officer is invited (command) | caught |
| 37 | contact address not the operator's | caught |
| 38 | run-job records operator.access | caught |
| 39 | restore under its own name | caught |
| 40 | new master key confirmed by hand | caught |
| 41 | practice guide turns giving on | caught |

## Final check

`bash scripts/check.sh` on a fresh database (its own cluster), at `1d3200a`: ruff, format,
`mypy --strict`, bandit, pip-audit clean; **6027 passed** in 26 min 29 s; coverage 100% line
and branch overall (18450 statements, 4278 branches) and for `core/` and `db/` alone.
"All checks passed." This note is the only change after it.

## CHANGELOG

Entry added under "Security (fixes after the confirming review, DRAFT)" in `CHANGELOG.md`.

## Not done, and why

- **Per-payer fingerprint limit on unconfirmed gifts** (N5): the payer's fingerprint
  (`gifts.payer_key`, 0011) is known only after the payment went through, when the gift has
  already been given; a limit then would mean holding a paid gift or not sending its receipt.
  That is a choice of behaviour, not a protection to add quietly, so it is left to the lead.
  The per-address limit, "not mine" for that gift and card, and the statement's waiting line
  are in.
- **Officer grants wait 24 h on the database clock, not from proven delivery.** Removals,
  account and contact changes count from delivery; grants kept 0009's 24 h (now on
  `db_now()`). Making them a change like removals is a larger screen change.
- **`audit_future_allowance` can be replaced by the owner login** (the tests do so for their
  clock); the program's login cannot. A self-hoster with the owner login can change anything.
- Inherent limits (two colluding officers, superuser with an old anchor, operator with keys)
  are stated in `security-model.md` and `threat-model.md` T19 to T30.
