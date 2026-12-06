# SPDX-License-Identifier: AGPL-3.0-or-later
"""Defects found by I2: tests that FAIL on the current code and show one defect each.

These files are named ``defect_*.py``, so ``pytest`` does not collect them and the check
passes. Run one by naming it, for example::

    .venv/bin/pytest -q tests/e2e/defects_found/defect_blind_giving.py

Each defect is described in ``docs/build-notes/i2-e2e.md`` section 4 (severity, steps, owner).
When the defect is fixed, rename the file to ``test_*.py`` (and move it beside the tests it
belongs with) so that it guards the fix.
"""
