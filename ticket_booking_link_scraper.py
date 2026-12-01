from __future__ import annotations

import argparse
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import common


SUGGESTION_HEADERS = [
    "Source Row",
    "Venue",
    "Website",
    "Existing Ticket link / Website",
    "Existing Priority",
    "Suggested Ticket / Booking Link",
    "Suggested Priority",
    "Suggested Source URL",
    "Action",
    "Notes",
]

APPLY_META_HEADERS = [
    "Ticket Scraper Existing Link",
    "Ticket Scraper Suggested Link",
    "Ticket Scraper Suggested Priority",
    "Ticket Scraper Source URL",
    "Ticket Scraper Notes",
]


def row_text(row: dict[str, str]) -> str:
    return " ".join([row.get("Title", ""), row.get("Venue", ""), row.get("About", ""), row.get("Website", "")]).lower()


def ticket_allowed_for_row(row: dict[str, str], url: str) -> bool:
    url = common.clean_url(url)
    low = url.lower()
    if not common.is_good_ticket_url(url):
        return False
    title_venue = f"{row.get('Title', '')} {row.get('Venue', '')}".lower()
    if re.search(r"(tee-time|book-tee-time)", low) and "golf" not in title_venue:
        return False
    if re.search(r"(party-packages|book-a-party|birthday|gift|membership|donation|cart(?:$|[/?#]))", low):
        return False
    return True


def priority_label(priority: int) -> str:
    if priority >= 100:
        return "direct booking/ticket page"
    if priority >= 80:
        return "prices/admissions page"
    if priority >= 60:
        return "activities/attractions page"
    if priority > 0:
        return "ticket candidate"
    return ""


def choose_ticket(row: dict[str, str], pages: list[common.Page], include_homepage_fallback: bool) -> tuple[str, str, str, str]:
    candidates: list[tuple[int, str, str]] = []
    website_root = common.domain_root(row.get("Website", ""))
    for page in pages:
        if not page.ok:
            continue
        page_url = page.final_url or page.url
        own_priority = common.ticket_priority(page_url, page.title)
        if own_priority and ticket_allowed_for_row(row, page_url):
            candidates.append((own_priority, page_url, page_url))
        for url, text in page.links or []:
            url = common.clean_url(url)
            priority = common.ticket_priority(url, text)
            if not priority or not ticket_allowed_for_row(row, url):
                continue
            if common.domain_root(url) == website_root or common.is_trusted_booking(url):
                candidates.append((priority, url, page_url))

    seen: set[str] = set()
    unique: list[tuple[int, str, str]] = []
    for priority, url, source in sorted(candidates, key=lambda item: item[0], reverse=True):
        key = common.comparable_url(url)
        if key and key not in seen:
            seen.add(key)
            unique.append((priority, url, source))

    if unique:
        priority, url, source = unique[0]
        return url, source, priority_label(priority), ""
    if include_homepage_fallback and row.get("Website"):
        home = common.home_url(row.get("Website", ""))
        return home, home, "homepage fallback", "No direct booking/admission/activity page found; homepage used as last resort."
    return "", "", "", "No ticket/booking candidate found."


