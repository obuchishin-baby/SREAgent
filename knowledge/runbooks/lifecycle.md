# Connection lease lifecycle

## Follow acquisition through release {#lease-trace}

1. Join acquisition, transaction start, commit or rollback, and release events by a stable lease or session identifier.
2. Compare matched pairs with outstanding leases. Account for work that started before the observation window or ended after it.
3. Break down missing releases by outcome, including cancellation and exception paths. Check whether the instrumentation records cleanup on those paths.

## Inspect idle transactions {#idle-transaction}

1. Check session state, transaction age, and wait information at multiple observations. An idle transaction can retain locks while the client is between statements.
2. Compare session age with transaction age and lease age. Correlate with application activity for the same connection.
3. Check whether old sessions coincide with sustained queueing and whether newer work releases connections normally.
