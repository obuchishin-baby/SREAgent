# Database latency and connection pool

## step:scope
Check the alert entity and time window. Compare pool occupancy, capacity, waiting borrowers, and checkout latency for the same service and instance. Keep missing series unknown.

## step:lifecycle
If the pool is saturated, join checkout, request end, return, and connection state by stable request and connection IDs. Check whether a slow query, transaction gap, or application work delayed release.

## step:counter
Seek a complete return or free-connection observation after request completion. Preserve it as counterevidence. Stop with the unresolved interval if coverage or capability is absent.
