from __future__ import annotations

import argparse
from pathlib import Path

import common

try:
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Font, PatternFill, Side, Border
    from openpyxl.worksheet.table import Table, TableStyleInfo
except Exception:  # pragma: no cover
    Workbook = None


BLUE_FILL = "BDD7EE"
ORANGE_FILL = "F4B183"
HEADER_FILL = "1F4E79"


def final_clean(row: dict[str, str]) -> tuple[dict[str, str], list[str], bool]:
    out = {h: common.norm(row.get(h, "")) for h in common.FINAL_HEADERS}
    issues: list[str] = []

    out["Ticket link / Website"] = common.clean_url(out["Ticket link / Website"])
    out["Website"] = common.clean_url(out["Website"])
    out["Socials"] = common.clean_url(out["Socials"]) if common.is_social_url(out["Socials"]) else ""
    out["Socials 2"] = common.clean_url(out["Socials 2"]) if common.is_social_url(out["Socials 2"]) else ""
    out["Email"] = common.normalize_email(out["Email"])
    out["Phone number"] = common.normalize_phone(out["Phone number"])
    out["Street Address"] = common.clean_address(out["Street Address"])
    out["Zip"] = common.format_zip(out["Zip"])
    out["Image link 1"] = ""
    out["Image link 2"] = ""
    out["Image link 3"] = ""

    for day in common.DAYS:
        value = common.normalize_hours_value(out.get(day, ""))
        if value:
            out[day] = value
        else:
            out[day] = ""
            issues.append(f"{day} hours blank/unverified")

    address_issue = not common.has_exact_street_address(out["Street Address"])
    if address_issue:
        issues.append("address is not an exact street address")

    if row.get("Website Status") and row.get("Website Status") not in {"OK", "Corrected"}:
        issues.append(f"website status: {row.get('Website Status')}")
    if not out["Website"]:
        issues.append("website blank")
    if row.get("Ticket Link Status") and row.get("Ticket Link Status") not in {"OK", "Homepage fallback"}:
        issues.append(f"ticket link status: {row.get('Ticket Link Status')}")
    if not out["Ticket link / Website"]:
        issues.append("ticket link blank/unverified")
    if row.get("Hours Source") == "Needs Google Maps manual check":
        issues.append("hours need Google Maps check")
    if not out["Phone number"]:
        issues.append("phone blank/unverified")
    if row.get("Social Verification Status") and row.get("Social Verification Status") not in {"OK"}:
        issues.append(f"social status: {row.get('Social Verification Status')}")
    if not out["Socials"] and not out["Socials 2"]:
        issues.append("social URL blank/unverified")

    # Price and Title are intentionally manual fields and are not treated as
    # automation failures in the client-ready highlight logic.
    return out, issues, address_issue


def write_xlsx(path: Path, rows: list[dict[str, str]], flags: list[tuple[int, list[str], bool]]) -> None:
    if Workbook is None:
        raise RuntimeError("openpyxl is required to write Excel files. Run: pip install -r requirements.txt")
    common.ensure_dir(path.parent)
    wb = Workbook()
    ws = wb.active
    ws.title = "Client Ready"
    ws.append(common.FINAL_HEADERS)

    header_fill = PatternFill("solid", fgColor=HEADER_FILL)
    header_font = Font(color="FFFFFF", bold=True)
    thin = Side(style="thin", color="D9E2F3")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    blue = PatternFill("solid", fgColor=BLUE_FILL)
    orange = PatternFill("solid", fgColor=ORANGE_FILL)

    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border

    for idx, row in enumerate(rows, start=2):
        ws.append([row.get(h, "") for h in common.FINAL_HEADERS])
        flag = flags[idx - 2]
        issue_text = "; ".join(flag[1])
        only_address_issue = flag[2] and flag[1] == ["address is not an exact street address"]
        fill = blue if only_address_issue else (orange if flag[1] else None)
        for cell in ws[idx]:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            cell.border = border
            if fill:
                cell.fill = fill
        if issue_text:
            ws.cell(idx, 1).comment = Comment(issue_text[:32000], "Codex")

    ws.freeze_panes = "A2"
    end_cell = ws.cell(row=max(1, ws.max_row), column=ws.max_column).coordinate
    table = Table(displayName="ClientReady", ref=f"A1:{end_cell}")
    style = TableStyleInfo(name="TableStyleMedium2", showFirstColumn=False, showLastColumn=False, showRowStripes=True, showColumnStripes=False)
    table.tableStyleInfo = style
    ws.add_table(table)

    for col_idx, header in enumerate(common.FINAL_HEADERS, start=1):
        max_len = len(header)
        for row_idx in range(2, min(ws.max_row, 80) + 1):
            max_len = max(max_len, len(str(ws.cell(row_idx, col_idx).value or "")))
        ws.column_dimensions[ws.cell(1, col_idx).column_letter].width = min(max(max_len + 2, 12), 42)
    wb.save(path)


def main() -> None:
    parser = argparse.ArgumentParser(description="Step 8: create final Client Ready CSV and XLSX.")
    parser.add_argument("--input", required=True, help="CSV from step 7.")
    parser.add_argument("--output-dir", default="", help="Project output folder.")
    parser.add_argument("--csv-output", default="", help="Optional final CSV path.")
    parser.add_argument("--xlsx-output", default="", help="Optional final XLSX path.")
    args = parser.parse_args()

    input_path = Path(args.input)
    output_dir = Path(args.output_dir) if args.output_dir else input_path.parent
    rows = common.read_standard_rows(input_path)

    final_rows: list[dict[str, str]] = []
    flags: list[tuple[int, list[str], bool]] = []
    review_rows: list[dict[str, str]] = []
    for i, row in enumerate(rows, start=2):
        final_row, issues, address_issue = final_clean(row)
        final_rows.append(final_row)
        flags.append((i, issues, address_issue))
        if issues:
            review_rows.append(
                {
                    "Source Row": row.get("Source Row", str(i)),
                    "Venue": final_row.get("Venue", ""),
                    "Issues": "; ".join(issues),
                }
            )

    csv_out = Path(args.csv_output) if args.csv_output else output_dir / "Client Ready.csv"
    xlsx_out = Path(args.xlsx_output) if args.xlsx_output else output_dir / "Client Ready.xlsx"
    common.write_csv(csv_out, final_rows, common.FINAL_HEADERS)
    write_xlsx(xlsx_out, final_rows, flags)
    common.write_csv(output_dir / "Client Ready Review Flags.csv", review_rows, ["Source Row", "Venue", "Issues"])

    report = output_dir / "08_client_ready_report.txt"
    report.write_text(
        "\n".join(
            [
                "Step 8 client-ready file report",
                "",
                f"Input: {input_path}",
                f"CSV output: {csv_out}",
                f"XLSX output: {xlsx_out}",
                f"Rows output: {len(final_rows)}",
                f"Rows with review flags: {len(review_rows)}",
                "",
                "Highlight rules:",
                "- Orange rows: data could not be fully verified or required fields remain blank/unverified.",
                "- Blue rows: no exact street address. If a row also has verification issues, orange takes priority.",
                "- Title and Price are manual fields and are not flagged by automation.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    print(xlsx_out)


if __name__ == "__main__":
    main()
