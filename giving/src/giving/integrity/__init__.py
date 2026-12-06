# SPDX-License-Identifier: AGPL-3.0-or-later
"""What every protected row's MAC binds, in one place, and what happens to a row that fails
(fix-integrity items 1 and 2; ``vault.integrity`` makes and checks the MACs).

* ``giving.integrity.rows``: one constructor per protected table, naming exactly the fields
  its MAC covers (the list in ``docs/build-notes/hardening/fix-integrity.md`` is this file).
* ``giving.integrity.events``: a row that fails is hostile: refused by the caller, recorded
  once in ``integrity_events`` and alerted to every officer and the contact address.

Calls nothing outside ``contracts``, ``core``, ``db`` and ``vault``.
"""
