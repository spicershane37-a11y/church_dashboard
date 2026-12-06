# SPDX-License-Identifier: AGPL-3.0-or-later
"""The words of the web pages that are not in a template: error pages, refusals and notices.

**Every word here is a DRAFT** (BUILD.md: no church-approved wording in this build); every
page also shows ``checkout.wording.DRAFT_LINE``. Plain, short sentences for an older
congregation; no em dashes (a test checks this module and every template). No sentence may
name a person, an amount or anything about one giver: these words reach pages anyone can
see.
"""

from __future__ import annotations

from typing import Final

NOT_FOUND_TITLE: Final = "Page not found"
NOT_FOUND: Final = (
    "We could not find that page. If you were signed in, your sign-in may have ended."
    " Please use the newest link in your email, or ask for a new one."
)
NOT_ALLOWED_TITLE: Final = "Not allowed"
NOT_ALLOWED: Final = "You do not have permission to do that."
FORM_REFUSED_TITLE: Final = "Please try again"
FORM_REFUSED: Final = (
    "This form has expired or did not come from this site. Please go back, reload the page"
    " and try again."
)
BAD_REQUEST_TITLE: Final = "Something was not right"
BAD_REQUEST: Final = "We could not use what was sent. Please go back and try again."
CONFLICT_TITLE: Final = "Something changed"
CONFLICT: Final = (
    "That could not be done because something changed in the meantime. Please go back,"
    " reload the page and try again."
)
TOO_MANY_TITLE: Final = "Please wait a little"
TOO_MANY: Final = (
    "There have been too many tries. Please try again later (for a statement copy, tomorrow)."
)
BROKEN_TITLE: Final = "Something went wrong"
BROKEN: Final = (
    "Something went wrong on our side. Nothing was charged because of this page."
    " Please try again later."
)
SWITCHED_OFF_TITLE: Final = "Not available right now"
SWITCHED_OFF: Final = (
    "Online giving is not available right now. No gift was made. Please try again later,"
    " or give in person."
)

