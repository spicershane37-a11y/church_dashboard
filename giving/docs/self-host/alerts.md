# When an alert arrives

> **Not ready for real money.** This software has been built and tested only against a
> pretend payment processor. An outside human review (Gate A) must come before any real
> money, and the program refuses live processor keys until then.

In this build an alert is a line in the operator's mail file (`configure.md`, "The mail file"):
pass it on to the church by hand until a real email sender exists.

Alerts go to a church's officers by email (to its contact address if it has no active
officer). The operator sees the same problems in `run-due`'s exit code and in `checks`.
Each alert names a code and an id, never a giver's name. Below: what each means and what to
do. When in doubt, turn the thing off first (`off-switches.md`), then find out.

| Alert | What happened | What to do |
|---|---|---|
| `item_set_aside` | something failed five times and was put aside so the rest could go on; the id names it (for a job: the job's name) | `checks` shows it; read the program's log for that job and church; fix the cause; the next success clears it |
| `self_check_failed` | the daily check found books that do not add up, or the audit chain is broken | `checks` lists the findings by code; a broken chain (`verify-audit`) means a record may have been changed outside the program: treat as a security incident (runbook "Something Looks Wrong") |
| `deposit_mismatch` | a payout does not match its lines to the cent, or the processor would not list payouts | the church's Monthly Check runbook; a listing failure clears itself when the processor answers |
| `payout_reopened` | a payout of a signed month changed after sign-off | an officer acknowledges it on the deposits screen |
| `event_failed` | a processor event could not be applied | `checks`; the catch-up job retries; if it stays, look at the event in the processor's dashboard |
| `unmatched_payment` | money arrived that belongs to no gift (a double payment) | an officer decides; a refund is made in the processor's dashboard |
| `unknown_needs_person` / `outcome_never_confirmed` | a charge whose result could not be learned | an officer settles it; never charge again by hand without checking the processor |
| `gift_failed_final`, `gift_skipped` | a recurring gift will not be tried again, or was skipped | the giver is told; nothing for the operator |
| `daily_ceiling_reached` | the day's charges hit the church's ceiling and stopped | check the day's gifts; raise the ceiling only if they are right |
| `provider_key_unsafe` | the processor key can now move money, or stopped working; the church went back to pending | the officer replaces the key with a restricted one |
| `rate_mismatch` | the nonprofit rate check found a fee it did not expect | the treasurer checks the processor's pricing |
| `sign_in_locked`, `authenticator_reset`, `steward_granted`, `policy_changed`, `switch_changed` | a security-relevant change at the church | the officers confirm it was expected; if not, "Something Looks Wrong" |
| `statement_unsent` | a statement email was given up | the giving steward looks the giver up and presses "Email a copy of the YYYY statement"; or downloads it from the same page and posts it |
| `policy_proposed`, `policy_approved` | an officer proposed a privacy change; a second officer approved it | the officers confirm it was expected; if not, "Something Looks Wrong" |
| `late_money_recorded` | money arrived for a gift that was never confirmed | nothing; the gift and the statement now show it |
| `money_held` | money arrived for a gift that could not be taken as that gift | the steward explains the payment on the "Gifts waiting on a person" screen; a refund, if one is due, is made in the processor's dashboard |
| `schedule_not_started` | a first gift was paid but the repeating gift could not be set up | the officers contact the giver; the money is recorded |

**If `run-due` exits `1` every time for the same job**, run `run-job JOB` and read its output:
it lists each church that failed and the code. A code is the kind of error (for example
`conflict`, `provider_error`, `operational_error`, or `items_failed_2` when two items inside the
job failed), never its message; the program's log has a warning line for each failure with the
same codes. The same error can be spelt two ways: `config_error` in a job's report and
`configerror` in an item of the events catch-up (the "Gifts waiting on a person" screen); they
mean the same thing.
