# SPDX-License-Identifier: AGPL-3.0-or-later
"""DEFECT (R2 finding F4; ENGINEERING-STANDARDS S26). Named ``defect_*`` so it is not
collected: it FAILS on the real code.

``docs/self-host/backup-restore.md`` says to back up with ``pg_dump --format=custom`` **as
giving_owner**. Every church table has ``FORCE ROW LEVEL SECURITY`` (S1), which binds the
owner too, so ``pg_dump`` (which runs with ``row_security = off``) stops with "query would be
affected by row-level security policy" on the first church table. With
``--enable-row-security`` it would succeed but copy **no church rows** (no ``app.tenant_id``
is set). Either way the documented daily backup does not back up the churches' data, and the
documented weekly restore test is the only thing that would notice.

Needs ``pg_dump`` on the PATH. Run with: pytest tests/hardening_r2/defect_backup_as_owner.py
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from giving.core.clock import FakeClock
from giving.db.pool import Pool
from tests.conftest import TestDatabase
from tests.fixtures.factories import make_church

pytestmark = pytest.mark.db


def test_the_documented_backup_as_giving_owner_works(
    test_db: TestDatabase, app_pool: Pool, clock: FakeClock, tmp_path: Path
) -> None:
    pg_dump = shutil.which("pg_dump")
    assert pg_dump is not None, "pg_dump is needed for this test"
    make_church(app_pool, clock)
    out = tmp_path / "giving.dump"
    result = subprocess.run(
        [pg_dump, "--format=custom", f"--file={out}", test_db.owner_url],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
