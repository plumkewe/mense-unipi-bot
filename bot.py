import asyncio
import hashlib
import json
import logging
import os
import re
import sys
import threading
import time
from datetime import datetime, time as dt_time, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from telegram import (
    BotCommand,
    BotCommandScopeAllGroupChats,
    BotCommandScopeAllPrivateChats,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQueryResultArticle,
    InlineQueryResultsButton,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import Conflict, NetworkError, TimedOut
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    InlineQueryHandler,
    MessageHandler,
    TypeHandler,
    filters,
)

from i18n import (
    DEFAULT_LANG,
    SUPPORTED_LANGS,
    format_date_label,
    format_price,
    format_weekday_month,
    format_weekday_name,
    get_language_label,
    localize_canteen_service,
    localize_course_name,
    localize_meal_combo_label,
    localize_meal_type,
    localize_rate_label,
    resolve_lang,
    smart_title,
    t,
)

# Configurazione Logging
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# ==============================================================================
# 1. CONFIGURAZIONE CENTRALIZZATA (env vars / Render Secrets)
# ==============================================================================

TELEGRAM_TOKEN = (
    os.environ.get("TELEGRAM_TOKEN")
    or os.environ.get("BOT_TOKEN")
    or ""
).strip()

BOT_SECRET = os.environ.get("BOT_SECRET", "").strip()

BOT_DISPLAY_NAME = os.environ.get("BOT_DISPLAY_NAME", "CIBOUNIPI BOT").strip()
BOT_SERVICE_NAME = os.environ.get("BOT_SERVICE_NAME", "cibounipibot").strip()
BOT_USERNAME = os.environ.get("BOT_USERNAME", "cibounipibot").lstrip("@").strip()
WELCOME_STICKER_ID = os.environ.get(
    "WELCOME_STICKER_ID",
    "CAACAgQAAxkBAAIpKGqiv6MPsEBXcmawt0aBHsU3PrmSAAJwHwACOxwRUYGOMtqXij1vPQQ",
).strip()

# --- Contributi foto vassoio (/contribuisci -> canale Telegram privato) ---
CONTRIBUTE_CHANNEL_ID = os.environ.get("CONTRIBUTE_CHANNEL_ID", "").strip()
CONTRIBUTE_GUIDE_IMAGE_PATH = os.environ.get(
    "CONTRIBUTE_GUIDE_IMAGE_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "img", "tray.jpg"),
).strip()
CONTRIBUTE_GUIDE_IMAGE_URL = os.environ.get("CONTRIBUTE_GUIDE_IMAGE_URL", "").strip()
CONTRIBUTE_GUIDE_FILE_ID = os.environ.get("CONTRIBUTE_GUIDE_FILE_ID", "").strip()
CONTRIBUTE_PENDING_TTL_SECONDS = int(os.environ.get("CONTRIBUTE_PENDING_TTL_SECONDS", "600"))
CONTRIBUTE_RATE_LIMIT_SECONDS = int(os.environ.get("CONTRIBUTE_RATE_LIMIT_SECONDS", "5"))

# --- Render / Keep-Alive & Healthcheck ---
BOT_RENDER_URL = os.environ.get("BOT_RENDER_URL", "").strip()
KEEPALIVE_INTERVAL_SECONDS = int(os.environ.get("KEEPALIVE_INTERVAL_SECONDS", "600"))
USE_WEBHOOK = os.environ.get("USE_WEBHOOK", "0").strip().lower() in ("1", "true", "yes")

# --- Cloudflare Worker (backend D1 UniPi; anagrafica/orari da dove-unipi-bot) ---
SITE_ID = os.environ.get("SITE_ID", "unipi").strip().lower()
CLOUDFLARE_WORKER_URL = os.environ.get("CLOUDFLARE_WORKER_URL", "").rstrip("/")
ENABLE_WORKER_API = bool(CLOUDFLARE_WORKER_URL) and os.environ.get("ENABLE_WORKER_API", "1").strip().lower() not in (
    "0",
    "false",
    "no",
)
HOLIDAY_NOTICE_DAYS_AHEAD = int(os.environ.get("HOLIDAY_NOTICE_DAYS_AHEAD", "30"))

# --- Link & Canali ---
INSTAGRAM_HANDLE = os.environ.get("INSTAGRAM_HANDLE", "cibounipibot").lstrip("@").strip()
INSTAGRAM_URL = os.environ.get("INSTAGRAM_URL", f"https://instagram.com/{INSTAGRAM_HANDLE}").strip()
GITHUB_REPO_URL = os.environ.get("GITHUB_REPO_URL", "https://github.com/plumkewe/mense-unipi-bot").strip()
SUPPORT_TELEGRAM_URL = os.environ.get("SUPPORT_TELEGRAM_URL", "https://t.me/doveunipi").strip()
UPDATES_CHANNEL_URL = os.environ.get("UPDATES_CHANNEL_URL", "https://t.me/mensedsu").strip()
DSU_WEBSITE_URL = os.environ.get("DSU_WEBSITE_URL", "https://www.dsu.toscana.it").strip()
DSU_RATES_URL = os.environ.get(
    "DSU_RATES_URL",
    "https://www.dsu.toscana.it/-/tariffa-agevolata-su-base-isee",
).strip()
DSU_STUDENT_DESK_URL = os.environ.get("DSU_STUDENT_DESK_URL", "https://sportellostudente.dsu.toscana.it/").strip()
DSU_INSTAGRAM_URL = os.environ.get("DSU_INSTAGRAM_URL", "https://www.instagram.com/dsutoscana/").strip()
DSU_FACEBOOK_URL = os.environ.get("DSU_FACEBOOK_URL", "https://www.facebook.com/dsutoscana").strip()
DSU_WHATSAPP_URL = os.environ.get(
    "DSU_WHATSAPP_URL",
    "https://www.whatsapp.com/channel/0029Vb5mhtEKrWQsuxlBw73k",
).strip()
DSU_TELEGRAM_URL = os.environ.get("DSU_TELEGRAM_URL", "https://t.me/DSUToscana").strip()

# --- Asset Condivisi (xunipibot/core) ---
INLINE_THUMBNAIL_SIZE = int(os.environ.get("INLINE_THUMBNAIL_SIZE", "48"))
ASSETS_BASE_URL = os.environ.get(
    "ASSETS_BASE_URL",
    "https://raw.githubusercontent.com/xunipibot/core",
).rstrip("/")
ASSETS_REF = os.environ.get("ASSETS_REF", "main").strip()
ASSETS_ICONS_VERSION = os.environ.get("ASSETS_ICONS_VERSION", "20261219_v1").strip()
ASSETS_NUMBERS_VERSION = os.environ.get("ASSETS_NUMBERS_VERSION", "20261219_v1").strip()

# --- HTTP Client & Cache Limits (Render 512MB RAM) ---
HTTP_TIMEOUT_SECONDS = float(os.environ.get("HTTP_TIMEOUT_SECONDS", "6.0"))
HTTP_CONNECT_TIMEOUT_SECONDS = float(os.environ.get("HTTP_CONNECT_TIMEOUT_SECONDS", "3.0"))
HTTP_MAX_CONNECTIONS = int(os.environ.get("HTTP_MAX_CONNECTIONS", "30"))
HTTP_MAX_KEEPALIVE = int(os.environ.get("HTTP_MAX_KEEPALIVE", "15"))
DATA_CACHE_TTL_SECONDS = int(os.environ.get("DATA_CACHE_TTL_SECONDS", "86400"))
DAILY_REFRESH_HOUR = int(os.environ.get("DAILY_REFRESH_HOUR", "0"))
DAILY_REFRESH_MINUTE = int(os.environ.get("DAILY_REFRESH_MINUTE", "15"))
UI_CACHE_MAX_SIZE = int(os.environ.get("UI_CACHE_MAX_SIZE", "300"))
USER_CACHE_MAX_SIZE = int(os.environ.get("USER_CACHE_MAX_SIZE", "800"))

ROME_TZ = ZoneInfo("Europe/Rome")
DINNER_SWITCH_TIME = dt_time(15, 0)


# ==============================================================================
# 2. INFRASTRUTTURA RUNTIME: HEALTHCHECK HTTP, KEEP-ALIVE & HTTP CLIENT
# ==============================================================================

_KEEPALIVE_FIRST_DELAY_SECONDS = 30
_KEEPALIVE_TIMEOUT = httpx.Timeout(15.0, connect=5.0)
_KEEPALIVE_RETRY_DELAYS = (0, 2, 5)
_LOCALHOST_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1"})

_BOT_POLLING_ACTIVE = False
_LAST_KEEPALIVE_STATUS: Optional[int] = None
_healthcheck_server: Optional[ThreadingHTTPServer] = None
_keepalive_task: Optional[asyncio.Task] = None
_http_client: Optional[httpx.AsyncClient] = None


class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class RenderHealthCheckHandler(BaseHTTPRequestHandler):
    """Healthcheck HTTP minimale per port binding e monitoraggio su Render."""

    def _write_health_response(self, head_only: bool = False) -> None:
        status_code = 200 if _BOT_POLLING_ACTIVE else 503
        body = (
            f"OK: {BOT_SERVICE_NAME} is running (keepalive_status={_LAST_KEEPALIVE_STATUS})\n"
            if _BOT_POLLING_ACTIVE
            else f"ERROR: {BOT_SERVICE_NAME} polling not active\n"
        ).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def do_GET(self) -> None:
        self._write_health_response(head_only=False)

    def do_HEAD(self) -> None:
        self._write_health_response(head_only=True)

    def log_message(self, format: str, *args: Any) -> None:
        pass


def start_healthcheck_server() -> None:
    """Avvia il server HTTP di healthcheck in background quando $PORT è impostata."""
    global _healthcheck_server
    if _healthcheck_server is not None:
        return
    port_env = (os.environ.get("PORT") or "").strip()
    if not port_env:
        return
    try:
        port = int(port_env)
        _healthcheck_server = _ReusableThreadingHTTPServer(("0.0.0.0", port), RenderHealthCheckHandler)
        threading.Thread(
            target=_healthcheck_server.serve_forever,
            name="healthcheck-http",
            daemon=True,
        ).start()
        logger.info(f"Healthcheck HTTP attivo su 0.0.0.0:{port}")
    except Exception as e:
        logger.warning(f"Impossibile avviare healthcheck HTTP su porta {port_env}: {e}")


def stop_healthcheck_server() -> None:
    """Chiude in modo pulito il server HTTP di healthcheck."""
    global _healthcheck_server
    srv = _healthcheck_server
    _healthcheck_server = None
    if srv is None:
        return
    try:
        srv.shutdown()
        srv.server_close()
    except Exception:
        pass


def resolve_keepalive_url() -> Optional[str]:
    """Risolve l'URL pubblico esterno per il keep-alive (rifiuta localhost/loopback)."""
    raw = (
        os.environ.get("RENDER_EXTERNAL_URL")
        or os.environ.get("BOT_RENDER_URL")
        or os.environ.get("PING_URL")
        or os.environ.get("RENDER_EXTERNAL_HOSTNAME")
        or BOT_RENDER_URL
        or ""
    ).strip()
    if not raw:
        return None
    if not raw.startswith(("http://", "https://")):
        raw = f"https://{raw}"
    host = (urlparse(raw).hostname or "").lower()
    if not host or host in _LOCALHOST_HOSTS:
        return None
    return f"{raw.rstrip('/')}/"


async def ping_keepalive_once(url: Optional[str] = None) -> bool:
    """Esegue un ping HTTP GET verso l'URL pubblico con retry/backoff (zero fallback localhost)."""
    global _LAST_KEEPALIVE_STATUS

    target_url = url or resolve_keepalive_url()
    if not target_url:
        return False

    headers = {"User-Agent": f"{BOT_SERVICE_NAME}-keepalive/1.0"}
    last_err: Optional[str] = None
    attempts_done = 0
    total_attempts = len(_KEEPALIVE_RETRY_DELAYS)

    async with httpx.AsyncClient(
        timeout=_KEEPALIVE_TIMEOUT,
        follow_redirects=True,
        headers=headers,
    ) as client:
        for attempts_done, delay in enumerate(_KEEPALIVE_RETRY_DELAYS, start=1):
            if delay:
                await asyncio.sleep(delay)
            try:
                resp = await client.get(target_url)
                _LAST_KEEPALIVE_STATUS = resp.status_code
                if 200 <= resp.status_code < 400:
                    logger.info(f"Keep-alive OK ({target_url}): HTTP {resp.status_code}")
                    return True
                last_err = f"HTTP {resp.status_code}"
                if resp.status_code < 500 and resp.status_code != 429:
                    break
                logger.warning(f"Keep-alive {last_err} ({target_url}, tentativo {attempts_done}/{total_attempts})")
            except httpx.HTTPError as e:
                last_err = str(e)
                logger.warning(f"Keep-alive errore ({target_url}, tentativo {attempts_done}/{total_attempts}): {e}")

    logger.error(f"Keep-alive fallito ({target_url}, tentativi={attempts_done}): {last_err}")
    return False


async def _keepalive_loop(url: str, interval_seconds: int = KEEPALIVE_INTERVAL_SECONDS) -> None:
    """Loop asincrono a cadenza fissa per prevenire lo sleep su Render."""
    await asyncio.sleep(_KEEPALIVE_FIRST_DELAY_SECONDS)
    while _BOT_POLLING_ACTIVE:
        started_at = time.monotonic()
        try:
            await ping_keepalive_once(url)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"Errore imprevisto nel keep-alive loop: {e}")
        elapsed = time.monotonic() - started_at
        await asyncio.sleep(max(1.0, interval_seconds - elapsed))


def start_keepalive_task() -> Optional[asyncio.Task]:
    """Avvia il task di keep-alive solo se è configurato un URL pubblico valido."""
    global _keepalive_task
    if _keepalive_task and not _keepalive_task.done():
        return _keepalive_task
    url = resolve_keepalive_url()
    if not url:
        if os.environ.get("PORT"):
            logger.warning(
                "Keep-alive disabilitato: nessun URL pubblico valido configurato "
                "(RENDER_EXTERNAL_URL / BOT_RENDER_URL / PING_URL)."
            )
        return None
    _keepalive_task = asyncio.create_task(_keepalive_loop(url), name="render-keepalive")
    logger.info(f"Keep-alive attivo verso {url} ogni {KEEPALIVE_INTERVAL_SECONDS}s.")
    return _keepalive_task


async def stop_keepalive_task() -> None:
    """Cancella in modo pulito il task di keep-alive allo spegnimento."""
    global _keepalive_task
    task = _keepalive_task
    _keepalive_task = None
    if task and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


def get_http_client() -> httpx.AsyncClient:
    """Restituisce il client httpx.AsyncClient singleton con connection pooling."""
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(HTTP_TIMEOUT_SECONDS, connect=HTTP_CONNECT_TIMEOUT_SECONDS),
            limits=httpx.Limits(max_connections=HTTP_MAX_CONNECTIONS, max_keepalive_connections=HTTP_MAX_KEEPALIVE),
        )
    return _http_client


def get_worker_headers() -> Dict[str, str]:
    """Genera gli header di autenticazione riservati al bot Telegram per il Cloudflare Worker."""
    secret = (BOT_SECRET or "").strip()
    headers = {"Content-Type": "application/json"}
    if secret:
        headers["Authorization"] = f"Bearer {secret}"
        headers["X-Bot-Secret"] = secret
    return headers


def build_asset_url(rel_path: str, ref: Optional[str] = None, version: Optional[str] = None) -> str:
    """Costruisce l'URL pubblico di un asset condiviso a partire da xunipibot/core."""
    clean_rel = rel_path.lstrip("/")
    chosen_ref = (ref or ASSETS_REF).strip("/")
    url = f"{ASSETS_BASE_URL}/{chosen_ref}/{clean_rel}"
    if version:
        url = f"{url}?v={version}"
    return url


def get_number_badge_url(days_diff: int) -> str:
    """Restituisce l'URL del badge numerico condiviso (0..100) da xunipibot/core."""
    clamped = max(0, min(100, int(days_diff)))
    return build_asset_url(f"assets/numbers/{clamped}.png", version=ASSETS_NUMBERS_VERSION)


ICONS: Dict[str, str] = {
    "tutte": build_asset_url("assets/icons/tutte.png", version=ASSETS_ICONS_VERSION),
    "mensa": build_asset_url("assets/icons/mensa.png", version=ASSETS_ICONS_VERSION),
    "info": build_asset_url("assets/icons/info.png", version=ASSETS_ICONS_VERSION),
    "instagram": build_asset_url("assets/icons/instagram.png", version=ASSETS_ICONS_VERSION),
    "github": build_asset_url("assets/icons/github.png", version=ASSETS_ICONS_VERSION),
    "table": build_asset_url("assets/icons/table.png", version=ASSETS_ICONS_VERSION),
    "money": build_asset_url("assets/icons/money.png", version=ASSETS_ICONS_VERSION),
    "link": build_asset_url("assets/icons/link.png", version=ASSETS_ICONS_VERSION),
}


def _prune_cache(cache_dict: dict, max_size: int) -> None:
    """Limita la dimensione di una cache in RAM eliminando gli elementi più vecchi."""
    if len(cache_dict) < max_size:
        return
    overflow = len(cache_dict) - max_size + 1
    for key in list(cache_dict.keys())[:overflow]:
        cache_dict.pop(key, None)


def _truncate_utf8(text: str, max_bytes: int) -> str:
    """Tronca una stringa senza superare il limite in byte UTF-8 (sicuro per callback_data <= 64B)."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


_MD_V1_ESCAPE_RE = re.compile(r"([_*`\[\]])")


def _escape_md(text: str) -> str:
    """Escape minimale dei metacaratteri Markdown v1 per rendere sicuri i fallback testuali."""
    return _MD_V1_ESCAPE_RE.sub(r"\\\1", str(text))


def _parse_slot_hour(slot: Any) -> Optional[int]:
    """Estrae l'ora iniziale da una fascia oraria 'HH:MM-HH:MM' senza sollevare eccezioni."""
    if not isinstance(slot, str) or ":" not in slot:
        return None
    try:
        return int(slot.split(":", 1)[0].strip())
    except ValueError:
        return None


# ==============================================================================
# 3. DATA & API CLIENT (CLOUDFLARE WORKER / D1)
# ==============================================================================

