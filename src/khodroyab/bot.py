"""Browse locally stored Bama listings through a Persian Telegram bot."""

import argparse
import json
import logging
import os
import re
import sys
from collections import OrderedDict
from concurrent.futures import Future
from dataclasses import dataclass, replace
from getpass import getpass
from html import escape
from pathlib import Path
from threading import Thread
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

from .config import database_url
from .sync import sync_listings


PAGE_SIZE = 10
MAX_SESSIONS = 1024
DIGITS = str.maketrans("0123456789,", "۰۱۲۳۴۵۶۷۸۹٬")
SEARCH_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
SEARCH_LETTERS = str.maketrans("كيى\u200c", "کیی ")
LOGGER = logging.getLogger("bama.bot")


def fa(value):
    return str(value).translate(DIGITS)


def label(value, limit=70):
    return escape(" ".join(str(value).split())[:limit])


def button(text, action):
    return {"text": text, "callback_data": action}


TABS = [
    [("🔎 جست‌وجوی خودرو", "search", "primary"), ("🆕 جدیدترین آگهی‌ها", "latest", "success")],
    [("💰 فیلتر قیمت", "price", "primary"), ("🔄 دریافت زنده", "live", "primary")],
]
TAB_ACTIONS = {label: action for row in TABS for label, action, _ in row}
TOOLBAR = {
    "keyboard": [[{"text": label, "style": style} for label, _, style in row] for row in TABS],
    "is_persistent": True,
    "resize_keyboard": True,
    "input_field_placeholder": "مدل، شهر یا بودجه را وارد کن",
}
COMMANDS = {
    "start": ("home", "منوی اصلی"),
    "search": ("search", "جست‌وجوی خودرو"),
    "latest": ("latest", "جدیدترین آگهی‌ها"),
    "price": ("price", "فیلتر قیمت"),
    "live": ("live", "دریافت زنده از باما"),
    "help": ("help", "راهنما"),
    "about": ("about", "دربارهٔ خودرویاب و ارتباط با سازنده"),
}
CREATOR_URL = "https://github.com/sina-esm"
ABOUT_TEXT = "خودرویاب آگهی‌های باما را بر اساس مدل خودرو، شهر و بازهٔ قیمت پیدا می‌کند."
PROFILE_IMAGE = Path(__file__).resolve().parent / "assets" / "khodroyab-profile.jpg"
CITY_CHOICES = ("تهران", "کرج", "مشهد", "اصفهان", "شیراز", "تبریز", "اهواز", "قم")
PRICE_NUMBER = r"(?:[0-9]{1,6}|[0-9]{1,3}(?:[,٬][0-9]{3}){1,2})"
PRICE_PROMPT = (
    "<b>فیلتر قیمت</b>\n\nبازه را به میلیون تومان بنویس.\n"
    "مثال: <b>۸۰۰ تا ۱۲۰۰</b>\nبرای سقف قیمت، فقط <b>۱۲۰۰</b> را بنویس."
)


@dataclass(frozen=True)
class Filters:
    search: str = ""
    budget: int | None = None  # Millions of toman.
    budget_min: int | None = None
    city: str = ""
    cheapest: bool = False


@dataclass(frozen=True)
class Session:
    screen: str = "home"
    filters: Filters = Filters()
    message_id: int | None = None
    live_ads: tuple[str, ...] | None = None


def price_range(value):
    match = re.fullmatch(
        rf"({PRICE_NUMBER})(?:\s*(?:تا|[-–—])\s*({PRICE_NUMBER}))?",
        value.translate(SEARCH_DIGITS),
    )
    if not match:
        return None
    first = int(match[1].replace(",", "").replace("٬", ""))
    if match[2] is None:
        return (None, first) if 0 < first <= 999_999 else None
    maximum = int(match[2].replace(",", "").replace("٬", ""))
    return (first, maximum) if 0 <= first <= maximum <= 999_999 and maximum else None


