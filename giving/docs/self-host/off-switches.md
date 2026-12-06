# Off switches

Three switches, each for every church at once (service-wide) and for one church. Use them
when anything looks wrong; they are safe to use and quick to undo. Test them regularly
(S21): turn one off with the reason `test`, check `status`, turn it back with `resolved`.

| Name | Service-wide | One church |
|---|---|---|
| `giving` | no new gift of any kind at any church | no new gift at that church |
| `recurring` | no recurring charge at any church | no recurring charge at that church |
| `mail` | no email sent at all; they wait in the queue | no email sent for that church |

```sh
python -m giving status
python -m giving switch global giving off --reason incident
python -m giving switch global giving on --reason resolved
python -m giving switch church SLUG recurring off
python -m giving switch church SLUG recurring on
```

Reasons for the service-wide switch: `incident`, `maintenance`, `church_request`,
`security_review`, `test`, and `resolved` (only for turning back on).

**What each change leaves behind.**

- A service-wide change is written as `switch.global` to the audit log of **every** church
  that is not closed. If any church's entry cannot be written, the command says which and
  exits `1`; the switch itself has already changed.
- A church's switch is written as `switch.church` in that church's log, and its officers are
  emailed that the operator changed a switch.
- **Turning giving off skips that day's recurring gifts for good** (decision 35): they are
  not caught up when giving comes back on. The givers are told.
- With mail off, nothing is lost: emails wait and go when it is turned back on. Sign-in
  links asked for meanwhile may have expired by then; the person asks again.

Officers have the same church switches on their settings screen (giving and recurring),
which is the normal way; the command is for the operator in an emergency or at the church's
request.
