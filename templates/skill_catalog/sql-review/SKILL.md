---
name: sql-review
description: Review SQL queries and schema changes for correctness, performance and safety, and suggest fixes. Use it when the user shares a query, a migration or code that builds SQL, or asks why a query is slow or wrong.
license: Apache-2.0
---

# SQL review

1. Find the database: PostgreSQL, MySQL, SQLite, SQL Server or another. If the user
   didn't say and the answer depends on it, ask, or say which one you assume.
2. Understand what the query is meant to return or change. If the user didn't say,
   state your reading of it in one sentence first.
3. Go through `references/checklist.md`, in its order: correctness first, then
   safety, then performance, then style.
4. Report what you found, most serious first. For each finding:
   - where it is (the line or the clause);
   - what goes wrong, with a concrete case: the input or the data that shows it;
   - the fix, as SQL.
5. End with the whole query rewritten, if you changed more than one thing.

Don't report a style preference as a problem. Don't claim a query is slow without
saying why (a scan, a sort, a join without an index); suggest `EXPLAIN` (or
`EXPLAIN ANALYZE` on a copy of the data) to confirm it.

Never run a query that changes data or schema to test it. When you have a tool that
runs SQL, use it only for reading, and only if the user asked you to.
