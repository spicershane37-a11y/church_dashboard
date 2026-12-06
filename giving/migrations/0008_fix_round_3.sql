-- SPDX-License-Identifier: AGPL-3.0-or-later
--
-- Migration 0008: the third fix round (giving/docs/build-notes/fix-round-3.md). 0001 to
-- 0007 are frozen; everything here is additive.
--
-- Safe while the previous program is still running (ENGINEERING-STANDARDS 3.3 item 11): the
-- old program never writes the new stuck kind, and every row it writes is still allowed
-- except a new attempt for a gift whose money already arrived, which is the point.
-- Same rules as before (docs/dev/database-changes.md).

-- =======================================================================================
-- 1. Money that arrived for a gift still open blocks any further attempt (item 1; R3, R4)
-- =======================================================================================

-- A payment that carries one of our own references (the gift or attempt it was made for)
-- but cannot be taken as that gift (it came through an attempt we hold as never sent while
-- the gift is still open, another attempt of the gift is open, the amount or kind differs,
-- ...) is recorded as an unmatched payment naming the gift (claimed_gift_id). From then on
-- the database refuses any new attempt for that gift, and for any gift of the same schedule
-- and due date: the giver has paid for that date once already. A person decides (the
-- officers are alerted; the gift is set aside, stuck kind money_held). The block never
-- lifts: a refund by the church does not make a new charge safe to send.
--
-- 0007's guard, with that one check added on insert.
create or replace function gift_attempts_guard() returns trigger
  language plpgsql
  set search_path = pg_catalog, public, pg_temp
  as $$
  declare
    gift record;
    last_no integer;
  begin
    if tg_op = 'DELETE' then
      raise exception 'attempts are never deleted' using errcode = 'P0001';
    end if;
    if tg_op = 'INSERT' then
      if new.status <> 'started' then
        raise exception 'an attempt is written as started, before the processor is asked'
          using errcode = 'P0001';
      end if;
      select g.status, g.total_cents, g.provider_account_id, g.schedule_id, g.due_date
        into gift from public.gifts g
        where g.tenant_id = new.tenant_id and g.id = new.gift_id
        for update;
      if gift.status not in ('created', 'pending', 'failed') then
        raise exception 'a % gift takes no new attempt', gift.status using errcode = 'P0001';
      end if;
      -- Fix-round-3 item 1 (R3): once money that names this gift is recorded as an
      -- unmatched payment, the gift and its schedule's due date are never tried again.
      if exists (
        select 1 from public.unmatched_payments u
          join public.gifts c on c.tenant_id = u.tenant_id and c.id = u.claimed_gift_id
          where u.tenant_id = new.tenant_id
            and (c.id = new.gift_id
                 or (gift.schedule_id is not null and c.schedule_id = gift.schedule_id
                     and c.due_date = gift.due_date))
      ) then
        raise exception 'money for this gift has already arrived: a person must decide'
          using errcode = 'P0001';
      end if;
      if new.amount_cents <> gift.total_cents
         or new.provider_account_id is distinct from gift.provider_account_id then
        raise exception 'an attempt asks for exactly the gift''s total on the gift''s account'
          using errcode = 'P0001';
      end if;
      select max(a.attempt_no) into last_no from public.gift_attempts a
        where a.tenant_id = new.tenant_id and a.gift_id = new.gift_id;
      if new.attempt_no <> coalesce(last_no, 0) + 1 then
        raise exception 'attempt numbers run 1, 2, 3 ...; this one must be %',
          coalesce(last_no, 0) + 1
          using errcode = 'P0001';
      end if;
      return new;
    end if;
    if new.tenant_id is distinct from old.tenant_id
       or new.gift_id is distinct from old.gift_id
       or new.attempt_no is distinct from old.attempt_no
       or new.kind is distinct from old.kind
       or new.provider_account_id is distinct from old.provider_account_id
       or new.amount_cents is distinct from old.amount_cents
       or new.idempotency_key is distinct from old.idempotency_key
       or new.started_at is distinct from old.started_at
       or (old.payment_ref is not null and new.payment_ref is distinct from old.payment_ref)
       or (old.checkout_ref is not null
           and new.checkout_ref is distinct from old.checkout_ref) then
      raise exception 'an attempt''s request never changes once written'
        using errcode = 'P0001';
    end if;
    if new.status is distinct from old.status
       and not public.attempt_transition_allowed(old.status, new.status) then
      raise exception 'attempt status cannot move from % to %', old.status, new.status
        using errcode = 'P0001';
    end if;
    if old.status = 'not_sent' and new.status = 'succeeded' then
      if new.payment_ref is null then
        raise exception 'an attempt never confirmed succeeds only naming its payment'
          using errcode = 'P0001';
      end if;
      select g.status into gift from public.gifts g
        where g.tenant_id = new.tenant_id and g.id = new.gift_id;
      if gift.status <> 'failed' then
        raise exception 'an attempt never confirmed succeeds only while its gift is failed'
          using errcode = 'P0001';
      end if;
    end if;
    if old.status not in ('started', 'unknown', 'processing')
       and to_jsonb(new) is distinct from to_jsonb(old)
       and not (old.status = 'requires_action' and old.payment_ref is not null
                and new.status in ('succeeded', 'failed'))
       and not (old.status = 'not_sent' and new.status = 'succeeded') then
      raise exception 'a finished attempt never changes' using errcode = 'P0001';
    end if;
    return new;
  end
  $$;


-- The set-aside kind for such a gift (contracts.stuck.StuckKind.MONEY_HELD, subject the
-- gift id): listed for the officers and counted by the daily self-check until the steward
-- explains the payment.
alter table stuck_items drop constraint stuck_items_kind_check;
alter table stuck_items add constraint stuck_items_kind_check
  check (kind in ('checkout_expiry', 'scheduled_gift', 'unknown_attempt', 'provider_event',
                  'payout', 'outbox_email', 'statement', 'sign_in_request',
                  'events_catch_up', 'payout_account', 'ops_job', 'held_attempt',
                  'money_held'));
