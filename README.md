# خودرویاب | Khodroyab

خودرویاب یک ربات تلگرام فارسی برای پیدا کردن آگهی‌های خودرو در باماست. مدل، شهر و بودجه‌ات را مشخص کن و آگهی‌های مناسب را از همان گفت‌وگو در باما باز کن.

![نشان خودرویاب](src/khodroyab/assets/khodroyab-intro.jpg)

## امکانات

- جست‌وجو با مدل، شهر یا سال ساخت. برای نمونه `۲۰۶ تهران` را بنویس.
- فیلتر مستقل شهر و بازهٔ قیمت. `۸۰۰ تا ۱۲۰۰` یا `۱۲۰۰` را به میلیون تومان وارد کن.
- مرتب‌سازی بر اساس جدیدترین رکوردها یا ارزان‌ترین قیمت نقدی. هر صفحه تا ۱۰ آگهی دارد و صفحه‌بندی همان پیام را به‌روز می‌کند.
- نوار پایین تلگرام برای دسترسی به جست‌وجو، جدیدترین آگهی‌ها، فیلتر قیمت و دریافت زنده.

## راه‌اندازی

به Python 3.12 یا بالاتر، یک پایگاه دادهٔ PostgreSQL و توکن یک ربات از [BotFather](https://t.me/BotFather) نیاز داری. پس از گرفتن فایل‌های مخزن، فرمان‌ها را از ریشهٔ پروژه اجرا کن.

**Windows / PowerShell**

```powershell
python -m venv .venv
& .\.venv\Scripts\python.exe -X utf8 -m pip install .
$env:BAMA_DATABASE_URL = 'postgresql://bama_app:replace-me@127.0.0.1:5432/bama'
& .\.venv\Scripts\khodroyab-sync.exe --pages 1
& .\.venv\Scripts\khodroyab.exe
```

**Linux / macOS**

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
export BAMA_DATABASE_URL='postgresql://bama_app:replace-me@127.0.0.1:5432/bama'
.venv/bin/khodroyab-sync --pages 1
.venv/bin/khodroyab
```

مقدار نمونهٔ `BAMA_DATABASE_URL` را با اتصال واقعی عوض کن. کاربر دیتابیس باید روی اسکیمای مقصد اجازهٔ ساخت جدول و ایندکس داشته باشد. اجرای اول همگام‌سازی جدول `bama_ads` را می‌سازد. اگر از PostgreSQL محلی قبلی پروژه روی ویندوز استفاده می‌کنی، راهنمای پایین را ببین.

برای ساخت یک دیتابیس تازه، با حساب مدیر PostgreSQL وارد `psql` شو. دستور دوم رمز کاربر برنامه را به‌صورت تعاملی می‌گیرد.

```sql
CREATE ROLE bama_app LOGIN;
\password bama_app
CREATE DATABASE bama OWNER bama_app;
```

توکن را در ورودی پنهان برنامه وارد کن یا برای اجرای غیرتعاملی از متغیر `TELEGRAM_BOT_TOKEN` استفاده کن. [نمونهٔ متغیرهای محیطی](.env.example) مرجع تنظیمات است. وقتی نام کاربری ربات در ترمینال ظاهر شد، در تلگرام `/start` بزن. برای پاسخ‌گویی، فرایند ربات باید روشن بماند.

### PostgreSQL محلی پروژه روی ویندوز

اگر قبلاً با ابزار ویندوزی پروژه PostgreSQL را راه انداخته‌ای، از همین دیتابیس استفاده کن. فرمان `--status` سرور را در صورت نیاز روشن می‌کند. دستور `--setup` برای نصب اولیهٔ همین روش در ویندوز x64 است و فایل‌های PostgreSQL را در `%LOCALAPPDATA%\BamaScrapyRuntime` قرار می‌دهد.

```powershell
& .\.venv\Scripts\python.exe .\ops\bama_sync.py --status
& .\.venv\Scripts\khodroyab.exe
```

در این روش، وقتی `BAMA_DATABASE_URL` تنظیم نشده باشد، ربات به دیتابیس محلی روی پورت `55432` وصل می‌شود.

## گردش داده و فرمان‌ها

`API جست‌وجوی باما → PostgreSQL → ربات تلگرام`

«دریافت زنده» صفحهٔ اول API باما را می‌خواند، آگهی‌ها را با شناسهٔ باما ثبت یا به‌روزرسانی می‌کند و همان دسته را از دیتابیس نشان می‌دهد. جست‌وجو و «جدیدترین آگهی‌ها» از رکوردهای ذخیره‌شده می‌خوانند. زمان‌بندی خودکار هنوز اضافه نشده و خارج شدن آگهی از صفحهٔ جست‌وجوی باما، وضعیت آن را در دیتابیس عوض نمی‌کند.

| فرمان | کاربرد |
| --- | --- |
| `khodroyab` | اجرای ربات تلگرام |
| `khodroyab-sync --pages 3` | دریافت و ثبت ۳ صفحه از باما. مقدار پیش‌فرض ۱۵ صفحه است. |
| `khodroyab --check-db` | بررسی خواندن آگهی‌ها از PostgreSQL بدون اتصال به تلگرام |
| `khodroyab --check-live` | دریافت یک صفحهٔ واقعی، ذخیره و خواندن دوباره بدون اتصال به تلگرام |
| `khodroyab --apply-branding` | تنظیم عکس پروفایل، متن معرفی و بیوی ربات |

## پروفایل ربات

فرمان `khodroyab --apply-branding` از [عکس پروفایل](src/khodroyab/assets/khodroyab-profile.jpg) استفاده می‌کند. برای عکس کارت «این ربات چه کاری انجام می‌دهد؟»، در BotFather به **My Bots → Edit Bot → Edit Description Picture** برو و [عکس کارت معرفی](src/khodroyab/assets/khodroyab-intro.jpg) را بفرست.

## ساختار پروژه

```text
src/khodroyab/
  bot.py         رابط تلگرام، فیلتر و صفحه‌بندی
  bama_api.py    دریافت و تبدیل نتیجهٔ API باما
  sync.py        همگام‌سازی دستی آگهی‌ها
  store.py       ساخت جدول و ثبت یا به‌روزرسانی آگهی‌ها
  config.py      تنظیمات اتصال به PostgreSQL
  assets/        تصاویر خودرویاب
ops/             ابزار راه‌اندازی PostgreSQL محلی روی ویندوز
```

ارتباط با سازنده [سینا در GitHub](https://github.com/sina-esm)