class Listings:
    def __init__(self, dsn):
        self.dsn = dsn

    def page(self, filters, index, live_ads=None):
        conditions = ["NOT is_sold"]
        values = []
        for word in filters.search.translate(SEARCH_LETTERS).translate(SEARCH_DIGITS).split():
            conditions.append(
                "strpos(lower(translate(concat_ws(' ', brand, model, city, model_year), "
                "'۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩كيى‌', '01234567890123456789کیی ')), lower(%s)) > 0"
            )
            values.append(word)
        if filters.budget is not None:
            conditions.append("price <= %s AND NOT is_negotiable")
            values.append(filters.budget * 1_000_000)
        if filters.budget_min is not None:
            conditions.append("price >= %s")
            values.append(filters.budget_min * 1_000_000)
        if filters.city:
            conditions.append("lower(translate(city, 'كيى‌', 'کیی ')) = lower(%s)")
            values.append(filters.city.translate(SEARCH_LETTERS))
        order = "first_seen_at DESC, ad_id DESC"
        if live_ads is not None:
            conditions.append("ad_id = ANY(%s::text[])")
            values.append(list(live_ads))
            if not filters.cheapest:
                order = "array_position(%s::text[], ad_id)"
                values.append(list(live_ads))
        if filters.cheapest:
            order = "price ASC NULLS LAST, first_seen_at DESC, ad_id DESC"
        # Only fixed SQL fragments are joined. All filter values are bound separately.
        query = """
            SELECT url, brand, model, model_year, mileage, price, is_negotiable, city, color,
                   details->>'نوع قیمت' AS price_type
            FROM bama_ads WHERE {}
            ORDER BY {}
            LIMIT %s OFFSET %s
        """.format(" AND ".join(conditions), order)
        values.extend((PAGE_SIZE + 1, index * PAGE_SIZE))
        with psycopg.connect(self.dsn, connect_timeout=5, row_factory=dict_row) as connection:
            connection.read_only = True
            connection.execute("SET LOCAL statement_timeout = '4s'")
            rows = connection.execute(query, values).fetchall()
        return rows[:PAGE_SIZE], len(rows) > PAGE_SIZE


def bama_url(value):
    try:
        url = urlsplit(value)
    except ValueError:
        return False
    return url.scheme == "https" and url.netloc.lower() == "bama.ir" and url.path.startswith("/car/detail-")


def result_screen(filters, index, rows, has_next, *, live=False):
    title = "نتایج جست‌وجو" if filters.search or filters.city or filters.budget is not None or filters.cheapest else "جدیدترین آگهی‌ها"
    if live:
        title = "دریافت زنده از باما"
    lines = [f"<b>{title}</b> · صفحهٔ {fa(index + 1)}"]
    if filters.search:
        lines.append(f"جست‌وجو: <b>{label(filters.search, 80)}</b>")
    if filters.city:
        lines.append(f"شهر: <b>{label(filters.city, 50)}</b>")
    if filters.budget is not None:
        lower = f"{fa(f'{filters.budget_min:,}')} " if filters.budget_min is not None else ""
        lines.append(f"قیمت: {lower}تا {fa(f'{filters.budget:,}')} میلیون تومان")
    if filters.cheapest:
        lines.append("مرتب‌سازی: ارزان‌ترین")
    if not rows:
        lines.append("\nآگهی‌ای با این شرایط پیدا نشد.")
    for number, row in enumerate(rows, index * PAGE_SIZE + 1):
        name = " ".join(label(row[field], 45) for field in ("brand", "model") if row[field])
        specs = [label(fa(row[field]), 40) for field in ("model_year", "city", "mileage", "color") if row[field]]
        if row["price"] is not None:
            price = f"{fa(format(row['price'], ',.0f'))} تومان"
        elif row["is_negotiable"]:
            price = "توافقی"
        else:
            price = "اقساطی" if row["price_type"] == "اقساطی" else "ثبت نشده"
        if bama_url(row["url"]):
            specs.append(f'<a href="{escape(row["url"], quote=True)}">آگهی ↗</a>')
        lines.extend((f"\n<b>{fa(number)}. {name or 'خودرو'}</b>", " · ".join([f"<b>{price}</b>", *specs])))
    keyboard = []
    navigation = []
    if index:
        navigation.append(button("‹ قبلی", f"page:{index - 1}"))
    if has_next:
        navigation.append(button("بعدی ›", f"page:{index + 1}"))
    if navigation:
        keyboard.append(navigation)
    sort_label = "نمایش جدیدترین" if filters.cheapest else "نمایش ارزان‌ترین"
    keyboard.append([button("📍 شهر", "city"), button(sort_label, "sort")])
    clear = []
    if filters.city:
        clear.append(button("حذف شهر", "clear_city"))
    if filters.budget is not None:
        clear.append(button("حذف فیلتر قیمت", "clear_price"))
    if clear:
        keyboard.append(clear)
    return "\n".join(lines), keyboard


