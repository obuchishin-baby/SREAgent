# Timeout triage

## Locate the cutoff {#cutoff-layer}

1. Determine whether the timeout was raised by the client deadline, pool acquisition, database lock wait, or statement execution.
2. Compare elapsed time with the configured thresholds and capture the originating error code. A caller can time out while the downstream operation is still active.
3. Check the order of cancellation and completion across available observations for the same request.

## Measure retry amplification {#retry-amplification}

1. Separate original requests from retry attempts and compare arrival rates before and during the slowdown.
2. Check retry spacing, backoff, and remaining deadline. Correlate overlapping attempts with queue growth and resource usage.
3. Look for a slowdown before retries increased and compare a similar path with fewer retries to test the amplification hypothesis.
