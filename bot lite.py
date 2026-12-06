"""Lekka wersja bota: alerty przez webhook Discorda, bez discord.py, Flaska i asyncio.
Wymaga tylko biblioteki requests. Ustaw zmienną DISCORD_WEBHOOK_URL."""
import json
import os
import time
from typing import Any

import requests

from vinted import fetch_vinted

# --- Konfiguracja ze zmiennych środowiskowych ---
WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
# Tryb "jako bot" (ta sama aplikacja co na Renderze): ustaw DISCORD_TOKEN i ALERT_CHANNEL_ID.
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
ALERT_CHANNEL_ID = os.getenv("ALERT_CHANNEL_ID", "").strip()
USE_BOT = bool(DISCORD_TOKEN and ALERT_CHANNEL_ID)
DISCORD_API = "https://discord.com/api/v10"
COMMAND_POLL_SECONDS = 10  # jak często bot sprawdza komendę !status
LOOP_INTERVAL_SECONDS = int(os.getenv("LOOP_INTERVAL_SECONDS", "300") or "300")
MIN_DISCOUNT_RATIO = float(os.getenv("MIN_DISCOUNT_RATIO", "0.30") or "0.30")  # min. 30% taniej niż mediana

SEEN_LISTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seen_listings.json")


def _median(values: list[float]) -> float:
    v = sorted(values)
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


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

    median_price = float(_median(comparables))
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


LAST_RUN: dict = {}


# --- Wysyłka alertu ---
def _bot_headers() -> dict[str, str]:
    return {
        "Authorization": f"Bot {DISCORD_TOKEN}",
        "User-Agent": "DiscordBot (ps4-vinted-bot, 1.0)",
    }


def send_alert(text: str) -> bool:
    try:
        if USE_BOT:
            r = requests.post(
                f"{DISCORD_API}/channels/{ALERT_CHANNEL_ID}/messages",
                headers=_bot_headers(), json={"content": text}, timeout=15,
            )
            if r.status_code == 429:  # limit zapytań: poczekaj i spróbuj raz jeszcze
                time.sleep(float(r.json().get("retry_after", 2)) + 0.5)
                r = requests.post(
                    f"{DISCORD_API}/channels/{ALERT_CHANNEL_ID}/messages",
                    headers=_bot_headers(), json={"content": text}, timeout=15,
                )
            ok = r.status_code in (200, 201)
        else:
            r = requests.post(WEBHOOK_URL, json={"content": text}, timeout=15)
            ok = r.status_code in (200, 204)
        if ok:
            return True
        print(f"[ERROR] Discord zwrócił {r.status_code}: {r.text[:200]}")
    except requests.RequestException as exc:
        print(f"[ERROR] Błąd wysyłania na Discorda: {exc}")
    return False


# --- Komenda !status (tylko w trybie bota) ---
_last_msg_id: str | None = None
_warned_content = False


def poll_commands() -> None:
    global _last_msg_id, _warned_content
    params: dict = {"limit": 10}
    if _last_msg_id:
        params["after"] = _last_msg_id
    r = requests.get(
        f"{DISCORD_API}/channels/{ALERT_CHANNEL_ID}/messages",
        headers=_bot_headers(), params=params, timeout=15,
    )
    if r.status_code != 200:
        print(f"[WARN] Nie mogę czytać kanału ({r.status_code}): {r.text[:150]}")
        return
    msgs = sorted(r.json(), key=lambda m: int(m["id"]))
    if not msgs:
        return
    first_poll = _last_msg_id is None
    _last_msg_id = msgs[-1]["id"]
    if first_poll:
        return  # stare wiadomości ignorujemy
    for m in msgs:
        if m.get("author", {}).get("bot"):
            continue
        content = (m.get("content") or "").strip().lower()
        if not content and not _warned_content:
            _warned_content = True
            print("[WARN] Treść wiadomości jest pusta: włącz Message Content Intent w Discord Developer Portal.")
        if content == "!status":
            send_alert(
                f"Bot działa | Interwał: {LOOP_INTERVAL_SECONDS}s | "
                f"Ostatni przebieg: {LAST_RUN.get('time', 'jeszcze nie było')} | "
                f"Ofert: {LAST_RUN.get('offers', 0)} | Zapamiętane: {LAST_RUN.get('seen', 0)}"
            )


def run_once() -> None:
    seen_ids = load_seen_listings()
    listings, comparables_by_key = fetch_vinted()
    LAST_RUN.update({"time": time.strftime("%H:%M:%S"), "offers": len(listings), "seen": len(seen_ids)})
    changed = False

    for listing in listings:
        listing_id = str(listing.get("id", "")).strip()
        sig = str(listing.get("sig", "")).strip()  # tytuł+cena: łapie to samo ogłoszenie wystawione ponownie
        if not listing_id or listing_id in seen_ids or (sig and sig in seen_ids):
            continue

        key = str(listing.get("key", "")).strip()
        evaluation = evaluate_listing(listing, comparables_by_key.get(key, []))

        if evaluation and evaluation["is_deal"]:
            if send_alert(format_alert_message(evaluation)):
                seen_ids.update({listing_id, sig} - {""})
                changed = True
        else:
            seen_ids.update({listing_id, sig} - {""})
            changed = True

    if changed:
        save_seen_listings(seen_ids)


def main() -> None:
    if not USE_BOT and not WEBHOOK_URL:
        raise RuntimeError("Ustaw DISCORD_TOKEN i ALERT_CHANNEL_ID (tryb bota) albo DISCORD_WEBHOOK_URL.")
    mode = "bot (token)" if USE_BOT else "webhook"
    print(f"[INFO] Bot uruchomiony, tryb: {mode}. Interwał: {LOOP_INTERVAL_SECONDS}s", flush=True)
    next_run = 0.0
    while True:
        if time.time() >= next_run:
            try:
                run_once()
            except Exception as exc:
                print(f"[ERROR] Nieoczekiwany błąd: {exc}", flush=True)
            next_run = time.time() + LOOP_INTERVAL_SECONDS
        if USE_BOT:
            try:
                poll_commands()
            except Exception as exc:
                print(f"[ERROR] Błąd odczytu komend: {exc}", flush=True)
        time.sleep(COMMAND_POLL_SECONDS)


if __name__ == "__main__":
    main()
