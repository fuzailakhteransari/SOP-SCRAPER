from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

import common


def run_step(label: str, script: Path, args: list[str], env: dict[str, str]) -> Path:
    print(f"\n=== {label} ===")
    cmd = [sys.executable, str(script), *args]
    process = subprocess.Popen(
        cmd,
        cwd=str(common.BASE_DIR),
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=1,
    )
    lines: list[str] = []
    assert process.stdout is not None
    for line in process.stdout:
        clean = line.rstrip()
        if clean:
            lines.append(clean)
        print(clean, flush=True)
    return_code = process.wait()
    if return_code != 0:
        raise SystemExit(f"{label} failed with exit code {return_code}")
    last_line = [line for line in lines if line.strip()]
    if not last_line:
        raise SystemExit(f"{label} did not print an output path.")
    return Path(last_line[-1].strip())


def main() -> None:
    parser = argparse.ArgumentParser(description="Clean and verify venue data, then export CSV and XLSX files for review.")
    parser.add_argument("--input", required=True, type=Path, help="Venue CSV or Excel file.")
    parser.add_argument("--output-dir", type=Path, help="Output folder. Defaults to Outputs/<input name> under the project root.")
    parser.add_argument("--google-hours-csv", default="", help="Optional Google Maps hours export for step 5.")
    parser.add_argument("--bright-data-api-key", default=os.environ.get("BRIGHT_DATA_API_KEY", ""), help="Optional Bright Data API key.")
    parser.add_argument("--bright-data-serp-zone", default="", help="Optional Bright Data SERP zone override.")
    parser.add_argument("--bright-data-web-unlocker-zone", default="", help="Optional Bright Data Web Unlocker zone override.")
    parser.add_argument("--limit", type=int, default=0, help="Optional row limit for network steps.")
    parser.add_argument("--workers", type=int, default=8, help="Parallel workers for network-heavy steps.")
    parser.add_argument("--progress-every", type=int, default=25, help="Print/checkpoint every N completed rows.")
    parser.add_argument("--resume", action="store_true", help="Resume network steps from .partial.csv checkpoints.")
    parser.add_argument("--start-row", type=int, default=0, help="Optional Source Row to start network processing from.")
    parser.add_argument("--end-row", type=int, default=0, help="Optional Source Row to end network processing at.")
    parser.add_argument("--mode", choices=["fast", "full"], default="fast", help="fast checks fewer pages; full checks more pages.")
    parser.add_argument("--skip-network", action="store_true", help="Run formatting and final creation only.")
    parser.add_argument("--keep-invalid-ticket-links", action="store_true", help="Do not clear invalid ticket links in step 6.")
    args = parser.parse_args()

    input_path = args.input.resolve()
    output_dir = args.output_dir.resolve() if args.output_dir else common.default_output_dir(input_path)
    common.ensure_dir(output_dir)
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    if args.bright_data_api_key:
        env["BRIGHT_DATA_API_KEY"] = args.bright_data_api_key
        env["BRIGHTDATA_TOKEN"] = args.bright_data_api_key
    if args.bright_data_serp_zone:
        env["BRIGHT_DATA_SERP_ZONE"] = args.bright_data_serp_zone
    if args.bright_data_web_unlocker_zone:
        env["BRIGHT_DATA_WEB_UNLOCKER_ZONE"] = args.bright_data_web_unlocker_zone

    output_args = ["--output-dir", str(output_dir)]
    common_args = [*output_args]
    if args.limit:
        common_args.extend(["--limit", str(args.limit)])
    network_args = [
        "--workers",
        str(args.workers),
        "--progress-every",
        str(args.progress_every),
    ]
    if args.resume:
        network_args.append("--resume")
    if args.start_row:
        network_args.extend(["--start-row", str(args.start_row)])
    if args.end_row:
        network_args.extend(["--end-row", str(args.end_row)])
    mode_args = ["--mode", args.mode]

    step1 = run_step(
        "Step 1 format existing client data",
        common.BASE_DIR / "01_format_existing_client_data.py",
        ["--input", str(input_path), *output_args],
        env,
    )

    if args.skip_network:
        final_input = step1
    else:
        step2 = run_step(
            "Step 2 verify websites",
            common.BASE_DIR / "02_verify_websites.py",
            ["--input", str(step1), *common_args, *network_args],
            env,
        )
        step3 = run_step(
            "Step 3 find missing websites",
            common.BASE_DIR / "03_find_missing_websites.py",
            ["--input", str(step2), *common_args, *network_args],
            env,
        )
        step4 = run_step(
            "Step 4 scrape official details",
            common.BASE_DIR / "04_scrape_official_details.py",
            ["--input", str(step3), *common_args, *network_args, *mode_args],
            env,
        )
        step5_args = ["--input", str(step4), *common_args, *network_args, *mode_args]
        if args.google_hours_csv:
            step5_args.extend(["--google-hours-csv", str(Path(args.google_hours_csv).resolve())])
        step5 = run_step(
            "Step 5 scrape hours",
            common.BASE_DIR / "05_scrape_hours.py",
            step5_args,
            env,
        )
        step6_args = ["--input", str(step5), *common_args, *network_args]
        if args.keep_invalid_ticket_links:
            step6_args.append("--keep-invalid")
        final_input = run_step(
            "Step 6 verify ticket links",
            common.BASE_DIR / "06_verify_ticket_links.py",
            step6_args,
            env,
        )
        final_input = run_step(
            "Step 7 verify social links",
            common.BASE_DIR / "07_verify_social_links.py",
            ["--input", str(final_input), *common_args, *network_args, *mode_args],
            env,
        )

    final = run_step(
        "Step 8 create Client Ready",
        common.BASE_DIR / "08_create_client_ready.py",
        ["--input", str(final_input), "--output-dir", str(output_dir)],
        env,
    )
    print(f"\nDone: {final}")


if __name__ == "__main__":
    main()
