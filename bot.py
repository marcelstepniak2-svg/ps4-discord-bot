import asyncio
from dataclasses import dataclass
import json
import logging
import os
from statistics import median
import threading

from curl_cffi import requests as cffi_requests
import discord
from discord.ext import commands, tasks
from flask import Flask

# =====================================================================
# KONFIGURACJA BOTA I KANAŁU
# =====================================================================
ALERT_CHANNEL_ID: int = int(os.environ.get("ALERT_CHANNEL_ID", "0"))
LOOP_INTERVAL_SECONDS: int = int(os.environ.get("LOOP_INTERVAL_SECONDS", "120"))
SEEN_IDS_FILE: str = os.environ.get("SEEN_IDS_FILE", "seen_listings.json")

# Konfigurowalne progi okazji i koszty (założenia orientacyjne)
MIN_DISCOUNT_PCT: float = float(os.environ.get("MIN_DISCOUNT_PCT", "20.0"))
MIN_DISCOUNT_ABS: float = float(os.environ.get("MIN_DISCOUNT_ABS", "35.0"))
SHIPPING_COST: float = float(os.environ.get("SHIPPING_COST", "12.0"))
PLATFORM_FEE_RATE: float = float(os.environ.get("PLATFORM_FEE_RATE", "0.10"))
EXTRA_COST: float = float(os.environ.get("EXTRA_COST", "0.0"))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
)
logger = logging.getLogger("ps4_discord_bot")


@dataclass
class Listing:
    listing_id: str
    title: str
    price: float
    currency: str
    url: str
    condition: str = "nie podano"


@dataclass
class Comparable:
    title: str
    price: float
    currency: str
    is_sold: bool
    age_days: int


# =====================================================================
# SERWER KEEP-ALIVE (FLASK W OSOBNYM WĄTKU DLA RENDER.COM)
# =====================================================================
web_app = Flask(__name__)


@web_app.route("/")
def health_check() -> tuple[str, int]:
    return "Bot is running", 200


def run_flask_server() -> None:
    port = int(os.environ.get("PORT", "10000"))
    logger.info("Uruchamianie serwera Flask keep-alive na porcie %s", port)
    web_app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)


# =====================================================================
# DEDUPLIKACJA I POMOCNICZE POBIERANIE DANYCH
# =====================================================================
def load_seen_ids() -> set[str]:
    if not os.path.exists(SEEN_IDS_FILE):
        return set()
    try:
        with open(SEEN_IDS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, list):
                return {str(x) for x in data}
    except Exception as exc:
        logger.warning("Nie udało się wczytać %s: %s", SEEN_IDS_FILE, exc)
    return set()


def save_seen_ids(seen_ids: set[str]) -> None:
    try:
        with open(SEEN_IDS_FILE, "w", encoding="utf-8") as f:
            json.dump(sorted(seen_ids), f, ensure_ascii=False, indent=2)
    except Exception as exc:
        logger.warning("Nie udało się zapisać %s: %s", SEEN_IDS_FILE, exc)


def fetch_url_text(url: str, timeout: float = 15.0) -> str:
    """Pobiera treść z podanego URL przy użyciu curl_cffi."""
    response = cffi_requests.get(
        url,
        impersonate="chrome",
        timeout=timeout,
    )
    response.raise_for_status()
    return response.text


# =====================================================================
# OCENA OFERTY I SZACOWANIE ZYSKU
# =====================================================================
def evaluate_listing(listing: Listing, comparables: list[Comparable]) -> tuple[bool, str]:
    """
    Zwraca (czy_alert, tresc_wiadomosci).
    Odróżnia ceny ofertowe od potwierdzonych cen sprzedaży i traktuje zysk jako szacunek.
    """
    same_currency = [c for c in comparables if c.currency == listing.currency]
    if not same_currency:
        return False, ""

    sold_only = [c for c in same_currency if c.is_sold]
    if sold_only:
        basis_label = "potwierdzone ceny sprzedaży"
        ref_prices = [c.price for c in sold_only]
        sold_warning = ""
    else:
        basis_label = "ceny ofertowe porównań (brak potwierdzonych sprzedaży)"
        ref_prices = [c.price for c in same_currency]
        sold_warning = "\nUwaga: podstawa to ceny ofertowe, nie potwierdzone ceny sprzedaży."

    ref_price = round(float(median(ref_prices)), 2)
    diff_abs = round(ref_price - listing.price, 2)
    diff_pct = round((diff_abs / ref_price) * 100.0, 2) if ref_price > 0 else 0.0

    is_deal = diff_pct >= MIN_DISCOUNT_PCT or diff_abs >= MIN_DISCOUNT_ABS
    if not is_deal:
        return False, ""

    sample_count = len(ref_prices)
    confidence = "średnia" if sample_count >= 3 else "niska (mała próbka)"

    if sample_count < 3:
        profit_line = "Szacowany zysk netto: niepewny (zbyt mała próbka porównań)"
    else:
        fee = round(ref_price * PLATFORM_FEE_RATE, 2)
        est_profit = round(ref_price - listing.price - SHIPPING_COST - fee - EXTRA_COST, 2)
        sign = "+" if est_profit >= 0 else ""
        profit_line = (
            f"Orientacyjny zysk netto: {sign}{est_profit:.2f} {listing.currency} "
            f"(założenia: dostawa {SHIPPING_COST:.2f}, prowizja {PLATFORM_FEE_RATE*100:.0f}%, inne {EXTRA_COST:.2f} — nie gwarancja)"
        )

    msg = (
        f"**Potencjalna okazja PS4:** {listing.title}\n"
        f"Cena oferty: **{listing.price:.2f} {listing.currency}** | Stan: {listing.condition}\n"
        f"Cena referencyjna (mediana): **{ref_price:.2f} {listing.currency}** "
        f"(różnica: {diff_abs:+.2f} {listing.currency} / {diff_pct:+.1f}%)\n"
        f"Źródło porównań: {basis_label} | Próbki: {sample_count} | Pewność: {confidence}\n"
        f"{profit_line}\n"
        f"Link: <{listing.url}>"
        f"{sold_warning}"
    )
    return True, msg


