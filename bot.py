"""Lekka wersja bota: alerty przez webhook Discorda lub token bota, bez discord.py, Flaska i asyncio.
Wymaga tylko biblioteki requests. Ustaw zmienną DISCORD_WEBHOOK_URL albo DISCORD_TOKEN + ALERT_CHANNEL_ID."""
import json
import os
import random
import threading
import time
from typing import Any

import requests

from vinted import fetch_shipping, fetch_vinted, seller_currency

# --- Konfiguracja ze zmiennych środowiskowych ---
WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
# Tryb "jako bot" (ta sama aplikacja co na Renderze): ustaw DISCORD_TOKEN i ALERT_CHANNEL_ID.
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
ALERT_CHANNEL_ID = os.getenv("ALERT_CHANNEL_ID", "").strip()
# Osobny prywatny kanał wyłącznie dla powiadomień kolegi (bez dostępu do komend).
# Możesz wpisać ID bezpośrednio w cudzysłowie albo podać w zmiennej środowiskowej FRIEND_CHANNEL_ID.
FRIEND_CHANNEL_ID = os.getenv("FRIEND_CHANNEL_ID", "").strip()

USE_BOT = bool(DISCORD_TOKEN and ALERT_CHANNEL_ID)
DISCORD_API = "https://discord.com/api/v10"
COMMAND_POLL_SECONDS = 10  # jak często bot sprawdza komendę !status (tylko na ALERT_CHANNEL_ID)
GATEWAY_URL = os.getenv("GATEWAY_URL", "wss://gateway.discord.gg/?v=10&encoding=json")
LOOP_INTERVAL_SECONDS = int(os.getenv("LOOP_INTERVAL_SECONDS", "300") or "300")
MIN_DISCOUNT_RATIO = float(os.getenv("MIN_DISCOUNT_RATIO", "0.30") or "0.30")  # min. 30% taniej niż mediana
MIN_PROFIT = float(os.getenv("MIN_PROFIT", "15") or "15")  # min. zysk (zł) po odliczeniu ochrony i wysyłki
SHIPPING_MIN = float(os.getenv("SHIPPING_MIN", "5") or "5")  # wstępna, optymistyczna wysyłka przy pierwszej ocenie
SHIPPING_ASSUMED = float(os.getenv("SHIPPING_ASSUMED", "15") or "15")  # gdy nie da się odczytać prawdziwej
MAX_DETAIL_PER_RUN = int(os.getenv("MAX_DETAIL_PER_RUN", "8") or "8")  # ile stron ogłoszeń na przebieg
DETAIL_PAUSE = float(os.getenv("DETAIL_PAUSE", "2") or "2")  # sekundy przerwy między stronami ogłoszeń

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SEEN_MAIN_FILE = os.path.join(BASE_DIR, "seen_listings.json")
SEEN_FRIEND_FILE = os.path.join(BASE_DIR, "seen_friend.json")


def _median(values: list[float]) -> float:
    v = sorted(values)
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


# --- Obsługa deduplikacji ---
def load_seen_listings(filepath: str = SEEN_MAIN_FILE) -> set[str]:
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


def save_seen_listings(seen_ids: set[str], filepath: str = SEEN_MAIN_FILE) -> None:
    try:
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(sorted(seen_ids), f, ensure_ascii=False, indent=2)
    except OSError as exc:
        print(f"[WARN] Nie udało się zapisać {filepath}: {exc}")


# --- Wycena i szacowanie zysku ---
def evaluate_listing(
    listing: dict[str, Any], comparables: list[float], shipping: float | None = None
) -> dict[str, Any] | None:
    """Zysk = mediana cen innych ofert (tyle weźmiesz przy odsprzedaży)
    minus to, co płacisz: cena + ochrona kupujących + wysyłka."""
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

    protected = float(listing.get("protected") or offer_price)  # cena z ochroną kupujących
    ship = SHIPPING_MIN if shipping is None else float(shipping)
    total_cost = protected + ship
    profit = median_price - total_cost
    discount_ratio = (median_price - offer_price) / median_price

    is_deal = discount_ratio >= MIN_DISCOUNT_RATIO and profit >= MIN_PROFIT

    return {
        "id": str(listing.get("id", "")),
        "title": str(listing.get("title", "Bez tytułu")),
        "offer_price": offer_price,
        "protected": protected,
        "shipping": ship,
        "shipping_exact": False,
        "total_cost": total_cost,
        "currency": str(listing.get("currency", "PLN")),
        "median_price": median_price,
        "profit": profit,
        "discount_ratio": discount_ratio,
        "url": str(listing.get("url", "")),
        "is_deal": is_deal,
    }


