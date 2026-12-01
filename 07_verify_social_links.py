from __future__ import annotations

import argparse
import re
from collections import Counter
from pathlib import Path
from urllib.parse import unquote, urlparse

import common


META_HEADERS = [
    "Original Socials",
    "Original Socials 2",
    "Social Verification Status",
    "Social Verification Notes",
    "Socials Status",
    "Socials 2 Status",
    "Official Website Social Evidence",
]

BAD_SOCIAL_RE = re.compile(
    r"(sharer|share\?|/share|intent/tweet|dialog/share|plugins/|login\.php|checkpoint|recover|privacy|policies)",
    re.I,
)
NOT_OPEN_RE = re.compile(
    r"(log in|login|sign up|create new account|security check|captcha|page not found|content isn't available|"
    r"this page isn't available|sorry, this content isn't available|temporarily unavailable)",
    re.I,
)


def social_profile_key(url: str) -> str:
    url = common.clean_url(url)
    parsed = urlparse(url)
    host = common.domain(url)
    path = unquote(parsed.path or "").strip("/").lower()
    path = re.sub(r"/+$", "", path)
    if host.endswith("facebook.com") and path == "profile.php":
        return f"{host}/profile.php?{parsed.query.lower()}"
    if host.endswith("youtube.com") and path.startswith(("channel/", "c/", "user/", "@")):
        return f"{host}/{path}"
    first = path.split("/", 1)[0] if path else ""
    return f"{host}/{first}".rstrip("/")


def same_social_profile(left: str, right: str) -> bool:
    return bool(left and right and social_profile_key(left) == social_profile_key(right))


