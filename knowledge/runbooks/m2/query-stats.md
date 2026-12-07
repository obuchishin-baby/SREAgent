# PostgreSQL statement statistics

## Compare statement counters between snapshots {#deltas}
Use changes in calls and execution time for the same database, user and query identifier over a fixed interval. A lifetime average mixes deployment epochs and traffic patterns. Check for statistics resets or counter decreases before subtracting snapshots. If traffic volume changed, compare per-call execution time and call counts independently.

## Correlate SQL duration with connection occupancy {#occupancy}
Join normalized query-duration data with connection checkout, execution and release timestamps. A statement statistics row alone cannot identify the request or pool lease that held a connection.
