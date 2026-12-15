import json
import os
import re
import time
from typing import Any

import requests

BASE_URL = "https://www.vinted.pl"
API_URL = "https://api.vinted.pl/svc-catalogue/items"

PHONE_EXCLUDE = [
    "atrapa", "na czesci", "czesci", "uszkodz", "icloud", "blokad", "zablokowan",
    "tylko etui", "samo etui", "szklo", "folia", "ladowark", "kabel", "pokrowiec", "obudowa",
]
PHONE = {"min_price": 300, "max_price": 2500, "exclude": PHONE_EXCLUDE}

WHEEL_EXCLUDE = [
    "na czesci", "czesci", "uszkodz", "kabel", "zasilacz", "uchwyt",
    "instrukcj", "pudelko", "samo pudel", "naklejk",
]
COBRA_WHEEL = {"min_price": 30, "max_price": 600, "exclude": WHEEL_EXCLUDE}

XBOX_MODERN_GAME = {
    "min_price": 15,
    "max_price": 80,
    "must": ["xbox one|series x|series s|xbox series"],
    "exclude": [
        "okladk", "etui", "puste", "pusty", "pusta", "bez gry", "bez plyty", "bez plytki",
        "sam box", "samo pudel", "tylko pudel", "tylko okladk", "sama okladk",
        "plakat", "poster", "figurk", "naklejk", "artbook", "soundtrack", "amiibo",
        "cover only", "case only", "empty", "wkladka", "wkladki",
        "xbox 360", "360", "classic", "xbox original",
    ],
}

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

FRIEND_SEARCHES: dict[str, Any] = {
    "friend_xbox_one_series_gry": {"q": "gra xbox one series", **XBOX_MODERN_GAME},
    "friend_cobra_gt900": {
        "q": "cobra gt900",
        "must": ["cobra", "gt 900|gt900"],
        **COBRA_WHEEL,
    },
    "friend_cobra_gt900_pro": {
        "q": "cobra gt900 pro",
        "must": ["cobra", "gt 900|gt900", "pro"],
        **COBRA_WHEEL,
    },
    "friend_cobra_gt987ff_pro": {
        "q": "cobra gt987ff pro",
        "must": ["cobra", "987ff|987 ff"],
        **COBRA_WHEEL,
    },
}

# --- Konsole Xbox: alert, gdy cena + ochrona + wysyłka mieści się w limicie kolegi ---
XBOX_CONSOLE_EXCLUDE = [
    "atrapa", "na czesci", "czesci", "uszkodz", "zepsut", "nie dziala", "niedziala",
    "tylko pad", "sam pad", "tylko kontroler", "samo pudel", "puste pudel", "pusty", "pusta",
    "okladk", "naklejk", "skin", "stojak", "uchwyt", "ladowark", "stacja ladowania", "bez konsoli",
]


def _console(q: str, must: list[str], min_price: int, max_total: int) -> dict[str, Any]:
    return {
        "q": q, "must": must, "min_price": min_price, "max_price": max_total,
        "max_total": max_total, "pages": 2, "exclude": XBOX_CONSOLE_EXCLUDE,
    }


FRIEND_SEARCHES.update({
    "friend_console_xbox_one_s": _console("xbox one s", ["xbox one s|xbox one slim"], 100, 220),
    "friend_console_xbox_one_x": _console("xbox one x", ["xbox one x|xbox onex"], 180, 400),
    "friend_console_xbox_series_s": _console("xbox series s", ["xbox series s|series s"], 250, 600),
    "friend_xbox_gry_2": {"q": "gra xbox one", "pages": 2, **XBOX_MODERN_GAME},
    "friend_xbox_gry_series_x": {"q": "gra xbox series x", "pages": 2, **XBOX_MODERN_GAME},
})

PROTECTION_FIXED = float(os.getenv("PROTECTION_FIXED", "0.70") or "0.70")
PROTECTION_RATE = float(os.getenv("PROTECTION_RATE", "0.05") or "0.05")
SHIPPING_COST = float(os.getenv("SHIPPING_COST", "9.0") or "9.0")

HOME_COUNTRY = os.getenv("HOME_COUNTRY", "").strip().upper()

MIN_PRICE = 15