_USER_LANG: Dict[int, str] = {}
_USER_LANG_MISS_TS: Dict[int, float] = {}
_USER_LANG_MISS_TTL_SECONDS = int(os.environ.get("USER_LANG_MISS_TTL_SECONDS", "300"))
_SYNCED_USERS_TS: Dict[int, float] = {}
_USER_SYNC_TTL_SECONDS = int(os.environ.get("USER_SYNC_TTL_SECONDS", "86400"))
_USER_SYNC_RETRY_SECONDS = 300
_BG_TASKS: set = set()
_DISH_TOKEN_MAP: Dict[str, str] = {}
_DISH_ID_TO_NAME: Dict[str, str] = {}
_DISH_TOKEN_MAX_SIZE = int(os.environ.get("DISH_TOKEN_MAX_SIZE", "600"))
_DATA_RETRY_COOLDOWN_SECONDS = int(os.environ.get("DATA_RETRY_COOLDOWN_SECONDS", "30"))
_LAST_DATA_REFRESH_TS: float = 0.0
_LAST_DATA_REFRESH_DATE: Optional[str] = None
_LAST_DATA_ATTEMPT_TS: float = 0.0
_LAST_DATA_ETAG: Optional[str] = None
_DATA_VERSION: str = "0"
_UI_CACHE: Dict[Tuple[Any, ...], Tuple[list, str, Optional[InlineKeyboardMarkup]]] = {}
_data_refresh_task: Optional[asyncio.Task] = None


def invalidate_data_caches() -> None:
    """Invalida la cache condivisa della UI renderizzata quando cambiano i dati."""
    _UI_CACHE.clear()


def _ui_cache_get(key: Tuple[Any, ...]) -> Optional[Tuple[list, str, Optional[InlineKeyboardMarkup]]]:
    return _UI_CACHE.get(key)


def _ui_cache_set(
    key: Tuple[Any, ...],
    value: Tuple[list, str, Optional[InlineKeyboardMarkup]],
) -> Tuple[list, str, Optional[InlineKeyboardMarkup]]:
    _prune_cache(_UI_CACHE, UI_CACHE_MAX_SIZE)
    _UI_CACHE[key] = value
    return value

MENU: Dict[str, Any] = {}
CANTEENS_FULL: List[Dict[str, Any]] = []
CANTEENS: Dict[str, str] = {}
FESTE: Dict[str, Any] = {}
RATES: List[Dict[str, Any]] = []
DB_I18N_MAP: Dict[str, Dict[str, Any]] = {}


def tr_db(entity_type: str, entity_id: str, field: str, lang: str, fallback: Any = "") -> Any:
    """Risolve una traduzione DB dalla cache /api/bootstrap con fallback lang -> en -> fallback."""
    lang_norm = resolve_lang(lang)
    if lang_norm == DEFAULT_LANG:
        return fallback
    key = f"{entity_type}|{entity_id}|{field}"
    for cand in (lang_norm, "en"):
        lang_bucket = DB_I18N_MAP.get(cand)
        if isinstance(lang_bucket, dict):
            val = lang_bucket.get(key)
            if val is not None and val != "":
                return val
    return fallback


def _index_menu_dish_ids(menu_data: Dict[str, Any]) -> None:
    """Indicizza la mappa dsu_piatto_id -> nome piatto per callback compatti e affidabili."""
    _DISH_ID_TO_NAME.clear()
    for day_menu in menu_data.values():
        if not isinstance(day_menu, dict):
            continue
        for meal in ("Pranzo", "Cena"):
            meal_data = day_menu.get(meal)
            if not isinstance(meal_data, dict):
                continue
            for dishes in meal_data.values():
                if not isinstance(dishes, list):
                    continue
                for d in dishes:
                    if not isinstance(d, dict):
                        continue
                    d_name = str(d.get("name") or "").strip().upper()
                    dsu_id = d.get("dsu_piatto_id")
                    if dsu_id is not None and d_name:
                        _DISH_ID_TO_NAME[str(dsu_id)] = d_name


def _make_dish_refresh_callback(
    dish_name: str,
    dish_id: Optional[Any] = None,
) -> str:
    """Costruisce un callback_data <= 64 byte per aggiornare la scheda piatto senza troncamenti."""
    if dish_id is not None:
        id_str = str(dish_id).strip()
        if id_str and id_str.isdigit():
            _prune_cache(_DISH_ID_TO_NAME, _DISH_TOKEN_MAX_SIZE)
            _DISH_ID_TO_NAME[id_str] = dish_name.strip().upper()
            return f"upd_id|{id_str}"

    clean_name = dish_name.strip().upper().replace("|", " ")
    candidate = f"upd|{clean_name}"
    if len(candidate.encode("utf-8")) <= 64:
        return candidate

    token = hashlib.sha1(clean_name.encode("utf-8")).hexdigest()[:12]
    _prune_cache(_DISH_TOKEN_MAP, _DISH_TOKEN_MAX_SIZE)
    _DISH_TOKEN_MAP[token] = dish_name.strip().upper()
    return f"upd_t|{token}"


def seconds_until_next_refresh(
    now_dt: Optional[datetime] = None,
    refresh_hour: int = DAILY_REFRESH_HOUR,
    refresh_minute: int = DAILY_REFRESH_MINUTE,
) -> float:
    """Calcola i secondi reali (sicuro con cambio ora legale/solare) fino al prossimo refresh giornaliero Europe/Rome."""
    if now_dt is None:
        ref = now_rome()
    elif now_dt.tzinfo is None:
        ref = now_dt.replace(tzinfo=ROME_TZ)
    else:
        ref = now_dt.astimezone(ROME_TZ)

    next_run = datetime.combine(ref.date(), dt_time(refresh_hour, refresh_minute), tzinfo=ROME_TZ)
    if next_run.timestamp() <= ref.timestamp():
        next_run = datetime.combine(ref.date() + timedelta(days=1), dt_time(refresh_hour, refresh_minute), tzinfo=ROME_TZ)
    return max(1.0, next_run.timestamp() - ref.timestamp())


async def refresh_data_from_worker(force: bool = False, bypass_ttl: bool = False) -> bool:
    """Aggiorna menu/mense/feste/tariffe dal Cloudflare Worker (/api/bootstrap)."""
    global MENU, CANTEENS_FULL, CANTEENS, FESTE, RATES, DB_I18N_MAP
    global _LAST_DATA_REFRESH_TS, _LAST_DATA_REFRESH_DATE, _LAST_DATA_ATTEMPT_TS, _LAST_DATA_ETAG, _DATA_VERSION

    if not ENABLE_WORKER_API:
        return False

    now_mono = time.monotonic()
    today_iso = now_rome().date().isoformat()
    if not force:
        if not bypass_ttl and _LAST_DATA_REFRESH_DATE == today_iso and _LAST_DATA_REFRESH_TS and (
            now_mono - _LAST_DATA_REFRESH_TS
        ) < DATA_CACHE_TTL_SECONDS:
            return False
        if _LAST_DATA_ATTEMPT_TS and (now_mono - _LAST_DATA_ATTEMPT_TS) < _DATA_RETRY_COOLDOWN_SECONDS:
            return False

    _LAST_DATA_ATTEMPT_TS = now_mono
    headers = get_worker_headers()
    if _LAST_DATA_ETAG and not force:
        headers["If-None-Match"] = _LAST_DATA_ETAG

    try:
        client = get_http_client()
        resp = await client.get(
            f"{CLOUDFLARE_WORKER_URL}/api/bootstrap",
            params={"site": SITE_ID, "lang": "it"},
            headers=headers,
        )
        if resp.status_code == 304:
            _LAST_DATA_REFRESH_TS = now_mono
            _LAST_DATA_REFRESH_DATE = today_iso
            return False
        if resp.status_code != 200:
            logger.warning(f"Bootstrap Worker HTTP {resp.status_code}")
            return False
        payload = resp.json()
        if not payload.get("ok"):
            logger.warning("Bootstrap Worker ha risposto con ok=false")
            return False

        etag = resp.headers.get("etag")
        new_version = str(payload.get("version") or etag or _DATA_VERSION)
        version_changed = (new_version != _DATA_VERSION) or (not CANTEENS_FULL)

        if isinstance(payload.get("menu"), dict):
            MENU = payload["menu"]
            _index_menu_dish_ids(MENU)
        if isinstance(payload.get("canteens"), list):
            # Mostra nel bot SOLO le mense che hanno un menù online
            CANTEENS_FULL = [
                c
                for c in payload["canteens"]
                if isinstance(c, dict) and c.get("id") and str(c.get("today_menu_url") or "").strip()
            ]
            CANTEENS = {c["id"]: c["name"] for c in CANTEENS_FULL}
        if isinstance(payload.get("feste"), dict):
            FESTE = {
                cid: entries
                for cid, entries in payload["feste"].items()
                if cid in CANTEENS
            }
        if isinstance(payload.get("rates"), list):
            RATES = payload["rates"]
        if isinstance(payload.get("translations"), dict):
            DB_I18N_MAP = payload["translations"]
        if etag:
            _LAST_DATA_ETAG = etag
        _LAST_DATA_REFRESH_TS = now_mono
        _LAST_DATA_REFRESH_DATE = today_iso
        if version_changed:
            _DATA_VERSION = new_version
            invalidate_data_caches()
            logger.info(f"Dati mense aggiornati da Cloudflare Worker (versione={_DATA_VERSION}), cache invalidate.")
        else:
            logger.info(f"Dati mense già alla versione {_DATA_VERSION}, cache mantenute.")
        return True
    except Exception as e:
        logger.warning(f"Fetch /api/bootstrap fallito, mantengo cache in memoria: {e}")
        return False


async def ensure_data_fresh() -> None:
    """Garantisce che i dati siano caricati e sincronizzati al cambio giorno (00:00 Europe/Rome)."""
    if not ENABLE_WORKER_API:
        return
    today_iso = now_rome().date().isoformat()
    is_empty = not CANTEENS_FULL
    is_new_day = _LAST_DATA_REFRESH_DATE != today_iso
    if is_empty or is_new_day:
        await refresh_data_from_worker(force=False, bypass_ttl=is_new_day)


async def _data_refresh_loop() -> None:
    """Loop asincrono sincronizzato alle 00:00 (Europe/Rome) per controllare nuovi dati via ETag."""
    while _BOT_POLLING_ACTIVE:
        wait_seconds = seconds_until_next_refresh()
        logger.info(
            f"Prossimo refresh dati giornaliero programmato alle "
            f"{DAILY_REFRESH_HOUR:02d}:{DAILY_REFRESH_MINUTE:02d} Europe/Rome (tra {int(wait_seconds)}s)."
        )
        await asyncio.sleep(wait_seconds)
        if not _BOT_POLLING_ACTIVE:
            break
        try:
            await refresh_data_from_worker(force=False, bypass_ttl=True)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"Errore imprevisto nel data refresh loop: {e}")


def start_data_refresh_task() -> Optional[asyncio.Task]:
    """Avvia il task periodico di sincronizzazione dati dal Worker."""
    global _data_refresh_task
    if not ENABLE_WORKER_API:
        return None
    if _data_refresh_task and not _data_refresh_task.done():
        return _data_refresh_task
    _data_refresh_task = asyncio.create_task(_data_refresh_loop(), name="worker-data-refresh")
    return _data_refresh_task


async def stop_data_refresh_task() -> None:
    """Cancella in modo pulito il task periodico di refresh dati."""
    global _data_refresh_task
    task = _data_refresh_task
    _data_refresh_task = None
    if task and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def get_user_lang(
    telegram_id: int,
    telegram_lang_code: Optional[str] = None,
) -> str:
    """Risolve la lingua utente (gruppi sempre in italiano) da cache o Cloudflare D1."""
    if telegram_id < 0:
        return DEFAULT_LANG
    if telegram_id in _USER_LANG:
        return _USER_LANG[telegram_id]
    fallback = resolve_lang(None, telegram_lang_code)
    now_mono = time.monotonic()
    miss_ts = _USER_LANG_MISS_TS.get(telegram_id)
    if miss_ts and (now_mono - miss_ts) < _USER_LANG_MISS_TTL_SECONDS:
        return fallback
    if ENABLE_WORKER_API:
        try:
            client = get_http_client()
            resp = await client.get(
                f"{CLOUDFLARE_WORKER_URL}/api/user/settings",
                params={"telegram_id": str(telegram_id)},
                headers=get_worker_headers(),
                timeout=2.0,
            )
            if resp.status_code == 200:
                data = resp.json()
                if data.get("ok") and data.get("has_profile") and data.get("lang"):
                    resolved = resolve_lang(data.get("lang"), telegram_lang_code)
                    _prune_cache(_USER_LANG, USER_CACHE_MAX_SIZE)
                    _USER_LANG[telegram_id] = resolved
                    _USER_LANG_MISS_TS.pop(telegram_id, None)
                    return resolved
            _prune_cache(_USER_LANG_MISS_TS, USER_CACHE_MAX_SIZE)
            _USER_LANG_MISS_TS[telegram_id] = now_mono
        except Exception as e:
            _prune_cache(_USER_LANG_MISS_TS, USER_CACHE_MAX_SIZE)
            _USER_LANG_MISS_TS[telegram_id] = now_mono
            logger.debug(f"Lettura lingua utente {telegram_id} fallita: {e}")
    return fallback


async def sync_user_profile_to_worker(
    telegram_id: int,
    username: Optional[str] = None,
    first_name: Optional[str] = None,
    lang: Optional[str] = None,
    detected_lang: Optional[str] = None,
) -> Tuple[bool, str]:
    """Sincronizza lingua/profilo utente su Cloudflare D1 senza sovrascrivere preferenze manuali."""
    is_group_id = telegram_id < 0
    if is_group_id:
        return False, DEFAULT_LANG

    fallback_lang = resolve_lang(lang or _USER_LANG.get(telegram_id), detected_lang)
    if lang is not None:
        _prune_cache(_USER_LANG, USER_CACHE_MAX_SIZE)
        _USER_LANG[telegram_id] = resolve_lang(lang)
        _USER_LANG_MISS_TS.pop(telegram_id, None)

    if not ENABLE_WORKER_API:
        return False, _USER_LANG.get(telegram_id, fallback_lang)

    payload: Dict[str, Any] = {"telegram_id": telegram_id}
    if username is not None:
        payload["username"] = username
    if first_name is not None:
        payload["first_name"] = first_name
    if lang is not None:
        payload["lang"] = resolve_lang(lang)
    if detected_lang is not None:
        payload["detected_lang"] = resolve_lang(detected_lang)

    try:
        client = get_http_client()
        resp = await client.post(
            f"{CLOUDFLARE_WORKER_URL}/api/user/settings",
            json=payload,
            headers=get_worker_headers(),
            timeout=3.0,
        )
        if resp.status_code == 200:
            data = resp.json()
            if data.get("ok"):
                resolved = resolve_lang(
                    data.get("lang") or lang or _USER_LANG.get(telegram_id),
                    detected_lang,
                )
                _prune_cache(_USER_LANG, USER_CACHE_MAX_SIZE)
                _USER_LANG[telegram_id] = resolved
                _USER_LANG_MISS_TS.pop(telegram_id, None)
                _prune_cache(_SYNCED_USERS_TS, USER_CACHE_MAX_SIZE)
                _SYNCED_USERS_TS[telegram_id] = time.monotonic()
                return True, resolved
    except Exception as e:
        logger.warning(f"Sync profilo su Cloudflare D1 fallito ({telegram_id}): {e}")
    return False, _USER_LANG.get(telegram_id, fallback_lang)


def schedule_user_sync(user: Any) -> bool:
    """Registra/aggiorna in background qualsiasi utente che interagisce col bot (max 1 sync ogni 24h)."""
    if not ENABLE_WORKER_API or user is None:
        return False
    if getattr(user, "is_bot", False):
        return False
    user_id = getattr(user, "id", None)
    if not isinstance(user_id, int) or user_id <= 0:
        return False

    now_mono = time.monotonic()
    last_ts = _SYNCED_USERS_TS.get(user_id)
    if last_ts is not None and (now_mono - last_ts) < _USER_SYNC_TTL_SECONDS:
        return False

    # Prenota lo slot per evitare richieste duplicate su click ravvicinati
    _prune_cache(_SYNCED_USERS_TS, USER_CACHE_MAX_SIZE)
    _SYNCED_USERS_TS[user_id] = now_mono

    detected = resolve_lang(None, getattr(user, "language_code", None))
    username = getattr(user, "username", None)
    first_name = getattr(user, "first_name", None)

    async def _run_sync() -> None:
        ok, _ = await sync_user_profile_to_worker(
            telegram_id=user_id,
            username=username,
            first_name=first_name,
            detected_lang=detected,
        )
        if not ok:
            # In caso di errore, riprova dopo _USER_SYNC_RETRY_SECONDS invece di 24h
            _SYNCED_USERS_TS[user_id] = time.monotonic() - _USER_SYNC_TTL_SECONDS + _USER_SYNC_RETRY_SECONDS

    task = asyncio.create_task(_run_sync(), name=f"sync-user-{user_id}")
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)
    return True


async def track_any_user_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Intercetta ogni update (comandi, bottoni, tastiera, inline, menzioni) per registrare anche i vecchi utenti."""
    user = update.effective_user
    if user:
        schedule_user_sync(user)


def now_rome() -> datetime:
    """Restituisce la data/ora corrente nel fuso Europe/Rome."""
    return datetime.now(ROME_TZ)


def current_meal_type(now_dt: Optional[datetime] = None) -> str:
    """Restituisce 'Pranzo' o 'Cena' in base all'orario italiano."""
    ref = now_dt or now_rome()
    return "Cena" if ref.time() >= DINNER_SWITCH_TIME else "Pranzo"


def get_holiday_status(canteen_id: str, date_obj) -> str:
    for f_period in FESTE.get(canteen_id, []):
        try:
            start_date = datetime.strptime(f_period["start_date"], "%Y-%m-%d").date()
            end_date = datetime.strptime(f_period["end_date"], "%Y-%m-%d").date()
            if start_date <= date_obj <= end_date:
                return f_period.get("status", "normal")
        except Exception:
            continue
    return "normal"


def get_canteen_meal_availability(canteen_id: str, date_obj) -> Tuple[bool, bool]:
    """Restituisce (ha_pranzo, ha_cena) per la mensa nella data specificata."""
    canteen = next((c for c in CANTEENS_FULL if c.get("id") == canteen_id), None)
    if not canteen:
        return False, False
    day_idx = date_obj.weekday()
    slots = canteen.get("opening_hours", {}).get("mensa", {}).get(str(day_idx), [])
    parsed_hours = [h for s in slots if (h := _parse_slot_hour(s)) is not None]
    has_lunch = any(h < 16 for h in parsed_hours)
    has_dinner = any(h >= 16 for h in parsed_hours)
    day_status = get_holiday_status(canteen_id, date_obj)
    if day_status == "closed":
        return False, False
    if day_status == "lunch_only":
        has_dinner = False
    elif day_status == "dinner_only":
        has_lunch = False
    return has_lunch, has_dinner


