import re
from decimal import Decimal
from urllib.parse import urlsplit


AD_PATH = re.compile(r"/car/detail-([a-z0-9]+)(?:-[^/]+)?/?", re.IGNORECASE | re.ASCII)
PERSIAN_LETTERS = str.maketrans("كيى", "کیی")

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS bama_ads (
    ad_id text PRIMARY KEY,
    url text NOT NULL,
    brand text,
    model text,
    model_year smallint,
    mileage text,
    price numeric,
    is_negotiable boolean NOT NULL DEFAULT false,
    is_sold boolean NOT NULL DEFAULT false,
    color text,
    city text,
    location text,
    description text,
    details jsonb NOT NULL DEFAULT '{}'::jsonb,
    first_seen_at timestamptz NOT NULL,
    last_seen_at timestamptz NOT NULL,
    CHECK (price IS NULL OR (price >= 0 AND NOT is_negotiable))
)
"""

CREATE_SEARCH_INDEX = """
CREATE INDEX IF NOT EXISTS bama_ads_active_search_idx
ON bama_ads (city, brand, model, model_year) WHERE NOT is_sold
"""

_UPSERT_ACTIVE = """
INSERT INTO bama_ads (
    ad_id, url, brand, model, model_year, mileage, price, is_negotiable,
    color, city, location, description, details, first_seen_at, last_seen_at
) VALUES (
    %(ad_id)s, %(url)s, %(brand)s, %(model)s, %(model_year)s, %(mileage)s,
    %(price)s, %(is_negotiable)s, %(color)s, %(city)s, %(location)s,
    %(description)s, %(details)s, %(observed_at)s, %(observed_at)s
)
ON CONFLICT (ad_id) DO UPDATE SET
    url = EXCLUDED.url,
    brand = EXCLUDED.brand,
    model = EXCLUDED.model,
    model_year = EXCLUDED.model_year,
    mileage = EXCLUDED.mileage,
    price = EXCLUDED.price,
    is_negotiable = EXCLUDED.is_negotiable,
    is_sold = false,
    color = EXCLUDED.color,
    city = EXCLUDED.city,
    location = EXCLUDED.location,
    description = {description},
    details = {details},
    last_seen_at = EXCLUDED.last_seen_at
WHERE EXCLUDED.last_seen_at > bama_ads.last_seen_at
"""

UPSERT_ACTIVE = _UPSERT_ACTIVE.format(
    description="EXCLUDED.description",
    details="EXCLUDED.details",
)
UPSERT_ACTIVE_SEARCH = _UPSERT_ACTIVE.format(
    description="COALESCE(EXCLUDED.description, bama_ads.description)",
    details="bama_ads.details || EXCLUDED.details",
)

UPSERT_SOLD = """
INSERT INTO bama_ads (ad_id, url, is_sold, first_seen_at, last_seen_at)
VALUES (%(ad_id)s, %(url)s, true, %(observed_at)s, %(observed_at)s)
ON CONFLICT (ad_id) DO UPDATE SET
    url = EXCLUDED.url,
    is_sold = true,
    last_seen_at = EXCLUDED.last_seen_at
WHERE EXCLUDED.last_seen_at > bama_ads.last_seen_at
"""


class PostgresError(Exception):
    pass


def normalized_label(value):
    if not isinstance(value, str):
        return None
    return " ".join(value.translate(PERSIAN_LETTERS).split()) or None


def ad_parameters(car, observed_at):
    if not isinstance(car, dict) or not isinstance(car.get("لینک"), str):
        raise ValueError("Each ad must have a Bama URL.")
    url = urlsplit(car["لینک"])
    match = AD_PATH.fullmatch(url.path)
    if url.scheme != "https" or url.netloc.lower() != "bama.ir" or not match:
        raise ValueError("An ad URL does not match the Bama listing format.")

    row = {
        "ad_id": match[1].lower(),
        "url": url._replace(query="", fragment="").geturl(),
        "observed_at": observed_at,
    }
    if car.get("وضعیت") == "فروخته شده":
        return row, True

    price = car.get("قیمت")
    amount = Decimal(str(price)) if type(price) in (int, float) else None
    if amount is not None and (not amount.is_finite() or amount < 0):
        raise ValueError("An ad has an invalid numeric price.")
    year = str(car.get("سال"))
    location = car.get("موقعیت مکانی") or None
    details = car.get("مشخصات") or {}
    if not isinstance(details, dict):
        raise ValueError("Ad details must be a JSON object.")

    row.update(
        brand=normalized_label(car.get("نام")),
        model=normalized_label(car.get("مدل")),
        model_year=int(year) if len(year) == 4 and year.isdecimal() else None,
        mileage=car.get("کارکرد"),
        price=amount,
        is_negotiable=price == "قیمت توافقی",
        color=normalized_label(details.get("رنگ بدنه") or details.get("رنگ")),
        city=normalized_label(location.partition("،")[0]) if isinstance(location, str) else None,
        location=location,
        description=car.get("توضیحات"),
        details=details,
    )
    return row, False


def save_ads(connection_string, cars, observed_at, *, merge_details=False):
    try:
        import psycopg
        from psycopg.types.json import Jsonb
    except ImportError as error:
        raise PostgresError("Install the project's requirements.txt first.") from error

    ads_by_id = {}
    for car in cars:
        row, sold = ad_parameters(car, observed_at)
        if not sold:
            row["details"] = Jsonb(row["details"])
        ads_by_id[row["ad_id"]] = (row, sold)

    active_ads = [row for row, sold in ads_by_id.values() if not sold]
    sold_ads = [row for row, sold in ads_by_id.values() if sold]

    active_upsert = UPSERT_ACTIVE_SEARCH if merge_details else UPSERT_ACTIVE
    try:
        with psycopg.connect(connection_string, connect_timeout=5) as connection:
            with connection.cursor() as cursor:
                # Coordinate first-time schema creation and concurrent scraper writes.
                cursor.execute("SELECT pg_advisory_xact_lock(hashtext('bama_ads'))")
                cursor.execute(CREATE_TABLE)
                cursor.execute(CREATE_SEARCH_INDEX)
                changed = 0
                for statement, rows in ((active_upsert, active_ads), (UPSERT_SOLD, sold_ads)):
                    if rows:
                        cursor.executemany(statement, rows)
                        changed += cursor.rowcount
    except psycopg.Error as error:
        code = error.sqlstate or type(error).__name__
        raise PostgresError(f"{code}: check the connection and database permissions.") from error

    return changed
