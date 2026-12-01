from __future__ import annotations

import csv
import hashlib
import html
import json
import math
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import parse_qsl, quote_plus, urlencode, urljoin, urlparse, urlunparse

import requests

try:
    from bs4 import BeautifulSoup
except Exception:  # pragma: no cover - dependency check happens at runtime
    BeautifulSoup = None

try:
    import openpyxl
except Exception:  # pragma: no cover - dependency check happens at runtime
    openpyxl = None


BASE_DIR = Path(__file__).resolve().parent
OUTPUT_ROOT = BASE_DIR / "Outputs"
CACHE_ROOT = BASE_DIR / "Caches"
SHARED_PAGE_CACHE = CACHE_ROOT / "_shared_pages"
DEFAULT_BRIGHT_DATA_SERP_ZONE = "serp_api1"
DEFAULT_BRIGHT_DATA_WEB_UNLOCKER_ZONE = "web_unlocker1"

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
STANDARD_HEADERS = [
    "Title",
    "Venue",
    "Price",
    "Ticket link / Website",
    "Street Address",
    "City",
    "State",
    "Zip",
    *DAYS,
    "About",
    "Image link 1",
    "Image link 2",
    "Image link 3",
    "Email",
    "Phone number",
    "Website",
    "Socials",
    "Socials 2",
    "Comment",
]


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

FINAL_HEADERS = [
    "Title",
    "Venue",
    "Price",
    "Ticket link / Website",
    "Street Address",
    "City",
    "State",
    "Zip",
    *DAYS,
    "About",
    "Image link 1",
    "Image link 2",
    "Image link 3",
    "Email",
    "Phone number",
    "Website",
    "Socials",
    "Socials 2",
]

SOCIAL_DOMAINS = (
    "facebook.com",
    "instagram.com",
    "twitter.com",
    "x.com",
    "tiktok.com",
    "youtube.com",
    "youtu.be",
    "linkedin.com",
    "pinterest.com",
)

TRUSTED_BOOKING_DOMAINS = (
    "fareharbor.com",
    "centeredgeonline.com",
    "acmeticketing.com",
    "agileticketing.net",
    "simpletix.com",
    "eventbrite.com",
    "peek.com",
    "rezdy.com",
    "trytn.com",
    "roller.app",
    "bookeo.com",
    "xola.com",
    "exploreorigin.com",
    "checkfront.com",
    "tripshock.com",
    "viator.com",
    "acuityscheduling.com",
    "checkout.square.site",
    "singenuity.com",
)

SKIP_SEARCH_DOMAINS = (
    "tripadvisor.",
    "yelp.",
    "mapquest.",
    "foursquare.",
    "restaurantji.",
    "wikipedia.",
    "wanderlog.",
    "whichmuseum.",
    "expedia.",
    "travelocity.",
    "groupon.",
    "facebook.com",
    "instagram.com",
    "tiktok.com",
    "twitter.com",
    "x.com",
    "youtube.com",
    "linkedin.com",
)

DIRECT_LINK_RE = re.compile(
    r"(?<!scrap)(?:ticket|tickets|admission|admissions|booking|book(?:ing)?(?:-|/|_|$)|reserve|reservation|pricing|prices|rates|passes|buy|checkout|schedule)",
    re.I,
)
BAD_TICKET_RE = re.compile(
    r"(gift|giftcard|gift-card|membership|member|birthday|party|book-a-party|private-event|donate|donation|sponsor|scrapbook|cart(?:/|$|[?#])|shopping-cart)",
    re.I,
)
ACTIVITIES_RE = re.compile(r"(activities|attractions|things-to-do|experiences|adventures|packages)", re.I)
TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_content",
    "utm_term",
    "utm_id",
    "fbclid",
    "gclid",
    "gbraid",
    "wbraid",
    "mc_cid",
    "mc_eid",
}

SESSION = requests.Session()
SESSION.headers.update(
    {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
)


@dataclass
class Page:
    url: str
    final_url: str = ""
    status: int = 0
    title: str = ""
    text: str = ""
    html: str = ""
    links: list[tuple[str, str]] | None = None
    error: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.status and 200 <= self.status < 400 and not self.error)


def norm(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value)
    text = text.replace("\u202f", " ").replace("\xa0", " ")
    text = text.replace("\r", " ").replace("\n", " ")
    return re.sub(r"\s+", " ", text).strip()


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def safe_project_name(input_path: Path) -> str:
    stem = input_path.stem
    stem = re.sub(r"^Copy of\s+", "", stem, flags=re.I)
    stem = re.sub(r"\s+", " ", stem).strip()
    stem = re.sub(r"[^\w.\- ]+", "", stem)
    return stem or "CSV_Clean_Project"


def default_output_dir(input_path: Path) -> Path:
    return OUTPUT_ROOT / safe_project_name(input_path)


def unique_headers(headers: list[str]) -> list[str]:
    counts: dict[str, int] = {}
    out: list[str] = []
    for i, raw in enumerate(headers, start=1):
        name = norm(raw) or f"_blank_{i}"
        counts[name] = counts.get(name, 0) + 1
        if counts[name] == 1:
            out.append(name)
        else:
            out.append(f"{name}__{counts[name]}")
    return out


