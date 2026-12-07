import os
import time
from typing import Any

import requests

BASE_URL = "https://www.vinted.pl"
API_URL = "https://api.vinted.pl/svc-catalogue/items"  # od września 2026 (stary /api/v2/catalog/items zwraca 404)

# klucz gry -> zapytanie wyszukiwania na Vinted
# Klucz musi być unikalny, bo po nim liczona jest mediana cen.
SEARCHES: dict[str, str] = {
    "Gta_5_ps4": "Gta 5 ps4",
    "the_last_of_us_ps4": "the last of us ps4",
    "spider_man_ps4": "spider-man ps4",
    "Wiedźmin_3_ps4": "Wiedźmin 3 ps 4",
    "Red_dead_redemption_2_ps4":"Red dead redemption 2 ps4",
    "god_of_war_ragnarok_ps4": "god of war ragnarok ps4",
    "gry_ps4":"gry ps4",
    "Oryginalny_kontroler_ps4":"orginalny kontroler ps4",
    "gry_ps4_likwidacja_kolekcji":"gry ps4 likwidacja kolekcji",
    "Iphone_13_128":"Iphone 13 128gb",
    "iphone_12_128": "iphone 12 128gb",
    "iphone_12_black": "iphone 12 czarny",
    "iphone_12_blue": "iphone 12 niebieski",
    "iphone_12_white": "iphone 12 biały",
}

# Koszt dla kupującego = cena + ochrona kupujących + wysyłka.
# Jeśli Vinted poda w ofercie cenę łączną z ochroną (total_item_price), bot użyje jej.
# W przeciwnym razie ochrona liczona jest wzorem: stała + procent ceny (do dopasowania).
PROTECTION_FIXED = float(os.getenv("PROTECTION_FIXED", "0.70") or "0.70")
PROTECTION_RATE = float(os.getenv("PROTECTION_RATE", "0.05") or "0.05")
SHIPPING_COST = float(os.getenv("SHIPPING_COST", "9.0") or "9.0")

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


def _median(values: list[float]) -> float:
    v = sorted(values)
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def _new_session() -> requests.Session:
    s = requests.Session()
    s.headers.update(HEADERS)
    s.headers.update({"Origin": BASE_URL, "Referer": BASE_URL + "/"})
    # Strona główna wydaje anonimowy token w ciasteczku access_token_web.
    # Nowe API wymaga go w nagłówku Authorization (konto ani klucz nie są potrzebne).
    s.head(BASE_URL, timeout=15)
    token = s.cookies.get("access_token_web")
    if not token:
        s.get(BASE_URL, timeout=15)
        token = s.cookies.get("access_token_web")
    if token:
        s.headers["Authorization"] = f"Bearer {token}"
    else:
        print("[WARN] Vinted nie wydał tokenu (access_token_web).")
    return s


def _parse_price(raw: Any) -> float | None:
    try:
        if isinstance(raw, dict):
            raw = raw.get("amount", raw.get("value"))
        if isinstance(raw, str):
            cleaned = "".join(ch for ch in raw if ch.isdigit() or ch in ",.").replace(",", ".")
            return float(cleaned)
        return float(raw)
    except (TypeError, ValueError):
        return None


_warned_fallback = False


def _price_with_protection(it: dict[str, Any], price: float) -> float:
    """Dolna cena z aplikacji (z ochroną kupujących). Najpierw bierzemy ją prosto z Vinted."""
    global _warned_fallback
    for field in ("total_item_price", "total_price"):
        val = _parse_price(it.get(field))
        if val is not None and val >= price:
            return val
    fee = _parse_price(it.get("service_fee"))
    if fee is not None and fee > 0:
        return price + fee
    if not _warned_fallback:
        _warned_fallback = True
        print(f"[WARN] Vinted nie podał ceny z ochroną, liczę wzorem. Pola oferty: {sorted(it.keys())}")
    return price + PROTECTION_FIXED + price * PROTECTION_RATE


_debug_done = False


def _full_url(raw: Any, item_id: str) -> str:
    if isinstance(raw, str) and raw.startswith("http"):
        return raw
    if isinstance(raw, str) and raw.startswith("/"):
        return BASE_URL + raw
    return f"{BASE_URL}/items/{item_id}"


def _search(session: requests.Session, query: str) -> list[dict[str, Any]] | None:
    global _debug_done
    params: dict[str, Any] = {
        "search_text": query,
        "order": "newest_first",
        "per_page": PER_PAGE,
        "page": 1,
    }
    if MAX_PRICE:
        params["price_to"] = MAX_PRICE
    # nowe API odrzuca puste parametry (400), więc nic pustego nie wysyłamy
    params = {k: v for k, v in params.items() if v not in (None, "")}

    r = session.get(API_URL, params=params, timeout=15)
    if r.status_code in (401, 403):
        print(f"[WARN] Vinted zwrócił {r.status_code} dla '{query}' (token?)")
        return None
    if r.status_code != 200:
        print(f"[WARN] Vinted zwrócił {r.status_code} dla '{query}': {r.text[:150]!r}")
        return []
    try:
        data = r.json()
    except ValueError:
        print(f"[WARN] Vinted zwrócił nie-JSON dla '{query}'")
        return []
    items = data.get("items") if isinstance(data, dict) else None
    if items is None and isinstance(data, dict):
        items = data.get("data") or data.get("results")
    if not _debug_done:
        _debug_done = True
        keys = sorted(data.keys()) if isinstance(data, dict) else type(data).__name__
        print(f"[DEBUG] Klucze odpowiedzi: {keys}")
        if items:
            print(f"[DEBUG] Pola pierwszej oferty: {sorted(items[0].keys())}")
            print(f"[DEBUG] Pierwsza oferta (skrót): {str(items[0])[:400]}")
    return items or []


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
            if price is None:
                price = _parse_price(it.get("price_numeric"))
            if price is None or price <= 0:
                continue
            item_id = str(it.get("id", "")).strip()
            if not item_id:
                continue
            with_protection = _price_with_protection(it, price)
            total_cost = round(with_protection + SHIPPING_COST, 2)
            prices.append(total_cost)
            listings.append(
                {
                    "id": item_id,
                    "key": key,
                    "title": str(it.get("title", "Bez tytułu")),
                    "price": price,
                    "total_cost": total_cost,
                    "currency": "PLN",
                    "url": _full_url(it.get("url") or it.get("path"), item_id),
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
        print(k, "mediana:", _median(v), "ofert:", len(v))
    for l in ls[:5]:
        print(l)
