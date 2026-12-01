# Venue data operating guide

## Prepare the input

Use a CSV file or the active worksheet of an `.xlsx` or `.xlsm` workbook. Put column headers on the first row. For website matching, supply `Venue`, `Street Address`, `City`, and `State` when available. Include any existing `Website`, `Ticket link / Website`, and `Socials` values for verification.

Common aliases include `Venue Name` for `Venue`, `Address` for `Street Address`, `Postal Code` for `Zip`, and `Phone` for `Phone number`. Hours use the `Mon` through `Sun` columns. Full weekday names are also accepted.

## Run the pipeline

```sh
python run_all.py --input "data/venues.csv" --mode fast --workers 8 --resume
```

| Option | When to use it |
| --- | --- |
| `--mode full` | Check more pages per venue in stages that support crawl depth controls. |
| `--workers 4` | Reduce concurrency for network stages. |
| `--progress-every 25` | Print progress and save a checkpoint every 25 completed rows. |
| `--resume` | Continue from checkpoints using the same input, row selection, and output folder. |
| `--start-row 50 --end-row 100` | Process an inclusive range of source rows in network stages. The first data row is row 2 unless an existing `Source Row` value is supplied. |
| `--limit 10` | Test the network stages on ten rows. |
| `--skip-network` | Run input formatting and the final export locally. |
| `--keep-invalid-ticket-links` | Retain the original value in the ticket-link field if verification fails. |

Use `--output-dir` to keep test runs or different row selections in their own folders. When running a stage by itself, pass the previous stage's CSV to its `--input` option and see `--help` for its other options.

| Stage | Script | Primary output |
| --- | --- | --- |
| 1. Format existing data | [`01_format_existing_client_data.py`](01_format_existing_client_data.py) | `01_formatted_existing_data.csv` |
| 2. Check supplied websites | [`02_verify_websites.py`](02_verify_websites.py) | `02_websites_verified.csv` |
| 3. Find missing or unreliable websites | [`03_find_missing_websites.py`](03_find_missing_websites.py) | `03_websites_filled.csv` |
| 4. Collect official contacts and social profiles | [`04_scrape_official_details.py`](04_scrape_official_details.py) | `04_details_scraped.csv` |
| 5. Collect opening hours | [`05_scrape_hours.py`](05_scrape_hours.py) | `05_hours_scraped.csv` |
| 6. Verify existing ticket links | [`06_verify_ticket_links.py`](06_verify_ticket_links.py) | `06_ticket_links_verified.csv` |
| 7. Verify social profiles | [`07_verify_social_links.py`](07_verify_social_links.py) | `07_social_links_verified.csv` |
| 8. Export the review files | [`08_create_client_ready.py`](08_create_client_ready.py) | `Client Ready.xlsx` and two CSV files |

Website discovery requires enough evidence to match the venue and location. Ticket-link verification keeps an `Original Ticket Link` value in its stage output and clears invalid links by default. Social verification checks profile URLs against venue evidence or links from the official site. The standalone social stage accepts `--check-all-socials` to check both social columns after finding a valid profile.

## Configure optional data sources

The hours stage prefers complete official website hours and uses Google Maps as its secondary source. A local Google Maps hours export can be provided with `--google-hours-csv`. Include `Venue`, `Street Address`, and weekday columns so rows can be matched.

```sh
python run_all.py --input "data/venues.csv" --google-hours-csv "data/google-hours.csv"
```

Set `BRIGHT_DATA_API_KEY` in the shell environment to enable Bright Data search for official sites and Google hours. For the Web Unlocker fallback alone, use `BRIGHTDATA_TOKEN`. Optional zone overrides are `BRIGHT_DATA_SERP_ZONE` and `BRIGHT_DATA_WEB_UNLOCKER_ZONE`. Keep credentials in the shell or your secret store.

## Standalone reports

Generate booking-link suggestions from the verified website CSV:

```sh
python ticket_booking_link_scraper.py --input "Outputs/venues/03_websites_filled.csv" --mode fast --resume
```

Review `Ticket Booking Link Suggestions.csv` and its text report. The tool prioritizes direct booking or ticket pages, followed by admissions, pricing, or activity pages. `--include-homepage-fallback` enables homepage suggestions. Use `--apply-output` with a new CSV path to export a copy with suggestions applied.

Run an independent price and ticket-link audit:

```sh
python price_link_verifier.py --input "data/venues.csv" --max-rows 25
```

The audit writes evidence, a manual review queue, and a summary under `venue_verification_output/`. The default fetch mode uses Requests. The optional `browser` and `auto-browser` modes require Playwright and Chromium (`python -m pip install playwright` and `python -m playwright install chromium`). Set `BRIGHTDATA_TOKEN` before using the audit's `--use-serp` or `--use-unlocker` options.

## Review before delivery

1. Confirm or fill in `Title` and `Price` manually.
2. Resolve issues in `Client Ready Review Flags.csv`. A blue workbook row has an address issue only. Orange indicates other missing or unverified data, including rows that also have an address issue.
3. Confirm the official website, ticket link, public business phone, matching social profile, and hours. Use the official website or Google Maps to confirm hours.
4. Keep image-link columns blank and share the reviewed `Client Ready.xlsx`.