class TelegramError(Exception):
    def __init__(self, method, code=None, retry_after=0, *, message_unavailable=False):
        super().__init__(f"Telegram {method} failed ({code or 'network'}).")
        self.code = code
        self.retry_after = retry_after
        self.message_unavailable = message_unavailable


class Telegram:
    def __init__(self, token):
        self.base = f"https://api.telegram.org/bot{token}/"

    def call(self, method, *, request_timeout=10, profile_image=None, **data):
        content = json.dumps(data).encode()
        content_type = "application/json"
        if profile_image is not None:
            boundary = uuid4().hex
            content_type = f"multipart/form-data; boundary={boundary}"
            content = (
                f'--{boundary}\r\nContent-Disposition: form-data; name="photo"\r\n\r\n'.encode()
                + json.dumps({"type": "static", "photo": "attach://image"}).encode()
                + f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="image"; '
                  'filename="profile.jpg"\r\nContent-Type: image/jpeg\r\n\r\n'.encode()
                + profile_image.read_bytes()
                + f"\r\n--{boundary}--\r\n".encode()
            )
        request = Request(self.base + method, content, {"Content-Type": content_type})
        try:
            with urlopen(request, timeout=request_timeout) as response:
                result = json.load(response)
        except HTTPError as error:
            with error:
                try:
                    result = json.load(error)
                except (ValueError, OSError):
                    raise TelegramError(method, error.code) from None
        except (URLError, OSError, ValueError):
            raise TelegramError(method) from None
        if result.get("ok"):
            return result["result"]
        description = result.get("description", "").lower()
        if method == "editMessageText" and "message is not modified" in description:
            return None
        missing = method == "editMessageText" and (
            "message to edit not found" in description or "message can't be edited" in description
        )
        raise TelegramError(method, result.get("error_code"), result.get("parameters", {}).get("retry_after", 0),
                            message_unavailable=missing)