EXCLUDE_WORDS = [
    "okladk", "etui", "puste", "pusty", "pusta", "bez gry", "bez plyty", "bez plytki",
    "sam box", "samo pudel", "tylko pudel", "tylko okladk", "sama okladk",
    "plakat", "poster", "figurk", "naklejk", "artbook", "soundtrack", "amiibo",
    "cover only", "case only", "empty", "wkladka", "wkladki",
]

PER_PAGE = 40
MAX_PRICE = 80
MIN_COMPARABLES = 3
PAUSE_BETWEEN = float(os.getenv("PAUSE_BETWEEN", "1.5") or "1.5")  # przerwa między zapytaniami (krótsza = szybsza reakcja, ale większe ryzyko blokady)
RATE_LIMIT_SLEEP = float(os.getenv("RATE_LIMIT_SLEEP", "45") or "45")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "pl-PL,pl;q=0.9,en;q=0.8",
}

_PL = str.maketrans("ąćęłńóśźż", "acelnoszz")
_STOP = {
    "ps4", "ps", "xbox", "one", "360", "series", "x", "s",
    "gra", "gry", "the", "of", "a", "and", "pro", "cobra", "gt",
}


def _norm(text: str) -> str:
    t = text.lower().translate(_PL).replace("-", " ")
    t = re.sub(r"(\d)\s+gb\b", r"\1gb", t)
    return re.sub(r"\s+", " ", t).strip()


_TITLE_NOISE = {
    "gra", "gry", "na", "do", "dla", "w", "z", "i", "oraz", "pl", "pol", "polska", "polski", "polskie", "wersja",
    "edycja", "edition", "premium", "standard", "pal", "ntsc", "komplet", "kompletna", "stan", "bdb", "idealny",
    "bardzo", "dobry", "nowa", "nowy", "uzywana", "sprzedam", "okazja", "tanio", "pudelko", "plyta", "dysk",
    "konsola", "microsoft", "sony", "playstation", "ps4", "ps5", "ps", "xbox", "one", "series", "x", "s",
    "360", "the", "of", "a", "and", "pro", "cobra", "gt",
}
_PLATFORM_PATTERNS = [
    re.compile(r"\bps\s*[345]\b"), re.compile(r"\bplaystation\s*[345]?\b"),
    re.compile(r"\bxbox\s*(?:one|360|series\s*[xs]?|x\s*s)?\b"), re.compile(r"\bpl\b"),
]


def _title_key(title: str) -> str:
    """Klucz gry z tytułu: bez platformy, języka i ozdobników ("Gra Forza Horizon 5 PL Xbox" = "forza horizon 5"),
    żeby ogłoszenia tej samej gry trafiały do jednej grupy cen."""
    t = _norm(title)
    for pat in _PLATFORM_PATTERNS:
        t = pat.sub(" ", t)
    toks = [w for w in re.findall(r"[a-z0-9]+", t) if w not in _TITLE_NOISE and (len(w) > 1 or w.isdigit())]
    return " ".join(toks[:4])


def _has(t: str, token: str) -> bool:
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
    cfg = cfg or _spec(query)
    if price < cfg["min_price"]:
        return False
    t = _norm(title)
    if any(_norm(w) in t for w in cfg["exclude"]):
        return False
    if not cfg["strict"]:
        return True
    if cfg["must"]:
        return all(_has(t, tok) for tok in cfg["must"])
    tokens = [x for x in _norm(query).split() if x not in _STOP]
    return all(x in t for x in tokens)


def _seller_country(it: dict[str, Any]) -> str | None:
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
        return True
    return False


def _median(values: list[float]) -> float:
    v = sorted(values)
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def _new_session() -> requests.Session:
    s = requests.Session()
    s.headers.update(HEADERS)
    s.headers.update({"Origin": BASE_URL, "Referer": BASE_URL + "/"})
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