def compact(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", common.norm(value).lower())


def social_url_matches_venue(row: dict[str, str], url: str) -> bool:
    hay = compact(unquote(urlparse(common.clean_url(url)).path))
    if not hay:
        return False
    tokens = [token for token in common.venue_tokens(row.get("Venue", "")) if len(token) >= 3]
    if not tokens:
        return False
    hits = sum(1 for token in tokens[:8] if token in hay)
    return hits >= min(2, len(tokens)) or any(len(token) >= 5 and token in hay for token in tokens)


def page_looks_open(page: common.Page, url: str) -> tuple[bool, str]:
    if not page.ok:
        return False, page.error or f"HTTP status {page.status or 'unknown'}"
    final = (page.final_url or url).lower()
    title_text = f"{page.title} {page.text[:1500]}".lower()
    if any(part in final for part in ["/login", "login.php", "/checkpoint", "/sorry"]):
        return False, "redirected to login/checkpoint/unavailable page"
    if NOT_OPEN_RE.search(title_text):
        return False, "page content indicates login, security check, or unavailable page"
    return True, "opened"


def fetch_official_socials(row: dict[str, str], cache_dir: Path, max_pages: int) -> list[str]:
    website = common.clean_url(row.get("Website", ""))
    if not website:
        return []
    if common.is_social_url(website) or common.website_status_blocks_scrape(row.get("Website Status", "")):
        return []
    pages = common.fetch_site_pages(website, cache_dir=cache_dir, max_pages=max_pages)
    socials: list[str] = []
    for page in pages:
        if not page.ok:
            continue
        for social in common.extract_socials(page.links or []):
            if BAD_SOCIAL_RE.search(social):
                continue
            if social not in socials:
                socials.append(social)
    return socials


def verify_social(
    row: dict[str, str],
    url: str,
    official_socials: list[str],
    cache_dir: Path,
) -> tuple[str, str, str]:
    url = common.clean_url(url)
    if not url:
        return "", "Blank", "No social link supplied."
    if not common.is_social_url(url):
        return "", "Wrong type", "URL is not a supported social profile."
    if BAD_SOCIAL_RE.search(url):
        return "", "Wrong type", "URL is a share/login/plugin link, not a profile."

    page = common.fetch_url(url, cache_dir=cache_dir)
    opened, open_note = page_looks_open(page, url)
    if not opened:
        return "", "Not accessible", open_note

    final_url = common.clean_url(page.final_url or url)
    evidence_match = any(same_social_profile(final_url, official) or same_social_profile(url, official) for official in official_socials)
    if common.page_matches_venue(row, page):
        return final_url, "OK", "Opened and page title/text matched venue/address."
    if social_url_matches_venue(row, final_url) or social_url_matches_venue(row, url):
        note = "Opened and profile URL matched venue name."
        if evidence_match:
            note = "Opened, profile URL matched venue name, and official website links to it."
        return final_url, "OK", note
    return "", "Venue mismatch", "Opened, but venue name/address did not match."


def verify_row(row: dict[str, str], cache_dir: Path, max_pages: int, check_all_socials: bool) -> dict[str, str]:
    out = dict(row)
    original = [common.clean_url(row.get("Socials", "")), common.clean_url(row.get("Socials 2", ""))]
    out["Original Socials"] = original[0]
    out["Original Socials 2"] = original[1]
    out["Social Verification Status"] = ""
    out["Social Verification Notes"] = ""
    out["Socials Status"] = ""
    out["Socials 2 Status"] = ""
    out["Official Website Social Evidence"] = ""

    has_supplied_social = any(original)
    official_socials = fetch_official_socials(row, cache_dir, max_pages) if has_supplied_social else []
    out["Official Website Social Evidence"] = "; ".join(official_socials[:4])

    kept: list[str] = []
    statuses: list[str] = []
    notes: list[str] = []
    for idx, url in enumerate(original, start=1):
        if kept and not check_all_socials:
            statuses.append("Skipped")
            notes.append(f"Social {idx}: Skipped - one valid social link already kept")
            continue
        verified_url, status, note = verify_social(row, url, official_socials, cache_dir / "social_pages")
        statuses.append(status)
        if note:
            notes.append(f"Social {idx}: {status} - {note}")
        if verified_url and verified_url not in kept:
            kept.append(verified_url)

    out["Socials"] = kept[0] if len(kept) >= 1 else ""
    out["Socials 2"] = kept[1] if len(kept) >= 2 else ""
    out["Socials Status"] = statuses[0] if statuses else "Blank"
    out["Socials 2 Status"] = statuses[1] if len(statuses) > 1 else "Blank"

    if kept:
        out["Social Verification Status"] = "OK"
    elif any(status not in {"Blank"} for status in statuses):
        out["Social Verification Status"] = "Removed"
    else:
        out["Social Verification Status"] = "Blank"
    out["Social Verification Notes"] = "; ".join(notes)

    if original[0] and "facebook.com" in common.domain(original[0]) and not out["Socials"]:
        common.append_note(out, "facebook social removed because it did not open or did not match venue")
    if original[1] and "facebook.com" in common.domain(original[1]) and original[1] not in kept:
        common.append_note(out, "facebook social removed because it did not open or did not match venue")
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Step 7: verify social links by opening them and matching the venue.")
    parser.add_argument("--input", required=True, help="CSV from step 6.")
    parser.add_argument("--output-dir", default="", help="Project output folder.")
    parser.add_argument("--output", default="", help="Optional exact CSV output path.")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--workers", type=int, default=8, help="Parallel link workers.")
    parser.add_argument("--progress-every", type=int, default=25, help="Print/checkpoint every N completed rows.")
    parser.add_argument("--resume", action="store_true", help="Resume from the .partial.csv checkpoint if present.")
    parser.add_argument("--start-row", type=int, default=0, help="Optional Source Row to start from.")
    parser.add_argument("--end-row", type=int, default=0, help="Optional Source Row to end at.")
    parser.add_argument("--mode", choices=["fast", "full"], default="fast", help="fast checks fewer official-site evidence pages; full checks more.")
    parser.add_argument("--check-all-socials", action="store_true", help="Verify both social columns. Default stops after one valid social.")
    args = parser.parse_args()

    input_path = Path(args.input)
    output_dir = Path(args.output_dir) if args.output_dir else input_path.parent
    cache_dir = common.shared_page_cache_dir()
    rows = common.read_standard_rows(input_path)
    rows = common.apply_row_window(rows, args.start_row, args.end_row)
    if args.limit:
        rows = rows[: args.limit]

    out_csv = Path(args.output) if args.output else output_dir / "07_social_links_verified.csv"
    headers = common.STANDARD_HEADERS + ["Source Row"] + META_HEADERS
    checkpoint = common.checkpoint_path_for(out_csv)
    max_pages = common.mode_max_pages(args.mode)
    results = common.process_rows_parallel(
        rows,
        lambda row: verify_row(row, cache_dir, max_pages, args.check_all_socials),
        workers=args.workers,
        progress_every=args.progress_every,
        checkpoint_path=checkpoint,
        headers=headers,
        resume=args.resume,
    )
    common.write_csv(out_csv, results, headers)

    counts = Counter(row.get("Social Verification Status", "") for row in results)
    report = output_dir / "07_social_link_verification_report.txt"
    lines = [
        "Step 7 social link verification report",
        "",
        f"Input: {input_path}",
        f"Output: {out_csv}",
        f"Rows checked: {len(results)}",
        f"Mode: {args.mode} ({max_pages} official-site evidence pages max)",
        f"Workers: {args.workers}",
        f"Checkpoint: {checkpoint}",
        f"Check all socials: {args.check_all_socials}",
        "Rule: social links must open and match the venue. Facebook links that do not open are removed.",
        "",
        "Counts:",
    ]
    for key, count in counts.most_common():
        lines.append(f"- {key or 'none'}: {count}")
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(out_csv)


if __name__ == "__main__":
    main()