def read_table(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    path = Path(path)
    if path.suffix.lower() in {".xlsx", ".xlsm"}:
        if openpyxl is None:
            raise RuntimeError("openpyxl is required to read Excel files. Run: pip install -r requirements.txt")
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
        ws = wb.active
        rows_iter = ws.iter_rows(values_only=True)
        try:
            raw_headers = [norm(v) for v in next(rows_iter)]
        except StopIteration:
            return [], []
        headers = unique_headers(raw_headers)
        rows: list[dict[str, str]] = []
        for values in rows_iter:
            row = {h: norm(values[i] if i < len(values) else "") for i, h in enumerate(headers)}
            if any(row.values()):
                rows.append(row)
        return headers, rows

    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        try:
            raw_headers = next(reader)
        except StopIteration:
            return [], []
        headers = unique_headers(raw_headers)
        rows = []
        for values in reader:
            row = {h: norm(values[i] if i < len(values) else "") for i, h in enumerate(headers)}
            if any(row.values()):
                rows.append(row)
        return headers, rows


def row_value(row: dict[str, str], *names: str) -> str:
    for name in names:
        if name in row and norm(row.get(name)):
            return norm(row.get(name))
    lowered = {k.lower(): v for k, v in row.items()}
    for name in names:
        value = norm(lowered.get(name.lower()))
        if value:
            return value
    return ""


def raw_to_standard(row: dict[str, str]) -> dict[str, str]:
    website_1 = row_value(row, "Website")
    website_2 = row_value(row, "Website__2", "Website 2")
    phone = row_value(row, "Phone number", "Phonenumber", "Phone", "Phone Number")
    return {
        "Title": row_value(row, "Title"),
        "Venue": row_value(row, "Venue", "Venue Name"),
        "Price": row_value(row, "Price"),
        "Ticket link / Website": row_value(row, "Ticket link / Website", "Ticket Link", "Ticket Website"),
        "Street Address": row_value(row, "Street Address", "Address"),
        "City": row_value(row, "City"),
        "State": row_value(row, "State"),
        "Zip": row_value(row, "Zip", "Zip Code", "Postal Code"),
        "Mon": row_value(row, "Mon", "Monday"),
        "Tue": row_value(row, "Tue", "Tuesday"),
        "Wed": row_value(row, "Wed", "Wednesday"),
        "Thu": row_value(row, "Thu", "Thursday"),
        "Fri": row_value(row, "Fri", "Friday"),
        "Sat": row_value(row, "Sat", "Saturday"),
        "Sun": row_value(row, "Sun", "Sunday"),
        "About": row_value(row, "About", "Description"),
        "Image link 1": row_value(row, "Image link", "Image link 1"),
        "Image link 2": row_value(row, "Image link__2", "Image link 2"),
        "Image link 3": row_value(row, "Image link__3", "Image link 3"),
        "Email": row_value(row, "Email"),
        "Phone number": phone,
        "Website": website_1 or website_2,
        "Socials": row_value(row, "Socials"),
        "Socials 2": row_value(row, "Socials 2", "Socials__2"),
        "Comment": row_value(row, "Comment", "Notes"),
    }


def read_standard_rows(path: Path) -> list[dict[str, str]]:
    headers, rows = read_table(path)
    if not rows:
        return []
    already_standard = (
        "Phone number" in headers
        and "Image link 1" in headers
        and "Ticket link / Website" in headers
        and "Website" in headers
    )
    out: list[dict[str, str]] = []
    for index, row in enumerate(rows, start=2):
        if already_standard:
            clean = {h: norm(row.get(h, "")) for h in STANDARD_HEADERS}
            for key, value in row.items():
                if key not in clean:
                    clean[key] = norm(value)
        else:
            clean = raw_to_standard(row)
        clean["Source Row"] = norm(row.get("Source Row")) or str(index)
        out.append(clean)
    return out


def write_csv(path: Path, rows: list[dict[str, str]], headers: list[str]) -> None:
    ensure_dir(path.parent)
    extra = []
    seen = set(headers)
    for row in rows:
        for key in row:
            if key not in seen and key not in extra:
                extra.append(key)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers + extra, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def append_note(row: dict[str, str], note: str, column: str = "Comment") -> None:
    note = norm(note)
    if not note:
        return
    current = norm(row.get(column))
    if note.lower() in current.lower():
        return
    row[column] = f"{current}; {note}".strip("; ") if current else note


def clean_url(url: Any) -> str:
    url = norm(url)
    if not url:
        return ""
    url = html.unescape(url)
    if url.startswith("//"):
        url = "https:" + url
    elif url.lower().startswith("www."):
        url = "https://" + url
    elif not re.match(r"^https?://", url, re.I) and "." in url.split("/")[0]:
        url = "https://" + url
    if not re.match(r"^https?://", url, re.I):
        return url

    parsed = urlparse(url)
    if parsed.netloc.lower().endswith("google.com") and parsed.path.lower() == "/url":
        params = dict(parse_qsl(parsed.query, keep_blank_values=True))
        redirect = params.get("q") or params.get("url")
        if redirect:
            return clean_url(redirect)

    scheme = parsed.scheme.lower()
    host = parsed.netloc.lower()
    path = re.sub(r"/{2,}", "/", parsed.path or "/")
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    params = []
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        lower = key.lower()
        if lower in TRACKING_PARAMS or lower.startswith("utm_"):
            continue
        params.append((key, value))
    return urlunparse((scheme, host, path, "", urlencode(params), ""))


def home_url(url: str) -> str:
    url = clean_url(url)
    if not re.match(r"^https?://", url, re.I):
        return url
    parsed = urlparse(url)
    return urlunparse((parsed.scheme, parsed.netloc.lower(), "/", "", "", ""))


def domain(url: str) -> str:
    try:
        host = urlparse(clean_url(url)).netloc.lower()
        return host[4:] if host.startswith("www.") else host
    except Exception:
        return ""


def domain_root(host_or_url: str) -> str:
    host = domain(host_or_url) or host_or_url.lower()
    parts = [p for p in host.split(".") if p]
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return host


def is_social_url(url: str) -> bool:
    host = domain(url)
    return any(host == d or host.endswith("." + d) for d in SOCIAL_DOMAINS)


def is_trusted_booking(url: str) -> bool:
    host = domain(url)
    return any(host == d or host.endswith("." + d) for d in TRUSTED_BOOKING_DOMAINS)


def looks_like_document_or_image(url: str) -> bool:
    path = urlparse(clean_url(url)).path
    return bool(re.search(r"\.(?:jpg|jpeg|png|gif|webp|svg|pdf|docx?|xlsx?)(?:$|[?#])", path, re.I))


def comparable_url(url: str) -> str:
    url = clean_url(url)
    if not re.match(r"^https?://", url, re.I):
        return url.lower()
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    path = parsed.path.rstrip("/")
    return f"{host}{path}?{parsed.query}".rstrip("?")


def cache_path(cache_dir: Path, key: str) -> Path:
    digest = hashlib.sha1(key.encode("utf-8", errors="ignore")).hexdigest()
    return ensure_dir(cache_dir) / f"{digest}.json"


def shared_page_cache_dir() -> Path:
    return ensure_dir(SHARED_PAGE_CACHE)


def fetch_url(url: str, cache_dir: Path | None = None, timeout: float = 14.0) -> Page:
    url = clean_url(url)
    if not url or not re.match(r"^https?://", url, re.I):
        return Page(url=url, error="blank or invalid URL")
    if looks_like_document_or_image(url):
        return Page(url=url, error="document/image URL skipped")

    cache_dir = cache_dir or shared_page_cache_dir()
    cp = cache_path(cache_dir, url) if cache_dir else None
    if cp and cp.exists():
        try:
            data = json.loads(cp.read_text(encoding="utf-8"))
            return Page(**data)
        except Exception:
            pass

    page = Page(url=url)
    try:
        resp = SESSION.get(url, timeout=timeout, allow_redirects=True)
        content_type = resp.headers.get("content-type", "")
        status = int(resp.status_code)
        final_url = clean_url(resp.url)
        raw_html = resp.text
        unlocker_token = os.environ.get("BRIGHTDATA_TOKEN", "").strip() or os.environ.get("BRIGHT_DATA_API_KEY", "").strip()
        if unlocker_token and (status in {403, 429, 503} or "just a moment" in raw_html[:5000].lower()):
            unlocked = unlocker_fetch(url, unlocker_token)
            if unlocked:
                status, final_url, raw_html, content_type = unlocked
        page.status = status
        page.final_url = final_url
        if "pdf" in content_type.lower():
            page.error = "PDF URL skipped"
        else:
            page.html = raw_html[:1_500_000]
            page.title, page.text, page.links = parse_html(page.html, page.final_url or url)
    except Exception as exc:
        page.error = f"{type(exc).__name__}: {str(exc)[:220]}"

    if cp:
        try:
            cp.write_text(json.dumps(page.__dict__, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
    time.sleep(0.08)
    return page


def unlocker_fetch(url: str, token: str) -> tuple[int, str, str, str] | None:
    payload = {"zone": bright_data_web_unlocker_zone(), "url": url, "format": "raw"}
    try:
        resp = requests.post(
            "https://api.brightdata.com/request",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json=payload,
            timeout=90,
        )
    except Exception:
        return None
    if not 200 <= resp.status_code < 300:
        return None
    return resp.status_code, clean_url(url), resp.text, resp.headers.get("content-type", "text/html")


def parse_html(raw_html: str, base_url: str) -> tuple[str, str, list[tuple[str, str]]]:
    if not raw_html:
        return "", "", []
    if BeautifulSoup is None:
        text = re.sub(r"<(script|style)[\s\S]*?</\1>", " ", raw_html, flags=re.I)
        text = re.sub(r"<[^>]+>", " ", text)
        return "", norm(html.unescape(text))[:350_000], []
    soup = BeautifulSoup(raw_html, "html.parser")
    title = norm(soup.title.get_text(" ")) if soup.title else ""
    links: list[tuple[str, str]] = []
    for a in soup.find_all("a", href=True):
        href = norm(a.get("href"))
        if not href or href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        abs_url = clean_url(urljoin(base_url, href.split("#")[0]))
        if abs_url.startswith("http"):
            links.append((abs_url, norm(a.get_text(" "))[:180]))
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    text = norm(html.unescape(soup.get_text(" ")))
    return title, text[:350_000], links


def venue_tokens(venue: str) -> list[str]:
    tokens = re.findall(r"[a-z0-9]{3,}", norm(venue).lower())
    stop = {
        "the",
        "and",
        "for",
        "with",
        "museum",
        "park",
        "center",
        "centre",
        "city",
        "county",
        "branson",
        "missouri",
        "mississippi",
        "montana",
    }
    return [t for t in tokens if t not in stop]


def page_matches_venue(row: dict[str, str], page: Page) -> bool:
    if not page.text and not page.title:
        return False
    venue = row.get("Venue", "")
    address = row.get("Street Address", "")
    hay = f"{page.title} {page.text} {page.final_url}".lower()
    tokens = venue_tokens(venue)
    token_hits = sum(1 for token in tokens[:8] if token in hay)
    if tokens and token_hits >= max(1, min(2, len(tokens))):
        return True
    address_text = norm(address).lower()
    if address_text and address_text in hay:
        return True
    return False


def normalize_phone(value: Any) -> str:
    raw = norm(value)
    if not raw or raw.upper() in {"#ERROR!", "ERROR", "N/A", "NA", "NONE"}:
        return ""
    raw = re.sub(r"\.0$", "", raw)
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) != 10:
        return ""
    if len(set(digits)) <= 2:
        return ""
    return f"{digits[:3]}-{digits[3:6]}-{digits[6:]}"


def extract_phones(text: str) -> list[str]:
    phones: list[str] = []
    for match in re.finditer(r"(?:\+?1[\s.\-()]*)?(?:\(?\d{3}\)?[\s.\-]*)\d{3}[\s.\-]*\d{4}", text or ""):
        phone = normalize_phone(match.group(0))
        if phone and phone not in phones:
            phones.append(phone)
    return phones


def normalize_email(value: Any) -> str:
    email = norm(value).strip(".,;:")
    if not email:
        return ""
    match = re.search(r"[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}", email, re.I)
    if not match:
        return ""
    email = match.group(0).lower()
    if email.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp")):
        return ""
    return email


def extract_emails(text: str) -> list[str]:
    emails: list[str] = []
    for match in re.finditer(r"[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}", text or "", re.I):
        email = normalize_email(match.group(0))
        if email and email not in emails:
            emails.append(email)
    return emails[:5]


def extract_socials(links: Iterable[tuple[str, str]]) -> list[str]:
    socials: list[str] = []
    for url, _text in links:
        url = clean_url(url)
        low = url.lower()
        if re.search(r"(sharer|share\?|/share|intent/tweet|dialog/share|plugins/|platform-api|sharethis)", low):
            continue
        if is_social_url(url) and url not in socials:
            socials.append(url)
    return socials


def is_good_ticket_url(url: str) -> bool:
    url = clean_url(url)
    if not url or is_social_url(url) or looks_like_document_or_image(url):
        return False
    parsed = urlparse(url)
    hay = f"{parsed.path} {parsed.query}".lower()
    if BAD_TICKET_RE.search(hay):
        return False
    return is_trusted_booking(url) or bool(DIRECT_LINK_RE.search(url) or ACTIVITIES_RE.search(url))


def ticket_priority(url: str, link_text: str = "") -> int:
    url = clean_url(url)
    hay = f"{url} {link_text}".lower()
    if not is_good_ticket_url(url):
        return 0
    if is_trusted_booking(url) or re.search(r"(checkout|buy|book|booking|reserve|tickets?)", hay):
        return 100
    if re.search(r"(admission|admissions|pricing|prices|rates|passes)", hay):
        return 80
    if ACTIVITIES_RE.search(hay):
        return 60
    return 20


def relevant_site_links(home: Page, max_links: int = 18) -> list[str]:
    links: list[str] = []
    base = home.final_url or home.url
    root = home_url(base)
    root_domain = domain_root(base)
    words = re.compile(
        r"(hour|visit|plan|contact|location|admission|ticket|book|reserve|price|rate|activity|attraction|faq|about)",
        re.I,
    )
    for url, text in home.links or []:
        if domain_root(url) != root_domain or looks_like_document_or_image(url):
            continue
        if words.search(f"{url} {text}"):
            links.append(url)
    for path in [
        "hours",
        "hours-and-admission",
        "visit",
        "plan-your-visit",
        "visit-us",
        "admission",
        "admissions",
        "tickets",
        "pricing",
        "prices",
        "activities",
        "attractions",
        "book",
        "contact",
        "about",
        "faq",
    ]:
        links.append(urljoin(root, path))
        links.append(urljoin(root, path + "/"))
    out: list[str] = []
    seen: set[str] = set()
    for url in links:
        key = comparable_url(url)
        if key and key not in seen:
            seen.add(key)
            out.append(url)
        if len(out) >= max_links:
            break
    return out


def fetch_site_pages(website: str, cache_dir: Path | None = None, max_pages: int = 10) -> list[Page]:
    pages: list[Page] = []
    home = fetch_url(website, cache_dir=cache_dir)
    pages.append(home)
    if home.ok:
        for link in relevant_site_links(home, max_links=max_pages - 1):
            page = fetch_url(link, cache_dir=cache_dir)
            pages.append(page)
    return pages


def mode_max_pages(mode: str) -> int:
    return 6 if norm(mode).lower() == "fast" else 12


def apply_row_window(rows: list[dict[str, str]], start_row: int = 0, end_row: int = 0) -> list[dict[str, str]]:
    if not start_row and not end_row:
        return rows
    selected: list[dict[str, str]] = []
    for index, row in enumerate(rows, start=2):
        try:
            source_row = int(norm(row.get("Source Row")) or index)
        except ValueError:
            source_row = index
        if start_row and source_row < start_row:
            continue
        if end_row and source_row > end_row:
            continue
        selected.append(row)
    return selected


def website_status_blocks_scrape(status: str) -> bool:
    return norm(status) in {"Blank", "Wrong type", "Not accessible"}


def checkpoint_path_for(output_path: Path) -> Path:
    return output_path.with_name(output_path.stem + ".partial" + output_path.suffix)


def load_partial_by_source_row(path: Path) -> dict[str, dict[str, str]]:
    if not path.exists():
        return {}
    rows = read_standard_rows(path)
    return {norm(row.get("Source Row")): row for row in rows if norm(row.get("Source Row"))}


def process_rows_parallel(
    rows: list[dict[str, str]],
    process_fn: Callable[[dict[str, str]], dict[str, str]],
    *,
    workers: int = 8,
    progress_every: int = 25,
    checkpoint_path: Path | None = None,
    headers: list[str] | None = None,
    resume: bool = False,
) -> list[dict[str, str]]:
    if not rows:
        return []

    results: list[dict[str, str] | None] = [None] * len(rows)
    completed = load_partial_by_source_row(checkpoint_path) if resume and checkpoint_path else {}
    todo: list[tuple[int, dict[str, str]]] = []
    for index, row in enumerate(rows):
        key = norm(row.get("Source Row"))
        if key and key in completed:
            results[index] = completed[key]
        else:
            todo.append((index, row))

    done_count = len(rows) - len(todo)
    total = len(rows)
    if done_count:
        print(f"resumed {done_count}/{total} rows from checkpoint", flush=True)

    def write_checkpoint() -> None:
        if checkpoint_path and headers:
            finished = [row for row in results if row is not None]
            write_csv(checkpoint_path, finished, headers)

    if not todo:
        return [row for row in results if row is not None]

    progress_every = max(1, progress_every)
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {pool.submit(process_fn, row): (index, row) for index, row in todo}
        for future in as_completed(futures):
            index, original = futures[future]
            try:
                results[index] = future.result()
            except Exception as exc:
                failed = dict(original)
                append_note(failed, f"scraper error: {type(exc).__name__}: {str(exc)[:160]}")
                results[index] = failed
            done_count += 1
            if done_count % progress_every == 0 or done_count == total:
                print(f"processed {done_count}/{total}", flush=True)
                write_checkpoint()

    write_checkpoint()
    return [row for row in results if row is not None]


def format_zip(value: Any) -> str:
    text = norm(value)
    if not text:
        return ""
    text = re.sub(r"\.0$", "", text)
    digits = re.sub(r"\D", "", text)
    if digits and len(digits) <= 5:
        return digits.zfill(5)
    if len(digits) == 9:
        return f"{digits[:5]}-{digits[5:]}"
    return text


def clean_address(value: Any) -> str:
    address = norm(value)
    if not address:
        return ""
    if "," in address:
        parts = [p.strip() for p in address.split(",") if p.strip()]
        numbered = [p for p in parts if re.match(r"^\d+\b", p)]
        if numbered:
            address = numbered[0]
        elif len(parts) > 1 and re.search(r"\d", " ".join(parts)):
            address = " ".join(parts)
    address = re.sub(r"^(located in|use|enter through|building|lower level|downtown)\s+", "", address, flags=re.I)
    address = re.sub(r"\s+", " ", address).strip(" ,")
    return address


def has_exact_street_address(address: str) -> bool:
    address = norm(address)
    if not address:
        return False
    if re.search(r"\b(corner|intersection|trailhead|main entrance|various|multiple|downtown)\b", address, re.I):
        return False
    return bool(re.search(r"\d+\s+\S+", address))


def format_price_manual(value: Any) -> str:
    # Formatting only. No scraper should discover or replace prices.
    value = norm(value)
    if not value:
        return ""
    if value.lower() == "free":
        return "free"
    cleaned = value.replace("$", "").replace(",", "").strip()
    plus = cleaned.endswith("+")
    cleaned = cleaned.rstrip("+").strip()
    try:
        number = float(cleaned)
    except ValueError:
        return value
    if math.isclose(number, round(number), abs_tol=0.005):
        text = str(int(round(number)))
    else:
        text = f"{number:.2f}".rstrip("0").rstrip(".")
    return text + ("+" if plus else "")


TIME_RE = re.compile(
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>a\.?m\.?|p\.?m\.?|am|pm)?",
    re.I,
)
DAY_FULL = {
    "monday": "Mon",
    "mon": "Mon",
    "tuesday": "Tue",
    "tue": "Tue",
    "tues": "Tue",
    "wednesday": "Wed",
    "wed": "Wed",
    "thursday": "Thu",
    "thu": "Thu",
    "thur": "Thu",
    "thurs": "Thu",
    "friday": "Fri",
    "fri": "Fri",
    "saturday": "Sat",
    "sat": "Sat",
    "sunday": "Sun",
    "sun": "Sun",
}

SCHEMA_DAYS = {
    "https://schema.org/monday": "Mon",
    "https://schema.org/tuesday": "Tue",
    "https://schema.org/wednesday": "Wed",
    "https://schema.org/thursday": "Thu",
    "https://schema.org/friday": "Fri",
    "https://schema.org/saturday": "Sat",
    "https://schema.org/sunday": "Sun",
    "monday": "Mon",
    "tuesday": "Tue",
    "wednesday": "Wed",
    "thursday": "Thu",
    "friday": "Fri",
    "saturday": "Sat",
    "sunday": "Sun",
}

DAY_ALIASES = {
    "monday": "Mon",
    "mon": "Mon",
    "tuesday": "Tue",
    "tue": "Tue",
    "tues": "Tue",
    "wednesday": "Wed",
    "wed": "Wed",
    "thursday": "Thu",
    "thu": "Thu",
    "thur": "Thu",
    "thurs": "Thu",
    "friday": "Fri",
    "fri": "Fri",
    "saturday": "Sat",
    "sat": "Sat",
    "sunday": "Sun",
    "sun": "Sun",
}
DAY_INDEX = {day: i for i, day in enumerate(DAYS)}


def _ampm(text: str) -> str:
    return "PM" if text.lower().startswith("p") else "AM"


def format_time_token(token: str, default_ampm: str = "") -> str:
    token = norm(token).replace(".", "")
    if token.lower() == "noon":
        return "12:00 PM"
    if token.lower() == "midnight":
        return "12:00 AM"
    match = TIME_RE.search(token)
    if not match:
        return ""
    hour = int(match.group("hour"))
    minute = match.group("minute") or "00"
    ampm = _ampm(match.group("ampm")) if match.group("ampm") else default_ampm
    if not ampm:
        return ""
    if hour == 0:
        hour = 12
    if hour > 12:
        ampm = "PM" if hour >= 12 else ampm
        hour = hour - 12 if hour > 12 else hour
    return f"{hour}:{minute} {ampm}"


def normalize_time(time_value: Any) -> str:
    s = str(time_value or "").strip()
    if not s:
        return ""
    s = s.replace("\u202f", " ").replace("\xa0", " ")
    s = re.sub(r"(\d{1,2})\.(\d{2})\s*(am|pm|AM|PM)\b", r"\1:\2 \3", s)
    s = s.strip(" .")
    if re.fullmatch(r"\d{1,2}:\d{2}(:\d{2})?", s):
        parts = s.split(":")
        hh = int(parts[0])
        mm = parts[1]
        mer = "AM" if hh < 12 else "PM"
        hour = hh % 12 or 12
        return f"{hour}:{mm} {mer}" if mm != "00" else f"{hour} {mer}"
    s = re.sub(r"(?i)(\d)\s*(a\.?m\.?)\b", r"\1 AM", s)
    s = re.sub(r"(?i)(\d)\s*(p\.?m\.?)\b", r"\1 PM", s)
    s = re.sub(r"(?i)\b(a\.?m\.?)\b", "AM", s)
    s = re.sub(r"(?i)\b(p\.?m\.?)\b", "PM", s)
    s = re.sub(r"\b(AM|PM)\.", r"\1", s)
    s = re.sub(r":00\s*(AM|PM)\b", r" \1", s)
    return re.sub(r"\s+", " ", s).strip()


def infer_left_meridiem(left_raw: str, right_normalized: str, right_meridiem: str) -> str:
    left_match = re.search(r"(\d{1,2})(?::\d{2})?", left_raw)
    right_match = re.search(r"(\d{1,2})(?::\d{2})?", right_normalized)
    if not left_match or not right_match:
        return right_meridiem
    left_hour = int(left_match.group(1))
    right_hour = int(right_match.group(1))
    if right_meridiem == "PM":
        if left_hour == 12:
            return "PM"
        if left_hour > right_hour:
            return "AM"
        return "PM"
    if right_meridiem == "AM":
        if left_hour == 12:
            return "AM"
        if left_hour > right_hour:
            return "PM"
        return "AM"
    return right_meridiem


def normalize_hours_value(value: Any) -> str:
    value = str(value or "").strip().replace("\u2013", "-").replace("\u2014", "-").replace("\u202f", " ").replace("\xa0", " ")
    value = re.sub(r"\s+", " ", value)
    low = value.lower()
    if not value:
        return ""
    if "closed" == low or low == "temporarily closed" or re.fullmatch(r"closed\s*", low):
        return "Closed"
    if "24 hours" in low or low == "open 24 hours" or "open 24" in low:
        return "12 AM - 11:59 PM"
    segments = re.split(r"\s*[,;]\s*", value)
    normalized_segments = []
    for segment in segments:
        segment = re.sub(r"\s*(?:-|to|until|–|—)\s*", " - ", segment, flags=re.I)
        raw_parts = [p.strip() for p in segment.split(" - ")]
        if len(raw_parts) == 2:
            right = normalize_time(raw_parts[1])
            right_mer = re.search(r"\b(AM|PM)\b", right)
            left_raw = raw_parts[0]
            left_mer = re.search(r"(AM|PM|a\.?m\.?|p\.?m\.?)", left_raw, flags=re.I)
            if right_mer and not left_mer:
                left_raw = f"{left_raw} {infer_left_meridiem(left_raw, right, right_mer.group(1))}"
            left = normalize_time(left_raw)
            normalized_segments.append(f"{left} - {right}")
        else:
            normalized_segments.append(normalize_time(segment))
    return ", ".join(s for s in normalized_segments if s)


def complete_hours(hours_map: dict[str, str]) -> bool:
    return all(bool(hours_map.get(day)) for day in DAYS)


def empty_hours() -> dict[str, str]:
    from collections import OrderedDict
    return OrderedDict((day, "") for day in DAYS)


def minutes_after_midnight(value: str) -> int | None:
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))? (AM|PM)", str(value or "").strip())
    if not m:
        return None
    hour = int(m.group(1))
    minute = int(m.group(2) or 0)
    mer = m.group(3)
    if hour == 12:
        hour = 0
    if mer == "PM":
        hour += 12
    return hour * 60 + minute


