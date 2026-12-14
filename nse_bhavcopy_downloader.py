#!/usr/bin/env python3
"""
NSE Full Bhavcopy & Security Deliverable Data - Bulk Historical Downloader

Downloads sec_bhavdata_full_DDMMYYYY.csv for weekdays between the
configured start and end dates. Weekends are skipped automatically.

Install dependency:
    python -m pip install requests

Run:
    python nse_bhavcopy_downloader.py

Optional date overrides:
    python nse_bhavcopy_downloader.py --start 2026-08-31 --end 2026-09-01

Files are saved in ./bhavcopy_data (next to this script).
Unsuccessful dates are recorded in failed_dates.txt.
"""

from __future__ import annotations

import argparse
import csv
import logging
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


# ---------------------------------------------------------------------
# DEFAULT CONFIGURATION - change these dates if required
# ---------------------------------------------------------------------
START_DATE = "2026-11-01"  # yyyy-mm-dd
END_DATE = "2026-11-10"    # yyyy-mm-dd

BASE_URL = "https://www.nseindia.com"
REPORT_URL = BASE_URL + "/all-reports"
DOWNLOAD_URL = "https://nsearchives.nseindia.com/products/content/{}"

OUTPUT_DIR = Path(__file__).resolve().parent / "bhavcopy_data"
FAILED_LOG = Path(__file__).resolve().parent / "failed_dates.txt"
LOG_FILE = Path(__file__).resolve().parent / "nse_downloader.log"

REQUEST_TIMEOUT = (15, 60)  # connect timeout, read timeout
DELAY_BETWEEN_DOWNLOADS = 1.5
MINIMUM_FILE_SIZE = 1000

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)


