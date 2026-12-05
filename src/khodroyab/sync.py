"""Fetch Bama search pages and write the resulting batch to PostgreSQL."""

import argparse
import logging
from datetime import datetime, timezone

import requests

from .bama_api import fetch_search_page
from .config import database_url
from .store import PostgresError, ad_parameters, save_ads


LOGGER = logging.getLogger(__name__)
DEFAULT_PAGES = 15


def sync_listings(dsn, pages):
    if pages < 1:
        raise ValueError("The page count must be at least 1.")

    observed_at = datetime.now(timezone.utc)
    cars = {}
    with requests.Session() as session:
        for page in range(1, pages + 1):
            page_cars = fetch_search_page(session, page)
            if not page_cars:
                break
            for car in page_cars:
                row, _ = ad_parameters(car, observed_at)
                cars.setdefault(row["ad_id"], car)

    changed = save_ads(dsn, cars.values(), observed_at, merge_details=True)
    LOGGER.info("Bama sync: %d unique ads, %d rows inserted or updated.", len(cars), changed)
    return tuple(cars)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pages", type=int, default=DEFAULT_PAGES, help="Search pages to fetch (default: %(default)s).")
    args = parser.parse_args(argv)
    if args.pages < 1:
        parser.error("--pages must be at least 1")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        sync_listings(database_url(), args.pages)
    except (OSError, ValueError, PostgresError) as error:
        LOGGER.error("Sync failed: %s", error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