def valid_hour_value(value: str) -> bool:
    value = str(value or "").strip()
    if value == "Closed":
        return True
    if not re.fullmatch(r"\d{1,2}(?::\d{2})? (AM|PM) - \d{1,2}(?::\d{2})? (AM|PM)", value):
        return False
    start, end = value.split(" - ", 1)
    start_min = minutes_after_midnight(start)
    end_min = minutes_after_midnight(end)
    if start_min is None or end_min is None:
        return False
    duration = end_min - start_min
    if duration <= 0:
        duration += 24 * 60
    return duration <= 16 * 60


def valid_complete_hours(hours_map: dict[str, str]) -> bool:
    return complete_hours(hours_map) and all(valid_hour_value(hours_map.get(day, "")) for day in DAYS)


def bad_official_hours_url(url: str) -> bool:
    low = (url or "").lower()
    return any(
        bad in low
        for bad in [
            "wedding",
            "private",
            "rental",
            "facility",
            "corporate",
            "birthday",
            "party",
            "group",
            "field-trip",
            "school",
        ]
    )


def expand_days(day_text: str) -> list[str]:
    tokens = re.findall(r"mon(?:day)?|tue(?:s|sday)?|wed(?:nesday)?|thu(?:r|rs|rsday|rday)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?", day_text.lower())
    days = [DAY_FULL.get(t[:3] if t.startswith("thu") else t) or DAY_FULL.get(t) for t in tokens]
    days = [d for d in days if d]
    if len(days) == 2 and re.search(r"-|to|through|thru", day_text, flags=re.I):
        start, end = DAYS.index(days[0]), DAYS.index(days[1])
        if start <= end:
            return DAYS[start : end + 1]
        return DAYS[start:] + DAYS[: end + 1]
    return list(dict.fromkeys(days))


