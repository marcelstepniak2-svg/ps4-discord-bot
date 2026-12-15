import json
import os
import random
import re
import threading
import time
from typing import Any

import requests

from vinted import (
    fetch_closed, fetch_shipping, fetch_vinted, item_description, lookup_prices, seller_currency, shipping_note,
)

WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
ALERT_CHANNEL_ID = os.getenv("ALERT_CHANNEL_ID", "").strip()
FRIEND_CHANNEL_ID = (os.getenv("FRIEND_CHANNEL_ID", "") or "1579849660699508833").strip()

USE_BOT = bool(DISCORD_TOKEN and ALERT_CHANNEL_ID)
DISCORD_API = "https://discord.com/api/v10"
COMMAND_POLL_SECONDS = float(os.getenv("COMMAND_POLL_SECONDS", "3") or "3")
GATEWAY_URL = os.getenv("GATEWAY_URL", "wss://gateway.discord.gg/?v=10&encoding=json")
LOOP_INTERVAL_SECONDS = int(os.getenv("LOOP_INTERVAL_SECONDS", "60") or "60")
MIN_DISCOUNT_RATIO = float(os.getenv("MIN_DISCOUNT_RATIO", "0.30") or "0.30")
MIN_PROFIT = float(os.getenv("MIN_PROFIT", "15") or "15")
SHIPPING_MIN = float(os.getenv("SHIPPING_MIN", "5") or "5")
SHIPPING_ASSUMED = float(os.getenv("SHIPPING_ASSUMED", "15") or "15")
MAX_DETAIL_PER_RUN = int(os.getenv("MAX_DETAIL_PER_RUN", "8") or "8")
DETAIL_PAUSE = float(os.getenv("DETAIL_PAUSE", "2") or "2")
# Cena rynkowa = dolny percentyl cen ofert (nie mediana): sprzedaje się to, co tanie,
# a ceny wywoławcze są zwykle zawyżone. 0.25 = cena, poniżej której jest 25% ofert. 0.5 = zwykła mediana.
MARKET_PERCENTILE = float(os.getenv("MARKET_PERCENTILE", "0.25") or "0.25")
MIN_COMPS = int(os.getenv("MIN_COMPS", "5") or "5")  # min. liczba ofert do porównania, inaczej nie oceniamy
# Kanał kolegi: luźniejsze progi, żeby łapać "perełki" (zmienisz zmiennymi środowiskowymi FRIEND_*)
FRIEND_MIN_COMPS = int(os.getenv("FRIEND_MIN_COMPS", "3") or "3")
FRIEND_MIN_PROFIT = float(os.getenv("FRIEND_MIN_PROFIT", "10") or "10")
FRIEND_MIN_DISCOUNT = float(os.getenv("FRIEND_MIN_DISCOUNT", "0.25") or "0.25")
FRIEND_PERCENTILE = float(os.getenv("FRIEND_PERCENTILE", "0.35") or "0.35")
# Wysyłka zakładana dla konsol, gdy nie uda się jej odczytać (konsola jest cięższa niż gra).
SHIPPING_ASSUMED_CAP = float(os.getenv("SHIPPING_ASSUMED_CAP", "20") or "20")
# Ogólne wyszukiwania (różne gry naraz): mediana całej grupy nic nie mówi, liczy się tylko grupa po tytule.
GENERIC_KEYS = {
    "gry_ps4", "gry_ps4_likwidacja_kolekcji",
    "friend_xbox_one_series_gry", "friend_xbox_gry_2", "friend_xbox_gry_series_x",
}

# Szybka reakcja: przeglądy tylko najnowszych ofert (1 strona), co FULL_SWEEP_EVERY-ty przegląd pełny (2 strony).
FULL_SWEEP_EVERY = int(os.getenv("FULL_SWEEP_EVERY", "10") or "10")
# Historia cen: bot pamięta oferty z ostatnich dni, więc cena rynkowa opiera się na setkach ofert, nie na jednym przeglądzie.
HISTORY_DAYS = int(os.getenv("HISTORY_DAYS", "14") or "14")
HISTORY_MAX_PER_GROUP = int(os.getenv("HISTORY_MAX", "300") or "300")
HISTORY_SAVE_EVERY = int(os.getenv("HISTORY_SAVE_EVERY", "600") or "600")  # rzadki zapis, żeby nie męczyć pamięci flash
# Opis ogłoszenia: poważne wady (uszkodzone, nie działa, na części...) = pomijamy ofertę. 0 = tylko ostrzegaj.
DESC_BLOCK = os.getenv("DESC_BLOCK", "1") not in ("0", "")

