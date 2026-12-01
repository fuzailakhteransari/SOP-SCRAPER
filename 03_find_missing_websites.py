from __future__ import annotations

import argparse
import os
import re
from collections import Counter
from pathlib import Path
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

import requests

import common


META_HEADERS = [
    "Website Status",
    "Website HTTP Status",
    "Website Final URL",
    "Website Verified Home",
    "Website Verification Notes",
    "Website Search Source",
]


def duckduckgo_candidates(query: str) -> list[dict[str, str]]:
    url = "https://html.duckduckgo.com/html/?q=" + quote_plus(query)
    resp = requests.get(url, headers=common.SESSION.headers, timeout=25)
    resp.raise_for_status()
    items: list[dict[str, str]] = []
    if common.BeautifulSoup is None:
        return items
    soup = common.BeautifulSoup(resp.text, "html.parser")
    for a in soup.select("a.result__a"):
        href = a.get("href") or ""
        title = common.norm(a.get_text(" "))
        if not href:
            continue
        parsed = urlparse(href)
        params = parse_qs(parsed.query)
        if "uddg" in params:
            href = unquote(params["uddg"][0])
        items.append({"url": common.clean_url(href), "title": title, "description": "", "rank": str(len(items) + 1), "source": "DuckDuckGo"})
    return items[:10]


def search_candidates(row: dict[str, str], cache_dir: Path, api_key: str = "") -> list[dict[str, str]]:
    venue = row.get("Venue", "")
    address = row.get("Street Address", "")
    city = row.get("City", "")
    state = row.get("State", "")
    query = f'"{venue}" "{address}" {city} {state} official website'
    if api_key:
        serp = common.bright_google_search(query, api_key, cache_dir)
        return common.serp_result_urls(serp)
    return duckduckgo_candidates(query)


