# Security model, in plain words

**Status:** describes what the program does now. Everything here is built and tested against a
pretend processor only; none of it has been independently reviewed, and nothing has run
against real Stripe. Not ready for real money: an outside human review (Gate A) comes first.

## What we promise, and what we do not

We will say: the code is open; what was reviewed, by whom and when; what the operator can
and cannot see; that it has not been formally certified. We will not say "bank-level
security", "fully audited" or "nobody can ever see your giving".

## Money

- The church is the merchant on its own Stripe account. Money never passes through this
  program or anyone running it.
- The program refuses a full-power Stripe key. It accepts only a restricted key, and proves
  that the key cannot refund, pay out, transfer or change the bank account before a church
  can go live. The database refuses to mark an account active otherwise.
- Refunds are made by a church officer in Stripe's own dashboard, never by this program.
- In this version every live key and every account in live mode is refused (ADR 0041). The
  probe and the refusals have been tested only against imitations of Stripe's answers.
- What the key may do, and what a stolen key could still do (charge saved methods to the
  church's account, read names on Stripe's pages): `self-host/processor-key.md`.

## Keeping churches apart

The database itself keeps each church's records apart (see `architecture.md`). If the
program forgets to say which church it is working for, the database shows nothing.

**What separation does not hide (accepted, review L4):** the program's database login can
see PostgreSQL's own statistics, which count the rows in each table across all churches
(for example "40,000 gifts in total"). It cannot see any row, any value, or which church a
count belongs to. Per-column statistics, which could show values, are hidden from it.

## Blind by default

- Staff and leaders see totals, not who gave what. A total from fewer than three givers is
  hidden. Each church can change these defaults in its policy.
- A named giving steward can open one giver's record to fix a problem, must type a reason,
  and every look is recorded in a log that the program cannot change or delete.
- Blind does not mean the records do not exist: the church must be able to answer a giver,
  the IRS, an auditor or a court.
- Totals count money that has reached the church's bank, each month by the deposits dated
  in it. A bank deposit's amount is on the church's bank statement anyway, so a deposit
  holding one gift tells that gift's amount (less the fee). This is inherent and accepted.
- A deposit that also holds a payment that is no gift (for example a giver who paid twice)
  is counted in no total until the steward explains that payment. Only the steward can, with
  a reason, and it is recorded; officers see only that the deposit has something to explain.
  Once it is explained, the deposit's gifts are counted, and the bank amount less those
  gifts tells the size of the extra payment (less the fee). Accepted by the lead (build
  notes, fix round 3, item 4).
- **The Stripe dashboard is a hole in "blind":** anyone with a login to the church's Stripe
  account can see every giver and amount. Churches should keep very few Stripe logins.

## What is stored, and how

- Card and bank numbers: never. Only Stripe's reference, the brand, the last four digits,
  and whether a card is debit or credit.
- Givers' names and emails: sealed (encrypted) with a key that belongs to that church, which
  is itself locked by a master key held outside the database. A sealed value copied to
  another church, or to another table, column or row of the same church, will not open
  (migration 0013; a value sealed before it opens only where the migration found it).
  Looking a giver up by email uses a keyed scramble of the email that cannot be turned back.
- Stripe keys and webhook secrets: sealed the same way.
- Webhook messages: only the event id, type and object reference; never the body.
- Sign-in links, sessions and the "Stop this change" links: only a keyed MAC of the token,
  under a key the key vault holds (migration 0012), and the row itself carries a MAC binding
  the church, whose it is, what kind, its times and its step-up state (migration 0013). A
  copy of the database cannot be used to sign in, and a row written, changed or moved by
  someone without the master keys is not a session.
  Authenticator codes work once.
- The wording each giver agreed to (which names them and their bank): sealed, with its
  fingerprint. A bank's name: sealed.
- Reasons ("why did the steward look?"): a code from a fixed list; anything a person typed
  is sealed. The record of who did what holds ids and codes, never names or sentences.
- A stolen copy of the database should show no usable keys and no names. It still shows each
  pseudonymous giver's gifts (amounts, funds, dates), the church profiles and the processor's
  references.
- Master keys are never used directly: wrapping, the cross-church counters and the key check
  each use a key derived under its own label. A wrong master key is refused before anything is
  done (`self-host/keys.md`).
- Backups hold the sealed values sealed; reading them needs the master keys, kept apart. The
  backup login can read every row and write nothing (`self-host/backup-restore.md`).

## Sign-in links (for the outside reviewer)

**What is built.** A giver signs in with a link we email; a church user needs the link and
an authenticator code, always. The link's token is 32 random bytes; we store only its keyed
MAC (a key the vault holds), never the token or a bare hash of it.
It works once and for 15 minutes. Opening the link does nothing by itself: the page it opens
shows a button, and only pressing that button (a form posted to us, with the token in the
form) signs the person in. So a mail scanner or a link preview that fetches the address does
not use the link up and does not sign anyone in. Asking for a link does the same work
whether or not the email is known, and links are limited per email and per network address.

