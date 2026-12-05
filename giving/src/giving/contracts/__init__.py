# SPDX-License-Identifier: AGPL-3.0-or-later
"""The frozen interfaces and shared data types every package builds against (BUILD.md 4).

Frozen after Phase 0: a package builder may not change anything here. If a contract is wrong,
stop and report it (BUILD.md 2.1 rule 2).

Modules:

``provider``   the payment processor interface and everything it takes and returns
``ledger``     gift, attempt, schedule and adjustment states; the gift status machine
``scheduler``  the retry rules, as data
``vault``      the key vault interface, the sealed-value format and the purposes
``authz``      roles, actions, principals, resources, church policy, decisions, defaults
``audit``      the audit writer interface and the exact hash-chain computation
``email``      the email sender interface, outgoing email and the template kinds
``tenancy``    church, provider-account and switch states, and the settings limits
"""
