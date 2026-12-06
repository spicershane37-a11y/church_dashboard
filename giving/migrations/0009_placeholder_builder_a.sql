-- SPDX-License-Identifier: AGPL-3.0-or-later
--
-- PLACEHOLDER, NOT FOR MERGING. Migration 0009 belongs to hardening fix builder A, who works
-- in parallel. This file only keeps the numbers 1, 2, 3 ... without a gap on fix builder B's
-- branch so that B's 0010 applies. When the two branches are joined, delete this file and
-- keep A's 0009 (B's 0010 depends on nothing in it; giving/docs/build-notes/hardening/fix-B.md).
select 1;
