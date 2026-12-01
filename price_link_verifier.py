#!/usr/bin/env python
"""
Evidence-first venue price and ticket-link verifier.

This script is intentionally conservative:
- It never treats Google/search snippets as proof.
- It only accepts prices found on opened pages.
- It rejects membership, gift card, donation, and party pages.
- It outputs evidence, confidence, and a manual-review queue instead of guessing.

Usage:
  python price_link_verifier.py input.csv --output-dir out --max-rows 25
  python price_link_verifier.py --input input.xlsx --output-dir out --max-pages-per-row 12

Optional BrightData:
  set BRIGHTDATA_TOKEN=...
  set BRIGHT_DATA_SERP_ZONE=your_serp_zone
  set BRIGHT_DATA_WEB_UNLOCKER_ZONE=your_unlocker_zone
  python price_link_verifier.py input.csv --use-serp --use-unlocker
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import parse_qs, quote_plus, unquote, urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0 Safari/537.36"
)
DEFAULT_BRIGHT_DATA_SERP_ZONE = "serp_api1"
DEFAULT_BRIGHT_DATA_WEB_UNLOCKER_ZONE = "web_unlocker1"


def first_env_value(*names: str, default: str = "") -> str:
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return default


def bright_data_serp_zone() -> str:
    return first_env_value("BRIGHT_DATA_SERP_ZONE", "BRIGHTDATA_SERP_ZONE", default=DEFAULT_BRIGHT_DATA_SERP_ZONE)


def bright_data_web_unlocker_zone() -> str:
    return first_env_value(
        "BRIGHT_DATA_WEB_UNLOCKER_ZONE",
        "BRIGHTDATA_WEB_UNLOCKER_ZONE",
        default=DEFAULT_BRIGHT_DATA_WEB_UNLOCKER_ZONE,
    )

SOCIAL_DOMAINS = {
    "facebook.com",
    "instagram.com",
    "twitter.com",
    "x.com",
    "tiktok.com",
    "linkedin.com",
    "youtube.com",
    "pinterest.com",
}

DIRECT_BOOKING_DOMAINS = {
    "fareharbor.com",
    "peek.com",
    "peekpro.com",
    "xola.com",
    "rezdy.com",
    "checkfront.com",
    "bookeo.com",
    "roller.app",
    "rollerdigital.com",
    "tripworks.com",
    "etix.com",
    "eventbrite.com",
    "ticketmaster.com",
    "showclix.com",
    "simpletix.com",
    "exploretock.com",
    "ticketsauce.com",
    "acmeticketing.com",
    "shopify.com",
    "shop.app",
    "square.site",
    "squarespace.com",
    "admitoneproducts.com",
}

DIRECT_KEYWORDS = {
    "book",
    "booking",
    "reserve",
    "reservation",
    "tickets",
    "ticket",
    "buy",
    "purchase",
    "checkout",
}

PRICE_PAGE_KEYWORDS = {
    "price",
    "prices",
    "pricing",
    "admission",
    "admissions",
    "rates",
    "rate",
    "fare",
    "fares",
    "fees",
    "passes",
}

ACTIVITY_KEYWORDS = {
    "activities",
    "activity",
    "packages",
    "package",
    "adventures",
    "tours",
    "tour",
    "experiences",
    "attractions",
    "things-to-do",
}

BAD_LINK_KEYWORDS = {
    "gift",
    "gift-card",
    "giftcard",
    "membership",
    "memberships",
    "member",
    "birthday",
    "party",
    "parties",
    "event",
    "events",
    "menu",
    "cart",
    "donation",
    "donate",
    "careers",
    "privacy",
    "terms",
    "login",
    "signin",
    "account",
    "blog",
    "news",
}

BAD_PRICE_CONTEXT = {
    "membership",
    "annual pass",
    "season pass",
    "gift",
    "gift card",
    "party",
    "birthday",
    "donation",
    "donate",
    "deposit",
    "parking",
    "shipping",
    "tax",
    "surcharge",
    "per month",
    "monthly",
    "/month",
    "per month",
    "yearly",
    "private event",
    "corporate",
    "wedding",
    "menu",
    "cocktail",
    "cocktails",
    "juice",
    "beer",
    "wine",
    "food",
    "pizza",
    "merchandise",
    "harness",
    "shoes",
    "chalk",
    "belay",
    "carabiner",
    "rod rental",
    "rod rentals",
    "punch pass",
    "punch passes",
    "one month",
    "monthly pass",
    "start-up fee",
    "startup fee",
    "eft",
    "butterfly encounter",
    "butterfly",
    "add a movie",
    "add a theater",
    "theater",
    "see what's showing",
    "discount",
    "off admission",
    "aaa",
    "teacher",
    "teachers",
    "reciprocal",
    "narm",
    "library pass",
    "reduced admission",
    "registration renewal",
    "one-year",
    "annually",
    "annual",
    "park pass",
    "park passes",
    "extra fare",
    "additional surcharge",
    "surcharge",
    "transfer charge",
    "private game",
    "private package",
    "additional player",
    "initial 10",
    "gold package",
    "arcade card",
    "reward",
    "rewards",
    "play card",
    "reload",
    "balance",
    "credit balance",
    "spend",
    "earn rewards",
}

GOOD_PRICE_CONTEXT = {
    "admission",
    "ticket",
    "tickets",
    "general admission",
    "adult",
    "child",
    "children",
    "senior",
    "youth",
    "student",
    "guest",
    "entry",
    "entrance",
    "price",
    "prices",
    "pricing",
    "rate",
    "rates",
    "fare",
    "fares",
    "from",
    "starting at",
    "starts at",
    "per person",
    "person",
    "tour",
    "trips",
    "trip",
    "cruise",
    "cruises",
    "sail",
    "sailing",
    "ride",
    "rides",
    "hour",
    "hours",
    "session",
    "game",
    "games",
}


@dataclass
class FetchResult:
    requested_url: str
    final_url: str
    status_code: int
    text: str
    method: str
    error: str = ""


@dataclass
class LinkCandidate:
    url: str
    text: str
    source_url: str
    link_type: str
    score: int
    reject_reason: str = ""


@dataclass
class PriceCandidate:
    price: float
    raw_price: str
    context: str
    source_url: str
    source_method: str
    score: int
    rejected: bool = False
    reject_reason: str = ""
    audience: str = "unknown"
    audience_reason: str = ""


@dataclass
class RowResult:
    row_number: int
    venue: str
    existing_price: str
    verified_price: str
    price_status: str
    existing_ticket_link: str
    recommended_ticket_link: str
    link_status: str
    confidence: str
    needs_manual_review: str
    source_url: str
    source_method: str
    evidence_text: str
    notes: str
    rejected_links: str
    all_price_candidates: str
    official_website_used: str


def normalize_header(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.strip().lower()).strip()


def read_csv_with_duplicate_headers(path: Path) -> tuple[list[str], list[list[str]]]:
    if path.suffix.lower() in {".xlsx", ".xlsm"}:
        from openpyxl import load_workbook

        workbook = load_workbook(path, read_only=True, data_only=True)
        sheet = workbook.active
        values = list(sheet.iter_rows(values_only=True))
        if not values:
            return [], []
        headers = ["" if value is None else str(value) for value in values[0]]
        rows = [["" if value is None else str(value) for value in row] for row in values[1:]]
        return headers, rows

    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        headers = next(reader)
        rows = list(reader)
    return headers, rows


def build_col_lookup(headers: list[str]) -> dict[str, list[int]]:
    lookup: dict[str, list[int]] = {}
    for i, header in enumerate(headers):
        lookup.setdefault(normalize_header(header), []).append(i)
    return lookup


def find_cols(lookup: dict[str, list[int]], names: Iterable[str]) -> list[int]:
    found: list[int] = []
    for name in names:
        found.extend(lookup.get(normalize_header(name), []))
    return found


def first_cell(row: list[str], cols: Iterable[int]) -> str:
    for col in cols:
        if col < len(row) and row[col].strip():
            return row[col].strip()
    return ""


def all_cells(row: list[str], cols: Iterable[int]) -> list[str]:
    values = []
    for col in cols:
        if col < len(row) and row[col].strip():
            values.append(row[col].strip())
    return values


def clean_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    if url.startswith("www."):
        url = "https://" + url
    if url.startswith("http://www.google.com/url") or url.startswith("https://www.google.com/url"):
        parsed = urlparse(url)
        q = parse_qs(parsed.query)
        if q.get("q"):
            return q["q"][0]
        if q.get("url"):
            return q["url"][0]
    return url


def is_http_url(url: str) -> bool:
    parsed = urlparse(clean_url(url))
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def netloc(url: str) -> str:
    return urlparse(clean_url(url)).netloc.lower().removeprefix("www.")


def base_domain(url: str) -> str:
    host = netloc(url)
    parts = host.split(".")
    if len(parts) <= 2:
        return host
    # Good enough for US venue work. Avoid adding another dependency here.
    return ".".join(parts[-2:])


def path_words(url: str, anchor_text: str = "") -> set[str]:
    parsed = urlparse(clean_url(url))
    raw = " ".join([parsed.path, parsed.query, parsed.fragment, anchor_text])
    raw = unquote(raw).lower()
    # Keep both split tokens and compact tokens. This catches URLs such as
    # /book-online, /party-menu, and /bookingsystem without trusting snippets.
    split_tokens = set(re.findall(r"[a-z0-9]+", raw))
    compact_tokens = {token.replace("-", "").replace("_", "") for token in re.findall(r"[a-z0-9_-]+", raw)}
    return split_tokens | compact_tokens


def has_domain(url: str, domains: set[str]) -> bool:
    host = netloc(url)
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def is_social_url(url: str) -> bool:
    low = clean_url(url).lower()
    if any(domain in low for domain in SOCIAL_DOMAINS):
        return True
    return has_domain(url, SOCIAL_DOMAINS)


def is_direct_booking_domain(url: str) -> bool:
    return has_domain(url, DIRECT_BOOKING_DOMAINS)


def is_root_home(url: str) -> bool:
    parsed = urlparse(clean_url(url))
    return parsed.path in {"", "/"} and not parsed.query and not parsed.fragment


GENERIC_VENUE_TOKENS = {
    "the",
    "and",
    "for",
    "with",
    "park",
    "museum",
    "center",
    "centre",
    "city",
    "county",
    "state",
    "adventure",
    "adventures",
    "tours",
    "tour",
    "tickets",
    "ticket",
}


def distinctive_venue_tokens(venue: str) -> list[str]:
    tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9]+", venue or "")]
    return [t for t in tokens if len(t) >= 4 and t not in GENERIC_VENUE_TOKENS]


def external_link_relevant_to_venue(candidate: LinkCandidate, venue: str) -> bool:
    source_host = base_domain(candidate.source_url)
    candidate_host = base_domain(candidate.url)
    if not source_host or source_host == candidate_host:
        return True
    raw = unquote(candidate.url + " " + candidate.text).lower().replace("-", "").replace("_", "")
    tokens = distinctive_venue_tokens(venue)
    if not tokens:
        return True
    hits = sum(1 for token in tokens if token in raw)
    return hits / len(tokens) > 0.5


def classify_link(url: str, anchor_text: str, source_url: str) -> LinkCandidate:
    url = clean_url(url)
    if not is_http_url(url):
        return LinkCandidate(url, anchor_text, source_url, "Invalid URL", -100, "not-http-url")
    if is_social_url(url):
        return LinkCandidate(url, anchor_text, source_url, "Bad Link", -90, "social-link")

    words = path_words(url, anchor_text)
    parsed = urlparse(url)
    raw_link_text = unquote(" ".join([parsed.path, parsed.query, parsed.fragment, anchor_text])).lower()
    bad_hits = words & BAD_LINK_KEYWORDS
    if bad_hits:
        # The client explicitly disallows these pages as ticket links.
        return LinkCandidate(url, anchor_text, source_url, "Bad Link", -80, "bad-keyword:" + ",".join(sorted(bad_hits)))

    score = 0
    link_type = "Official Website Only"
    if is_direct_booking_domain(url):
        score += 70
        link_type = "Direct Booking"
    if words & DIRECT_KEYWORDS or any(keyword in raw_link_text for keyword in ["book", "booking", "reserve", "reservation", "ticket"]):
        score += 50
        link_type = "Direct Booking"
    if words & PRICE_PAGE_KEYWORDS or any(keyword in raw_link_text for keyword in ["price", "pricing", "admission", "rates"]):
        score += 35
        if link_type != "Direct Booking":
            link_type = "Pricing/Admission Page"
    if words & ACTIVITY_KEYWORDS or any(keyword in raw_link_text for keyword in ["activity", "activities", "package", "tour", "adventure"]):
        score += 20
        if link_type == "Official Website Only":
            link_type = "Activity/Packages Page"
    if is_root_home(url):
        score -= 25
        link_type = "Official Website Only"

    return LinkCandidate(url, anchor_text.strip(), source_url, link_type, score)


def strip_html_to_text(markup: str) -> str:
    soup = BeautifulSoup(markup or "", "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    text = soup.get_text(" ")
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def extract_links(markup: str, base_url: str) -> list[tuple[str, str]]:
    soup = BeautifulSoup(markup or "", "html.parser")
    links = []
    for a in soup.find_all("a"):
        href = a.get("href") or ""
        text = a.get_text(" ", strip=True)
        if not href:
            continue
        full = urljoin(base_url, href)
        links.append((clean_url(full), text))
    return links


def cache_key(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8", errors="ignore")).hexdigest()


class Fetcher:
    def __init__(
        self,
        cache_dir: Path,
        use_unlocker: bool = False,
        use_browser: bool = False,
        request_delay: float = 0.5,
    ) -> None:
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.use_unlocker = use_unlocker
        self.use_browser = use_browser
        self.request_delay = request_delay
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"})
        self._browser_context = None
        self._browser = None
        self._playwright = None

    def close(self) -> None:
        if self._browser_context:
            self._browser_context.close()
            self._browser_context = None
        if self._browser:
            self._browser.close()
            self._browser = None
        if self._playwright:
            self._playwright.stop()
            self._playwright = None

    def fetch(self, url: str, prefer_browser: bool = False) -> FetchResult:
        url = clean_url(url)
        if not is_http_url(url):
            return FetchResult(url, url, 0, "", "none", "invalid-url")

        cache_path = self.cache_dir / f"{cache_key(url)}.json"
        if cache_path.exists():
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            return FetchResult(**data)

        result = self._fetch_browser(url) if (prefer_browser or self.use_browser) else self._fetch_requests(url)
        if result.error and result.method == "browser":
            fallback = self._fetch_requests(url)
            if fallback.text:
                result = fallback

        if self._looks_blocked(result) and self.use_unlocker:
            unlocked = self._fetch_unlocker(url)
            if unlocked.text:
                result = unlocked

        cache_path.write_text(json.dumps(result.__dict__, ensure_ascii=False, indent=2), encoding="utf-8")
        time.sleep(self.request_delay)
        return result

    def _fetch_requests(self, url: str) -> FetchResult:
        try:
            response = self.session.get(url, timeout=25, allow_redirects=True)
            content_type = response.headers.get("content-type", "")
            text = response.text if "text" in content_type or "html" in content_type or not content_type else response.text
            return FetchResult(url, response.url, response.status_code, text, "requests")
        except Exception as exc:
            return FetchResult(url, url, 0, "", "requests", str(exc))

    def _fetch_unlocker(self, url: str) -> FetchResult:
        token = os.environ.get("BRIGHTDATA_TOKEN", "").strip()
        if not token:
            return FetchResult(url, url, 0, "", "brightdata_unlocker", "BRIGHTDATA_TOKEN missing")
        payload = {"zone": bright_data_web_unlocker_zone(), "url": url, "format": "raw"}
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        try:
            response = requests.post("https://api.brightdata.com/request", json=payload, headers=headers, timeout=60)
            return FetchResult(url, url, response.status_code, response.text, "brightdata_unlocker")
        except Exception as exc:
            return FetchResult(url, url, 0, "", "brightdata_unlocker", str(exc))

    def _fetch_browser(self, url: str) -> FetchResult:
        try:
            from playwright.sync_api import sync_playwright
        except Exception as exc:
            return FetchResult(url, url, 0, "", "browser", f"playwright import failed: {exc}")

        try:
            if self._playwright is None:
                self._playwright = sync_playwright().start()
                self._browser = self._playwright.chromium.launch(headless=True)
                self._browser_context = self._browser.new_context(user_agent=USER_AGENT)
            page = self._browser_context.new_page()
            response = page.goto(url, wait_until="domcontentloaded", timeout=35000)
            page.wait_for_timeout(2500)
            text = page.content()
            final_url = page.url
            status = response.status if response else 0
            page.close()
            return FetchResult(url, final_url, status, text, "browser")
        except Exception as exc:
            return FetchResult(url, url, 0, "", "browser", str(exc))

    @staticmethod
    def _looks_blocked(result: FetchResult) -> bool:
        if result.status_code in {401, 403, 406, 407, 408, 409, 429, 503}:
            return True
        low = (result.text or "")[:5000].lower()
        return any(marker in low for marker in ["access denied", "captcha", "cloudflare", "blocked", "enable cookies"])


def brightdata_serp(query: str) -> str:
    token = os.environ.get("BRIGHTDATA_TOKEN", "").strip()
    if not token:
        return ""
    payload = {
        "zone": bright_data_serp_zone(),
        "url": "https://www.google.com/search?q=" + quote_plus(query),
        "format": "raw",
    }
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        response = requests.post("https://api.brightdata.com/request", json=payload, headers=headers, timeout=60)
        if response.ok:
            return response.text
    except Exception:
        return ""
    return ""


def parse_serp_links(markup: str) -> list[str]:
    soup = BeautifulSoup(markup or "", "html.parser")
    urls = []
    for a in soup.find_all("a"):
        href = a.get("href") or ""
        if href.startswith("/url?"):
            parsed = urlparse("https://www.google.com" + href)
            q = parse_qs(parsed.query)
            if q.get("q"):
                href = q["q"][0]
        href = clean_url(href)
        if not is_http_url(href):
            continue
        host = netloc(href)
        if "google." in host or is_social_url(href):
            continue
        if any(blocked in host for blocked in ["yelp.", "tripadvisor.", "wikipedia.", "mapquest.", "yellowpages."]):
            continue
        urls.append(href)
    deduped = []
    seen = set()
    for url in urls:
        if url not in seen:
            deduped.append(url)
            seen.add(url)
    return deduped[:10]


def discover_official_site(venue: str, city: str, state: str) -> str:
    query = " ".join(part for part in [venue, city, state, "official website"] if part)
    markup = brightdata_serp(query)
    for url in parse_serp_links(markup):
        if not is_social_url(url):
            return url
    return ""


PRICE_RE = re.compile(r"(?<![A-Za-z0-9])(?:US\s*)?\$\s*([0-9]{1,3}(?:,[0-9]{3})*(?:\.[0-9]{1,2})?|[0-9]{1,5}(?:\.[0-9]{1,2})?)")


def normalize_price_float(value: str) -> Optional[float]:
    try:
        return round(float(value.replace(",", "")), 2)
    except Exception:
        return None


def format_price(value: float, force_cents: bool = False) -> str:
    if force_cents or value != int(value):
        return f"${value:.2f}"
    return f"${int(value)}"


ADULT_GENERAL_TERMS = {
    "adult",
    "adults",
    "general",
    "general admission",
    "regular admission",
    "standard admission",
}

DISCOUNT_AUDIENCE_TERMS = {
    "child",
    "children",
    "kid",
    "kids",
    "youth",
    "senior",
    "seniors",
    "student",
    "students",
    "veteran",
    "veterans",
    "vet",
    "vets",
    "military",
    "member",
    "members",
    "library",
    "discount",
    "reduced",
}


def infer_price_audience(context: str, before: str, after: str, price: float) -> tuple[str, str]:
    context_low = context.lower()
    near_before = before[-90:].lower()
    near_after = after[:90].lower()
    near = f"{near_before} {near_after}"

    adult_match = re.search(r"\b(adults?|general(?: admission)?|regular admission|standard admission)\b\s*[:\-]?\s*$", near_before)
    discount_match = re.search(
        r"\b(children?|kids?|youth|seniors?|students?|veterans?|vets?|military|members?)\b\s*(?:\([^)]*\))?\s*[:\-]?\s*$",
        near_before,
    )
    if adult_match:
        return "adult_general", f"nearest-label:{adult_match.group(1)}"
    if discount_match:
        return "discount_group", f"nearest-label:{discount_match.group(1)}"

    # Flattened table case, e.g. "Admission: Adults: Vets: Kids +6: $10 $7 $5".
    label_block = re.search(
        r"(admission[^$]{0,120}?(?:adults?|general)[^$]{0,120}?(?:children?|kids?|youth|seniors?|students?|veterans?|vets?|military)[^$]{0,80})$",
        near_before,
    )
    if label_block:
        prices_in_context = [normalize_price_float(match.group(1)) for match in PRICE_RE.finditer(context)]
        prices_in_context = [price for price in prices_in_context if price is not None]
        current_price = price
        if prices_in_context and current_price is not None:
            high_price = max(prices_in_context)
            if current_price == high_price:
                return "adult_general", "flattened-admission-table:highest-price"
            return "discount_group", "flattened-admission-table:lower-price"

    if any(term in near for term in ADULT_GENERAL_TERMS) and not any(term in near for term in DISCOUNT_AUDIENCE_TERMS):
        return "adult_general", "nearby-adult-general-term"
    if any(term in near for term in DISCOUNT_AUDIENCE_TERMS):
        return "discount_group", "nearby-discount-group-term"
    if "admission" in context_low and not any(term in context_low for term in DISCOUNT_AUDIENCE_TERMS):
        return "adult_general", "admission-without-discount-context"
    return "unknown", ""


def context_score(context: str, page_type: str, price: float, before: str, after: str) -> tuple[int, str]:
    low = context.lower()
    near = (before[-70:] + " " + after[:70]).lower()
    before_near = before[-70:].lower()
    after_near = after[:45].lower()
    bad_hits = [word for word in BAD_PRICE_CONTEXT if word in near]
    hard_bad_phrases = {
        "library pass",
        "reduced admission",
        "registration renewal",
        "one-year",
        "annually",
        "annual",
        "park pass",
        "park passes",
        "extra fare",
        "additional surcharge",
        "surcharge",
        "transfer charge",
        "private game",
        "private package",
        "additional player",
        "initial 10",
        "gold package",
        "punch pass",
        "punch passes",
        "one month",
        "monthly pass",
        "start-up fee",
        "startup fee",
        "eft",
        "/month",
        "per month",
        "butterfly encounter",
        "butterfly",
    }
    hard_bad_hits = [word for word in hard_bad_phrases if word in near]
    gear_words = {"harness", "shoes", "chalk", "belay", "carabiner"}
    if set(hard_bad_hits).issubset(gear_words) and "day rates" in low and price >= 10:
        hard_bad_hits = []
    if hard_bad_hits:
        return -100, "bad-price-context:" + ",".join(sorted(hard_bad_hits)[:5])
    # Admission/ticket rows can mention party or member navigation nearby. Do
    # not reject a clear low admission price just because a nav label is close.
    has_clear_admission_signal = any(word in near for word in ["admission", "ticket", "entry", "fare", "fares"])
    if "per person" in near or "per-person" in near:
        has_clear_admission_signal = True
    if set(bad_hits).issubset(gear_words) and "day rates" in low and price >= 10:
        bad_hits = []
    if bad_hits and not (has_clear_admission_signal and price < 100):
        return -100, "bad-price-context:" + ",".join(sorted(bad_hits)[:5])
    if re.search(r"\boff\b", after_near) or re.search(r"\bdiscount\b", near):
        return -100, "discount-price"
    if any(word in after_near for word in ["arcade card", "gift card", "play card"]):
        return -100, "stored-value-card-price"
    if price < 10 and any(word in near for word in ["rod rental", "rod rentals", "rental", "rentals"]):
        return -100, "rental-add-on-price"
    if any(word in before_near for word in ["cocktail", "cocktails", "juice", "beer", "wine", "menu"]):
        return -100, "food-or-drink-price"

    score = 0
    good_hits = [word for word in GOOD_PRICE_CONTEXT if word in low]
    score += min(40, len(good_hits) * 8)
    if "admission" in low:
        score += 24
    if page_type == "Direct Booking":
        score += 35
    elif page_type == "Pricing/Admission Page":
        score += 30
    elif page_type == "Activity/Packages Page":
        score += 15
    if re.search(r"\bfree admission\b|\badmission is free\b|\bfree entry\b", low):
        score += 40
    if price < 5 and not any(word in low for word in ["admission", "ticket", "entry", "game", "ride", "carousel"]):
        return -100, "suspicious-tiny-price"
    if price < 5 and any(word in low for word in ["reward", "rewards", "credit", "credits", "spend", "reload", "balance"]):
        return -100, "tiny-rewards-or-credit-price"
    return score, ""


def extract_price_candidates(
    text: str,
    source_url: str,
    source_method: str,
    page_type: str,
) -> list[PriceCandidate]:
    candidates: list[PriceCandidate] = []
    if not text:
        return candidates

    for match in PRICE_RE.finditer(text):
        price = normalize_price_float(match.group(1))
        if price is None:
            continue
        before_start = max(0, match.start() - 120)
        after_end = min(len(text), match.end() + 120)
        start = max(0, match.start() - 95)
        end = min(len(text), match.end() + 95)
        context = re.sub(r"\s+", " ", text[start:end]).strip()
        before = text[before_start : match.start()]
        after = text[match.end() : after_end]
        score, reject_reason = context_score(context, page_type, price, before, after)
        audience, audience_reason = infer_price_audience(context, before, after, price)
        candidates.append(
            PriceCandidate(
                price=price,
                raw_price=match.group(0).replace(" ", ""),
                context=context,
                source_url=source_url,
                source_method=source_method,
                score=score,
                rejected=bool(reject_reason),
                reject_reason=reject_reason,
                audience=audience,
                audience_reason=audience_reason,
            )
        )
    return candidates


def detect_free_admission(text: str) -> bool:
    low = (text or "").lower()
    free_patterns = [
        r"\bgeneral admission\s*:\s*free\b",
        r"\badmission\s*:\s*free\b",
        r"\bfree admission\b",
        r"\badmission is free\b",
        r"\bfree entry\b",
        r"\bfree to enter\b",
        r"\bfree for all\b",
    ]
    conditional_nearby = {
        "with membership",
        "members",
        "member",
        "coupon",
        "promo",
        "children",
        "under",
        "senior",
        "student",
        "veteran",
        "military",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
        "monday",
        "first",
        "last",
        "bank of america",
        "parking",
    }
    for pattern in free_patterns:
        match = re.search(pattern, low)
        if not match:
            continue
        if pattern.startswith(r"\bgeneral admission") or pattern.startswith(r"\badmission\s*:\s*free"):
            return True
        window = low[max(0, match.start() - 80) : min(len(low), match.end() + 80)]
        if not any(word in window for word in conditional_nearby):
            return True
    return False


def choose_price(
    candidates: list[PriceCandidate],
    free_confirmed: bool,
) -> tuple[str, str, str, Optional[PriceCandidate]]:
    accepted = [c for c in candidates if not c.rejected and c.score >= 30 and c.price > 0]
    if free_confirmed and not accepted:
        return "free", "Correct/Verified", "Free admission phrase found on opened source.", None
    if not accepted:
        return "", "Unable to Verify", "No trustworthy price evidence found on opened allowed pages.", None

    accepted.sort(key=lambda c: (c.price, -c.score))
    lowest = accepted[0]
    distinct = sorted({c.price for c in accepted})
    plus = "+" if len(distinct) > 1 else ""
    return format_price(lowest.price) + plus, "Updated/Verified", lowest.context, lowest


def equivalent_price(existing: str, verified: str) -> bool:
    e = existing.strip().lower()
    v = verified.strip().lower()
    if not e or not v:
        return False
    if e == v:
        return True
    e_num = normalize_price_float(e.replace("$", "").replace("+", ""))
    v_num = normalize_price_float(v.replace("$", "").replace("+", ""))
    return e_num is not None and v_num is not None and e_num == v_num and ("+" in e) == ("+" in v)


def candidate_sort_key(link: LinkCandidate) -> tuple[int, int]:
    type_rank = {
        "Direct Booking": 4,
        "Pricing/Admission Page": 3,
        "Activity/Packages Page": 2,
        "Official Website Only": 1,
        "Bad Link": -5,
        "Invalid URL": -10,
    }
    return type_rank.get(link.link_type, 0), link.score


def choose_link(candidates: list[LinkCandidate], existing_ticket: str, official_website: str) -> tuple[str, str, str]:
    allowed = [c for c in candidates if not c.reject_reason and c.link_type != "Invalid URL"]
    allowed.sort(key=candidate_sort_key, reverse=True)
    best = allowed[0] if allowed else None

    existing_ticket = clean_url(existing_ticket)
    if existing_ticket:
        existing_class = classify_link(existing_ticket, "", "")
        if not existing_class.reject_reason and existing_class.link_type in {"Direct Booking", "Pricing/Admission Page", "Activity/Packages Page"}:
            if best and best.url != existing_ticket and candidate_sort_key(best) > candidate_sort_key(existing_class):
                return best.url, "Replaced with Better Direct/Pricing Link", f"Existing link was {existing_class.link_type}; stronger link found."
            return existing_ticket, "Correct", f"Existing link classified as {existing_class.link_type}."

    if best and best.link_type in {"Direct Booking", "Pricing/Admission Page", "Activity/Packages Page"}:
        return best.url, "Replaced with Direct Booking/Pricing Link", f"Selected {best.link_type}."
    if official_website:
        return official_website, "No Direct Booking Found", "No allowed direct booking/pricing page found; kept official website."
    return "", "Unable to Verify", "No trustworthy ticket or website link found."


class VenueVerifier:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.output_dir = Path(args.output_dir).resolve()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir = self.output_dir / "cache"
        self.fetcher = Fetcher(
            self.cache_dir,
            use_unlocker=args.use_unlocker,
            use_browser=args.fetch_mode in {"browser", "auto-browser"},
            request_delay=args.request_delay,
        )

    def close(self) -> None:
        self.fetcher.close()

    def verify_file(self, input_path: Path) -> tuple[list[RowResult], list[dict]]:
        headers, rows = read_csv_with_duplicate_headers(input_path)
        lookup = build_col_lookup(headers)
        venue_cols = find_cols(lookup, ["Venue", "Venue Name"])
        title_cols = find_cols(lookup, ["Title"])
        price_cols = find_cols(lookup, ["Price", "Admission Fee", "Price / Admission Fee"])
        ticket_cols = find_cols(lookup, ["Ticket link / Website", "Ticket Link", "Booking Link"])
        website_cols = find_cols(lookup, ["Website", "Official Website"])
        city_cols = find_cols(lookup, ["City"])
        state_cols = find_cols(lookup, ["State"])
        address_cols = find_cols(lookup, ["Street Address", "Address"])

        if not venue_cols:
            raise ValueError("Could not find a Venue column.")

        start = max(0, self.args.start_row - 2)
        stop = len(rows) if self.args.max_rows <= 0 else min(len(rows), start + self.args.max_rows)
        results: list[RowResult] = []
        detail_records: list[dict] = []

        for row_index in range(start, stop):
            row = rows[row_index]
            row_number = row_index + 2
            venue = first_cell(row, venue_cols) or first_cell(row, title_cols)
            existing_price = first_cell(row, price_cols)
            existing_ticket = first_cell(row, ticket_cols)
            city = first_cell(row, city_cols)
            state = first_cell(row, state_cols)
            address = first_cell(row, address_cols)
            websites = all_cells(row, website_cols)
            result, details = self.verify_row(row_number, venue, existing_price, existing_ticket, websites, city, state, address)
            results.append(result)
            detail_records.extend(details)
            print(f"[{row_number}] {venue}: {result.verified_price or 'NO PRICE'} | {result.link_status} | {result.confidence}")
            print(f"processed {len(results)}/{max(1, stop - start)}")
        return results, detail_records

    def verify_row(
        self,
        row_number: int,
        venue: str,
        existing_price: str,
        existing_ticket: str,
        websites: list[str],
        city: str,
        state: str,
        address: str,
    ) -> tuple[RowResult, list[dict]]:
        details: list[dict] = []
        seeds = []
        existing_ticket = clean_url(existing_ticket)
        if existing_ticket:
            seeds.append(existing_ticket)
        for website in websites:
            cleaned = clean_url(website)
            if cleaned and cleaned not in seeds:
                seeds.append(cleaned)

        official_website = next((url for url in seeds if is_http_url(url) and not is_social_url(url)), "")
        if not official_website and self.args.use_serp:
            official_website = discover_official_site(venue, city, state)
            if official_website:
                seeds.append(official_website)

        pages: list[tuple[str, str, str, str]] = []
        link_candidates: list[LinkCandidate] = []
        rejected_links: list[str] = []
        price_candidates: list[PriceCandidate] = []
        visited: set[str] = set()

        crawl_queue = []
        for seed in seeds:
            if is_http_url(seed) and not is_social_url(seed):
                crawl_queue.append((seed, 0, classify_link(seed, "", "")))

        free_existing_without_ticket = existing_price.strip().lower() == "free" and not existing_ticket

        while crawl_queue and len(visited) < self.args.max_pages_per_row:
            url, depth, link_class = crawl_queue.pop(0)
            if url in visited:
                continue
            visited.add(url)
            if link_class.reject_reason:
                rejected_links.append(f"{url} ({link_class.reject_reason})")
                continue

            prefer_browser = self.args.fetch_mode in {"browser", "auto-browser"} or link_class.link_type == "Direct Booking"
            fetched = self.fetcher.fetch(url, prefer_browser=prefer_browser)
            if not fetched.text:
                details.append({"row": row_number, "venue": venue, "url": url, "type": link_class.link_type, "error": fetched.error})
                continue

            page_text = strip_html_to_text(fetched.text)
            page_type = link_class.link_type
            pages.append((fetched.final_url, fetched.method, page_type, page_text[:5000]))
            free_found = detect_free_admission(page_text)
            extracted = extract_price_candidates(page_text, fetched.final_url, fetched.method, page_type)
            price_candidates.extend(extracted)

            details.append(
                {
                    "row": row_number,
                    "venue": venue,
                    "url": fetched.final_url,
                    "source_method": fetched.method,
                    "page_type": page_type,
                    "free_admission_phrase": free_found,
                    "price_candidate_count": len(extracted),
                    "status_code": fetched.status_code,
                }
            )

            for href, text in extract_links(fetched.text, fetched.final_url):
                candidate = classify_link(href, text, fetched.final_url)
                if candidate.reject_reason:
                    if candidate.url not in rejected_links:
                        rejected_links.append(f"{candidate.url} ({candidate.reject_reason})")
                    continue
                if not external_link_relevant_to_venue(candidate, venue):
                    rejected_links.append(f"{candidate.url} (external-link-not-venue-specific)")
                    continue
                same_site = base_domain(candidate.url) == base_domain(fetched.final_url)
                booking_vendor = is_direct_booking_domain(candidate.url)
                useful = candidate.score >= 15 or candidate.link_type in {"Direct Booking", "Pricing/Admission Page"}
                if free_existing_without_ticket and candidate.link_type in {"Activity/Packages Page", "Direct Booking"}:
                    useful = False
                if useful:
                    link_candidates.append(candidate)
                if depth < self.args.max_depth and useful and (same_site or booking_vendor) and candidate.url not in visited:
                    crawl_queue.append((candidate.url, depth + 1, candidate))

        # Include seed classifications even if no crawl happened.
        for seed in seeds:
            if is_http_url(seed):
                link_candidates.append(classify_link(seed, "", "seed"))

        free_confirmed = any(d.get("free_admission_phrase") for d in details)
        selected_price_candidate: Optional[PriceCandidate]
        verified_price, price_status, evidence, selected_price_candidate = choose_price(
            price_candidates,
            free_confirmed,
        )
        if existing_price.strip().lower() == "free" and free_confirmed:
            verified_price = "free"
            price_status = "Correct/Verified"
            evidence = "Free admission phrase found on opened source and existing price is Free."
        if verified_price and equivalent_price(existing_price, verified_price):
            price_status = "Correct"
        elif verified_price:
            price_status = "Updated"
        else:
            price_status = "Unable to Verify"

        recommended_link, link_status, link_note = choose_link(link_candidates, existing_ticket, official_website)
        if verified_price == "free":
            recommended_link = ""
            if existing_ticket:
                link_status = "Remove Link for Free Admission"
                link_note = "Verified free admission; client rule says no ticket link under free price."
            else:
                link_status = "Correct"
                link_note = "Verified free admission and existing ticket link is blank."
        source_candidate = selected_price_candidate
        if not source_candidate:
            accepted_prices = [c for c in price_candidates if not c.rejected and c.score >= 20]
            if accepted_prices:
                accepted_prices.sort(key=lambda c: (c.price, -c.score))
                source_candidate = accepted_prices[0]

        if verified_price == "free":
            source_url = pages[0][0] if pages else official_website
            source_method = pages[0][1] if pages else ""
        elif source_candidate:
            source_url = source_candidate.source_url
            source_method = source_candidate.source_method
            evidence = source_candidate.context
        else:
            source_url = official_website or (pages[0][0] if pages else "")
            source_method = pages[0][1] if pages else ""

        confidence = self._confidence(price_status, link_status, source_candidate, free_confirmed, pages)
        needs_manual = "Yes" if confidence in {"Low", "Manual Review"} or price_status == "Unable to Verify" else "No"

        candidate_summary = " | ".join(
            (
                f"{format_price(c.price, force_cents=True)} score={c.score} "
                f"audience={c.audience or 'unknown'} "
                f"{c.audience_reason or ''} "
                f"{'REJECTED ' + c.reject_reason if c.rejected else ''}"
            ).strip()
            for c in sorted(price_candidates, key=lambda x: (-x.score, x.price))[:12]
        )

        result = RowResult(
            row_number=row_number,
            venue=venue,
            existing_price=existing_price,
            verified_price=verified_price,
            price_status=price_status,
            existing_ticket_link=existing_ticket,
            recommended_ticket_link=recommended_link,
            link_status=link_status,
            confidence=confidence,
            needs_manual_review=needs_manual,
            source_url=source_url,
            source_method=source_method,
            evidence_text=evidence[:700],
            notes="; ".join(filter(None, [link_note, f"Address context: {address}" if address else ""])),
            rejected_links=" | ".join(rejected_links[:20]),
            all_price_candidates=candidate_summary,
            official_website_used=official_website,
        )
        return result, details

    @staticmethod
    def _confidence(
        price_status: str,
        link_status: str,
        source_candidate: Optional[PriceCandidate],
        free_confirmed: bool,
        pages: list[tuple[str, str, str, str]],
    ) -> str:
        if price_status == "Unable to Verify":
            return "Manual Review"
        if free_confirmed:
            return "High"
        if source_candidate and source_candidate.score >= 60 and link_status in {"Correct", "Replaced with Direct Booking/Pricing Link"}:
            return "High"
        if source_candidate and source_candidate.score >= 35:
            return "Medium"
        if pages:
            return "Low"
        return "Manual Review"


def write_results(output_dir: Path, input_path: Path, results: list[RowResult], details: list[dict]) -> None:
    stem = input_path.stem
    verified_csv = output_dir / f"{stem} - price_link_audit.csv"
    details_jsonl = output_dir / f"{stem} - crawl_details.jsonl"
    manual_csv = output_dir / f"{stem} - manual_review_queue.csv"

    fieldnames = list(RowResult.__dataclass_fields__.keys())
    with verified_csv.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for result in results:
            writer.writerow(result.__dict__)

    with details_jsonl.open("w", encoding="utf-8") as f:
        for record in details:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    with manual_csv.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for result in results:
            if result.needs_manual_review == "Yes":
                writer.writerow(result.__dict__)

    summary = {
        "input": str(input_path),
        "rows_processed": len(results),
        "high_confidence": sum(1 for r in results if r.confidence == "High"),
        "medium_confidence": sum(1 for r in results if r.confidence == "Medium"),
        "low_confidence": sum(1 for r in results if r.confidence == "Low"),
        "manual_review": sum(1 for r in results if r.needs_manual_review == "Yes"),
        "prices_correct": sum(1 for r in results if r.price_status == "Correct"),
        "prices_updated": sum(1 for r in results if r.price_status == "Updated"),
        "prices_unable": sum(1 for r in results if r.price_status == "Unable to Verify"),
        "links_correct": sum(1 for r in results if r.link_status == "Correct"),
        "links_replaced": sum(1 for r in results if r.link_status.startswith("Replaced")),
        "links_unable": sum(1 for r in results if r.link_status == "Unable to Verify"),
        "audit_csv": str(verified_csv),
        "manual_review_csv": str(manual_csv),
        "crawl_details_jsonl": str(details_jsonl),
    }
    (output_dir / f"{stem} - summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    html_report = output_dir / f"{stem} - manual_review.html"
    rows = [r for r in results if r.needs_manual_review == "Yes"]
    html_rows = []
    for r in rows:
        html_rows.append(
            "<tr>"
            f"<td>{r.row_number}</td>"
            f"<td>{html.escape(r.venue)}</td>"
            f"<td>{html.escape(r.existing_price)}</td>"
            f"<td>{html.escape(r.verified_price)}</td>"
            f"<td>{html.escape(r.price_status)}</td>"
            f"<td><a href='{html.escape(r.source_url)}'>{html.escape(r.source_url)}</a></td>"
            f"<td>{html.escape(r.evidence_text)}</td>"
            f"<td>{html.escape(r.notes)}</td>"
            "</tr>"
        )
    html_report.write_text(
        """