LINK_SENT: Final = (
    "If that email address is one we know, a sign-in link is on its way. It works once and"
    " for 15 minutes. Please check your email."
)
PROCESSOR_UNREACHABLE: Final = (
    "The payment page could not be opened. Nothing was taken. Please try again later."
)
CODE_REFUSED: Final = (
    "That code did not work. Please type the six numbers your authenticator app shows now."
    " After five wrong codes, sign-in is locked for 15 minutes."
)
SIGN_IN_ENDED: Final = "Your sign-in has ended. Please ask for a new link."
STEP_UP_NEEDED: Final = "To do this, please type the six numbers your authenticator app shows now."
SAVED: Final = "Saved."
STATEMENT_RESENT: Final = (
    "A copy of the statement will be emailed shortly to the address the church has for the giver."
)
DONE: Final = "Done."
PROPOSED: Final = (
    "This change needs a second officer. It has been proposed, and every officer has been"
    " emailed. A different officer must approve it on this page within 3 days, or it lapses."
    " Nothing has changed yet."
)
PROPOSAL_WAITING: Final = (
    "Another change is already waiting for a second officer. Approve or withdraw it first."
)
PROPOSAL_APPROVED: Final = "Approved. The change is now in force, and every officer was emailed."
PROPOSAL_WITHDRAWN: Final = "The proposed change was withdrawn. Nothing changed."
PROPOSAL_REFUSED: Final = (
    "That proposal can no longer be approved: it lapsed, was already settled, or the privacy"
    " choices changed since it was made. Nothing changed."
)
OWN_PROPOSAL: Final = (
    "You proposed this change, so a different officer must approve it. Nothing changed."
)
PROPOSED_WAITS: Final = (
    "This change needs a second officer, but the church has no other officer who can approve"
    " it (an officer for at least 7 days, not brought in by you within 30 days). So it waits"
    " 7 days: every officer and the church's contact address have been emailed, and any"
    " officer can withdraw it on this page before then. Nothing has changed yet."
)
NOT_ELIGIBLE: Final = (
    "You cannot approve this change: the second officer must have been an officer for at"
    " least 7 days, and must not have been brought in by the officer who proposed it within"
    " 30 days. Nothing changed."
)
# Hardening fix A: changes to where the money goes and to the contact address.
ACCOUNT_CHANGE_TITLE: Final = "The account that receives your church's gifts is about to change"
CONTACT_CHANGE_TITLE: Final = "The church's contact address is about to change"
ACCOUNT_CHANGE_WHAT: Final = (
    "An officer asked to send the church's gifts to payment account {account}. Until the"
    " change takes effect, gifts still go to the account you have now. When it takes effect,"
    " repeating gifts saved with the old account are paused and their givers asked to set"
    " them up again."
)
CONTACT_CHANGE_WHAT: Final = "An officer asked to change the church's contact address to {address}."
CHANGE_APPROVED_WHEN: Final = (
    "A second officer approved it. It takes effect no sooner than {day}: the wait counts from"
    " when every officer and the church's contact address have been emailed, so it can be"
    " later. Any officer can cancel it before then, and so can anyone with the stop link in"
    " those emails."
)
CHANGE_WAITS_WHEN: Final = (
    "The church has no other officer who can approve it, so it waits and takes effect no"
    " sooner than {day}: the wait counts from when every officer and the church's contact"
    " address have been emailed, so it can be later. Any officer can cancel it before then,"
    " and so can anyone with the stop link in those emails."
)
REMOVAL_TITLE: Final = "An officer is about to be removed or reset"
REMOVAL_WHAT: Final = (
    "An officer asked to {what} officer {user}. Everyone, that officer too, was emailed with"
    " a link that stops it."
)
REMOVAL_WHEN: Final = (
    "It takes effect no sooner than {day}, 24 hours after everyone has been emailed. Any"
    " officer can cancel it before then, the officer being removed too."
)
REMOVAL_PROPOSED: Final = (
    "Proposed. Removing an officer takes effect 24 hours after every officer (that officer"
    " too) and the church's contact address have been emailed, and any of them can stop it."
    ' See "Changes waiting" on the settings page.'
)
RESET_PROPOSED: Final = (
    "Proposed. Resetting an officer's authenticator takes effect 24 hours after every officer"
    " (that officer too) and the church's contact address have been emailed, and any of them"
    ' can stop it. Until then nothing changes. See "Changes waiting" on the settings page.'
)
LEFT: Final = (
    "Done. You are no longer an officer. Every officer and the church's contact address were"
    " emailed."
)
STOP_TITLE: Final = "Stop a change"
STOP_ASK: Final = (
    "This link stops a change to where your church's gifts go, to its contact address, or to"
    " its officers, while that change is waiting. It works once. You do not need to sign in."
)
STOP_DONE: Final = (
    "If this link was still good and its change was still waiting, the change is stopped and"
    " every officer and the church's contact address have been emailed. If the change had"
    " already been stopped, cancelled or made, nothing was changed. Call your church's other"
    " officers if you are not sure."
)
CHANGE_YOURS_WHEN: Final = (
    "You proposed it, so a different officer must approve it by {day}, or it lapses."
)
CHANGE_NEEDS_SECOND_WHEN: Final = (
    "A different officer from the one who proposed it must approve it by {day}, or it lapses."
)
ACCOUNT_PROPOSED: Final = (
    "That key is for a different payment account from the one the church uses, so it was not"
    " used yet. The change is proposed, and every officer and the church's contact address"
    ' were emailed. See "Changes waiting" at the top of this page.'
)
CHANGE_WAITING: Final = (
    "Another change of this kind is already waiting. Cancel it, or let it finish, first."
)
CHANGE_APPROVED: Final = "Approved. Every officer and the church's contact address were emailed."
CHANGE_CANCELLED: Final = "The change was cancelled. Nothing changed."
CHANGE_REFUSED: Final = (
    "That change can no longer be approved or cancelled: it lapsed, took effect or was"
    " already settled. Nothing changed."
)
CONTACT_PROPOSED: Final = (
    "The other details were saved. A new contact address never takes effect at once: it needs"
    " a second officer if the church has one who can approve, and then waits at least 7 days"
    " after everyone has been emailed. It is proposed, and every officer and the current"
    " contact address were emailed, with a link that stops it."
)
INVITE_CANCEL_TITLE: Final = "Cancel the new officer"
INVITE_CANCEL: Final = (
    "The person who runs the giving service is adding an officer to your church, because it"
    " has no active officer. If you did not ask for this, press the button to cancel it."
)
INVITE_CANCELLED: Final = "The new officer was cancelled. Nothing else changed."
INVITE_NOTHING: Final = (
    "There is nothing to cancel: the officer was already cancelled or is in place."
)
FUND_STILL_GIVEN_TO: Final = "This fund still has repeating gifts, so it cannot be closed yet."
POLICY_WORDS: Final[dict[str, str]] = {
    "small_group_threshold": "Hide any total from fewer than this many givers",
    "signoffs_required": "How many people sign off each month",
    "reviewer_enabled": "Reviewers may see totals and the record of who did what",
    "totals_cadence": "How often the totals are brought up to date",
}
"""The privacy choices in plain words, for describing a proposed change."""
CADENCE_WORDS: Final[dict[str, str]] = {
    "monthly": "once a month",
    "per_deposit": "after each deposit",
}
ROLE_WORDS: Final[dict[str, str]] = {
    "officer": "Officers",
    "steward": "The giving steward",
    "bookkeeper": "The bookkeeper",
    "leader": "Leaders",
    "reviewer": "Reviewers",
    "giver": "Givers",
}
ACTION_WORDS: Final[dict[str, str]] = {
    "export_church_data": "download the church's data",
    "look_up_giver": "open one giver's record",
    "resend_statement": "email a giver a copy of a statement",
    "view_deposit_lines": "see a deposit gift by gift",
    "export_audit_log": "download the record of who did what",
    "manage_users": "invite people and give roles",
}
"""How a proposal describes a role being allowed something new (the sensitive actions)."""

