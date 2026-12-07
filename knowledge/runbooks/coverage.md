# Telemetry coverage and gaps

## Verify the expected signal {#expected-signal}

1. Compare expected emitters and sampling intervals with observed series for the incident window. Check instance labels and service filters.
2. Check freshness, clock alignment, and ingestion lag before interpreting apparent zeros.
3. Record the missing intervals and their expected sample counts. Distinguish a measured zero, an absent series, and an unavailable data source.

## Localize a collection gap {#collection-gap}

1. Trace a signal from producer through receiver, processor, and exporter. Compare accepted, dropped, and sent counts where available.
2. Check collector backpressure, filtering, and sampling changes near the onset. Compare a nearby healthy emitter using the same pipeline.
3. Look for an independent source covering the missing period. Mark any remaining blind spot in the investigation.
