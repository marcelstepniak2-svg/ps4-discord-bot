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
LOOP_INTERVAL_SECONDS = int(os.getenv("LOOP_INTERVAL_SECONDS", "300") or "300")
MIN_DISCOUNT_RATIO = float(os.getenv("MIN_DISCOUNT_RATIO", "0.30") or "0.30")  # min. 30% taniej niż mediana

SEEN_LISTINGS_FILE = "seen_listings.json"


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


# --- Wysyłka alertu przez webhook ---
def send_alert(text: str) -> bool:
    try:
        r = requests.post(WEBHOOK_URL, json={"content": text}, timeout=15)
        if r.status_code in (200, 204):
            return True
        print(f"[ERROR] Webhook zwrócił {r.status_code}: {r.text[:200]}")
    except requests.RequestException as exc:
        print(f"[ERROR] Błąd wysyłania webhooka: {exc}")
    return False


def run_once() -> None:
    seen_ids = load_seen_listings()
    listings, comparables_by_key = fetch_vinted()
    changed = False

    for listing in listings:
        listing_id = str(listing.get("id", "")).strip()
        if not listing_id or listing_id in seen_ids:
            continue

        key = str(listing.get("key", "")).strip()
        evaluation = evaluate_listing(listing, comparables_by_key.get(key, []))

        if evaluation and evaluation["is_deal"]:
            if send_alert(format_alert_message(evaluation)):
                seen_ids.add(listing_id)
                changed = True
        else:
            seen_ids.add(listing_id)
            changed = True

    if changed:
        save_seen_listings(seen_ids)


def main() -> None:
    if not WEBHOOK_URL:
        raise RuntimeError("Brak zmiennej środowiskowej DISCORD_WEBHOOK_URL.")
    print(f"[INFO] Bot uruchomiony. Interwał: {LOOP_INTERVAL_SECONDS}s", flush=True)
    while True:
        try:
            run_once()
        except Exception as exc:
            print(f"[ERROR] Nieoczekiwany błąd: {exc}", flush=True)
        time.sleep(LOOP_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
