# Upgrade

Every release says in `CHANGELOG.md` what changed. A database change is always safe to
apply while the previous release is still running (ENGINEERING-STANDARDS 3.3 item 11), so
the order below never leaves the program facing a database it cannot use.

1. Read the release notes. If they mention a security fix, upgrade the same day.
2. Take a backup (`backup-restore.md`) and check it restores.
3. Install the new code beside the old one and its locked packages
   (`pip install --require-hashes --no-deps -r requirements.txt`).
4. Apply the migrations with the **new** code: `python -m giving migrate`. The runner stops
   and changes nothing if an applied migration file was edited or is missing.
5. Stop the timer that runs `run-due`, switch to the new code, start it again.
6. `python -m giving health` must say `ready: yes` and `migrations: current`.
   `checks` should look as it did before.

If step 4 fails, nothing was changed (each migration runs in one transaction): keep running
the old release and report the message. Never edit a migration file to make it apply.
