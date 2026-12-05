"""Convert the Bama search response to the scraper's listing format."""

import logging
from urllib.parse import urljoin, urlsplit

from .store import AD_PATH


LOGGER = logging.getLogger("bama.live")
BASE_URL = "https://bama.ir"
SEARCH_URL = f"{BASE_URL}/cad/api/search"
REQUEST_TIMEOUT = (5, 20)
DETAIL_FIELDS = {
    "body_color": "رنگ بدنه",
    "inside_color": "رنگ داخلی",
    "body_status": "وضعیت بدنه",
    "transmission": "گیربکس",
    "fuel": "نوع سوخت",
    "body_type_fa": "نوع بدنه",
    "cylinder_fa": "سیلندر",
    "trim": "تیپ",
}


def text(value):
    return " ".join(value.split()) if isinstance(value, str) else ""


def listing_price(price):
    if not isinstance(price, dict):
        return None
    if price.get("type") == "negotiable":
        return "قیمت توافقی"
    if price.get("type") != "lumpsum":
        return None
    digits = str(price.get("price")).translate(str.maketrans("", "", ",٬، "))
    if digits.isdecimal() and len(digits) <= 16:
        return int(digits) or None
    return None


def search_listing(ad):
    if not isinstance(ad, dict) or ad.get("type") != "ad":
        return None
    detail = ad.get("detail")
    if not isinstance(detail, dict) or detail.get("type") != "car":
        return None
    title = text(detail.get("title")) or text(detail.get("brand_fa"))
    path = text(detail.get("url"))
    if not title or not path:
        return None
    try:
        url = urlsplit(urljoin(BASE_URL, path))
    except ValueError:
        return None
    if url.scheme != "https" or url.netloc != "bama.ir" or not AD_PATH.fullmatch(url.path):
        return None

    name, _, model = title.partition("،")
    location = text(detail.get("location"))
    location = "، ".join(part.strip() for part in location.split("/", 1))
    specs = {}
    for field, label in DETAIL_FIELDS.items():
        value = text(detail.get(field))
        if value and value != "-":
            specs[label] = value
    price = ad.get("price")
    specs["نوع قیمت"] = "اقساطی" if isinstance(price, dict) and price.get("type") == "installment" else None
    return {
        "لینک": url.geturl(),
        "نام": name.strip(),
        "مدل": model.strip() or None,
        "سال": detail.get("year"),
        "کارکرد": text(detail.get("mileage")) or None,
        "قیمت": listing_price(price),
        "توضیحات": text(detail.get("description")) or None,
        "موقعیت مکانی": location or None,
        "مشخصات": specs,
    }


def fetch_search_page(session, page):
    with session.get(SEARCH_URL, params={"pageIndex": page}, timeout=REQUEST_TIMEOUT) as response:
        response.raise_for_status()
        payload = response.json()
    if not isinstance(payload, dict) or payload.get("status") is not True:
        raise ValueError("Bama search reported an unsuccessful response.")
    data = payload.get("data")
    ads = data.get("ads") if isinstance(data, dict) else None
    if not isinstance(ads, list):
        raise ValueError("Bama search did not return an ad list.")
    cars = [car for ad in ads if (car := search_listing(ad)) is not None]
    LOGGER.info("Bama page %d: parsed %d of %d search entries.", page, len(cars), len(ads))
    if ads and not cars:
        raise ValueError("Bama search returned entries without usable car listings.")
    return cars