# Ceny SPRZEDAŻY: bot śledzi nowe oferty i po SOLD_CHECK_AGE_H godzinach sprawdza, czy zniknęły (is_closed).
# Cena oferty, która zniknęła tak szybko, to cena, po której rzeczy naprawdę schodzą.
SOLD_CHECK_AGE_H = float(os.getenv("SOLD_CHECK_AGE_H", "24") or "24")
SOLD_MAX_AGE_H = float(os.getenv("SOLD_MAX_AGE_H", "96") or "96")   # starsze oferty pomijamy (nie wiadomo, kiedy zniknęły)
SOLD_CHECK_EVERY = int(os.getenv("SOLD_CHECK_EVERY", "3") or "3")   # co ile przeglądów sprawdzić ofertę (strona ma 1,5 MB)
SOLD_CHECKS_PER_RUN = int(os.getenv("SOLD_CHECKS_PER_RUN", "1") or "1")
SOLD_MIN_SAMPLES = int(os.getenv("SOLD_MIN_SAMPLES", "5") or "5")   # tyle sprzedanych ofert potrzeba, by ufać cenie sprzedaży
FRIEND_SOLD_MIN = int(os.getenv("FRIEND_SOLD_MIN", "3") or "3")
SOLD_KEEP_DAYS = int(os.getenv("SOLD_KEEP_DAYS", "21") or "21")

# Wycena na żądanie: gdy nowa oferta nie ma porównań (rzadka gra), bot sam wyszukuje tę grę na Vinted
# i bierze ceny jej ofert. Ograniczenia chronią przed blokadą: max zapytań na przegląd i pamięć na kilka godzin.
MAX_LOOKUPS_PER_RUN = int(os.getenv("MAX_LOOKUPS_PER_RUN", "6") or "6")
LOOKUP_TTL_H = float(os.getenv("LOOKUP_TTL_H", "12") or "12")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SEEN_LISTINGS_FILE = os.path.join(BASE_DIR, "seen_listings.json")
SEEN_FRIEND_FILE = os.path.join(BASE_DIR, "seen_friend.json")
HISTORY_FILE = os.path.join(BASE_DIR, "history.json")
TRACK_FILE = os.path.join(BASE_DIR, "tracked.json")


def _median(values: list[float]) -> float:
    v = sorted(values)
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def _percentile(values: list[float], q: float) -> float:
    v = sorted(values)
    n = len(v)
    if n == 1:
        return v[0]
    pos = (n - 1) * min(max(q, 0.0), 1.0)
    lo = int(pos)
    hi = min(lo + 1, n - 1)
    return v[lo] + (v[hi] - v[lo]) * (pos - lo)


def _market_price(values: list[float], q: float | None = None) -> float:
    return _percentile(values, MARKET_PERCENTILE if q is None else q)


_history: dict[str, dict[str, list[float]]] | None = None
_history_dirty = False
_history_saved_at = 0.0


def _load_history() -> dict[str, dict[str, list[float]]]:
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def _history_groups(listing: dict[str, Any]) -> list[str]:
    groups = []
    tkey = str(listing.get("tkey", "")).strip()
    if tkey:
        groups.append(f"title:{tkey}")
    key = str(listing.get("key", "")).strip()
    if key:
        groups.append(key)
    return groups


def update_history(listings: list[dict[str, Any]]) -> None:
    """Dopisuje obejrzane oferty do historii (id -> [kiedy pierwszy raz widziana, cena]) i czyści stare."""
    global _history, _history_dirty, _history_saved_at
    if _history is None:
        _history = _load_history()
    now = time.time()
    for l in listings:
        pid = str(l.get("id", "")).strip()
        try:
            price = float(l["price"])
        except (KeyError, TypeError, ValueError):
            continue
        if not pid:
            continue
        for g in _history_groups(l):
            ent = _history.setdefault(g, {})
            old = ent.get(pid)
            if old is None or old[1] != price:
                ent[pid] = [old[0] if old else now, price]
                _history_dirty = True
    cutoff = now - HISTORY_DAYS * 86400
    for g in list(_history):
        ent = _history[g]
        for pid in [i for i, (ts, _p) in ent.items() if ts < cutoff]:
            del ent[pid]
            _history_dirty = True
        if len(ent) > HISTORY_MAX_PER_GROUP:
            newest = sorted(ent.items(), key=lambda kv: kv[1][0], reverse=True)[:HISTORY_MAX_PER_GROUP]
            _history[g] = dict(newest)
            _history_dirty = True
        if not _history[g]:
            del _history[g]
    if _history_dirty and now - _history_saved_at >= HISTORY_SAVE_EVERY:
        try:
            with open(HISTORY_FILE, "w", encoding="utf-8") as f:
                json.dump(_history, f, ensure_ascii=False)
            _history_saved_at = now
            _history_dirty = False
        except OSError as exc:
            print(f"[WARN] Nie udało się zapisać historii: {exc}")


_tracked: dict[str, dict[str, Any]] | None = None
_tracked_dirty = False
_tracked_saved_at = 0.0