def get_holiday_note(canteen_id: str, date_obj, lang: str = DEFAULT_LANG) -> str:
    """Restituisce eventuale nota localizzata su chiusure/aperture straordinarie per la data."""
    lang_norm = resolve_lang(lang)
    for f_period in FESTE.get(canteen_id, []):
        try:
            start_date = datetime.strptime(f_period["start_date"], "%Y-%m-%d").date()
            end_date = datetime.strptime(f_period["end_date"], "%Y-%m-%d").date()
            if start_date <= date_obj <= end_date:
                cl_key = f"{canteen_id}:{f_period['start_date']}:{f_period['end_date']}"
                fb = f_period.get("note_en") if lang_norm == "en" else f_period.get("note_it")
                base_note = str(fb or f_period.get("note_it") or f_period.get("note_en") or "").strip()
                return str(tr_db("closure", cl_key, "note", lang_norm, base_note)).strip()
        except Exception:
            continue
    return ""


def get_future_closures_text(
    canteen_id: str,
    target_date,
    lang: str = DEFAULT_LANG,
    max_days_ahead: Optional[int] = None,
) -> str:
    """Restituisce gli avvisi localizzati sulle chiusure/variazioni attive o future per la mensa."""
    lang_norm = resolve_lang(lang)
    horizon = target_date + timedelta(days=max_days_ahead) if max_days_ahead is not None else None
    lines: List[str] = []
    for f_period in FESTE.get(canteen_id, []):
        try:
            start_date = datetime.strptime(f_period["start_date"], "%Y-%m-%d").date()
            end_date = datetime.strptime(f_period["end_date"], "%Y-%m-%d").date()
            if end_date < target_date:
                continue
            if horizon is not None and start_date > horizon:
                continue
            status = f_period.get("status", "normal")
            cl_key = f"{canteen_id}:{f_period['start_date']}:{f_period['end_date']}"
            base_note = str(
                (f_period.get("note_en") if lang_norm == "en" else f_period.get("note_it"))
                or f_period.get("note_it")
                or f_period.get("note_en")
                or ""
            ).strip()
            note = str(tr_db("closure", cl_key, "note", lang_norm, base_note)).strip()
            if status == "closed":
                if start_date == end_date:
                    label = (
                        f"Chiusa il {start_date.strftime('%d/%m')}"
                        if lang_norm == "it"
                        else f"Closed on {start_date.strftime('%d/%m')}"
                    )
                else:
                    label = t(
                        "menu.future_closure",
                        lang_norm,
                        start=start_date.strftime("%d/%m"),
                        end=end_date.strftime("%d/%m"),
                    )
                if note:
                    label = f"{label} ({note})"
                lines.append(label)
            elif note:
                if start_date == end_date:
                    date_txt = start_date.strftime("%d/%m")
                else:
                    date_txt = f"{start_date.strftime('%d/%m')}-{end_date.strftime('%d/%m')}"
                lines.append(f"{date_txt}: {note}")
        except Exception:
            continue
    return "\n".join(lines)


def get_rates_for_isee(isee_value: float) -> Optional[Dict[str, Any]]:
    """Trova la fascia di prezzo corrispondente al valore ISEE."""
    if isee_value < 0:
        return None
    for band in RATES:
        min_i = band.get("min_isee")
        max_i = band.get("max_isee")
        if band.get("scholarship"):
            continue
        match = True
        if min_i is not None:
            if min_i == 0:
                if isee_value < 0:
                    match = False
            elif isee_value <= min_i:
                match = False
        if max_i is not None and match and isee_value > max_i:
            match = False
        if match:
            return band
    return None


def collect_dish_occurrences(dish_name: str, today_date=None) -> List[Dict[str, Any]]:
    """Raccoglie le occorrenze future di un piatto nei menù pubblicati."""
    target_clean = dish_name.strip().upper()
    today = today_date or now_rome().date()
    occurrences: List[Dict[str, Any]] = []

    for date_str in sorted(MENU.keys()):
        try:
            menu_date = datetime.strptime(date_str, "%Y-%m-%d").date()
        except ValueError:
            continue
        if menu_date < today:
            continue
        days_diff = (menu_date - today).days
        day_menu = MENU.get(date_str)
        if not isinstance(day_menu, dict):
            continue

        for meal in ("Pranzo", "Cena"):
            meal_data = day_menu.get(meal)
            if not isinstance(meal_data, dict):
                continue
            found_canteens: List[str] = []
            found = False
            for cat_dishes in meal_data.values():
                if not isinstance(cat_dishes, list):
                    continue
                for d in cat_dishes:
                    if isinstance(d, dict):
                        d_name = str(d.get("name") or "").strip().upper()
                        d_canteens = d.get("available_at", [])
                    else:
                        d_name = str(d or "").strip().upper()
                        d_canteens = []
                    if d_name == target_clean:
                        found = True
                        if d_canteens:
                            found_canteens.extend(d_canteens)
            if found:
                occurrences.append({
                    "date": menu_date,
                    "diff": days_diff,
                    "meal": meal,
                    "canteens": sorted(set(found_canteens)),
                })
    return occurrences


# ==============================================================================
# 4. DELIVERY HELPERS (RICH MESSAGES, EFFIMERI, TOPIC FORUM, FALLBACK)
# ==============================================================================

class CustomInputRichMessageContent:
    """Rappresenta InputRichMessageContent per Telegram Bot API 10.x nei risultati inline."""

    def __init__(self, blocks: list):
        self.blocks = blocks

    def to_dict(self, recursive: bool = True) -> Dict[str, Any]:
        return {
            "rich_message": {
                "blocks": self.blocks,
            }
        }


def _get_ephemeral_id(message) -> Optional[Any]:
    eph_id = getattr(message, "ephemeral_message_id", None)
    if eph_id:
        return eph_id
    api_kw = getattr(message, "api_kwargs", {}) or {}
    return api_kw.get("ephemeral_message_id")


def _get_topic_thread_id(message, chat=None) -> Optional[int]:
    """Estrae il message_thread_id del topic nei gruppi forum (escludendo General)."""
    if not message:
        return None
    tid = getattr(message, "message_thread_id", None)
    is_topic = bool(getattr(message, "is_topic_message", False))
    is_forum = bool(getattr(chat, "is_forum", False)) if chat else False
    if is_topic and tid:
        return int(tid)
    if is_forum and tid and int(tid) != 1:
        return int(tid)
    return None


def _rich_blockquote(text: str) -> Dict[str, Any]:
    return {
        "type": "blockquote",
        "blocks": [{"type": "paragraph", "text": text}],
    }


def _make_rich_button_blocks(rows: List[List[Dict[str, str]]]) -> List[Dict[str, Any]]:
    return [
        {"type": "buttons", "align": "center", "buttons": row}
        for row in rows
        if row
    ]


def _inline_markup_to_rich_blocks(markup) -> List[Dict[str, Any]]:
    rows = getattr(markup, "inline_keyboard", None)
    if not rows and isinstance(markup, dict):
        rows = markup.get("inline_keyboard")
    if not rows:
        return []
    rich_rows: List[List[Dict[str, str]]] = []
    for row in rows:
        r_btns: List[Dict[str, str]] = []
        for btn in row:
            b_dict = btn.to_dict() if hasattr(btn, "to_dict") else dict(btn)
            text = str(b_dict.get("text") or "")
            if not text:
                continue
            item: Dict[str, str] = {"text": text}
            for k in ("callback_data", "url", "switch_inline_query_current_chat"):
                if k in b_dict and b_dict[k] is not None:
                    item[k] = str(b_dict[k])
                    break
            r_btns.append(item)
        if r_btns:
            rich_rows.append(r_btns)
    return _make_rich_button_blocks(rich_rows)


def _rich_rows_to_inline_markup(rows: List[List[Dict[str, str]]]) -> InlineKeyboardMarkup:
    kb_rows: List[List[InlineKeyboardButton]] = []
    for row in rows:
        if not row:
            continue
        kb_row: List[InlineKeyboardButton] = []
        for b in row:
            kw: Dict[str, Any] = {}
            if "callback_data" in b:
                kw["callback_data"] = b["callback_data"]
            elif "url" in b:
                kw["url"] = b["url"]
            elif "switch_inline_query_current_chat" in b:
                kw["switch_inline_query_current_chat"] = b["switch_inline_query_current_chat"]
            kb_row.append(InlineKeyboardButton(b["text"], **kw))
        kb_rows.append(kb_row)
    return InlineKeyboardMarkup(kb_rows)


def _collapse_rich_buttons(blocks: list) -> Optional[list]:
    btn_blocks = [b for b in blocks if b.get("type") == "buttons"]
    if len(btn_blocks) <= 1:
        return None
    non_btn = [b for b in blocks if b.get("type") != "buttons"]
    all_btns: List[Dict[str, Any]] = []
    for b in btn_blocks:
        all_btns.extend(b.get("buttons") or [])
    if all_btns:
        non_btn.append({"type": "buttons", "align": "center", "buttons": all_btns})
    return non_btn


async def send_rich_message_or_fallback(
    bot,
    chat_id: int,
    blocks: list,
    fallback_text: str,
    fallback_markup=None,
    user_id: Optional[int] = None,
    is_group: bool = False,
    allow_public_group: bool = False,
    message_thread_id: Optional[int] = None,
    reply_to_message_id: Optional[int] = None,
) -> None:
    """Invia un Rich Message (supportando topic forum, reply e messaggi effimeri) con fallback sicuro."""
    if is_group and not user_id and not allow_public_group:
        logger.warning("Tentativo di invio non effimero in gruppo bloccato (user_id mancante).")
        return

    has_rich_buttons = any(b.get("type") == "buttons" for b in blocks)
    tid = int(message_thread_id) if (message_thread_id and int(message_thread_id) > 1) else None
    reply_id = int(reply_to_message_id) if reply_to_message_id else None

    def _build_rich_payload(
        b_list: list,
        include_reply_markup: bool = True,
        thread_id: Optional[int] = tid,
        use_reply: bool = True,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "rich_message": {"blocks": b_list},
        }
        if thread_id:
            payload["message_thread_id"] = thread_id
        if use_reply and reply_id:
            payload["reply_parameters"] = {"message_id": reply_id}
        has_btns = any(b.get("type") == "buttons" for b in b_list)
        if include_reply_markup and not has_btns and fallback_markup:
            payload["reply_markup"] = (
                fallback_markup.to_dict() if hasattr(fallback_markup, "to_dict") else fallback_markup
            )
        if user_id:
            payload["ephemeral_message_parameters"] = {"receiver_user_id": user_id}
        return payload

    async def _try_send_rich(thread_id: Optional[int]) -> Optional[Exception]:
        try:
            await bot._post(
                "sendRichMessage",
                data=_build_rich_payload(blocks, include_reply_markup=True, thread_id=thread_id),
            )
            return None
        except Exception as e:
            last_err: Exception = e
            if not has_rich_buttons and fallback_markup:
                inline_blocks = _inline_markup_to_rich_blocks(fallback_markup)
                if inline_blocks:
                    expanded = list(blocks) + inline_blocks
                    for candidate in (expanded, _collapse_rich_buttons(expanded)):
                        if not candidate:
                            continue
                        try:
                            await bot._post(
                                "sendRichMessage",
                                data=_build_rich_payload(candidate, include_reply_markup=False, thread_id=thread_id),
                            )
                            return None
                        except Exception as e_in:
                            last_err = e_in
            else:
                collapsed = _collapse_rich_buttons(blocks)
                if collapsed:
                    try:
                        await bot._post(
                            "sendRichMessage",
                            data=_build_rich_payload(collapsed, include_reply_markup=False, thread_id=thread_id),
                        )
                        return None
                    except Exception as e_col:
                        last_err = e_col
            return last_err

    last_err = await _try_send_rich(tid)
    if last_err is None:
        return
    if tid and "thread" in str(last_err).lower():
        retry_err = await _try_send_rich(None)
        if retry_err is None:
            return
        last_err = retry_err

    logger.warning(f"sendRichMessage fallito ({last_err}), invio fallback standard.")
    send_kwargs: Dict[str, Any] = {}
    if tid:
        send_kwargs["message_thread_id"] = tid
    if reply_id:
        send_kwargs["reply_to_message_id"] = reply_id
    if user_id:
        send_kwargs["api_kwargs"] = {
            "ephemeral_message_parameters": {"receiver_user_id": user_id}
        }
    try:
        await bot.send_message(
            chat_id=chat_id,
            text=fallback_text,
            reply_markup=fallback_markup,
            parse_mode=ParseMode.MARKDOWN,
            disable_web_page_preview=True,
            **send_kwargs,
        )
    except Exception as e2:
        if tid and "thread" in str(e2).lower():
            send_kwargs.pop("message_thread_id", None)
            try:
                await bot.send_message(
                    chat_id=chat_id,
                    text=fallback_text,
                    reply_markup=fallback_markup,
                    parse_mode=ParseMode.MARKDOWN,
                    disable_web_page_preview=True,
                    **send_kwargs,
                )
                return
            except Exception as e3:
                e2 = e3
        if is_group and user_id:
            logger.warning(f"Fallback effimero fallito ({e2}), messaggio non inviato nel gruppo.")
        else:
            raise


async def safe_edit_message(
    bot,
    query,
    text: Optional[str] = None,
    rich_blocks: Optional[list] = None,
    reply_markup=None,
    parse_mode=ParseMode.MARKDOWN,
) -> None:
    """Modifica un messaggio Telegram supportando messaggi effimeri nei gruppi, inline o standard."""

    def is_not_modified(err: Exception) -> bool:
        return "message is not modified" in str(err).lower()

    is_group = bool(query.message and query.message.chat.type in ("group", "supergroup"))
    eph_id = _get_ephemeral_id(query.message) if query.message else None
    has_rich_buttons = any(b.get("type") == "buttons" for b in rich_blocks) if rich_blocks else False

    async def _post_rich_edit(endpoint: str, base_payload: Dict[str, Any]) -> None:
        try:
            await bot._post(endpoint, data=base_payload)
        except Exception as err:
            if is_not_modified(err):
                return
            if not has_rich_buttons and reply_markup and rich_blocks is not None:
                inline_blocks = _inline_markup_to_rich_blocks(reply_markup)
                if inline_blocks:
                    expanded = list(rich_blocks) + inline_blocks
                    for candidate in (expanded, _collapse_rich_buttons(expanded)):
                        if not candidate:
                            continue
                        try:
                            retry_p = dict(base_payload)
                            retry_p["rich_message"] = {"blocks": candidate}
                            retry_p["reply_markup"] = {"inline_keyboard": []}
                            await bot._post(endpoint, data=retry_p)
                            return
                        except Exception as e_in:
                            if is_not_modified(e_in):
                                return
            collapsed = _collapse_rich_buttons(rich_blocks or [])
            if collapsed:
                retry_payload = dict(base_payload)
                retry_payload["rich_message"] = {"blocks": collapsed}
                await bot._post(endpoint, data=retry_payload)
                return
            raise

    if rich_blocks is not None:
        if query.inline_message_id:
            try:
                rich_payload: Dict[str, Any] = {
                    "inline_message_id": query.inline_message_id,
                    "rich_message": {"blocks": rich_blocks},
                }
                if has_rich_buttons:
                    rich_payload["reply_markup"] = {"inline_keyboard": []}
                elif reply_markup:
                    rich_payload["reply_markup"] = (
                        reply_markup.to_dict() if hasattr(reply_markup, "to_dict") else reply_markup
                    )
                await _post_rich_edit("editMessageText", rich_payload)
                return
            except Exception as e:
                if is_not_modified(e):
                    return
                logger.warning(f"editMessageText rich inline fallito ({e}), tento fallback standard.")
        elif query.message:
            chat_id = query.message.chat_id
            msg_id = query.message.message_id
            if is_group and eph_id:
                eph_payload: Dict[str, Any] = {
                    "chat_id": chat_id,
                    "receiver_user_id": query.from_user.id,
                    "ephemeral_message_id": eph_id,
                    "rich_message": {"blocks": rich_blocks},
                }
                if has_rich_buttons:
                    eph_payload["reply_markup"] = {"inline_keyboard": []}
                elif reply_markup:
                    eph_payload["reply_markup"] = (
                        reply_markup.to_dict() if hasattr(reply_markup, "to_dict") else reply_markup
                    )
                try:
                    await _post_rich_edit("editEphemeralMessageText", eph_payload)
                    return
                except Exception as e:
                    if is_not_modified(e):
                        return
                    logger.warning(f"editEphemeralMessageText rich fallito ({e}), tento fallback effimero testuale.")
                    if text:
                        try:
                            eph_fb_payload: Dict[str, Any] = {
                                "chat_id": chat_id,
                                "receiver_user_id": query.from_user.id,
                                "ephemeral_message_id": eph_id,
                                "text": text,
                                "parse_mode": parse_mode,
                                "disable_web_page_preview": True,
                            }
                            if reply_markup:
                                eph_fb_payload["reply_markup"] = (
                                    reply_markup.to_dict() if hasattr(reply_markup, "to_dict") else reply_markup
                                )
                            await bot._post("editEphemeralMessageText", data=eph_fb_payload)
                        except Exception as e_eph:
                            if not is_not_modified(e_eph):
                                logger.warning(f"Fallback editEphemeralMessageText fallito ({e_eph}).")
                    return

            rich_payload = {
                "chat_id": chat_id,
                "message_id": msg_id,
                "rich_message": {"blocks": rich_blocks},
            }
            if has_rich_buttons:
                rich_payload["reply_markup"] = {"inline_keyboard": []}
            elif reply_markup:
                rich_payload["reply_markup"] = (
                    reply_markup.to_dict() if hasattr(reply_markup, "to_dict") else reply_markup
                )
            try:
                await _post_rich_edit("editMessageText", rich_payload)
                return
            except Exception as e:
                if is_not_modified(e):
                    return
                logger.warning(f"editMessageText rich fallito ({e}), tento fallback standard.")

    try:
        if query.inline_message_id:
            if text:
                await query.edit_message_text(
                    text=text,
                    reply_markup=reply_markup,
                    parse_mode=parse_mode,
                    disable_web_page_preview=True,
                )
            elif reply_markup:
                await query.edit_message_reply_markup(reply_markup=reply_markup)
        elif query.message:
            if is_group and eph_id and text:
                try:
                    eph_fb_payload = {
                        "chat_id": query.message.chat_id,
                        "receiver_user_id": query.from_user.id,
                        "ephemeral_message_id": eph_id,
                        "text": text,
                        "parse_mode": parse_mode,
                        "disable_web_page_preview": True,
                    }
                    if reply_markup:
                        eph_fb_payload["reply_markup"] = (
                            reply_markup.to_dict() if hasattr(reply_markup, "to_dict") else reply_markup
                        )
                    await bot._post("editEphemeralMessageText", data=eph_fb_payload)
                    return
                except Exception as e_eph:
                    if is_not_modified(e_eph):
                        return
                    logger.warning(f"Fallback editEphemeralMessageText fallito ({e_eph}).")
                    return
            if text:
                await query.edit_message_text(
                    text=text,
                    reply_markup=reply_markup,
                    parse_mode=parse_mode,
                    disable_web_page_preview=True,
                )
            elif reply_markup:
                await query.edit_message_reply_markup(reply_markup=reply_markup)
    except Exception as e:
        if not is_not_modified(e):
            logger.warning(f"Fallback edit message fallito: {e}")