<!doctype html>
<meta charset="utf-8">
<title>Manual Review Queue</title>
<style>
body { font-family: Arial, sans-serif; margin: 24px; }
table { border-collapse: collapse; width: 100%; }
th, td { border: 1px solid #ddd; padding: 8px; vertical-align: top; }
th { background: #f3f4f6; position: sticky; top: 0; }
td { font-size: 13px; }
a { color: #075985; }
</style>
<h1>Manual Review Queue</h1>
<table>
<thead><tr><th>Row</th><th>Venue</th><th>Existing Price</th><th>Verified Price</th><th>Status</th><th>Source</th><th>Evidence</th><th>Notes</th></tr></thead>
<tbody>
"""
        + "\n".join(html_rows)
        + """
</tbody>
</table>
""",
        encoding="utf-8",
    )

    print(json.dumps(summary, indent=2))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Evidence-first venue price and ticket-link verifier.")
    parser.add_argument("input_csv", nargs="?", help="Input CSV/XLSX file.")
    parser.add_argument("--input", dest="input_file", help="Input CSV/XLSX file. Alias for the positional input.")
    parser.add_argument("--output-dir", default="venue_verification_output", help="Output folder.")
    parser.add_argument("--mode", choices=["fast", "full"], default=None, help="Compatibility flag for UI runners; use explicit crawl flags for exact behavior.")
    parser.add_argument("--start-row", type=int, default=2, help="CSV row number to start from, including header as row 1.")
    parser.add_argument("--max-rows", type=int, default=10, help="Limit rows for step-by-step runs. Use 0 for all rows.")
    parser.add_argument("--max-pages-per-row", type=int, default=8, help="Maximum pages to open per venue.")
    parser.add_argument("--max-depth", type=int, default=1, help="Crawl depth from seed pages.")
    parser.add_argument("--request-delay", type=float, default=0.5, help="Delay between requests.")
    parser.add_argument("--fetch-mode", choices=["requests", "browser", "auto-browser"], default="requests")
    parser.add_argument("--use-serp", action="store_true", help="Use BrightData SERP to discover official websites when missing.")
    parser.add_argument("--use-unlocker", action="store_true", help="Use BrightData Web Unlocker for blocked pages.")
    parser.add_argument("--serp-zone", default="", help="Optional Bright Data SERP zone override.")
    parser.add_argument("--web-unlocker-zone", default="", help="Optional Bright Data Web Unlocker zone override.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.serp_zone:
        os.environ["BRIGHT_DATA_SERP_ZONE"] = args.serp_zone
    if args.web_unlocker_zone:
        os.environ["BRIGHT_DATA_WEB_UNLOCKER_ZONE"] = args.web_unlocker_zone
    input_value = args.input_file or args.input_csv
    if not input_value:
        raise SystemExit("Input file is required. Use positional input_csv or --input.")
    input_path = Path(input_value).resolve()
    verifier = VenueVerifier(args)
    try:
        results, details = verifier.verify_file(input_path)
        write_results(Path(args.output_dir).resolve(), input_path, results, details)
    finally:
        verifier.close()


if __name__ == "__main__":
    main()