def scrape_one(row: dict[str, str], cache_dir: Path, include_homepage_fallback: bool, max_pages: int) -> tuple[dict[str, str], dict[str, str]]:
    existing = common.clean_url(row.get("Ticket link / Website", ""))
    website = common.clean_url(row.get("Website", ""))
    existing_priority = priority_label(common.ticket_priority(existing)) or ("existing value" if existing else "")

    suggestion = {
        "Source Row": row.get("Source Row", ""),
        "Venue": row.get("Venue", ""),
        "Website": website,
        "Existing Ticket link / Website": existing,
        "Existing Priority": existing_priority,
        "Suggested Ticket / Booking Link": "",
        "Suggested Priority": "",
        "Suggested Source URL": "",
        "Action": "",
        "Notes": "",
    }
    applied = dict(row)
    applied["Ticket Scraper Existing Link"] = existing
    applied["Ticket Scraper Suggested Link"] = ""
    applied["Ticket Scraper Suggested Priority"] = ""
    applied["Ticket Scraper Source URL"] = ""
    applied["Ticket Scraper Notes"] = ""

    if not website:
        suggestion["Action"] = "manual review"
        suggestion["Notes"] = "Website is blank."
        applied["Ticket Scraper Notes"] = suggestion["Notes"]
        return suggestion, applied
    if common.is_social_url(website) or row.get("Website Status") == "Wrong type":
        suggestion["Action"] = "manual review"
        suggestion["Notes"] = "Website is not an official website."
        applied["Ticket Scraper Notes"] = suggestion["Notes"]
        return suggestion, applied

    pages = common.fetch_site_pages(website, cache_dir=cache_dir, max_pages=max_pages)
    open_pages = [page for page in pages if page.ok]
    if not open_pages:
        suggestion["Action"] = "manual review"
        suggestion["Notes"] = "Official website did not open."
        applied["Ticket Scraper Notes"] = suggestion["Notes"]
        return suggestion, applied

    suggested, source, label, note = choose_ticket(row, open_pages, include_homepage_fallback)
    suggestion["Suggested Ticket / Booking Link"] = suggested
    suggestion["Suggested Priority"] = label
    suggestion["Suggested Source URL"] = source
    suggestion["Notes"] = note

    applied["Ticket Scraper Suggested Link"] = suggested
    applied["Ticket Scraper Suggested Priority"] = label
    applied["Ticket Scraper Source URL"] = source
    applied["Ticket Scraper Notes"] = note

    if suggested and common.comparable_url(suggested) != common.comparable_url(existing):
        suggestion["Action"] = "suggest replacement" if existing else "suggest fill"
        applied["Ticket link / Website"] = suggested
    elif suggested:
        suggestion["Action"] = "keep existing"
    else:
        suggestion["Action"] = "manual review"
    return suggestion, applied


def load_suggestion_checkpoint(path: Path) -> dict[str, dict[str, str]]:
    if not path.exists():
        return {}
    _headers, rows = common.read_table(path)
    return {common.norm(row.get("Source Row")): row for row in rows if common.norm(row.get("Source Row"))}


def error_result(row: dict[str, str], exc: Exception) -> tuple[dict[str, str], dict[str, str]]:
    message = f"scraper error: {type(exc).__name__}: {str(exc)[:160]}"
    suggestion = {
        "Source Row": row.get("Source Row", ""),
        "Venue": row.get("Venue", ""),
        "Website": common.clean_url(row.get("Website", "")),
        "Existing Ticket link / Website": common.clean_url(row.get("Ticket link / Website", "")),
        "Existing Priority": "",
        "Suggested Ticket / Booking Link": "",
        "Suggested Priority": "",
        "Suggested Source URL": "",
        "Action": "manual review",
        "Notes": message,
    }
    applied = dict(row)
    applied["Ticket Scraper Existing Link"] = suggestion["Existing Ticket link / Website"]
    applied["Ticket Scraper Suggested Link"] = ""
    applied["Ticket Scraper Suggested Priority"] = ""
    applied["Ticket Scraper Source URL"] = ""
    applied["Ticket Scraper Notes"] = message
    common.append_note(applied, message)
    return suggestion, applied


