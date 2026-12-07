import argparse
import json
from datetime import timedelta
from pathlib import Path

from sre_agent.domain.models import TimeWindow
from sre_agent.tools.public_data import export_case, parquet_rows, stamp

from download_public import download_file, validate_catalog


ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description="Prepare development-only public observations for tool validation.")
    parser.add_argument("--raw", type=Path, default=ROOT / "artifacts/m1/rcaeval-raw")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/m1/public-dev-observations")
    args = parser.parse_args()
    source = json.loads((ROOT / "data/public/manifest.json").read_text(encoding="utf-8"))
    inputs = json.loads((ROOT / "data/public/development.json").read_text(encoding="utf-8"))
    catalog = validate_catalog((args.raw / "catalog.json").read_bytes(), source["catalog_sha256"])
    for entry in catalog:
        prefix, filename = entry["path"].split("/")
        if prefix in inputs["cases"].values() and filename != "inject_time.txt":
            download_file(args.raw, "", entry, verify_only=True)
    for anonymous, upstream in inputs["cases"].items():
        folder = args.raw / upstream
        first = next(parquet_rows(folder / "metrics.parquet"))
        start = stamp(first["time"])
        window = TimeWindow(start=start, end=start + timedelta(seconds=inputs["window_seconds"]))
        counts = export_case(folder, args.output, anonymous, window, inputs["allowed_services"])
        print(json.dumps({"case_id": anonymous, "window": window.model_dump(mode="json"), "observations": counts}))


if __name__ == "__main__":
    main()
