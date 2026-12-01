from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

import common


META_HEADERS = [
    "Original Ticket Link",
    "Ticket Link Status",
    "Ticket Link HTTP Status",
    "Ticket Link Final URL",
    "Ticket Link Notes",
]


def classify_ticket(row: dict[str, str], url: str, page: common.Page) -> tuple[str, str]:
    if not url:
        return "Blank", "No ticket/admission URL exists."
    if common.is_social_url(url):
        return "Wrong type", "Social links are not allowed in Ticket link / Website."
    if common.looks_like_document_or_image(url):
        return "Wrong type", "Document/image links are not allowed in Ticket link / Website."
    if common.BAD_TICKET_RE.search(url):
        return "Wrong type", "Gift card, membership, party, donation, or unrelated URL."
    if not page.ok:
        return "Not accessible", page.error or f"HTTP status {page.status}"

    priority = common.ticket_priority(page.final_url or url, page.title)
    if priority >= 60:
        if common.is_trusted_booking(page.final_url or url) or common.page_matches_venue(row, page) or common.domain_root(url) == common.domain_root(row.get("Website", "")):
            return "OK", "Ticket/admission/activity URL opened and matched allowed link type."
        return "Needs review", "Allowed link type opened, but page did not strongly match venue/address."

    if common.comparable_url(common.home_url(url)) == common.comparable_url(common.home_url(row.get("Website", ""))):
        return "Homepage fallback", "Homepage is allowed only as a last resort."

    return "Wrong type", "URL is not a ticket, booking, admissions, activities, or homepage fallback."


def verify_one(row: dict[str, str], cache_dir: Path, clear_invalid: bool) -> dict[str, str]:
    out = dict(row)
    original = common.clean_url(row.get("Ticket link / Website", ""))
    out["Original Ticket Link"] = original
    out["Ticket Link Status"] = ""
    out["Ticket Link HTTP Status"] = ""
    out["Ticket Link Final URL"] = ""
    out["Ticket Link Notes"] = ""

    if not original:
        out["Ticket Link Status"] = "Blank"
        out["Ticket Link Notes"] = "No existing ticket URL to verify."
        return out

    page = common.fetch_url(original, cache_dir=cache_dir)
    out["Ticket Link HTTP Status"] = str(page.status or "")
    out["Ticket Link Final URL"] = page.final_url
    status, note = classify_ticket(row, original, page)
    out["Ticket Link Status"] = status
    out["Ticket Link Notes"] = note
    if status in {"OK", "Homepage fallback"}:
        out["Ticket link / Website"] = common.clean_url(page.final_url or original)
    elif clear_invalid:
        out["Ticket link / Website"] = ""
        common.append_note(out, "ticket link cleared because it did not pass verification")
    else:
        out["Ticket link / Website"] = original
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Step 6: verify existing Ticket link / Website values only.")
    parser.add_argument("--input", required=True, help="CSV from step 5.")
    parser.add_argument("--output-dir", default="", help="Project output folder.")
    parser.add_argument("--output", default="", help="Optional exact CSV output path.")
    parser.add_argument("--keep-invalid", action="store_true", help="Keep invalid links instead of clearing them.")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--workers", type=int, default=8, help="Parallel link workers.")
    parser.add_argument("--progress-every", type=int, default=25, help="Print/checkpoint every N completed rows.")
    parser.add_argument("--resume", action="store_true", help="Resume from the .partial.csv checkpoint if present.")
    parser.add_argument("--start-row", type=int, default=0, help="Optional Source Row to start from.")
    parser.add_argument("--end-row", type=int, default=0, help="Optional Source Row to end at.")
    args = parser.parse_args()

    input_path = Path(args.input)
    output_dir = Path(args.output_dir) if args.output_dir else input_path.parent
    cache_dir = common.shared_page_cache_dir()
    rows = common.read_standard_rows(input_path)
    rows = common.apply_row_window(rows, args.start_row, args.end_row)
    if args.limit:
        rows = rows[: args.limit]

    out_csv = Path(args.output) if args.output else output_dir / "06_ticket_links_verified.csv"
    headers = common.STANDARD_HEADERS + ["Source Row"] + META_HEADERS
    checkpoint = common.checkpoint_path_for(out_csv)
    results = common.process_rows_parallel(
        rows,
        lambda row: verify_one(row, cache_dir, clear_invalid=not args.keep_invalid),
        workers=args.workers,
        progress_every=args.progress_every,
        checkpoint_path=checkpoint,
        headers=headers,
        resume=args.resume,
    )
    common.write_csv(out_csv, results, headers)

    counts = Counter(row.get("Ticket Link Status", "") for row in results)
    report = output_dir / "06_ticket_link_verification_report.txt"
    lines = [
        "Step 6 ticket link verification report",
        "",
        f"Input: {input_path}",
        f"Output: {out_csv}",
        f"Rows checked: {len(results)}",
        f"Workers: {args.workers}",
        f"Checkpoint: {checkpoint}",
        "Rule: this step verifies existing links only; it never searches for replacements.",
        "",
        "Counts:",
    ]
    for key, count in counts.most_common():
        lines.append(f"- {key or 'none'}: {count}")
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(out_csv)


if __name__ == "__main__":
    main()