def main() -> None:
    parser = argparse.ArgumentParser(description="Standalone scraper for ticket/booking/admission link suggestions.")
    parser.add_argument("--input", required=True, help="CSV from any SOP stage, usually 03_websites_filled.csv or 04_details_scraped.csv.")
    parser.add_argument("--output-dir", default="", help="Output folder. Defaults to input folder.")
    parser.add_argument("--output", default="", help="Suggestion CSV output path.")
    parser.add_argument("--apply-output", default="", help="Optional full CSV with Ticket link / Website updated from suggestions.")
    parser.add_argument("--include-homepage-fallback", action="store_true", help="Suggest homepage when no direct ticket/admission/activity page is found.")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--workers", type=int, default=8, help="Parallel website workers.")
    parser.add_argument("--progress-every", type=int, default=25, help="Print/checkpoint every N completed rows.")
    parser.add_argument("--resume", action="store_true", help="Resume from .partial.csv checkpoints if present.")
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

    suggestion_out = Path(args.output) if args.output else output_dir / "Ticket Booking Link Suggestions.csv"
    suggestion_checkpoint = common.checkpoint_path_for(suggestion_out)
    apply_out = Path(args.apply_output) if args.apply_output else None
    apply_checkpoint = common.checkpoint_path_for(apply_out) if apply_out else None
    max_pages = common.mode_max_pages(args.mode)

    suggestions: list[dict[str, str] | None] = [None] * len(rows)
    applied_rows: list[dict[str, str] | None] = [None] * len(rows)
    completed_suggestions = load_suggestion_checkpoint(suggestion_checkpoint) if args.resume else {}
    completed_applied = common.load_partial_by_source_row(apply_checkpoint) if args.resume and apply_checkpoint else {}
    todo: list[tuple[int, dict[str, str]]] = []

    for index, row in enumerate(rows):
        key = common.norm(row.get("Source Row"))
        can_resume = key and key in completed_suggestions and (not apply_out or key in completed_applied)
        if can_resume:
            suggestions[index] = completed_suggestions[key]
            applied_rows[index] = completed_applied.get(key, dict(row))
        else:
            todo.append((index, row))

    done_count = len(rows) - len(todo)
    if done_count:
        print(f"resumed {done_count}/{len(rows)} rows from checkpoint", flush=True)

    def finished_suggestions() -> list[dict[str, str]]:
        return [row for row in suggestions if row is not None]

    def finished_applied() -> list[dict[str, str]]:
        return [row for row in applied_rows if row is not None]

    def write_checkpoints() -> None:
        common.write_csv(suggestion_checkpoint, finished_suggestions(), SUGGESTION_HEADERS)
        if apply_checkpoint:
            common.write_csv(apply_checkpoint, finished_applied(), common.STANDARD_HEADERS + ["Source Row"] + APPLY_META_HEADERS)

    progress_every = max(1, args.progress_every)
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {
            pool.submit(scrape_one, row, cache_dir, args.include_homepage_fallback, max_pages): (index, row)
            for index, row in todo
        }
        for future in as_completed(futures):
            index, row = futures[future]
            try:
                suggestion, applied = future.result()
            except Exception as exc:
                suggestion, applied = error_result(row, exc)
            suggestions[index] = suggestion
            applied_rows[index] = applied
            done_count += 1
            if done_count % progress_every == 0 or done_count == len(rows):
                print(f"processed {done_count}/{len(rows)}", flush=True)
                write_checkpoints()

    write_checkpoints()
    final_suggestions = [row for row in suggestions if row is not None]
    final_applied_rows = [row for row in applied_rows if row is not None]
    common.write_csv(suggestion_out, final_suggestions, SUGGESTION_HEADERS)

    if apply_out:
        common.write_csv(apply_out, final_applied_rows, common.STANDARD_HEADERS + ["Source Row"] + APPLY_META_HEADERS)

    counts = Counter(row.get("Action", "") for row in final_suggestions)
    report = output_dir / "Ticket Booking Link Suggestions Report.txt"
    lines = [
        "Standalone ticket/booking link scraper report",
        "",
        f"Input: {input_path}",
        f"Suggestion output: {suggestion_out}",
        f"Rows checked: {len(final_suggestions)}",
        f"Mode: {args.mode} ({max_pages} pages max per website)",
        f"Workers: {args.workers}",
        f"Checkpoint: {suggestion_checkpoint}",
        "",
        "Counts:",
    ]
    for key, count in counts.most_common():
        lines.append(f"- {key or 'none'}: {count}")
    lines.extend(
        [
            "",
            "Rule:",
            "- This standalone scraper is not part of the main pipeline.",
            "- Default output is suggestions only; it does not overwrite the input file.",
            "- Use --apply-output only when you intentionally want a full CSV with suggested links applied.",
        ]
    )
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(suggestion_out)


if __name__ == "__main__":
    main()