def find_jsonld_objects(obj: Any) -> Iterable[dict[str, Any]]:
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from find_jsonld_objects(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from find_jsonld_objects(item)


def parse_opening_hours_string(value: str, hours_map: dict[str, str]) -> None:
    value = str(value or "")
    day_alias = {"Mo": "Mon", "Tu": "Tue", "We": "Wed", "Th": "Thu", "Fr": "Fri", "Sa": "Sat", "Su": "Sun"}
    for part in value.split(","):
        part = part.strip()
        m = re.match(r"(Mo|Tu|We|Th|Fr|Sa|Su)(?:-(Mo|Tu|We|Th|Fr|Sa|Su))?\s+([0-9:]+)\s*-\s*([0-9:]+)", part)
        if not m:
            continue
        start_day = day_alias[m.group(1)]
        end_day = day_alias.get(m.group(2) or m.group(1))
        start_idx, end_idx = DAYS.index(start_day), DAYS.index(end_day)
        day_list = DAYS[start_idx : end_idx + 1] if start_idx <= end_idx else DAYS[start_idx:] + DAYS[: end_idx + 1]
        set_hours_for_days(hours_map, day_list, f"{m.group(3)} - {m.group(4)}")


def set_hours_for_days(hours_map: dict[str, str], days: list[str], value: str) -> None:
    val = normalize_hours_value(value)
    if not val:
        return
    for day in days:
        hours_map[day] = val


def parse_jsonld_hours(raw_html: str) -> tuple[dict[str, str], str]:
    hours_map = empty_hours()
    evidence = []
    if not raw_html or BeautifulSoup is None:
        return hours_map, ""
    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup.find_all("script", type=lambda x: x and "ld+json" in x.lower()):
        raw = tag.string or tag.get_text()
        try:
            data = json.loads(raw)
        except Exception:
            continue
        for obj in find_jsonld_objects(data):
            specs = obj.get("openingHoursSpecification") if isinstance(obj, dict) else None
            if not specs:
                opening = obj.get("openingHours") if isinstance(obj, dict) else None
                if opening:
                    if isinstance(opening, str):
                        opening = [opening]
                    for item in opening:
                        parse_opening_hours_string(item, hours_map)
                        evidence.append(str(item))
                continue
            if isinstance(specs, dict):
                specs = [specs]
            for spec in specs:
                days = spec.get("dayOfWeek") or []
                if isinstance(days, str):
                    days = [days]
                day_names = [SCHEMA_DAYS.get(str(day).lower(), "") for day in days]
                day_names = [d for d in day_names if d]
                opens = spec.get("opens")
                closes = spec.get("closes")
                if spec.get("validFrom") or spec.get("validThrough"):
                    evidence.append(f"Season/date-limited schema hours {spec.get('validFrom','')} {spec.get('validThrough','')}".strip())
                if day_names and opens and closes:
                    val = f"{normalize_time(opens)} - {normalize_time(closes)}"
                    for day in day_names:
                        hours_map[day] = val
                    evidence.append(f"{','.join(day_names)} {val}")
    return hours_map, "; ".join(evidence[:8])


def parse_visible_hours(text: str) -> tuple[dict[str, str], str]:
    hours_map = empty_hours()
    evidence = []
    txt = html.unescape(text or "")
    txt = txt.replace("\u202f", " ").replace("\xa0", " ").replace("\u2013", "-").replace("\u2014", "-")
    chunks = re.split(r"(?<=[.!?])\s+|\n|\r|\t| {2,}", txt)
    time_pat = r"(\d{1,2}(?::\d{2})?\s*(?:AM|PM|am|pm|a\.m\.|p\.m\.?)?\s*(?:-|to|until|–|—)\s*\d{1,2}(?::\d{2})?\s*(?:AM|PM|am|pm|a\.m\.|p\.m\.?)|Closed|closed)"
    day_pat = r"(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|Mon|Tue|Tues|Wed|Thu|Thur|Thurs|Fri|Sat|Sun)"
    for chunk in chunks:
        if len(chunk) > 260:
            continue
        if not re.search(day_pat, chunk, flags=re.I):
            if re.search(r"\b(open daily|daily)\b", chunk, flags=re.I) and re.search(time_pat, chunk, flags=re.I):
                val = re.search(time_pat, chunk, flags=re.I).group(1)
                set_hours_for_days(hours_map, DAYS, val)
                evidence.append(chunk.strip())
            continue
        if not re.search(time_pat, chunk, flags=re.I):
            continue
        days = expand_days(chunk)
        if not days:
            continue
        val = re.search(time_pat, chunk, flags=re.I).group(1)
        set_hours_for_days(hours_map, days, val)
        evidence.append(chunk.strip())
    return hours_map, " | ".join(evidence[:8])


def merge_hours(primary: dict[str, str], secondary: dict[str, str]) -> dict[str, str]:
    merged = empty_hours()
    for day in DAYS:
        merged[day] = primary.get(day) or secondary.get(day) or ""
    return merged


def best_hours_from_pages(pages: list[Page]) -> tuple[dict[str, str], str, str]:
    official_hours = empty_hours()
    official_source_url = ""
    official_evidence = ""
    visible_partial = ""
    for page in pages:
        if not page.ok:
            continue
        schema_hours, schema_evidence = parse_jsonld_hours(page.html)
        visible_hours, visible_evidence = parse_visible_hours(page.text)
        if visible_evidence and not visible_partial:
            visible_partial = visible_evidence

        # Use official website hours as final source only when structured schema data gives a
        # complete week. Free-form page text is kept as evidence only.
        page_hours = schema_hours if valid_complete_hours(schema_hours) and not bad_official_hours_url(page.final_url or page.url) else empty_hours()
        evidence = schema_evidence if valid_complete_hours(schema_hours) and not bad_official_hours_url(page.final_url or page.url) else ""

        official_hours = merge_hours(official_hours, page_hours)
        if evidence and not official_source_url:
            official_source_url = page.final_url or page.url
            official_evidence = evidence
        if valid_complete_hours(official_hours):
            break

    return official_hours, official_source_url, (official_evidence or visible_partial)


def bright_google_search(query: str, api_key: str, cache_dir: Path) -> dict[str, Any]:
    ensure_dir(cache_dir)
    zone = bright_data_serp_zone()
    key = f"bright:{zone}:{query}"
    cp = cache_path(cache_dir, key)
    if cp.exists():
        try:
            return json.loads(cp.read_text(encoding="utf-8"))
        except Exception:
            pass
    payload = {
        "zone": zone,
        "url": "https://www.google.com/search?q=" + quote_plus(query),
        "format": "json",
    }
    resp = requests.post(
        "https://api.brightdata.com/request",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + api_key},
        json=payload,
        timeout=90,
    )
    resp.raise_for_status()
    data = resp.json()
    body = data.get("body", data)
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except Exception:
            body = {"body": body}
    if body == {"body": ""}:
        return body
    cp.write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
    time.sleep(0.25)
    return body