# ==============================================================================
# 5. UI BUILDERS (FUNZIONI PURE -> (blocks, fallback_text, fallback_markup))
# ==============================================================================

def _rich_list_block(items: List[str]) -> Dict[str, Any]:
    """Rende un elenco puntato come paragraph multi-riga (identico a esami-unipi, evita bug di rendering dei blocchi list nei client Telegram)."""
    return {
        "type": "paragraph",
        "text": "\n".join(f"• {item}" for item in items),
    }


def get_canteen_reply_keyboard() -> ReplyKeyboardMarkup:
    """Tastiera persistente con i bottoni per ogni mensa (max 3 colonne per riga, UPPERCASE)."""
    buttons: List[List[KeyboardButton]] = []
    row: List[KeyboardButton] = []
    for _, c_name in sorted(CANTEENS.items(), key=lambda x: x[1]):
        clean = c_name.replace("Mensa ", "").upper()
        row.append(KeyboardButton(clean))
        if len(row) == 3:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    return ReplyKeyboardMarkup(buttons, resize_keyboard=True, is_persistent=True)


def get_canteen_selection_keyboard(lang: str = DEFAULT_LANG) -> InlineKeyboardMarkup:
    """Tastiera inline per selezionare la mensa."""
    buttons: List[List[InlineKeyboardButton]] = [
        [InlineKeyboardButton(t("common.all_canteens", lang), callback_data="sel_canteen|all")]
    ]
    for c_id, c_name in sorted(CANTEENS.items(), key=lambda x: x[1]):
        clean_name = c_name.replace("Mensa ", "").upper()
        buttons.append([InlineKeyboardButton(clean_name, callback_data=f"sel_canteen|{c_id}")])
    return InlineKeyboardMarkup(buttons)


def build_welcome_rich_message(
    is_group: bool = False,
    lang: str = DEFAULT_LANG,
) -> Tuple[list, str, InlineKeyboardMarkup]:
    """Costruisce il Rich Message di benvenuto localizzato e il fallback Markdown (cachato per lingua)."""
    lang_norm = resolve_lang(lang)
    cache_key = ("welcome", _DATA_VERSION, bool(is_group), lang_norm)
    cached = _ui_cache_get(cache_key)
    if cached is not None:
        return cached  # type: ignore[return-value]
    intro_text = t("welcome.intro_group" if is_group else "welcome.intro_private", lang_norm)

    cmd_items = [
        t("welcome.cmd_start", lang_norm),
        t("welcome.cmd_menu", lang_norm),
        t("welcome.cmd_contribuisci", lang_norm),
        t("welcome.cmd_settings", lang_norm),
        t("welcome.cmd_links", lang_norm),
    ]
    cmd_blocks: list = [_rich_list_block(cmd_items)]
    if is_group:
        cmd_blocks.append({"type": "paragraph", "text": t("welcome.group_commands_note", lang_norm)})

    inline_items = [
        t("welcome.inline_today", lang_norm, bot_username=BOT_USERNAME),
        t("welcome.inline_dish", lang_norm, bot_username=BOT_USERNAME),
        t("welcome.inline_info", lang_norm, bot_username=BOT_USERNAME),
        t("welcome.inline_rates", lang_norm, bot_username=BOT_USERNAME),
    ]

    btn_rows = [[{"text": t("btn.follow_ig", lang_norm), "url": INSTAGRAM_URL}]]

    blocks = [
        {"type": "heading", "size": 1, "text": BOT_DISPLAY_NAME},
        {"type": "paragraph", "text": intro_text},
        {"type": "details", "summary": t("welcome.commands_summary", lang_norm), "blocks": cmd_blocks},
        {"type": "details", "summary": t("welcome.inline_summary", lang_norm), "blocks": [_rich_list_block(inline_items)]},
    ]
    blocks.extend(_make_rich_button_blocks(btn_rows))

    fb_lines = [
        f"*{BOT_DISPLAY_NAME}*",
        "",
        intro_text,
        "",
        f"> *{t('welcome.commands_summary', lang_norm)}*",
    ]
    fb_lines.extend(f"> • {item}" for item in cmd_items)
    if is_group:
        fb_lines.append(f"> {t('welcome.group_commands_note', lang_norm)}")
    fb_lines.append("")
    fb_lines.append(f"> *{t('welcome.inline_summary', lang_norm)}*")
    fb_lines.extend(f"> • `{item}`" for item in inline_items)

    return _ui_cache_set(cache_key, (blocks, "\n".join(fb_lines), _rich_rows_to_inline_markup(btn_rows)))  # type: ignore[return-value]


def build_menu_selection_rich_message(
    lang: str = DEFAULT_LANG,
    today_date=None,
) -> Tuple[list, str, InlineKeyboardMarkup]:
    """Costruisce il Rich Message per /menu con tabella di apertura e bottoni (cachato per data/versione)."""
    lang_norm = resolve_lang(lang)
    ref_date = today_date or now_rome().date()
    cache_key = ("menu_sel", _DATA_VERSION, ref_date.isoformat(), lang_norm)
    cached = _ui_cache_get(cache_key)
    if cached is not None:
        return cached  # type: ignore[return-value]
    sorted_canteens = sorted(CANTEENS.items(), key=lambda x: x[1])

    table_cells: List[List[Dict[str, Any]]] = [[
        {"text": t("common.col_canteen", lang_norm), "is_header": True, "align": "left"},
        {"text": t("common.col_lunch", lang_norm), "is_header": True, "align": "center"},
        {"text": t("common.col_dinner", lang_norm), "is_header": True, "align": "center"},
    ]]
    fb_rows = [f"*{t('menu.fb_status_title', lang_norm)}*", ""]
    canteen_buttons: List[Dict[str, str]] = [
        {"text": t("common.all_canteens", lang_norm), "callback_data": "sel_canteen|all"}
    ]

    for c_id, c_name in sorted_canteens:
        clean_name = c_name.replace("Mensa ", "")
        has_l, has_d = get_canteen_meal_availability(c_id, ref_date)
        l_str = t("common.open" if has_l else "common.closed", lang_norm)
        d_str = t("common.open" if has_d else "common.closed", lang_norm)
        table_cells.append([
            {"text": clean_name, "align": "left"},
            {"text": l_str, "align": "center"},
            {"text": d_str, "align": "center"},
        ])
        canteen_buttons.append({"text": clean_name.upper(), "callback_data": f"sel_canteen|{c_id}"})
        fb_rows.append(t("menu.fb_status_row", lang_norm, name=clean_name, lunch=l_str, dinner=d_str))

    fb_rows.append("")
    fb_rows.append(f"*{t('menu.fb_select_prompt', lang_norm)}*")

    blocks = [
        {"type": "heading", "size": 1, "text": t("menu.select_title", lang_norm)},
        {"type": "paragraph", "text": t("menu.select_intro", lang_norm)},
        {"type": "table", "cells": table_cells},
    ]
    notice_table, notice_fb = _build_closures_notice_table(lang_norm, ref_date)
    if notice_table is not None:
        blocks.append({
            "type": "details",
            "summary": t("closures_notice.title", lang_norm),
            "blocks": [
                {"type": "paragraph", "text": t("closures_notice.intro", lang_norm)},
                notice_table,
            ],
        })
        fb_rows.extend(["", f"*{_escape_md(t('closures_notice.title', lang_norm))}*", *notice_fb])
    blocks.append({"type": "buttons", "align": "center", "buttons": canteen_buttons})
    return _ui_cache_set(cache_key, (blocks, "\n".join(fb_rows), get_canteen_selection_keyboard(lang_norm)))  # type: ignore[return-value]


def _get_active_canteens(meal_menu: Dict[str, Any]) -> set:
    """Restituisce l'insieme dei nomi mensa effettivamente presenti nel pasto indicato."""
    active: set = set()
    for dishes in meal_menu.values():
        if isinstance(dishes, list):
            for dish in dishes:
                if isinstance(dish, dict):
                    active.update(dish.get("available_at", []))
    return active


def _format_menu_fallback_text(
    date_str: str,
    meal_type: str,
    canteen_id: str,
    lang: str = DEFAULT_LANG,
) -> str:
    """Costruisce il fallback Markdown del menù senza emoji né kaomoji."""
    lang_norm = resolve_lang(lang)
    is_all = canteen_id == "all"
    canteen_name = "TUTTE" if is_all else CANTEENS.get(canteen_id, smart_title(canteen_id))
    header_name = (
        t("common.all_canteens_title", lang_norm)
        if is_all
        else canteen_name.upper()
    )
    try:
        dt = datetime.strptime(date_str, "%Y-%m-%d")
        date_pretty = format_date_label(dt, lang_norm)
    except Exception:
        date_pretty = date_str

    meal_label = localize_meal_type(meal_type, lang_norm)
    header = f"*{_escape_md(header_name)}*\n_{_escape_md(date_pretty)} | {_escape_md(meal_label.upper())}_\n\n"

    day_menu = MENU.get(date_str)
    if not isinstance(day_menu, dict):
        return f"{header}{t('menu.no_data_date', lang_norm)}"

    meal_menu = day_menu.get(meal_type.capitalize())
    if not isinstance(meal_menu, dict) or not meal_menu:
        return f"{header}{t('menu.no_data_meal', lang_norm, meal=meal_label.lower())}"

    if not is_all:
        try:
            date_obj = datetime.strptime(date_str, "%Y-%m-%d").date()
            status = get_holiday_status(canteen_id, date_obj)
            if (
                status == "closed"
                or (status == "lunch_only" and meal_type.lower() == "cena")
                or (status == "dinner_only" and meal_type.lower() == "pranzo")
            ):
                return f"{header}{t('menu.closed_holiday_msg', lang_norm)}"
        except Exception:
            pass

    active_canteens = _get_active_canteens(meal_menu) if is_all else set()

    lines = [header.rstrip(), ""]
    has_dishes = False
    cat_order = ["Salati", "Primi Piatti", "Secondi Piatti", "Contorni", "Insalatone"]
    all_cats = cat_order + [c for c in meal_menu.keys() if c not in cat_order]

    for category in all_cats:
        dishes = meal_menu.get(category)
        if not isinstance(dishes, list) or not dishes:
            continue
        filtered = []
        for dish in dishes:
            if isinstance(dish, dict):
                avail = dish.get("available_at", [])
                if is_all or not avail or canteen_name in avail:
                    filtered.append(dish)
            else:
                filtered.append(dish)
        if not filtered:
            continue
        has_dishes = True
        lines.append(f"*{_escape_md(localize_course_name(category, lang_norm).upper())}*")
        for dish in filtered:
            if isinstance(dish, dict):
                raw_name = str(dish.get("name") or "").strip().capitalize()
                name = _escape_md(raw_name)
                link = dish.get("link")
                suffix = ""
                if is_all:
                    avail = dish.get("available_at", [])
                    if avail and set(avail) != active_canteens and len(active_canteens) > 1:
                        short_canteens = ", ".join(c.replace("Mensa ", "") for c in avail)
                        suffix = f" ({_escape_md(t('common.only_in', lang_norm, canteens=short_canteens))})"
                lines.append(f"- [{name}]({link}){suffix}" if link else f"- {name}{suffix}")
            else:
                lines.append(f"- {_escape_md(str(dish).strip().capitalize())}")
        lines.append("")

    if not has_dishes:
        key = "menu.no_dishes_date" if is_all else "menu.no_dishes_canteen"
        return f"{header}{t(key, lang_norm)}"

    lines.append(t("menu.bon_appetit", lang_norm))
    return "\n".join(lines)


def build_canteen_rich_message(
    canteen_id: str,
    date_str: str,
    meal_type: str,
    lang: str = DEFAULT_LANG,
    today_date=None,
) -> Tuple[list, str, InlineKeyboardMarkup]:
    """Costruisce il Rich Message del menù di una mensa (o TUTTE) cachato per versione/data/pasto/lingua."""
    lang_norm = resolve_lang(lang)
    ref_today = today_date or now_rome().date()
    meal_type_clean = meal_type.capitalize()
    cache_key = ("menu", _DATA_VERSION, canteen_id, date_str, meal_type_clean, ref_today.isoformat(), lang_norm)
    cached = _ui_cache_get(cache_key)
    if cached is not None:
        return cached  # type: ignore[return-value]

    is_all = canteen_id == "all"
    canteen_name = "TUTTE" if is_all else CANTEENS.get(canteen_id, smart_title(canteen_id))
    header_title = (
        t("common.all_canteens_title", lang_norm)
        if is_all
        else canteen_name.upper()
    )

    meal_label = localize_meal_type(meal_type_clean, lang_norm)

    try:
        dt = datetime.strptime(date_str, "%Y-%m-%d")
        date_pretty = format_date_label(dt, lang_norm)
    except Exception:
        date_pretty = date_str

    is_closed = False
    day_note = ""
    if not is_all:
        try:
            date_obj = datetime.strptime(date_str, "%Y-%m-%d").date()
            status = get_holiday_status(canteen_id, date_obj)
            day_note = get_holiday_note(canteen_id, date_obj, lang_norm)
            if (
                status == "closed"
                or (status == "lunch_only" and meal_type_clean.lower() == "cena")
                or (status == "dinner_only" and meal_type_clean.lower() == "pranzo")
            ):
                is_closed = True
        except Exception:
            pass

    blocks: list = [
        {"type": "heading", "size": 1, "text": header_title},
        {"type": "paragraph", "text": f"{date_pretty} | {meal_label.upper()}"},
    ]
    if day_note and not is_closed:
        blocks.append(_rich_blockquote(day_note))
    blocks.append({"type": "divider"})

    day_menu = MENU.get(date_str)
    meal_menu = day_menu.get(meal_type_clean) if isinstance(day_menu, dict) else None

    if is_closed:
        blocks.append({"type": "paragraph", "text": t("menu.closed_holiday_msg", lang_norm)})
    elif not isinstance(day_menu, dict) or not isinstance(meal_menu, dict) or not meal_menu:
        blocks.append({"type": "paragraph", "text": t("menu.no_data_date", lang_norm)})
    else:
        has_any_dish = False
        active_canteens = _get_active_canteens(meal_menu) if is_all else set()
        cat_order = ["Salati", "Primi Piatti", "Secondi Piatti", "Contorni", "Insalatone"]
        all_cats = cat_order + [c for c in meal_menu.keys() if c not in cat_order]

        for cat in all_cats:
            dishes = meal_menu.get(cat)
            if not isinstance(dishes, list) or not dishes:
                continue
            filtered = []
            for d in dishes:
                if isinstance(d, dict):
                    avail = d.get("available_at", [])
                    if is_all or not avail or canteen_name in avail:
                        filtered.append(d)
                else:
                    filtered.append(d)
            if not filtered:
                continue

            has_any_dish = True
            blocks.append({
                "type": "heading",
                "size": 2,
                "text": localize_course_name(cat, lang_norm).upper(),
            })

            has_links = any(isinstance(d, dict) and d.get("link") for d in filtered)
            if has_links:
                dish_elements: List[Any] = []
                for idx, d in enumerate(filtered):
                    if idx > 0:
                        dish_elements.append("\n")
                    dish_elements.append("• ")
                    if isinstance(d, dict):
                        d_name = str(d.get("name") or "").strip().capitalize()
                        if is_all:
                            avail = d.get("available_at", [])
                            if avail and set(avail) != active_canteens and len(active_canteens) > 1:
                                short = ", ".join(c.replace("Mensa ", "") for c in avail)
                                d_name += f" ({t('common.only_in', lang_norm, canteens=short)})"
                        d_link = d.get("link")
                        if d_link:
                            dish_elements.append({"type": "url", "text": d_name, "url": d_link})
                        else:
                            dish_elements.append(d_name)
                    else:
                        dish_elements.append(str(d).strip().capitalize())
                blocks.append({"type": "paragraph", "text": dish_elements})
            else:
                list_items: List[str] = []
                for d in filtered:
                    if isinstance(d, dict):
                        d_name = str(d.get("name") or "").strip().capitalize()
                        if is_all:
                            avail = d.get("available_at", [])
                            if avail and set(avail) != active_canteens and len(active_canteens) > 1:
                                short = ", ".join(c.replace("Mensa ", "") for c in avail)
                                d_name += f" ({t('common.only_in', lang_norm, canteens=short)})"
                        list_items.append(d_name)
                    else:
                        list_items.append(str(d).strip().capitalize())
                blocks.append(_rich_list_block(list_items))

        if not has_any_dish:
            key = "menu.no_dishes_date" if is_all else "menu.no_dishes_canteen"
            blocks.append({"type": "paragraph", "text": t(key, lang_norm)})

    notice_canteen_id = None if is_all else canteen_id
    notice_table, notice_fb = _build_closures_notice_table(
        lang_norm,
        ref_today,
        canteen_id=notice_canteen_id,
    )
    if notice_table is not None:
        blocks.append({
            "type": "details",
            "summary": t("closures_notice.title", lang_norm),
            "blocks": [
                {"type": "paragraph", "text": t("closures_notice.intro", lang_norm)},
                notice_table,
            ],
        })

    try:
        current_date = datetime.strptime(date_str, "%Y-%m-%d").date()
    except Exception:
        current_date = ref_today

    show_contrib_cta = (
        current_date == ref_today
        and not is_closed
        and isinstance(day_menu, dict)
        and isinstance(meal_menu, dict)
        and bool(meal_menu)
        and has_any_dish
    )
    if show_contrib_cta:
        blocks.append(_rich_blockquote(t("menu.contribute_cta", lang_norm)))

    tomorrow_date = ref_today + timedelta(days=1)
    other_meal = "Cena" if meal_type_clean.lower() == "pranzo" else "Pranzo"
    other_meal_label = t("btn.dinner" if other_meal == "Cena" else "btn.lunch", lang_norm)
    target_date_str = tomorrow_date.strftime("%Y-%m-%d") if current_date == ref_today else ref_today.strftime("%Y-%m-%d")
    target_date_label = t("btn.tomorrow" if current_date == ref_today else "btn.today", lang_norm)

    btn_rows = [[
        {"text": other_meal_label, "callback_data": f"rm|{canteen_id}|{date_str}|{other_meal}"},
        {"text": target_date_label, "callback_data": f"rm|{canteen_id}|{target_date_str}|{meal_type_clean}"},
        {"text": t("btn.canteens_back", lang_norm), "callback_data": "sel_canteen|reset"},
    ]]
    blocks.extend(_make_rich_button_blocks(btn_rows))

    fallback_text = _format_menu_fallback_text(date_str, meal_type_clean, canteen_id, lang_norm)
    if notice_fb:
        fallback_text = f"{fallback_text}\n\n*{_escape_md(t('closures_notice.title', lang_norm))}*\n" + "\n".join(notice_fb)
    if show_contrib_cta:
        fallback_text = f"{fallback_text}\n\n> {t('menu.contribute_cta', lang_norm)}"
    return _ui_cache_set(cache_key, (blocks, fallback_text, _rich_rows_to_inline_markup(btn_rows)))  # type: ignore[return-value]