class Bot:
    def __init__(self, api, listings):
        self.api = api
        self.listings = listings
        self.sessions = OrderedDict()
        self.refresh = None

    def show(self, chat, session, text, buttons=None):
        payload = dict(
            chat_id=chat, text=text, parse_mode="HTML", link_preview_options={"is_disabled": True},
            reply_markup={"inline_keyboard": buttons or []},
        )
        if session.message_id is not None:
            try:
                self.api.call("editMessageText", message_id=session.message_id, **payload)
            except TelegramError as error:
                if not error.message_unavailable:
                    raise
                session = replace(session, message_id=None)
        if session.message_id is None:
            message = self.api.call("sendMessage", **payload)
            session = replace(session, message_id=message["message_id"])
        self.sessions[chat] = session
        self.sessions.move_to_end(chat)
        if len(self.sessions) > MAX_SESSIONS:
            self.sessions.popitem(last=False)

    def results(self, chat, session, index=0):
        try:
            rows, has_next = self.listings.page(session.filters, index, session.live_ads)
            if not rows and index:
                index = 0
                rows, has_next = self.listings.page(session.filters, index, session.live_ads)
        except psycopg.Error as error:
            LOGGER.warning("Bama database query failed (%s).", error.sqlstate or type(error).__name__)
            actions = [[button("↻ تلاش دوباره", f"page:{index}")]]
            text = "دسترسی به آگهی‌ها موقتاً برقرار نیست. دوباره تلاش کن."
        else:
            text, actions = result_screen(session.filters, index, rows, has_next, live=session.live_ads is not None)
        self.show(chat, replace(session, screen="results"), text, actions)

    def start_refresh(self, chat, session):
        self.show(chat, replace(session, screen="refreshing"), "در حال دریافت آگهی‌ها از باما…")
        if self.refresh is None:
            self.refresh = Future()
            Thread(target=self.fetch_live, args=(self.refresh,), daemon=True).start()

    def fetch_live(self, future):
        try:
            future.set_result(sync_listings(self.listings.dsn, pages=1))
        except Exception as error:
            future.set_exception(error)

    def finish_refresh(self):
        if self.refresh is None or not self.refresh.done():
            return
        try:
            ad_ids = self.refresh.result()
        except Exception:
            LOGGER.exception("Bama live refresh failed.")
            ad_ids = None
        self.refresh = None
        for chat, session in list(self.sessions.items()):
            if session.screen != "refreshing":
                continue
            try:
                if ad_ids is None:
                    actions = [[button("↻ تلاش دوباره", "live"), button("آگهی‌های ذخیره‌شده", "latest")]]
                    self.show(chat, replace(session, screen="refresh_failed"),
                              "دریافت زنده کامل نشد. دوباره تلاش کن یا آگهی‌های ذخیره‌شده را ببین.",
                              actions)
                else:
                    self.results(chat, replace(session, live_ads=ad_ids))
            except TelegramError as error:
                LOGGER.warning("%s", error)

    def navigate(self, chat, session, action):
        if action == "live":
            self.start_refresh(chat, session)
            return
        if action == "latest":
            self.results(chat, replace(session, filters=replace(session.filters, search="", cheapest=False), live_ads=None))
            return
        if session.screen == "results" and re.fullmatch(r"page:[0-9]{1,6}", action):
            self.results(chat, session, int(action.split(":")[1]))
            return
        if action == "clear_price" and session.screen in ("price", "results"):
            self.results(chat, replace(session, filters=replace(session.filters, budget=None, budget_min=None)))
            return
        if action == "sort" and session.screen == "results":
            self.results(chat, replace(session, filters=replace(session.filters, cheapest=not session.filters.cheapest)))
            return
        if action == "clear_city" and session.screen in ("city", "results"):
            self.results(chat, replace(session, filters=replace(session.filters, city="")))
            return
        if session.screen == "city" and re.fullmatch(r"city:[0-7]", action):
            self.results(chat, replace(session, filters=replace(session.filters, city=CITY_CHOICES[int(action[-1])])))
            return
        keys = None
        if action == "home":
            text = "<b>خودرویاب</b>\n\nاز نوار پایین جست‌وجو کن یا جدیدترین آگهی‌ها را ببین."
            keys = [[button("دربارهٔ خودرویاب", "about")]]
        elif action == "about":
            text = f"<b>خودرویاب</b>\n\n{ABOUT_TEXT}"
            keys = [[{"text": "ارتباط با سازنده در GitHub", "url": CREATOR_URL}]]
        elif action == "help":
            text = ("<b>راهنمای جست‌وجو</b>\n\n"
                    "مدل، شهر یا سال را بنویس. مثلاً <b>۲۰۶ تهران</b>.\n"
                    "از «فیلتر قیمت» می‌توانی سقف یا بازهٔ قیمت را به میلیون تومان وارد کنی.")
        elif action == "search":
            text = "<b>جست‌وجوی خودرو</b>\n\nنام، مدل، سال یا شهر را بنویس. مثلاً <b>۲۰۶ تهران</b>."
        elif action == "price":
            text = PRICE_PROMPT
            if session.filters.budget is not None:
                keys = [[button("حذف فیلتر قیمت", "clear_price")]]
        elif action == "city":
            text = "<b>انتخاب شهر</b>\n\nیکی از شهرها را انتخاب کن یا نام شهر دیگری را بنویس."
            choices = [button(city, f"city:{index}") for index, city in enumerate(CITY_CHOICES)]
            keys = [choices[index:index + 2] for index in range(0, len(choices), 2)]
            if session.filters.city:
                keys.append([button("حذف شهر", "clear_city")])
            keys.append([button("بازگشت به نتایج", "city_back")])
        elif action == "city_back" and session.screen == "city":
            self.results(chat, session)
            return
        else:
            return
        self.show(chat, replace(session, screen=action), text, keys)

    def clear_input(self, chat, message):
        try:
            self.api.call("deleteMessage", chat_id=chat, message_id=message["message_id"])
        except TelegramError as error:
            LOGGER.info("Could not remove a handled input: %s", error)

    def handle(self, update):
        callback = update.get("callback_query")
        message = callback.get("message", {}) if callback else update.get("message", {})
        chat = message.get("chat", {})
        if chat.get("type") != "private":
            if callback:
                self.api.call("answerCallbackQuery", callback_query_id=callback["id"])
            return
        chat_id = chat["id"]
        session = self.sessions.get(chat_id, Session())
        if callback:
            current = session.message_id == message.get("message_id")
            answer = {} if current else {"text": "برای باز کردن منو /start را بفرست."}
            self.api.call("answerCallbackQuery", callback_query_id=callback["id"], **answer)
            if current:
                self.navigate(chat_id, session, callback.get("data", ""))
            return
        text = message.get("text", "").strip()
        if not text:
            return
        if session.message_id is None:
            self.api.call("sendMessage", chat_id=chat_id, text="منوی خودروهای باما در نوار پایین چت فعال شد.",
                          reply_markup=TOOLBAR)
        command = text.split(maxsplit=1)[0].split("@", 1)[0]
        action = TAB_ACTIONS.get(text)
        if command.startswith("/"):
            if command[1:] not in COMMANDS:
                self.navigate(chat_id, session, "home")
                return
            action = COMMANDS[command[1:]][0]
        if action:
            self.navigate(chat_id, session, action)
        elif session.screen == "price":
            bounds = price_range(text)
            if bounds is None:
                keys = [[button("حذف فیلتر قیمت", "clear_price")]] if session.filters.budget is not None else None
                self.show(chat_id, session, PRICE_PROMPT + "\n\nبازه معتبر نیست. حداقل باید از سقف بیشتر نباشد.", keys)
                return
            minimum, maximum = bounds
            self.results(chat_id, replace(session, filters=replace(session.filters, budget=maximum, budget_min=minimum)))
        elif session.screen == "city":
            city = " ".join(text.translate(SEARCH_LETTERS).split())
            if len(city) > 50 or not city or not all(char.isalpha() or char in " -" for char in city):
                self.navigate(chat_id, session, "city")
                return
            self.results(chat_id, replace(session, filters=replace(session.filters, city=city)))
        elif len(text) <= 80 and text.translate(SEARCH_LETTERS).strip():
            filters = replace(session.filters, search=" ".join(fa(text).split()))
            self.results(chat_id, replace(session, filters=filters, live_ads=None))
        else:
            self.show(chat_id, replace(session, screen="search"), "برای جست‌وجو حداکثر ۸۰ نویسه بنویس. مثلاً <b>۲۰۶ تهران</b>.")
            return
        self.clear_input(chat_id, message)

    def run(self):
        offset = 0
        delay = 1
        while True:
            self.finish_refresh()
            poll_timeout = 2 if self.refresh is not None else 25
            try:
                updates = self.api.call(
                    "getUpdates", request_timeout=poll_timeout + 10, timeout=poll_timeout,
                    offset=offset, allowed_updates=["message", "callback_query"],
                )
            except TelegramError as error:
                if error.code in (401, 404, 409):
                    raise
                LOGGER.warning("%s Retrying.", error)
                sleep(max(delay, error.retry_after))
                delay = min(delay * 2, 30)
                continue
            delay = 1
            for update in updates:
                try:
                    self.handle(update)
                except TelegramError as error:
                    LOGGER.warning("%s", error)
                    if error.retry_after:
                        sleep(error.retry_after)
                offset = update["update_id"] + 1


