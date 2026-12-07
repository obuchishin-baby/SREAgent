from math import isfinite


def metric_dimensions(content):
    labels = {key: content[key] for key in ("pool_id", "database_id", "query_id", "connection_id")
              if key in content}
    nested = content.get("dimensions")
    if isinstance(nested, dict):
        labels.update(nested)
    return labels


def metric_value(content):
    if content.get("aggregation") == "histogram":
        count, total = content.get("count"), content.get("sum")
        if type(count) in (int, float) and type(total) in (int, float) and count > 0:
            return total / count
        return None
    return content.get("value")


def compare_samples(windows, metadata):
    """Normalize only metric semantics explicitly supplied by the source."""
    extra = {"calculation": "raw_median", "semantic_status": "unknown_type"}
    unit = metadata.get("unit") or "unknown"
    if metadata.get("metric_type") == "counter":
        if metadata.get("temporality") == "delta":
            interval = metadata.get("interval_seconds")
            if type(interval) in (int, float) and isfinite(interval) and interval > 0:
                return ([[value / interval for _, value in samples] for samples in windows],
                        {"calculation": "delta_rate", "semantic_status": "known", "unit": f"{unit}/s"})
            return ([[], []], {"calculation": "delta_rate", "semantic_status": "missing_interval", "unit": unit})
        extra.update(calculation="counter_rate", semantic_status="known", counter_resets=0, dropped_intervals=0)
        normalized = []
        for samples in windows:
            rates = []
            ordered = sorted(samples)
            for (start, previous), (end, current) in zip(ordered, ordered[1:]):
                elapsed = (end - start).total_seconds()
                if elapsed <= 0 or current < previous:
                    extra["dropped_intervals"] += 1
                    extra["counter_resets"] += int(current < previous)
                    continue
                rate = (current - previous) / elapsed
                if isfinite(rate):
                    rates.append(rate)
            normalized.append(rates)
        return normalized, extra | {"unit": f"{unit}/s"}
    if metadata.get("aggregation") == "histogram":
        extra.update(calculation="histogram_mean", semantic_status="mean_only_no_quantile")
    elif metadata.get("aggregation") == "metrics_sum":
        extra["semantic_status"] = "unknown_temporality"
    elif metadata.get("metric_type") == "gauge":
        extra["semantic_status"] = "known"
    return [[value for _, value in samples] for samples in windows], extra | {"unit": unit}
