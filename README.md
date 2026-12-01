# SOP Scraper

SOP Scraper is a Python pipeline for cleaning and verifying venue spreadsheets. It standardizes CSV and Excel inputs, checks venue websites and existing links, and exports a review-ready workbook with a separate list of flagged rows.

## Quick start

Use Python 3.10 or newer. From the repository root, run the following commands with your input file:

```sh
python -m pip install -r requirements.txt
python run_all.py --input "data/venues.csv" --mode fast --resume
```

For a local formatting preview, run the pipeline with `--skip-network`:

```sh
python run_all.py --input "data/venues.csv" --skip-network
```

The pipeline accepts CSV, `.xlsx`, and `.xlsm` files. `Venue Name` is an alias for `Venue`. Include a venue name and as much location data as available to help match websites. See the [operating guide](SOP.md) for input columns, optional services, and review rules.

## How it works

| Stage | Work performed |
| --- | --- |
| Format | Standardize headers, addresses, ZIP codes, phones, and URLs. |
| Verify websites | Check supplied websites and look for official sites for unresolved rows. |
| Enrich venue details | Collect public business contact details, social profiles, and opening hours. |
| Verify links | Check supplied ticket links and social profiles and flag ambiguous matches. |
| Export | Write the cleaned data and review flags. Titles and prices are reviewed manually. |

Use `--mode full` for more pages per venue, `--workers` to tune parallel checks, and `--output-dir` to choose a destination. Run `python run_all.py --help` for all options.

## Outputs

Results are saved under `Outputs/<input-name>/` by default. That folder also holds intermediate CSVs and stage reports.

| File | Purpose |
| --- | --- |
| `Client Ready.xlsx` | Formatted workbook with row highlights and review comments. |
| `Client Ready.csv` | The final data in plain CSV format. |
| `Client Ready Review Flags.csv` | Source row numbers and the issues to resolve before delivery. |

Keep input spreadsheets, generated outputs, caches, and credentials local. The repository ignores common data and report files.

## Standalone tools

Use [ticket_booking_link_scraper.py](ticket_booking_link_scraper.py) to generate booking-link suggestions and [price_link_verifier.py](price_link_verifier.py) to audit prices and ticket links with page evidence. Both tools can be run independently. Example commands are in the [operating guide](SOP.md#standalone-reports).