**Why the token is still in the address.** Taking it out of the address entirely needs either
a part after `#` read by a script (our pages run no script: the content policy forbids it) or
a short code the person types (a different sign-in design). The lead decided to keep the
link as it is (fix round 3, item 5). What keeps the address from spreading:

- the program never writes the address of a request to its logs: our own request line names
  only the route's pattern, and the program **refuses to start** if the web server's access
  log would still write (`giving.web.serve`, `create_app`; build notes fix round 2, D4);
- every page is sent with `Referrer-Policy: no-referrer`, so the browser does not pass the
  address on to any other site, and with `Cache-Control: no-store`, so it is not kept in a
  shared cache;
- the token works once and for 15 minutes, and only through the posted form.

**What remains (residual risk, accepted).** The address, with the token, can still be seen:

- in the person's own email and browser history, on their device;
- by anything between the person and us that records full addresses: a proxy or load
  balancer **in front of** the program with its own access log turned on (`run.md` warns the
  person who installs it to turn that off), or a company or school network that inspects
  encrypted traffic;
- by a mail service or security scanner that follows links: it sees the page with the button,
  and could press it only by posting the form, which ordinary scanners do not do.

Someone who obtains an unused link within its 15 minutes can sign in as that giver (a giver
needs nothing else), and can then see that giver's own gifts and change or stop their
repeating gifts. They cannot see anyone else's giving. A church user's link alone is not
enough: their authenticator code is also needed. A typed code instead of a link would close
the address paths above; it is a change of design, flagged for a later decision.

## What the operator can and cannot see

The operator of a shared service **cannot be fully blind**: to run recurring gifts the
service must unlock each church's key, and to send statements it must unlock names. The
honest target: nothing readable in a stolen database or in logs; no standing access to live
data; every emergency access recorded in the affected church's own log and the church told.
Whoever controls what code runs could still read. A church that cannot accept that should
run its own copy.

### Who can do what alone (DRAFT, after the integrity leftovers)

This list is meant to be honest, not reassuring. It claims only what a test shows; each row
names its tests (paths under `giving/tests/`). Five kinds of access are separate here; a
person can hold more than one.

**How the program stops someone who can write the database (migration 0013).** Every fact a
security decision depends on carries a keyed MAC that only the key vault can make
(`vault.integrity.row_mac`): sessions, sign-in and stop links, each user's status, each role,
the contact address, every proposed change and each of its steps (who proposed and approved
it, in which session, who had to be told then, that it took effect), every queued email and
the proof it was handed to the mail sender, account activations and the record's anchor.
The program checks it every time it uses the row; a row that fails is refused, recorded and
alerted. Every sealed value is bound to its table, column and row, so a value copied to
another row does not open. The change-applying job works out by itself who had to be told,
counts the wait from proven deliveries to each of them, and checks the whole record first.

