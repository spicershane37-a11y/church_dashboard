# Threat model

**Status:** each row names the defence and the tests that prove it, against a pretend processor
only (nothing has run against real Stripe). The Phase 3 reviewers (R2 to R4,
`build-notes/hardening/`) tried each row against the running system; their open findings are
answered in the fix notes there.

| # | Threat | Defence | Proved by |
|---|---|---|---|
| T1 | A bug or attacker makes the program move money | The key cannot refund, pay out, transfer or edit a bank; the interface has no such method; an active account must be probed safe | `tests/unit/test_contracts_provider.py`; `provider_accounts_active_key_is_safe` check; `tests/unit/providers/test_providers_probe.py`; live keys refused: `tests/integration/providers/test_providers_accounts.py` (ADR 0041) |
| T2 | One church reads or changes another church's records | Forced row-level security; `giving_app` cannot bypass it; composite foreign keys | `tests/tenancy/test_separation.py`; `tests/separation/test_cross_church_routes.py` |
| T3 | Code forgets to set the church | Policies fail closed: nothing visible, writes refused | `test_with_no_church_set_*` |
| T4 | A pooled connection carries one church's setting into the next request | Settings are transaction-local; the pool resets connections | `test_two_churches_on_one_pooled_connection_never_see_each_other` |
| T5 | A double charge after a crash or a retry | One row per due date (unique); attempt row written first; idempotency key derived from the row; `unknown` resolved by asking | `test_the_second_gift_for_the_same_schedule_and_date_is_refused`; `test_the_idempotency_key_must_be_derived_from_the_attempt`; `tests/crash/scheduler/` |
| T6 | A succeeded gift's amount is changed afterwards | Trigger refuses it, even for the table owner | `test_a_succeeded_gift_never_changes_its_money_facts` |
| T7 | The record of who looked at what is altered | Append-only triggers, no UPDATE/DELETE grant, hash chain computed by the database | `tests/integration/test_audit_chain.py`; the verifier: `verify-audit`, the daily `audit_chain` job. A rewrite by someone holding the owner login is detected only by comparing with the head in the officers' weekly email (R3; hardening fix A) |
| T8 | A month is signed off while money is missing | Trigger refuses sign-off while a payout that month is pending or mismatched | `test_a_month_cannot_be_signed_while_a_payout_is_unmatched` |
| T9 | A stolen database reveals givers or keys | Sealed identity and keys, per-church data keys, master key outside the database, derived subkeys | `tests/security/vault/`; `tests/unit/vault/test_vault_local.py` |
| T10 | A forged webhook | Signature checked on the raw body with the church's secret; no way to skip it | `tests/unit/providers/test_providers_signature.py`; `tests/integration/webhooks/test_webhooks_receive.py` |
| T11 | Staff learn who gave what | One decision point; small groups hidden; steward must give a reason; every look logged | `tests/separation/test_blindness_walk.py`; `tests/property/authz/` |
| T12 | Someone signs in as a church officer with a stolen email | Officers need an authenticator code as well as the link; sensitive actions need a fresh code; the operator resets an authenticator only after an identity check and the church is told | `tests/auth/`; `tests/ops/test_cli.py` |
| T13 | Secrets or names reach the logs | Data types hide them in `repr`; log-leak test over a whole journey | `test_an_outgoing_email_never_shows_its_address_or_body_in_repr`; `tests/e2e/test_log_leak.py` |
| T14 | A poisoned or invented library | Only the libraries in D6, locked with hashes; `pip-audit` on every change; actions pinned by hash | `scripts/check.sh`; `.github/workflows/giving.yml` |
| T15 | A shadow table hijacks a trigger's query | `giving_app` cannot create tables or temporary tables; trigger functions fix their search path | `test_giving_app_cannot_create_temporary_tables` |
| T16 | Real personal data leaks into the repository through tests | Fake-only factories; a scan fails the build on real-looking keys or emails | `tests/security/test_fixtures_look_fake.py` |
| T17 | Time-dependent code behaves differently in tests and in life | One injected clock; a scan fails the build on direct system time | `tests/security/test_clock_discipline.py` |
| T18 | Rounding errors in money | Whole cents, no floats (scanned), property tests over all amounts and rates | `tests/property/test_money_properties.py`; `tests/security/test_no_floats.py` |

| T19 | A backup holds nothing, or only part, and nobody notices (S26) | `backup` dumps with a login that sees every row, compares every table's count and keeps nothing partial; `restore-check` restores and checks chains, keys and sealed values | `tests/ops/test_backup.py` |
| T20 | A mistyped master key wraps new keys and locks a church out | Every start compares each master key with its stored check value and refuses before doing anything | `tests/integration/vault/test_vault_keycheck.py`; `tests/ops/test_cli.py` |
| T21 | Real money before the outside review | Every live key and live account refused at every entry point | `tests/unit/providers/test_providers_keys.py`; `tests/web/test_church_settings.py` |
| T22 | Pretend and real records mixed | Practice mode only in `trial`; a database remembers its mode and refuses the other | `tests/ops/test_trial.py` |

Not covered yet: denial of service against a church's page beyond the rate limits, card testing
(beyond the rate limits and the minimum gift), a malicious operator (hardening fix A covers
what the operator can do alone), the loss of every copy of the master key (S27: only the
operator's two copies stand against it).