def build_dish_rich_message(
    dish_name: str,
    lang: str = DEFAULT_LANG,
    today_date=None,
    dish_id: Optional[Any] = None,
) -> Tuple[list, str, InlineKeyboardMarkup]:
    """Costruisce il Rich Message con la tabella di programmazione del piatto."""
    lang_norm = resolve_lang(lang)
    target_clean = dish_name.strip().upper()
    occurrences = collect_dish_occurrences(target_clean, today_date=today_date)

    blocks: list = [{"type": "heading", "size": 1, "text": target_clean}]
    fb_lines = [f"*{_escape_md(target_clean)}*", ""]

    if not occurrences:
        msg = t("dish.no_occurrences", lang_norm)
        blocks.append({"type": "paragraph", "text": msg})
        fb_lines.append(msg)
    else:
        blocks.append({"type": "paragraph", "text": t("dish.schedule_intro", lang_norm)})
        table_rows: List[List[Dict[str, Any]]] = [[
            {"text": t("common.col_date", lang_norm), "is_header": True, "align": "left"},
            {"text": t("common.col_meal", lang_norm), "is_header": True, "align": "center"},
            {"text": t("common.col_canteens", lang_norm), "is_header": True, "align": "left"},
        ]]
        fb_table: List[str] = []
        day_suffix = t("common.day_short_suffix", lang_norm)

        max_rich = 40
        for occ in occurrences[:max_rich]:
            d = occ["date"]
            wd, month_name = format_weekday_month(d, lang_norm)
            diff = occ["diff"]
            if diff == 0:
                date_label = f"{t('common.today', lang_norm)} ({d.day} {month_name})"
            elif diff == 1:
                date_label = f"{t('common.tomorrow', lang_norm)} ({d.day} {month_name})"
            else:
                date_label = f"{wd} {d.day} {month_name} ({diff}{day_suffix})"

            meal_label = localize_meal_type(occ["meal"], lang_norm).upper()
            meal_flag = t(
                "common.meal_short_lunch" if occ["meal"] == "Pranzo" else "common.meal_short_dinner",
                lang_norm,
            )

            if len(occ["canteens"]) >= len(CANTEENS) and len(CANTEENS) > 0:
                canteen_label = t("common.all_canteens", lang_norm)
            elif occ["canteens"]:
                canteen_label = ", ".join(c.replace("Mensa ", "").upper() for c in occ["canteens"])
            else:
                canteen_label = "-"

            table_rows.append([
                {"text": date_label, "align": "left"},
                {"text": meal_label, "align": "center"},
                {"text": canteen_label, "align": "left"},
            ])
            fb_table.append(f"{wd:<3} {f'{d.day} {month_name}':<6} {f'{diff}{day_suffix}':<4} {meal_flag} {canteen_label}")

        blocks.append({"type": "table", "cells": table_rows})
        if len(occurrences) > max_rich:
            more_msg = t("dish.more_occurrences", lang_norm, count=len(occurrences) - max_rich)
            blocks.append({"type": "paragraph", "text": more_msg})
            fb_table.append("")
            fb_table.append(t("dish.more_occurrences_short", lang_norm, count=len(occurrences) - max_rich))

        fb_lines.append("```")
        fb_lines.extend(fb_table)
        fb_lines.append("```")

    refresh_cb = _make_dish_refresh_callback(target_clean, dish_id=dish_id)
    btn_rows = [[{"text": t("btn.refresh", lang_norm), "callback_data": refresh_cb}]]
    blocks.extend(_make_rich_button_blocks(btn_rows))
    return blocks, "\n".join(fb_lines), _rich_rows_to_inline_markup(btn_rows)


def build_canteen_info_rich_message(
    canteen: Dict[str, Any],
    lang: str = DEFAULT_LANG,
    today_date=None,
) -> Tuple[list, str, Optional[InlineKeyboardMarkup]]:
    """Costruisce il Rich Message con mappa, servizi, orari e festività (cachato per versione/data/lingua)."""
    lang_norm = resolve_lang(lang)
    ref_today = today_date or now_rome().date()
    today_idx = ref_today.weekday()

    c_name = canteen["name"]
    c_id = canteen.get("id", "")
    cache_key: Optional[Tuple[Any, ...]] = (
        ("canteen_info", _DATA_VERSION, c_id, ref_today.isoformat(), lang_norm) if c_id else None
    )
    if cache_key is not None:
        cached = _ui_cache_get(cache_key)
        if cached is not None:
            return cached
    seats = canteen.get("seats", t("common.na", lang_norm))
    lat = canteen.get("coordinates", {}).get("lat")
    lon = canteen.get("coordinates", {}).get("lon")
    website = canteen.get("website")
    maps_url = f"https://maps.google.com/?q={lat},{lon}" if (lat and lon) else None

    blocks: list = [{"type": "heading", "size": 1, "text": c_name.upper()}]

    if lat and lon:
        blocks.append({
            "type": "map",
            "location": {"latitude": float(lat), "longitude": float(lon)},
            "zoom": 16,
            "width": 640,
            "height": 360,
        })

    info_lines: List[str] = []
    if canteen.get("services"):
        services = ", ".join(localize_canteen_service(s, lang_norm) for s in canteen["services"])
        info_lines.append(t("common.services_line", lang_norm, services=services))
    info_lines.append(t("common.capacity_line", lang_norm, seats=seats))
    blocks.append({"type": "paragraph", "text": "\n".join(info_lines)})

    future_closure = get_future_closures_text(c_id, ref_today, lang_norm)
    if future_closure:
        blocks.append(_rich_blockquote(future_closure))

    blocks.append({"type": "divider"})
    blocks.append({"type": "heading", "size": 2, "text": t("canteen.hours_title", lang_norm)})

    mensa_sched = canteen.get("opening_hours", {}).get("mensa", {})
    table_rows: List[List[Dict[str, Any]]] = [[
        {"text": t("common.col_day", lang_norm), "is_header": True, "align": "left"},
        {"text": t("common.col_lunch", lang_norm), "is_header": True, "align": "center"},
        {"text": t("common.col_dinner", lang_norm), "is_header": True, "align": "center"},
    ]]
    fb_mensa_lines: List[str] = []
    for i in range(7):
        day_date = ref_today - timedelta(days=today_idx) + timedelta(days=i)
        day_name = format_weekday_name(i, lang_norm)
        d_status = get_holiday_status(c_id, day_date)
        if d_status == "closed":
            p_str = t("common.closed_holiday", lang_norm)
            c_str = t("common.closed_holiday", lang_norm)
            fb_mensa_lines.append(f"{day_name:<3} {t('common.closed_holiday_full', lang_norm)}")
        else:
            orig_slots = mensa_sched.get(str(i), [])
            p_slots = [] if d_status == "dinner_only" else [
                s for s in orig_slots if (h := _parse_slot_hour(s)) is not None and h < 16
            ]
            c_slots = [] if d_status == "lunch_only" else [
                s for s in orig_slots if (h := _parse_slot_hour(s)) is not None and h >= 16
            ]
            p_str = ", ".join(p_slots) if p_slots else t("common.closed_day", lang_norm)
            c_str = ", ".join(c_slots) if c_slots else t("common.closed_day", lang_norm)
            combined = p_slots + c_slots
            if not combined:
                fb_mensa_lines.append(f"{day_name:<3} {t('common.closed_day', lang_norm)}")
            else:
                for idx_s, slot in enumerate(combined):
                    prefix = f"{day_name:<3}" if idx_s == 0 else "   "
                    fb_mensa_lines.append(f"{prefix} {slot}")

        table_rows.append([
            {"text": day_name, "align": "left"},
            {"text": p_str, "align": "center"},
            {"text": c_str, "align": "center"},
        ])
    blocks.append({"type": "table", "cells": table_rows})

    pv_sched = canteen.get("opening_hours", {}).get("prendi_e_vai", {})
    fb_pv_lines: List[str] = []
    if pv_sched and any(pv_sched.get(str(i)) for i in range(7)):
        blocks.append({"type": "divider"})
        blocks.append({"type": "heading", "size": 2, "text": t("canteen.takeaway_hours_title", lang_norm)})
        pv_rows: List[List[Dict[str, Any]]] = [[
            {"text": t("common.col_day", lang_norm), "is_header": True, "align": "left"},
            {"text": t("common.col_hours", lang_norm), "is_header": True, "align": "center"},
        ]]
        for i in range(7):
            day_date = ref_today - timedelta(days=today_idx) + timedelta(days=i)
            day_name = format_weekday_name(i, lang_norm)
            d_status = get_holiday_status(c_id, day_date)
            if d_status == "closed":
                s_str = t("common.closed_holiday", lang_norm)
                fb_pv_lines.append(f"{day_name:<3} {t('common.closed_holiday_full', lang_norm)}")
            else:
                slots = pv_sched.get(str(i), [])
                s_str = ", ".join(slots) if slots else t("common.closed_day", lang_norm)
                fb_pv_lines.append(f"{day_name:<3} {s_str}")
            pv_rows.append([
                {"text": day_name, "align": "left"},
                {"text": s_str, "align": "center"},
            ])
        blocks.append({"type": "table", "cells": pv_rows})

    buttons_row: List[Dict[str, str]] = []
    if website:
        buttons_row.append({"text": t("btn.website", lang_norm), "url": website})
    if maps_url:
        buttons_row.append({"text": t("btn.google_maps", lang_norm), "url": maps_url})
    if buttons_row:
        blocks.extend(_make_rich_button_blocks([buttons_row]))

    fb_lines = [f"*{_escape_md(c_name.upper())}*", ""]
    fb_lines.extend(_escape_md(line) for line in info_lines)
    if future_closure:
        fb_lines.append(f"> {_escape_md(future_closure)}")
    fb_lines.extend(["", f"*{t('canteen.hours_title', lang_norm)}*", "```", *fb_mensa_lines, "```"])
    if fb_pv_lines:
        fb_lines.extend(["", f"*{t('canteen.takeaway_hours_title', lang_norm)}*", "```", *fb_pv_lines, "```"])

    fallback_markup = _rich_rows_to_inline_markup([buttons_row]) if buttons_row else None
    result = (blocks, "\n".join(fb_lines), fallback_markup)
    return _ui_cache_set(cache_key, result) if cache_key is not None else result


def build_all_rates_rich_message(
    lang: str = DEFAULT_LANG,
) -> Tuple[list, str, Optional[InlineKeyboardMarkup]]:
    """Costruisce la tabella completa delle tariffe ISEE localizzata (cachata per versione dati)."""
    lang_norm = resolve_lang(lang)
    cache_key = ("all_rates", _DATA_VERSION, lang_norm)
    cached = _ui_cache_get(cache_key)
    if cached is not None:
        return cached
    table_rows: List[List[Dict[str, Any]]] = [[
        {"text": t("common.col_isee_band", lang_norm), "is_header": True, "align": "left"},
        {"text": t("common.col_full", lang_norm), "is_header": True, "align": "center"},
        {"text": t("common.col_red_a", lang_norm), "is_header": True, "align": "center"},
        {"text": t("common.col_red_b", lang_norm), "is_header": True, "align": "center"},
        {"text": t("common.col_red_c", lang_norm), "is_header": True, "align": "center"},
    ]]
    for r in RATES:
        r_label = str(tr_db("rate", str(r.get("rate_key") or ""), "label", lang_norm, localize_rate_label(r, lang_norm)))
        table_rows.append([
            {"text": r_label, "align": "left"},
            {"text": format_price(r.get("pasto_completo"), lang_norm), "align": "center"},
            {"text": format_price(r.get("pasto_ridotto_a"), lang_norm), "align": "center"},
            {"text": format_price(r.get("pasto_ridotto_b"), lang_norm), "align": "center"},
            {"text": format_price(r.get("pasto_ridotto_c"), lang_norm), "align": "center"},
        ])

    combo_items = [
        t("rates.combo_full", lang_norm),
        t("rates.combo_red_a", lang_norm),
        t("rates.combo_red_b", lang_norm),
        t("rates.combo_red_c", lang_norm),
    ]

    blocks = [
        {"type": "heading", "size": 1, "text": t("rates.all_title", lang_norm)},
        {"type": "paragraph", "text": t("rates.all_intro", lang_norm)},
        {"type": "table", "cells": table_rows},
        {"type": "divider"},
        {"type": "heading", "size": 2, "text": t("rates.legend_title", lang_norm)},
        _rich_list_block(combo_items),
        {"type": "divider"},
        {
            "type": "paragraph",
            "text": [
                t("rates.footer_before_link", lang_norm),
                {"type": "url", "text": t("rates.footer_link_text", lang_norm), "url": DSU_RATES_URL},
                t("rates.footer_after_link", lang_norm),
            ],
        },
    ]

    fb_rate_lines = [
        f"{tr_db('rate', str(r.get('rate_key') or ''), 'label', lang_norm, localize_rate_label(r, lang_norm))}: "
        f"{format_price(r.get('pasto_completo'), lang_norm)} / "
        f"{format_price(r.get('pasto_ridotto_a'), lang_norm)} / "
        f"{format_price(r.get('pasto_ridotto_b'), lang_norm)} / "
        f"{format_price(r.get('pasto_ridotto_c'), lang_norm)}"
        for r in RATES
    ]
    fb_parts = [f"*{_escape_md(t('rates.all_title', lang_norm))}*"]
    if fb_rate_lines:
        fb_parts.extend(["", "```", *fb_rate_lines, "```"])
    fb_parts.extend(["", t("rates.fb_all_footer", lang_norm, url=DSU_RATES_URL)])
    fallback_text = "\n".join(fb_parts)
    return _ui_cache_set(cache_key, (blocks, fallback_text, None))


def build_rate_rich_message(
    band: Dict[str, Any],
    isee_val: Optional[float] = None,
    lang: str = DEFAULT_LANG,
) -> Tuple[list, str, Optional[InlineKeyboardMarkup]]:
    """Costruisce la scheda Rich Message per una specifica fascia ISEE (cachata per versione dati)."""
    lang_norm = resolve_lang(lang)
    cache_key = (
        "rate",
        _DATA_VERSION,
        bool(band.get("scholarship")),
        str(band.get("original_label") or ""),
        isee_val,
        lang_norm,
    )
    cached = _ui_cache_get(cache_key)
    if cached is not None:
        return cached
    if band.get("scholarship"):
        heading_title = t("rates.scholarship_title", lang_norm)
    else:
        rate_label = str(
            tr_db("rate", str(band.get("rate_key") or ""), "label", lang_norm, band.get("original_label") or "")
        ).strip()
        heading_title = t("rates.band_title", lang_norm, label=rate_label.upper())

    blocks: list = [{"type": "heading", "size": 1, "text": heading_title}]
    if isee_val is not None and not band.get("scholarship"):
        blocks.append({
            "type": "paragraph",
            "text": t("rates.isee_value_line", lang_norm, value=f"{isee_val:,.2f}"),
        })

    items_ord = ("pasto_completo", "pasto_ridotto_a", "pasto_ridotto_b", "pasto_ridotto_c")
    table_rows: List[List[Dict[str, Any]]] = [[
        {"text": t("common.col_meal_type", lang_norm), "is_header": True, "align": "left"},
        {"text": t("common.col_price", lang_norm), "is_header": True, "align": "center"},
    ]]
    fb_code: List[str] = []
    for idx, key in enumerate(items_ord):
        if idx > 0:
            fb_code.append("-----------")
        label = localize_meal_combo_label(key, lang_norm)
        price_str = format_price(band.get(key), lang_norm)
        table_rows.append([
            {"text": label, "align": "left"},
            {"text": price_str, "align": "center"},
        ])
        fb_code.append(f"{label.upper()} {price_str}")

    combo_items = [
        t("rates.combo_full", lang_norm),
        t("rates.combo_red_a", lang_norm),
        t("rates.combo_red_b", lang_norm),
        t("rates.combo_red_c", lang_norm),
    ]

    blocks.extend([
        {"type": "table", "cells": table_rows},
        {"type": "divider"},
        {"type": "heading", "size": 2, "text": t("rates.composition_title", lang_norm)},
        _rich_list_block(combo_items),
        {"type": "divider"},
        {
            "type": "paragraph",
            "text": [
                t("rates.footer_before_link", lang_norm),
                {"type": "url", "text": t("rates.footer_link_text", lang_norm), "url": DSU_RATES_URL},
                t("rates.footer_after_link", lang_norm),
            ],
        },
    ])

    fb_text = f"*{heading_title}*\n\n```\n" + "\n".join(fb_code) + "\n```"
    return _ui_cache_set(cache_key, (blocks, fb_text, None))


def build_links_rich_message(
    lang: str = DEFAULT_LANG,
) -> Tuple[list, str, Optional[InlineKeyboardMarkup]]:
    """Costruisce il Rich Message localizzato per /links (cachato per versione/lingua)."""
    lang_norm = resolve_lang(lang)
    cache_key = ("links", _DATA_VERSION, lang_norm)
    cached = _ui_cache_get(cache_key)
    if cached is not None:
        return cached
    ig_label = t("links.item_ig", lang_norm, handle=INSTAGRAM_HANDLE)

    blocks = [
        {"type": "heading", "size": 1, "text": t("links.title", lang_norm)},
        {"type": "heading", "size": 2, "text": t("links.sec_our_channels", lang_norm)},
        {
            "type": "paragraph",
            "text": [
                "• ", {"type": "url", "text": t("links.item_support", lang_norm), "url": SUPPORT_TELEGRAM_URL}, "\n",
                "• ", {"type": "url", "text": ig_label, "url": INSTAGRAM_URL}, "\n",
                "• ", {"type": "url", "text": t("links.item_updates", lang_norm), "url": UPDATES_CHANNEL_URL},
            ],
        },
        {"type": "divider"},
        {"type": "heading", "size": 2, "text": t("links.sec_dsu_channels", lang_norm)},
        {
            "type": "paragraph",
            "text": [
                "• ", {"type": "url", "text": t("links.item_dsu_site", lang_norm), "url": DSU_WEBSITE_URL}, "\n",
                "• ", {"type": "url", "text": t("links.item_dsu_desk", lang_norm), "url": DSU_STUDENT_DESK_URL}, "\n",
                "• ", {"type": "url", "text": t("links.item_dsu_ig", lang_norm), "url": DSU_INSTAGRAM_URL}, "\n",
                "• ", {"type": "url", "text": t("links.item_dsu_fb", lang_norm), "url": DSU_FACEBOOK_URL}, "\n",
                "• ", {"type": "url", "text": t("links.item_dsu_wa", lang_norm), "url": DSU_WHATSAPP_URL}, "\n",
                "• ", {"type": "url", "text": t("links.item_dsu_tg", lang_norm), "url": DSU_TELEGRAM_URL},
            ],
        },
    ]

    fb_text = (
        f"*{t('links.title', lang_norm)}*\n\n"
        f"*{t('links.sec_our_channels', lang_norm)}*\n"
        f"• [{t('links.item_support', lang_norm)}]({SUPPORT_TELEGRAM_URL})\n"
        f"• [{ig_label}]({INSTAGRAM_URL})\n"
        f"• [{t('links.item_updates', lang_norm)}]({UPDATES_CHANNEL_URL})\n\n"
        f"*{t('links.sec_dsu_channels', lang_norm)}*\n"
        f"• [{t('links.item_dsu_site', lang_norm)}]({DSU_WEBSITE_URL})\n"
        f"• [{t('links.item_dsu_desk', lang_norm)}]({DSU_STUDENT_DESK_URL})\n"
        f"• [{t('links.item_dsu_ig', lang_norm)}]({DSU_INSTAGRAM_URL})\n"
        f"• [{t('links.item_dsu_fb', lang_norm)}]({DSU_FACEBOOK_URL})\n"
        f"• [{t('links.item_dsu_wa', lang_norm)}]({DSU_WHATSAPP_URL})\n"
        f"• [{t('links.item_dsu_tg', lang_norm)}]({DSU_TELEGRAM_URL})"
    )
    return _ui_cache_set(cache_key, (blocks, fb_text, None))


