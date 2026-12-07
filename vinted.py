import os
import re
import time
from typing import Any

import requests

BASE_URL = "https://www.vinted.pl"
API_URL = "https://api.vinted.pl/svc-catalogue/items"  # od września 2026 (stary /api/v2/catalog/items zwraca 404)

# klucz gry -> zapytanie wyszukiwania na Vinted
# Klucz musi być unikalny, bo po nim liczona jest mediana cen.
# Fragmenty tytułu (bez polskich znaków), przez które oferta telefonu jest pomijana.
PHONE_EXCLUDE = [
    "atrapa", "na czesci", "czesci", "uszkodz", "icloud", "blokad", "zablokowan",
    "tylko etui", "samo etui", "szklo", "folia", "ladowark", "kabel", "pokrowiec", "obudowa",
]
# Telefony kosztują setki złotych: własne widełki cen i własna lista wykluczeń.
PHONE = {"min_price": 300, "max_price": 2500, "exclude": PHONE_EXCLUDE}

# klucz -> zapytanie (tekst) albo słownik z ustawieniami:
#   "q": zapytanie, "min_price"/"max_price": widełki ceny, "exclude": własne wykluczenia,
#   "strict": False = nie wymagaj nazwy z zapytania w tytule, "must": lista słów, które muszą być w tytule.
# Klucz musi być unikalny, bo po nim liczona jest mediana cen.
SEARCHES: dict[str, Any] = {
    "Gta_5_ps4": {"q": "Gta 5 ps4", "must": ["gta|grand theft auto", "gta5|5|v|five"]},
    "the_last_of_us_ps4": {"q": "the last of us ps4", "must": ["last of us|tlou"]},
    "spider_man_ps4": {"q": "spider-man ps4", "must": ["spider"]},
    "Wiedźmin_3_ps4": {"q": "Wiedźmin 3 ps 4", "must": ["wiedzmin|witcher", "wiedzmin3|witcher3|3|iii"]},
    "Red_dead_redemption_2_ps4": {"q": "Red dead redemption 2 ps4", "must": ["red dead|rdr", "rdr2|2|ii"]},
    "god_of_war_ragnarok_ps4": {"q": "god of war ragnarok ps4", "must": ["ragnar"]},
    "gry_ps4": {"q": "gry ps4", "strict": False},
    "Oryginalny_kontroler_ps4": {"q": "oryginalny kontroler ps4", "strict": False},
    "gry_ps4_likwidacja_kolekcji": {"q": "gry ps4 likwidacja kolekcji", "strict": False},
    "Iphone_13_128": {"q": "Iphone 13 128gb", "must": ["iphone", "13"], **PHONE},
    "iphone_12_128": {"q": "iphone 12 128gb", "must": ["iphone", "12"], **PHONE},
    "iphone_12_black": {"q": "iphone 12 czarny", "must": ["iphone", "12"], **PHONE},
    "iphone_12_blue": {"q": "iphone 12 niebieski", "must": ["iphone", "12"], **PHONE},
    "iphone_12_white": {"q": "iphone 12 biały", "must": ["iphone", "12"], **PHONE},
}

# Koszt dla kupującego = cena + ochrona kupujących + wysyłka.
# Jeśli Vinted poda w ofercie cenę łączną z ochroną (total_item_price), bot użyje jej.
# W przeciwnym razie ochrona liczona jest wzorem: stała + procent ceny (do dopasowania).
PROTECTION_FIXED = float(os.getenv("PROTECTION_FIXED", "0.70") or "0.70")
PROTECTION_RATE = float(os.getenv("PROTECTION_RATE", "0.05") or "0.05")
SHIPPING_COST = float(os.getenv("SHIPPING_COST", "9.0") or "9.0")

HOME_COUNTRY = os.getenv("HOME_COUNTRY", "").strip().upper()  # np. PL, żeby brać tylko polskich sprzedawców; puste = wszyscy (też z zagranicy)

MIN_PRICE = 15         # oferty tańsze niż tyle (PLN) to zwykle okładki, pudełka i inne śmieci

# Jeśli tytuł zawiera któryś z tych fragmentów (bez polskich znaków), oferta jest pomijana.
EXCLUDE_WORDS = [
    "okladk", "etui", "puste", "pusty", "pusta", "bez gry", "bez plyty", "bez plytki",
    "sam box", "samo pudel", "tylko pudel", "tylko okladk", "sama okladk",
    "plakat", "poster", "figurk", "naklejk", "artbook", "soundtrack", "amiibo",
    "cover only", "case only", "empty", "wkladka", "wkladki",
]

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