def configured_api():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token and sys.stdin.isatty():
        token = getpass("Telegram bot token from BotFather: ").strip()
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise ValueError("Provide a valid BotFather token via TELEGRAM_BOT_TOKEN or the interactive prompt.")
    return Telegram(token)


def apply_branding(api):
    description = f"{ABOUT_TEXT}\n\nارتباط با سازنده در GitHub\n{CREATOR_URL}"
    bio = f"{ABOUT_TEXT}\n{CREATOR_URL}"
    api.call("setMyProfilePhoto", request_timeout=30, profile_image=PROFILE_IMAGE)
    api.call("setMyDescription", description=description)
    api.call("setMyShortDescription", short_description=bio)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    check = parser.add_mutually_exclusive_group()
    check.add_argument("--check-db", action="store_true", help="Check the listing query without connecting to Telegram.")
    check.add_argument("--check-live", action="store_true", help="Fetch one live Bama page, save it and read it back without Telegram.")
    check.add_argument("--apply-branding", action="store_true", help="Set the bot profile photo and introduction text on Telegram.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        if args.apply_branding:
            api = configured_api()
            identity = api.call("getMe")
            apply_branding(api)
            LOGGER.info("Updated the profile photo and description for @%s.", identity["username"])
            return 0
        listings = Listings(database_url())
        if args.check_live:
            try:
                ad_ids = sync_listings(listings.dsn, pages=1)
                live_rows, _ = listings.page(Filters(), 0, ad_ids)
            except Exception:
                LOGGER.exception("Bama live check failed.")
                return 1
            LOGGER.info("PostgreSQL OK. Read %d active listings on the first live results page.", len(live_rows))
            return 0
        rows, _ = listings.page(Filters(), 0)
        if args.check_db:
            LOGGER.info("PostgreSQL OK. Read %d active listings on the first page.", len(rows))
            return 0
        api = configured_api()
        identity = api.call("getMe")
        try:
            api.call("setMyCommands", scope={"type": "all_private_chats"}, commands=[
                {"command": command, "description": description}
                for command, (_, description) in COMMANDS.items()
            ])
            api.call("setChatMenuButton", menu_button={"type": "commands"})
        except TelegramError as error:
            LOGGER.warning("Could not update the Telegram command menu: %s", error)
        LOGGER.info("Listening as @%s. Open the bot in Telegram and send /start.", identity["username"])
        Bot(api, listings).run()
    except KeyboardInterrupt:
        return 0
    except ValueError as error:
        LOGGER.error("%s", error)
    except psycopg.Error as error:
        LOGGER.error("PostgreSQL connection or query failed (%s).", error.sqlstate or type(error).__name__)
    except (OSError, KeyError):
        LOGGER.error("Local Bama configuration is unavailable. Set BAMA_DATABASE_URL or initialize the local database.")
    except TelegramError as error:
        LOGGER.error("%s", error)
        if error.code == 409:
            LOGGER.error("Check for another bot process or an existing webhook.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