def format_alert_message(eval_data: dict[str, Any]) -> str:
    cur = eval_data["currency"]
    ship_note = "z ogłoszenia" if eval_data["shipping_exact"] else "NIE UDAŁO SIĘ ODCZYTAĆ, zakładam"
    lines = [
        f"**Potencjalna okazja:** {eval_data['title']}",
        f"• Cena oferty: **{eval_data['offer_price']:.2f} {cur}** (z ochroną: {eval_data['protected']:.2f} {cur})",
        f"• Wysyłka ({ship_note}): **{eval_data['shipping']:.2f} {cur}**",
        f"• Razem płacisz: **{eval_data['total_cost']:.2f} {cur}**",
        f"• Mediana cen innych ofert: **{eval_data['median_price']:.2f} {cur}**",
        f"• Szacowany zysk po odsprzedaży za medianę: **{eval_data['profit']:.2f} {cur}** (-{eval_data['discount_ratio'] * 100:.0f}% względem mediany)",
    ]
    ccy = eval_data.get("seller_ccy")
    if ccy and ccy != "PLN":
        lines.append(f"• UWAGA: sprzedawca zza granicy (oferta w {ccy}), wysyłka międzynarodowa może być droższa")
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


def send_alert(text: str, channel_id: str | None = None) -> bool:
    target_channel = (channel_id or ALERT_CHANNEL_ID).strip()
    try:
        if USE_BOT and target_channel:
            r = requests.post(
                f"{DISCORD_API}/channels/{target_channel}/messages",
                headers=_bot_headers(), json={"content": text}, timeout=15,
            )
            if r.status_code == 429:  # limit zapytań: poczekaj i spróbuj raz jeszcze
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


# --- Status "online" na Discordzie (połączenie z bramą, wymaga aiohttp) ---
_FATAL_CLOSE_CODES = {4004, 4010, 4011, 4012, 4013, 4014}


def _gateway_thread() -> None:
    """Trzyma połączenie z Discordem, żeby bot świecił jako online. Nic poza tym nie robi."""
    import asyncio

    try:
        import aiohttp
    except ImportError:
        print("[WARN] Brak aiohttp: bot będzie wysyłał alerty, ale zostanie szary (offline).")
        return

    async def run() -> None:
        backoff = 5
        while True:
            hb_task = None
            fatal = False
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.ws_connect(GATEWAY_URL) as ws:
                        state = {"seq": None}

                        async def heartbeat(interval_ms: float) -> None:
                            await asyncio.sleep(interval_ms / 1000 * random.random())
                            while True:
                                await ws.send_json({"op": 1, "d": state["seq"]})
                                await asyncio.sleep(interval_ms / 1000)

                        async for msg in ws:
                            if msg.type != aiohttp.WSMsgType.TEXT:
                                break
                            data = json.loads(msg.data)
                            if data.get("s") is not None:
                                state["seq"] = data["s"]
                            op = data.get("op")
                            if op == 10:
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
                            elif op == 1:
                                await ws.send_json({"op": 1, "d": state["seq"]})
                            elif op in (7, 9):
                                break
                            elif op == 0 and data.get("t") == "READY":
                                backoff = 5
                                print("[INFO] Bot jest online na Discordzie.", flush=True)
                        if ws.close_code in _FATAL_CLOSE_CODES:
                            print(f"[ERROR] Discord odrzucił logowanie bota (kod {ws.close_code}). Sprawdź DISCORD_TOKEN.")
                            fatal = True
            except Exception as exc:
                print(f"[WARN] Połączenie statusu przerwane: {exc}", flush=True)
            finally:
                if hb_task:
                    hb_task.cancel()
            if fatal:
                return
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 300)

    asyncio.run(run())


# --- Komenda !status (tylko na Twoim kanale ALERT_CHANNEL_ID) ---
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
                f"Ofert: {LAST_RUN.get('offers', 0)} | Zapamiętane: {LAST_RUN.get('seen', 0)}",
                channel_id=ALERT_CHANNEL_ID,
            )


