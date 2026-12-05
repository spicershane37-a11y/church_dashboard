# SPDX-License-Identifier: AGPL-3.0-or-later
"""The error types shared by every package.

Every error this program raises on purpose is a ``GivingError``. Messages must never contain
a secret, a name, an email address or an amount tied to a person: they reach logs.
"""

from __future__ import annotations


class GivingError(Exception):
    """Base class for every error this program raises on purpose."""


class ConfigError(GivingError):
    """The configuration is missing, malformed or unsafe. The program refuses to start."""


class InvalidInput(GivingError):  # noqa: N818 - reads as a sentence: "raise InvalidInput"
    """A value from outside (a form, a file, a processor) failed validation."""


class InvalidId(InvalidInput):
    """A string that should be an id is not one."""


class MoneyError(InvalidInput):
    """An amount or rate is not a whole, in-range number of cents or basis points."""


class NotFound(GivingError):  # noqa: N818
    """The thing asked for does not exist for this church. Also used for "exists, but not
    yours", so that another church's records cannot be detected."""


class PermissionDenied(GivingError):  # noqa: N818
    """``authz.decide()`` said no."""


class Conflict(GivingError):  # noqa: N818
    """The request clashes with the current state (a duplicate, or a move the status machine
    does not allow)."""


class SwitchedOff(GivingError):  # noqa: N818
    """An off switch (global or for this church) forbids the action."""


class DatabaseError(GivingError):
    """Base class for errors raised by ``giving.db``."""


class UnsafeDatabaseRole(DatabaseError):  # noqa: N818
    """The program was given a database login that could bypass row-level security: a
    superuser, a role with BYPASSRLS, or a role that owns tables. It refuses to use it."""


class MigrationError(DatabaseError):
    """The migration files and the database disagree, or a migration failed."""
