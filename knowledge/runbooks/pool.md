# Connection pool saturation

## Measure checkout pressure {#checkout-pressure}

1. Compare pool capacity, active leases, waiting borrowers, and checkout latency for the same service instance and interval.
2. Align queue growth with request arrivals and lease duration. A burst in arrivals and a drop in lease turnover can produce similar symptoms.
3. Compare local pool occupancy with database sessions. Idle capacity at the server can coexist with a saturated client pool.

## Distinguish scarce capacity from slow turnover {#slow-turnover}

1. Break down time from connection acquisition through release into query execution, transaction gaps, and application work.
2. Look for lock waits, slow statements, or gaps before the client returns the lease. Compare unaffected instances with equivalent traffic.
3. Check whether the queue started growing before or after lease duration changed. Use the sequence to choose the next observation.