def configure_logging() -> None:
    """Write progress to the console and a persistent log file."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(LOG_FILE, mode="a", encoding="utf-8"),
        ],
        force=True,
    )


def parse_date(value: str) -> date:
    """Parse a date in yyyy-mm-dd format."""
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"Invalid date '{value}'. Expected yyyy-mm-dd."
        ) from exc


def create_session() -> requests.Session:
    """
    Create a browser-like session and configure retries for transient
    HTTP errors. The initial homepage request establishes NSE cookies.
    """
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": (
                "text/html,application/xhtml+xml,application/xml;"
                "q=0.9,image/avif,image/webp,*/*;q=0.8"
            ),
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": REPORT_URL,
            "Connection": "keep-alive",
        }
    )

    retry_policy = Retry(
        total=3,
        connect=3,
        read=2,
        status=3,
        backoff_factor=1,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset(["GET"]),
        respect_retry_after_header=True,
    )
    adapter = HTTPAdapter(max_retries=retry_policy)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def establish_nse_session(session: requests.Session) -> bool:
    """Visit NSE's reports page to obtain session cookies."""
    logging.info("Establishing session with NSE...")
    try:
        response = session.get(REPORT_URL, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        logging.info(
            "NSE session established (HTTP %s).", response.status_code
        )
        return True
    except requests.RequestException as exc:
        logging.error("Could not establish NSE session: %s", exc)
        return False


def weekdays_between(start: date, end: date):
    """Yield calendar dates, excluding Saturday and Sunday."""
    current = start
    while current <= end:
        if current.weekday() < 5:
            yield current
        current += timedelta(days=1)


def validate_csv_file(file_path: Path) -> tuple[bool, str]:
    """
    Check file size, reject HTML/error pages, and verify that the first
    CSV row resembles an NSE bhavcopy header.
    """
    try:
        if not file_path.exists():
            return False, "download did not create a file"

        if file_path.stat().st_size < MINIMUM_FILE_SIZE:
            return False, f"file is too small ({file_path.stat().st_size} bytes)"

        with file_path.open("r", encoding="utf-8-sig", newline="") as csv_file:
            first_line = csv_file.readline().lstrip()

            if not first_line:
                return False, "empty response"

            if first_line.lower().startswith(("<!doctype html", "<html")):
                return False, "NSE returned an HTML page instead of CSV data"

            csv_file.seek(0)
            header = next(csv.reader(csv_file), [])

        normalized_header = {column.strip().upper() for column in header}
        if "SYMBOL" not in normalized_header:
            return False, "CSV header does not contain the expected SYMBOL column"

        return True, "valid CSV"
    except (OSError, UnicodeError, csv.Error, StopIteration) as exc:
        return False, f"could not validate CSV: {exc}"


def download_report(
    session: requests.Session,
    report_date: date,
    output_dir: Path,
) -> tuple[bool, str]:
    """Download and validate one NSE report."""
    date_text = report_date.strftime("%d%m%Y")
    filename = f"sec_bhavdata_full_{date_text}.csv"
    output_file = output_dir / filename
    temporary_file = output_dir / (filename + ".part")
    url = DOWNLOAD_URL.format(filename)

    if output_file.exists():
        valid, reason = validate_csv_file(output_file)
        if valid:
            logging.info("[SKIP] %s already exists and is valid.", filename)
            return True, "already downloaded"
        logging.warning(
            "Existing file %s is invalid (%s); downloading again.",
            filename,
            reason,
        )
        output_file.unlink(missing_ok=True)

    logging.info("[GET] %s", filename)

    try:
        response = session.get(
            url,
            headers={"Referer": REPORT_URL},
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()

        temporary_file.write_bytes(response.content)
        valid, reason = validate_csv_file(temporary_file)

        if not valid:
            temporary_file.unlink(missing_ok=True)
            message = f"{reason} (HTTP {response.status_code})"
            logging.warning("[FAIL] %s: %s", filename, message)
            return False, message

        temporary_file.replace(output_file)
        logging.info(
            "[OK] %s saved (%s bytes).",
            filename,
            output_file.stat().st_size,
        )
        return True, "downloaded"

    except requests.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else "unknown"
        message = f"HTTP error {status}: {exc}"
        logging.warning("[FAIL] %s: %s", filename, message)
        return False, message
    except requests.RequestException as exc:
        message = f"network error: {exc}"
        logging.warning("[FAIL] %s: %s", filename, message)
        return False, message
    except OSError as exc:
        message = f"file error: {exc}"
        logging.error("[FAIL] %s: %s", filename, message)
        return False, message
    finally:
        temporary_file.unlink(missing_ok=True)


def write_failed_dates(failures: list[tuple[str, str]]) -> None:
    """Write failed dates and reasons to failed_dates.txt."""
    if not failures:
        FAILED_LOG.unlink(missing_ok=True)
        logging.info("No failed dates.")
        return

    with FAILED_LOG.open("w", encoding="utf-8") as log:
        log.write("Date (DDMMYYYY) | Reason\n")
        log.write("-" * 90 + "\n")
        for date_text, reason in failures:
            log.write(f"{date_text} | {reason}\n")

    logging.warning(
        "%d date(s) failed. See: %s", len(failures), FAILED_LOG
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Download NSE full bhavcopy CSV files for a date range."
    )
    parser.add_argument(
        "--start",
        default=START_DATE,
        help=f"Start date yyyy-mm-dd (default: {START_DATE})",
    )
    parser.add_argument(
        "--end",
        default=END_DATE,
        help=f"End date yyyy-mm-dd (default: {END_DATE})",
    )
    args = parser.parse_args()

    try:
        start_date = parse_date(args.start)
        end_date = parse_date(args.end)
    except argparse.ArgumentTypeError as exc:
        parser.error(str(exc))

    if start_date > end_date:
        parser.error("Start date must be on or before end date.")

    configure_logging()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    logging.info("=" * 68)
    logging.info("NSE Bhavcopy Bulk Downloader")
    logging.info("Range: %s to %s", start_date, end_date)
    logging.info("Output folder: %s", OUTPUT_DIR)
    logging.info("=" * 68)

    session = create_session()
    try:
        if not establish_nse_session(session):
            logging.error(
                "Stopping because the NSE session could not be established."
            )
            return 1

        failures: list[tuple[str, str]] = []
        dates = list(weekdays_between(start_date, end_date))

        if not dates:
            logging.info("No weekdays found in the selected date range.")

        for index, report_date in enumerate(dates):
            success, reason = download_report(session, report_date, OUTPUT_DIR)
            if not success:
                failures.append(
                    (report_date.strftime("%d%m%Y"), reason)
                )

            if index < len(dates) - 1:
                time.sleep(DELAY_BETWEEN_DOWNLOADS)

        write_failed_dates(failures)

        logging.info("=" * 68)
        logging.info("Download process completed.")
        logging.info("Reports folder: %s", OUTPUT_DIR)
        logging.info("Weekdays checked: %d", len(dates))
        logging.info("Failed downloads: %d", len(failures))
        logging.info("=" * 68)

        return 0 if not failures else 2
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())
