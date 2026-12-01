from __future__ import annotations

import argparse
import re
from pathlib import Path

import common


META_HEADERS = [
    "Details Source URL",
    "Phone Source",
    "Email Source",
    "Social Source",
]


def social_matches_row(row: dict[str, str], url: str) -> bool:
    clean = common.clean_url(url)
    handle = re.sub(r"[^a-z0-9]+", "", clean.lower())
    tokens = [token for token in common.venue_tokens(row.get("Venue", "")) if len(token) >= 4]
    if not tokens:
        return False
    return any(token in handle for token in tokens)


def scrape_one(row: dict[str, str], cache_dir: Path, max_pages: int) -> dict[str, str]:
    out = dict(row)
    out.setdefault("Details Source URL", "")
    out.setdefault("Phone Source", "")
    out.setdefault("Email Source", "")
    out.setdefault("Social Source", "")

    website = common.clean_url(row.get("Website", ""))
    if not website:
        common.append_note(out, "details not scraped because website is blank")
        return out
    if common.is_social_url(website) or row.get("Website Status") == "Wrong type":
        common.append_note(out, "details not scraped because website is not an official website")
        return out
    if common.website_status_blocks_scrape(row.get("Website Status", "")):
        common.append_note(out, "details not scraped because website is not verified/open")
        return out
    if row.get("Website Status") not in {"OK", "Corrected", ""}:
        common.append_note(out, "details need manual review because website is not verified")

    pages = common.fetch_site_pages(website, cache_dir=cache_dir, max_pages=max_pages)
    open_pages = [page for page in pages if page.ok]
    if not open_pages:
        common.append_note(out, "details not scraped because verified website did not open")
        return out
    out["Details Source URL"] = open_pages[0].final_url or open_pages[0].url

    phones: list[tuple[str, str]] = []
    emails: list[tuple[str, str]] = []
    socials: list[tuple[str, str]] = []
    for page in open_pages:
        source = page.final_url or page.url
        for phone in common.extract_phones(page.text):
            if phone not in [p for p, _ in phones]:
                phones.append((phone, source))
        for email in common.extract_emails(page.text):
            if email not in [e for e, _ in emails]:
                emails.append((email, source))
        for social in common.extract_socials(page.links or []):
            if social_matches_row(out, social) and social not in [s for s, _ in socials]:
                socials.append((social, source))

    existing_phone = common.normalize_phone(out.get("Phone number", ""))
    if not existing_phone and phones:
        out["Phone number"] = phones[0][0]
        out["Phone Source"] = phones[0][1]
    else:
        out["Phone number"] = existing_phone
        out["Phone Source"] = "existing value kept" if existing_phone else ""

    if not out.get("Email") and emails:
        out["Email"] = emails[0][0]
        out["Email Source"] = emails[0][1]
    elif out.get("Email"):
        out["Email"] = common.normalize_email(out.get("Email", ""))
        out["Email Source"] = "existing value kept"

    existing_socials = [common.clean_url(out.get("Socials", "")), common.clean_url(out.get("Socials 2", ""))]
    existing_socials = [url for url in existing_socials if common.is_social_url(url)]
    if not existing_socials and socials:
        out["Socials"] = socials[0][0]
        out["Socials 2"] = socials[1][0] if len(socials) > 1 else ""
        out["Social Source"] = socials[0][1]
    else:
        out["Socials"] = existing_socials[0] if len(existing_socials) >= 1 else ""
        out["Socials 2"] = existing_socials[1] if len(existing_socials) >= 2 else ""
        out["Social Source"] = "existing value kept" if existing_socials else ""

    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Step 4: use verified website to scrape contact and social details only.")
    parser.add_argument("--input", required=True, help="CSV from step 3.")
    parser.add_argument("--output-dir", default="", help="Project output folder.")
    parser.add_argument("--output", default="", help="Optional exact CSV output path.")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--workers", type=int, default=8, help="Parallel website workers.")
    parser.add_argument("--progress-every", type=int, default=25, help="Print/checkpoint every N completed rows.")
    parser.add_argument("--resume", action="store_true", help="Resume from the .partial.csv checkpoint if present.")
    parser.add_argument("--start-row", type=int, default=0, help="Optional Source Row to start from.")
    parser.add_argument("--end-row", type=int, default=0, help="Optional Source Row to end at.")
    parser.add_argument("--mode", choices=["fast", "full"], default="fast", help="fast checks fewer site pages; full checks more.")
    args = parser.parse_args()

    input_path = Path(args.input)
    output_dir = Path(args.output_dir) if args.output_dir else input_path.parent
    cache_dir = common.shared_page_cache_dir()
    rows = common.read_standard_rows(input_path)
    rows = common.apply_row_window(rows, args.start_row, args.end_row)
    if args.limit:
        rows = rows[: args.limit]

    out_csv = Path(args.output) if args.output else output_dir / "04_details_scraped.csv"
    headers = common.STANDARD_HEADERS + ["Source Row"] + META_HEADERS
    checkpoint = common.checkpoint_path_for(out_csv)
    max_pages = common.mode_max_pages(args.mode)
    results = common.process_rows_parallel(
        rows,
        lambda row: scrape_one(row, cache_dir, max_pages),
        workers=args.workers,
        progress_every=args.progress_every,
        checkpoint_path=checkpoint,
        headers=headers,
        resume=args.resume,
    )
    common.write_csv(out_csv, results, headers)

    phone_added = sum(1 for row in results if row.get("Phone Source") and row.get("Phone Source") != "existing value kept")
    email_added = sum(1 for row in results if row.get("Email Source") and row.get("Email Source") != "existing value kept")
    social_added = sum(1 for row in results if row.get("Social Source") and row.get("Social Source") != "existing value kept")
    source_blank = sum(1 for row in results if not row.get("Details Source URL"))
    report = output_dir / "04_scrape_details_report.txt"
    lines = [
        "Step 4 official website details scrape report",
        "",
        f"Input: {input_path}",
        f"Output: {out_csv}",
        f"Rows checked: {len(results)}",
        f"Mode: {args.mode} ({max_pages} pages max per website)",
        f"Workers: {args.workers}",
        f"Checkpoint: {checkpoint}",
        "",
        "Scope:",
        "- Scrapes phone, email, and social links from verified official websites.",
        "- Does not scrape or update Ticket link / Website.",
        "",
        "Counts:",
        f"- phone values added from official website: {phone_added}",
        f"- email values added from official website: {email_added}",
        f"- social values added from official website: {social_added}",
        f"- rows without scraped details source: {source_blank}",
    ]
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(out_csv)


if __name__ == "__main__":
    main()
