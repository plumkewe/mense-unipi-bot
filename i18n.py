import json
import os
import re
from datetime import datetime
from typing import Any, Dict, Optional, Tuple
from zoneinfo import ZoneInfo

DEFAULT_LANG = "it"
NON_IT_FALLBACK_LANG = "en"
_PREFERRED_ORDER = ("it", "en")
_LOCALES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "locales")
_ROME_TZ = ZoneInfo("Europe/Rome")

_WEEKDAYS_BY_LANG: Dict[str, Tuple[str, ...]] = {
    "it": ("LUN", "MAR", "MER", "GIO", "VEN", "SAB", "DOM"),
    "en": ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"),
}

_MONTHS_BY_LANG: Dict[str, Tuple[str, ...]] = {
    "it": ("", "GEN", "FEB", "MAR", "APR", "MAG", "GIU", "LUG", "AGO", "SET", "OTT", "NOV", "DIC"),
    "en": ("", "JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"),
}

_ROMAN_TITLE_RE = re.compile(
    r"\b(Ii|Iii|Iv|Vi|Vii|Viii|Ix|Xi|Xii|Xiii|Xiv|Xv|Xvi|Xvii|Xviii|Xix|Xx)\b"
)

_MEAL_MAP_BY_LANG: Dict[str, Dict[str, str]] = {
    "it": {
        "pranzo": "Pranzo",
        "cena": "Cena",
    },
    "en": {
        "pranzo": "Lunch",
        "cena": "Dinner",
    },
}

_COURSE_MAP_BY_LANG: Dict[str, Dict[str, str]] = {
    "it": {
        "primi piatti": "Primi",
        "primi": "Primi",
        "secondi piatti": "Secondi",
        "secondi": "Secondi",
        "contorni": "Contorni",
        "salati": "Salati",
        "insalatone": "Insalatone",
        "pizze": "Pizze",
        "dolci": "Dolci",
        "frutta": "Frutta",
    },
    "en": {
        "primi piatti": "First Courses",
        "primi": "First Courses",
        "secondi piatti": "Second Courses",
        "secondi": "Second Courses",
        "contorni": "Sides",
        "salati": "Savory Snacks",
        "insalatone": "Salads",
        "pizze": "Pizza",
        "dolci": "Desserts",
        "frutta": "Fruit",
    },
}

_SERVICE_MAP_BY_LANG: Dict[str, Dict[str, str]] = {
    "it": {
        "mensa": "Mensa",
        "pizzeria": "Pizzeria",
        "prendi e vai": "Prendi e vai",
        "prendi_e_vai": "Prendi e vai",
        "vegetariani": "Vegetariani",
        "gluten-free": "Gluten-free",
    },
    "en": {
        "mensa": "Canteen",
        "pizzeria": "Pizzeria",
        "prendi e vai": "Takeaway",
        "prendi_e_vai": "Takeaway",
        "vegetariani": "Vegetarian",
        "gluten-free": "Gluten-free",
    },
}

_MEAL_COMBO_KEY_MAP = {
    "pasto_completo": "rates.meal_full",
    "pasto_ridotto_a": "rates.meal_reduced_a",
    "pasto_ridotto_b": "rates.meal_reduced_b",
    "pasto_ridotto_c": "rates.meal_reduced_c",
}


