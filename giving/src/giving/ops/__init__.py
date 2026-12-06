# SPDX-License-Identifier: AGPL-3.0-or-later
"""Operations (BUILD.md I1): settings, the one wiring of the real services, the operator's
command line, the jobs and their runner, the off switches and the readiness data.

* ``ops.settings``: ``load_settings(env) -> Settings`` (checked at start, secrets hidden).
* ``ops.compose``: ``build_services(...) -> Services`` and ``open_services(settings, ...)``,
  the wiring map in code; the web app builds on the same ``Services``.
* ``ops.jobs``: ``JOBS`` (every job, its cadence and its churches) and ``JobRunner``.
* ``ops.switches``: the service-wide and per-church off switches, audited, and their status.
* ``ops.health``: ``check_health(services) -> Health`` for the readiness page.
* ``ops.commands`` and ``ops.cli``: the operator's commands; ``python -m giving``.

The operator's guide is ``docs/self-host/``; the volunteers' runbooks ``docs/runbooks/``.
"""

from giving.ops.compose import Services, build_services, open_services
from giving.ops.health import Health, check_health
from giving.ops.jobs import JOBS, JobReport, JobRunner
from giving.ops.settings import Settings, load_settings

__all__ = [
    "JOBS",
    "Health",
    "JobReport",
    "JobRunner",
    "Services",
    "Settings",
    "build_services",
    "check_health",
    "load_settings",
    "open_services",
]