def build_settings_rich_message(
    lang: str = DEFAULT_LANG,
    saved_remote: bool = True,
) -> Tuple[list, str, InlineKeyboardMarkup]:
    """Costruisce la scheda /settings con selettore lingua."""
    lang_norm = resolve_lang(lang)
    lang_label = get_language_label(lang_norm)

    lang_buttons: List[Dict[str, str]] = []
    for code in SUPPORTED_LANGS:
        native = get_language_label(code).upper()
        key = "settings.btn_lang_active" if code == lang_norm else "settings.btn_lang_inactive"
        lang_buttons.append({
            "text": t(key, lang_norm, lang_name=native).strip(),
            "callback_data": f"set|lang|{code}",
        })
    btn_rows = [lang_buttons[i : i + 2] for i in range(0, len(lang_buttons), 2)]

    blocks: list = [
        {"type": "heading", "size": 1, "text": t("settings.title", lang_norm)},
        {"type": "paragraph", "text": t("settings.intro", lang_norm)},
        {
            "type": "table",
            "cells": [
                [
                    {"text": t("common.col_field", lang_norm), "is_header": True, "align": "left"},
                    {"text": t("common.col_detail", lang_norm), "is_header": True, "align": "left"},
                ],
                [
                    {"text": t("settings.row_language", lang_norm), "align": "left"},
                    {"text": lang_label, "align": "left"},
                ],
            ],
        },
    ]
    if not saved_remote:
        blocks.append(_rich_blockquote(t("settings.note_local_only", lang_norm)))
    blocks.extend(_make_rich_button_blocks(btn_rows))

    fb_lines = [
        f"*{t('settings.title', lang_norm)}*",
        "",
        t("settings.intro", lang_norm),
        "",
        f"*{t('settings.row_language', lang_norm)}*: {lang_label}",
    ]
    if not saved_remote:
        fb_lines.append(f"> {t('settings.note_local_only', lang_norm)}")
    return blocks, "\n".join(fb_lines), _rich_rows_to_inline_markup(btn_rows)


# --- Contributi foto vassoio (/contribuisci) ---
_CONTRIBUTE_PENDING_USERS: Dict[int, float] = {}
_CONTRIBUTE_LAST_UPLOAD_TS: Dict[int, float] = {}
_CONTRIBUTE_CACHED_FILE_ID: Optional[str] = None


def _resolve_contribute_channel_chat_id() -> Optional[Any]:
    """Risolve CONTRIBUTE_CHANNEL_ID in int (-100...) o username (@canale), oppure None."""
    raw = (CONTRIBUTE_CHANNEL_ID or "").strip()
    if not raw:
        return None
    if re.fullmatch(r"-?\d+", raw):
        return int(raw)
    return raw


def _get_contribute_guide_media_ref() -> Optional[str]:
    """Restituisce file_id in cache, file_id da env o URL HTTPS per assets/img/tray.jpg."""
    if _CONTRIBUTE_CACHED_FILE_ID:
        return _CONTRIBUTE_CACHED_FILE_ID
    if CONTRIBUTE_GUIDE_FILE_ID:
        return CONTRIBUTE_GUIDE_FILE_ID
    if CONTRIBUTE_GUIDE_IMAGE_URL:
        return CONTRIBUTE_GUIDE_IMAGE_URL
    return None


def _extract_file_id_from_rich_result(obj: Any) -> Optional[str]:
    """Estrae il file_id della foto più grande dalla risposta JSON di sendRichMessage."""
    if isinstance(obj, dict):
        photo_val = obj.get("photo")
        if isinstance(photo_val, list) and photo_val:
            last = photo_val[-1]
            if isinstance(last, dict) and last.get("file_id"):
                return str(last["file_id"])
        for val in obj.values():
            found = _extract_file_id_from_rich_result(val)
            if found:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = _extract_file_id_from_rich_result(item)
            if found:
                return found
    return None


def _arm_contribute_pending(user_id: int, now_ts: Optional[float] = None) -> None:
    """Segna l'utente come in attesa di inviare la foto del vassoio."""
    ts = float(now_ts if now_ts is not None else time.time())
    _prune_cache(_CONTRIBUTE_PENDING_USERS, USER_CACHE_MAX_SIZE)
    _CONTRIBUTE_PENDING_USERS[int(user_id)] = ts


def _is_contribute_pending(user_id: int, now_ts: Optional[float] = None) -> bool:
    """Verifica se l'utente è in attesa di inviare una foto (con TTL)."""
    uid = int(user_id)
    ts = _CONTRIBUTE_PENDING_USERS.get(uid)
    if ts is None:
        return False
    now_val = float(now_ts if now_ts is not None else time.time())
    if (now_val - ts) > CONTRIBUTE_PENDING_TTL_SECONDS:
        _CONTRIBUTE_PENDING_USERS.pop(uid, None)
        return False
    return True


def build_contribute_rich_message(
    lang: str = DEFAULT_LANG,
    media_ref: Optional[str] = None,
) -> Tuple[list, str, InlineKeyboardMarkup]:
    """Costruisce la guida Rich semplice per /contribuisci con illustrazione e bottone SCATTA LA FOTO."""
    lang_norm = resolve_lang(lang)
    tips = [
        t("contribute.tip_angle", lang_norm),
        t("contribute.tip_tray", lang_norm),
        t("contribute.tip_privacy", lang_norm),
    ]
    btn_rows = [[{"text": t("contribute.btn_snap", lang_norm), "callback_data": "contrib|start"}]]

    blocks: list = [{"type": "heading", "size": 1, "text": t("contribute.title", lang_norm)}]
    if media_ref:
        blocks.append({
            "type": "photo",
            "photo": {"type": "photo", "media": media_ref},
        })
    blocks.append({"type": "paragraph", "text": t("contribute.intro", lang_norm)})
    blocks.append(_rich_list_block(tips))
    blocks.extend(_make_rich_button_blocks(btn_rows))

    fb_lines = [
        f"*{t('contribute.title', lang_norm)}*",
        "",
        t("contribute.intro", lang_norm),
        *[f"• {tip}" for tip in tips],
    ]
    return blocks, "\n".join(fb_lines), _rich_rows_to_inline_markup(btn_rows)


def build_contribute_prompt_rich_message(
    lang: str = DEFAULT_LANG,
) -> Tuple[list, str, InlineKeyboardMarkup]:
    """Costruisce il promemoria immediato dopo il tap su SCATTA LA FOTO."""
    lang_norm = resolve_lang(lang)
    btn_rows = [[{"text": t("contribute.btn_cancel", lang_norm), "callback_data": "contrib|cancel"}]]
    blocks: list = [
        {"type": "heading", "size": 1, "text": t("contribute.prompt_title", lang_norm)},
        {"type": "paragraph", "text": t("contribute.prompt_body", lang_norm)},
        *_make_rich_button_blocks(btn_rows),
    ]
    fb_text = f"*{t('contribute.prompt_title', lang_norm)}*\n\n{t('contribute.prompt_body', lang_norm)}"
    return blocks, fb_text, _rich_rows_to_inline_markup(btn_rows)


def build_contribute_saved_rich_message(
    lang: str = DEFAULT_LANG,
) -> Tuple[list, str, InlineKeyboardMarkup]:
    """Costruisce il messaggio Rich di conferma dopo il salvataggio della foto nel canale."""
    lang_norm = resolve_lang(lang)
    btn_rows = [[{"text": t("contribute.btn_another", lang_norm), "callback_data": "contrib|start"}]]
    blocks: list = [
        {"type": "heading", "size": 1, "text": t("contribute.saved_title", lang_norm)},
        {"type": "paragraph", "text": t("contribute.saved_body", lang_norm)},
        *_make_rich_button_blocks(btn_rows),
    ]
    fb_text = f"*{t('contribute.saved_title', lang_norm)}*\n\n{t('contribute.saved_body', lang_norm)}"
    return blocks, fb_text, _rich_rows_to_inline_markup(btn_rows)


def build_contribute_archive_rich_message(
    user,
    now_dt: datetime,
    meal_label: str,
    user_caption: str = "",
    file_kind: str = "photo",
) -> Tuple[list, str, None]:
    """Costruisce il messaggio Rich di dettaglio per il gruppo/canale archivio con menù di oggi compresso."""
    lang_norm = DEFAULT_LANG
    date_str = now_dt.strftime("%Y-%m-%d")
    date_it = now_dt.strftime("%d/%m/%Y")
    time_it = now_dt.strftime("%H:%M")

    full_name_parts = [
        str(getattr(user, "first_name", "") or "").strip(),
        str(getattr(user, "last_name", "") or "").strip(),
    ]
    full_name = " ".join(p for p in full_name_parts if p).strip()
    username = str(getattr(user, "username", "") or "").strip().lstrip("@")
    user_id = getattr(user, "id", None)

    sender_bits: List[str] = []
    if full_name:
        sender_bits.append(full_name)
    if username:
        sender_bits.append(f"@{username}")
    sender_display = " ".join(sender_bits) if sender_bits else f"ID {user_id}"
    if user_id is not None and sender_bits:
        sender_display = f"{sender_display} (ID {user_id})"

    kind_label = "Documento (originale)" if file_kind == "document" else "Foto"
    table_rows = [
        [
            {"text": "VOCE", "is_header": True, "align": "left"},
            {"text": "DETTAGLIO", "is_header": True, "align": "left"},
        ],
        [
            {"text": "MITTENTE", "align": "left"},
            {"text": sender_display, "align": "left"},
        ],
        [
            {"text": "DATA E ORA", "align": "left"},
            {"text": f"{date_it} {time_it}", "align": "left"},
        ],
        [
            {"text": "PASTO", "align": "left"},
            {"text": meal_label, "align": "left"},
        ],
        [
            {"text": "TIPO", "align": "left"},
            {"text": kind_label, "align": "left"},
        ],
    ]
    clean_note = (user_caption or "").strip()
    if clean_note:
        table_rows.append([
            {"text": "NOTA", "align": "left"},
            {"text": clean_note, "align": "left"},
        ])

    day_menu = MENU.get(date_str)
    meal_menu = day_menu.get(meal_label) if isinstance(day_menu, dict) else None
    menu_blocks: list = []
    fb_menu_lines: List[str] = []

    if not isinstance(day_menu, dict) or not isinstance(meal_menu, dict) or not meal_menu:
        no_data = t("menu.no_data_date", lang_norm)
        menu_blocks.append({"type": "paragraph", "text": no_data})
        fb_menu_lines.append(no_data)
    else:
        active_canteens = _get_active_canteens(meal_menu)
        cat_order = ["Salati", "Primi Piatti", "Secondi Piatti", "Contorni", "Insalatone"]
        all_cats = cat_order + [c for c in meal_menu.keys() if c not in cat_order]
        has_any_dish = False
        for cat in all_cats:
            dishes = meal_menu.get(cat)
            if not isinstance(dishes, list) or not dishes:
                continue
            items: List[str] = []
            for d in dishes:
                if isinstance(d, dict):
                    d_name = str(d.get("name") or "").strip().capitalize()
                    if not d_name:
                        continue
                    avail = d.get("available_at", [])
                    if avail and set(avail) != active_canteens and len(active_canteens) > 1:
                        short = ", ".join(c.replace("Mensa ", "") for c in avail)
                        d_name = f"{d_name} ({t('common.only_in', lang_norm, canteens=short)})"
                    items.append(d_name)
                else:
                    raw_name = str(d).strip().capitalize()
                    if raw_name:
                        items.append(raw_name)
            if not items:
                continue
            has_any_dish = True
            course_title = localize_course_name(cat, lang_norm).upper()
            menu_blocks.append({"type": "heading", "size": 2, "text": course_title})
            menu_blocks.append(_rich_list_block(items))
            fb_menu_lines.append(f"*{course_title}*")
            fb_menu_lines.extend(f"• {it}" for it in items)
        if not has_any_dish:
            no_data = t("menu.no_data_meal", lang_norm, meal=meal_label)
            menu_blocks.append({"type": "paragraph", "text": no_data})
            fb_menu_lines.append(no_data)

    menu_summary = f"Menù di oggi ({date_it} - {meal_label})"
    blocks: list = [
        {"type": "heading", "size": 1, "text": "NUOVO CONTRIBUTO VASSOIO"},
        {"type": "table", "cells": table_rows},
        {
            "type": "details",
            "summary": menu_summary,
            "blocks": menu_blocks,
        },
    ]

    fb_lines = [
        "*NUOVO CONTRIBUTO VASSOIO*",
        f"*Mittente:* {_escape_md(sender_display)}",
        f"*Data e ora:* {date_it} {time_it}",
        f"*Pasto:* {meal_label}",
        f"*Tipo:* {kind_label}",
    ]
    if clean_note:
        fb_lines.append(f"*Nota:* {_escape_md(clean_note)}")
    fb_lines.extend(["", f"*{menu_summary}*", *fb_menu_lines])
    return blocks, "\n".join(fb_lines), None


async def send_contribute_guide_message(
    bot,
    chat_id: int,
    lang: str = DEFAULT_LANG,
) -> None:
    """Invia /contribuisci come Rich Message con foto (attach/cache file_id) e fallback sicuro a send_photo."""
    global _CONTRIBUTE_CACHED_FILE_ID

    media_ref = _get_contribute_guide_media_ref()
    has_local_file = bool(CONTRIBUTE_GUIDE_IMAGE_PATH and os.path.isfile(CONTRIBUTE_GUIDE_IMAGE_PATH))

    if media_ref:
        blocks, fb_text, fb_markup = build_contribute_rich_message(lang=lang, media_ref=media_ref)
        try:
            await bot._post(
                "sendRichMessage",
                data={"chat_id": chat_id, "rich_message": {"blocks": blocks}},
            )
            return
        except Exception as e:
            logger.warning(f"sendRichMessage /contribuisci (media_ref) fallito ({type(e).__name__}: {e}).")
    elif has_local_file and TELEGRAM_TOKEN:
        blocks, fb_text, fb_markup = build_contribute_rich_message(lang=lang, media_ref="attach://tray_guide")
        try:
            with open(CONTRIBUTE_GUIDE_IMAGE_PATH, "rb") as img_f:
                img_bytes = img_f.read()
            client = get_http_client()
            resp = await client.post(
                f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendRichMessage",
                data={
                    "chat_id": str(chat_id),
                    "rich_message": json.dumps({"blocks": blocks}),
                },
                files={"tray_guide": ("tray.jpg", img_bytes, "image/jpeg")},
                timeout=15.0,
            )
            payload = resp.json() if resp.content else {}
            if resp.status_code == 200 and payload.get("ok"):
                extracted = _extract_file_id_from_rich_result(payload.get("result"))
                if extracted:
                    _CONTRIBUTE_CACHED_FILE_ID = extracted
                return
            logger.warning(
                f"sendRichMessage /contribuisci (attach) fallito: HTTP {resp.status_code} "
                f"({payload.get('description') or 'unknown error'})"
            )
        except Exception as e:
            logger.warning(f"sendRichMessage /contribuisci (attach) errore ({type(e).__name__}).")
    else:
        blocks, fb_text, fb_markup = build_contribute_rich_message(lang=lang, media_ref=None)

    if media_ref:
        try:
            await bot.send_photo(
                chat_id=chat_id,
                photo=media_ref,
                caption=fb_text,
                parse_mode=ParseMode.MARKDOWN,
                reply_markup=fb_markup,
            )
            return
        except Exception as e:
            logger.warning(f"Fallback send_photo /contribuisci (media_ref) fallito ({type(e).__name__}: {e}).")
    if has_local_file:
        try:
            with open(CONTRIBUTE_GUIDE_IMAGE_PATH, "rb") as img_f:
                sent = await bot.send_photo(
                    chat_id=chat_id,
                    photo=img_f,
                    caption=fb_text,
                    parse_mode=ParseMode.MARKDOWN,
                    reply_markup=fb_markup,
                )
            if getattr(sent, "photo", None):
                _CONTRIBUTE_CACHED_FILE_ID = sent.photo[-1].file_id
            return
        except Exception as e:
            logger.warning(f"Fallback send_photo /contribuisci (local) fallito ({type(e).__name__}: {e}).")

    text_blocks, text_fb, text_markup = build_contribute_rich_message(lang=lang, media_ref=None)
    await send_rich_message_or_fallback(
        bot=bot,
        chat_id=chat_id,
        blocks=text_blocks,
        fallback_text=text_fb,
        fallback_markup=text_markup,
        is_group=False,
    )


