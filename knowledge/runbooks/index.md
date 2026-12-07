# Query plans and index fit

## Check the access path {#access-path}

1. Retrieve a captured query plan for the affected statement fingerprint and confirm the database, schema, and parameter profile.
2. Compare scan type, filters, join predicates, and estimated row counts. A sequential scan can be appropriate when a predicate selects much of the relation.
3. Compare indexed columns and predicates with the relevant filter and ordering. Record whether the index is available and eligible for that plan.

## Check competing explanations for a slow plan {#plan-alternatives}

1. Compare matching fast and slow executions under similar bind values and data volume.
2. Check for estimation errors, stale statistics, lock waits, and storage pressure. For a captured execution plan, compare actual rows and buffer activity with estimates.
3. Record a missing plan or schema snapshot as an evidence gap. Keep index changes outside this read-only investigation.
