# SQL review checklist

## Correctness

- **NULL.** `= NULL` and `<> NULL` are never true: use `IS NULL` / `IS DISTINCT FROM`.
  `NOT IN (subquery)` returns nothing when the subquery yields a NULL: use `NOT EXISTS`.
  `COUNT(column)` skips NULLs, `COUNT(*)` doesn't.
- **Joins.** A join that multiplies rows (one-to-many) under a `SUM` or `COUNT`
  inflates it. A `LEFT JOIN` turns into an inner join when the `WHERE` tests the right
  table's column; move that test into `ON`.
- **Grouping.** Every selected column is grouped or aggregated (MySQL without
  `ONLY_FULL_GROUP_BY` returns an arbitrary row otherwise). `HAVING` filters groups,
  `WHERE` rows.
- **Order.** Without `ORDER BY`, row order is not guaranteed, also with `LIMIT`. A
  pagination's `ORDER BY` needs a unique tiebreaker, such as the primary key.
- **Dates and times.** Time zones of `timestamp` vs `timestamptz`; a range end
  `<= '2026-12-31'` misses that day's times: use `< '2027-01-01'`.
- **Types.** Comparing a string column to a number casts, sometimes per row. Integer
  division truncates. Money in a float type loses cents: use `numeric`/`decimal`.
- **Changes.** An `UPDATE` or `DELETE` whose `WHERE` can match more than intended;
  one without a `WHERE`. Several statements that must all succeed belong in one
  transaction.

## Safety

- **Injection.** Values go in as bound parameters, never concatenated or formatted
  into the SQL string. Identifiers (table, column, sort direction) from input are
  checked against an allowlist.
- **Privileges.** The application's user has only the rights it needs; no
  `GRANT ALL`, no superuser.
- **Data exposure.** `SELECT *` in an API can return a column added later, such as a
  password hash. Personal data only where it is needed.
- **Migrations.** On a large table, adding a column with a default, adding an index
  or changing a type can lock writes; check how this database does it
  (`CREATE INDEX CONCURRENTLY` in PostgreSQL, online DDL in MySQL). Every migration
  has a way back.

## Performance

- **Indexes.** The columns of `WHERE`, `JOIN` and `ORDER BY` on a large table have
  an index; a composite index serves queries on its leading columns.
- **Index killers.** A function or cast on the indexed column (`WHERE lower(email) =`
  needs an expression index), `LIKE '%term'`, `OR` across different columns, an
  implicit type conversion.
- **N+1.** A query run once per row of another query; join or batch it.
- **Over-fetching.** `SELECT *` with wide columns; `COUNT(*)` on a large table only to
  test existence (use `EXISTS`); `OFFSET` deep pages (use keyset pagination).
- **Subqueries.** A correlated subquery per row that a join or a window function
  replaces.

## Style

- Explicit `JOIN ... ON`, not commas in `FROM`.
- Table aliases that mean something.
- Named columns in `INSERT`.
- One casing for keywords throughout.