def score_candidate(row: dict[str, str], candidate: dict[str, str], page: common.Page) -> int:
    url = candidate.get("url", "")
    host = common.domain(url)
    if not host:
        return -100
    if any(skip in host for skip in common.SKIP_SEARCH_DOMAINS):
        return -80
    if common.is_social_url(url) or common.looks_like_document_or_image(url):
        return -80
    hay = f"{candidate.get('title', '')} {candidate.get('description', '')} {url} {page.title} {page.text[:5000]}".lower()
    score = 0
    tokens = common.venue_tokens(row.get("Venue", ""))
    score += sum(3 for token in tokens[:8] if token in hay)
    address = common.norm(row.get("Street Address", "")).lower()
    if address and address in hay:
        score += 12
    city = row.get("City", "").lower()
    state = row.get("State", "").lower()
    if city and city in hay:
        score += 3
    if state and re.search(rf"\b{re.escape(state)}\b", hay):
        score += 2
    compact_host = re.sub(r"[^a-z0-9]", "", host)
    for token in tokens:
        if len(token) >= 4 and token in compact_host:
            score += 5
            break
    if page.ok:
        score += 4
    if common.page_matches_venue(row, page):
        score += 10
    try:
        score -= min(5, int(candidate.get("rank") or 10) // 3)
    except Exception:
        pass
    return score


def fix_one(row: dict[str, str], cache_dir: Path, api_key: str) -> dict[str, str]:
    out = dict(row)
    status = row.get("Website Status", "")
    if status == "OK" and out.get("Website"):
        out["Website Search Source"] = "not needed"
        return out
    if status == "Accessible, needs review" and out.get("Website"):
        # Keep accessible sites unless a clearly better official result is found.
        min_score = 24
    else:
        min_score = 18

    try:
        candidates = search_candidates(row, cache_dir, api_key)
    except Exception as exc:
        out["Website Search Source"] = f"search error: {type(exc).__name__}: {str(exc)[:160]}"
        common.append_note(out, "website needs manual official-source search", "Website Verification Notes")
        return out

    best: tuple[int, dict[str, str], common.Page] | None = None
    for candidate in candidates:
        url = common.clean_url(candidate.get("url", ""))
        host = common.domain(url)
        if not url or any(skip in host for skip in common.SKIP_SEARCH_DOMAINS):
            continue
        page = common.fetch_url(url, cache_dir=cache_dir / "candidate_pages")
        score = score_candidate(row, candidate, page)
        if best is None or score > best[0]:
            best = (score, candidate, page)

    if best and best[0] >= min_score and best[2].ok and common.page_matches_venue(row, best[2]):
        page = best[2]
        out["Website"] = common.home_url(page.final_url or best[1]["url"])
        out["Website Status"] = "Corrected"
        out["Website HTTP Status"] = str(page.status)
        out["Website Final URL"] = page.final_url
        out["Website Verified Home"] = out["Website"]
        out["Website Search Source"] = f"{best[1].get('source', 'search')} score={best[0]}"
        out["Website Verification Notes"] = f"Official website filled after opening and matching venue/address: {best[1].get('title', '')}"
    else:
        out["Website Search Source"] = "no high-confidence official result"
        common.append_note(out, "website needs manual official-source search", "Website Verification Notes")
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Step 3: find official websites for blank or incorrect Website cells.")
    parser.add_argument("--input", required=True, help="CSV from step 2.")
    parser.add_argument("--output-dir", default="", help="Project output folder.")
    parser.add_argument("--output", default="", help="Optional exact CSV output path.")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--api-key", default=os.environ.get("BRIGHT_DATA_API_KEY", ""), help="Optional Bright Data token for Google SERP.")
    parser.add_argument("--serp-zone", default="", help="Optional Bright Data SERP zone override.")
    parser.add_argument("--web-unlocker-zone", default="", help="Optional Bright Data Web Unlocker zone override.")
    parser.add_argument("--workers", type=int, default=4, help="Parallel search workers. Lower this if search starts blocking.")
    parser.add_argument("--progress-every", type=int, default=25, help="Print/checkpoint every N completed rows.")
    parser.add_argument("--resume", action="store_true", help="Resume from the .partial.csv checkpoint if present.")
    parser.add_argument("--start-row", type=int, default=0, help="Optional Source Row to start from.")
    parser.add_argument("--end-row", type=int, default=0, help="Optional Source Row to end at.")
    args = parser.parse_args()
    if args.serp_zone:
        os.environ["BRIGHT_DATA_SERP_ZONE"] = args.serp_zone
    if args.web_unlocker_zone:
        os.environ["BRIGHT_DATA_WEB_UNLOCKER_ZONE"] = args.web_unlocker_zone

    input_path = Path(args.input)
    output_dir = Path(args.output_dir) if args.output_dir else input_path.parent
    cache_dir = common.ensure_dir(common.CACHE_ROOT / output_dir.name / "03_find_websites")
    rows = common.read_standard_rows(input_path)
    rows = common.apply_row_window(rows, args.start_row, args.end_row)
    if args.limit:
        rows = rows[: args.limit]

    out_csv = Path(args.output) if args.output else output_dir / "03_websites_filled.csv"
    headers = common.STANDARD_HEADERS + ["Source Row"] + META_HEADERS
    checkpoint = common.checkpoint_path_for(out_csv)
    results = common.process_rows_parallel(
        rows,
        lambda row: fix_one(row, cache_dir, args.api_key),
        workers=args.workers,
        progress_every=args.progress_every,
        checkpoint_path=checkpoint,
        headers=headers,
        resume=args.resume,
    )
    common.write_csv(out_csv, results, headers)

    counts = Counter(row.get("Website Status", "") for row in results)
    report = output_dir / "03_find_missing_websites_report.txt"
    lines = [
        "Step 3 find missing/incorrect websites report",
        "",
        f"Input: {input_path}",
        f"Output: {out_csv}",
        f"Rows checked: {len(results)}",
        f"Search mode: {'Bright Data Google SERP' if args.api_key else 'DuckDuckGo fallback'}",
        f"Bright Data SERP zone: {common.bright_data_serp_zone() if args.api_key else 'not used'}",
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
