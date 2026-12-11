# Dependency error propagation

## step:scope
Identify the alerted service and authorized downstream entities. Use only recorded trace links and the actual query window; do not infer a healthy baseline from the first half of an unverified incident window.

## step:compare
Compare caller and callee spans for the same operation across independently established normal and incident windows when available. Keep all four roles and their query receipts together.

## step:counter
Check for a failing downstream child of the proposed root and for incomplete or sampled coverage. If the preferred source is contradicted, switch to another authorized branch or report the remaining gap.