REFUSED_CHANGE: Final = "That change was not accepted. Please check what you typed."
REASON_NEEDED: Final = (
    "Please choose a reason. If you choose Other, please write at least ten letters saying why."
)
MONTH_NOT_READY: Final = (
    "That month cannot be signed yet. Every deposit of the month must match first, and the"
    " deposits must have been checked after the month ended."
)
WRONG_PERSON: Final = "That person was not found in this church."

ALERT_STATE: Final[dict[str, str]] = {
    "sent": "Sent",
    "waiting": "Waiting to be sent",
    "not_sent": "Could not be sent",
    "cancelled": "Not sent (mail was switched off or it was withdrawn)",
}
"""How a past alert stands (``contracts.email.AlertState``), in plain words."""

SETTLE_KIND: Final[dict[str, str]] = {
    "unknown": "We did not hear back whether this gift was taken.",
    "held": "This gift failed, but the processor did not confirm it was stopped.",
    "never_confirmed": "We could not confirm whether this gift was taken, so it was closed"
    " and the giver told. If the processor now shows it was taken, asking records it."
    " Nothing is ever charged from here.",
}
"""What each kind of item waiting on a person is (``scheduler.settle.ItemKind``)."""

SETTLE_OUTCOME: Final[dict[str, str]] = {
    "taken": "The processor says the money was taken. The gift is now recorded, and the giver"
    " will get a receipt.",
    "not_taken": "The processor says this payment was cancelled and nothing was taken. It is"
    " now closed.",
    "no_answer": "The processor could not answer just now. Nothing was changed. Please try"
    " again later.",
    "not_found": "The processor has no record of this payment. Nothing was changed. The"
    " daily check will close it if it is never found.",
    "still_open": "The processor says this payment is not finished yet. Nothing was changed."
    " If it shows as failed in the processor's own site, cancel it there, then ask again.",
    "does_not_match": "The processor shows a payment that is not exactly this gift. Nothing"
    " was changed. Please look at it in the processor's own site.",
    "already_settled": "This was already settled. Nothing more was changed.",
}
"""What the officer is told after asking the processor (``scheduler.settle.SettleOutcome``)."""

GIFT_FREQUENCY: Final[dict[str, str]] = {
    "once": "One time",
    "weekly": "Every week",
    "biweekly": "Every two weeks",
    "semimonthly": "Twice a month",
    "monthly": "Every month",
}
GIFT_STATUS: Final[dict[str, str]] = {
    "created": "Not started",
    "pending": "Waiting for you to finish",
    "processing": "On its way",
    "succeeded": "Received",
    "failed": "Not received",
    "unknown": "Being checked",
    "cancelled": "Cancelled",
}
SCHEDULE_STATUS: Final[dict[str, str]] = {
    "pending_setup": "Being set up",
    "active": "Active",
    "paused": "Paused",
    "cancelled": "Stopped",
    "blocked": "Stopped: the payment method no longer works",
}
METHOD_KIND: Final[dict[str, str]] = {"bank": "Bank account", "card": "Card"}

# R3 F6: a gift given under an address its owner has not confirmed (web.routes.claims). DRAFT.
CLAIM_TITLE: Final = "A gift given in your name"
CLAIM_ASK: Final[dict[str, str]] = {
    "confirm": (
        "Someone gave a gift using this email address. If it was you, press the button. The"
        " gift will then show in Manage My Giving and on your year-end statement."
    ),
    "not-mine": (
        "Someone gave a gift using this email address. If it was not you, press the button."
        " The gift will be taken off your giving, and if it repeats, it will stop. Nothing"
        " is taken from you."
    ),
}
CLAIM_BUTTON: Final[dict[str, str]] = {
    "confirm": "Yes, this gift is mine",
    "not-mine": "This was not me",
}
CLAIM_DONE: Final[dict[str, str]] = {
    "confirm": "Thank you. The gift now shows in Manage My Giving and on your statement.",
    "not-mine": (
        "Thank you. The gift is no longer linked to you, and if it repeated, it has stopped."
        " The church has been told, without your name."
    ),
}
CLAIM_ANSWERED: Final = "This question was already answered. Nothing else changed."
CLAIM_PROMPT: Final = (
    "Is this yours? Someone gave these gifts using your email address. Until you say they"
    " are yours, they are not on your statement and cannot be changed here."
)