_PL = str.maketrans("ąćęłńóśźż", "acelnoszz")
_STOP = {"ps4", "ps", "the", "of", "a", "and"}


def _norm(text: str) -> str:
    t = text.lower().translate(_PL).replace("-", " ")
    return re.sub(r"(\d)\s+gb\b", r"\1gb", t)  # "128 GB" = "128gb"


def _has(t: str, token: str) -> bool:
    """Czy znormalizowany tytuł zawiera token. Alternatywy rozdziel kreską: "5|v|gta5".
    Krótkie (1-2 znaki) muszą stać jako osobne słowo, dłuższe mogą być fragmentem."""
    for alt in _norm(token).split("|"):
        alt = alt.strip()
        if not alt:
            continue
        if len(alt) <= 2:
            if re.search(r"(?<![a-z0-9])" + re.escape(alt) + r"(?![a-z0-9])", t):
                return True
        elif alt in t:
            return True
    return False


def _spec(value: Any) -> dict[str, Any]:
    """Ustawienia jednego wyszukiwania (wartość z SEARCHES: tekst albo słownik)."""
    cfg: dict[str, Any] = {
        "q": "", "min_price": MIN_PRICE, "max_price": MAX_PRICE,
        "strict": True, "must": None, "exclude": EXCLUDE_WORDS,
    }
    if isinstance(value, str):
        cfg["q"] = value
    else:
        cfg.update(value)
    return cfg


def _is_relevant(title: str, query: str, price: float, cfg: dict[str, Any] | None = None) -> bool:
    """Czy to naprawdę to, czego szukasz, a nie okładka, etui czy gadżet."""
    cfg = cfg or _spec(query)
    if price < cfg["min_price"]:
        return False
    t = _norm(title)
    if any(w in t for w in cfg["exclude"]):
        return False
    if not cfg["strict"]:
        return True
    if cfg["must"]:
        return all(_has(t, tok) for tok in cfg["must"])
    tokens = [x for x in _norm(query).split() if x not in _STOP]
    return all(x in t for x in tokens)


def _seller_country(it: dict[str, Any]) -> str | None:
    """Kraj sprzedawcy, jeśli Vinted poda go w danych oferty (szukamy w kilku możliwych polach)."""
    user = it.get("user") if isinstance(it.get("user"), dict) else {}
    for src in (it, user):
        for k in ("country_code", "country_iso_code", "country_iso", "seller_country_code", "country"):
            v = src.get(k)
            if isinstance(v, str) and 2 <= len(v) <= 3:
                return v.upper()
    return None


def _is_foreign(it: dict[str, Any]) -> bool:
    if not HOME_COUNTRY:
        return False
    cc = _seller_country(it)
    if cc and not (cc.startswith(HOME_COUNTRY) or HOME_COUNTRY.startswith(cc)):
        return True
    url = it.get("url")
    if isinstance(url, str) and url.startswith("http") and "vinted.pl" not in url:
        return True  # oferta z innej domeny Vinted (np. vinted.de)
    return False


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


def _search(session: requests.Session, query: str, max_price: Any = MAX_PRICE) -> list[dict[str, Any]] | None:
    global _debug_done
    params: dict[str, Any] = {
        "search_text": query,
        "order": "newest_first",
        "per_page": PER_PAGE,
        "page": 1,
    }
    if max_price:
        params["price_to"] = max_price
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


# --- Dokładna cena wysyłki (strona ogłoszenia) ---
SHIPPING_DEBUG = os.getenv("VINTED_DEBUG", "") not in ("", "0")
_ship_session: requests.Session | None = None
_ship_cache: dict[str, float | None] = {}
_seller_ccy: dict[str, str | None] = {}


def _normalize_page(html: str) -> str:
    return html.replace('\\"', '"').replace("\\u0022", '"').replace("\\/", "/")


def _seller_currency_from_html(t: str) -> str | None:
    m = re.search(r'"sellerOriginalAskingAmount"\s*:\s*\{[^{}]*?"currencyCode"\s*:\s*"([A-Z]{3})"', t)
    return m.group(1) if m else None


def seller_currency(item_id: str) -> str | None:
    """Waluta, w której sprzedawca wystawił ofertę (np. CZK = sprzedawca z Czech), jeśli znamy."""
    return _seller_ccy.get(str(item_id))


