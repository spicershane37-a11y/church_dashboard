# SPDX-License-Identifier: AGPL-3.0-or-later
"""Payment processors (P04; decisions D11, D12, D32, D36).

``fake``            ``FakeProvider``: the complete in-memory processor every test uses
``stripe_provider`` ``StripeProvider``: hosted Checkout, off-session charges, events, payouts
``stripe_shapes``   Stripe's JSON objects read into the contract's types
``stripe_api``      the one place that calls the pinned ``stripe`` library
``probe``           the capability probe: proving a key cannot move money
``signature``       webhook signatures in Stripe's scheme, for both providers
``events``          a verified event body read into a ``ProviderEvent``
``keys``            only restricted keys, only of the right mode
``factory``         ``ProviderFactory``: the only code that opens a church's key
``accounts``        ``ProviderAccountsApi``: the only writer of ``provider_accounts``

Nothing here can refund, pay out, transfer or touch a bank account.
"""
