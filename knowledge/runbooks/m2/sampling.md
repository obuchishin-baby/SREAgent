# Trace sampling and telemetry gaps

## Check sampling bias when comparing traces {#trace-selection}
Compare trace retention, sampling rate and errors across collection points before using missing spans as evidence. Tail sampling can preserve slow requests disproportionately. Use metrics or independently captured lifecycle data when the relevant request coverage is unknown.
