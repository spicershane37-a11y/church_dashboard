# Security policy

This project handles church giving, so a security problem here can expose who gave what, or
worse. Thank you for taking the time to report one privately.

**Current status:** the code is not yet independently reviewed, refuses live processor keys,
and is not used with real money anywhere. Reports are still very welcome, and are handled
exactly as below.

## How to report

Use **GitHub private vulnerability reporting** on this repository: the "Security" tab, then
"Report a vulnerability". This sends the report privately to the maintainers. (The repository's
owner must switch this feature on; it is not on for a repository by default.)

If that is not available to you, write to the security contact:

> **TO BE SET BY THE MAINTAINER BEFORE PUBLISHING:** a security contact email address that more than one person
> reads, and (optionally) a PGP key fingerprint for it. Until this line is replaced there is no
> fallback contact, and the private reporting feature above must be switched on.

Please do **not** open a public issue, pull request or discussion about a security problem
until it is fixed and published.

**Please include a way to see the problem**: the steps, a test, or a small script that shows
it against this code (in practice mode or Stripe's test mode, never against anyone's real data
or account). Every report gets a reply. A report that is only the output of a tool or an AI
model, not checked by a person, may be closed after that reply if we cannot reproduce it.

## What happens next

| Step | When |
|---|---|
| We acknowledge your report | Within **3 working days** |
| We confirm or reject it, with a severity | As soon as we can reproduce it |
| A fix is released | Target: within **90 days** of the report, sooner for high severity |
| Churches running their own copy are warned before the release | Ahead of the security release (S24) |
| A public write-up is published | After the fix: what it was, which change introduced it, which change fixed it (S23) |

We will credit you in the write-up if you wish.

## Severity

| Severity | Examples |
|---|---|
| **Critical** | Moving money: any way to refund, pay out, transfer, or change a bank account; charging a giver who did not ask; reading or using a church's processor key |
| **High** | **Revealing who gave what**, or any giver's name, email or individual gift, to anyone the church's policy does not allow; seeing or changing another church's data; signing in as someone else; changing or deleting the audit log without detection |
| **Medium** | A double charge or a lost gift that the built-in checks would catch; denial of service to a church's giving page; a missing security header with a real effect |
| **Low** | Information that helps an attacker but exposes no giving data on its own |

Revealing who gave what is rated **high** on purpose: blind giving is a promise this
project makes to churches and givers.

## Bounty

There is **no bug bounty**. We cannot pay for reports.

## Scope

In scope: the code in this folder (`giving/`) and its documentation. Out of scope: Stripe
itself, other parts of this repository, social engineering, and anything that needs access
to a church's own Stripe dashboard.

## Supported versions

Nothing has been released yet. Once it has, `docs/support-policy.md` says which versions
get security fixes.