# =====================================================================
# LOGIKA GŁÓWNA BOTA (DO ROZBUDOWY O DOZWOLONE ŹRÓDŁO)
# =====================================================================
async def run_bot_task() -> None:
    """
    Miejsce na pobranie ofert z dozwolonego źródła i ocenę cen.
    Na start używa przykładowych danych testowych, aby zweryfikować przepływ.
    """
    seen_ids = load_seen_ids()

    sample_listings = [
        Listing(
            listing_id="ps4-demo-1",
            title="God of War PS4 PL",
            price=35.0,
            currency="PLN",
            url="https://example.invalid/item/ps4-demo-1",
            condition="bardzo dobry",
        )
    ]
    sample_comparables = [
        Comparable("God of War PS4", 68.0, "PLN", is_sold=False, age_days=3),
        Comparable("God of War PS4", 72.0, "PLN", is_sold=False, age_days=5),
        Comparable("God of War PS4", 70.0, "PLN", is_sold=False, age_days=2),
    ]

    changed = False
    for item in sample_listings:
        if item.listing_id in seen_ids:
            continue
        seen_ids.add(item.listing_id)
        changed = True

        should_alert, message = evaluate_listing(item, sample_comparables)
        if should_alert:
            await send_alert(message)

    if changed:
        save_seen_ids(seen_ids)


# =====================================================================
# KONFIGURACJA KLIENTA DISCORD
# =====================================================================
intents = discord.Intents.default()
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents)


async def send_alert(message: str) -> None:
    if ALERT_CHANNEL_ID <= 0:
        logger.warning("Nie ustawiono ALERT_CHANNEL_ID — pomijam wysyłkę alertu.")
        return

    channel = bot.get_channel(ALERT_CHANNEL_ID)
    if channel is None:
        try:
            channel = await bot.fetch_channel(ALERT_CHANNEL_ID)
        except discord.DiscordException as exc:
            logger.error("Nie udało się pobrać kanału %s: %s", ALERT_CHANNEL_ID, exc)
            return

    if hasattr(channel, "send"):
        await channel.send(message)


@tasks.loop(seconds=LOOP_INTERVAL_SECONDS)
async def background_worker() -> None:
    try:
        await run_bot_task()
    except Exception as exc:
        logger.exception("Błąd w zadaniu w tle: %s", exc)


@background_worker.before_loop
async def before_background_worker() -> None:
    await bot.wait_until_ready()


@bot.event
async def on_ready() -> None:
    logger.info("Zalogowano jako %s (ID: %s)", bot.user, bot.user.id if bot.user else "unknown")
    if not background_worker.is_running():
        background_worker.start()


@bot.command(name="status")
async def status_command(ctx: commands.Context) -> None:
    await ctx.send(
        f"Bot aktywny. Kanał alertów: `{ALERT_CHANNEL_ID}`, interwał: `{LOOP_INTERVAL_SECONDS}s`."
    )


def main() -> None:
    token = os.environ.get("DISCORD_TOKEN", "").strip()
    if not token:
        raise RuntimeError("Brak wymaganej zmiennej środowiskowej DISCORD_TOKEN.")

    flask_thread = threading.Thread(target=run_flask_server, name="flask-keep-alive", daemon=True)
    flask_thread.start()

    bot.run(token, log_handler=None)


if __name__ == "__main__":
    main()
