# SPDX-License-Identifier: AGPL-3.0-or-later
"""The web application: app factory, middleware, routes and templates (Phase 2, I1).

``web.wiring.build_services``  the one composition root: every package wired once
``web.app.create_app``          the FastAPI app on those services
``web.app.create_app_from_env`` the program's entry point (settings, pool, vault, services)

See ``docs/build-notes/i1-web.md`` for the route table and what each layer does.
"""