def _search(session: requests.Session, query: str, max_price: Any = MAX_PRICE, page: int = 1) -> list[dict[str, Any]] | None:
    global _debug_done
    params: dict[str, Any] = {
        "search_text": query,
        "order": "newest_first",
        "per_page": PER_PAGE,
        "page": page,
    }
    if max_price:
        params["price_to"] = max_price
    params = {k: v for k, v in params.items() if v not in (None, "")}

    r = session.get(API_URL, params=params, timeout=15)
    if r.status_code in (401, 403):
        print(f"[WARN] Vinted zwrócił {r.status_code} dla '{query}' (token?)")
        return None
    if r.status_code == 429:
        print(f"[WARN] Vinted ogranicza zapytania (429): czekam {RATE_LIMIT_SLEEP:.0f} s. Zwiększ PAUSE_BETWEEN.")
        time.sleep(RATE_LIMIT_SLEEP)
        return []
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
    return _seller_ccy.get(str(item_id))


def _json_object_at(t: str, start: int) -> str:
    """Zwraca obiekt JSON zaczynający się na pozycji start (od '{' do pasującego '}')."""
    depth = 0
    for i in range(start, min(len(t), start + 1500)):
        c = t[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return t[start: i + 1]
    return t[start: start + 600]


def _shipping_details(html: str) -> tuple[float | None, str, list[str]]:
    t = html.replace('\\"', '"').replace("\\u0022", '"').replace("\\/", "/")
    # Strona ma obiekty "shipping" z polami originalPrice (katalogowa) i finalPrice (po zniżce).
    # finalPrice > 0: bierzemy ją. finalPrice = 0 przy originalPrice > 0 to zniżka (np. "deliveryType: all"),
    # której nie możemy potwierdzić, więc ostrożnie liczymy cenę katalogową i oznaczamy to w notatce.
    finals: list[float] = []
    originals: list[float] = []
    for m in re.finditer(r'"shipping"\s*:\s*(?=\{"type"\s*:\s*"shipping")', t):
        obj = _json_object_at(t, m.end())
        fm = re.search(r'"finalPrice"\s*:\s*\{[^{}]*?"amount"\s*:\s*"?(\d+(?:[.,]\d+)?)', obj)
        om = re.search(r'"originalPrice"\s*:\s*\{[^{}]*?"amount"\s*:\s*"?(\d+(?:[.,]\d+)?)', obj)
        fv = float(fm.group(1).replace(",", ".")) if fm else 0.0
        ov = float(om.group(1).replace(",", ".")) if om else 0.0
        if fv > 0:
            finals.append(fv)
        elif ov > 0:
            originals.append(ov)
    if finals:
        return min(finals), "", []
    if originals:
        return min(originals), "strona pokazuje wysyłkę 0 zł po zniżce, liczę cenę katalogową (sprawdź w koszyku)", []
    exact: list[float] = []
    snippets0: list[str] = []
    if exact:
        return min(exact), "", snippets0
    patterns = [
        r'"[A-Za-z_]*[Ss]hipp?ing[A-Za-z_]*"\s*:\s*\{[^{}]{0,200}?"(?:amount|value)"\s*:\s*"?(\d+(?:[.,]\d+)?)',
        r'"[A-Za-z_]*[Ss]hipp?ing_?[A-Za-z_]*(?:[Pp]rice|[Cc]ost|[Ff]ee)[A-Za-z_]*"\s*:\s*"?(\d+(?:[.,]\d+)?)',
        r'(?:[Ww]ysyłk|[Dd]ostaw)[^<>{}"]{0,40}?(\d+[.,]\d{2})\s*(?:zł|PLN)',
    ]
    found: list[float] = []
    for p in patterns:
        for m in re.finditer(p, t):
            try:
                v = float(m.group(1).replace(",", "."))
            except ValueError:
                continue
            if 1.0 <= v <= 60.0:
                found.append(v)
    snippets: list[str] = []
    for m in re.finditer(r"[Ss]hipp?ing|[Ww]ysyłk", t):
        snippets.append(t[max(0, m.start() - 60): m.end() + 140].replace("\n", " "))
        if len(snippets) >= 4:
            break
    return (min(found) if found else None), "", snippets


def _shipping_from_html(html: str) -> tuple[float | None, list[str]]:
    value, _note, snippets = _shipping_details(html)
    return value, snippets


_ship_note: dict[str, str] = {}
_item_desc: dict[str, str] = {}


def _description_from_html(t: str) -> str:
    """Opis ogłoszenia z kodu strony (znormalizowanego). Zwraca najdłuższy znaleziony tekst opisu."""
    best = ""
    for m in re.finditer(r'[{,]"description"\s*:\s*"', t):
        i = m.end()
        j = i
        while j < len(t) and j - i < 6000:
            if t[j] == "\\":
                j += 2
                continue
            if t[j] == '"':
                break
            j += 1
        raw = t[i:j]
        try:
            text = json.loads('"' + raw + '"')
        except ValueError:
            text = raw.replace("\\n", "\n")
        if len(text) > len(best) and len(text) >= 15 and "{" not in text[:3]:
            best = text
    return best.strip()


def lookup_prices(query: str, tkey: str, exclude_id: str = "") -> list[tuple[str, float]]:
    """Wycena na żądanie: szuka na Vinted tej samej gry (po kluczu tytułu) i zwraca [(id, cena)] jej ofert."""
    global _ship_session
    if _ship_session is None:
        _ship_session = _new_session()
    items = _search(_ship_session, query, 400, 1)
    if items is None:  # token wygasł: nowa sesja i jeszcze raz
        _ship_session = _new_session()
        items = _search(_ship_session, query, 400, 1)
    out: list[tuple[str, float]] = []
    for it in items or []:
        price = _parse_price(it.get("price"))
        if price is None or price <= 0:
            continue
        title = str(it.get("title", ""))
        if _title_key(title) != tkey:
            continue  # inna gra
        t = _norm(title)
        if any(_norm(w) in t for w in EXCLUDE_WORDS):
            continue  # okładki, pudełka itp.
        iid = str(it.get("id", "")).strip()
        if iid and iid != exclude_id:
            out.append((iid, price))
    return out


def fetch_closed(item_id: str) -> str | None:
    """Stan ogłoszenia ze strony: "closed" (zamknięte = sprzedane lub zdjęte), "open", "gone" (404) albo None (nie wiadomo)."""
    global _ship_session
    item_id = str(item_id)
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
                _ship_session = None
                continue
            if r.status_code == 404:
                return "gone"
            if r.status_code != 200:
                return None
            t = _normalize_page(r.text)
            m = re.search(r'"is_closed"\s*:\s*(true|false)', t) or re.search(r'"isClosed"\s*:\s*(true|false)', t)
            if not m:
                return None
            return "closed" if m.group(1) == "true" else "open"
        except requests.RequestException as exc:
            print(f"[WARN] Błąd sprawdzania statusu {item_id}: {exc}")
            _ship_session = None
    return None


def item_description(item_id: str) -> str:
    """Opis ogłoszenia (pusty, jeśli nie udało się odczytać). Dostępny po fetch_shipping(item_id)."""
    return _item_desc.get(str(item_id), "")


def shipping_note(item_id: str) -> str:
    """Dopisek do alertu o tym, jak policzono wysyłkę (puste, gdy zwykła cena)."""
    return _ship_note.get(str(item_id), "")


def fetch_shipping(item_id: str, debug: bool = False) -> float | None:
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
                _ship_session = None
                continue
            if r.status_code != 200:
                print(f"[WARN] Strona ogłoszenia {item_id}: kod {r.status_code}")
                return None
            value, note, snippets = _shipping_details(r.text)
            _ship_note[item_id] = note
            _item_desc[item_id] = _description_from_html(_normalize_page(r.text))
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


def fetch_vinted(fast: bool = False) -> tuple[list[dict[str, Any]], dict[str, list[float]]]:
    """fast=True: tylko pierwsza strona wyników (najnowsze oferty), czyli szybki przegląd."""
    listings: list[dict[str, Any]] = []
    comparables: dict[str, list[float]] = {}
    by_title: dict[str, list[float]] = {}
    skipped_total = 0
    foreign_total = 0

    try:
        session = _new_session()
    except requests.RequestException as exc:
        print(f"[ERROR] Nie udało się otworzyć sesji Vinted: {exc}")
        return listings, comparables

    all_sources: list[tuple[str, dict[str, Any]]] = [
        ("main", SEARCHES),
        ("friend", FRIEND_SEARCHES),
    ]

    for target, mapping in all_sources:
        for key, spec in mapping.items():
            cfg = _spec(spec)
            query = cfg["q"]
            items: list[dict[str, Any]] | None = []
            try:
                pages = 1 if fast else int(cfg.get("pages", 1))
                for page in range(1, pages + 1):
                    chunk = _search(session, query, cfg["max_price"], page)
                    if chunk is None:
                        session = _new_session()
                        chunk = _search(session, query, cfg["max_price"], page)
                    if not chunk:
                        break
                    items.extend(chunk)
                    if page < pages:
                        time.sleep(PAUSE_BETWEEN)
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
                tkey = _title_key(title)
                if tkey:
                    by_title.setdefault(tkey, []).append(price)
                prices.append(price)
                listings.append(
                    {
                        "id": item_id,
                        "key": key,
                        "tkey": tkey,
                        "target": target,
                        "title": title,
                        "sig": f"{_norm(title)}|{price:.2f}",
                        "price": price,
                        "protected": round(with_protection, 2),
                        "total_cost": total_cost,
                        "max_total": cfg.get("max_total"),
                        "currency": "PLN",
                        "url": _full_url(it.get("url") or it.get("path"), item_id),
                    }
                )

            skipped_total += skipped
            foreign_total += foreign
            if SHIPPING_DEBUG:
                if foreign:
                    print(f"[INFO] '{query}': pominięto {foreign} ofert z zagranicy")
                if skipped:
                    print(f"[INFO] '{query}': pominięto {skipped} niepasujących ofert")
            if len(prices) >= MIN_COMPARABLES:
                comparables[key] = prices

            time.sleep(PAUSE_BETWEEN)

    for tkey, tprices in by_title.items():
        if len(tprices) >= MIN_COMPARABLES:
            comparables[f"title:{tkey}"] = tprices

    extra = f", z zagranicy {foreign_total}" if foreign_total else ""
    print(
        f"[INFO] {time.strftime('%H:%M:%S')} Vinted ({'szybki' if fast else 'pełny'} przegląd): "
        f"{len(listings)} pasujących ofert, pominięto {skipped_total} niepasujących{extra}",
        flush=True,
    )
    return listings, comparables


if __name__ == "__main__":
    import sys

    if len(sys.argv) >= 3 and sys.argv[1] == "closed":
        print("Stan:", fetch_closed(sys.argv[2]))
        sys.exit(0)
    if len(sys.argv) >= 3 and sys.argv[1] == "probe":
        # szuka lekkiego adresu (mały JSON zamiast strony 1,5 MB), z którego da się odczytać stan oferty
        sess = _new_session()
        iid = sys.argv[2]
        for url in (
            f"https://www.vinted.pl/api/v2/items/{iid}",
            f"https://api.vinted.pl/api/v2/items/{iid}",
            f"https://api.vinted.pl/svc-catalogue/items/{iid}",
            f"https://www.vinted.pl/api/v2/items/{iid}/details",
        ):
            try:
                r = sess.get(url, timeout=20)
                has = bool(re.search(r'is_closed|isClosed', r.text))
                print(r.status_code, f"{len(r.text)} B", "| pole is_closed:", has, "|", url)
            except requests.RequestException as exc:
                print("błąd", exc, "|", url)
            time.sleep(1.5)
        sys.exit(0)
    if len(sys.argv) >= 3 and sys.argv[1] == "desc":
        fetch_shipping(sys.argv[2])
        d = item_description(sys.argv[2])
        print("opis:", repr(d[:600]) if d else "(nie udało się odczytać)")
        sys.exit(0)
    if len(sys.argv) >= 2 and sys.argv[1] == "statuscan":
        # python3 vinted.py statuscan [ile]: jak strona oznacza oferty sprzedane/usunięte (stare oferty z pamięci bota)
        n = int(sys.argv[2]) if len(sys.argv) >= 3 and sys.argv[2].isdigit() else 8
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seen_listings.json")
        with open(path, encoding="utf-8") as f:
            ids = sorted(x for x in json.load(f) if str(x).isdigit())
        step = max(1, len(ids) // n)
        sess = _new_session()
        pat = re.compile(r'"([A-Za-z_]*(?:[Cc]losed|[Ss]old|[Hh]idden|[Rr]eserved|[Cc]losing|[Ss]tatus)[A-Za-z_]*)"\s*:\s*("[^"]{0,25}"|true|false|null|\d+)')
        for iid in ids[::step][:n]:
            r = sess.get(f"{BASE_URL}/items/{iid}", headers={"Accept": "text/html,application/xhtml+xml"}, timeout=25)
            t = _normalize_page(r.text)
            seen: dict[str, str] = {}
            for m in pat.finditer(t):
                seen.setdefault(m.group(1), m.group(2))
            words = {w: len(re.findall(w, t, re.I)) for w in ("sprzedan", "zarezerwowan", "niedostępn")}
            print(iid, "| kod:", r.status_code, "| rozmiar:", len(t), "| słowa:", words)
            print("   pola:", dict(list(seen.items())[:8]))
            time.sleep(2)
        sys.exit(0)
    if len(sys.argv) >= 3 and sys.argv[1] == "ship":
        print("Wysyłka:", fetch_shipping(sys.argv[2], debug=True))
        sys.exit(0)
    if len(sys.argv) >= 3 and sys.argv[1] == "shipdump":
        # python3 vinted.py shipdump ID [cena] [s1|s2|s3|t]
        sess = _new_session()
        r = sess.get(f"{BASE_URL}/items/{sys.argv[2]}", headers={"Accept": "text/html,application/xhtml+xml"}, timeout=25)
        t = _normalize_page(r.text)
        mode = sys.argv[4] if len(sys.argv) >= 5 else ""
        print("kod:", r.status_code, "| rozmiar:", len(t), "| waluta sprzedawcy:", _seller_currency_from_html(t))
        ms = list(re.finditer(r'"shipping"\s*:\s*(?=\{"type"\s*:\s*"shipping")', t))
        print(f"obiektów 'shipping': {len(ms)}")
        for i, m in enumerate(ms, 1):
            if mode == f"s{i}" or not mode:
                print(f"--- shipping nr {i} ---")
                print(_json_object_at(t, m.end())[:500])
        if mode == "t":
            m = re.search(r'"totalAmount"', t)
            if m:
                print(t[max(0, m.start() - 100): m.end() + 800])
        sys.exit(0)
    if len(sys.argv) >= 2 and sys.argv[1] == "shipscan":
        # przegląd wysyłki w kilku ofertach naraz: python3 vinted.py shipscan [ile] ["zapytanie"]
        n = int(sys.argv[2]) if len(sys.argv) >= 3 and sys.argv[2].isdigit() else 6
        query = sys.argv[3] if len(sys.argv) >= 4 else "gta 5 ps4"
        sess = _new_session()
        for it in (_search(sess, query, 80) or [])[:n]:
            iid = str(it.get("id"))
            r = sess.get(f"{BASE_URL}/items/{iid}", headers={"Accept": "text/html,application/xhtml+xml"}, timeout=25)
            t = _normalize_page(r.text)
            parts = []
            for m in re.finditer(r'"shipping"\s*:\s*(?=\{"type"\s*:\s*"shipping")', t):
                o = _json_object_at(t, m.end())
                g = lambda p: (re.search(p, o).group(1) if re.search(p, o) else "-")
                parts.append(
                    "orig=" + g(r'"originalPrice"\s*:\s*\{[^{}]*?"amount"\s*:\s*"?([\d.,]+)')
                    + " final=" + g(r'"finalPrice"\s*:\s*\{[^{}]*?"amount"\s*:\s*"?([\d.,]+)')
                    + " free=" + g(r'"isFree"\s*:\s*(true|false)')
                    + " typ=" + g(r'"deliveryType"\s*:\s*("[^"]*"|null)')
                )
            words = {w: len(re.findall(w, t, re.I)) for w in ("inpost", "paczkomat", "orlen", "dpd", "poczta polska")}
            print(iid, f"{_parse_price(it.get('price'))} zł | sprzedawca: {_seller_currency_from_html(t) or 'PLN?'} | parser: {_shipping_from_html(r.text)[0]}")
            print("   obiekty shipping:", len(parts), parts)
            print("   słowa kluczowe:", words)
            time.sleep(2)
        sys.exit(0)
    ls, comps = fetch_vinted()
    for k, v in comps.items():
        print(k, "mediana:", _median(v), "ofert:", len(v))