# ==============================================================================
# 6. HANDLERS TELEGRAM
# ==============================================================================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Gestisce /start (privato: sticker + tastiera persistente + benvenuto; gruppo: effimero IT)."""
    chat = update.effective_chat
    user = update.effective_user
    if not chat:
        return
    is_private = chat.type == "private"
    is_group = chat.type in ("group", "supergroup")
    thread_id = _get_topic_thread_id(update.effective_message, chat)

    if is_private and user:
        await ensure_data_fresh()
        detected = resolve_lang(None, user.language_code)
        _, lang = await sync_user_profile_to_worker(
            telegram_id=user.id,
            username=user.username,
            first_name=user.first_name,
            detected_lang=detected,
        )
        if context.args and context.args[0].strip().lower() == "settings":
            await settings_command(update, context)
            return
        if context.args and context.args[0].strip().lower() == "contribuisci":
            await contribuisci_command(update, context)
            return
        if update.message and WELCOME_STICKER_ID:
            try:
                await update.message.reply_sticker(
                    WELCOME_STICKER_ID,
                    reply_markup=get_canteen_reply_keyboard(),
                )
            except Exception as e:
                logger.warning(f"Invio sticker fallito: {e}")
        blocks, fb_text, fb_markup = build_welcome_rich_message(is_group=False, lang=lang)
        await send_rich_message_or_fallback(
            bot=context.bot,
            chat_id=chat.id,
            blocks=blocks,
            fallback_text=fb_text,
            fallback_markup=fb_markup,
            is_group=False,
        )
        return

    if is_group and user:
        blocks, fb_text, fb_markup = build_welcome_rich_message(is_group=True, lang=DEFAULT_LANG)
        await send_rich_message_or_fallback(
            bot=context.bot,
            chat_id=chat.id,
            blocks=blocks,
            fallback_text=fb_text,
            fallback_markup=fb_markup,
            user_id=user.id,
            is_group=True,
            message_thread_id=thread_id,
        )


