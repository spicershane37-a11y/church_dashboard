# SPDX-License-Identifier: AGPL-3.0-or-later
"""The web application: app factory, middleware, routes and templates (Phase 2, I1).

``web.app.create_app``          the FastAPI app on ``ops.compose.Services`` (the program's
                                one composition root) and ``ops.settings.Settings``
``web.app.create_app_from_env`` the web process's entry point (``load_settings``,
                                ``open_services``)

See ``docs/build-notes/i1-web.md`` for the route table and what each layer does.
"""