def _shipping_from_html(html: str) -> tuple[float | None, list[str]]:
    """Szuka ceny wysyłki w kodzie strony ogłoszenia. Zwraca (najniższa znaleziona, fragmenty do diagnostyki)."""
    t = html.replace('\\"', '"').replace("\\u0022", '"').replace("\\/", "/")
    # Dokładny format strony ogłoszenia Vinted (potwierdzony na prawdziwym ogłoszeniu):
    # "shipping":{"type":"shipping","originalPrice":{"amount":"14.4",...},"finalPrice":{"amount":"14.4",...},"isFree":false,...}
    exact: list[float] = []
    for m in re.finditer(r'"shipping"\s*:\s*\{"type"\s*:\s*"shipping"', t):
        window = t[m.start(): m.start() + 600]
        if re.search(r'"isFree"\s*:\s*true', window):
            exact.append(0.0)
            continue
        pm = re.search(r'"finalPrice"\s*:\s*\{[^{}]*?"amount"\s*:\s*"?(\d+(?:[.,]\d+)?)', window)
        if pm:
            exact.append(float(pm.group(1).replace(",", ".")))
    snippets0: list[str] = []
    if exact:
        return min(exact), snippets0
    patterns = [
        # "shipping_price": {"amount": "7.99", ...}
        r'"[A-Za-z_]*[Ss]hipp?ing[A-Za-z_]*"\s*:\s*\{[^{}]{0,200}?"(?:amount|value)"\s*:\s*"?(\d+(?:[.,]\d+)?)',
        # "shippingPrice": "7.99"  /  "shipping_cost": 7.99
        r'"[A-Za-z_]*[Ss]hipp?ing_?[A-Za-z_]*(?:[Pp]rice|[Cc]ost|[Ff]ee)[A-Za-z_]*"\s*:\s*"?(\d+(?:[.,]\d+)?)',
        # tekst na stronie: "Wysyłka od 7,99 zł"
        r'(?:[Ww]ysyłk|[Dd]ostaw)[^<>{}"]{0,40}?(\d+[.,]\d{2})\s*(?:zł|PLN)',
    ]
    found: list[float] = []
    for p in patterns:
        for m in re.finditer(p, t):
            try:
                v = float(m.group(1).replace(",", "."))
            except ValueError:
                continue
            if 1.0 <= v <= 60.0:  # odrzuca 0 (darmowa/brak) i śmieci
                found.append(v)
    snippets: list[str] = []
    for m in re.finditer(r"[Ss]hipp?ing|[Ww]ysyłk", t):
        snippets.append(t[max(0, m.start() - 60): m.end() + 140].replace("\n", " "))
        if len(snippets) >= 4:
            break
    return (min(found) if found else None), snippets


def fetch_shipping(item_id: str, debug: bool = False) -> float | None:
    """Najniższa cena wysyłki z ogłoszenia (zł) albo None, gdy nie udało się jej odczytać."""
    global _ship_session
    item_id = str(item_id)
    if item_id in _ship_cache:
        return _ship_cache[item_id]
    for attempt in (1, 2):
        try:
            if _ship_session is None:
                _ship_session = _new_session()
            r = _ship_session.get(
                f"{BASE_URL}/items/{item_id}",
                headers={"Accept": "text/html,application/xhtml+xml"},
                timeout=25,
            )
            if r.status_code in (401, 403) and attempt == 1:
                _ship_session = None  # odśwież ciasteczka i spróbuj raz jeszcze
                continue
            if r.status_code != 200:
                print(f"[WARN] Strona ogłoszenia {item_id}: kod {r.status_code}")
                return None
            value, snippets = _shipping_from_html(r.text)
            _seller_ccy[item_id] = _seller_currency_from_html(_normalize_page(r.text))
            if value is None or SHIPPING_DEBUG or debug:
                print(f"[DEBUG] Wysyłka {item_id}: {value} | rozmiar strony {len(r.text)} B")
                for sn in snippets:
                    print(f"[DEBUG]   ...{sn}...")
            _ship_cache[item_id] = value
            return value
        except requests.RequestException as exc:
            print(f"[WARN] Błąd pobierania wysyłki {item_id}: {exc}")
            _ship_session = None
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

    for key, spec in SEARCHES.items():
        cfg = _spec(spec)
        query = cfg["q"]
        try:
            items = _search(session, query, cfg["max_price"])
            if items is None:
                # możliwe wygaśnięcie ciasteczek: odśwież sesję i spróbuj raz jeszcze
                session = _new_session()
                items = _search(session, query, cfg["max_price"])
        except requests.RequestException as exc:
            print(f"[ERROR] Błąd sieci dla '{query}': {exc}")
            items = None

        if not items:
            time.sleep(PAUSE_BETWEEN)
            continue

        prices: list[float] = []
        skipped = 0
        foreign = 0
        for it in items:
            price = _parse_price(it.get("price"))
            if price is None:
                price = _parse_price(it.get("price_numeric"))
            if price is None or price <= 0:
                continue
            if _is_foreign(it):
                foreign += 1
                continue
            title = str(it.get("title", "Bez tytułu"))
            if not _is_relevant(title, query, price, cfg):
                skipped += 1
                continue
            item_id = str(it.get("id", "")).strip()
            if not item_id:
                continue
            with_protection = _price_with_protection(it, price)
            total_cost = round(with_protection + SHIPPING_COST, 2)
            prices.append(price)
            listings.append(
                {
                    "id": item_id,
                    "key": key,
                    "title": title,
                    "sig": f"{_norm(title)}|{price:.2f}",
                    "price": price,
                    "protected": round(with_protection, 2),
                    "total_cost": total_cost,
                    "currency": "PLN",
                    "url": _full_url(it.get("url") or it.get("path"), item_id),
                }
            )

        if foreign:
            print(f"[INFO] '{query}': pominięto {foreign} ofert z zagranicy")
        if skipped:
            print(f"[INFO] '{query}': pominięto {skipped} ofert (okładki, pudełka, za tanie, inne gry)")
        if len(prices) >= MIN_COMPARABLES:
            comparables[key] = prices

        time.sleep(PAUSE_BETWEEN)

    print(f"[INFO] Vinted: {len(listings)} ofert, {len(comparables)} grup z medianą")
    return listings, comparables


