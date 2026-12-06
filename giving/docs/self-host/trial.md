# Practice mode: try everything with pretend money

> **Not ready for real money.** This software has been built and tested only against a
> pretend payment processor. An outside human review (Gate A) must come before any real
> money, and the program refuses live processor keys until then.

Practice mode runs the real program (the same pages, database rules, jobs and emails) with a
built-in **pretend processor** in place of Stripe. A church, a volunteer or a reviewer can give,
see receipts, watch deposits arrive and practise every runbook without a Stripe account and
without any money moving.

You will see "Practice mode. No real money moves." at the top of every page, at the top of every
email, and in every email's subject (`[PRACTICE]`).

## How it is kept apart from real use

- Only `GIVING_ENVIRONMENT=trial` builds the pretend processor. In `production` or
  `development` it is never built and the settings screen refuses it.
- In practice mode only the pretend processor can be connected; no real processor can be opened.
- A database remembers whether it was first opened in practice mode. A practice database is
  never opened by a real program, and a real database is never opened in practice mode: use a
  **separate database** for practice (the commands below make one called `giving_practice`).
- The pretend processor lives inside the `serve` process. In practice mode the jobs run there
  too, every minute, and the command line refuses `run-due`, `run-job`, `run-scheduler` and
  `checks`.
- Restarting `serve` forgets what the pretend processor held (payments not yet paid out). The
  program's own records stay; the daily self-check may then report differences with the
  pretend processor. For a clean run, make a new practice database.

## Walk-through

Follow `install.md` section 1 (the code) first. Then, from the `giving/` folder:

1. **Settings.** Make a master key as `configure.md` says, then:

   ```sh
   export PYTHONPATH=src GIVING_ENVIRONMENT=trial
   export GIVING_ADMIN_DATABASE_URL='postgresql://postgres:<superuser password>@127.0.0.1:5432/postgres'
   export GIVING_OWNER_DATABASE_URL='postgresql://giving_owner:<owner password>@127.0.0.1:5432/giving_practice'
   export GIVING_DATABASE_URL='postgresql://giving_app:<app password>@127.0.0.1:5432/giving_practice'
   export GIVING_MASTER_KEYS='1:<the key you made>'
   export GIVING_PUBLIC_BASE_URL='https://localhost:8443'
   export GIVING_MAIL_FILE=/var/lib/giving/practice-mail.txt
   export GIVING_OPERATOR_EMAIL='operator@example.test'
   ```

   The two logins' roles are shared by every database on the server: use the same passwords as
   any real database there, or a separate PostgreSQL server for practice.
2. **The database.**

   ```sh
   .venv/bin/python -m giving setup-database
   unset GIVING_ADMIN_DATABASE_URL
   ```

3. **A church and its first officer.**

   ```sh
   .venv/bin/python -m giving create-church practice-church --name 'Practice Church' --time-zone America/New_York --contact-email 'board@example.test'
   .venv/bin/python -m giving invite-officer practice-church --name 'Practice Officer' --email 'officer@example.test'
   ```

   The church's contact address must not be yours (`GIVING_OPERATOR_EMAIL`): every change of
   where its gifts go, or of its officers, is emailed there with a link that stops it.

4. **Start the web process** (it also runs the jobs and the pretend processor in practice
   mode) behind an HTTPS proxy on `https://localhost:8443` (`run.md`):

   ```sh
   .venv/bin/python -m giving serve --host 127.0.0.1 --port 8000
   ```

5. **Sign in as the officer** at `https://localhost:8443/c/practice-church/church/sign-in`. The
   sign-in link arrives in `GIVING_MAIL_FILE` within about five minutes (the jobs send mail
   every five minutes; practice mode sends no real email). Set up an authenticator app with
   the key the page shows.
6. **Set up the church** on the settings screen: fill in the profile, add a fund, then connect
   the pretend processor in three steps: press "Add the key" (the pretend key is filled in),
   press "Save the secret" (filled in), then "Check the key and use this account". Invite a
   second officer (`officer-changing.md`), then open the church for giving ("Open the church
   for giving"). Then turn **Giving** on: on the **Off switches** screen, choose *On* under
   "Giving" and press "Save the switches". A new church's giving is off until then.
7. **Give.** Open `https://localhost:8443/c/practice-church/give`, choose an amount, review,
   and press the button. The pretend payment page opens: press "Pay with a pretend card" (or
   bank account). You come back to the thank-you page; the receipt arrives in the mail file.
8. **Watch the money.** Practice mode runs on the real clock: about a day later the job runner
   pays the pretend balance out; a bank gift settles after its days, as with a real processor. The Deposits screen shows
   the pretend payout; do the Monthly Check runbook on it.
9. **Practise the runbooks**: turn giving off and on, pause repeating gifts, send a statement
   again, sign off a month, an officer changing, something looking wrong.

When you are done, stop `serve` and drop the practice database. Nothing in it is real.
