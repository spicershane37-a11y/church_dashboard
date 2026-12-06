-- SPDX-License-Identifier: AGPL-3.0-or-later
--
-- Migration 0005: a held attempt is its own kind of stuck item (the join of I1-web and
-- I1-ops; giving/docs/build-notes/join-web-ops.md). 0001 to 0004 are frozen; this only adds
-- one allowed value to a check.
--
-- An attempt is "held" when its charge failed but its processor payment could not be shown
-- canceled, so it may still take the money: it is kept blocking (requires_action, ledger
-- M2) and never freed for a retry (lead decision after I1-ops; R3). Besides the officers'
-- alert, it is recorded at once as a stuck item set aside (contracts.stuck.StuckKind
-- .HELD_ATTEMPT, subject the attempt id), so the daily self-check counts it every day and the
-- officers' screen lists it until the payment is final (R1).
--
-- Safe while the previous program is still running (ENGINEERING-STANDARDS 3.3 item 11): the
-- old program never writes the new kind, and every kind it writes is still allowed.

alter table stuck_items drop constraint stuck_items_kind_check;
alter table stuck_items add constraint stuck_items_kind_check
  check (kind in ('checkout_expiry', 'scheduled_gift', 'unknown_attempt', 'provider_event',
                  'payout', 'outbox_email', 'statement', 'sign_in_request',
                  'events_catch_up', 'payout_account', 'ops_job', 'held_attempt'));
