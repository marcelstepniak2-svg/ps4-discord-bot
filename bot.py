import asyncio
import json
import os
import statistics
import threading
from typing import Any

import discord
from discord.ext import commands
try:
    from flask import Flask
except ImportError:  # na odbiorniku/Raspberry Pi Flask nie jest potrzebny
    Flask = None

from vinted import fetch_vinted

# --- Konfiguracja ze zmiennych środowiskowych ---
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
ALERT_CHANNEL_ID = int(os.getenv("ALERT_CHANNEL_ID", "0") or "0")
LOOP_INTERVAL_SECONDS = int(os.getenv("LOOP_INTERVAL_SECONDS", "300") or "300")
PORT = int(os.getenv("PORT", "10000") or "10000")

# Próg okazji (koszty ochrony i wysyłki liczy vinted.py)
MIN_DISCOUNT_RATIO = float(os.getenv("MIN_DISCOUNT_RATIO", "0.30") or "0.30")  # min. 30% poniżej mediany

SEEN_LISTINGS_FILE = "seen_listings.json"


# --- Serwer Keep-Alive dla Rendera ---
app = Flask(__name__) if Flask else None


if app is not None:
    @app.route("/")
    def home() -> tuple[str, int]:
        return "Bot is alive", 200


    @app.route("/health")
    def health() -> tuple[str, int]:
        return "OK", 200


def run_flask_server() -> None:
    if app is None:
        return
    app.run(host="0.0.0.0", port=PORT, debug=False, use_reloader=False)


# --- Obsługa deduplikacji ---
def load_seen_listings(filepath: str = SEEN_LISTINGS_FILE) -> set[str]:
    if not os.path.exists(filepath):
        return set()
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, list):
                return {str(item) for item in data}
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[WARN] Nie udało się wczytać {filepath}: {exc}")
    return set()


def save_seen_listings(seen_ids: set[str], filepath: str = SEEN_LISTINGS_FILE) -> None:
    try:
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(sorted(seen_ids), f, ensure_ascii=False, indent=2)
    except OSError as exc:
        print(f"[WARN] Nie udało się zapisać {filepath}: {exc}")


# --- Wycena i szacowanie zysku ---
def evaluate_listing(listing: dict[str, Any], comparables: list[float]) -> dict[str, Any] | None:
    if not comparables:
        return None

    try:
        offer_price = float(listing["price"])
    except (KeyError, ValueError, TypeError):
        return None

    if offer_price <= 0:
        return None

    median_price = float(statistics.median(comparables))
    if median_price <= 0:
        return None

    # Porównujemy łączny koszt (cena + ochrona + wysyłka) z medianą łącznych kosztów innych ofert
    total_cost = float(listing.get("total_cost", offer_price))
    discount_amount = median_price - total_cost
    discount_ratio = discount_amount / median_price

    is_deal = discount_ratio >= MIN_DISCOUNT_RATIO

    return {
        "id": str(listing.get("id", "")),
        "title": str(listing.get("title", "Bez tytułu")),
        "offer_price": offer_price,
        "total_cost": total_cost,
        "currency": str(listing.get("currency", "PLN")),
        "median_price": median_price,
        "discount_amount": discount_amount,
        "discount_ratio": discount_ratio,
        "url": str(listing.get("url", "")),
        "is_deal": is_deal,
    }


def format_alert_message(eval_data: dict[str, Any]) -> str:
    discount_pct = eval_data["discount_ratio"] * 100
    currency = eval_data["currency"]
    lines = [
        f"**Potencjalna okazja:** {eval_data['title']}",
        f"• Cena oferty: **{eval_data['offer_price']:.2f} {currency}**",
        f"• Razem z ochroną i wysyłką: **{eval_data['total_cost']:.2f} {currency}**",
        f"• Typowy koszt innych ofert (mediana, też z ochroną i wysyłką): **{eval_data['median_price']:.2f} {currency}**",
        f"• Taniej o: **{eval_data['discount_amount']:.2f} {currency}** (-{discount_pct:.0f}%)",
    ]
    if eval_data["url"]:
        lines.append(f"• Link: {eval_data['url']}")
    return "\n".join(lines)


# --- Konfiguracja Discorda ---
intents = discord.Intents.default()
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents)
background_task_started = False


async def run_bot_task() -> None:
    seen_ids = load_seen_listings()
    # pobieranie z Vinted w osobnym wątku, żeby nie blokować Discorda
    listings, comparables_by_key = await asyncio.to_thread(fetch_vinted)

    channel = bot.get_channel(ALERT_CHANNEL_ID) if ALERT_CHANNEL_ID else None
    if channel is None and ALERT_CHANNEL_ID:
        try:
            channel = await bot.fetch_channel(ALERT_CHANNEL_ID)
        except discord.DiscordException as exc:
            print(f"[ERROR] Nie udało się pobrać kanału {ALERT_CHANNEL_ID}: {exc}")
            channel = None

    new_seen_added = False

    for listing in listings:
        listing_id = str(listing.get("id", "")).strip()
        if not listing_id or listing_id in seen_ids:
            continue

        key = str(listing.get("key", "")).strip()
        comparables = comparables_by_key.get(key, [])
        evaluation = evaluate_listing(listing, comparables)

        if evaluation and evaluation["is_deal"]:
            if channel is not None:
                try:
                    await channel.send(format_alert_message(evaluation))
                    seen_ids.add(listing_id)
                    new_seen_added = True
                except discord.DiscordException as exc:
                    print(f"[ERROR] Błąd wysyłania alertu dla {listing_id}: {exc}")
            else:
                print(f"[WARN] Brak poprawnego ALERT_CHANNEL_ID — pominięto wysyłkę dla {listing_id}")
        else:
            # Oznaczamy jako przejrzane, żeby nie przeliczać w kółko nieokazyjnych ofert
            seen_ids.add(listing_id)
            new_seen_added = True

    if new_seen_added:
        save_seen_listings(seen_ids)


async def background_worker() -> None:
    await bot.wait_until_ready()
    print(f"[INFO] Background worker uruchomiony. Interwał: {LOOP_INTERVAL_SECONDS}s")
    while not bot.is_closed():
        try:
            await run_bot_task()
        except Exception as exc:
            print(f"[ERROR] Nieoczekiwany błąd w run_bot_task: {exc}")
        await asyncio.sleep(LOOP_INTERVAL_SECONDS)


@bot.event
async def on_ready() -> None:
    global background_task_started
    print(f"[INFO] Zalogowano jako {bot.user} (ID: {bot.user.id if bot.user else 'unknown'})")
    if not background_task_started:
        background_task_started = True
        bot.loop.create_task(background_worker())


@bot.command(name="status")
async def status_command(ctx: commands.Context) -> None:
    seen_count = len(load_seen_listings())
    await ctx.send(
        f"Bot działa | Kanał alertów: {ALERT_CHANNEL_ID} | "
        f"Interwał: {LOOP_INTERVAL_SECONDS}s | Zapamiętane ID: {seen_count}"
    )


def main() -> None:
    if not DISCORD_TOKEN:
        raise RuntimeError("Brak zmiennej środowiskowej DISCORD_TOKEN.")

    flask_thread = threading.Thread(target=run_flask_server, daemon=True)
    flask_thread.start()

    bot.run(DISCORD_TOKEN)


if __name__ == "__main__":
    main()