**Deleted and replayed rows (migration 0016).** A row MAC cannot show that a row is missing,
or that a complete older row was put back. So each church's protected state is also one
signed set, its manifest: every user's status, every role, the contact address, the privacy
policy, the payment account in use, and every change and policy proposal with its state,
under a MAC with a version that only moves forward. The program signs it again in the same
transaction as each change it makes, and compares the rows with it before each decision: on
every request (the user's status and roles), every use of the policy, every time the payment
account is opened, before deciding who must be told, before the job lets any change take
effect, and in the daily check. Any difference is refused, recorded and alerted. What it
cannot show, inherent: the owner putting back the church's whole protected state with an
older manifest, consistently. Only the weekly digest, kept outside the server, shows that
(it carries the manifest's version and fingerprint).

| Who | Can alone | Cannot (shown by) | What the church would see |
|---|---|---|---|
| One officer, through the screens | Propose any change; stop or cancel any change; leave | Move the money at once or unseen (`web/test_account_change.py`, `real_clocks/test_flows_on_real_clocks.py::test_a_new_account_takes_effect_after_its_wait`); remove, disable or reset another officer at once, or take anyone out of the emails (`hardening_confirm2/test_fixed_reset_and_stop.py::test_resetting_the_other_officer_does_not_leave_them_out`, `hardening_integrity/test_reset_and_stop_links.py`, `hardening_confirm/test_fixed_second_person.py`) | Every step, by email to every officer (recent former and reset ones too) and the contact address, with stop links |
| Anyone on the internet | Post made-up stop tokens | Make a real stop link answer "too many tries" (`hardening_confirm2/test_fixed_reset_and_stop.py::test_the_contact_address_can_stop_a_change_whatever_others_post`, `hardening_integrity/test_reset_and_stop_links.py::test_a_real_token_works_whatever_was_posted_before`) | Nothing: wrong tokens get the same page |
| Whoever reads the contact mailbox | Pause any change, as often as it likes, while the church has one officer | Stop a change for good once two unlinked officers approved it three times (`hardening_integrity/test_contact_stops.py`) | "The church's contact address stopped a change"; after the third, "will take effect in 30 days" every week |
| Two officers acting together, not linked in the record | Move the money 72 hours after every officer and the contact address were proven told | Do it unseen or sooner (`web/test_account_change.py`) | Every step, at the contact address too; Stripe's own emails; deposits stop |
| The program's database login (`giving_app`), no master keys | Read every row (sealed values stay sealed); stop or delay changes; withhold mail; refuse service: one key row the vault cannot open stops that church's MACs, so its giving and officers' sign-in links stop too, not only its changes (CONFIRM-3 Y11); call the change and policy functions round the program, which holds that church's changes and puts its privacy policy to the narrowest until officers agree one again | Make a session, sign-in link or stop link, from scratch or by copying or changing a row (`hardening_confirm2/test_fixed_db_login.py::test_a_giver_session_moved_onto_an_officer_is_no_session`, `hardening_integrity_2/test_attack_matrix.py`, the `giving_app` cases); make a role, a proposal, an approval, a delivery or an activation the program accepts (same file, and `hardening_confirm2/test_fixed_db_login.py::test_the_database_login_cannot_send_a_changes_alerts_to_itself`); change the privacy policy in force (`hardening_integrity_2/test_policy_rows.py::test_a_policy_set_by_calling_the_database_functions_is_never_used`); get an email sent that the program did not queue (`hardening_integrity/test_attacks_on_protected_rows.py::test_an_email_row_written_round_the_program_is_never_sent`); silence an integrity alert by recording the row first (`hardening_confirm3/test_c3_db_login.py`) | "A record failed its check and was refused"; changes that never take effect; the narrowest privacy policy; a missing weekly digest |
| The database owner or superuser, no master keys | All of the above; write any table, switch its own tables' triggers off; replace `db_now()`; put back the church's **whole** protected state together with an older signed manifest, all consistent, and an old copy of the record with its anchor | Make any MAC; insert, change or copy a protected row unseen (`hardening_integrity_2/test_attack_matrix.py`, the `owner` cases); make gifts go to an account the church left, or one listed by hand (`hardening_confirm3/test_c3_owner.py::test_y1_*`, `hardening_integrity_2/test_listed_rows.py`); delete an officer's role or a newer contact change, or put back an older user, contact or policy row, unseen (`test_c3_owner.py::test_y2_*`, `::test_y3_*`, `hardening_integrity_2/test_state_anchor.py::test_an_older_policy_put_back_whole_is_not_used`); revive a lapsed or cancelled change (`test_c3_owner.py::test_y4_*`, `hardening_integrity/test_attacks_on_protected_rows.py::test_a_cancelled_change_put_back_by_the_owner_stays_closed`); turn the contact address's stop into a hold (`test_c3_owner.py::test_y5_*`); get `upgrade-integrity` to seal its rows (`test_c3_owner.py::test_y6_*`); cut the record unseen (`hardening_confirm2/test_fixed_clock_and_record.py::test_a_cut_of_entries_the_database_wrote_is_seen`); shorten a wait by replacing `db_now()` (`hardening_integrity/test_record_and_clocks.py::test_a_database_clock_moved_ahead_does_not_end_a_wait`) | The alerts above, to every officer and the contact address as the rows name them and as the last signed manifest names them; changes held; no gift taken on an account that is not the signed one; `verify-audit`, the daily check and `restore-check` name what differs. A whole state put back with its manifest is shown only by the weekly digest kept outside the server (`verify-audit --expect-manifest`, `hardening_integrity_2/test_state_anchor.py::test_a_whole_state_put_back_with_its_manifest_is_shown_only_by_the_digest`) |
| The operator with the master keys | Everything (inherent) | Nothing software can stop | Emails already delivered; Stripe's emails; the bank |

What is inherent and stated plainly: whoever runs the server with the master keys can do
anything the program can, compute any MAC and erase the traces in the database. A church with
**one officer** whose contact mailbox is lost or hostile cannot get a change past the contact
address's stops without the operator (`runbooks/officer-changing.md`). Someone with the
database who holds a cookie or link they once legitimately had can put back that session or
link's row after it was signed out or used (its MAC was right then); without the token, a
copied row is nothing.

The operator's own commands are bounded too: `invite-officer` works only for a church with
no officer account at all (none active and none invited), and for a church that had officers
the new one starts after 72 hours with the contact address emailed a link that cancels it;
`create-church` needs a contact address that is not the operator's own; every command that
touches a church, including `backup`, `restore-check`, `run-job` and a resumed key rotation,
writes `operator.access` to that church's record, which its officers can read. A person who
changes the program, or works in the database directly, leaves no such entry.

The backup login (`giving_backup`) reads every row and writes nothing; it cannot take the
program's locks, is read only by default and may hold two connections. A backup file holds
sealed values still sealed, opened only with the master keys.

**What the operator could hand over if legally required (S16).** It follows from the list
above: everything the database and the master keys hold. The exact list must be written here
before any shared service exists. Today, for a self-hosted copy: the database and its backups (gifts by pseudonymous id, church profiles, processor references,
sealed values), the master keys (which open every sealed value), the mail file (every email's
text, including names and sign-in links) and the program's log (ids and codes only).

## Reporting a problem

See `../SECURITY.md`.