def load_translations(locales_dir: str = _LOCALES_DIR) -> Dict[str, Dict[str, str]]:
    """Carica tutti i cataloghi JSON da locales/ validando la struttura chiave -> stringa."""
    loaded: Dict[str, Dict[str, str]] = {}
    if not os.path.isdir(locales_dir):
        return loaded

    for fname in sorted(os.listdir(locales_dir)):
        if not fname.endswith(".json"):
            continue
        lang_code = os.path.splitext(fname)[0].strip().lower()
        if not lang_code:
            continue
        fpath = os.path.join(locales_dir, fname)
        with open(fpath, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            loaded[lang_code] = {str(k): str(v) for k, v in raw.items()}

    ordered: Dict[str, Dict[str, str]] = {}
    for code in _PREFERRED_ORDER:
        if code in loaded:
            ordered[code] = loaded[code]
    for code in sorted(loaded):
        if code not in ordered:
            ordered[code] = loaded[code]
    return ordered


TRANSLATIONS: Dict[str, Dict[str, str]] = load_translations()
SUPPORTED_LANGS: Tuple[str, ...] = tuple(TRANSLATIONS.keys()) or (DEFAULT_LANG,)


def normalize_lang_code(candidate: Optional[str]) -> Optional[str]:
    """Normalizza un tag lingua (es. 'en-US' -> 'en'); altre lingue non italiane ricadono su 'en'."""
    if not candidate:
        return None
    code = str(candidate).replace("_", "-").split("-")[0].strip().lower()
    if not code:
        return None
    if code in SUPPORTED_LANGS:
        return code
    if NON_IT_FALLBACK_LANG in SUPPORTED_LANGS:
        return NON_IT_FALLBACK_LANG
    return DEFAULT_LANG


def resolve_lang(
    user_lang_pref: Optional[str] = None,
    telegram_lang_code: Optional[str] = None,
) -> str:
    """Risolve la lingua attiva: preferenza salvata -> Telegram (non-IT -> EN) -> default IT."""
    for candidate in (user_lang_pref, telegram_lang_code):
        norm = normalize_lang_code(candidate)
        if norm:
            return norm
    return DEFAULT_LANG


def get_language_label(lang: str) -> str:
    """Restituisce il nome nativo della lingua (es. 'Italiano', 'English')."""
    lang_norm = resolve_lang(lang)
    return TRANSLATIONS.get(lang_norm, {}).get("meta.language_name", lang_norm.upper())


def t(key: str, lang: str = DEFAULT_LANG, **kwargs: Any) -> str:
    """Traduce una chiave dal catalogo i18n con fallback sicuro sul default."""
    lang_norm = resolve_lang(lang)
    template = (
        TRANSLATIONS.get(lang_norm, {}).get(key)
        or TRANSLATIONS.get(DEFAULT_LANG, {}).get(key)
        or key
    )
    if not kwargs:
        return template
    try:
        return template.format(**kwargs)
    except Exception:
        return template


def smart_title(text: Any, fix_roman: bool = True) -> str:
    """Applica Title Case preservando i numeri romani maiuscoli (es. 'Modulo II', 'Parte IV')."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    titled = raw.title()
    if not fix_roman:
        return titled
    return _ROMAN_TITLE_RE.sub(lambda m: m.group(1).upper(), titled)


def format_weekday_month(dt: datetime, lang: str = DEFAULT_LANG) -> Tuple[str, str]:
    """Restituisce (giorno_settimana_breve, mese_breve) localizzati."""
    lang_norm = resolve_lang(lang)
    weekdays = _WEEKDAYS_BY_LANG.get(lang_norm, _WEEKDAYS_BY_LANG[DEFAULT_LANG])
    months = _MONTHS_BY_LANG.get(lang_norm, _MONTHS_BY_LANG[DEFAULT_LANG])
    return weekdays[dt.weekday()], months[dt.month]


def format_weekday_name(weekday_idx: int, lang: str = DEFAULT_LANG) -> str:
    """Restituisce il nome breve del giorno della settimana (0=Lun .. 6=Dom)."""
    lang_norm = resolve_lang(lang)
    weekdays = _WEEKDAYS_BY_LANG.get(lang_norm, _WEEKDAYS_BY_LANG[DEFAULT_LANG])
    return weekdays[weekday_idx % 7]


def format_date_label(dt: datetime, lang: str = DEFAULT_LANG) -> str:
    """Formatta una data breve localizzata (es. 'LUN 19 DIC' o 'MON 19 DEC')."""
    wd, month = format_weekday_month(dt, lang)
    return f"{wd} {dt.day} {month}"


def format_datetime_label(dt: datetime, lang: str = DEFAULT_LANG) -> str:
    """Formatta data e ora per timestamp 'Ultimo aggiornamento'."""
    lang_norm = resolve_lang(lang)
    if dt.tzinfo is not None:
        dt = dt.astimezone(_ROME_TZ)
    if lang_norm == "en":
        return dt.strftime("%d/%m/%Y at %H:%M")
    return dt.strftime("%d/%m/%Y alle %H:%M")


def localize_meal_type(raw_meal: Any, lang: str = DEFAULT_LANG) -> str:
    """Localizza 'Pranzo'/'Cena' mantenendo il valore originale come fallback."""
    lang_norm = resolve_lang(lang)
    cleaned = str(raw_meal or "").strip()
    if not cleaned:
        return ""
    mapping = _MEAL_MAP_BY_LANG.get(lang_norm, _MEAL_MAP_BY_LANG[DEFAULT_LANG])
    return mapping.get(cleaned.lower(), cleaned.capitalize())


def localize_course_name(raw_course: Any, lang: str = DEFAULT_LANG) -> str:
    """Localizza la portata (es. 'Primi Piatti' -> 'Primi' / 'First Courses')."""
    lang_norm = resolve_lang(lang)
    cleaned = str(raw_course or "").strip()
    if not cleaned:
        return ""
    mapping = _COURSE_MAP_BY_LANG.get(lang_norm, _COURSE_MAP_BY_LANG[DEFAULT_LANG])
    low = cleaned.lower()
    if low in mapping:
        return mapping[low]
    return re.sub(r"\s+piatti$", "", cleaned, flags=re.IGNORECASE).strip()


def localize_canteen_service(raw_service: Any, lang: str = DEFAULT_LANG) -> str:
    """Localizza i servizi offerti dalla mensa."""
    lang_norm = resolve_lang(lang)
    cleaned = str(raw_service or "").strip()
    if not cleaned:
        return ""
    mapping = _SERVICE_MAP_BY_LANG.get(lang_norm, _SERVICE_MAP_BY_LANG[DEFAULT_LANG])
    return mapping.get(cleaned.lower(), cleaned.replace("_", " ").capitalize())


def localize_rate_label(band: Dict[str, Any], lang: str = DEFAULT_LANG) -> str:
    """Localizza l'etichetta compatta della fascia ISEE o borsa ARDSU."""
    lang_norm = resolve_lang(lang)
    if band.get("scholarship"):
        return t("rates.scholarship_label", lang_norm)
    orig = str(band.get("original_label") or "").strip()
    return orig.replace("≤ € ", "≤ ").replace("> € ", "> ").replace(" ≤ € ", " - ")


def localize_meal_combo_label(combo_key: str, lang: str = DEFAULT_LANG) -> str:
    """Restituisce il nome localizzato del tipo pasto (Completo, Ridotto A/B/C)."""
    key = _MEAL_COMBO_KEY_MAP.get(combo_key)
    if key:
        return t(key, lang)
    return smart_title(combo_key.replace("_", " "), fix_roman=False)


def format_price(price: Optional[float], lang: str = DEFAULT_LANG) -> str:
    """Formatta un prezzo pasto gestendo il caso gratuito e N/A."""
    if price is None:
        return t("common.na", lang)
    try:
        val = float(price)
    except (TypeError, ValueError):
        return t("common.na", lang)
    if val == 0:
        return t("common.free", lang)
    return f"€ {val:.2f}"
