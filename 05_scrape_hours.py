from __future__ import annotations

import argparse
import os
from collections import Counter
from pathlib import Path

import common


META_HEADERS = [
    "Hours Source",
    "Hours Source URL",
    "Hours Confidence",
]


def row_key(row: dict[str, str]) -> tuple[str, str]:
    return (common.norm(row.get("Venue", "")).lower(), common.norm(row.get("Street Address", "")).lower())


def load_google_hours(path: str) -> dict[tuple[str, str], dict[str, str]]:
    if not path:
        return {}
    rows = common.read_standard_rows(Path(path))
    data: dict[tuple[str, str], dict[str, str]] = {}
    for row in rows:
        hours = {day: common.normalize_hours_value(row.get(day, "")) for day in common.DAYS}
        hours = {day: value for day, value in hours.items() if value}
        if hours:
            data[row_key(row)] = hours
    return data


def apply_hours(row: dict[str, str], hours: dict[str, str]) -> int:
    changed = 0
    for day, value in hours.items():
        if day in common.DAYS and value:
            if row.get(day, "") != value:
                changed += 1
            row[day] = value
    return changed


def scrape_one(
    row: dict[str, str],
    page_cache_dir: Path,
    google_cache_dir: Path,
    google_rows: dict[tuple[str, str], dict[str, str]],
    api_key: str,
    max_pages: int,
) -> dict[str, str]:
    out = dict(row)
    out["Hours Source"] = ""
    out["Hours Source URL"] = ""
    out["Hours Confidence"] = ""
    website = common.clean_url(row.get("Website", ""))

    official_hours = common.empty_hours()
    official_source = ""
    official_evidence = ""

    if website and not common.is_social_url(website) and not common.website_status_blocks_scrape(row.get("Website Status", "")):
        pages = common.fetch_site_pages(website, cache_dir=page_cache_dir, max_pages=max_pages)
        official_hours, official_source, official_evidence = common.best_hours_from_pages(pages)

    google_hours = common.empty_hours()
    google_comments = ""
    google_maps_url = ""
    google_query_used = ""

    # Google Maps fallback from CSV rows
    csv_google_hours = google_rows.get(row_key(row), {})
    if csv_google_hours:
        google_hours = csv_google_hours
        google_comments = "Verified from Google Maps CSV export"
        google_maps_url = "Google Maps"

    # Google Maps fallback from Bright Data API
    elif api_key:
        try:
            hours_map, comments, knowledge, queries_tried = common.google_hours_from_bright(out, api_key, google_cache_dir)
            google_hours = hours_map
            google_comments = comments
            google_maps_url = knowledge.get("maps_link", "") or "Google Maps"
            google_query_used = queries_tried
        except Exception as exc:
            google_comments = f"Google SERP error: {type(exc).__name__}: {str(exc)[:120]}"

    # Trust Flow logic:
    # 1. Structured Official hours (complete)
    if common.valid_complete_hours(official_hours):
        apply_hours(out, official_hours)
        out["Hours Source"] = "Official website"
        out["Hours Source URL"] = official_source or website
        out["Hours Confidence"] = "Full week"
        return out

    # 2. Google Maps fallback hours (complete)
    if common.complete_hours(google_hours):
        apply_hours(out, google_hours)
        out["Hours Source"] = "Google Maps / Google Knowledge Panel" if google_maps_url != "Google Maps" else "Google Maps export"
        out["Hours Source URL"] = google_maps_url
        out["Hours Confidence"] = "Secondary source"
        return out

    # 3. Neither is complete: Merge and request manual check
    final_hours = common.merge_hours(official_hours, google_hours)
    apply_hours(out, final_hours)

    # Check if there are still blank/unverified days
    missing_or_bad = sum(1 for day in common.DAYS if not out.get(day))

    out["Hours Source"] = "Needs Google Maps manual check" if missing_or_bad else "Existing formatted value"
    out["Hours Source URL"] = official_source or google_maps_url or website
    out["Hours Confidence"] = "Manual review needed" if missing_or_bad else "Existing only"

    # Build QA Review Notes
    notes = []
    if official_evidence:
        if "Season/date-limited" in official_evidence or "schema" in official_evidence:
            notes.append(f"Partial official evidence: {official_evidence[:500]}")
        else:
            notes.append(f"Official page had possible hour text but not used as final because it was not structured/complete: {official_evidence[:500]}")
    if google_comments:
        notes.append(google_comments)
    if google_query_used:
        notes.append(f"Google queries tried: {google_query_used}")

    if missing_or_bad:
        notes.append("hours not found on official website; check Google Maps only")

    if notes:
        common.append_note(out, "; ".join(notes))

    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Step 5: scrape hours from official website, then Google Maps only as secondary.")
    parser.add_argument("--input", required=True, help="CSV from step 4.")
    parser.add_argument("--output-dir", default="", help="Project output folder.")
    parser.add_argument("--output", default="", help="Optional exact CSV output path.")
    parser.add_argument("--google-hours-csv", default="", help="Optional Google Maps hours export in the same row schema.")
    parser.add_argument("--api-key", default=os.environ.get("BRIGHT_DATA_API_KEY", ""), help="Optional Bright Data token for Google secondary lookup.")
    parser.add_argument("--serp-zone", default="", help="Optional Bright Data SERP zone override.")
    parser.add_argument("--web-unlocker-zone", default="", help="Optional Bright Data Web Unlocker zone override.")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--workers", type=int, default=8, help="Parallel website workers.")
    parser.add_argument("--progress-every", type=int, default=25, help="Print/checkpoint every N completed rows.")
    parser.add_argument("--resume", action="store_true", help="Resume from the .partial.csv checkpoint if present.")
    parser.add_argument("--start-row", type=int, default=0, help="Optional Source Row to start from.")
    parser.add_argument("--end-row", type=int, default=0, help="Optional Source Row to end at.")
    parser.add_argument("--mode", choices=["fast", "full"], default="fast", help="fast checks fewer site pages; full checks more.")
    args = parser.parse_args()
    if args.serp_zone:
        os.environ["BRIGHT_DATA_SERP_ZONE"] = args.serp_zone
    if args.web_unlocker_zone:
        os.environ["BRIGHT_DATA_WEB_UNLOCKER_ZONE"] = args.web_unlocker_zone

    input_path = Path(args.input)
    output_dir = Path(args.output_dir) if args.output_dir else input_path.parent
    page_cache_dir = common.shared_page_cache_dir()
    google_cache_dir = common.ensure_dir(common.CACHE_ROOT / output_dir.name / "05_hours" / "google")
    rows = common.read_standard_rows(input_path)
    rows = common.apply_row_window(rows, args.start_row, args.end_row)
    if args.limit:
        rows = rows[: args.limit]
    google_rows = load_google_hours(args.google_hours_csv)

    out_csv = Path(args.output) if args.output else output_dir / "05_hours_scraped.csv"
    headers = common.STANDARD_HEADERS + ["Source Row"] + META_HEADERS
    checkpoint = common.checkpoint_path_for(out_csv)
    max_pages = common.mode_max_pages(args.mode)
    results = common.process_rows_parallel(
        rows,
        lambda row: scrape_one(row, page_cache_dir, google_cache_dir, google_rows, args.api_key, max_pages),
        workers=args.workers,
        progress_every=args.progress_every,
        checkpoint_path=checkpoint,
        headers=headers,
        resume=args.resume,
    )
    common.write_csv(out_csv, results, headers)

    counts = Counter(row.get("Hours Source", "") for row in results)
    report = output_dir / "05_hours_report.txt"
    lines = [
        "Step 5 hours scrape report",
        "",
        f"Input: {input_path}",
        f"Output: {out_csv}",
        f"Rows checked: {len(results)}",
        f"Mode: {args.mode} ({max_pages} pages max per website)",
        f"Workers: {args.workers}",
        f"Checkpoint: {checkpoint}",
        f"Bright Data SERP zone: {common.bright_data_serp_zone() if args.api_key else 'not used'}",
        f"Bright Data Web Unlocker zone: {common.bright_data_web_unlocker_zone() if args.api_key else 'not used'}",
        "Sources allowed: official website first; Google Maps secondary only.",
        "",
        "Counts:",
    ]
    for key, count in counts.most_common():
        lines.append(f"- {key or 'none'}: {count}")
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(out_csv)


if __name__ == "__main__":
    main()
