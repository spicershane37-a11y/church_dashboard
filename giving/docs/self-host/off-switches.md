# Off switches

> **Not ready for real money.** This software has been built and tested only against a
> pretend payment processor. An outside human review (Gate A) must come before any real
> money, and the program refuses live processor keys until then.

Three switches, each for every church at once (service-wide) and for one church. Use them when
anything looks wrong; they are safe to use and quick to undo. Test them regularly (S21): turn
one off with the reason `test`, check `status`, turn it back on with the reason `resolved`.

| Name | Service-wide | One church |
|---|---|---|
| `giving` | no new gift of any kind at any church | no new gift at that church |
| `recurring` | no recurring charge at any church | no recurring charge at that church |
| `mail` | no email sent at all; they wait in the queue | receipts, notices and statements wait; **sign-in links, alerts to officers and operator notices still go** |

```sh
.venv/bin/python -m giving status
.venv/bin/python -m giving switch global giving off --reason incident
.venv/bin/python -m giving switch global giving on --reason resolved
.venv/bin/python -m giving switch church SLUG recurring off
.venv/bin/python -m giving switch church SLUG recurring on
```

Reasons for the service-wide switch: `incident`, `maintenance`, `church_request`,
`security_review`, `test`, and `resolved` (only for turning back on; the program also accepts
the other reasons for turning on, so write the true one).

**What each change leaves behind.**

- A service-wide change is written as `switch.global` to the audit log of **every** church that
  is not closed. If any church's entry cannot be written, the command says which and exits `1`;
  the switch itself has already changed.
- A church's switch changed by the operator is written as `switch.church` in that church's log,
  and its officers are emailed which switch, which way, and that the service operator did it
  (for example "The service operator turned the church's mail off."). A change an officer makes
  on the Off switches screen is written to the log too.
- **Turning giving off skips that day's recurring gifts for good** (decision 35): they are not
  caught up when giving comes back on. The givers are told.
- With mail off, nothing is lost: emails wait and go when it is turned back on.
- A church's own mail switch never holds back sign-in links, so an officer who turns it off can
  still sign in to turn it back on. The **service-wide** mail switch holds back everything,
  sign-in links too: links asked for meanwhile expire (15 minutes), and the person asks again.

Officers have the same church switches on their "Off switches" screen (giving, recurring and
mail), which is the normal way; the command is for the operator in an emergency or at the
church's request.
