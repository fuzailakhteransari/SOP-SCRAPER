from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

import common


META_HEADERS = [
    "Website Status",
    "Website HTTP Status",
    "Website Final URL",
    "Website Verified Home",
    "Website Verification Notes",
]


def verify_one(row: dict[str, str], cache_dir: Path) -> dict[str, str]:
    out = dict(row)
    website = common.clean_url(row.get("Website", ""))
    out["Website"] = website
    out["Website Status"] = ""
    out["Website HTTP Status"] = ""
    out["Website Final URL"] = ""
    out["Website Verified Home"] = ""
    out["Website Verification Notes"] = ""

    if not website:
        out["Website Status"] = "Blank"
        out["Website Verification Notes"] = "No website provided by client."
        return out
    if common.is_social_url(website):
        out["Website Status"] = "Wrong type"
        out["Website Verification Notes"] = "Website column is a social URL, not an official homepage."
        return out

    page = common.fetch_url(website, cache_dir=cache_dir)
    out["Website HTTP Status"] = str(page.status or "")
    out["Website Final URL"] = page.final_url
    out["Website Verified Home"] = common.home_url(page.final_url or website) if page.final_url or website else ""

    if not page.ok:
        out["Website Status"] = "Not accessible"
        out["Website Verification Notes"] = page.error or "HTTP status did not open successfully."
        return out

    final_domain = common.domain_root(page.final_url or website)
    input_domain = common.domain_root(website)
    if final_domain != input_domain:
        out["Website Verification Notes"] = f"Redirected from {input_domain} to {final_domain}."

    if common.page_matches_venue(row, page):
        out["Website Status"] = "OK"
    else:
        out["Website Status"] = "Accessible, needs review"
        common.append_note(out, "website opens but did not strongly match venue/address", "Website Verification Notes")
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Step 2: verify client-provided Website values only.")
    parser.add_argument("--input", required=True, help="CSV from step 1.")
    parser.add_argument("--output-dir", default="", help="Project output folder.")
    parser.add_argument("--output", default="", help="Optional exact CSV output path.")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--progress-every", type=int, default=25, help="Print/checkpoint every N completed rows.")
    parser.add_argument("--resume", action="store_true", help="Resume from the .partial.csv checkpoint if present.")
    parser.add_argument("--start-row", type=int, default=0, help="Optional Source Row to start from.")
    parser.add_argument("--end-row", type=int, default=0, help="Optional Source Row to end at.")
    parser.add_argument("--limit", type=int, default=0, help="Optional row limit for testing.")
    args = parser.parse_args()

    input_path = Path(args.input)
    output_dir = Path(args.output_dir) if args.output_dir else input_path.parent
    cache_dir = common.shared_page_cache_dir()
    rows = common.read_standard_rows(input_path)
    rows = common.apply_row_window(rows, args.start_row, args.end_row)
    if args.limit:
        rows = rows[: args.limit]

    out_csv = Path(args.output) if args.output else output_dir / "02_websites_verified.csv"
    headers = common.STANDARD_HEADERS + ["Source Row"] + META_HEADERS
    checkpoint = common.checkpoint_path_for(out_csv)
    results = common.process_rows_parallel(
        rows,
        lambda row: verify_one(row, cache_dir),
        workers=args.workers,
        progress_every=args.progress_every,
        checkpoint_path=checkpoint,
        headers=headers,
        resume=args.resume,
    )
    common.write_csv(out_csv, results, headers)

    counts = Counter(row.get("Website Status", "") for row in results)
    report = output_dir / "02_website_verification_report.txt"
    lines = [
        "Step 2 website verification report",
        "",
        f"Input: {input_path}",
        f"Output: {out_csv}",
        f"Rows checked: {len(results)}",
        f"Workers: {args.workers}",
        f"Checkpoint: {checkpoint}",
        "",
        "Counts:",
    ]
    for key, count in counts.most_common():
        lines.append(f"- {key or 'Blank status'}: {count}")
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(out_csv)


if __name__ == "__main__":
    main()
