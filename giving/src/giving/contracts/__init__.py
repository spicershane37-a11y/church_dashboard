# SPDX-License-Identifier: AGPL-3.0-or-later
"""The frozen interfaces and shared data types every package builds against (BUILD.md 4).

Frozen after Phase 0: a package builder may not change anything here. If a contract is wrong,
stop and report it (BUILD.md 2.1 rule 2).

Modules (each names the package that implements it and who may call it; the whole map is
``docs/dev/package-contracts.md``):

``common``         pagination: ``PageRequest``, ``Page``, keyset cursors
``states``         church, provider-account, switch and other status vocabularies
``reasons``        every "why" as a code (no free text is ever stored)
``settings``       typed church settings and ``fee_rate_for`` (the one fee-rate rule)
``provider``       the processor interface, the unknown-outcome resolver rule, the factory
``fake_provider``  how tests script ``FakeProvider``
``ledger``         gift, attempt, schedule and adjustment states and machines;
                   ``effective_date_for``; ``LedgerApi`` (P03)
``tenancy``        ``TenancyApi`` (P01): settings, ``require_giving_enabled``, switches
``givers``         ``GiversApi`` (P02): find-or-create, identity behind a ``Decision``
``vault``          the key vault interface, the sealed-value format and the purposes
``authz``          roles, actions, principals, policy, decisions, ``RolesApi`` (P10)
``audit``          the audit writer interface and the exact hash-chain computation (P10)
``auth``           sign-in, sessions, TOTP (P09)
``ratelimit``      rate limits (P09)
``email``          the outbox: ``enqueue_email``, recipients, parameters, keys (P11)
``checkout``       ``CheckoutApi`` (P05)
``scheduler``      retry rules, job locks, ``SchedulerApi`` (P06)
``webhooks``       the webhook address and ``WebhookApi`` (P07)
``reconcile``      ``ReconcileApi`` (P08)
``stuck``          items set aside after repeated failures (R1, R2; ``giving.db.stuck``)
"""
