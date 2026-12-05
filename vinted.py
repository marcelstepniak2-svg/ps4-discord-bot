import statistics
import time
from typing import Any

import requests

BASE_URL = "https://www.vinted.pl"
API_URL = f"{BASE_URL}/api/v2/catalog/items"

# klucz gry -> zapytanie wyszukiwania na Vinted
# Klucz musi być unikalny, bo po nim liczona jest mediana cen.
SEARCHES: dict[str, str] = {
    "god_of_war_ps4": "god of war ps4",
    "bloodborne_ps4": "bloodborne ps4",
    "the_last_of_us_ps4": "the last of us ps4",
    "spider_man_ps4": "spider-man ps4",
}

PER_PAGE = 40          # ile ofert na jedno wyszukiwanie
MAX_PRICE = 80         # ignoruj oferty droższe niż tyle (PLN), None = bez limitu
MIN_COMPARABLES = 5    # minimum ofert, żeby mediana miała sens
PAUSE_BETWEEN = 3.0    # sekundy przerwy między zapytaniami (mniejsza szansa na blokadę)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "pl-PL,pl;q=0.9,en;q=0.8",
}


def _new_session() -> requests.Session:
    s = requests.Session()
    s.headers.update(HEADERS)
    # pierwsze wejście na stronę ustawia ciasteczka sesji potrzebne do API
    s.get(BASE_URL, timeout=15)
    return s


def _parse_price(raw: Any) -> float | None:
    try:
        if isinstance(raw, dict):
            return float(raw.get("amount"))
        return float(raw)
    except (TypeError, ValueError):
        return None


def _search(session: requests.Session, query: str) -> list[dict[str, Any]] | None:
    params = {
        "search_text": query,
        "order": "newest_first",
        "per_page": PER_PAGE,
        "page": 1,
    }
    if MAX_PRICE:
        params["price_to"] = MAX_PRICE

    r = session.get(API_URL, params=params, timeout=15)
    if r.status_code != 200:
        print(f"[WARN] Vinted zwrócił {r.status_code} dla '{query}'")
        return None
    try:
        return r.json().get("items", [])
    except ValueError:
        print(f"[WARN] Vinted zwrócił nie-JSON dla '{query}'")
        return None


def fetch_vinted() -> tuple[list[dict[str, Any]], dict[str, list[float]]]:
    """Zwraca (listings, comparables_by_key) w formacie oczekiwanym przez bot.py."""
    listings: list[dict[str, Any]] = []
    comparables: dict[str, list[float]] = {}

    try:
        session = _new_session()
    except requests.RequestException as exc:
        print(f"[ERROR] Nie udało się otworzyć sesji Vinted: {exc}")
        return listings, comparables

    for key, query in SEARCHES.items():
        try:
            items = _search(session, query)
            if items is None:
                # możliwe wygaśnięcie ciasteczek: odśwież sesję i spróbuj raz jeszcze
                session = _new_session()
                items = _search(session, query)
        except requests.RequestException as exc:
            print(f"[ERROR] Błąd sieci dla '{query}': {exc}")
            items = None

        if not items:
            time.sleep(PAUSE_BETWEEN)
            continue

        prices: list[float] = []
        for it in items:
            price = _parse_price(it.get("price"))
            if price is None or price <= 0:
                continue
            item_id = str(it.get("id", "")).strip()
            if not item_id:
                continue
            prices.append(price)
            listings.append(
                {
                    "id": item_id,
                    "key": key,
                    "title": str(it.get("title", "Bez tytułu")),
                    "price": price,
                    "currency": "PLN",
                    "url": it.get("url") or f"{BASE_URL}/items/{item_id}",
                }
            )

        if len(prices) >= MIN_COMPARABLES:
            comparables[key] = prices

        time.sleep(PAUSE_BETWEEN)

    print(f"[INFO] Vinted: {len(listings)} ofert, {len(comparables)} grup z medianą")
    return listings, comparables


if __name__ == "__main__":
    # szybki test z konsoli: python vinted.py
    ls, comps = fetch_vinted()
    for k, v in comps.items():
        print(k, "mediana:", statistics.median(v), "ofert:", len(v))
    for l in ls[:5]:
        print(l)
