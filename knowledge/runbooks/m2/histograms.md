# Service latency histograms

## Aggregate compatible buckets before calculating quantiles {#buckets}
Compute request rates per bucket over the same interval, then aggregate comparable buckets and calculate the quantile. Do not average per-instance p95 values. Verify bucket alignment, units and sample counts before attributing a latency change to a service.