if __name__ == "__main__":
    import sys
    if len(sys.argv) >= 3 and sys.argv[1] == "ship":
        # test wysyłki jednego ogłoszenia: python3 vinted.py ship 11109560064
        print("Wysyłka:", fetch_shipping(sys.argv[2], debug=True))
        sys.exit(0)
    if len(sys.argv) >= 3 and sys.argv[1] == "shipdump":
        # diagnostyka: python3 vinted.py shipdump ID [cena_oferty, np. 34.0]
        sess = _new_session()
        r = sess.get(f"{BASE_URL}/items/{sys.argv[2]}", headers={"Accept": "text/html,application/xhtml+xml"}, timeout=25)
        t = r.text.replace('\\"', '"').replace("\\u0022", '"').replace("\\/", "/")
        print("kod:", r.status_code, "| rozmiar:", len(t))
        seen: dict[str, str] = {}
        for m in re.finditer(r'"([A-Za-z_]*(?:[Ss]hipp?|[Dd]eliver|[Cc]arrier|[Pp]arcel|[Pp]ostage|[Pp]ickup)[A-Za-z_]*)"\s*:\s*([^,}\]]{0,70})', t):
            seen.setdefault(m.group(1), m.group(2))
        print("--- klucze o wysyłce (bez tłumaczeń) ---")
        for k, val in list(seen.items())[:40]:
            print(f"{k} = {val}")
        mode = sys.argv[4] if len(sys.argv) >= 5 else ""
        if mode.startswith("s") and mode[1:].isdigit():
            ms = list(re.finditer(r'"type"\s*:\s*"shipping"', t))
            n = int(mode[1:])
            print(f"--- wystąpień 'type: shipping': {len(ms)}; pokazuję nr {n} ---")
            if 1 <= n <= len(ms):
                m = ms[n - 1]
                print(t[max(0, m.start() - 200): m.end() + 900])
            sys.exit(0)
        if mode == "t":
            m = re.search(r'"totalAmount"', t)
            print("--- blok z totalAmount ---")
            if m:
                print(t[max(0, m.start() - 100): m.end() + 800])
            sys.exit(0)
        print("waluta sprzedawcy:", _seller_currency_from_html(t))
        if len(sys.argv) >= 4:
            print(f"--- fragmenty wokół ceny {sys.argv[3]} ---")
            for i, m in enumerate(re.finditer(re.escape(sys.argv[3]), t)):
                print("...", t[max(0, m.start() - 120): m.end() + 160].replace("\n", " "), "...")
                if i >= 3:
                    break
        sys.exit(0)
    if len(sys.argv) >= 2 and sys.argv[1] == "users":
        # diagnostyka: jak Vinted opisuje sprzedawców (kraj) w wynikach wyszukiwania
        sess = _new_session()
        for it in (_search(sess, "god of war ps4") or [])[:10]:
            print(it.get("id"), it.get("price"), str(it.get("url"))[:70])
            print("   user:", str(it.get("user"))[:300])
            print("   pola z 'country':", {k: v for k, v in it.items() if "country" in k.lower()})
            print("   wykryty kraj:", _seller_country(it), "| zagraniczna:", _is_foreign(it))
        sys.exit(0)
    # szybki test z konsoli: python vinted.py
    ls, comps = fetch_vinted()
    for k, v in comps.items():
        print(k, "mediana:", _median(v), "ofert:", len(v))
    for l in ls[:5]:
        print(l)