def serp_result_urls(serp: dict[str, Any]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    knowledge = serp.get("knowledge") or serp.get("knowledge_panel") or {}
    for key in ["website", "url", "link"]:
        if knowledge.get(key):
            rows.append(
                {
                    "url": clean_url(knowledge[key]),
                    "title": norm(knowledge.get("title") or "Google knowledge panel"),
                    "description": norm(knowledge.get("description")),
                    "rank": "0",
                    "source": "Google knowledge panel",
                }
            )
    for item in serp.get("organic", []) or []:
        link = item.get("link") or item.get("url") or ""
        if not link:
            continue
        rows.append(
            {
                "url": clean_url(link),
                "title": norm(item.get("title")),
                "description": norm(item.get("description") or item.get("snippet")),
                "rank": str(item.get("rank") or item.get("position") or "999"),
                "source": norm(item.get("source") or "Google organic"),
            }
        )
    return rows


def parse_google_hours(data: dict[str, Any]) -> tuple[dict[str, str], str, dict[str, Any]]:
    knowledge = data.get("knowledge") or data.get("knowledge_panel") or {}
    hours_map = empty_hours()
    comments = []
    for item in knowledge.get("open_hours", []) or []:
        day = item.get("day", "")
        short = DAY_FULL.get(day.lower())
        if not short:
            continue
        hours_map[short] = normalize_hours_value(item.get("hours", ""))
        if item.get("day_comment") or item.get("hours_comment"):
            comments.append(f"{short}: {item.get('day_comment','')} {item.get('hours_comment','')}".strip())
    return hours_map, "; ".join(comments), knowledge


def query_google_hours(venue: str, website: str, api_key: str, cache_dir: Path) -> tuple[dict[str, str], str, dict[str, Any], str]:
    queries = [
        f"{venue} hours",
        f"{venue} {domain(website)} hours".strip() if website else "",
        f"{venue} official hours",
    ]
    seen = set()
    last_comments = ""
    last_knowledge = {}
    for query in queries:
        query = " ".join(query.split())
        if not query or query in seen:
            continue
        seen.add(query)
        try:
            data = bright_google_search(query, api_key, cache_dir)
            hours_map, comments, knowledge = parse_google_hours(data if isinstance(data, dict) else {})
            if knowledge:
                last_knowledge = knowledge
            if comments:
                last_comments = comments
            if complete_hours(hours_map):
                return hours_map, comments, knowledge, query
        except Exception:
            pass
    return empty_hours(), last_comments, last_knowledge, "; ".join(seen)


def google_hours_from_bright(row: dict[str, str], api_key: str, cache_dir: Path) -> tuple[dict[str, str], str, dict[str, Any], str]:
    venue = row.get("Venue", "")
    website = row.get("Website", "")
    hours_map, comments, knowledge, queries_tried = query_google_hours(venue, website, api_key, cache_dir)
    return hours_map, comments, knowledge, queries_tried


def source_confidence_note(row: dict[str, str]) -> str:
    issues = []
    if not has_exact_street_address(row.get("Street Address", "")):
        issues.append("address needs manual verification")
    if row.get("Website Status") and row.get("Website Status") not in {"OK", "Corrected"}:
        issues.append("website not verified")
    if row.get("Ticket Link Status") and row.get("Ticket Link Status") not in {"OK", "Homepage fallback"}:
        issues.append("ticket link not verified")
    if row.get("Hours Source") == "Needs Google Maps manual check":
        issues.append("hours need Google Maps check")
    return "; ".join(issues)