def _build_closures_notice_table(
    lang_norm: str,
    ref_date=None,
    max_days_ahead: Optional[int] = HOLIDAY_NOTICE_DAYS_AHEAD,
    canteen_id: Optional[str] = None,
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """Costruisce dinamicamente da D1 (FESTE) una tabella Rich strutturata (MENSA | PERIODO | STATO)."""
    today = ref_date or now_rome().date()
    horizon = today + timedelta(days=max_days_ahead) if max_days_ahead is not None else None
    show_canteen_col = canteen_id is None

    if show_canteen_col:
        target_canteens = sorted(CANTEENS.items(), key=lambda x: x[1])
        header = [
            {"text": t("common.col_canteen", lang_norm), "is_header": True, "align": "left"},
            {"text": t("closures_notice.col_period", lang_norm), "is_header": True, "align": "center"},
            {"text": t("closures_notice.col_status", lang_norm), "is_header": True, "align": "left"},
        ]
    else:
        c_name = CANTEENS.get(canteen_id, smart_title(canteen_id))
        target_canteens = [(canteen_id, c_name)]
        header = [
            {"text": t("closures_notice.col_period", lang_norm), "is_header": True, "align": "center"},
            {"text": t("closures_notice.col_status", lang_norm), "is_header": True, "align": "left"},
        ]

    table_rows: List[List[Dict[str, Any]]] = [header]
    fb_rows: List[str] = []

    for cid, cname in target_canteens:
        short_name = cname.replace("Mensa ", "")
        periods = []
        for f_period in FESTE.get(cid, []):
            try:
                s_dt = datetime.strptime(f_period["start_date"], "%Y-%m-%d").date()
                e_dt = datetime.strptime(f_period["end_date"], "%Y-%m-%d").date()
            except Exception:
                continue
            if e_dt < today:
                continue
            if horizon is not None and s_dt > horizon:
                continue
            periods.append((s_dt, e_dt, f_period))
        periods.sort(key=lambda item: (item[0], item[1]))

        for s_dt, e_dt, f_period in periods:
            period_label = s_dt.strftime("%d/%m") if s_dt == e_dt else f"{s_dt.strftime('%d/%m')} – {e_dt.strftime('%d/%m')}"
            status = f_period.get("status", "normal")
            cl_key = f"{cid}:{f_period['start_date']}:{f_period['end_date']}"
            base_note = str(
                (f_period.get("note_en") if lang_norm == "en" else f_period.get("note_it"))
                or f_period.get("note_it")
                or f_period.get("note_en")
                or ""
            ).strip()
            note = str(tr_db("closure", cl_key, "note", lang_norm, base_note)).strip()
            if not note:
                if status == "closed":
                    note = t("closures_notice.status_closed", lang_norm)
                elif status == "lunch_only":
                    note = t("closures_notice.status_lunch_only", lang_norm)
                elif status == "dinner_only":
                    note = t("closures_notice.status_dinner_only", lang_norm)
                else:
                    continue

            if show_canteen_col:
                table_rows.append([
                    {"text": short_name, "align": "left"},
                    {"text": period_label, "align": "center"},
                    {"text": note, "align": "left"},
                ])
                fb_rows.append(f"• *{_escape_md(short_name)}* ({period_label}): {_escape_md(note)}")
            else:
                table_rows.append([
                    {"text": period_label, "align": "center"},
                    {"text": note, "align": "left"},
                ])
                fb_rows.append(f"• *{period_label}*: {_escape_md(note)}")

    if len(table_rows) <= 1:
        return None, []
    return {"type": "table", "cells": table_rows}, fb_rows


def build_closures_broadcast_rich_message(
    lang: str = DEFAULT_LANG,
    today_date=None,
    max_days_ahead: Optional[int] = HOLIDAY_NOTICE_DAYS_AHEAD,
) -> Tuple[list, str, Optional[InlineKeyboardMarkup]]:
    """Costruisce dinamicamente da D1 (FESTE) il Rich Message delle chiusure/variazioni programmate."""
    lang_norm = resolve_lang(lang)
    ref_date = today_date or now_rome().date()
    cache_key = ("closures_broadcast", _DATA_VERSION, ref_date.isoformat(), max_days_ahead, lang_norm)
    cached = _ui_cache_get(cache_key)
    if cached is not None:
        return cached

    table_block, notice_fb = _build_closures_notice_table(lang_norm, ref_date, max_days_ahead=max_days_ahead)
    blocks: list = [
        {"type": "heading", "size": 1, "text": t("closures_notice.title", lang_norm)},
        {"type": "paragraph", "text": t("closures_notice.intro", lang_norm)},
    ]
    fb_lines = [
        f"*{_escape_md(t('closures_notice.title', lang_norm))}*",
        "",
        t("closures_notice.intro", lang_norm),
        "",
    ]
    if table_block is not None:
        blocks.append(table_block)
        fb_lines.extend(notice_fb)
    blocks.extend([
        {"type": "divider"},
        {"type": "paragraph", "text": t("closures_notice.footer", lang_norm)},
    ])
    fb_lines.extend(["", t("closures_notice.footer", lang_norm)])
    return _ui_cache_set(cache_key, (blocks, "\n".join(fb_lines), None))


async def menu_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Gestisce /menu (effimero IT nei gruppi, localizzato in privato)."""
    chat = update.effective_chat
    user = update.effective_user
    if not chat:
        return
    await ensure_data_fresh()
    is_group = chat.type in ("group", "supergroup")
    thread_id = _get_topic_thread_id(update.effective_message, chat)
    lang = DEFAULT_LANG if is_group else await get_user_lang(user.id, user.language_code) if user else DEFAULT_LANG

    blocks, fb_text, fb_markup = build_menu_selection_rich_message(lang=lang)
    await send_rich_message_or_fallback(
        bot=context.bot,
        chat_id=chat.id,
        blocks=blocks,
        fallback_text=fb_text,
        fallback_markup=fb_markup,
        user_id=user.id if (user and is_group) else None,
        is_group=is_group,
        message_thread_id=thread_id,
    )


async def links_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Gestisce /links (effimero IT nei gruppi, localizzato in privato)."""
    chat = update.effective_chat
    user = update.effective_user
    if not chat:
        return
    is_group = chat.type in ("group", "supergroup")
    thread_id = _get_topic_thread_id(update.effective_message, chat)
    lang = DEFAULT_LANG if is_group else await get_user_lang(user.id, user.language_code) if user else DEFAULT_LANG

    blocks, fb_text, fb_markup = build_links_rich_message(lang=lang)
    await send_rich_message_or_fallback(
        bot=context.bot,
        chat_id=chat.id,
        blocks=blocks,
        fallback_text=fb_text,
        fallback_markup=fb_markup,
        user_id=user.id if (user and is_group) else None,
        is_group=is_group,
        message_thread_id=thread_id,
    )


async def settings_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Gestisce /settings: in privato mostra selettore lingua, nei gruppi rimanda in privato."""
    chat = update.effective_chat
    user = update.effective_user
    if not chat or not user:
        return

    if chat.type in ("group", "supergroup"):
        lang = DEFAULT_LANG
        thread_id = _get_topic_thread_id(update.effective_message, chat)
        btn_label = t("btn.open_private", lang)
        btn_rows = [[{"text": btn_label, "url": f"https://t.me/{BOT_USERNAME}?start=settings"}]]
        blocks = [
            {"type": "heading", "size": 1, "text": t("settings.title", lang)},
            {"type": "paragraph", "text": t("settings.group_body", lang)},
            *_make_rich_button_blocks(btn_rows),
        ]
        fb_text = f"*{t('settings.title', lang)}*\n\n{t('settings.group_body', lang)}"
        await send_rich_message_or_fallback(
            bot=context.bot,
            chat_id=chat.id,
            blocks=blocks,
            fallback_text=fb_text,
            fallback_markup=_rich_rows_to_inline_markup(btn_rows),
            user_id=user.id,
            is_group=True,
            message_thread_id=thread_id,
        )
        return

    detected = resolve_lang(None, user.language_code)
    saved_remote, lang = await sync_user_profile_to_worker(
        telegram_id=user.id,
        username=user.username,
        first_name=user.first_name,
        detected_lang=detected,
    )
    blocks, fb_text, fb_markup = build_settings_rich_message(
        lang=lang,
        saved_remote=saved_remote,
    )
    await send_rich_message_or_fallback(
        bot=context.bot,
        chat_id=chat.id,
        blocks=blocks,
        fallback_text=fb_text,
        fallback_markup=fb_markup,
        is_group=False,
    )


async def contribuisci_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Gestisce /contribuisci: guida Rich con illustrazione e bottone SCATTA LA FOTO (nei gruppi rimanda in privato)."""
    chat = update.effective_chat
    user = update.effective_user
    if not chat or not user:
        return

    if chat.type in ("group", "supergroup"):
        lang = DEFAULT_LANG
        thread_id = _get_topic_thread_id(update.effective_message, chat)
        btn_rows = [[{"text": t("btn.open_private", lang), "url": f"https://t.me/{BOT_USERNAME}?start=contribuisci"}]]
        blocks = [
            {"type": "heading", "size": 1, "text": t("contribute.title", lang)},
            {"type": "paragraph", "text": t("contribute.group_body", lang)},
            *_make_rich_button_blocks(btn_rows),
        ]
        fb_text = f"*{t('contribute.title', lang)}*\n\n{t('contribute.group_body', lang)}"
        await send_rich_message_or_fallback(
            bot=context.bot,
            chat_id=chat.id,
            blocks=blocks,
            fallback_text=fb_text,
            fallback_markup=_rich_rows_to_inline_markup(btn_rows),
            user_id=user.id,
            is_group=True,
            message_thread_id=thread_id,
        )
        return

    lang = await get_user_lang(user.id, user.language_code)
    _arm_contribute_pending(user.id)
    await send_contribute_guide_message(context.bot, chat.id, lang=lang)


async def handle_contribute_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Riceve la foto (o file immagine) in privato e la salva nel canale Telegram configurato."""
    msg = update.message
    chat = update.effective_chat
    user = update.effective_user
    if not msg or not chat or not user or chat.type != "private":
        return

    lang = await get_user_lang(user.id, user.language_code)
    now_ts = time.time()
    if not _is_contribute_pending(user.id, now_ts=now_ts):
        await msg.reply_text(t("contribute.need_start", lang))
        return

    last_ts = _CONTRIBUTE_LAST_UPLOAD_TS.get(user.id, 0.0)
    if (now_ts - last_ts) < CONTRIBUTE_RATE_LIMIT_SECONDS:
        await msg.reply_text(t("contribute.rate_limited", lang))
        return

    channel_id = _resolve_contribute_channel_chat_id()
    if channel_id is None:
        logger.warning("CONTRIBUTE_CHANNEL_ID non configurato: impossibile salvare la foto ricevuta.")
        await msg.reply_text(t("contribute.not_configured", lang))
        return

    await ensure_data_fresh()
    now_dt = now_rome()
    meal_label = current_meal_type(now_dt)
    user_caption = (msg.caption or "").strip()

    if msg.document and msg.document.file_id:
        file_kind = "document"
        sent_media = await context.bot.send_document(
            chat_id=channel_id,
            document=msg.document.file_id,
        )
    elif msg.photo:
        file_kind = "photo"
        sent_media = await context.bot.send_photo(
            chat_id=channel_id,
            photo=msg.photo[-1].file_id,
        )
    else:
        return

    detail_blocks, detail_fb, _ = build_contribute_archive_rich_message(
        user=user,
        now_dt=now_dt,
        meal_label=meal_label,
        user_caption=user_caption,
        file_kind=file_kind,
    )
    await send_rich_message_or_fallback(
        bot=context.bot,
        chat_id=channel_id,
        blocks=detail_blocks,
        fallback_text=detail_fb,
        fallback_markup=None,
        is_group=True,
        allow_public_group=True,
        reply_to_message_id=getattr(sent_media, "message_id", None),
    )

    _prune_cache(_CONTRIBUTE_LAST_UPLOAD_TS, USER_CACHE_MAX_SIZE)
    _CONTRIBUTE_LAST_UPLOAD_TS[user.id] = now_ts
    _CONTRIBUTE_PENDING_USERS.pop(user.id, None)

    blocks, fb_text, fb_markup = build_contribute_saved_rich_message(lang=lang)
    await send_rich_message_or_fallback(
        bot=context.bot,
        chat_id=chat.id,
        blocks=blocks,
        fallback_text=fb_text,
        fallback_markup=fb_markup,
        is_group=False,
    )


async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Gestisce i click sui bottoni inline (rm, sel_canteen, upd, upd_id, upd_t, upd_rm, set|lang, contrib)."""
    query = update.callback_query
    if not query or not query.data:
        return

    data = query.data.split("|")
    action = data[0]
    user = query.from_user
    chat = query.message.chat if query.message else None
    is_group = bool(chat and chat.type in ("group", "supergroup"))
    lang = DEFAULT_LANG if is_group else await get_user_lang(user.id, user.language_code) if user else DEFAULT_LANG

    if action == "contrib" and len(data) >= 2:
        if is_group or not user or not chat:
            await query.answer()
            return
        sub = data[1]
        if sub == "start":
            _arm_contribute_pending(user.id)
            await query.answer()
            blocks, fb_text, fb_markup = build_contribute_prompt_rich_message(lang=lang)
            await send_rich_message_or_fallback(
                bot=context.bot,
                chat_id=chat.id,
                blocks=blocks,
                fallback_text=fb_text,
                fallback_markup=fb_markup,
                is_group=False,
            )
            return
        if sub == "cancel":
            _CONTRIBUTE_PENDING_USERS.pop(user.id, None)
            await query.answer()
            cancelled = t("contribute.cancelled", lang)
            await safe_edit_message(
                context.bot,
                query,
                text=cancelled,
                rich_blocks=[{"type": "paragraph", "text": cancelled}],
                reply_markup=None,
            )
            return

    if action == "set" and len(data) >= 3 and data[1] == "lang":
        new_lang = resolve_lang(data[2])
        if is_group or not user:
            await query.answer()
            return
        saved_remote, resolved = await sync_user_profile_to_worker(
            telegram_id=user.id,
            username=user.username,
            first_name=user.first_name,
            lang=new_lang,
        )
        await query.answer(t("settings.toast_lang_saved", resolved, lang_name=get_language_label(resolved)))
        blocks, fb_text, fb_markup = build_settings_rich_message(
            lang=resolved,
            saved_remote=saved_remote,
        )
        await safe_edit_message(context.bot, query, text=fb_text, rich_blocks=blocks, reply_markup=fb_markup)
        return

    try:
        await query.answer()
    except Exception:
        pass

    await ensure_data_fresh()

    if action == "rm" and len(data) >= 4:
        canteen_id, date_str, meal_type = data[1], data[2], data[3]
        blocks, fb_text, fb_markup = build_canteen_rich_message(canteen_id, date_str, meal_type, lang=lang)
        await safe_edit_message(context.bot, query, text=fb_text, rich_blocks=blocks, reply_markup=fb_markup)
        return

    if action == "sel_canteen" and len(data) >= 2:
        canteen_id = data[1]
        if canteen_id == "reset":
            blocks, fb_text, fb_markup = build_menu_selection_rich_message(lang=lang)
            await safe_edit_message(context.bot, query, text=fb_text, rich_blocks=blocks, reply_markup=fb_markup)
            return

        now_dt = now_rome()
        blocks, fb_text, fb_markup = build_canteen_rich_message(
            canteen_id,
            now_dt.strftime("%Y-%m-%d"),
            current_meal_type(now_dt),
            lang=lang,
        )
        await safe_edit_message(context.bot, query, text=fb_text, rich_blocks=blocks, reply_markup=fb_markup)
        return

    if action in ("upd", "upd_id", "upd_t", "upd_rm") and len(data) >= 2:
        raw_arg = "|".join(data[1:])
        dish_id: Optional[str] = None
        dish_name: str = raw_arg
        if action == "upd_id":
            dish_id = raw_arg.strip()
            dish_name = _DISH_ID_TO_NAME.get(dish_id, "")
        elif action == "upd_t":
            dish_name = _DISH_TOKEN_MAP.get(raw_arg.strip(), "")
        if not dish_name:
            return
        blocks, fb_text, fb_markup = build_dish_rich_message(
            dish_name,
            lang=lang,
            dish_id=dish_id,
        )
        await safe_edit_message(context.bot, query, text=fb_text, rich_blocks=blocks, reply_markup=fb_markup)


async def handle_canteen_text_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Gestisce il tap sui pulsanti persistenti delle mense in chat privata."""
    if not update.message or not update.effective_chat:
        return
    await ensure_data_fresh()
    text = (update.message.text or "").strip().upper()
    canteen_id = None
    for c_id, c_name in CANTEENS.items():
        if c_name.replace("Mensa ", "").upper() == text or c_id.upper() == text:
            canteen_id = c_id
            break
    if not canteen_id:
        return

    user = update.effective_user
    lang = await get_user_lang(user.id, user.language_code) if user else DEFAULT_LANG
    now_dt = now_rome()
    blocks, fb_text, fb_markup = build_canteen_rich_message(
        canteen_id,
        now_dt.strftime("%Y-%m-%d"),
        current_meal_type(now_dt),
        lang=lang,
    )
    await send_rich_message_or_fallback(
        bot=context.bot,
        chat_id=update.effective_chat.id,
        blocks=blocks,
        fallback_text=fb_text,
        fallback_markup=fb_markup,
        is_group=False,
    )


async def handle_group_mention(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Risponde in modo effimero (lingua IT) alle menzioni del bot nei gruppi."""
    if not update.message:
        return
    chat = update.effective_chat
    user = update.effective_user
    if not chat or chat.type not in ("group", "supergroup") or not user:
        return

    text = (update.message.text or update.message.caption or "").strip()
    bot_username = (context.bot.username or BOT_USERNAME).lower()
    msg_lower = text.lower()
    if f"@{bot_username}" not in msg_lower and f"@{BOT_USERNAME.lower()}" not in msg_lower:
        return

    await ensure_data_fresh()
    thread_id = _get_topic_thread_id(update.message, chat)
    canteen_id = None
    for c_id, c_name in CANTEENS.items():
        clean = c_name.replace("Mensa ", "").strip().lower()
        c_id_low = c_id.strip().lower()
        if (clean and re.search(rf"\b{re.escape(clean)}\b", msg_lower)) or (
            c_id_low and re.search(rf"\b{re.escape(c_id_low)}\b", msg_lower)
        ):
            canteen_id = c_id
            break

    if canteen_id:
        now_dt = now_rome()
        blocks, fb_text, fb_markup = build_canteen_rich_message(
            canteen_id,
            now_dt.strftime("%Y-%m-%d"),
            current_meal_type(now_dt),
            lang=DEFAULT_LANG,
        )
    else:
        blocks, fb_text, fb_markup = build_welcome_rich_message(is_group=True, lang=DEFAULT_LANG)

    await send_rich_message_or_fallback(
        bot=context.bot,
        chat_id=chat.id,
        blocks=blocks,
        fallback_text=fb_text,
        fallback_markup=fb_markup,
        user_id=user.id,
        is_group=True,
        message_thread_id=thread_id,
    )


async def inline_query(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Gestisce le ricerche inline (vuota, i:, t:, p:) con supporto multilingua e icone xunipibot/core."""
    iq = update.inline_query
    if not iq:
        return
    await ensure_data_fresh()
    query = iq.query or ""
    user = iq.from_user
    chat_type = getattr(iq, "chat_type", None)
    if chat_type in ("group", "supergroup"):
        lang = DEFAULT_LANG
    elif user:
        lang = await get_user_lang(user.id, user.language_code)
    else:
        lang = DEFAULT_LANG

    results: List[InlineQueryResultArticle] = []
    now_dt = now_rome()
    today_str = now_dt.strftime("%Y-%m-%d")
    meal_type = current_meal_type(now_dt)

    if not query:
        blocks_all, _, _ = build_canteen_rich_message("all", today_str, meal_type, lang=lang, today_date=now_dt.date())
        results.append(InlineQueryResultArticle(
            id=str(uuid4()),
            title=t("common.all_canteens", lang),
            description=t("inline.all_desc", lang),
            thumbnail_url=ICONS["tutte"],
            thumbnail_width=INLINE_THUMBNAIL_SIZE,
            thumbnail_height=INLINE_THUMBNAIL_SIZE,
            input_message_content=CustomInputRichMessageContent(blocks_all),
        ))

        for c_id, c_name in sorted(CANTEENS.items(), key=lambda x: x[1]):
            blocks_c, _, _ = build_canteen_rich_message(c_id, today_str, meal_type, lang=lang, today_date=now_dt.date())
            results.append(InlineQueryResultArticle(
                id=str(uuid4()),
                title=c_name.upper(),
                description=t("inline.canteen_desc", lang),
                thumbnail_url=ICONS["mensa"],
                thumbnail_width=INLINE_THUMBNAIL_SIZE,
                thumbnail_height=INLINE_THUMBNAIL_SIZE,
                input_message_content=CustomInputRichMessageContent(blocks_c),
            ))

        instructions = [
            ("inst_p", "inline.inst_dish_title", "inline.inst_dish_desc", "inline.inst_dish_heading", "inline.inst_dish_body", "p:"),
            ("inst_i", "inline.inst_info_title", "inline.inst_info_desc", "inline.inst_info_heading", "inline.inst_info_body", "i:"),
            ("inst_t", "inline.inst_rates_title", "inline.inst_rates_desc", "inline.inst_rates_heading", "inline.inst_rates_body", "t:"),
        ]
        for inst_id, title_k, desc_k, head_k, body_k, switch_q in instructions:
            results.append(InlineQueryResultArticle(
                id=inst_id,
                title=t(title_k, lang),
                description=t(desc_k, lang),
                thumbnail_url=ICONS["info"],
                thumbnail_width=INLINE_THUMBNAIL_SIZE,
                thumbnail_height=INLINE_THUMBNAIL_SIZE,
                input_message_content=CustomInputRichMessageContent([
                    {"type": "heading", "size": 1, "text": t(head_k, lang)},
                    {"type": "paragraph", "text": t(body_k, lang, bot_username=BOT_USERNAME)},
                    {
                        "type": "buttons",
                        "align": "center",
                        "buttons": [{"text": t("btn.try_now", lang), "switch_inline_query_current_chat": switch_q}],
                    },
                ]),
            ))

        results.append(InlineQueryResultArticle(
            id=str(uuid4()),
            title=t("inline.ig_title", lang),
            description=t("inline.ig_desc", lang),
            thumbnail_url=ICONS["instagram"],
            thumbnail_width=INLINE_THUMBNAIL_SIZE,
            thumbnail_height=INLINE_THUMBNAIL_SIZE,
            input_message_content=CustomInputRichMessageContent([
                {"type": "heading", "size": 1, "text": t("inline.ig_heading", lang)},
                {"type": "paragraph", "text": t("inline.ig_body", lang)},
                {
                    "type": "buttons",
                    "align": "center",
                    "buttons": [{"text": t("btn.open_ig", lang), "url": INSTAGRAM_URL}],
                },
            ]),
        ))

        results.append(InlineQueryResultArticle(
            id=str(uuid4()),
            title=t("inline.gh_title", lang),
            description=t("inline.gh_desc", lang),
            thumbnail_url=ICONS["github"],
            thumbnail_width=INLINE_THUMBNAIL_SIZE,
            thumbnail_height=INLINE_THUMBNAIL_SIZE,
            input_message_content=CustomInputRichMessageContent([
                {"type": "heading", "size": 1, "text": t("inline.gh_heading", lang)},
                {"type": "paragraph", "text": t("inline.gh_body", lang)},
                {
                    "type": "buttons",
                    "align": "center",
                    "buttons": [{"text": t("btn.open_repo", lang), "url": GITHUB_REPO_URL}],
                },
            ]),
        ))

        await iq.answer(results, cache_time=0, is_personal=True)
        return

    q_low = query.lower()

    if q_low.startswith("i:"):
        search_term = query[2:].strip().lower()
        for canteen in CANTEENS_FULL:
            c_name = canteen["name"]
            if not search_term or search_term in c_name.lower():
                seats = canteen.get("seats", t("common.na", lang))
                blocks, _, _ = build_canteen_info_rich_message(canteen, lang=lang, today_date=now_dt.date())
                results.append(InlineQueryResultArticle(
                    id=str(uuid4()),
                    title=t("common.canteen_info_title", lang, name=c_name),
                    description=t("common.capacity_line", lang, seats=seats),
                    thumbnail_url=ICONS["mensa"],
                    thumbnail_width=INLINE_THUMBNAIL_SIZE,
                    thumbnail_height=INLINE_THUMBNAIL_SIZE,
                    input_message_content=CustomInputRichMessageContent(blocks),
                ))
        button = None if results else InlineQueryResultsButton(text=t("inline.no_canteen", lang), start_parameter="help")
        await iq.answer(results, cache_time=0, is_personal=True, button=button)
        return

    if q_low.startswith("t:"):
        search_term = query[2:].strip()
        if not search_term:
            blocks_all_rates, _, _ = build_all_rates_rich_message(lang=lang)
            results.append(InlineQueryResultArticle(
                id=str(uuid4()),
                title=t("inline.rates_table_title", lang),
                description=t("inline.rates_table_desc", lang),
                thumbnail_url=ICONS["table"],
                thumbnail_width=INLINE_THUMBNAIL_SIZE,
                thumbnail_height=INLINE_THUMBNAIL_SIZE,
                input_message_content=CustomInputRichMessageContent(blocks_all_rates),
            ))
            await iq.answer(results, cache_time=0, is_personal=True)
            return

        try:
            isee_val: Optional[float] = None
            band: Optional[Dict[str, Any]] = None
            scholarship_keywords = ("borsa", "dsu", "borsista", "scholarship", "gratis", "free", "idoneo")
            if any(k in search_term.lower() for k in scholarship_keywords):
                band = next((r for r in RATES if r.get("scholarship") is True), None)
            else:
                isee_val = float(search_term.replace(",", "."))
                band = get_rates_for_isee(isee_val)

            if band:
                blocks_rate, _, _ = build_rate_rich_message(band, isee_val=isee_val, lang=lang)
                for key in ("pasto_completo", "pasto_ridotto_a", "pasto_ridotto_b", "pasto_ridotto_c"):
                    results.append(InlineQueryResultArticle(
                        id=str(uuid4()),
                        title=localize_meal_combo_label(key, lang),
                        description=format_price(band.get(key), lang),
                        thumbnail_url=ICONS["money"],
                        thumbnail_width=INLINE_THUMBNAIL_SIZE,
                        thumbnail_height=INLINE_THUMBNAIL_SIZE,
                        input_message_content=CustomInputRichMessageContent(blocks_rate),
                    ))
            else:
                button = InlineQueryResultsButton(text=t("inline.invalid_number", lang), start_parameter="help")
                await iq.answer([], cache_time=0, is_personal=True, button=button)
                return
        except ValueError:
            button = InlineQueryResultsButton(text=t("inline.invalid_number", lang), start_parameter="help")
            await iq.answer([], cache_time=0, is_personal=True, button=button)
            return

        await iq.answer(results, cache_time=0, is_personal=True)
        return

    if not q_low.startswith("p:"):
        return

    search_term = query[2:].strip().lower()
    today_date = now_dt.date()
    seen_dishes = set()
    matched_entries: List[Tuple[str, str, int, Optional[int]]] = []

    for date_str in sorted(MENU.keys()):
        if len(matched_entries) >= 49:
            break
        try:
            menu_date = datetime.strptime(date_str, "%Y-%m-%d").date()
        except ValueError:
            continue
        if menu_date < today_date:
            continue
        days_diff = (menu_date - today_date).days
        day_menu = MENU.get(date_str)
        if not isinstance(day_menu, dict):
            continue

        for meal in ("Pranzo", "Cena"):
            meal_data = day_menu.get(meal)
            if not isinstance(meal_data, dict):
                continue
            for dishes in meal_data.values():
                if not isinstance(dishes, list):
                    continue
                for dish in dishes:
                    if len(matched_entries) >= 49:
                        break
                    dish_str = dish.get("name", "") if isinstance(dish, dict) else str(dish)
                    if search_term not in dish_str.lower():
                        continue
                    clean_dish_name = dish_str.strip().upper()
                    if clean_dish_name in seen_dishes:
                        continue
                    seen_dishes.add(clean_dish_name)

                    date_fmt = format_date_label(datetime.combine(menu_date, dt_time(12, 0)), lang)
                    meal_short = t("common.meal_short_lunch" if meal == "Pranzo" else "common.meal_short_dinner", lang)
                    desc = t("inline.dish_desc", lang, date=date_fmt, meal=meal_short)
                    if isinstance(dish, dict) and dish.get("available_at"):
                        c_desc = ", ".join(c.replace("Mensa ", "").upper() for c in dish["available_at"])
                        desc = f"{desc}\n{c_desc}"
                    dsu_id = dish.get("dsu_piatto_id") if isinstance(dish, dict) else None
                    matched_entries.append((clean_dish_name, desc, days_diff, dsu_id))

    for clean_dish_name, desc, days_diff, dsu_id in matched_entries:
        dish_blocks, _, _ = build_dish_rich_message(
            clean_dish_name,
            lang=lang,
            today_date=today_date,
            dish_id=dsu_id,
        )
        results.append(InlineQueryResultArticle(
            id=str(uuid4()),
            title=clean_dish_name,
            description=desc,
            thumbnail_url=get_number_badge_url(days_diff),
            thumbnail_width=INLINE_THUMBNAIL_SIZE,
            thumbnail_height=INLINE_THUMBNAIL_SIZE,
            input_message_content=CustomInputRichMessageContent(dish_blocks),
        ))

    button = None if results else InlineQueryResultsButton(text=t("inline.no_dish", lang), start_parameter="help")
    await iq.answer(results, cache_time=5, is_personal=True, button=button)


async def bot_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Error handler globale obbligatorio: logga Conflict, errori di rete e eccezioni."""
    err = context.error
    if isinstance(err, Conflict):
        logger.warning(f"Conflitto polling Telegram (altra istanza attiva?): {err}")
        return
    if isinstance(err, (NetworkError, TimedOut)):
        logger.warning(f"Errore di rete temporaneo Telegram: {err}")
        return
    logger.exception(f"Eccezione non gestita durante l'elaborazione dell'update {update}: {err}")


# ==============================================================================
# 7. LIFECYCLE (POST_INIT, POST_SHUTDOWN, MAIN)
# ==============================================================================

async def post_init(application: Application) -> None:
    """Registra comandi multilingua per scope, avvia refresh dati opzionale e keep-alive."""
    try:
        for lang_code in SUPPORTED_LANGS:
            priv_cmds = [
                BotCommand("start", t("cmd.start", lang_code)),
                BotCommand("menu", t("cmd.menu", lang_code)),
                BotCommand("contribuisci", t("cmd.contribuisci", lang_code)),
                BotCommand("settings", t("cmd.settings", lang_code)),
                BotCommand("links", t("cmd.links", lang_code)),
            ]
            await application.bot.set_my_commands(
                commands=priv_cmds,
                scope=BotCommandScopeAllPrivateChats(),
                language_code=lang_code,
            )
            if lang_code == DEFAULT_LANG:
                await application.bot.set_my_commands(
                    commands=priv_cmds,
                    scope=BotCommandScopeAllPrivateChats(),
                )
                grp_cmds_ephemeral = [
                    {"command": "start", "description": t("cmd.start", DEFAULT_LANG), "is_ephemeral": True},
                    {"command": "menu", "description": t("cmd.menu", DEFAULT_LANG), "is_ephemeral": True},
                    {"command": "contribuisci", "description": t("cmd.contribuisci", DEFAULT_LANG), "is_ephemeral": True},
                    {"command": "links", "description": t("cmd.links", DEFAULT_LANG), "is_ephemeral": True},
                ]
                try:
                    await application.bot._post(
                        "setMyCommands",
                        data={"commands": grp_cmds_ephemeral, "scope": {"type": "all_group_chats"}},
                    )
                except Exception as e_eph:
                    logger.warning(f"Comandi effimeri per gruppi non supportati ({e_eph}), rimuovo comandi gruppi.")
                    await application.bot.set_my_commands(
                        commands=[],
                        scope=BotCommandScopeAllGroupChats(),
                    )
    except Exception as e:
        logger.warning(f"Configurazione set_my_commands fallita: {e}")

    if ENABLE_WORKER_API:
        try:
            await refresh_data_from_worker(force=True)
        except Exception as e:
            logger.warning(f"Bootstrap iniziale dal Worker fallito: {e}")
        start_data_refresh_task()

    start_keepalive_task()


async def post_shutdown(application: Application) -> None:
    """Ferma refresh dati, keep-alive, chiude il client httpx e spegne l'healthcheck HTTP."""
    global _BOT_POLLING_ACTIVE, _http_client
    _BOT_POLLING_ACTIVE = False
    await stop_data_refresh_task()
    await stop_keepalive_task()
    if _http_client and not _http_client.is_closed:
        await _http_client.aclose()
        _http_client = None
    await asyncio.to_thread(stop_healthcheck_server)


def main() -> None:
    """Avvia il bot con configurazione sicura da variabili d'ambiente."""
    global TELEGRAM_TOKEN, BOT_SECRET, _BOT_POLLING_ACTIVE

    token = (
        TELEGRAM_TOKEN
        or os.environ.get("TELEGRAM_TOKEN")
        or os.environ.get("BOT_TOKEN")
        or ""
    ).strip()
    if not token:
        logger.error(
            "ERRORE CRITICO: TELEGRAM_TOKEN non trovato nell'ambiente! "
            "Imposta 'TELEGRAM_TOKEN' (o 'BOT_TOKEN')."
        )
        sys.exit(1)

    secret = (BOT_SECRET or os.environ.get("BOT_SECRET") or "").strip()
    if not ENABLE_WORKER_API:
        logger.error(
            "ERRORE CRITICO: CLOUDFLARE_WORKER_URL mancante o ENABLE_WORKER_API=0! "
            "I file locali in data/ non sono più supportati."
        )
        sys.exit(1)
    if not secret:
        logger.error(
            "ERRORE CRITICO: BOT_SECRET non trovato nell'ambiente! "
            "Imposta 'BOT_SECRET' (non viene più usato TELEGRAM_TOKEN come fallback)."
        )
        sys.exit(1)

    TELEGRAM_TOKEN = token
    BOT_SECRET = secret

    _BOT_POLLING_ACTIVE = True
    start_healthcheck_server()

    application = (
        Application.builder()
        .token(token)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    application.add_error_handler(bot_error_handler)

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("menu", menu_command))
    application.add_handler(CommandHandler("contribuisci", contribuisci_command))
    application.add_handler(CommandHandler("settings", settings_command))
    application.add_handler(CommandHandler("links", links_command))

    application.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE & (filters.PHOTO | filters.Document.IMAGE),
            handle_contribute_photo,
        )
    )

    # Registrato sempre (match dinamico su CANTEENS, caricati dal Worker in post_init)
    application.add_handler(
        MessageHandler(filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND, handle_canteen_text_message)
    )

    application.add_handler(
        MessageHandler(
            filters.ChatType.GROUPS & (filters.Entity("mention") | filters.Regex(rf"(?i)@{re.escape(BOT_USERNAME)}")),
            handle_group_mention,
        )
    )
    application.add_handler(CallbackQueryHandler(button_handler))
    application.add_handler(InlineQueryHandler(inline_query))
    # group=1: gira dopo gli handler principali, così /start e /settings non duplicano la sync
    application.add_handler(TypeHandler(Update, track_any_user_handler), group=1)

    if USE_WEBHOOK and resolve_keepalive_url():
        port = int(os.environ.get("PORT", "8443"))
        webhook_base = resolve_keepalive_url().rstrip("/")
        logger.info(f"Avvio {BOT_SERVICE_NAME} in modalità WEBHOOK su porta {port}")
        try:
            application.run_webhook(
                listen="0.0.0.0",
                port=port,
                url_path=token,
                webhook_url=f"{webhook_base}/{token}",
                allowed_updates=Update.ALL_TYPES,
            )
        finally:
            _BOT_POLLING_ACTIVE = False
        return

    logger.info(f"Avvio {BOT_SERVICE_NAME} in modalità POLLING...")
    try:
        application.run_polling(allowed_updates=Update.ALL_TYPES)
    finally:
        _BOT_POLLING_ACTIVE = False


if __name__ == "__main__":
    main()