def _load_tracked() -> dict[str, dict[str, Any]]:
    try:
        with open(TRACK_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def track_new(listings: list[dict[str, Any]]) -> None:
    """Zapisuje każdą nową ofertę (kiedy ją zobaczyliśmy i za ile), żeby później sprawdzić, czy się sprzedała."""
    global _tracked, _tracked_dirty
    if _tracked is None:
        _tracked = _load_tracked()
    now = time.time()
    for l in listings:
        pid = str(l.get("id", "")).strip()
        if not pid or pid in _tracked:
            continue
        try:
            price = float(l["price"])
        except (KeyError, TypeError, ValueError):
            continue
        tkey = str(l.get("tkey", "")).strip()
        key = str(l.get("key", "")).strip()
        groups = [f"title:{tkey}" if tkey else None, key if key and key not in GENERIC_KEYS else None]
        if not any(groups):
            continue
        _tracked[pid] = {"t": now, "p": price, "g": groups, "c": None, "n": 0}
        _tracked_dirty = True
    cutoff = now - SOLD_KEEP_DAYS * 86400
    for pid in [i for i, e in _tracked.items() if e["t"] < cutoff]:
        del _tracked[pid]
        _tracked_dirty = True


def _save_tracked(now: float) -> None:
    global _tracked_dirty, _tracked_saved_at
    if _tracked is not None and _tracked_dirty and now - _tracked_saved_at >= HISTORY_SAVE_EVERY:
        try:
            with open(TRACK_FILE, "w", encoding="utf-8") as f:
                json.dump(_tracked, f, ensure_ascii=False)
            _tracked_saved_at = now
            _tracked_dirty = False
        except OSError as exc:
            print(f"[WARN] Nie udało się zapisać śledzonych ofert: {exc}")


def _closed_counts() -> dict[str, int]:
    counts: dict[str, int] = {}
    for e in (_tracked or {}).values():
        if e.get("c") == "closed":
            for g in e["g"]:
                if g:
                    counts[g] = counts.get(g, 0) + 1
    return counts


def check_sold_batch() -> int:
    """Sprawdza kilka ofert, które mają już SOLD_CHECK_AGE_H godzin: czy są zamknięte (sprzedane)."""
    global _tracked_dirty
    if not _tracked:
        return 0
    now = time.time()
    counts = _closed_counts()
    candidates = []
    for pid, e in _tracked.items():
        if e.get("c") is not None:
            continue
        age_h = (now - e["t"]) / 3600
        if age_h > SOLD_MAX_AGE_H:
            e["c"] = "late"  # za stara, nie wiemy, kiedy zniknęła
            _tracked_dirty = True
        elif age_h >= SOLD_CHECK_AGE_H:
            need = min((counts.get(g, 0) for g in e["g"] if g), default=0)
            candidates.append((need, e["t"], pid))
    candidates.sort()  # najpierw grupy, w których mamy najmniej sprzedanych próbek, potem najstarsze
    done = 0
    for _need, _t, pid in candidates[:SOLD_CHECKS_PER_RUN]:
        e = _tracked[pid]
        state = fetch_closed(pid)
        if state is None:
            e["n"] = e.get("n", 0) + 1
            if e["n"] >= 3:
                e["c"] = "unknown"
        else:
            e["c"] = state
            e["h"] = round((now - e["t"]) / 3600, 1)
        _tracked_dirty = True
        done += 1
        time.sleep(DETAIL_PAUSE)
    _save_tracked(now)
    return done


def sold_index() -> dict[str, list[float]]:
    """Grupa -> ceny ofert, które zniknęły (sprzedane) w ciągu SOLD_MAX_AGE_H godzin od wystawienia."""
    idx: dict[str, list[float]] = {}
    for e in (_tracked or {}).values():
        if e.get("c") == "closed" and float(e.get("h", 999)) <= SOLD_MAX_AGE_H:
            for g in e["g"]:
                if g:
                    idx.setdefault(g, []).append(float(e["p"]))
    return idx


def pick_sold(listing: dict[str, Any], index: dict[str, list[float]], min_needed: int) -> list[float]:
    tkey = str(listing.get("tkey", "")).strip()
    key = str(listing.get("key", "")).strip()
    if tkey and len(index.get(f"title:{tkey}", [])) >= min_needed:
        return index[f"title:{tkey}"]
    if key and key not in GENERIC_KEYS and len(index.get(key, [])) >= min_needed:
        return index[key]
    return []


_lookup_done: dict[str, float] = {}


def _lookup_query(tkey: str, key: str) -> str:
    platform = "xbox" if "xbox" in key else ("ps4" if "ps4" in key else "")
    return f"{tkey} {platform}".strip()


def lookup_and_store(tkey: str, key: str, exclude_id: str) -> int:
    """Szuka tej gry na Vinted i dopisuje znalezione ceny do historii. Zwraca liczbę znalezionych ofert."""
    global _history, _history_dirty
    _lookup_done[tkey] = time.time()
    found = lookup_prices(_lookup_query(tkey, key), tkey, exclude_id)
    if _history is None:
        _history = _load_history()
    ent = _history.setdefault(f"title:{tkey}", {})
    now = time.time()
    for iid, price in found:
        if iid not in ent:
            ent[iid] = [now, price]
            _history_dirty = True
    return len(found)


def _lookup_allowed(tkey: str) -> bool:
    last = _lookup_done.get(tkey)
    return last is None or time.time() - last > LOOKUP_TTL_H * 3600


def _history_prices(group: str) -> list[float]:
    return [float(p) for _ts, p in (_history or {}).get(group, {}).values()]


def pick_comps(listing: dict[str, Any], comparables_by_key: dict[str, list[float]], min_needed: int) -> list[float]:
    """Porównania: najpierw historia ofert o tym samym tytule, potem historia całego wyszukiwania,
    na końcu bieżący przegląd. Ogólne wyszukiwania (różne gry naraz) nie mają wspólnej ceny."""
    tkey = str(listing.get("tkey", "")).strip()
    key = str(listing.get("key", "")).strip()
    if tkey:
        p = _history_prices(f"title:{tkey}")
        if len(p) >= min_needed:
            return p
    if key and key not in GENERIC_KEYS:
        p = _history_prices(key)
        if len(p) >= min_needed:
            return p
    if tkey and f"title:{tkey}" in comparables_by_key:
        return comparables_by_key[f"title:{tkey}"]
    if key and key not in GENERIC_KEYS:
        return comparables_by_key.get(key, [])
    return []


# --- analiza opisu ogłoszenia (słowa kluczowe, bez AI: to wskazówki, nie pewniki) ---
_DPL = str.maketrans("ąćęłńóśźż", "acelnoszz")
_NEGATION_TAIL = re.compile(r"(?:bez|brak|nie ma|zero|zadnych|zadnego|zadnej)\s+(?:\w+\s+)?$")
DESC_SEVERE = [
    "uszkodz", "nie dziala", "niedziala", "zepsut", "na czesci", "blokada", "kod wykorzystany", "kod uzyty",
    "kod zuzyty", "nie czyta", "nie wlacza", "nie laduje", "pekniet", "atrapa", "samo pudelko",
    "tylko pudelko", "tylko okladk", "sama okladk", "puste pudelko", "bez plyty", "brak plyty",
]
DESC_WARN = [
    "rysy", "rysa", "porysowan", "zarysow", "wytart", "zolkn", "luz", "dryf", "brak okladki", "bez okladki",
    "bez pudelka", "brak pudelka", "bez instrukcji", "brak instrukcji", "kod cyfrowy", "wersja cyfrowa", "pekni",
]
DESC_GOOD = [
    "pilnie", "pilna sprzedaz", "szybka sprzedaz", "likwidacja", "wyprzedaz", "negocjac", "zafoliowan",
    "stan idealny", "jak nowa", "jak nowy", "kompletn", "gwarancja", "bez rys",
]
DESC_SWAP = ["wymian", "zamian", "zamien"]
DESC_CLEAN = ["do wyczyszczenia", "do czyszczenia", "wymaga czyszczenia", "brudn", "zabrudz", "kurz", "do umycia"]


def _mentioned(text: str, stem: str) -> bool:
    for m in re.finditer(re.escape(stem), text):
        if not _NEGATION_TAIL.search(text[max(0, m.start() - 30): m.start()]):
            return True
    return False


def analyze_description(desc: str) -> dict[str, Any]:
    t = re.sub(r"\s+", " ", (desc or "").lower().translate(_DPL))
    return {
        "severe": [s for s in DESC_SEVERE if _mentioned(t, s)],
        "warn": [s for s in DESC_WARN if _mentioned(t, s)],
        "good": [s for s in DESC_GOOD if _mentioned(t, s)],
        "swap": any(_mentioned(t, s) for s in DESC_SWAP),
        "clean": any(_mentioned(t, s) for s in DESC_CLEAN),
        "excerpt": re.sub(r"\s+", " ", (desc or "")).strip()[:200],
    }


def describe_analysis(a: dict[str, Any]) -> list[str]:
    lines = []
    parts = []
    if a["good"]:
        parts.append("plusy: " + ", ".join(a["good"]))
    if a["warn"]:
        parts.append("uwagi: " + ", ".join(a["warn"]))
    if a["swap"]:
        parts.append("wspomina wymianę")
    if a["clean"]:
        parts.append("do wyczyszczenia (można odsprzedać drożej po czyszczeniu)")
    if parts:
        lines.append("📝 Opis: " + " | ".join(parts))
    if a["excerpt"]:
        lines.append(f"💬 „{a['excerpt']}\u201d")
    return lines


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


def evaluate_listing(
    listing: dict[str, Any],
    comparables: list[float],
    shipping: float | None = None,
    shipping_exact: bool = False,
    sold: list[float] | None = None,
) -> dict[str, Any] | None:
    """Zysk = cena rynkowa minus to, co płacisz (cena + ochrona + wysyłka). Cena rynkowa to mediana cen ofert,
    które faktycznie zniknęły (sprzedane); gdy takich próbek brak: dolny percentyl cen ofert."""
    is_friend = listing.get("target") == "friend"
    use_sold = bool(sold) and len(sold) >= (FRIEND_SOLD_MIN if is_friend else SOLD_MIN_SAMPLES)
    if not use_sold and len(comparables) < (FRIEND_MIN_COMPS if is_friend else MIN_COMPS):
        return None
    try:
        offer_price = float(listing["price"])
    except (KeyError, ValueError, TypeError):
        return None
    if offer_price <= 0:
        return None

    if use_sold:
        market = float(_median(sold))
    else:
        market = float(_market_price(comparables, FRIEND_PERCENTILE if is_friend else MARKET_PERCENTILE))
    if market <= 0:
        return None

    protected = float(listing.get("protected") or offer_price)
    ship = SHIPPING_MIN if shipping is None else float(shipping)
    total_cost = protected + ship
    profit = market - total_cost
    discount_ratio = (market - offer_price) / market
    min_discount = FRIEND_MIN_DISCOUNT if is_friend else MIN_DISCOUNT_RATIO
    min_profit = FRIEND_MIN_PROFIT if is_friend else MIN_PROFIT
    is_deal = discount_ratio >= min_discount and profit >= min_profit

    return {
        "id": str(listing.get("id", "")),
        "title": str(listing.get("title", "Bez tytułu")),
        "offer_price": offer_price,
        "protected": protected,
        "shipping": ship,
        "shipping_exact": bool(shipping_exact),
        "total_cost": total_cost,
        "currency": str(listing.get("currency", "PLN")),
        "median_price": market,  # nazwa pola zostaje, ale to cena rynkowa
        "real_median": float(_median(comparables)) if comparables else 0.0,
        "market_source": "sprzedane" if use_sold else "oferty",
        "n_sold": len(sold) if use_sold else 0,
        "n_comps": len(comparables),
        "cheapest": sorted(comparables)[:4],
        "profit": profit,
        "min_discount": min_discount,
        "discount_ratio": discount_ratio,
        "url": str(listing.get("url", "")),
        "is_deal": is_deal,
    }


def evaluate_cap(
    listing: dict[str, Any],
    shipping: float | None = None,
    shipping_exact: bool = False,
) -> dict[str, Any]:
    """Tryb limitu (np. Xbox One S do 220 zł z dostawą): okazja, gdy cena + ochrona + wysyłka mieści się w limicie."""
    price = float(listing.get("price") or 0)
    protected = float(listing.get("protected") or price)
    ship = SHIPPING_MIN if shipping is None else float(shipping)
    total = protected + ship
    cap = float(listing["max_total"])
    return {
        "id": str(listing.get("id", "")),
        "title": str(listing.get("title", "Bez tytułu")),
        "offer_price": price,
        "protected": protected,
        "shipping": ship,
        "shipping_exact": bool(shipping_exact),
        "total_cost": total,
        "currency": str(listing.get("currency", "PLN")),
        "url": str(listing.get("url", "")),
        "cap_mode": True,
        "max_total": cap,
        "is_deal": price > 0 and total <= cap,
    }


def format_alert_message(eval_data: dict[str, Any]) -> str:
    cur = eval_data["currency"]
    ship_txt = (
        f"{eval_data['shipping']:.2f} {cur}"
        if eval_data["shipping_exact"]
        else f"{eval_data['shipping']:.2f} {cur} (ZAŁOŻONA, nie udało się odczytać)"
    )
    breakdown = (
        f"oferta {eval_data['offer_price']:.2f} + ochrona {eval_data['protected'] - eval_data['offer_price']:.2f}"
        f" + wysyłka {ship_txt}"
    )
    warnings = []
    if eval_data.get("ship_note"):
        warnings.append(eval_data["ship_note"])
    ccy = eval_data.get("seller_ccy")
    if ccy and ccy != "PLN":
        warnings.append(f"sprzedawca zza granicy (oferta w {ccy}), wysyłka może być droższa")

    if eval_data.get("cap_mode"):
        left = eval_data["max_total"] - eval_data["total_cost"]
        lines = [
            f"🟢 **OKAZJA W LIMICIE:** {eval_data['title']}",
            f"💰 Razem z dostawą: **{eval_data['total_cost']:.2f} {cur}** "
            f"(limit do {eval_data['max_total']:.0f} {cur}, zostaje {left:.2f} {cur})",
            f"🧾 {breakdown}",
        ]
    else:
        if eval_data.get("market_source") == "sprzedane":
            source = f"mediana {eval_data['n_sold']} ofert, które zniknęły po wystawieniu (sprzedane)"
        else:
            source = "dolny percentyl cen ofert (jeszcze brak danych o sprzedaży)"
        lines = [
            f"🟢 **OKAZJA:** {eval_data['title']}",
            f"💰 Płacisz razem: **{eval_data['total_cost']:.2f} {cur}**",
            f"🧾 {breakdown}",
            f"📈 Sprzedasz za ok. **{eval_data['median_price']:.2f} {cur}** → zysk ok. **{eval_data['profit']:.2f} {cur}** "
            f"({eval_data['discount_ratio'] * 100:.0f}% taniej niż rynek)",
            f"ℹ️ Skąd cena: {source}",
        ]
        if eval_data["n_comps"]:
            lines.append(
                f"🔎 Teraz wystawione: {eval_data['n_comps']}, najtańsze: "
                + ", ".join(f"{x:.0f}" for x in eval_data["cheapest"])
                + f" | mediana ofert: {eval_data['real_median']:.0f}"
            )
    for w in warnings:
        lines.append(f"⚠️ {w}")
    if eval_data.get("desc"):
        lines.extend(describe_analysis(eval_data["desc"]))
    if eval_data["url"]:
        lines.append(f"🔗 {eval_data['url']}")
    return "\n".join(lines)


LAST_RUN: dict = {}


def _bot_headers() -> dict[str, str]:
    return {
        "Authorization": f"Bot {DISCORD_TOKEN}",
        "User-Agent": "DiscordBot (ps4-vinted-bot, 1.0)",
    }


def send_alert(text: str, channel_id: str | None = None) -> bool:
    target_channel = (channel_id or ALERT_CHANNEL_ID).strip()
    try:
        if USE_BOT and target_channel:
            r = requests.post(
                f"{DISCORD_API}/channels/{target_channel}/messages",
                headers=_bot_headers(), json={"content": text}, timeout=15,
            )
            if r.status_code == 429:
                time.sleep(float(r.json().get("retry_after", 2)) + 0.5)
                r = requests.post(
                    f"{DISCORD_API}/channels/{target_channel}/messages",
                    headers=_bot_headers(), json={"content": text}, timeout=15,
                )
            ok = r.status_code in (200, 201)
        elif WEBHOOK_URL and not channel_id:
            r = requests.post(WEBHOOK_URL, json={"content": text}, timeout=15)
            ok = r.status_code in (200, 204)
        else:
            return False
        if ok:
            return True
        print(f"[ERROR] Discord zwrócił {r.status_code}: {r.text[:200]}")
    except requests.RequestException as exc:
        print(f"[ERROR] Błąd wysyłania na Discorda: {exc}")
    return False


_FATAL_CLOSE_CODES = {4004, 4010, 4011, 4012, 4013, 4014}


def _gateway_thread() -> None:
    """Utrzymuje status "online" bota. Loguje powód każdego zerwania połączenia z Discordem."""
    import asyncio
    try:
        import aiohttp
    except ImportError:
        print("[WARN] Brak aiohttp: bot będzie wysyłał alerty, ale zostanie szary (offline).")
        return

    def stamp() -> str:
        return time.strftime("%H:%M:%S")

    async def run() -> None:
        backoff = 5
        while True:
            hb_task = None
            fatal = False
            why = ""
            started = time.time()
            close_code = None
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.ws_connect(GATEWAY_URL) as ws:
                        state = {"seq": None, "ack": time.time()}

                        async def heartbeat(interval_ms: float) -> None:
                            interval = interval_ms / 1000
                            await asyncio.sleep(interval * random.random())
                            while True:
                                if time.time() - state["ack"] > interval * 2.5:
                                    print(f"[WARN] {stamp()} Discord nie odpowiada na heartbeat: łączę ponownie.", flush=True)
                                    await ws.close(code=4000)
                                    return
                                await ws.send_json({"op": 1, "d": state["seq"]})
                                await asyncio.sleep(interval)

                        async for msg in ws:
                            if msg.type != aiohttp.WSMsgType.TEXT:
                                why = f"ramka zamykająca: {getattr(msg, 'data', '')} {getattr(msg, 'extra', '')}".strip()
                                break
                            data = json.loads(msg.data)
                            if data.get("s") is not None:
                                state["seq"] = data["s"]
                            op = data.get("op")
                            if op == 10:
                                state["ack"] = time.time()
                                hb_task = asyncio.create_task(heartbeat(data["d"]["heartbeat_interval"]))
                                await ws.send_json({
                                    "op": 2,
                                    "d": {
                                        "token": DISCORD_TOKEN,
                                        "intents": 0,
                                        "properties": {"os": "linux", "browser": "ps4-vinted", "device": "ps4-vinted"},
                                        "presence": {
                                            "status": "online",
                                            "afk": False,
                                            "activities": [{"name": "okazje na Vinted", "type": 3}],
                                        },
                                    },
                                })
                            elif op == 11:
                                state["ack"] = time.time()
                            elif op == 1:
                                await ws.send_json({"op": 1, "d": state["seq"]})
                            elif op == 7:
                                why = "Discord poprosił o ponowne połączenie (op 7)"
                                break
                            elif op == 9:
                                why = "Discord unieważnił sesję (op 9)"
                                break
                            elif op == 0 and data.get("t") == "READY":
                                print(f"[INFO] {stamp()} Bot jest online na Discordzie.", flush=True)
                        close_code = ws.close_code
                        if close_code in _FATAL_CLOSE_CODES:
                            print(f"[ERROR] Discord odrzucił logowanie bota (kod {close_code}). Sprawdź DISCORD_TOKEN.")
                            fatal = True
            except Exception as exc:
                why = f"wyjątek: {exc!r}"
            finally:
                if hb_task:
                    hb_task.cancel()
            lasted = int(time.time() - started)
            print(
                f"[WARN] {stamp()} Połączenie z Discordem zakończone po {lasted} s: "
                f"{why or 'brak powodu'} (kod {close_code}).",
                flush=True,
            )
            if fatal:
                return
            # krótkie połączenia = problem: czekamy coraz dłużej (chroni też limit logowań Discorda)
            backoff = 5 if lasted >= 120 else min(max(backoff * 2, 10), 300)
            await asyncio.sleep(backoff)

    asyncio.run(run())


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
    if r.status_code == 429:  # limit zapytań Discorda: poczekaj, o ile prosi
        try:
            time.sleep(float(r.json().get("retry_after", 2)) + 0.5)
        except (ValueError, TypeError):
            time.sleep(3)
        return
    if r.status_code != 200:
        print(f"[WARN] Nie mogę czytać kanału ({r.status_code}): {r.text[:150]}")
        return
    msgs = sorted(r.json(), key=lambda m: int(m["id"]))
    if not msgs:
        return
    first_poll = _last_msg_id is None
    _last_msg_id = msgs[-1]["id"]
    if first_poll:
        return
    for m in msgs:
        if m.get("author", {}).get("bot"):
            continue
        content = (m.get("content") or "").strip().lower()
        if not content and not _warned_content:
            _warned_content = True
            print("[WARN] Treść wiadomości jest pusta: włącz Message Content Intent w Discord Developer Portal.")
        if content == "!status":
            send_alert(
                "✅ **Bot działa**\n"
                f"⏱ Ostatni przegląd: {LAST_RUN.get('time', 'jeszcze nie było')} (co {LOOP_INTERVAL_SECONDS} s), "
                f"pasujących ofert: {LAST_RUN.get('offers', 0)}\n"
                f"🧠 Pamięć: zapamiętane {LAST_RUN.get('seen', 0)}, śledzone {LAST_RUN.get('tracked', 0)}, "
                f"próbki sprzedaży {LAST_RUN.get('sold_samples', 0)}",
                channel_id=ALERT_CHANNEL_ID,
            )


def _command_loop() -> None:
    """Osobny wątek: komendy (!status) są obsługiwane od razu, nawet gdy trwa długi przegląd Vinted."""
    while True:
        try:
            poll_commands()
        except Exception as exc:
            print(f"[ERROR] Błąd odczytu komend: {exc}", flush=True)
        time.sleep(COMMAND_POLL_SECONDS)


_sweep_no = 0  # licznik przeglądów (pierwszy i co FULL_SWEEP_EVERY-ty jest pełny)


def run_once() -> None:
    global _sweep_no
    seen_main = load_seen_listings(SEEN_LISTINGS_FILE)
    seen_friend = load_seen_listings(SEEN_FRIEND_FILE)
    fast = _sweep_no % max(1, FULL_SWEEP_EVERY) != 0  # pierwszy przegląd i co N-ty: pełny
    _sweep_no += 1
    listings, comparables_by_key = fetch_vinted(fast=fast)
    update_history(listings)
    track_new(listings)
    if _sweep_no % max(1, SOLD_CHECK_EVERY) == 0:
        check_sold_batch()
    sold_idx = sold_index()

    main_offers = [l for l in listings if l.get("target") != "friend"]
    LAST_RUN.update({"time": time.strftime("%H:%M:%S"), "offers": len(main_offers), "seen": len(seen_main)})

    changed = {"main": False, "friend": False}
    lookups_used = 0
    nocomp: dict[str, int] = {}
    nocomp_examples: list[str] = []
    details_used = 0
    stats = {"nowe": 0, "bez porównań": 0, "za mała zniżka": 0, "za mały zysk": 0,
             "ponad limit": 0, "sprawdzono wysyłkę": 0, "wada w opisie": 0, "wyceny na żądanie": 0, "alerty": 0}

    for listing in listings:
        listing_id = str(listing.get("id", "")).strip()
        sig = str(listing.get("sig", "")).strip()
        if not listing_id:
            continue

        is_friend = listing.get("target") == "friend"
        if is_friend and not FRIEND_CHANNEL_ID:
            continue
        side = "friend" if is_friend else "main"

        seen_set = seen_friend if is_friend else seen_main
        if listing_id in seen_set or (sig and sig in seen_set):
            continue

        def mark_seen() -> None:
            seen_set.update({listing_id, sig} - {""})
            changed[side] = True

        comps = pick_comps(listing, comparables_by_key, FRIEND_MIN_COMPS if is_friend else MIN_COMPS)
        sold = pick_sold(listing, sold_idx, FRIEND_SOLD_MIN if is_friend else SOLD_MIN_SAMPLES)

        target_channel = FRIEND_CHANNEL_ID if is_friend else ALERT_CHANNEL_ID
        stats["nowe"] += 1
        cap_mode = bool(listing.get("max_total"))

        # Etap 1: szybka ocena z optymistyczną wysyłką (bez wchodzenia na stronę ogłoszenia)
        if cap_mode:
            evaluation = evaluate_cap(listing)
        else:
            evaluation = evaluate_listing(listing, comps, sold=sold)
            tkey_l = str(listing.get("tkey", "")).strip()
            key_l = str(listing.get("key", "")).strip()
            if evaluation is None and tkey_l and lookups_used < MAX_LOOKUPS_PER_RUN and _lookup_allowed(tkey_l):
                # rzadka gra bez porównań: wyszukujemy ją na żądanie i oceniamy jeszcze raz
                lookups_used += 1
                stats["wyceny na żądanie"] += 1
                try:
                    lookup_and_store(tkey_l, key_l, listing_id)
                except Exception as exc:
                    print(f"[WARN] Wycena na żądanie nie powiodła się ({tkey_l}): {exc}", flush=True)
                time.sleep(DETAIL_PAUSE)
                comps = pick_comps(listing, comparables_by_key, FRIEND_MIN_COMPS if is_friend else MIN_COMPS)
                evaluation = evaluate_listing(listing, comps, sold=sold)
            if evaluation is None:
                # za mało porównań: NIE oznaczamy jako widziane, ocenimy ponownie przy kolejnym przebiegu
                stats["bez porównań"] += 1
                key = str(listing.get("key", "")).strip()
                nocomp[key] = nocomp.get(key, 0) + 1
                if len(nocomp_examples) < 3:
                    tk = str(listing.get("tkey", "")).strip()
                    nocomp_examples.append(
                        f"{str(listing.get('title', ''))[:40]!r} (ofert tej gry w pamięci: "
                        f"{len(_history_prices('title:' + tk)) if tk else 0})"
                    )
                continue

        if evaluation["is_deal"]:
            if details_used >= MAX_DETAIL_PER_RUN:
                continue  # za dużo kandydatów naraz: sprawdzimy w następnym przebiegu
            details_used += 1
            stats["sprawdzono wysyłkę"] += 1
            time.sleep(DETAIL_PAUSE)

            # Etap 2: prawdziwa cena wysyłki ze strony ogłoszenia
            exact = fetch_shipping(listing_id)
            fallback = SHIPPING_ASSUMED_CAP if cap_mode else SHIPPING_ASSUMED
            ship_value = exact if exact is not None else fallback
            is_exact = exact is not None
            if cap_mode:
                evaluation = evaluate_cap(listing, ship_value, shipping_exact=is_exact)
            else:
                evaluation = evaluate_listing(listing, comps, ship_value, shipping_exact=is_exact, sold=sold)
            evaluation["seller_ccy"] = seller_currency(listing_id)
            evaluation["ship_note"] = shipping_note(listing_id)
            analysis = analyze_description(item_description(listing_id))
            evaluation["desc"] = analysis
            if analysis["severe"] and DESC_BLOCK:
                stats["wada w opisie"] += 1
                print(f"[INFO] {listing_id}: opis wspomina wady ({', '.join(analysis['severe'])}): pomijam.")
                mark_seen()
                continue

            if evaluation["is_deal"]:
                if send_alert(format_alert_message(evaluation), channel_id=target_channel):
                    stats["alerty"] += 1
                    mark_seen()
            else:
                print(
                    f"[INFO] {listing_id}: po doliczeniu wysyłki ({evaluation['shipping']:.2f} zł) "
                    f"nie spełnia warunków: pomijam."
                )
                mark_seen()
        else:
            if cap_mode:
                stats["ponad limit"] += 1
            elif evaluation.get("discount_ratio", 0.0) < evaluation.get("min_discount", MIN_DISCOUNT_RATIO):
                stats["za mała zniżka"] += 1
            else:
                stats["za mały zysk"] += 1
            mark_seen()

    if stats["nowe"]:
        reasons = ", ".join(f"{k} {v}" for k, v in stats.items() if v and k not in ("nowe", "alerty"))
        print(
            f"[INFO] {time.strftime('%H:%M:%S')} Przegląd: nowe {stats['nowe']}, alerty {stats['alerty']}"
            + (f" | {reasons}" if reasons else ""),
            flush=True,
        )
    if nocomp:
        top = sorted(nocomp.items(), key=lambda kv: kv[1], reverse=True)[:5]
        print("[INFO]   bez porównań wg wyszukiwania: " + ", ".join(f"{k} {n}" for k, n in top), flush=True)
        for ex in nocomp_examples:
            print("[INFO]     np. " + ex, flush=True)
    n_sold = sum(len(v) for k, v in sold_idx.items() if k.startswith("title:")) if sold_idx else 0
    LAST_RUN["sold_samples"] = n_sold
    LAST_RUN["tracked"] = len(_tracked or {})

    if changed["main"]:
        save_seen_listings(seen_main, SEEN_LISTINGS_FILE)
    if changed["friend"]:
        save_seen_listings(seen_friend, SEEN_FRIEND_FILE)


def main() -> None:
    if not USE_BOT and not WEBHOOK_URL:
        raise RuntimeError("Ustaw DISCORD_TOKEN i ALERT_CHANNEL_ID (tryb bota) albo DISCORD_WEBHOOK_URL.")
    mode = "bot (token)" if USE_BOT else "webhook"
    print(f"[INFO] Bot uruchomiony, tryb: {mode}. Interwał: {LOOP_INTERVAL_SECONDS}s", flush=True)
    if USE_BOT:
        threading.Thread(target=_gateway_thread, daemon=True).start()
        threading.Thread(target=_command_loop, daemon=True).start()
    next_run = 0.0
    while True:
        if time.time() >= next_run:
            started = time.time()
            try:
                run_once()
            except Exception as exc:
                print(f"[ERROR] Nieoczekiwany błąd: {exc}", flush=True)
            next_run = max(started + LOOP_INTERVAL_SECONDS, time.time())
        time.sleep(1)


if __name__ == "__main__":
    main()
