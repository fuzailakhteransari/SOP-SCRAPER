from __future__ import annotations

import argparse
import re
from collections import Counter
from pathlib import Path

import common


def split_urls(value: str) -> list[str]:
    value = common.norm(value)
    if not value:
        return []
    found = re.findall(r"https?://[^\s,;]+|www\.[^\s,;]+", value)
    if not found and value:
        found = [value]
    out = []
    for url in found:
        clean = common.clean_url(url)
        if clean and clean not in out:
            out.append(clean)
    return out


def format_row(row: dict[str, str], stats: Counter) -> dict[str, str]:
    out = {h: common.norm(row.get(h, "")) for h in common.STANDARD_HEADERS}
    out["Source Row"] = row.get("Source Row", "")

    # Title and Price are manual fields for this SOP. Trim only; do not scrape,
    # infer, replace, or standardize their values.
    out["Title"] = common.norm(out["Title"])
    out["Price"] = common.norm(out["Price"])

    out["Street Address"] = common.clean_address(out["Street Address"])
    if out["Street Address"] != common.norm(row.get("Street Address", "")):
        stats["addresses_cleaned"] += 1

    out["Zip"] = common.format_zip(out["Zip"])
    out["Email"] = common.normalize_email(out["Email"])

    phone = common.normalize_phone(out["Phone number"])
    if out["Phone number"] and not phone:
        stats["invalid_phones_cleared"] += 1
        common.append_note(out, "phone needs manual verification")
    elif phone != out["Phone number"] and phone:
        stats["phones_standardized"] += 1
    out["Phone number"] = phone

    for col in ["Website", "Ticket link / Website"]:
        before = out[col]
        out[col] = common.clean_url(before)
        if before and out[col] != before:
            stats["urls_cleaned"] += 1

    socials = []
    for col in ["Socials", "Socials 2"]:
        for url in split_urls(out[col]):
            if common.is_social_url(url) and url not in socials:
                socials.append(url)
            elif url:
                common.append_note(out, f"{col} was not a social URL and was removed")
                stats["bad_socials_removed"] += 1
    out["Socials"] = socials[0] if len(socials) >= 1 else ""
    out["Socials 2"] = socials[1] if len(socials) >= 2 else ""
    if len(socials) > 2:
        stats["extra_social_links_omitted"] += len(socials) - 2

    for col in ["Image link 1", "Image link 2", "Image link 3"]:
        if out[col]:
            stats["image_cells_cleared"] += 1
        out[col] = ""

    for day in common.DAYS:
        before = out[day]
        after = common.normalize_hours_value(before)
        if after:
            out[day] = after
            if after != before:
                stats["hours_standardized"] += 1
        elif before:
            common.append_note(out, f"{day} hours need manual format review")
            stats["hours_nonstandard_remaining"] += 1

    if not common.has_exact_street_address(out["Street Address"]):
        stats["missing_exact_address"] += 1
        common.append_note(out, "address needs manual verification")

    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Step 1: clean only existing client data; do not add new facts.")
    parser.add_argument("--input", required=True, help="Venue CSV or Excel file.")
    parser.add_argument("--output-dir", default="", help="Output folder. Defaults to Outputs/<input name> under the project root.")
    parser.add_argument("--output", default="", help="Optional exact CSV output path.")
    args = parser.parse_args()

    input_path = Path(args.input)
    output_dir = Path(args.output_dir) if args.output_dir else common.default_output_dir(input_path)
    common.ensure_dir(output_dir)

    rows = common.read_standard_rows(input_path)
    stats: Counter = Counter()
    formatted = [format_row(row, stats) for row in rows]

    out_csv = Path(args.output) if args.output else output_dir / "01_formatted_existing_data.csv"
    common.write_csv(out_csv, formatted, common.STANDARD_HEADERS + ["Source Row"])

    report = output_dir / "01_format_report.txt"
    lines = [
        "Step 1 format existing client data report",
        "",
        f"Input: {input_path}",
        f"Output: {out_csv}",
        f"Rows processed: {len(formatted)}",
        "",
        "Manual-field rule:",
        "- Title and Price were trimmed only. No scraper filled or corrected them.",
        "",
        "Counts:",
    ]
    for key, count in stats.most_common():
        lines.append(f"- {key}: {count}")
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(out_csv)


if __name__ == "__main__":
    main()