# --- Zielona kropka: utrzymywanie połączenia z Discordem (Gateway) ---
def _presence_thread() -> None:
    """Trzyma bota jako 'online' w Discordzie. Używa aiohttp, który jest na odbiorniku.
    Jeśli coś tu zawiedzie, reszta bota (alerty, !status) działa dalej."""
    try:
        import asyncio
        import random
        import aiohttp
    except ImportError as exc:
        print(f"[WARN] Brak modułu ({exc}): bot nie będzie świecił jako online, ale alerty działają.")
        return

    async def session_loop() -> None:
        while True:
            beat_task = None
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.ws_connect(GATEWAY_URL) as ws:
                        hello = await ws.receive_json()
                        interval = hello["d"]["heartbeat_interval"] / 1000
                        seq: dict = {"s": None}

                        async def beat() -> None:
                            await asyncio.sleep(interval * random.random())
                            while True:
                                await ws.send_json({"op": 1, "d": seq["s"]})
                                await asyncio.sleep(interval)

                        beat_task = asyncio.ensure_future(beat())
                        await ws.send_json({"op": 2, "d": {
                            "token": DISCORD_TOKEN,
                            "intents": 0,
                            "properties": {"os": "linux", "browser": "ps4-vinted", "device": "ps4-vinted"},
                            "presence": {"status": "online", "afk": False,
                                         "activities": [{"name": "okazje na Vinted", "type": 3}]},
                        }})
                        async for msg in ws:
                            if msg.type != aiohttp.WSMsgType.TEXT:
                                break
                            data = json.loads(msg.data)
                            if data.get("s") is not None:
                                seq["s"] = data["s"]
                            op = data.get("op")
                            if op == 1:
                                await ws.send_json({"op": 1, "d": seq["s"]})
                            elif op in (7, 9):  # Discord prosi o ponowne połączenie
                                break
                            elif op == 0 and data.get("t") == "READY":
                                print("[INFO] Bot online w Discordzie (zielona kropka).", flush=True)
            except Exception as exc:
                print(f"[WARN] Połączenie z Discordem przerwane: {exc}", flush=True)
            finally:
                if beat_task is not None:
                    beat_task.cancel()
            await asyncio.sleep(15)  # krótka przerwa przed ponownym połączeniem

    try:
        asyncio.run(session_loop())
    except Exception as exc:
        print(f"[WARN] Wątek połączenia zatrzymany: {exc}", flush=True)


def run_once() -> None:
    seen_main = load_seen_listings(SEEN_MAIN_FILE)
    seen_friend = load_seen_listings(SEEN_FRIEND_FILE)
    listings, comparables_by_key = fetch_vinted()

    main_offers = [l for l in listings if l.get("target") != "friend"]
    LAST_RUN.update({"time": time.strftime("%H:%M:%S"), "offers": len(main_offers), "seen": len(seen_main)})

    changed_main = False
    changed_friend = False
    details_used = 0

    for listing in listings:
        listing_id = str(listing.get("id", "")).strip()
        sig = str(listing.get("sig", "")).strip()  # tytuł+cena: łapie to samo ogłoszenie wystawione ponownie
        if not listing_id:
            continue

        is_friend = listing.get("target") == "friend"
        if is_friend and not FRIEND_CHANNEL_ID:
            continue

        seen_set = seen_friend if is_friend else seen_main
        if listing_id in seen_set or (sig and sig in seen_set):
            continue

        key = str(listing.get("key", "")).strip()
        comps = comparables_by_key.get(key, [])
        target_channel = FRIEND_CHANNEL_ID if is_friend else ALERT_CHANNEL_ID

        # Etap 1: szybka ocena z optymistyczną wysyłką (tanio, bez wchodzenia na stronę ogłoszenia)
        evaluation = evaluate_listing(listing, comps)

        if evaluation and evaluation["is_deal"]:
            if details_used >= MAX_DETAIL_PER_RUN:
                continue  # za dużo kandydatów naraz: sprawdzimy w następnym przebiegu
            details_used += 1
            time.sleep(DETAIL_PAUSE)

            # Etap 2: prawdziwa cena wysyłki ze strony ogłoszenia
            exact = fetch_shipping(listing_id)
            if exact is not None:
                evaluation = evaluate_listing(listing, comps, exact)
                evaluation["shipping_exact"] = True
            else:
                evaluation = evaluate_listing(listing, comps, SHIPPING_ASSUMED)
                evaluation["shipping_exact"] = False

            evaluation["seller_ccy"] = seller_currency(listing_id)
            if evaluation["is_deal"]:
                if send_alert(format_alert_message(evaluation), channel_id=target_channel):
                    seen_set.update({listing_id, sig} - {""})
                    if is_friend:
                        changed_friend = True
                    else:
                        changed_main = True
            else:
                print(f"[INFO] {listing_id}: po doliczeniu wysyłki ({evaluation['shipping']:.2f} zł) zysk "
                      f"{evaluation['profit']:.2f} zł: pomijam.")
                seen_set.update({listing_id, sig} - {""})
                if is_friend:
                    changed_friend = True
                else:
                    changed_main = True
        else:
            seen_set.update({listing_id, sig} - {""})
            if is_friend:
                changed_friend = True
            else:
                changed_main = True

    if changed_main:
        save_seen_listings(seen_main, SEEN_MAIN_FILE)
    if changed_friend:
        save_seen_listings(seen_friend, SEEN_FRIEND_FILE)


def main() -> None:
    if not USE_BOT and not WEBHOOK_URL:
        raise RuntimeError("Ustaw DISCORD_TOKEN i ALERT_CHANNEL_ID (tryb bota) albo DISCORD_WEBHOOK_URL.")
    mode = "bot (token)" if USE_BOT else "webhook"
    print(f"[INFO] Bot uruchomiony, tryb: {mode}. Interwał: {LOOP_INTERVAL_SECONDS}s", flush=True)
    if USE_BOT:
        threading.Thread(target=_gateway_thread, daemon=True).start()
        threading.Thread(target=_presence_thread, daemon=True).start()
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