#!/usr/bin/env python3
import json
import shutil
import os
import re
import sys
import sqlite3
import smtplib
import ssl
import threading
import tempfile
import time
import traceback
import unicodedata
from datetime import datetime, timezone, timedelta
from email.message import EmailMessage
from email.parser import BytesParser
from email import policy
from contextlib import closing

HISTORY_RETENTION_DAYS = 45
DB_MAINTENANCE_INTERVAL_HOURS = 24
INACTIVE_ITEM_RETENTION_DAYS = 365
IDENTITY_HISTORY_RETENTION_DAYS = 730
VACUUM_MIN_FREE_BYTES = 32 * 1024 * 1024
VACUUM_MIN_FREE_RATIO = 0.25
VACUUM_MIN_INTERVAL_DAYS = 30
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode, urlparse, parse_qs
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo
import html

BASE = Path("/data")
ASSET_DIR = Path("/app/assets")
CONFIG_PATH = BASE / "config.json"
DB_PATH = BASE / "nouveautes.sqlite3"
BACKUP_DIR = BASE / "backups"
BACKUP_CHECK_SECONDS = 20
SCAN_CHECK_SECONDS = 5
EMAIL_CHECK_SECONDS = 15
EMAIL_RETRY_MINUTES = 10

APP_NAME = "Xtream What's New"
APP_VERSION = "1.2.0"
APP_USER_AGENT = f"Mozilla/5.0 Xtream-Whats-New/{APP_VERSION}"

def utc_now():
    return datetime.now(timezone.utc)

def iso_now():
    return utc_now().isoformat()

def parse_epoch(value):
    if value is None or value == "":
        return None
    try:
        n = float(value)
        if n > 10_000_000_000:
            n /= 1000.0
        return datetime.fromtimestamp(n, tz=timezone.utc)
    except Exception:
        return None

def safe_text(v):
    return "" if v is None else str(v)


def env_text(name, default=""):
    """Lit une variable d'environnement sans jamais l'afficher dans les logs."""
    return safe_text(os.environ.get(name, default))


SUPPORTED_UI_LANGUAGES = ("fr", "en")

COUNTRY_LABELS = {
    "fr": {
        "FR": "France", "BE": "Belgique", "CH": "Suisse", "DE": "Allemagne",
        "IT": "Italie", "ES": "Espagne", "PT": "Portugal", "GB": "Royaume-Uni",
        "IE": "Irlande", "NL": "Pays-Bas", "LU": "Luxembourg", "AT": "Autriche",
        "DK": "Danemark", "SE": "Suède", "NO": "Norvège", "FI": "Finlande",
        "PL": "Pologne", "CZ": "Tchéquie", "SK": "Slovaquie", "HU": "Hongrie",
        "RO": "Roumanie", "BG": "Bulgarie", "GR": "Grèce", "HR": "Croatie",
        "RS": "Serbie", "BA": "Bosnie-Herzégovine", "AL": "Albanie", "TR": "Turquie",
        "US": "États-Unis", "CA": "Canada", "MX": "Mexique", "BR": "Brésil",
        "AR": "Arabe", "ARG": "Argentine", "MA": "Maroc", "DZ": "Algérie", "TN": "Tunisie",
        "EG": "Égypte", "SA": "Arabie saoudite", "AE": "Émirats arabes unis",
        "IN": "Inde", "JP": "Japon", "KR": "Corée du Sud", "CN": "Chine",
        "OTHER": "Autres / non détecté",
    },
    "en": {
        "FR": "France", "BE": "Belgium", "CH": "Switzerland", "DE": "Germany",
        "IT": "Italy", "ES": "Spain", "PT": "Portugal", "GB": "United Kingdom",
        "IE": "Ireland", "NL": "Netherlands", "LU": "Luxembourg", "AT": "Austria",
        "DK": "Denmark", "SE": "Sweden", "NO": "Norway", "FI": "Finland",
        "PL": "Poland", "CZ": "Czechia", "SK": "Slovakia", "HU": "Hungary",
        "RO": "Romania", "BG": "Bulgaria", "GR": "Greece", "HR": "Croatia",
        "RS": "Serbia", "BA": "Bosnia and Herzegovina", "AL": "Albania", "TR": "Turkey",
        "US": "United States", "CA": "Canada", "MX": "Mexico", "BR": "Brazil",
        "AR": "Arabic", "ARG": "Argentina", "MA": "Morocco", "DZ": "Algeria", "TN": "Tunisia",
        "EG": "Egypt", "SA": "Saudi Arabia", "AE": "United Arab Emirates",
        "IN": "India", "JP": "Japan", "KR": "South Korea", "CN": "China",
        "OTHER": "Other / undetected",
    },
}


def normalize_ui_language(value):
    value = safe_text(value).strip().lower()
    return value if value in SUPPORTED_UI_LANGUAGES else "fr"


def ui_text(lang, fr, en):
    return en if normalize_ui_language(lang) == "en" else fr

COUNTRY_ALIASES = {
    "FRA": "FR", "FRANCE": "FR", "FRENCH": "FR",
    "BEL": "BE", "BELGIUM": "BE", "BELGIQUE": "BE",
    "DEU": "DE", "GER": "DE", "GERMANY": "DE", "ALLEMAGNE": "DE",
    "ITA": "IT", "ITALY": "IT", "ITALIE": "IT",
    "ESP": "ES", "SPAIN": "ES", "ESPAGNE": "ES",
    "PRT": "PT", "PORTUGAL": "PT",
    "UK": "GB", "GBR": "GB", "EN": "GB", "ENGLISH": "GB",
    "TUR": "TR", "TURKEY": "TR", "TURQUIE": "TR",
    "USA": "US", "UNITEDSTATES": "US",
    "CAN": "CA", "CANADA": "CA",
    "ARABIC": "AR", "ARABE": "AR", "ARAB": "AR",
    "ARG": "ARG", "ARGENTINA": "ARG", "ARGENTINE": "ARG",
    "MAR": "MA", "MOROCCO": "MA", "MAROC": "MA",
    "DZA": "DZ", "ALGERIA": "DZ", "ALGERIE": "DZ",
    "TUN": "TN", "TUNISIA": "TN", "TUNISIE": "TN",
}

FLAG_TO_COUNTRY = {
    "🇫🇷": "FR", "🇧🇪": "BE", "🇨🇭": "CH", "🇩🇪": "DE", "🇮🇹": "IT",
    "🇪🇸": "ES", "🇵🇹": "PT", "🇬🇧": "GB", "🇮🇪": "IE", "🇳🇱": "NL",
    "🇹🇷": "TR", "🇺🇸": "US", "🇨🇦": "CA", "🇲🇦": "MA", "🇩🇿": "DZ",
    "🇹🇳": "TN", "🇧🇷": "BR", "🇦🇷": "ARG", "🇮🇳": "IN", "🇯🇵": "JP",
}


def normalize_category_name(value):
    value = safe_text(value).strip().upper()
    value = " ".join(value.split())
    value = re.sub(r"^\[([A-Z]{2,3})\]", r"|\1|", value)
    value = re.sub(r"^\(([A-Z]{2,3})\)", r"|\1|", value)
    return value


def normalize_country_code(token):
    token = re.sub(r"[^A-Z]", "", safe_text(token).upper())
    if not token:
        return "OTHER"
    token = COUNTRY_ALIASES.get(token, token)
    if len(token) == 2:
        return token
    return COUNTRY_ALIASES.get(token, "OTHER")


def detect_country(name):
    text = safe_text(name).strip()
    upper = text.upper()
    for flag, code in FLAG_TO_COUNTRY.items():
        if text.startswith(flag):
            return code
    m = re.match(r"^[\s]*[|\[({<]\s*([A-Z]{2,3})\s*[|\])}>]", upper)
    if m:
        return normalize_country_code(m.group(1))
    m = re.match(r"^[\s]*([A-Z]{2,3})(?:\s*[-:|/•·]|\s+)", upper)
    if m:
        return normalize_country_code(m.group(1))
    words = re.sub(r"[^A-ZÀ-ÖØ-Þ]+", "", upper)
    for alias, code in COUNTRY_ALIASES.items():
        if len(alias) > 3 and words.startswith(alias):
            return code
    return "OTHER"


def country_label(code, lang="fr"):
    code = safe_text(code).upper() or "OTHER"
    labels = COUNTRY_LABELS.get(normalize_ui_language(lang), COUNTRY_LABELS["fr"])
    return labels.get(code, code)

def load_config():
    if not CONFIG_PATH.exists():
        raise SystemExit(f"Configuration absente: {CONFIG_PATH}")
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))

    # Les identifiants du fournisseur sont des secrets et proviennent
    # exclusivement du fichier .env injecté dans le conteneur.
    secret_env = {
        "provider_url": "XTREAM_PROVIDER_URL",
        "username": "XTREAM_USERNAME",
        "password": "XTREAM_PASSWORD",
    }
    missing = []
    for key, env_name in secret_env.items():
        env_value = env_text(env_name)
        if not env_value.strip():
            missing.append(env_name)
            continue
        cfg[key] = env_value.strip() if key != "password" else env_value

    if missing:
        raise SystemExit(
            "Variable(s) obligatoire(s) manquante(s) dans .env: " + ", ".join(missing)
        )

    cfg.setdefault("interval_minutes", 15)
    # La rétention de l'historique est fixée par HISTORY_RETENTION_DAYS.
    cfg.setdefault("deletion_confirmation_scans", 2)
    cfg.setdefault("max_series_detail_fetches_per_run", 25)
    cfg.setdefault("series_fetch_delay_seconds", 0.7)
    cfg.setdefault("request_timeout_seconds", 25)
    cfg.setdefault("port", 36401)
    cfg.setdefault("timezone", "Europe/Paris")
    cfg.setdefault("user_agent", APP_USER_AGENT)

    cfg["provider_url"] = cfg["provider_url"].rstrip("/")
    return cfg

CFG = load_config()
TZ = ZoneInfo(CFG["timezone"])
LOCK = threading.RLock()
BACKUP_LOCK = threading.Lock()
SCAN_RUN_LOCK = threading.Lock()
SCAN_WAKE = threading.Event()
EMAIL_WAKE = threading.Event()
EMAIL_SEND_LOCK = threading.Lock()
SCAN_STATE_LOCK = threading.RLock()
SCAN_STATE = {"running": False, "trigger": "", "started_at": ""}

# Erreurs du scan courant : mémoire uniquement, jamais enregistrées en base.
ERROR_LOCK = threading.RLock()
CURRENT_WATCHER_ERRORS = []
MAX_WATCHER_ERRORS = 10

def sanitize_watcher_error(message):
    """Retire les informations sensibles avant affichage."""
    msg = safe_text(message)
    sensitive_values = (
        safe_text(CFG.get("password")),
        safe_text(CFG.get("username")),
        safe_text(CFG.get("provider_url")),
    )
    for value in sensitive_values:
        if value:
            msg = msg.replace(value, "***")
    return msg

def add_scan_error(target, message):
    item = {
        "at": iso_now(),
        "message": sanitize_watcher_error(message),
    }
    target.append(item)
    if len(target) > MAX_WATCHER_ERRORS:
        del target[:-MAX_WATCHER_ERRORS]

def publish_watcher_errors(items):
    global CURRENT_WATCHER_ERRORS
    with ERROR_LOCK:
        CURRENT_WATCHER_ERRORS = [dict(x) for x in items[-MAX_WATCHER_ERRORS:]]

def get_watcher_errors():
    with ERROR_LOCK:
        return [dict(x) for x in CURRENT_WATCHER_ERRORS]

def db():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn

def ensure_column(conn, table, column, definition):
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


# Movie Identity V1
# -----------------
# Le stream_id Xtream reste l'identifiant fournisseur. Ces helpers ajoutent une
# identité secondaire, volontairement conservatrice, pour éviter qu'un simple
# changement de stream_id ne soit annoncé comme un nouveau film.
def _movie_dict_sources(item):
    sources = [item] if isinstance(item, dict) else []
    if isinstance(item, dict) and isinstance(item.get("info"), dict):
        sources.append(item["info"])
    return sources


def _first_movie_value(item, keys):
    for source in _movie_dict_sources(item):
        for key in keys:
            value = source.get(key)
            if value not in (None, ""):
                return value
    return None


def normalize_tmdb_id(value):
    text = safe_text(value).strip()
    if not text:
        return ""
    if re.fullmatch(r"\d+", text):
        # "0" est fréquemment utilisé comme valeur "inconnue" par les panels.
        value_int = int(text)
        return str(value_int) if value_int > 0 else ""
    m = re.search(r"(?:movie/|tv/|tmdb[:=/\s-]*)(\d{1,12})", text, re.IGNORECASE)
    return str(int(m.group(1))) if m else ""


def normalize_imdb_id(value):
    text = safe_text(value).strip()
    if not text:
        return ""
    m = re.search(r"\btt\d{5,12}\b", text, re.IGNORECASE)
    return m.group(0).lower() if m else ""


def movie_year_from_item(item, name=""):
    # On privilégie les champs structurés du fournisseur.
    raw = _first_movie_value(
        item,
        ("year", "release_year", "releaseDate", "release_date", "releasedate", "released"),
    )
    if raw not in (None, ""):
        m = re.search(r"\b(19\d{2}|20\d{2})\b", safe_text(raw))
        if m:
            return int(m.group(1))

    # Repli prudent : uniquement une année explicitement délimitée dans le nom.
    # Un film réellement intitulé "1917" n'est donc jamais interprété comme
    # "titre vide + année 1917".
    title = safe_text(name).strip()
    patterns = (
        r"[\(\[\{]\s*(19\d{2}|20\d{2})\s*[\)\]\}]\s*$",
        r"\s[-–—]\s*(19\d{2}|20\d{2})\s*$",
    )
    for pattern in patterns:
        m = re.search(pattern, title)
        if m:
            return int(m.group(1))
    return None


def normalize_movie_title(name, year=None):
    text = unicodedata.normalize("NFKC", safe_text(name)).casefold().strip()
    if year:
        y = re.escape(str(year))
        text = re.sub(rf"[\(\[\{{]\s*{y}\s*[\)\]\}}]", " ", text)
        text = re.sub(rf"\s[-–—]\s*{y}\s*$", " ", text)
    # Normalisation légère : ponctuation/espaces seulement. V1 ne fait pas de
    # fuzzy matching et ne supprime pas les tags 4K/FHD afin de rester prudente.
    text = re.sub(r"[^\w]+", " ", text, flags=re.UNICODE)
    return " ".join(text.split())


def movie_identity_from_item(item, name=""):
    year = movie_year_from_item(item, name)
    tmdb_id = normalize_tmdb_id(
        _first_movie_value(item, ("tmdb_id", "tmdb", "tmdbid"))
    )
    imdb_id = normalize_imdb_id(
        _first_movie_value(item, ("imdb_id", "imdb", "imdbid"))
    )
    return {
        "tmdb_id": tmdb_id or None,
        "imdb_id": imdb_id or None,
        "year": year,
        "normalized_name": normalize_movie_title(name, year),
    }



def _movie_category_compatible(old_category, new_category, monitored_category_norms):
    old_norm = normalize_category_name(old_category)
    new_norm = normalize_category_name(new_category)
    if old_norm == new_norm:
        return True

    # Si les deux catégories sont surveillées, un déplacement interne au
    # périmètre ne doit pas transformer le film en nouveauté. En revanche, un
    # passage depuis une ancienne catégorie non surveillée conserve la logique
    # existante "entre dans le périmètre = nouveauté".
    monitored = set(monitored_category_norms or ())
    return bool(old_norm and new_norm and old_norm in monitored and new_norm in monitored)


def find_movie_reassociation_candidate(
    conn,
    new_id,
    identity,
    new_category,
    provider_movie_ids,
    monitored_category_norms,
):
    """Retourne (ancienne_ligne, méthode) uniquement pour une correspondance unique."""
    provider_movie_ids = {safe_text(x) for x in provider_movie_ids}

    def eligible(rows, require_same_category=False):
        out = []
        new_category_norm = normalize_category_name(new_category)
        for row in rows:
            old_id = safe_text(row["id"])
            if old_id in provider_movie_ids:
                # Les deux IDs coexistent chez le fournisseur : surtout ne pas fusionner.
                continue
            if require_same_category:
                if normalize_category_name(row["category"]) != new_category_norm:
                    continue
            elif not _movie_category_compatible(
                row["category"], new_category, monitored_category_norms
            ):
                continue
            out.append(row)
        return out

    def unique(rows, matched_by, require_same_category=False):
        rows = eligible(rows, require_same_category=require_same_category)
        if len(rows) == 1:
            return rows[0], matched_by
        # Ambiguïté = aucune fusion automatique.
        return None, None

    tmdb = safe_text(identity.get("tmdb_id")).strip()
    if tmdb:
        rows = conn.execute("""
            SELECT * FROM movies
            WHERE active=1 AND id<>? AND tmdb_id=?
        """, (safe_text(new_id), tmdb)).fetchall()
        if rows:
            row, method = unique(rows, "tmdb")
            if row is not None or len(eligible(rows)) > 1:
                return row, method

    imdb = safe_text(identity.get("imdb_id")).strip()
    if imdb:
        rows = conn.execute("""
            SELECT * FROM movies
            WHERE active=1 AND id<>? AND imdb_id=?
        """, (safe_text(new_id), imdb)).fetchall()
        if rows:
            row, method = unique(rows, "imdb")
            if row is not None or len(eligible(rows)) > 1:
                return row, method

    normalized = safe_text(identity.get("normalized_name")).strip()
    year = identity.get("year")
    if normalized and year:
        rows = conn.execute("""
            SELECT * FROM movies
            WHERE active=1 AND id<>? AND normalized_name=? AND year=?
        """, (safe_text(new_id), normalized, int(year))).fetchall()
        # Le repli titre+année est volontairement plus strict qu'un identifiant
        # externe exact : même catégorie obligatoire en V1.
        return unique(rows, "title_year", require_same_category=True)

    return None, None


def reassociate_movie_id(
    conn,
    old_row,
    new_id,
    name,
    category,
    provider_added,
    identity,
    now,
    matched_by,
):
    """Transfère la ligne vers le nouvel ID sans créer d'événement utilisateur."""
    old_id = safe_text(old_row["id"])
    new_id = safe_text(new_id)
    conn.execute("""
        UPDATE movies SET
            id=?,
            name=?,
            category=?,
            provider_added=COALESCE(?,provider_added),
            normalized_name=?,
            year=COALESCE(?,year),
            tmdb_id=COALESCE(?,tmdb_id),
            imdb_id=COALESCE(?,imdb_id),
            last_seen=?,
            active=1,
            missing_count=0
        WHERE id=?
    """, (
        new_id,
        safe_text(name),
        safe_text(category),
        provider_added,
        safe_text(identity.get("normalized_name")) or None,
        identity.get("year"),
        safe_text(identity.get("tmdb_id")) or None,
        safe_text(identity.get("imdb_id")) or None,
        now,
        old_id,
    ))
    conn.execute("""
        INSERT INTO movie_id_changes(
            old_id,new_id,matched_by,detected_at,name,category
        ) VALUES(?,?,?,?,?,?)
    """, (
        old_id,
        new_id,
        safe_text(matched_by),
        now,
        safe_text(name),
        safe_text(category),
    ))
    print(
        f"[INFO] Movie Identity V1: film réassocié {old_id} -> {new_id} "
        f"({matched_by}, {safe_text(name)})",
        flush=True,
    )


# Series Identity V1
# ------------------
# Le series_id Xtream reste l'identifiant fournisseur. L'identité secondaire est
# volontairement très stricte car un même TMDB peut coexister en FR/VOST/UHD/etc.
def series_identity_from_item(item, name=""):
    year = movie_year_from_item(item, name)
    tmdb_id = normalize_tmdb_id(
        _first_movie_value(item, ("tmdb_id", "tmdb", "tmdbid"))
    )
    return {
        "tmdb_id": tmdb_id or None,
        "year": year,
        "normalized_name": normalize_movie_title(name, year),
    }


def find_series_reassociation_candidate(
    conn,
    new_id,
    identity,
    new_category,
    provider_series_ids,
):
    """Correspondance unique seulement; aucune fusion de variantes coexistantes."""
    provider_series_ids = {safe_text(x) for x in provider_series_ids}
    new_norm = safe_text(identity.get("normalized_name")).strip()
    new_category_norm = normalize_category_name(new_category)

    def eligible(rows):
        out = []
        for row in rows:
            old_id = safe_text(row["id"])
            if old_id in provider_series_ids:
                # Ancien et nouvel ID coexistent : ce sont deux entrées distinctes.
                continue
            if normalize_category_name(row["category"]) != new_category_norm:
                continue
            old_norm = safe_text(row["normalized_name"]).strip()
            if not old_norm:
                old_year = row["year"] if "year" in row.keys() else None
                old_norm = normalize_movie_title(row["name"], old_year)
            if not new_norm or old_norm != new_norm:
                continue
            out.append(row)
        return out

    tmdb = safe_text(identity.get("tmdb_id")).strip()
    if tmdb:
        rows = conn.execute("""
            SELECT * FROM series
            WHERE active=1 AND id<>? AND tmdb_id=?
        """, (safe_text(new_id), tmdb)).fetchall()
        candidates = eligible(rows)
        if len(candidates) == 1:
            return candidates[0], "tmdb_title"
        if len(candidates) > 1:
            return None, None

    year = identity.get("year")
    if new_norm and year:
        rows = conn.execute("""
            SELECT * FROM series
            WHERE active=1 AND id<>? AND normalized_name=? AND year=?
        """, (safe_text(new_id), new_norm, int(year))).fetchall()
        candidates = eligible(rows)
        if len(candidates) == 1:
            return candidates[0], "title_year"

    return None, None


def reassociate_series_id(
    conn,
    old_row,
    new_id,
    name,
    category,
    last_modified,
    identity,
    now,
    matched_by,
):
    """Transfère série + cache épisodes vers le nouvel ID sans événement utilisateur."""
    old_id = safe_text(old_row["id"])
    new_id = safe_text(new_id)

    # Garde supplémentaire contre un éventuel cache orphelin sous le nouvel ID.
    if conn.execute(
        "SELECT 1 FROM episodes WHERE series_id=? LIMIT 1", (new_id,)
    ).fetchone():
        return False

    conn.execute("UPDATE episodes SET series_id=? WHERE series_id=?", (new_id, old_id))
    conn.execute("""
        UPDATE series SET
            id=?,name=?,category=?,
            seen_last_modified=COALESCE(NULLIF(?,''),seen_last_modified),
            normalized_name=?,year=COALESCE(?,year),tmdb_id=COALESCE(?,tmdb_id),
            last_seen=?,active=1,missing_count=0
        WHERE id=?
    """, (
        new_id,
        safe_text(name),
        safe_text(category),
        safe_text(last_modified),
        safe_text(identity.get("normalized_name")) or None,
        identity.get("year"),
        safe_text(identity.get("tmdb_id")) or None,
        now,
        old_id,
    ))
    conn.execute("""
        INSERT INTO series_id_changes(
            old_id,new_id,matched_by,detected_at,name,category
        ) VALUES(?,?,?,?,?,?)
    """, (
        old_id,new_id,safe_text(matched_by),now,safe_text(name),safe_text(category)
    ))
    print(
        f"[INFO] Series Identity V1: série réassociée {old_id} -> {new_id} "
        f"({matched_by}, {safe_text(name)})",
        flush=True,
    )
    return True


def episode_identity_key(row):
    """Identité fonctionnelle V1 : saison + numéro, si le numéro est exploitable."""
    try:
        season = int(row["season"] if isinstance(row, sqlite3.Row) else row.get("season"))
        epnum = int(row["episode_num"] if isinstance(row, sqlite3.Row) else row.get("episode_num"))
    except Exception:
        return None
    if season < 0 or epnum <= 0:
        return None
    return season, epnum


def reassociate_episode_ids(conn, series_id, current_eps, now):
    """Réassocie les episode_id changés quand SxxExx reste unique des deux côtés."""
    old_rows = conn.execute(
        "SELECT * FROM episodes WHERE series_id=?", (safe_text(series_id),)
    ).fetchall()
    if not old_rows:
        return 0

    old_ids = {safe_text(r["episode_id"]) for r in old_rows}
    current_ids = {safe_text(e.get("episode_id")) for e in current_eps}

    old_by_key = {}
    old_dupes = set()
    for row in old_rows:
        key = episode_identity_key(row)
        if key is None:
            continue
        if key in old_by_key:
            old_dupes.add(key)
        else:
            old_by_key[key] = row

    current_by_key = {}
    current_dupes = set()
    for e in current_eps:
        key = episode_identity_key(e)
        if key is None:
            continue
        if key in current_by_key:
            current_dupes.add(key)
        else:
            current_by_key[key] = e

    changed = 0
    for key, e in current_by_key.items():
        if key in current_dupes or key in old_dupes:
            continue
        new_eid = safe_text(e.get("episode_id"))
        if not new_eid or new_eid in old_ids:
            continue
        old = old_by_key.get(key)
        if old is None:
            continue
        old_eid = safe_text(old["episode_id"])
        if old_eid in current_ids:
            # Les deux IDs coexistent : surtout ne pas fusionner.
            continue

        conn.execute("""
            UPDATE episodes SET
                episode_id=?,title=?,provider_added=COALESCE(?,provider_added)
            WHERE series_id=? AND episode_id=?
        """, (
            new_eid,
            safe_text(e.get("title")),
            e.get("provider_added"),
            safe_text(series_id),
            old_eid,
        ))
        conn.execute("""
            INSERT INTO episode_id_changes(
                series_id,old_id,new_id,season,episode_num,detected_at,title
            ) VALUES(?,?,?,?,?,?,?)
        """, (
            safe_text(series_id),old_eid,new_eid,key[0],key[1],now,safe_text(e.get("title"))
        ))
        print(
            f"[INFO] Episode Identity V1: {series_id} S{key[0]:02d}E{key[1]:02d} "
            f"réassocié {old_eid} -> {new_eid}",
            flush=True,
        )
        changed += 1

    return changed


def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT
        );

        CREATE TABLE IF NOT EXISTS movies (
            id TEXT PRIMARY KEY,
            name TEXT,
            category TEXT,
            provider_added TEXT,
            first_seen TEXT,
            last_seen TEXT
        );

        CREATE TABLE IF NOT EXISTS series (
            id TEXT PRIMARY KEY,
            name TEXT,
            category TEXT,
            seen_last_modified TEXT,
            fetched_last_modified TEXT,
            first_seen TEXT,
            last_seen TEXT,
            pending INTEGER NOT NULL DEFAULT 0,
            pending_since TEXT,
            is_new INTEGER NOT NULL DEFAULT 0,
            retry_count INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS episodes (
            series_id TEXT NOT NULL,
            episode_id TEXT NOT NULL,
            season INTEGER,
            episode_num INTEGER,
            title TEXT,
            provider_added TEXT,
            PRIMARY KEY(series_id, episode_id)
        );

        CREATE TABLE IF NOT EXISTS categories (
            kind TEXT NOT NULL,
            category_id TEXT NOT NULL,
            name TEXT NOT NULL,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            PRIMARY KEY(kind, category_id)
        );

        CREATE TABLE IF NOT EXISTS available_categories (
            kind TEXT NOT NULL,
            category_id TEXT NOT NULL,
            name TEXT NOT NULL,
            country_code TEXT NOT NULL DEFAULT 'OTHER',
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY(kind, category_id)
        );

        CREATE TABLE IF NOT EXISTS country_preferences (
            country_code TEXT PRIMARY KEY,
            enabled INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS category_preferences (
            kind TEXT NOT NULL,
            category_id TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(kind, category_id)
        );

        CREATE TABLE IF NOT EXISTS events (
            event_key TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            item_id TEXT,
            title TEXT NOT NULL,
            subtitle TEXT,
            category TEXT,
            detected_at TEXT NOT NULL,
            provider_added TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_events_detected ON events(detected_at DESC);

        -- G2.5 : synopsis TMDb chargés à la demande (sans changer les événements).
        CREATE TABLE IF NOT EXISTS tmdb_synopsis_cache (
            content_kind TEXT NOT NULL,
            item_id TEXT NOT NULL,
            language TEXT NOT NULL,
            tmdb_id INTEGER,
            synopsis TEXT NOT NULL DEFAULT '',
            synopsis_language TEXT NOT NULL DEFAULT '',
            poster_path TEXT NOT NULL DEFAULT '',
            poster_checked INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'missing',
            fetched_at TEXT NOT NULL,
            PRIMARY KEY(content_kind, item_id, language)
        );

        CREATE TABLE IF NOT EXISTS movie_id_changes (
            change_id INTEGER PRIMARY KEY AUTOINCREMENT,
            old_id TEXT NOT NULL,
            new_id TEXT NOT NULL,
            matched_by TEXT NOT NULL,
            detected_at TEXT NOT NULL,
            name TEXT,
            category TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_movie_id_changes_time
            ON movie_id_changes(detected_at DESC);

        CREATE TABLE IF NOT EXISTS series_id_changes (
            change_id INTEGER PRIMARY KEY AUTOINCREMENT,
            old_id TEXT NOT NULL,
            new_id TEXT NOT NULL,
            matched_by TEXT NOT NULL,
            detected_at TEXT NOT NULL,
            name TEXT,
            category TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_series_id_changes_time
            ON series_id_changes(detected_at DESC);

        CREATE TABLE IF NOT EXISTS episode_id_changes (
            change_id INTEGER PRIMARY KEY AUTOINCREMENT,
            series_id TEXT NOT NULL,
            old_id TEXT NOT NULL,
            new_id TEXT NOT NULL,
            season INTEGER,
            episode_num INTEGER,
            detected_at TEXT NOT NULL,
            title TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_episode_id_changes_time
            ON episode_id_changes(detected_at DESC);

        CREATE TABLE IF NOT EXISTS email_digest_queue (
            event_key TEXT PRIMARY KEY,
            queued_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_email_digest_queue_time ON email_digest_queue(queued_at ASC);

        CREATE INDEX IF NOT EXISTS idx_series_pending ON series(pending, pending_since);
        CREATE INDEX IF NOT EXISTS idx_categories_kind ON categories(kind);
        """)

        # colonnes additives dans le cache TMDb existant.
        ensure_column(c, "tmdb_synopsis_cache", "poster_path", "TEXT NOT NULL DEFAULT ''")
        ensure_column(c, "tmdb_synopsis_cache", "poster_checked", "INTEGER NOT NULL DEFAULT 0")

        # Migrations non destructives pour une base v2/v3 existante.
        ensure_column(c, "movies", "active", "INTEGER NOT NULL DEFAULT 1")
        ensure_column(c, "movies", "missing_count", "INTEGER NOT NULL DEFAULT 0")
        # Movie Identity V1 : identité secondaire, additive et non destructive.
        ensure_column(c, "movies", "normalized_name", "TEXT")
        ensure_column(c, "movies", "year", "INTEGER")
        ensure_column(c, "movies", "tmdb_id", "TEXT")
        ensure_column(c, "movies", "imdb_id", "TEXT")
        ensure_column(c, "movies", "poster_url", "TEXT")
        c.execute("CREATE INDEX IF NOT EXISTS idx_movies_tmdb_id ON movies(tmdb_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_movies_imdb_id ON movies(imdb_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_movies_title_year ON movies(normalized_name,year)")

        # Backfill léger des anciennes lignes : aucune requête réseau. Il permet
        # au premier scan après mise à niveau de reconnaître déjà un changement
        # d'ID via "titre normalisé + année" lorsque l'année est dans le nom.
        movie_rows_to_backfill = c.execute("""
            SELECT id,name,normalized_name,year
            FROM movies
            WHERE normalized_name IS NULL OR normalized_name=''
        """).fetchall()
        for movie_row in movie_rows_to_backfill:
            inferred_year = movie_year_from_item({}, movie_row["name"])
            c.execute("""
                UPDATE movies SET normalized_name=?, year=COALESCE(year,?)
                WHERE id=?
            """, (
                normalize_movie_title(movie_row["name"], inferred_year),
                inferred_year,
                movie_row["id"],
            ))

        ensure_column(c, "series", "active", "INTEGER NOT NULL DEFAULT 1")
        ensure_column(c, "series", "missing_count", "INTEGER NOT NULL DEFAULT 0")
        # Series Identity V1 : TMDB + titre normalisé + année, sans appel réseau.
        ensure_column(c, "series", "normalized_name", "TEXT")
        ensure_column(c, "series", "year", "INTEGER")
        ensure_column(c, "series", "tmdb_id", "TEXT")
        ensure_column(c, "series", "poster_url", "TEXT")
        c.execute("CREATE INDEX IF NOT EXISTS idx_series_tmdb_id ON series(tmdb_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_series_title_year ON series(normalized_name,year)")

        series_rows_to_backfill = c.execute("""
            SELECT id,name,normalized_name,year
            FROM series
            WHERE normalized_name IS NULL OR normalized_name=''
        """).fetchall()
        for series_row in series_rows_to_backfill:
            inferred_year = movie_year_from_item({}, series_row["name"])
            c.execute("""
                UPDATE series SET normalized_name=?, year=COALESCE(year,?)
                WHERE id=?
            """, (
                normalize_movie_title(series_row["name"], inferred_year),
                inferred_year,
                series_row["id"],
            ))

        ensure_column(c, "categories", "active", "INTEGER NOT NULL DEFAULT 1")
        ensure_column(c, "categories", "missing_count", "INTEGER NOT NULL DEFAULT 0")
        # Une catégorie nouvellement activée doit d'abord être absorbée comme
        # état de référence, sans transformer tout son catalogue en nouveautés.
        ensure_column(c, "category_preferences", "baseline_pending", "INTEGER NOT NULL DEFAULT 0")

        # Réglages de sauvegarde intégrés à l'application. Désactivés par
        # défaut afin de ne pas doubler un éventuel cron déjà présent sur la VM.
        # Langue de l'interface et des emails. Le français reste la valeur par
        # défaut pour préserver le comportement des installations existantes.
        c.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('ui_language','fr')")

        backup_defaults = {
            "backup_enabled": "0",
            "backup_frequency": "daily",
            "backup_time": "03:15",
            "backup_keep": "14",
            # Date de la dernière modification du planning. Elle permet de
            # reprogrammer une sauvegarde le jour même après un changement
            # d'heure/fréquence, même si une auto a déjà eu lieu plus tôt.
            "backup_schedule_changed_at": "",
        }
        for key, value in backup_defaults.items():
            c.execute("INSERT OR IGNORE INTO meta(key,value) VALUES(?,?)", (key, value))

        # Périodicité de scan gérée dans l'application. La valeur du
        # config.json sert uniquement de valeur initiale lors de la migration.
        try:
            initial_scan_interval = int(round(float(CFG.get("interval_minutes", 15))))
        except Exception:
            initial_scan_interval = 15
        initial_scan_interval = max(5, min(1440, initial_scan_interval))
        scan_defaults = {
            "scan_interval_minutes": str(initial_scan_interval),
            "scan_schedule_changed_at": "",
            "scan_last_attempt": "",
            "scan_last_trigger": "",
        }
        for key, value in scan_defaults.items():
            c.execute("INSERT OR IGNORE INTO meta(key,value) VALUES(?,?)", (key, value))

        # Réglages email fonctionnels dans SQLite. Les identifiants SMTP
        # restent exclusivement dans .env et ne sont jamais stockés en base.
        email_defaults = {
            "email_enabled": "0",
            "email_smtp_host": "",
            "email_smtp_port": "587",
            "email_security": "starttls",
            "email_from": "",
            "email_to": "",
            "email_notify_movies": "1",
            "email_notify_series": "1",
            "email_notify_episodes": "1",
            "email_notify_categories": "0",
            "email_notify_removals": "1",
            "email_notify_scan_errors": "1",
            "email_notify_backup_errors": "1",
            "email_max_items": "25",
            # 0 = immédiat ; sinon récapitulatif toutes les N heures.
            # Pour une installation existante, 2 h devient le choix par défaut.
            "email_digest_hours": "2",
            "email_digest_last_sent": "",
            "email_digest_last_attempt": "",
            "scan_consecutive_failures": "0",
            "email_last_scan_error_alert": "",
            "email_last_success": "",
            "email_last_error": "",
        }
        for key, value in email_defaults.items():
            c.execute("INSERT OR IGNORE INTO meta(key,value) VALUES(?,?)", (key, value))

        # Nettoyage définitif des anciennes clés de migration SMTP. Une base
        # existante peut encore les contenir ; elles sont supprimées au démarrage.
        c.execute("DELETE FROM meta WHERE key IN ('email_username','email_password')")

        c.commit()

def get_meta(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default

def set_meta(conn, key, value):
    conn.execute("""
        INSERT INTO meta(key,value) VALUES(?,?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value
    """, (key, safe_text(value)))


def get_ui_language(conn=None):
    if conn is not None:
        return normalize_ui_language(get_meta(conn, "ui_language", "fr"))
    try:
        with db() as c:
            return normalize_ui_language(get_meta(c, "ui_language", "fr"))
    except Exception:
        return "fr"


def save_ui_language(conn, form):
    current = get_ui_language(conn)
    requested = normalize_ui_language(form.get("ui_language", [current])[0])
    set_meta(conn, "ui_language", requested)
    return requested, requested != current


def get_backup_settings(conn):
    def meta_value(key, default):
        value = get_meta(conn, key, default)
        return safe_text(value).strip() or default

    enabled = meta_value("backup_enabled", "0") == "1"
    frequency = meta_value("backup_frequency", "daily")
    if frequency not in ("daily", "2days", "weekly"):
        frequency = "daily"

    backup_time = meta_value("backup_time", "03:15")
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", backup_time):
        backup_time = "03:15"

    try:
        keep = int(meta_value("backup_keep", "14"))
    except Exception:
        keep = 14
    keep = max(1, min(365, keep))

    return {
        "enabled": enabled,
        "frequency": frequency,
        "time": backup_time,
        "keep": keep,
        "last_auto": get_meta(conn, "backup_last_auto", ""),
        "schedule_changed_at": get_meta(conn, "backup_schedule_changed_at", ""),
        "last_success": get_meta(conn, "backup_last_success", ""),
        "last_error": get_meta(conn, "backup_last_error", ""),
    }


def save_backup_settings(conn, form):
    # Lire l'ancien planning avant de l'écraser permet de savoir si
    # l'utilisateur vient réellement de le modifier.
    old_settings = get_backup_settings(conn)

    enabled = "1" if "backup_enabled" in form else "0"
    frequency = safe_text(form.get("backup_frequency", ["daily"])[0]).strip()
    if frequency not in ("daily", "2days", "weekly"):
        frequency = "daily"

    backup_time = safe_text(form.get("backup_time", ["03:15"])[0]).strip()
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", backup_time):
        backup_time = "03:15"

    try:
        keep = int(form.get("backup_keep", ["14"])[0])
    except Exception:
        keep = 14
    keep = max(1, min(365, keep))

    schedule_changed = (
        old_settings.get("enabled") != (enabled == "1")
        or old_settings.get("frequency") != frequency
        or old_settings.get("time") != backup_time
    )

    set_meta(conn, "backup_enabled", enabled)
    set_meta(conn, "backup_frequency", frequency)
    set_meta(conn, "backup_time", backup_time)
    set_meta(conn, "backup_keep", str(keep))
    if schedule_changed:
        set_meta(conn, "backup_schedule_changed_at", iso_now())


def _email_bool(value):
    return safe_text(value).strip() == "1"


def get_email_settings(conn, include_password=False):
    def value(key, default=""):
        return safe_text(get_meta(conn, key, default))

    try:
        port = int(value("email_smtp_port", "587") or "587")
    except Exception:
        port = 587
    port = max(1, min(65535, port))

    security = value("email_security", "starttls").lower().strip()
    if security not in ("starttls", "ssl", "none"):
        security = "starttls"

    try:
        max_items = int(value("email_max_items", "25") or "25")
    except Exception:
        max_items = 25
    max_items = max(5, min(100, max_items))

    try:
        digest_hours = int(value("email_digest_hours", "2") or "2")
    except Exception:
        digest_hours = 2
    if digest_hours not in (0, 1, 2, 3, 6):
        digest_hours = 2

    username = env_text("SMTP_USERNAME").strip()
    password = env_text("SMTP_PASSWORD")

    out = {
        "enabled": _email_bool(value("email_enabled", "0")),
        "smtp_host": value("email_smtp_host", "").strip(),
        "smtp_port": port,
        "security": security,
        "username": username,
        "from_addr": value("email_from", "").strip(),
        "to_addr": value("email_to", "").strip(),
        "notify_movies": _email_bool(value("email_notify_movies", "1")),
        "notify_series": _email_bool(value("email_notify_series", "1")),
        "notify_episodes": _email_bool(value("email_notify_episodes", "1")),
        "notify_categories": _email_bool(value("email_notify_categories", "0")),
        "notify_removals": _email_bool(value("email_notify_removals", "1")),
        "notify_scan_errors": _email_bool(value("email_notify_scan_errors", "1")),
        "notify_backup_errors": _email_bool(value("email_notify_backup_errors", "1")),
        "digest_hours": digest_hours,
        "max_items": max_items,
        "smtp_username_configured": bool(username),
        "smtp_password_configured": bool(password.strip()),
        "language": get_ui_language(conn),
        "last_success": value("email_last_success", ""),
        "last_error": value("email_last_error", ""),
    }
    if include_password:
        out["password"] = password
    return out


def email_settings_from_form(conn, form):
    current = get_email_settings(conn, include_password=True)

    try:
        port = int(safe_text(form.get("email_smtp_port", [current["smtp_port"]])[0]))
    except Exception:
        port = current["smtp_port"]
    port = max(1, min(65535, port))

    security = safe_text(form.get("email_security", [current["security"]])[0]).lower().strip()
    if security not in ("starttls", "ssl", "none"):
        security = "starttls"

    try:
        digest_hours = int(safe_text(form.get("email_digest_hours", [current.get("digest_hours", 2)])[0]))
    except Exception:
        digest_hours = current.get("digest_hours", 2)
    if digest_hours not in (0, 1, 2, 3, 6):
        digest_hours = 2

    return {
        "enabled": "email_enabled" in form,
        "smtp_host": safe_text(form.get("email_smtp_host", [current["smtp_host"]])[0]).strip(),
        "smtp_port": port,
        "security": security,
        "username": env_text("SMTP_USERNAME").strip(),
        "password": env_text("SMTP_PASSWORD"),
        "from_addr": safe_text(form.get("email_from", [current["from_addr"]])[0]).strip(),
        "to_addr": safe_text(form.get("email_to", [current["to_addr"]])[0]).strip(),
        "notify_movies": "email_notify_movies" in form,
        "notify_series": "email_notify_series" in form,
        "notify_episodes": "email_notify_episodes" in form,
        "notify_categories": "email_notify_categories" in form,
        "notify_removals": "email_notify_removals" in form,
        "notify_scan_errors": "email_notify_scan_errors" in form,
        "notify_backup_errors": "email_notify_backup_errors" in form,
        "digest_hours": digest_hours,
        "max_items": current.get("max_items", 25),
        "language": normalize_ui_language(form.get("ui_language", [current.get("language", get_ui_language(conn))])[0]),
    }


def save_email_settings(conn, form):
    old = get_email_settings(conn, include_password=False)
    settings = email_settings_from_form(conn, form)
    values = {
        "email_enabled": "1" if settings["enabled"] else "0",
        "email_smtp_host": settings["smtp_host"],
        "email_smtp_port": str(settings["smtp_port"]),
        "email_security": settings["security"],
        "email_from": settings["from_addr"],
        "email_to": settings["to_addr"],
        "email_notify_movies": "1" if settings["notify_movies"] else "0",
        "email_notify_series": "1" if settings["notify_series"] else "0",
        "email_notify_episodes": "1" if settings["notify_episodes"] else "0",
        "email_notify_categories": "1" if settings["notify_categories"] else "0",
        "email_notify_removals": "1" if settings["notify_removals"] else "0",
        "email_notify_scan_errors": "1" if settings["notify_scan_errors"] else "0",
        "email_notify_backup_errors": "1" if settings["notify_backup_errors"] else "0",
        "email_digest_hours": str(settings["digest_hours"]),
    }
    for key, value in values.items():
        set_meta(conn, key, value)

    # Ces clés n'ont plus aucune utilité et ne doivent jamais réapparaître.
    conn.execute("DELETE FROM meta WHERE key IN ('email_username','email_password')")

    digest_schedule_changed = (
        old.get("enabled") != settings.get("enabled")
        or old.get("digest_hours") != settings.get("digest_hours")
    )

    # Si les notifications sont coupées, les changements en attente ne doivent
    # pas ressortir plusieurs heures/jours plus tard lors d'une réactivation.
    if not settings.get("enabled"):
        conn.execute("DELETE FROM email_digest_queue")

    return settings, digest_schedule_changed

def parse_email_recipients(value):
    parts = re.split(r"[;,]", safe_text(value))
    return [x.strip() for x in parts if x.strip()]


def validate_email_settings(settings):
    lang = normalize_ui_language(settings.get("language", "fr"))
    if not safe_text(settings.get("smtp_host")).strip():
        raise ValueError(ui_text(lang, "Serveur SMTP manquant", "SMTP server is missing"))
    recipients = parse_email_recipients(settings.get("to_addr"))
    if not recipients:
        raise ValueError(ui_text(lang, "Destinataire manquant", "Recipient is missing"))
    sender = safe_text(settings.get("from_addr")).strip() or safe_text(settings.get("username")).strip()
    if not sender:
        raise ValueError(ui_text(lang, "Adresse expéditeur manquante", "Sender address is missing"))
    return sender, recipients


def _email_html_from_text(subject, body, lang="fr"):
    """Construit le rendu HTML d'un email à partir de son contenu texte."""
    lang = normalize_ui_language(lang)
    raw_body = safe_text(body)
    automatic_label = ui_text(lang, "Notification automatique", "Automated notification")
    country_heading = ui_text(lang, "Par pays / zone", "By country / zone")
    lines = raw_body.splitlines()
    digest_headers = {
        f"{APP_NAME} — Récapitulatif".lower(),
        f"{APP_NAME} — Digest".lower(),
    }
    digest_mode = any(
        safe_text(line).strip().lower() in digest_headers
        for line in lines[:6]
    )

    safe_subject = html.escape(safe_text(subject))
    safe_app = html.escape(APP_NAME)
    safe_version = html.escape(APP_VERSION)

    if not digest_mode:
        safe_body = html.escape(raw_body)
        return f"""<!doctype html>
<html>
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#0b1220;">
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background:#0b1220;padding:24px 10px;">
<tr><td align="center">
<table role="presentation" width="640" cellspacing="0" cellpadding="0" border="0" style="width:100%;max-width:640px;background:#ffffff;border-radius:16px;overflow:hidden;">
<tr><td style="background:#111827;padding:26px 28px;font-family:Arial,sans-serif;">
<div style="font-size:22px;font-weight:800;color:#ffffff;">📡 {safe_app}</div>
<div style="font-size:13px;color:#cbd5e1;margin-top:7px;">{safe_subject}</div>
</td></tr>
<tr><td style="padding:26px 28px;font-family:Arial,sans-serif;font-size:14px;line-height:1.65;color:#1f2937;white-space:pre-wrap;">{safe_body}</td></tr>
<tr><td style="background:#f8fafc;border-top:1px solid #e5e7eb;padding:14px 28px;font-family:Arial,sans-serif;font-size:11px;color:#64748b;">
{safe_app} · v{safe_version} · {html.escape(automatic_label)}
</td></tr>
</table>
</td></tr></table>
</body></html>"""

    labels = {
        "films": ("🎬", "Films"),
        "movies": ("🎬", "Movies"),
        "séries": ("📺", "Séries"),
        "series": ("📺", "Series"),
        "épisodes": ("▶️", "Épisodes"),
        "episodes": ("▶️", "Episodes"),
        "catégories": ("📂", "Catégories"),
        "categories": ("📂", "Categories"),
        "suppressions": ("❌", "Suppressions"),
        "removals": ("❌", "Removals"),
    }

    section_icons = {
        "FILMS": "🎬",
        "MOVIES": "🎬",
        "SÉRIES": "📺",
        "SERIES": "📺",
        "ÉPISODES": "▶️",
        "EPISODES": "▶️",
        "CATÉGORIES": "📂",
        "CATEGORIES": "📂",
        "SUPPRESSIONS": "❌",
        "REMOVALS": "❌",
    }

    stats = []
    period = ""
    countries = []
    sections = []
    current_section = None
    latest_scan = ""
    notes = []

    for raw in lines:
        line = safe_text(raw).strip()
        if not line:
            continue

        lower = line.lower()
        upper = line.upper()

        if lower in digest_headers:
            continue

        if lower.startswith("période") or lower.startswith("period"):
            period = line
            continue

        stat_match = re.match(
            r"^(films|movies|séries|series|épisodes|episodes|catégories|categories|suppressions|removals)\s*:\s*(\d+)\s*$",
            line,
            re.IGNORECASE,
        )
        if stat_match:
            key = stat_match.group(1).lower()
            icon, label = labels[key]
            stats.append((icon, label, stat_match.group(2)))
            continue

        if lower.startswith("par pays") or lower.startswith("by country"):
            current_section = "__countries__"
            continue

        if upper in section_icons:
            current_section = upper
            sections.append([upper, []])
            continue

        if lower.startswith("dernier scan") or lower.startswith("latest scan"):
            latest_scan = line
            continue

        if line.startswith("• "):
            item = line[2:].strip()
            if current_section == "__countries__":
                countries.append(item)
            elif current_section and sections:
                sections[-1][1].append(item)
            continue

        if line.startswith("…") or line.startswith("..."):
            notes.append(line)

    stat_bg = ("#eff6ff", "#f5f3ff", "#ecfdf5", "#fff7ed", "#fff1f2")
    stat_fg = ("#1d4ed8", "#6d28d9", "#047857", "#c2410c", "#be123c")

    stat_cells = []
    for idx, (icon, label, value) in enumerate(stats[:5]):
        stat_cells.append(
            f'<td width="20%" valign="top" style="padding:4px;">'
            f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0">'
            f'<tr><td align="center" style="background:{stat_bg[idx]};border-radius:12px;padding:14px 6px;">'
            f'<div style="font-size:25px;font-weight:800;color:{stat_fg[idx]};line-height:1;">{html.escape(value)}</div>'
            f'<div style="font-size:11px;color:#475569;margin-top:7px;">{icon} {html.escape(label)}</div>'
            f'</td></tr></table></td>'
        )

    stats_html = ""
    if stat_cells:
        stats_html = (
            '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="margin:14px 0 20px;">'
            '<tr>' + "".join(stat_cells) + '</tr></table>'
        )

    period_html = ""
    if period:
        period_html = (
            '<div style="font-size:13px;color:#64748b;margin-bottom:4px;">'
            + html.escape(period) + '</div>'
        )

    countries_html = ""
    if countries:
        chips = "".join(
            '<span style="display:inline-block;background:#eef2ff;color:#374151;'
            'border-radius:999px;padding:7px 10px;margin:0 6px 7px 0;font-size:12px;">'
            + html.escape(item) + '</span>'
            for item in countries
        )
        countries_html = (
            '<div style="margin-top:22px;">'
            f'<div style="font-size:16px;font-weight:800;color:#111827;margin-bottom:10px;">🌍 {html.escape(country_heading)}</div>'
            + chips + '</div>'
        )

    sections_html_parts = []

    for name, items in sections:
        if not items:
            continue

        icon = section_icons.get(name, "•")
        title = name.title()

        rows = "".join(
            '<tr><td style="padding:10px 0;border-bottom:1px solid #e5e7eb;'
            'font-size:14px;line-height:1.45;color:#1f2937;">'
            + html.escape(item) + '</td></tr>'
            for item in items
        )

        sections_html_parts.append(
            '<div style="margin-top:24px;">'
            f'<div style="font-size:17px;font-weight:800;color:#111827;margin-bottom:6px;">{icon} {html.escape(title)}</div>'
            '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0">'
            + rows + '</table></div>'
        )

    sections_html = "".join(sections_html_parts)

    notes_html = "".join(
        '<div style="margin-top:14px;padding:10px 12px;background:#f8fafc;border-radius:10px;'
        'font-size:12px;color:#64748b;">' + html.escape(note) + '</div>'
        for note in notes
    )

    latest_html = (
        html.escape(latest_scan)
        if latest_scan
        else datetime.now(TZ).strftime("%d/%m/%Y %H:%M")
    )

    return f"""<!doctype html>
<html>
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#0b1220;">
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background:#0b1220;padding:24px 10px;">
<tr><td align="center">

<table role="presentation" width="640" cellspacing="0" cellpadding="0" border="0"
style="width:100%;max-width:640px;background:#ffffff;border-radius:16px;overflow:hidden;">

<tr>
<td style="background:#111827;padding:26px 28px;font-family:Arial,sans-serif;">
<div style="font-size:22px;font-weight:800;color:#ffffff;">📡 {safe_app}</div>
<div style="font-size:13px;color:#cbd5e1;margin-top:7px;">{safe_subject}</div>
</td>
</tr>

<tr>
<td style="padding:24px 28px 30px;font-family:Arial,sans-serif;">
{period_html}
{stats_html}
{countries_html}
{sections_html}
{notes_html}
</td>
</tr>

<tr>
<td style="background:#f8fafc;border-top:1px solid #e5e7eb;padding:14px 28px;
font-family:Arial,sans-serif;font-size:11px;line-height:1.5;color:#64748b;">
{latest_html}<br>
{safe_app} · v{safe_version} · {html.escape(automatic_label)}
</td>
</tr>

</table>
</td></tr></table>
</body>
</html>"""


def smtp_send(settings, subject, body):
    sender, recipients = validate_email_settings(settings)
    host = safe_text(settings.get("smtp_host")).strip()
    port = int(settings.get("smtp_port", 587))
    security = safe_text(settings.get("security", "starttls")).lower()
    username = safe_text(settings.get("username")).strip()
    password = safe_text(settings.get("password"))

    msg = EmailMessage()
    msg["Subject"] = safe_text(subject)
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)

    # Toujours conserver une version texte.
    plain_body = safe_text(body).rstrip()
    plain_body += f"\n\n{APP_NAME} · v{APP_VERSION}"
    msg.set_content(plain_body)

    # Version HTML pour les clients compatibles.
    msg.add_alternative(
        _email_html_from_text(subject, body, settings.get("language", "fr")),
        subtype="html",
    )

    context = ssl.create_default_context()

    if security == "ssl":
        client = smtplib.SMTP_SSL(host, port, timeout=20, context=context)
    else:
        client = smtplib.SMTP(host, port, timeout=20)

    with client:
        client.ehlo()

        if security == "starttls":
            client.starttls(context=context)
            client.ehlo()

        if username:
            client.login(username, password)

        client.send_message(msg)


def record_email_result(ok, error=""):
    try:
        with db() as conn:
            if ok:
                set_meta(conn, "email_last_success", iso_now())
                set_meta(conn, "email_last_error", "")
            else:
                set_meta(conn, "email_last_error", sanitize_watcher_error(error)[:500])
            conn.commit()
    except Exception:
        pass


def email_event_kind_enabled(kind, settings):
    return (
        (kind == "movie" and settings.get("notify_movies"))
        or (kind == "series" and settings.get("notify_series"))
        or (kind == "episode" and settings.get("notify_episodes"))
        or (kind in ("vod_category", "series_category") and settings.get("notify_categories"))
        or (
            kind in (
                "movie_removed",
                "series_removed",
                "episode_removed",
                "vod_category_removed",
                "series_category_removed",
            )
            and settings.get("notify_removals")
        )
    )


def _format_email_dt(value):
    if not value:
        return "—"
    try:
        dt = datetime.fromisoformat(safe_text(value))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(TZ).strftime("%d/%m/%Y %H:%M")
    except Exception:
        return safe_text(value)


def _episode_code(event):
    text = f"{safe_text(event['subtitle'])} {safe_text(event['title'])}"
    m = re.search(r"\bS(\d{1,2})E(\d{1,3})\b", text, re.IGNORECASE)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def _episode_summary(title, items, lang="fr"):
    codes = [c for c in (_episode_code(e) for e in items) if c]
    if len(items) == 1:
        if codes:
            season, ep = codes[0]
            return f"• {title} — S{season:02d}E{ep:02d}"
        subtitle = safe_text(items[0]["subtitle"]).strip()
        return f"• {title}" + (f" — {subtitle}" if subtitle else "")

    suffix = f"{len(items)} {ui_text(lang, 'épisodes', 'episodes')}"
    if len(codes) == len(items):
        ordered = sorted(set(codes))
        seasons = {season for season, _ in ordered}
        if len(seasons) == 1:
            season = ordered[0][0]
            eps = [ep for _, ep in ordered]
            if len(eps) == 1:
                suffix += f" · S{season:02d}E{eps[0]:02d}"
            elif eps == list(range(min(eps), max(eps) + 1)):
                connector = ui_text(lang, "à", "to")
                suffix += f" · S{season:02d}E{min(eps):02d} {connector} S{season:02d}E{max(eps):02d}"
            else:
                suffix += " · " + ", ".join(f"S{season:02d}E{ep:02d}" for ep in eps[:8])
                if len(eps) > 8:
                    suffix += f"… (+{len(eps)-8})"
        else:
            code_text = ", ".join(f"S{s:02d}E{e:02d}" for s, e in ordered[:8])
            suffix += f" · {code_text}"
            if len(ordered) > 8:
                suffix += f"… (+{len(ordered)-8})"
    return f"• {title} — {suffix}"


def build_email_digest(events, settings, period_start=None, period_end=None):
    lang = normalize_ui_language(settings.get("language", "fr"))
    selected = [e for e in events if email_event_kind_enabled(safe_text(e["kind"]), settings)]
    if not selected:
        return None

    counts = {
        "movie": sum(1 for e in selected if e["kind"] == "movie"),
        "series": sum(1 for e in selected if e["kind"] == "series"),
        "episode": sum(1 for e in selected if e["kind"] == "episode"),
        "category": sum(1 for e in selected if e["kind"] in ("vod_category", "series_category")),
        "removal": sum(
            1 for e in selected
            if e["kind"] in (
                "movie_removed",
                "series_removed",
                "episode_removed",
                "vod_category_removed",
                "series_category_removed",
            )
        ),
    }
    total = sum(counts.values())
    if lang == "en":
        subject = f"{APP_NAME} — Digest: {total} change{'s' if total != 1 else ''}"
        lines = [f"{APP_NAME} — Digest", ""]
    else:
        subject = f"{APP_NAME} — Récapitulatif : {total} changement{'s' if total != 1 else ''}"
        lines = [f"{APP_NAME} — Récapitulatif", ""]

    if period_start and period_end:
        lines.append(f"{ui_text(lang, 'Période', 'Period')} : {_format_email_dt(period_start)} → {_format_email_dt(period_end)}")
        lines.append("")
    lines.extend([
        f"{ui_text(lang, 'Films', 'Movies')} : {counts['movie']}",
        f"{ui_text(lang, 'Séries', 'Series')} : {counts['series']}",
        f"{ui_text(lang, 'Épisodes', 'Episodes')} : {counts['episode']}",
        f"{ui_text(lang, 'Catégories', 'Categories')} : {counts['category']}",
        f"{ui_text(lang, 'Suppressions', 'Removals')} : {counts['removal']}",
    ])

    countries = {}
    for e in selected:
        candidates = [safe_text(e["category"]), safe_text(e["title"])]
        code = "OTHER"
        for candidate in candidates:
            detected = detect_country(candidate)
            if detected != "OTHER":
                code = detected
                break
        label = country_label(code, lang)
        countries[label] = countries.get(label, 0) + 1
    if countries:
        lines.extend(["", ui_text(lang, "Par pays / zone :", "By country / zone:")])
        for label, n in sorted(countries.items()):
            lines.append(f"• {label} : {n}")

    max_lines = max(5, min(100, int(settings.get("max_items", 25))))
    detail_lines = []

    movies = [e for e in selected if e["kind"] == "movie"]
    if movies:
        detail_lines.extend(["", ui_text(lang, "FILMS", "MOVIES")])
        detail_lines.extend(f"• {clean_display_title(e['title'])}" for e in movies)

    series = [e for e in selected if e["kind"] == "series"]
    if series:
        detail_lines.extend(["", ui_text(lang, "SÉRIES", "SERIES")])
        detail_lines.extend(f"• {clean_display_title(e['title'])}" for e in series)

    episodes = [e for e in selected if e["kind"] == "episode"]
    if episodes:
        detail_lines.extend(["", ui_text(lang, "ÉPISODES", "EPISODES")])
        groups = {}
        for e in episodes:
            groups.setdefault(clean_display_title(e["title"]), []).append(e)
        for title, items in groups.items():
            detail_lines.append(_episode_summary(title, items, lang))

    categories = [e for e in selected if e["kind"] in ("vod_category", "series_category")]
    if categories:
        detail_lines.extend(["", ui_text(lang, "CATÉGORIES", "CATEGORIES")])
        detail_lines.extend(f"• {safe_text(e['title'])}" for e in categories)

    removals = [
        e for e in selected
        if e["kind"] in (
            "movie_removed",
            "series_removed",
            "episode_removed",
            "vod_category_removed",
            "series_category_removed",
        )
    ]
    if removals:
        detail_lines.extend(["", ui_text(lang, "SUPPRESSIONS", "REMOVALS")])
        for e in removals:
            title = clean_display_title(e["title"])
            subtitle = safe_text(e["subtitle"]).strip()
            detail_lines.append(
                f"• {title}" + (f" — {subtitle}" if subtitle else "")
            )

    visible = []
    content_count = 0
    truncated = False
    for line in detail_lines:
        is_content = line.startswith("• ")
        if is_content and content_count >= max_lines:
            truncated = True
            continue
        visible.append(line)
        if is_content:
            content_count += 1
    lines.extend(visible)
    if truncated:
        lines.append(ui_text(
            lang,
            "… détail tronqué ; les compteurs ci-dessus restent complets.",
            "… details truncated; the totals above remain complete.",
        ))

    try:
        with db() as conn:
            last_scan_dt = parse_local_iso(get_meta(conn, "last_success", ""))
    except Exception:
        last_scan_dt = None

    last_scan_text = (
        last_scan_dt.strftime("%d/%m/%Y %H:%M")
        if last_scan_dt
        else "—"
    )

    lines.extend([
        "",
        f"{ui_text(lang, 'Dernier scan', 'Latest scan')} : {last_scan_text}"
    ])
    return subject, "\n".join(lines), selected


def _queued_email_rows(conn):
    return conn.execute("""
        SELECT e.*, q.queued_at
        FROM email_digest_queue q
        JOIN events e ON e.event_key=q.event_key
        ORDER BY q.queued_at ASC, e.detected_at ASC
    """).fetchall()


def queue_email_notifications(events):
    """Ajoute les changements du scan au prochain récapitulatif email."""
    try:
        with db() as conn:
            settings = get_email_settings(conn, include_password=True)
            if not settings.get("enabled"):
                return
            selected = [e for e in events if email_event_kind_enabled(safe_text(e["kind"]), settings)]
            if not selected:
                return
            now = iso_now()
            conn.executemany(
                "INSERT OR IGNORE INTO email_digest_queue(event_key,queued_at) VALUES(?,?)",
                [(safe_text(e["event_key"]), now) for e in selected],
            )
            conn.commit()
        EMAIL_WAKE.set()
        if settings.get("digest_hours", 2) == 0:
            flush_email_digest(force=True)
    except Exception as exc:
        message = sanitize_watcher_error(f"{type(exc).__name__}: {exc}")
        print(f"[WARN] Mise en file email impossible: {message}", flush=True)


def flush_email_digest(force=False):
    """Envoie le récapitulatif arrivé à échéance et vide uniquement son lot."""
    if not EMAIL_SEND_LOCK.acquire(blocking=False):
        return False
    try:
        with db() as conn:
            settings = get_email_settings(conn, include_password=True)
            if not settings.get("enabled"):
                conn.execute("DELETE FROM email_digest_queue")
                conn.commit()
                return False
            conn.execute("DELETE FROM email_digest_queue WHERE event_key NOT IN (SELECT event_key FROM events)")
            rows = _queued_email_rows(conn)
            if not rows:
                conn.commit()
                return False

            hours = int(settings.get("digest_hours", 2))
            oldest = parse_local_iso(rows[0]["queued_at"])
            now_local = datetime.now(TZ)
            if not force and hours > 0 and oldest and now_local < oldest + timedelta(hours=hours):
                conn.commit()
                return False

            last_attempt = parse_local_iso(get_meta(conn, "email_digest_last_attempt", ""))
            last_error = safe_text(get_meta(conn, "email_last_error", "")).strip()
            if (
                not force
                and last_error
                and last_attempt
                and (now_local - last_attempt) < timedelta(minutes=EMAIL_RETRY_MINUTES)
            ):
                conn.commit()
                return False

            keys = [safe_text(r["event_key"]) for r in rows]
            period_start = min((safe_text(r["detected_at"]) for r in rows), default=iso_now())
            period_end = iso_now()
            set_meta(conn, "email_digest_last_attempt", period_end)
            conn.commit()

        digest = build_email_digest(rows, settings, period_start=period_start, period_end=period_end)
        if not digest:
            with db() as conn:
                conn.executemany("DELETE FROM email_digest_queue WHERE event_key=?", [(k,) for k in keys])
                conn.commit()
            return False

        subject, body, selected = digest
        smtp_send(settings, subject, body)

        with db() as conn:
            conn.executemany("DELETE FROM email_digest_queue WHERE event_key=?", [(k,) for k in keys])
            set_meta(conn, "email_digest_last_sent", iso_now())
            conn.commit()
        record_email_result(True)
        print(f"[OK] Récapitulatif email envoyé ({len(selected)} changement(s)).", flush=True)
        return True
    except Exception as exc:
        message = sanitize_watcher_error(f"{type(exc).__name__}: {exc}")
        record_email_result(False, message)
        print(f"[WARN] Échec récapitulatif email: {message}", flush=True)
        return False
    finally:
        EMAIL_SEND_LOCK.release()


def email_digest_loop():
    while True:
        try:
            if not RESTORE_PENDING.is_set() and not RESTORE_PENDING_PATH.exists():
                flush_email_digest(force=False)
        except Exception as exc:
            print(f"[WARN] Planificateur email: {sanitize_watcher_error(exc)}", flush=True)
        EMAIL_WAKE.wait(EMAIL_CHECK_SECONDS)
        EMAIL_WAKE.clear()


def send_email_test(settings):
    lang = normalize_ui_language(settings.get("language", "fr"))
    if lang == "en":
        subject = f"{APP_NAME} — Notification test"
        body = (
            f"✅ {APP_NAME}\n\nEmail notifications are working correctly.\n"
            f"Test performed on {datetime.now(TZ).strftime('%d/%m/%Y at %H:%M')}."
        )
    else:
        subject = f"{APP_NAME} — Test de notification"
        body = (
            f"✅ {APP_NAME}\n\nLes notifications par email fonctionnent correctement.\n"
            f"Test effectué le {datetime.now(TZ).strftime('%d/%m/%Y à %H:%M')}."
        )
    smtp_send(settings, subject, body)
    record_email_result(True)


def notify_backup_error(message, trigger="auto"):
    try:
        with db() as conn:
            settings = get_email_settings(conn, include_password=True)
        if not settings.get("enabled") or not settings.get("notify_backup_errors"):
            return
        lang = normalize_ui_language(settings.get("language", "fr"))
        if lang == "en":
            subject = f"{APP_NAME} — Backup failed"
            body = (
                "A SQLite backup failed.\n\n"
                f"Type: {trigger}\n"
                f"Error: {sanitize_watcher_error(message)}\n"
                f"Date: {datetime.now(TZ).strftime('%d/%m/%Y %H:%M')}"
            )
        else:
            subject = f"{APP_NAME} — Échec de sauvegarde"
            body = (
                "Une sauvegarde SQLite a échoué.\n\n"
                f"Type : {trigger}\n"
                f"Erreur : {sanitize_watcher_error(message)}\n"
                f"Date : {datetime.now(TZ).strftime('%d/%m/%Y %H:%M')}"
            )
        smtp_send(settings, subject, body)
        record_email_result(True)
    except Exception as exc:
        record_email_result(False, f"{type(exc).__name__}: {exc}")


def register_scan_failure(message):
    """Alerte après 3 échecs fatals consécutifs, puis au plus toutes les 6 h."""
    try:
        with db() as conn:
            try:
                failures = int(get_meta(conn, "scan_consecutive_failures", "0") or 0) + 1
            except Exception:
                failures = 1
            set_meta(conn, "scan_consecutive_failures", str(failures))
            settings = get_email_settings(conn, include_password=True)
            last_alert = parse_local_iso(get_meta(conn, "email_last_scan_error_alert", ""))
            should_alert = failures >= 3 and settings.get("enabled") and settings.get("notify_scan_errors")
            if should_alert and last_alert and (datetime.now(TZ) - last_alert) < timedelta(hours=6):
                should_alert = False
            if should_alert:
                set_meta(conn, "email_last_scan_error_alert", iso_now())
            conn.commit()
        if not should_alert:
            return
        lang = normalize_ui_language(settings.get("language", "fr"))
        if lang == "en":
            subject = f"{APP_NAME} — {failures} consecutive scan failures"
            body = (
                f"{APP_NAME} encountered {failures} consecutive scan failures.\n\n"
                f"Latest error: {sanitize_watcher_error(message)}\n"
                f"Date: {datetime.now(TZ).strftime('%d/%m/%Y %H:%M')}\n\n"
                "Another reminder will only be sent after several hours if the issue persists."
            )
        else:
            subject = f"{APP_NAME} — {failures} échecs de scan consécutifs"
            body = (
                f"L’application {APP_NAME} a rencontré {failures} échecs de scan consécutifs.\n\n"
                f"Dernière erreur : {sanitize_watcher_error(message)}\n"
                f"Date : {datetime.now(TZ).strftime('%d/%m/%Y %H:%M')}\n\n"
                "Un nouveau rappel ne sera envoyé qu'après plusieurs heures si le problème persiste."
            )
        smtp_send(settings, subject, body)
        record_email_result(True)
    except Exception as exc:
        record_email_result(False, f"{type(exc).__name__}: {exc}")


def register_scan_success(conn):
    set_meta(conn, "scan_consecutive_failures", "0")


def normalize_scan_interval(value, default=15):
    try:
        interval = int(round(float(value)))
    except Exception:
        interval = int(default)
    return max(5, min(1440, interval))


def parse_local_iso(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(TZ)
    except Exception:
        return None


def get_scan_settings(conn):
    default_interval = normalize_scan_interval(CFG.get("interval_minutes", 15))
    interval = normalize_scan_interval(
        get_meta(conn, "scan_interval_minutes", str(default_interval)),
        default_interval,
    )
    return {
        "interval_minutes": interval,
        "schedule_changed_at": get_meta(conn, "scan_schedule_changed_at", ""),
        "last_attempt": get_meta(conn, "scan_last_attempt", ""),
        "last_success": get_meta(conn, "last_success", ""),
        "last_trigger": get_meta(conn, "scan_last_trigger", ""),
    }


def save_scan_settings(conn, form):
    old = get_scan_settings(conn)
    mode = safe_text(form.get("scan_interval_mode", [str(old["interval_minutes"])])[0]).strip()
    if mode == "custom":
        raw_interval = form.get("scan_interval_custom", [str(old["interval_minutes"])])[0]
    else:
        raw_interval = mode
    interval = normalize_scan_interval(raw_interval, old["interval_minutes"])

    set_meta(conn, "scan_interval_minutes", str(interval))
    changed = interval != old["interval_minutes"]
    if changed:
        set_meta(conn, "scan_schedule_changed_at", iso_now())
    # IMPORTANT : ne pas réveiller le scheduler ici. La transaction SQLite
    # n'est pas encore commitée et le thread pourrait relire l'ancienne
    # périodicité. Le réveil est fait juste après conn.commit().
    return interval, changed


def scan_next_due(settings, now_local=None):
    now_local = now_local or datetime.now(TZ)
    interval = timedelta(minutes=normalize_scan_interval(settings.get("interval_minutes", 15)))
    last_attempt = parse_local_iso(settings.get("last_attempt"))
    schedule_changed = parse_local_iso(settings.get("schedule_changed_at"))

    basis = None
    for candidate in (last_attempt, schedule_changed):
        if candidate and (basis is None or candidate > basis):
            basis = candidate
    if basis is None:
        return now_local
    return basis + interval


def scan_is_due(settings, now_local=None):
    now_local = now_local or datetime.now(TZ)
    return now_local >= scan_next_due(settings, now_local)


def get_scan_status(lang=None):
    try:
        with db() as conn:
            settings = get_scan_settings(conn)
            settings["language"] = get_ui_language(conn)
            last_success = get_meta(conn, "last_success", "")
            duration = get_meta(conn, "last_sync_duration_seconds", "")
            last_error = get_meta(conn, "last_error", "")
            last_error_at = get_meta(conn, "last_error_at", "")
            last_attempt = get_meta(conn, "scan_last_attempt", "")
            last_trigger = get_meta(conn, "scan_last_trigger", "")
            latest_baseline_country = get_meta(conn, "last_manual_baseline_country", "")
            latest_baseline_completed = get_meta(conn, f"country_baseline_reset_completed:{latest_baseline_country}", "") if latest_baseline_country else ""
    except Exception:
        settings = {
            "interval_minutes": normalize_scan_interval(CFG.get("interval_minutes", 15)),
            "schedule_changed_at": "", "last_attempt": "", "last_success": "",
            "last_trigger": "",
            "language": normalize_ui_language(lang or "fr"),
        }
        last_success = ""
        duration = ""
        last_error = ""
        last_error_at = ""
        last_attempt = ""
        last_trigger = ""
        latest_baseline_country = ""
        latest_baseline_completed = ""

    lang = normalize_ui_language(lang or settings.get("language", "fr")) if isinstance(settings, dict) else normalize_ui_language(lang)
    if not lang:
        lang = get_ui_language()

    with SCAN_STATE_LOCK:
        running = bool(SCAN_STATE.get("running"))
        trigger = safe_text(SCAN_STATE.get("trigger"))
        started_at = safe_text(SCAN_STATE.get("started_at"))

    try:
        baseline_state = baseline_guard_state()
    except Exception as exc:
        baseline_state = {"error": sanitize_watcher_error(exc)}
    next_due = scan_next_due(settings)
    last_dt = parse_local_iso(last_success)
    return {
        "running": running,
        "trigger": trigger,
        "started_at": started_at,
        "interval_minutes": settings["interval_minutes"],
        "last_success_iso": last_success,
        "last_detail": last_dt.strftime("%d/%m %H:%M") if last_dt else "—",
        "next_iso": next_due.isoformat(),
        "next_detail": ui_text(lang, "Scan en cours…", "Scan running…") if running else next_due.strftime("%H:%M"),
        "duration_seconds": safe_text(duration) or "—",
        "last_error": safe_text(last_error),
        "last_error_at": last_error_at,
        "last_attempt_iso": last_attempt,
        "last_trigger": last_trigger,
        "baseline": {
            "active": bool(baseline_state),
            "country": safe_text((baseline_state or {}).get("country")),
            "token": safe_text((baseline_state or {}).get("token")),
            "error": safe_text((baseline_state or {}).get("error")),
            "last_country": latest_baseline_country,
            "last_completed_token": latest_baseline_completed,
        },
    }


def _scan_worker(trigger):
    started = iso_now()
    with SCAN_STATE_LOCK:
        SCAN_STATE.update({"running": True, "trigger": trigger, "started_at": started})
    try:
        # L'heure de tentative sert de point de départ au prochain intervalle,
        # même si le fournisseur renvoie temporairement une erreur.
        with db() as conn:
            set_meta(conn, "scan_last_attempt", started)
            set_meta(conn, "scan_last_trigger", trigger)
            conn.commit()
        sync_once()
    except Exception as exc:
        print(f"[ERREUR] Scan {trigger} : {safe_text(exc)[:500]}", flush=True)
    finally:
        with SCAN_STATE_LOCK:
            SCAN_STATE.update({"running": False, "trigger": "", "started_at": ""})
        SCAN_RUN_LOCK.release()
        SCAN_WAKE.set()


def start_scan(trigger="manual"):
    if RESTORE_PENDING.is_set() or RESTORE_PENDING_PATH.exists():
        return False
    if not SCAN_RUN_LOCK.acquire(blocking=False):
        return False
    with SCAN_STATE_LOCK:
        SCAN_STATE.update({"running": True, "trigger": trigger, "started_at": iso_now()})
    try:
        threading.Thread(target=_scan_worker, args=(trigger,), daemon=True).start()
        return True
    except Exception:
        with SCAN_STATE_LOCK:
            SCAN_STATE.update({"running": False, "trigger": "", "started_at": ""})
        SCAN_RUN_LOCK.release()
        raise


def prune_backups(keep):
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(
        BACKUP_DIR.glob("nouveautes-*.sqlite3"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    for old in files[max(1, int(keep)):]:
        try:
            old.unlink()
        except FileNotFoundError:
            pass
    return len(list(BACKUP_DIR.glob("nouveautes-*.sqlite3")))


def prune_manual_backups(keep=10):
    """Conserve les sauvegardes manuelles les plus récentes uniquement."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(
        BACKUP_DIR.glob("manuel-*.sqlite3"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    for old in files[max(1, int(keep)):]:
        try:
            old.unlink()
        except FileNotFoundError:
            pass
    return len(list(BACKUP_DIR.glob("manuel-*.sqlite3")))


def create_db_backup(trigger="manual"):
    """Crée une copie SQLite cohérente via l'API backup native de SQLite."""
    with BACKUP_LOCK:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        now_local = datetime.now(TZ)
        stamp = now_local.strftime("%Y-%m-%d_%H-%M-%S")
        # Les sauvegardes manuelles sont indépendantes de la rotation automatique.
        prefix = "nouveautes" if trigger == "auto" else "manuel"
        final_path = BACKUP_DIR / f"{prefix}-{stamp}.sqlite3"
        tmp_path = BACKUP_DIR / f".{prefix}-{stamp}.sqlite3.tmp"

        try:
            if tmp_path.exists():
                tmp_path.unlink()

            # sqlite3.Connection.backup() inclut correctement l'état WAL et
            # produit une base autonome/restaurable, contrairement à une simple copie.
            with sqlite3.connect(DB_PATH, timeout=30) as source:
                with sqlite3.connect(tmp_path, timeout=30) as destination:
                    source.backup(destination)
                    destination.commit()

            os.replace(tmp_path, final_path)

            with db() as conn:
                settings = get_backup_settings(conn)
                now_iso = iso_now()
                set_meta(conn, "backup_last_success", now_iso)
                set_meta(conn, "backup_last_error", "")
                if trigger == "auto":
                    set_meta(conn, "backup_last_auto", now_iso)
                conn.commit()
                keep = settings["keep"]

            count = prune_backups(keep) if trigger == "auto" else prune_manual_backups(10)
            print(
                f"[OK] Sauvegarde SQLite ({trigger}) : {final_path.name} · "
                f"{count} sauvegarde(s) conservée(s).",
                flush=True,
            )
            return {"ok": True, "path": str(final_path), "count": count}
        except Exception as exc:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except Exception:
                pass
            message = safe_text(exc)[:500]
            try:
                with db() as conn:
                    set_meta(conn, "backup_last_error", message)
                    conn.commit()
            except Exception:
                pass
            print(f"[ERREUR] Sauvegarde SQLite ({trigger}) : {message}", flush=True)
            threading.Thread(
                target=notify_backup_error, args=(message, trigger), daemon=True
            ).start()
            return {"ok": False, "error": message}



# Source commune pour la future interface de restauration et les contrôles en lecture seule.
BACKUP_ALLOWED_PREFIXES = ("nouveautes-", "manuel-", "avant_recreation_reference_", "avant_restauration_")


def resolve_restore_candidate(filename):
    """N'accepte qu'un fichier SQLite présent directement dans /data/backups."""
    filename = safe_text(filename)
    if (not filename or filename in (".", "..") or
            "/" in filename or "\\" in filename or "\x00" in filename or
            not filename.endswith(".sqlite3") or
            not filename.startswith(BACKUP_ALLOWED_PREFIXES)):
        raise ValueError("Nom de sauvegarde non autorisé")
    path = BACKUP_DIR / filename
    if path.is_symlink() or not path.is_file():
        raise ValueError("Fichier de sauvegarde absent ou non autorisé")
    return path


def list_restore_candidates():
    """Inventaire des sauvegardes restaurables, sans les ouvrir en écriture."""
    result = []
    if not BACKUP_DIR.is_dir():
        return result
    for path in BACKUP_DIR.iterdir():
        try:
            path = resolve_restore_candidate(path.name)
            stat = path.stat()
            if path.name.startswith("nouveautes-"):
                group = "automatique_ou_ancienne"
            elif path.name.startswith("manuel-"):
                group = "manuelle"
            else:
                group = "securite"
            result.append({"name": path.name, "bytes": stat.st_size,
                           "modified_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
                           "group": group})
        except (OSError, ValueError):
            continue
    return sorted(result, key=lambda x: x["modified_at"], reverse=True)


def inspect_restore_candidate(filename):
    """Contrôle non destructif avant toute future restauration."""
    path = resolve_restore_candidate(filename)
    uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
    with sqlite3.connect(uri, uri=True, timeout=10) as conn:
        check = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if check != "ok":
            return {"ok": False, "error": "Intégrité SQLite incorrecte"}
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        required = {"meta", "movies", "series", "episodes", "events",
                    "available_categories", "country_preferences", "category_preferences"}
        missing = sorted(required - tables)
        if missing:
            return {"ok": False, "error": "Tables applicatives manquantes", "missing": missing}
        return {"ok": True, "name": path.name, "bytes": path.stat().st_size,
                "tables": len(tables), "integrity": check}



# Restauration en deux phases : la base active n'est jamais remplacee dans
# un processus qui a encore des connexions SQLite ouvertes.
RESTORE_PENDING_PATH = BASE / ".restauration-en-attente.sqlite3"
RESTORE_STAGE_TMP = BASE / ".restauration-preparation.sqlite3"
RESTORE_MAX_UPLOAD = 96 * 1024 * 1024
RESTORE_PENDING = threading.Event()
# Fichiers internes : jamais proposes dans la liste des sauvegardes utilisateur.
RESTORE_GUARD_PATH = BASE / ".restauration-retour-arriere.sqlite3"
RESTORE_GUARD_TMP = BASE / ".restauration-retour-arriere.tmp"
RESTORE_JOURNAL_PATH = BASE / ".restauration-transaction.json"
RESTORE_JOURNAL_TMP = BASE / ".restauration-transaction.tmp"


def write_restore_journal(state):
    """Etat persistant de restauration, avec publication atomique."""
    with open(RESTORE_JOURNAL_TMP, "w", encoding="utf-8") as file:
        json.dump({"state": state}, file)
        file.flush()
        os.fsync(file.fileno())
    os.replace(RESTORE_JOURNAL_TMP, RESTORE_JOURNAL_PATH)
    directory_fd = os.open(BASE, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def read_restore_journal():
    if not RESTORE_JOURNAL_PATH.exists():
        return None
    state = json.loads(RESTORE_JOURNAL_PATH.read_text(encoding="utf-8")).get("state")
    if state not in ("protected", "committed"):
        raise RuntimeError("Etat de restauration inconnu : intervention requise")
    return state


def rollback_interrupted_restore():
    """Recupere l'ancienne base sans laisser un WAL de la base remplacee."""
    state = read_restore_journal()
    if state is None:
        return False
    if state == "committed":
        RESTORE_GUARD_PATH.unlink(missing_ok=True)
        RESTORE_JOURNAL_PATH.unlink(missing_ok=True)
        return False

    # La protection reste intacte tant que la recuperation n'est pas terminee.
    verify_sqlite_restore_file(RESTORE_GUARD_PATH)
    if DB_PATH.exists():
        try:
            # Le WAL de la base courante doit etre traite AVANT le remplacement.
            # Ne jamais effacer brutalement le WAL d'une connexion SQLite active.
            with closing(sqlite3.connect(DB_PATH, timeout=30)) as conn:
                busy, _, _ = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                if busy:
                    raise RuntimeError("Journal WAL occupe : recuperation reportee")
                mode = conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
                if mode.lower() != "delete":
                    raise RuntimeError("Impossible de fermer le WAL avant recuperation")
        except sqlite3.DatabaseError as exc:
            # Une base restauree corrompue ne peut pas etre checkpointée.
            # Aucun worker ni serveur ne tourne pendant ce retour arriere.
            # Les fichiers auxiliaires de cette base seront abandonnes.
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                raise
            print("[ALERTE] Base restauree illisible ; recuperation depuis la copie validee.", flush=True)

    for suffix in ("-wal", "-shm"):
        Path(str(DB_PATH) + suffix).unlink(missing_ok=True)

    # Conserver la sauvegarde jusqu'apres la publication du retour arriere :
    # si le processus s'arrete pendant cette sequence, le prochain demarrage
    # peut recommencer la recuperation avec le meme fichier intact.
    RESTORE_GUARD_TMP.unlink(missing_ok=True)
    try:
        with open(RESTORE_GUARD_PATH, "rb") as source, open(RESTORE_GUARD_TMP, "wb") as target:
            shutil.copyfileobj(source, target, 1024 * 1024)
            target.flush()
            os.fsync(target.fileno())
        verify_sqlite_restore_file(RESTORE_GUARD_TMP)
        os.replace(RESTORE_GUARD_TMP, DB_PATH)
        directory_fd = os.open(BASE, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        RESTORE_PENDING_PATH.unlink(missing_ok=True)
        RESTORE_JOURNAL_PATH.unlink(missing_ok=True)
        RESTORE_GUARD_PATH.unlink(missing_ok=True)
    finally:
        RESTORE_GUARD_TMP.unlink(missing_ok=True)
    print("[ALERTE] Restauration interrompue : ancienne base recuperee.", flush=True)
    return True


def finalize_restore_after_boot():
    """Confirme uniquement apres init, controle SQLite et creation du serveur HTTP."""
    if read_restore_journal() != "protected":
        # Nettoyage d'un ancien fichier orphelin apres redemarrage interrompu.
        if not RESTORE_JOURNAL_PATH.exists():
            RESTORE_GUARD_PATH.unlink(missing_ok=True)
        return
    with closing(db()) as conn:
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("Base restauree invalide apres initialisation")
        # Confirme aussi l'acces aux donnees et aux parametres applicatifs.
        get_backup_settings(conn)
        conn.execute("SELECT 1 FROM series LIMIT 1").fetchone()
        conn.execute("SELECT 1 FROM events LIMIT 1").fetchone()
    write_restore_journal("committed")
    RESTORE_GUARD_PATH.unlink(missing_ok=True)
    RESTORE_JOURNAL_PATH.unlink(missing_ok=True)
    print("[OK] Restauration validee ; sauvegarde technique temporaire supprimee.", flush=True)


def verify_sqlite_restore_file(path):
    """Base autonome, saine et schema applicatif reconnaissable."""
    if not path.is_file() or path.is_symlink() or path.stat().st_size < 4096:
        raise ValueError("Fichier SQLite absent ou invalide")
    wal = Path(str(path) + "-wal")
    if wal.exists() and wal.stat().st_size:
        raise ValueError("Sauvegarde avec journal WAL non vide : fichier non autonome")
    # La connexion read-only evite de creer les journaux SQLite d'une archive.
    uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
    with sqlite3.connect(uri, uri=True, timeout=10) as conn:
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Controle d'integrite SQLite en echec")
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        required = {"meta", "movies", "series", "episodes", "events", "available_categories",
                    "country_preferences", "category_preferences"}
        if not required <= names:
            raise ValueError("Base incompatible : tables manquantes : " + ", ".join(sorted(required - names)))
        essential_columns = {
            "meta": {"key", "value"},
            "movies": {"id", "category"},
            "series": {"id", "category"},
            "episodes": {"series_id", "episode_id"},
            "events": {"event_key", "detected_at"},
            "available_categories": {"kind", "category_id", "country_code"},
            "country_preferences": {"country_code", "enabled"},
            "category_preferences": {"kind", "category_id", "enabled"},
        }
        for table, columns in essential_columns.items():
            available = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            if not columns <= available:
                raise ValueError("Base incompatible : colonnes manquantes dans " + table)
    return True


def prepare_restore(source_path):
    """Copie une sauvegarde valide vers une base autonome appliquee au redemarrage."""
    if not SCAN_RUN_LOCK.acquire(blocking=False):
        raise ValueError("Un scan est en cours : recommencer une fois termine")
    try:
        with LOCK, BACKUP_LOCK:
            if RESTORE_PENDING_PATH.exists() or RESTORE_PENDING.is_set() or RESTORE_JOURNAL_PATH.exists():
                raise ValueError("Une restauration est deja en attente ou en cours")
            if baseline_guard_state() is not None:
                raise ValueError("Une reconstruction de reference est en cours : attendre le scan avant restauration")
            verify_sqlite_restore_file(source_path)
            if RESTORE_STAGE_TMP.exists():
                RESTORE_STAGE_TMP.unlink()
            try:
                # sqlite3.backup consolide aussi une archive ayant un journal WAL.
                with closing(sqlite3.connect(source_path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True, timeout=30)) as src:
                    with closing(sqlite3.connect(RESTORE_STAGE_TMP, timeout=30)) as dest:
                        src.backup(dest)
                verify_sqlite_restore_file(RESTORE_STAGE_TMP)
                os.replace(RESTORE_STAGE_TMP, RESTORE_PENDING_PATH)
                RESTORE_PENDING.set()
                return {"ok": True, "message": "Restauration préparée. Application automatique en cours.",
                        "restart_required": False, "restarting": True}
            finally:
                if RESTORE_STAGE_TMP.exists():
                    RESTORE_STAGE_TMP.unlink()
    finally:
        SCAN_RUN_LOCK.release()


def apply_pending_restore_on_startup():
    """Prepare le remplacement avant init_db, sans ouvrir de worker ou serveur."""
    # Une interruption avant confirmation est traitee conservativement : retour
    # a l'ancienne base, jamais une validation implicite du nouveau fichier.
    if read_restore_journal() is not None:
        rollback_interrupted_restore()
        return
    if not RESTORE_PENDING_PATH.exists():
        return
    verify_sqlite_restore_file(RESTORE_PENDING_PATH)
    if not DB_PATH.exists():
        raise RuntimeError("Base active absente : restauration annulee")
    # Backup SQLite natif, et non simple copie, pour inclure les transactions WAL.
    RESTORE_GUARD_TMP.unlink(missing_ok=True)
    try:
        with closing(sqlite3.connect(DB_PATH, timeout=30)) as src:
            with closing(sqlite3.connect(RESTORE_GUARD_TMP, timeout=30)) as dest:
                src.backup(dest)
        verify_sqlite_restore_file(RESTORE_GUARD_TMP)
        os.replace(RESTORE_GUARD_TMP, RESTORE_GUARD_PATH)
        # La presence du journal impose la recuperation en cas de crash.
        write_restore_journal("protected")
        with closing(sqlite3.connect(DB_PATH, timeout=30)) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            mode = conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
            if mode.lower() != "delete":
                raise RuntimeError("Impossible de fermer le journal WAL avant restauration")
        for suffix in ("-wal", "-shm"):
            Path(str(DB_PATH) + suffix).unlink(missing_ok=True)
        os.replace(RESTORE_PENDING_PATH, DB_PATH)
        print("[INFO] Base remplacee ; validation au demarrage en cours.", flush=True)
    except Exception:
        # La copie de secours n'est jamais supprimee sur echec.
        if RESTORE_JOURNAL_PATH.exists():
            rollback_interrupted_restore()
        raise
    finally:
        RESTORE_GUARD_TMP.unlink(missing_ok=True)


def read_restore_upload(content_type, raw):
    if not content_type.lower().startswith("multipart/form-data;"):
        raise ValueError("Envoi multipart/form-data requis")
    message = BytesParser(policy=policy.default).parsebytes(
        ("Content-Type: " + content_type + "\r\nMIME-Version: 1.0\r\n\r\n").encode() + raw
    )
    for item in message.iter_parts():
        if item.get_param("name", header="content-disposition") == "file":
            payload = item.get_payload(decode=True)
            if not payload or len(payload) > RESTORE_MAX_UPLOAD:
                raise ValueError("Fichier vide ou trop volumineux")
            BACKUP_DIR.mkdir(parents=True, exist_ok=True)
            uploaded = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="wb", prefix=".verification-import-", suffix=".sqlite3",
                    dir=BACKUP_DIR, delete=False
                ) as handle:
                    uploaded = Path(handle.name)
                    handle.write(payload)
                return uploaded
            except Exception:
                if uploaded is not None:
                    uploaded.unlink(missing_ok=True)
                raise
    raise ValueError("Aucun fichier SQLite transmis")

def get_backup_status(lang=None):
    """Retourne l'état courant des sauvegardes pour l'UI et l'API."""
    lang = normalize_ui_language(lang or get_ui_language())
    try:
        files = sorted(
            BACKUP_DIR.glob("nouveautes-*.sqlite3"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except Exception:
        files = []

    def human_size(size_bytes):
        try:
            size = float(max(0, int(size_bytes)))
        except Exception:
            size = 0.0
        units = (
            ("o", "Ko", "Mo", "Go", "To")
            if lang == "fr"
            else ("B", "KB", "MB", "GB", "TB")
        )
        index = 0
        while size >= 1024 and index < len(units) - 1:
            size /= 1024.0
            index += 1
        if index == 0:
            value = str(int(size))
        else:
            value = f"{size:.1f}".rstrip("0").rstrip(".")
            if lang == "fr":
                value = value.replace(".", ",")
        return f"{value} {units[index]}"

    try:
        manual_files = list(BACKUP_DIR.glob("manuel-*.sqlite3"))
    except Exception:
        manual_files = []

    manual_total_bytes = 0
    for manual_file in manual_files:
        try:
            manual_total_bytes += manual_file.stat().st_size
        except Exception:
            pass

    if not files:
        return {
            "label": ui_text(lang, "Aucune sauvegarde", "No backup"),
            "class": "error",
            "icon": "❌",
            "detail": ui_text(lang, "Aucun fichier trouvé", "No file found"),
            "count": 0,
            "latest_iso": "",
            "latest_size": "—",
            "total_size": human_size(0),
            "manual_count": len(manual_files),
            "manual_total_size": human_size(manual_total_bytes),
        }

    latest = files[0]

    try:
        latest_size_bytes = latest.stat().st_size
    except Exception:
        latest_size_bytes = 0

    total_size_bytes = 0
    for backup_file in files:
        try:
            total_size_bytes += backup_file.stat().st_size
        except Exception:
            pass
    try:
        mtime = datetime.fromtimestamp(latest.stat().st_mtime, tz=timezone.utc).astimezone(TZ)
        age_hours = (datetime.now(TZ) - mtime).total_seconds() / 3600
        latest_iso = mtime.isoformat()
    except Exception:
        mtime = None
        age_hours = 9999
        latest_iso = ""

    if age_hours <= 36:
        status_class = "ok"
        icon = "✅"
        label = ui_text(lang, "Sauvegarde OK", "Backup OK")
    elif age_hours <= 60:
        status_class = "warn"
        icon = "⚠️"
        label = ui_text(lang, "Sauvegarde ancienne", "Old backup")
    else:
        status_class = "error"
        icon = "❌"
        label = ui_text(lang, "Sauvegarde à vérifier", "Backup needs checking")

    detail = mtime.strftime("%d/%m %H:%M") if mtime else ui_text(lang, "Date inconnue", "Unknown date")
    return {
        "label": label,
        "class": status_class,
        "icon": icon,
        "detail": detail,
        "count": len(files),
        "latest_iso": latest_iso,
        "latest_size": human_size(latest_size_bytes),
        "total_size": human_size(total_size_bytes),
        "manual_count": len(manual_files),
        "manual_total_size": human_size(manual_total_bytes),
    }

def backup_is_due(settings, now_local=None):
    if not settings.get("enabled"):
        return False

    now_local = now_local or datetime.now(TZ)
    try:
        hour, minute = [int(x) for x in settings.get("time", "03:15").split(":", 1)]
    except Exception:
        hour, minute = 3, 15

    scheduled_today = now_local.replace(hour=hour, minute=minute, second=0, microsecond=0)

    def parse_local(value):
        if not value:
            return None
        try:
            dt = datetime.fromisoformat(value)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(TZ)
        except Exception:
            return None

    previous = parse_local(settings.get("last_auto"))
    schedule_changed = parse_local(settings.get("schedule_changed_at"))

    # Si le planning a été modifié après la dernière sauvegarde automatique,
    # on repart du nouveau planning. Ex. : auto à 09:32, changement à 09:53
    # pour 09:54 => la prochaine sauvegarde est bien aujourd'hui à 09:54.
    if schedule_changed and (previous is None or schedule_changed > previous):
        changed_day_due = schedule_changed.replace(
            hour=hour, minute=minute, second=0, microsecond=0
        )
        # Si l'heure choisie est déjà passée au moment où l'on enregistre,
        # la sauvegarde devient due immédiatement au prochain passage du loop.
        next_due = changed_day_due if schedule_changed <= changed_day_due else schedule_changed
        return now_local >= next_due

    if previous is None:
        return now_local >= scheduled_today

    day_step = {"daily": 1, "2days": 2, "weekly": 7}.get(settings.get("frequency"), 1)
    next_date = previous.date() + timedelta(days=day_step)
    next_due = datetime(
        next_date.year, next_date.month, next_date.day,
        hour, minute, tzinfo=TZ,
    )
    return now_local >= next_due


def backup_loop():
    while True:
        try:
            if RESTORE_PENDING.is_set() or RESTORE_PENDING_PATH.exists():
                time.sleep(BACKUP_CHECK_SECONDS)
                continue
            with db() as conn:
                settings = get_backup_settings(conn)
            if backup_is_due(settings):
                # Le verrou principal évite de lancer la sauvegarde au milieu
                # d'une opération applicative longue. SQLite reste néanmoins
                # la source de cohérence grâce à son API backup native.
                with LOCK:
                    create_db_backup("auto")
        except Exception as exc:
            print(f"[ERREUR] Planificateur sauvegarde : {safe_text(exc)[:500]}", flush=True)
        time.sleep(BACKUP_CHECK_SECONDS)

def cleanup_old_events(conn):
    days = HISTORY_RETENTION_DAYS
    cutoff = (utc_now() - timedelta(days=days)).isoformat()
    cur = conn.execute("DELETE FROM events WHERE detected_at < ?", (cutoff,))
    conn.execute("DELETE FROM email_digest_queue WHERE event_key NOT IN (SELECT event_key FROM events)")
    set_meta(conn, "retention_days", days)
    set_meta(conn, "last_cleanup", iso_now())
    set_meta(conn, "last_cleanup_deleted", cur.rowcount)
    return cur.rowcount

def _meta_datetime(conn, key):
    raw = safe_text(get_meta(conn, key, "")).strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def db_maintenance_due(conn, now=None):
    now = now or utc_now()
    last = _meta_datetime(conn, "db_maintenance_last_run")
    if last is None:
        return True
    return now - last >= timedelta(hours=DB_MAINTENANCE_INTERVAL_HOURS)


def sqlite_space_stats(conn):
    page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
    page_count = int(conn.execute("PRAGMA page_count").fetchone()[0])
    free_pages = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
    free_bytes = free_pages * page_size
    free_ratio = (free_pages / page_count) if page_count else 0.0
    return {
        "page_size": page_size,
        "page_count": page_count,
        "free_pages": free_pages,
        "free_bytes": free_bytes,
        "free_ratio": free_ratio,
    }


def db_vacuum_due(conn, stats=None, now=None):
    now = now or utc_now()
    stats = stats or sqlite_space_stats(conn)
    if stats["free_bytes"] < VACUUM_MIN_FREE_BYTES:
        return False
    if stats["free_ratio"] < VACUUM_MIN_FREE_RATIO:
        return False
    last = _meta_datetime(conn, "db_vacuum_last_run")
    if last is not None and now - last < timedelta(days=VACUUM_MIN_INTERVAL_DAYS):
        return False
    return True


def run_db_maintenance(conn, force=False):
    """Entretien conservateur de la base, au plus une fois par jour.

    Les films/séries inactifs sont gardés un an afin qu'une disparition temporaire
    suivie d'un retour avec le même ID fournisseur ne soit pas annoncée comme une
    nouveauté. Les historiques techniques d'identité sont gardés deux ans.
    """
    now = utc_now()
    if not force and not db_maintenance_due(conn, now):
        return None

    inactive_cutoff = (now - timedelta(days=INACTIVE_ITEM_RETENTION_DAYS)).isoformat()
    identity_cutoff = (now - timedelta(days=IDENTITY_HISTORY_RETENTION_DAYS)).isoformat()

    # Supprimer d'abord le cache épisodes des séries réellement anciennes.
    old_series_ids = [
        safe_text(r[0]) for r in conn.execute(
            """
            SELECT id FROM series
            WHERE active=0 AND last_seen IS NOT NULL AND last_seen < ?
            """,
            (inactive_cutoff,),
        ).fetchall()
    ]

    deleted_episodes = 0
    if old_series_ids:
        placeholders = ",".join("?" for _ in old_series_ids)
        cur = conn.execute(
            f"DELETE FROM episodes WHERE series_id IN ({placeholders})",
            old_series_ids,
        )
        deleted_episodes += max(0, int(cur.rowcount or 0))

    # Un épisode sans série est inutilisable et ne peut plus être suivi.
    cur = conn.execute(
        """
        DELETE FROM episodes
        WHERE series_id NOT IN (SELECT id FROM series)
        """
    )
    deleted_orphans = max(0, int(cur.rowcount or 0))
    deleted_episodes += deleted_orphans

    cur = conn.execute(
        """
        DELETE FROM series
        WHERE active=0 AND last_seen IS NOT NULL AND last_seen < ?
        """,
        (inactive_cutoff,),
    )
    deleted_series = max(0, int(cur.rowcount or 0))

    cur = conn.execute(
        """
        DELETE FROM movies
        WHERE active=0 AND last_seen IS NOT NULL AND last_seen < ?
        """,
        (inactive_cutoff,),
    )
    deleted_movies = max(0, int(cur.rowcount or 0))

    history_deleted = {}
    for table in ("movie_id_changes", "series_id_changes", "episode_id_changes"):
        cur = conn.execute(
            f"DELETE FROM {table} WHERE detected_at < ?",
            (identity_cutoff,),
        )
        history_deleted[table] = max(0, int(cur.rowcount or 0))

    # Laisse SQLite mettre à jour ses statistiques sans coût important.
    try:
        conn.execute("PRAGMA optimize")
    except Exception:
        pass

    set_meta(conn, "db_maintenance_last_run", now.isoformat())
    set_meta(conn, "db_maintenance_inactive_days", INACTIVE_ITEM_RETENTION_DAYS)
    set_meta(conn, "db_maintenance_identity_days", IDENTITY_HISTORY_RETENTION_DAYS)
    set_meta(conn, "db_maintenance_deleted_movies", deleted_movies)
    set_meta(conn, "db_maintenance_deleted_series", deleted_series)
    set_meta(conn, "db_maintenance_deleted_episodes", deleted_episodes)
    set_meta(conn, "db_maintenance_deleted_orphans", deleted_orphans)
    set_meta(conn, "db_maintenance_deleted_movie_id_changes", history_deleted["movie_id_changes"])
    set_meta(conn, "db_maintenance_deleted_series_id_changes", history_deleted["series_id_changes"])
    set_meta(conn, "db_maintenance_deleted_episode_id_changes", history_deleted["episode_id_changes"])
    conn.commit()

    before = sqlite_space_stats(conn)
    vacuumed = False
    vacuum_error = ""
    if db_vacuum_due(conn, before, now):
        try:
            # VACUUM exige d'être hors transaction. Le LOCK applicatif du scan
            # empêche les opérations longues concurrentes; en cas de verrou tiers,
            # on reporte simplement au prochain entretien.
            conn.execute("VACUUM")
            vacuumed = True
            set_meta(conn, "db_vacuum_last_run", iso_now())
            set_meta(conn, "db_vacuum_last_error", "")
            conn.commit()
        except Exception as exc:
            vacuum_error = safe_text(exc)[:300]
            set_meta(conn, "db_vacuum_last_error", vacuum_error)
            conn.commit()

    after = sqlite_space_stats(conn)
    set_meta(conn, "db_maintenance_free_bytes", after["free_bytes"])
    set_meta(conn, "db_maintenance_free_ratio", f"{after['free_ratio']:.6f}")
    set_meta(conn, "db_maintenance_vacuumed", "1" if vacuumed else "0")
    conn.commit()

    total_deleted = (
        deleted_movies + deleted_series + deleted_episodes
        + sum(history_deleted.values())
    )
    print(
        f"[OK] Entretien DB: {deleted_movies} film(s), {deleted_series} série(s), "
        f"{deleted_episodes} épisode(s), {sum(history_deleted.values())} historique(s) "
        f"supprimé(s); libre {after['free_bytes'] / 1024 / 1024:.1f} MB "
        f"({after['free_ratio'] * 100:.1f}%); VACUUM={'oui' if vacuumed else 'non'}."
        , flush=True
    )
    if vacuum_error:
        print(f"[WARN] VACUUM reporté : {vacuum_error}", flush=True)

    return {
        "deleted": total_deleted,
        "deleted_movies": deleted_movies,
        "deleted_series": deleted_series,
        "deleted_episodes": deleted_episodes,
        "deleted_orphans": deleted_orphans,
        "history_deleted": history_deleted,
        "vacuumed": vacuumed,
        "free_bytes": after["free_bytes"],
        "free_ratio": after["free_ratio"],
    }

def api(action=None, **params):
    q = {"username": CFG["username"], "password": CFG["password"]}
    if action:
        q["action"] = action
    q.update({k: v for k, v in params.items() if v is not None})

    url = CFG["provider_url"] + "/player_api.php?" + urlencode(q)
    req = Request(url, headers={
        "User-Agent": CFG["user_agent"],
        "Accept": "application/json",
    })

    last_exc = None
    for attempt in range(3):
        try:
            with urlopen(req, timeout=float(CFG["request_timeout_seconds"])) as r:
                return json.loads(r.read().decode("utf-8", errors="replace"))
        except Exception as e:
            last_exc = e
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"Erreur API Xtream ({action or 'login'}): {last_exc}")

def sync_available_categories(conn, kind, categories, now):
    """Mémorise le catalogue de catégories pour le menu de réglages.

    Une réponse vide au démarrage (réseau/API pas encore prêt) ne doit jamais
    désactiver le dernier catalogue connu ni faire disparaître les préférences.
    """
    categories = categories if isinstance(categories, list) else []
    valid_categories = [
        cat for cat in categories
        if isinstance(cat, dict)
        and safe_text(cat.get("category_id")).strip()
        and safe_text(cat.get("category_name")).strip()
    ]
    if not valid_categories:
        print(
            f"[WARN] Catalogue catégories {kind} vide/non exploitable : "
            "dernier état connu conservé.",
            flush=True
        )
        return False

    conn.execute("UPDATE available_categories SET active=0 WHERE kind=?", (kind,))

    for cat in valid_categories:
        name = safe_text(cat.get("category_name")).strip()
        cid = safe_text(cat.get("category_id")).strip()
        if not cid or not name:
            continue

        code = detect_country(name)
        conn.execute("""
            INSERT INTO available_categories(
                kind,category_id,name,country_code,first_seen,last_seen,active
            ) VALUES(?,?,?,?,?,?,1)
            ON CONFLICT(kind,category_id) DO UPDATE SET
                name=excluded.name,
                country_code=excluded.country_code,
                last_seen=excluded.last_seen,
                active=1
        """, (kind, cid, name, code, now, now))

        country_row = conn.execute(
            "SELECT enabled FROM country_preferences WHERE country_code=?", (code,)
        ).fetchone()
        if country_row is None:
            # Aucun pays n'est imposé par défaut. Une nouvelle installation
            # découvre d'abord le catalogue, puis l'utilisateur choisit les pays
            # à surveiller dans l'interface. Un nouveau pays détecté plus tard
            # reste lui aussi désactivé jusqu'à sélection explicite.
            country_enabled = 0
            conn.execute("""
                INSERT INTO country_preferences(country_code,enabled,updated_at)
                VALUES(?,?,?)
            """, (code, country_enabled, now))
        else:
            country_enabled = int(country_row["enabled"])

        pref = conn.execute("""
            SELECT enabled FROM category_preferences
            WHERE kind=? AND category_id=?
        """, (kind, cid)).fetchone()
        if pref is None:
            # Dans un pays déjà surveillé, une nouvelle catégorie est activée
            # automatiquement. Il n'existe plus d'exception française codée en dur.
            enabled = 1 if country_enabled else 0
            # Si le fournisseur fait apparaître une nouvelle catégorie alors que
            # le watcher possède déjà une baseline, son contenu existant devient
            # d'abord une référence. Cela évite des milliers de faux "nouveaux".
            baseline_pending = 1 if (enabled and get_meta(conn, "baseline_complete", "0") == "1") else 0
            conn.execute("""
                INSERT INTO category_preferences(
                    kind,category_id,enabled,updated_at,baseline_pending
                ) VALUES(?,?,?,?,?)
            """, (kind, cid, enabled, now, baseline_pending))

    return True


def last_known_available_categories(conn, kind):
    """Reconstruit le dernier catalogue fiable connu depuis SQLite.

    Cas important après un ancien démarrage défaillant : une version précédente
    pouvait avoir passé toutes les catégories à active=0 avant de recevoir une
    réponse fournisseur vide. Si aucune catégorie active ne subsiste, on restaure
    le dernier snapshot complet grâce au last_seen le plus récent.
    """
    rows = conn.execute(
        "SELECT category_id,name FROM available_categories WHERE kind=? AND active=1 ORDER BY category_id",
        (kind,)
    ).fetchall()
    if rows:
        return [
            {"category_id": safe_text(r["category_id"]), "category_name": safe_text(r["name"])}
            for r in rows
        ]

    snapshot = conn.execute(
        "SELECT MAX(last_seen) AS last_seen FROM available_categories WHERE kind=?",
        (kind,)
    ).fetchone()
    last_seen = safe_text(snapshot["last_seen"]) if snapshot else ""
    if not last_seen:
        return []

    rows = conn.execute(
        """
        SELECT category_id,name
        FROM available_categories
        WHERE kind=? AND last_seen=?
        ORDER BY category_id
        """,
        (kind, last_seen)
    ).fetchall()
    if not rows:
        return []

    # Réactive uniquement les lignes du dernier snapshot connu. Les catégories
    # plus anciennes (déjà disparues avant ce snapshot) restent inactives.
    conn.execute("UPDATE available_categories SET active=0 WHERE kind=?", (kind,))
    conn.execute(
        "UPDATE available_categories SET active=1 WHERE kind=? AND last_seen=?",
        (kind, last_seen)
    )
    print(
        f"[WARN] Catalogue {kind} restauré depuis le dernier snapshot SQLite "
        f"({len(rows)} catégorie(s), {last_seen}).",
        flush=True
    )
    return [
        {"category_id": safe_text(r["category_id"]), "category_name": safe_text(r["name"])}
        for r in rows
    ]


def selected_category_map(conn, kind, categories):
    country_enabled = {
        r["country_code"]: int(r["enabled"]) == 1
        for r in conn.execute("SELECT country_code,enabled FROM country_preferences")
    }
    category_enabled = {
        safe_text(r["category_id"]): int(r["enabled"]) == 1
        for r in conn.execute(
            "SELECT category_id,enabled FROM category_preferences WHERE kind=?", (kind,)
        )
    }
    names = {}
    for cat in categories or []:
        name = safe_text(cat.get("category_name")).strip()
        cid = safe_text(cat.get("category_id")).strip()
        if not cid or not name:
            continue
        code = detect_country(name)
        if country_enabled.get(code, False) and category_enabled.get(cid, False):
            names[cid] = name
    return names


def current_enabled_category_names(conn):
    out = {"vod": set(), "series": set()}
    for row in conn.execute("""
        SELECT a.kind,a.name
        FROM available_categories a
        JOIN country_preferences cp
          ON cp.country_code=a.country_code AND cp.enabled=1
        JOIN category_preferences p
          ON p.kind=a.kind AND p.category_id=a.category_id AND p.enabled=1
        WHERE a.active=1
    """):
        out.setdefault(row["kind"], set()).add(normalize_category_name(row["name"]))
    return out


def enabled_country_summary(conn, lang=None):
    lang = normalize_ui_language(lang or get_ui_language(conn))
    rows = conn.execute("""
        SELECT country_code FROM country_preferences
        WHERE enabled=1 ORDER BY country_code
    """).fetchall()
    codes = [safe_text(r["country_code"]) for r in rows]
    labels = [country_label(c, lang) for c in codes]
    return codes, labels


def settings_ui_summary(conn):
    """Résumé léger renvoyé après un Enregistrer AJAX des paramètres."""
    lang = get_ui_language(conn)
    _, labels = enabled_country_summary(conn, lang)
    rows = conn.execute("""
        SELECT a.kind,
               COALESCE(p.enabled,0) AS category_enabled,
               COALESCE(cp.enabled,0) AS country_enabled
        FROM available_categories a
        LEFT JOIN category_preferences p
          ON p.kind=a.kind AND p.category_id=a.category_id
        LEFT JOIN country_preferences cp
          ON cp.country_code=a.country_code
        WHERE a.active=1
    """).fetchall()
    vod_count = sum(
        1 for r in rows
        if safe_text(r["kind"]) == "vod"
        and int(r["category_enabled"]) == 1
        and int(r["country_enabled"]) == 1
    )
    series_count = sum(
        1 for r in rows
        if safe_text(r["kind"]) == "series"
        and int(r["category_enabled"]) == 1
        and int(r["country_enabled"]) == 1
    )
    return {
        "countries": labels,
        "country_display": ", ".join(labels) if labels else ui_text(lang, "Aucun pays", "No country"),
        "ui_language": lang,
        "vod_categories": vod_count,
        "series_categories": series_count,
        "backup_settings": get_backup_settings(conn),
        "scan_settings": get_scan_settings(conn),
        "email_enabled": get_email_settings(conn).get("enabled", False),
    }


def effective_enabled_categories(conn):
    """Retourne les (kind, category_id) réellement surveillés à cet instant."""
    return {
        (safe_text(r["kind"]), safe_text(r["category_id"]))
        for r in conn.execute("""
            SELECT a.kind,a.category_id
            FROM available_categories a
            JOIN country_preferences cp
              ON cp.country_code=a.country_code AND cp.enabled=1
            JOIN category_preferences p
              ON p.kind=a.kind AND p.category_id=a.category_id AND p.enabled=1
            WHERE a.active=1
        """)
    }


def pending_baseline_category_ids(conn, kind):
    return {
        safe_text(r["category_id"])
        for r in conn.execute("""
            SELECT a.category_id
            FROM available_categories a
            JOIN country_preferences cp
              ON cp.country_code=a.country_code AND cp.enabled=1
            JOIN category_preferences p
              ON p.kind=a.kind AND p.category_id=a.category_id AND p.enabled=1
            WHERE a.kind=? AND a.active=1 AND p.baseline_pending=1
        """, (kind,))
    }


def clear_pending_category_baselines(conn, kind, category_ids):
    ids = {safe_text(x) for x in category_ids if safe_text(x)}
    if not ids:
        return
    conn.executemany("""
        UPDATE category_preferences
        SET baseline_pending=0
        WHERE kind=? AND category_id=?
    """, [(kind, cid) for cid in ids])


def pending_country_baseline_resets(conn):
    """Pays en attente d'un premier scan de reconstruction réussi."""
    prefix = "country_baseline_reset_pending:"
    return {
        safe_text(row["key"])[len(prefix):]
        for row in conn.execute("SELECT key FROM meta WHERE key LIKE ?", (prefix + "%",))
        if safe_text(row["key"])[len(prefix):]
    }


def purge_country_reference_for_scan(conn, country_codes, vod_all, series_all):
    """Purge l'ancien état du pays avant le premier scan de reconstruction.

    La ligne d'un élément partagé doit être préservée lorsqu'il est encore
    rattaché à un autre pays. On s'appuie sur les category_ids actuels fournis
    par le panel ; les lignes dont la catégorie principale est étrangère ne
    sont jamais effacées pour un reset du pays demandé.
    """
    codes = set(country_codes)
    if not codes:
        return {"movies": 0, "series": 0, "episodes": 0}

    categories = {
        (safe_text(r["kind"]), safe_text(r["category_id"])): safe_text(r["country_code"])
        for r in conn.execute("SELECT kind,category_id,country_code FROM available_categories")
    }
    # Construire les relations actuelles AVANT de supprimer quoi que ce soit.
    # Les items d'autres pays sont disponibles lorsque la requête fournisseur
    # renvoie le catalogue global, sinon on reste conservateur.
    shared_elsewhere = {"vod": set(), "series": set()}
    for kind, items, id_key in (
        ("vod", vod_all, "stream_id"),
        ("series", series_all, "series_id"),
    ):
        for item in items:
            if not isinstance(item, dict):
                continue
            item_id = safe_text(item.get(id_key) or item.get("id"))
            if not item_id:
                continue
            item_countries = {
                categories.get((kind, cid), "OTHER")
                for cid in item_category_ids(item)
            }
            if any(code not in codes and code != "OTHER" for code in item_countries):
                shared_elsewhere[kind].add(item_id)

    counts = {"movies": 0, "series": 0, "episodes": 0}
    # Une référence d'un autre pays peut partager le même ID. La série
    # partagée ne doit pas voir son cache d'épisodes effacé plus loin.
    protected_shared = {"vod": set(shared_elsewhere["vod"]),
                        "series": set(shared_elsewhere["series"])}
    for table, kind in (("movies", "vod"), ("series", "series")):
        for row in conn.execute(f"SELECT id,category FROM {table}").fetchall():
            item_id = safe_text(row["id"])
            if detect_country(row["category"]) not in codes:
                continue
            if item_id in shared_elsewhere[kind]:
                # Une association avec un autre pays existe réellement.
                # Sa référence doit rester intacte.
                continue
            if table == "series":
                counts["episodes"] += conn.execute(
                    "SELECT COUNT(*) FROM episodes WHERE series_id=?", (item_id,)
                ).fetchone()[0]
                conn.execute("DELETE FROM episodes WHERE series_id=?", (item_id,))
                conn.execute("DELETE FROM series_id_changes WHERE old_id=? OR new_id=?", (item_id, item_id))
                conn.execute("DELETE FROM episode_id_changes WHERE series_id=?", (item_id,))
            else:
                conn.execute("DELETE FROM movie_id_changes WHERE old_id=? OR new_id=?", (item_id, item_id))
            conn.execute("DELETE FROM tmdb_synopsis_cache WHERE content_kind IN (?,?) AND item_id=?",
                         (("movie" if table == "movies" else "series"), table, item_id))
            conn.execute(f"DELETE FROM {table} WHERE id=?", (item_id,))
            counts[table] += 1

    # Les catégories historiques du pays sont elles aussi une référence.
    # Ne pas supprimer les préférences et leurs cases cochées.
    for row in conn.execute("SELECT kind,category_id FROM available_categories WHERE country_code IN (" +
                            ",".join("?" for _ in codes) + ")", tuple(codes)).fetchall():
        conn.execute("DELETE FROM categories WHERE kind=? AND category_id=?",
                     (row["kind"], row["category_id"]))
    return counts, protected_shared


# Protection independante de la restauration de fichier. La copie inclut
# le WAL, mais n'est jamais publiee dans la liste des sauvegardes utilisateur.
BASELINE_GUARD_PATH = BASE / ".recreation-reference-retour-arriere.sqlite3"
BASELINE_GUARD_TMP = BASE / ".recreation-reference-retour-arriere.tmp"
BASELINE_JOURNAL_PATH = BASE / ".recreation-reference-transaction.json"
BASELINE_JOURNAL_TMP = BASE / ".recreation-reference-transaction.tmp"


def baseline_guard_state():
    if not BASELINE_JOURNAL_PATH.exists():
        if BASELINE_GUARD_PATH.exists():
            raise RuntimeError("Protection de reference presente sans journal : intervention requise")
        return None
    state = json.loads(BASELINE_JOURNAL_PATH.read_text(encoding="utf-8"))
    if (not isinstance(state, dict) or
            not isinstance(state.get("country"), str) or
            not isinstance(state.get("token"), str)):
        raise RuntimeError("Journal de reference invalide : intervention requise")
    return state


def write_baseline_guard_state(state):
    with open(BASELINE_JOURNAL_TMP, "w", encoding="utf-8") as target:
        json.dump(state, target)
        target.flush()
        os.fsync(target.fileno())
    os.replace(BASELINE_JOURNAL_TMP, BASELINE_JOURNAL_PATH)
    directory_fd = os.open(BASE, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def remove_baseline_guard():
    # Journal supprime en DERNIER : tant que le journal existe, la protection
    # n'est jamais consideree comme une operation anterieure oubliee.
    BASELINE_GUARD_PATH.unlink(missing_ok=True)
    BASELINE_JOURNAL_PATH.unlink(missing_ok=True)


def baseline_integrity_is_broken():
    """Ne signale une corruption qu'apres preuve SQLite, jamais sur une erreur reseau.

    La lecture est non destructive ; une erreur de verrouillage ou d'E/S est
    propagee et NE justifie pas le remplacement de toute la base.
    """
    try:
        with closing(sqlite3.connect(DB_PATH.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as conn:
            return conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
    except sqlite3.DatabaseError as exc:
        # SQLITE_CORRUPT=11 et SQLITE_NOTADB=26 sont des preuves de corruption.
        if getattr(exc, "sqlite_errorcode", None) in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
            return True
        raise


def recover_corrupt_country_baseline():
    """Retour arriere de dernier recours, UNIQUEMENT au demarrage sans workers.

    La base complete est restauree, donc des changements posterieurs au reset
    peuvent etre perdus. Ce risque est reserve a une corruption demontree.
    Le journal et la copie originale survivent a tout echec de recuperation.
    """
    state = baseline_guard_state()
    if state is None:
        return False
    if not baseline_integrity_is_broken():
        return False

    verify_sqlite_restore_file(BASELINE_GUARD_PATH)
    print(f"[ALERTE] Corruption SQLite confirmee pendant la reference {state['country']} ; "
          "retour a la copie technique d'avant operation.", flush=True)

    # Aucune connexion/worker applicatif n'existe a ce stade de demarrage.
    # Tenter la consolidation avant de remplacer les fichiers WAL/SHM.
    try:
        with closing(sqlite3.connect(DB_PATH, timeout=30)) as conn:
            busy, _, _ = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if busy:
                raise RuntimeError("WAL occupe ; retour arriere reporte")
            mode = conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
            if safe_text(mode).lower() != "delete":
                raise RuntimeError("WAL non referme ; retour arriere reporte")
    except sqlite3.DatabaseError as exc:
        if getattr(exc, "sqlite_errorcode", None) not in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
            raise
        # WAL de la base corrompue abandonne seulement apres preuve de corruption.

    BASELINE_GUARD_TMP.unlink(missing_ok=True)
    try:
        with open(BASELINE_GUARD_PATH, "rb") as source, open(BASELINE_GUARD_TMP, "wb") as target:
            shutil.copyfileobj(source, target, 1024 * 1024)
            target.flush()
            os.fsync(target.fileno())
        verify_sqlite_restore_file(BASELINE_GUARD_TMP)
        for suffix in ("-wal", "-shm"):
            Path(str(DB_PATH) + suffix).unlink(missing_ok=True)
        os.replace(BASELINE_GUARD_TMP, DB_PATH)
        directory_fd = os.open(BASE, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        verify_sqlite_restore_file(DB_PATH)
        # Ne retirer la protection qu'APRES verification de la base recuperee.
        remove_baseline_guard()
    finally:
        BASELINE_GUARD_TMP.unlink(missing_ok=True)

    print("[ALERTE] Ancienne base recuperee apres corruption de reference ; "
          "verifier les changements depuis la demande.", flush=True)
    return True


def protect_country_baseline(conn, country):
    """Photo SQLite coherente AVANT toute suppression d'evenements."""
    if baseline_guard_state() is not None:
        raise ValueError("Une recreation de reference est deja en cours ; attendre son scan")
    if pending_country_baseline_resets(conn):
        raise ValueError("Une recreation precedente attend encore son premier scan")
    if RESTORE_PENDING.is_set() or RESTORE_PENDING_PATH.exists() or RESTORE_JOURNAL_PATH.exists():
        raise ValueError("Une restauration est deja en cours")
    token = f"{country}:{iso_now()}"
    BASELINE_GUARD_TMP.unlink(missing_ok=True)
    try:
        with BACKUP_LOCK:
            with closing(sqlite3.connect(DB_PATH, timeout=30)) as source:
                with closing(sqlite3.connect(BASELINE_GUARD_TMP, timeout=30)) as target:
                    source.backup(target)
            verify_sqlite_restore_file(BASELINE_GUARD_TMP)
            os.replace(BASELINE_GUARD_TMP, BASELINE_GUARD_PATH)
            write_baseline_guard_state({"country": country, "token": token})
    except Exception:
        BASELINE_GUARD_TMP.unlink(missing_ok=True)
        # Si le journal a ete publie, conserver la photo pour diagnostic.
        if not BASELINE_JOURNAL_PATH.exists():
            BASELINE_GUARD_PATH.unlink(missing_ok=True)
        raise
    return token


def finish_country_baseline_guard(conn):
    """Ne libere la protection que si le scan a valide cette operation."""
    state = baseline_guard_state()
    if state is None:
        return False
    country = state["country"]
    if country in pending_country_baseline_resets(conn):
        return False
    completed = get_meta(conn, f"country_baseline_reset_completed:{country}", "")
    if completed != state["token"]:
        # Le reset est commite d'un seul bloc. Sans marqueur "pending"
        # ni "completed" correspondant, le processus s'est arrete avant
        # ce commit : il n'y a pas eu de suppression de reference a proteger.
        # Seule une transaction sans pending depuis ce journal est nettoyee.
        remove_baseline_guard()
        print("[INFO] Demande de reference interrompue avant validation ; protection annulee.", flush=True)
        return False
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise RuntimeError("Integrite SQLite incorrecte apres reconstruction")
    # Un marqueur coherent a ete commite apres le premier scan reussi.
    remove_baseline_guard()
    print(f"[OK] Reference {country} reconstruite ; protection temporaire supprimee.", flush=True)
    return True


def reset_country_baseline(conn, country_code):
    """Prépare la reconstruction des catégories d'un pays, même désactivées.

    Les préférences de surveillance sont conservées. Ce marquage n'efface pas
    encore les anciens films/séries : leur purge exige un traitement des IDs
    partagés entre plusieurs pays (à réaliser séparément).
    """
    code = safe_text(country_code).strip().upper()
    if not code:
        return {"categories": 0, "events_deleted": 0}

    rows = conn.execute("""
        SELECT a.kind,a.category_id,a.name
        FROM available_categories a
        WHERE a.country_code=?
    """, (code,)).fetchall()

    # La protection existe avant les premieres DELETE. La connexion appelante
    # n'a encore effectue aucune ecriture dans cette requete HTTP.
    protect_country_baseline(conn, code)
    now = iso_now()
    # Le reset concerne TOUTES les catégories du pays. Le marqueur pays
    # subsiste même si une catégorie est actuellement désactivée.
    # La purge des lignes s'effectue au premier scan réussi, lorsque les
    # associations multi-catégories du fournisseur sont connues.
    set_meta(conn, f"country_baseline_reset_pending:{code}", now)
    conn.executemany("""
        UPDATE category_preferences
        SET baseline_pending=1, updated_at=?
        WHERE kind=? AND category_id=?
    """, [
        (now, safe_text(r["kind"]), safe_text(r["category_id"]))
        for r in rows
    ])

    # Nettoie tous les événements déjà mémorisés pour cette zone, y compris
    # ceux d'une catégorie qui a été surveillée auparavant mais qui ne l'est
    # plus aujourd'hui. C'est important lors d'une recréation manuelle de la
    # référence : l'historique de la zone doit repartir proprement.
    #
    # On privilégie la détection du préfixe pays/zone directement dans la
    # catégorie de l'événement (ex. |IT|, [IT], IT -). Pour les événements de
    # catégorie/renommage où ce champ peut être vide, on vérifie aussi le titre
    # et les deux côtés éventuels du sous-titre.
    event_rows = conn.execute("SELECT event_key,category,title,subtitle FROM events").fetchall()
    event_keys = []
    for e in event_rows:
        candidates = [safe_text(e["category"]), safe_text(e["title"])]
        candidates.extend(safe_text(e["subtitle"]).split("→"))
        if any(detect_country(x) == code for x in candidates if safe_text(x).strip()):
            event_keys.append(safe_text(e["event_key"]))

    if event_keys:
        conn.executemany("DELETE FROM email_digest_queue WHERE event_key=?", [(k,) for k in event_keys])
        conn.executemany("DELETE FROM events WHERE event_key=?", [(k,) for k in event_keys])

    set_meta(conn, "last_manual_baseline_country", code)
    set_meta(conn, "last_manual_baseline_requested_at", now)
    # Ne pas effacer ce marqueur lorsqu'un ancien scan avait deja reussi.
    set_meta(conn, f"country_baseline_reset_completed:{code}", "")
    conn.commit()
    return {"categories": len(rows), "events_deleted": len(event_keys)}


def save_category_settings(conn, form):
    now = iso_now()
    _, scan_schedule_changed = save_scan_settings(conn, form)
    _, email_schedule_changed = save_email_settings(conn, form)
    selected_countries = set(form.get("countries", []))
    selected_vod = set(form.get("vod_categories", []))
    selected_series = set(form.get("series_categories", []))

    before_enabled = effective_enabled_categories(conn)

    active_category_count = conn.execute(
        "SELECT COUNT(*) AS n FROM available_categories WHERE active=1"
    ).fetchone()["n"]

    if int(active_category_count) > 0:
        for row in conn.execute("SELECT DISTINCT country_code FROM available_categories WHERE active=1"):
            code = safe_text(row["country_code"])
            conn.execute("""
                INSERT INTO country_preferences(country_code,enabled,updated_at)
                VALUES(?,?,?)
                ON CONFLICT(country_code) DO UPDATE SET
                    enabled=excluded.enabled, updated_at=excluded.updated_at
            """, (code, 1 if code in selected_countries else 0, now))

        for row in conn.execute("SELECT kind,category_id FROM available_categories WHERE active=1"):
            kind = safe_text(row["kind"])
            cid = safe_text(row["category_id"])
            selected = selected_vod if kind == "vod" else selected_series
            conn.execute("""
                INSERT INTO category_preferences(kind,category_id,enabled,updated_at)
                VALUES(?,?,?,?)
                ON CONFLICT(kind,category_id) DO UPDATE SET
                    enabled=excluded.enabled, updated_at=excluded.updated_at
            """, (kind, cid, 1 if cid in selected else 0, now))
    else:
        print(
            "[WARN] Enregistrement Paramètres sans catalogue actif : "
            "sélections pays/catégories existantes conservées.",
            flush=True
        )

    # Compare l'état réellement surveillé avant/après Enregistrer. Une transition
    # désactivé -> activé reçoit une baseline au prochain scan. Une catégorie
    # désactivée perd son éventuel marqueur en attente.
    after_enabled = effective_enabled_categories(conn)
    newly_enabled = after_enabled - before_enabled

    conn.execute("UPDATE category_preferences SET baseline_pending=0 WHERE enabled=0")
    for kind, cid in newly_enabled:
        conn.execute("""
            UPDATE category_preferences
            SET baseline_pending=1
            WHERE kind=? AND category_id=?
        """, (kind, cid))

    conn.commit()
    # Réveiller le scheduler uniquement APRES le commit garantit qu'il relit
    # la nouvelle périodicité et non l'ancienne valeur encore visible avant
    # validation de la transaction.
    if scan_schedule_changed:
        SCAN_WAKE.set()
    if email_schedule_changed:
        EMAIL_WAKE.set()



# Normalisation multi-fournisseurs des affiches
def poster_url_from_item(item, kind="movie"):
    """Extrait une URL facultative sans effectuer de requête réseau."""
    if not isinstance(item, dict):
        return ""

    if kind == "series":
        fields = (
            "cover_big", "cover", "poster",
            "stream_icon", "movie_image", "image"
        )
    else:
        fields = (
            "stream_icon", "movie_image", "cover_big",
            "cover", "poster", "image"
        )

    for field in fields:
        value = item.get(field)

        if not isinstance(value, str):
            continue

        value = value.strip()
        if not value or len(value) > 2048:
            continue

        if any(ch.isspace() for ch in value):
            continue

        try:
            parsed = urlparse(value)
            if (
                parsed.scheme in ("http", "https")
                and parsed.hostname
                and parsed.username is None
                and parsed.password is None
            ):
                return value
        except ValueError:
            continue

    return ""


def item_category_ids(item):
    out = set()
    cid = item.get("category_id")
    if cid is not None:
        out.add(safe_text(cid))
    cids = item.get("category_ids")
    if isinstance(cids, list):
        out.update(safe_text(x) for x in cids)
    elif cids not in (None, ""):
        out.add(safe_text(cids))
    return out


def selected_item_category_ids(item, category_map):
    return item_category_ids(item) & set(category_map.keys())


def item_is_activation_baseline(item, category_map, pending_category_ids):
    """Vrai si l'élément n'arrive que via des catégories tout juste activées."""
    matched = selected_item_category_ids(item, category_map)
    return bool(matched) and matched.issubset(set(pending_category_ids))


def fetch_items_global_or_by_category(action, category_map):
    try:
        data = api(action)
        if isinstance(data, list) and (data or not category_map):
            return data
    except Exception:
        pass

    merged = {}
    for cid in category_map:
        data = api(action, category_id=cid)
        if isinstance(data, list):
            for item in data:
                if not isinstance(item, dict):
                    continue
                iid = safe_text(item.get("stream_id") or item.get("series_id") or item.get("id"))
                if not iid:
                    continue
                category_ids = item_category_ids(item) | {safe_text(cid)}
                if iid in merged:
                    category_ids |= item_category_ids(merged[iid])
                normalized = dict(item)
                normalized["category_ids"] = sorted(category_ids)
                merged[iid] = normalized
        time.sleep(0.15)
    return list(merged.values())

def category_name_for(item, category_map):
    for cid in item_category_ids(item):
        if cid in category_map:
            return category_map[cid]
    return ""

def add_event(conn, event_key, kind, item_id, title, subtitle="", category="",
              provider_added=None, detected_at=None):
    cur = conn.execute("""
        INSERT OR IGNORE INTO events(
            event_key,kind,item_id,title,subtitle,category,detected_at,provider_added
        ) VALUES(?,?,?,?,?,?,?,?)
    """, (
        event_key, kind, safe_text(item_id), safe_text(title), safe_text(subtitle),
        safe_text(category), detected_at or iso_now(),
        safe_text(provider_added) if provider_added is not None else None
    ))
    return cur.rowcount == 1

def event_key_transition(prefix, item_id):
    # Une transition (suppression/renommage) peut arriver plusieurs fois dans la vie
    # du même élément, donc la date fait partie de la clé.
    return f"{prefix}:{item_id}:{iso_now()}"

def sync_categories(conn, kind, current_map, category_baseline, now, provider_ids=None, baseline_pending_ids=None):
    present_ids = set(current_map.keys())
    baseline_pending_ids = set(baseline_pending_ids or [])
    confirm = max(1, int(CFG.get("deletion_confirmation_scans", 2)))

    for cid, name in current_map.items():
        row = conn.execute("""
            SELECT * FROM categories WHERE kind=? AND category_id=?
        """, (kind, cid)).fetchone()

        if row is None:
            conn.execute("""
                INSERT INTO categories(
                    kind,category_id,name,first_seen,last_seen,active,missing_count
                ) VALUES(?,?,?,?,?,1,0)
            """, (kind, cid, name, now, now))

            if category_baseline and cid not in baseline_pending_ids:
                label = "Nouvelle catégorie Films" if kind == "vod" else "Nouvelle catégorie Séries"
                add_event(
                    conn,
                    f"category:{kind}:{cid}",
                    f"{kind}_category",
                    cid,
                    name,
                    label,
                    name,
                    None,
                    now
                )
        else:
            old_name = safe_text(row["name"])
            was_active = int(row["active"]) == 1

            if old_name != name and was_active and cid not in baseline_pending_ids:
                label = "Catégorie Films renommée" if kind == "vod" else "Catégorie Séries renommée"
                add_event(
                    conn,
                    event_key_transition(f"{kind}_category_renamed", cid),
                    f"{kind}_category_renamed",
                    cid,
                    name,
                    f"{old_name} → {name}",
                    name,
                    None,
                    now
                )

            conn.execute("""
                UPDATE categories
                SET name=?,last_seen=?,active=1,missing_count=0
                WHERE kind=? AND category_id=?
            """, (name, now, kind, cid))

    # Suppression confirmée après N scans successifs où la catégorie a disparu.
    old_rows = conn.execute("""
        SELECT * FROM categories WHERE kind=? AND active=1
    """, (kind,)).fetchall()

    for row in old_rows:
        cid = safe_text(row["category_id"])
        if cid in present_ids:
            continue

        if provider_ids is not None and cid in provider_ids:
            conn.execute("""
                UPDATE categories SET active=0,missing_count=0
                WHERE kind=? AND category_id=?
            """, (kind, cid))
            continue

        new_missing = int(row["missing_count"]) + 1
        if new_missing >= confirm:
            label = "Catégorie Films supprimée" if kind == "vod" else "Catégorie Séries supprimée"
            add_event(
                conn,
                event_key_transition(f"{kind}_category_removed", cid),
                f"{kind}_category_removed",
                cid,
                row["name"],
                label,
                row["name"],
                None,
                now
            )
            conn.execute("""
                UPDATE categories SET active=0,missing_count=? WHERE kind=? AND category_id=?
            """, (new_missing, kind, cid))
        else:
            conn.execute("""
                UPDATE categories SET missing_count=? WHERE kind=? AND category_id=?
            """, (new_missing, kind, cid))

def sync_missing_items(conn, table, current_ids, now, kind, monitored_categories=None):
    confirm = max(1, int(CFG.get("deletion_confirmation_scans", 2)))
    rows = conn.execute(f"SELECT * FROM {table} WHERE active=1").fetchall()

    monitored_norm = None
    if monitored_categories is not None:
        monitored_norm = {normalize_category_name(x) for x in monitored_categories}

    for row in rows:
        iid = safe_text(row["id"])
        if iid in current_ids:
            continue
        if monitored_norm is not None and normalize_category_name(row["category"]) not in monitored_norm:
            continue

        new_missing = int(row["missing_count"]) + 1
        if new_missing >= confirm:
            if kind == "movie":
                event_kind = "movie_removed"
                subtitle = "Film supprimé du catalogue fournisseur"
            else:
                event_kind = "series_removed"
                subtitle = "Série supprimée du catalogue fournisseur"

            add_event(
                conn,
                event_key_transition(event_kind, iid),
                event_kind,
                iid,
                row["name"],
                subtitle,
                row["category"],
                None,
                now
            )
            conn.execute(
                f"UPDATE {table} SET active=0,missing_count=? WHERE id=?",
                (new_missing, iid)
            )
        else:
            conn.execute(
                f"UPDATE {table} SET missing_count=? WHERE id=?",
                (new_missing, iid)
            )

def normalize_episode_rows(series_id, info):
    rows = []
    eps = info.get("episodes") if isinstance(info, dict) else {}
    if not isinstance(eps, dict):
        return rows

    for season_key, season_eps in eps.items():
        if not isinstance(season_eps, list):
            continue

        for ep in season_eps:
            if not isinstance(ep, dict):
                continue

            season = ep.get("season")
            if season is None:
                season = season_key
            try:
                season_i = int(season)
            except Exception:
                season_i = 0

            try:
                epnum = int(ep.get("episode_num") or 0)
            except Exception:
                epnum = 0

            title = safe_text(ep.get("title"))
            eid = safe_text(ep.get("id"))
            if not eid:
                eid = f"{season_i}:{epnum}:{title}"

            added = ep.get("added")
            if added in (None, "") and isinstance(ep.get("info"), dict):
                added = ep["info"].get("added")

            rows.append({
                "series_id": safe_text(series_id),
                "episode_id": eid,
                "season": season_i,
                "episode_num": epnum,
                "title": title,
                "provider_added": safe_text(added) if added not in (None, "") else None,
            })
    return rows

def process_pending_series(conn, scan_errors=None, monitored_categories=None):
    max_fetch = int(CFG["max_series_detail_fetches_per_run"])
    rows = conn.execute("""
        SELECT * FROM series
        WHERE pending=1 AND active=1
        ORDER BY is_new DESC, COALESCE(pending_since, first_seen) ASC
    """).fetchall()

    if monitored_categories is not None:
        monitored_norm = {normalize_category_name(x) for x in monitored_categories}
        rows = [r for r in rows if normalize_category_name(r["category"]) in monitored_norm]
    rows = rows[:max_fetch]

    processed = 0

    for s in rows:
        sid = s["id"]
        try:
            info = api("get_series_info", series_id=sid)
            current_eps = normalize_episode_rows(sid, info if isinstance(info, dict) else {})
            current_ids = {e["episode_id"] for e in current_eps}

            # Episode Identity V1 : si seul l'ID fournisseur change alors que
            # SxxExx reste unique, on réassocie avant de calculer ajouts/suppressions.
            reassociate_episode_ids(conn, sid, current_eps, iso_now())

            old_rows = conn.execute("""
                SELECT * FROM episodes WHERE series_id=?
            """, (sid,)).fetchall()
            old_ids = {r["episode_id"] for r in old_rows}

            # Pour une nouvelle série, mémoriser précisément son contenu
            # initial par saison sans créer de faux événements épisodes.
            if int(s["is_new"]) and current_eps:
                initial_by_season = {}

                for episode in current_eps:
                    season_num = int(episode.get("season") or 0)
                    episode_num = int(episode.get("episode_num") or 0)

                    if season_num > 0 and episode_num > 0:
                        initial_by_season.setdefault(season_num, set()).add(episode_num)

                if initial_by_season:
                    encoded_seasons = []

                    for season_num in sorted(initial_by_season):
                        episode_csv = ",".join(
                            str(x)
                            for x in sorted(initial_by_season[season_num])
                        )
                        encoded_seasons.append(
                            f"{season_num}={episode_csv}"
                        )

                    initial_summary = (
                        "__series_initial_v2__:"
                        + ";".join(encoded_seasons)
                    )

                    conn.execute("""
                        UPDATE events
                        SET subtitle=?
                        WHERE event_key=? AND kind='series'
                    """, (
                        initial_summary,
                        f"series:{sid}",
                    ))

            # Nouveaux épisodes
            if not int(s["is_new"]):
                if old_ids:
                    new_rows = [e for e in current_eps if e["episode_id"] not in old_ids]
                else:
                    since = s["pending_since"]
                    try:
                        since_dt = datetime.fromisoformat(since) if since else None
                        if since_dt and since_dt.tzinfo is None:
                            since_dt = since_dt.replace(tzinfo=timezone.utc)
                    except Exception:
                        since_dt = None

                    new_rows = []
                    if since_dt:
                        # Petite marge pour éviter de perdre un épisode ajouté
                        # juste avant le scan précédent mais dont le changement
                        # de série n'est visible qu'au scan suivant.
                        episode_cutoff = since_dt - timedelta(minutes=10)
                        for e in current_eps:
                            added_dt = parse_epoch(e["provider_added"])
                            if added_dt and added_dt >= episode_cutoff:
                                new_rows.append(e)

                for e in new_rows:
                    code = f"S{int(e['season']):02d}E{int(e['episode_num']):02d}"
                    subtitle = code + (f" · {e['title']}" if e["title"] else "")
                    add_event(
                        conn,
                        f"episode:{sid}:{e['episode_id']}",
                        "episode",
                        sid,
                        s["name"],
                        subtitle,
                        s["category"],
                        e["provider_added"],
                    )

            # Épisodes retirés : uniquement si on avait déjà un état détaillé connu.
            if old_ids:
                for old in old_rows:
                    if old["episode_id"] not in current_ids:
                        code = f"S{int(old['season'] or 0):02d}E{int(old['episode_num'] or 0):02d}"
                        subtitle = code + (f" · {old['title']}" if old["title"] else "")
                        add_event(
                            conn,
                            event_key_transition(
                                "episode_removed",
                                f"{sid}:{old['episode_id']}"
                            ),
                            "episode_removed",
                            sid,
                            s["name"],
                            subtitle,
                            s["category"],
                            old["provider_added"],
                        )
                        conn.execute("""
                            DELETE FROM episodes
                            WHERE series_id=? AND episode_id=?
                        """, (sid, old["episode_id"]))

            # Mise à jour état courant
            for e in current_eps:
                conn.execute("""
                    INSERT INTO episodes(
                        series_id,episode_id,season,episode_num,title,provider_added
                    ) VALUES(?,?,?,?,?,?)
                    ON CONFLICT(series_id,episode_id) DO UPDATE SET
                        season=excluded.season,
                        episode_num=excluded.episode_num,
                        title=excluded.title,
                        provider_added=COALESCE(excluded.provider_added,episodes.provider_added)
                """, (
                    e["series_id"], e["episode_id"], e["season"],
                    e["episode_num"], e["title"], e["provider_added"]
                ))

            conn.execute("""
                UPDATE series SET
                    fetched_last_modified=seen_last_modified,
                    pending=0,
                    pending_since=NULL,
                    is_new=0,
                    retry_count=0
                WHERE id=?
            """, (sid,))
            conn.commit()
            processed += 1

        except Exception as e:
            conn.execute("""
                UPDATE series SET retry_count=retry_count+1 WHERE id=?
            """, (sid,))
            conn.commit()
            message = f"Détail série {sid} non récupéré : {type(e).__name__}: {e}"
            if scan_errors is not None:
                add_scan_error(scan_errors, message)
            print(f"[WARN] {message}", flush=True)

        time.sleep(float(CFG["series_fetch_delay_seconds"]))

    return processed

def sync_once():
    started = iso_now()
    scan_errors = []

    with LOCK:
        with db() as conn:
            deleted = cleanup_old_events(conn)
            conn.commit()

            if deleted:
                print(
                    f"[OK] Rétention : {deleted} ancienne(s) nouveauté(s) supprimée(s).",
                    flush=True
                )

            # Entretien léger quotidien : rétention longue des éléments techniques
            # et VACUUM uniquement si un volume significatif est réellement récupérable.
            run_db_maintenance(conn)

            baseline = get_meta(conn, "baseline_complete", "0") == "1"
            category_baseline = get_meta(conn, "category_baseline_complete", "0") == "1"
            previous_success = get_meta(conn, "last_success", started)

            try:
                vod_categories = api("get_vod_categories")
                series_categories = api("get_series_categories")
                vod_categories = vod_categories if isinstance(vod_categories, list) else []
                series_categories = series_categories if isinstance(series_categories, list) else []

                now = iso_now()
                vod_catalog_ok = sync_available_categories(conn, "vod", vod_categories, now)
                series_catalog_ok = sync_available_categories(conn, "series", series_categories, now)

                # Au démarrage d'une VM, le réseau ou le fournisseur peut répondre
                # quelques secondes trop tôt avec une liste vide. Dans ce cas, on
                # réutilise le dernier catalogue connu en base au lieu de faire
                # disparaître les pays/catégories de l'interface.
                if not vod_catalog_ok:
                    vod_categories = last_known_available_categories(conn, "vod")
                if not series_catalog_ok:
                    series_categories = last_known_available_categories(conn, "series")
                conn.commit()

                if not vod_categories and not series_categories:
                    raise RuntimeError(
                        "Catalogue VOD et Séries indisponible : aucun état précédent à réutiliser"
                    )

                selected_vod = selected_category_map(conn, "vod", vod_categories)
                selected_series = selected_category_map(conn, "series", series_categories)
                pending_vod_baselines = pending_baseline_category_ids(conn, "vod")
                pending_series_baselines = pending_baseline_category_ids(conn, "series")

                resetting_countries = pending_country_baseline_resets(conn)
                if resetting_countries:
                    fetch_vod_map = {
                        safe_text(x.get("category_id")): safe_text(x.get("category_name") or x.get("name"))
                        for x in vod_categories if safe_text(x.get("category_id"))
                    }
                    fetch_series_map = {
                        safe_text(x.get("category_id")): safe_text(x.get("category_name") or x.get("name"))
                        for x in series_categories if safe_text(x.get("category_id"))
                    }
                else:
                    fetch_vod_map = selected_vod
                    fetch_series_map = selected_series
                vod_all = fetch_items_global_or_by_category("get_vod_streams", fetch_vod_map)
                series_all = fetch_items_global_or_by_category("get_series", fetch_series_map)

                if resetting_countries:
                    if (selected_vod and not vod_all) or (selected_series and not series_all):
                        raise RuntimeError(
                            "Recréation de référence reportée : catalogue fournisseur vide ou incomplet"
                        )
                vod_items = [x for x in vod_all if item_category_ids(x) & set(selected_vod.keys())]
                series_items = [x for x in series_all if item_category_ids(x) & set(selected_series.keys())]

                if resetting_countries:
                    reset_stats, protected_shared_ids = purge_country_reference_for_scan(
                        conn, resetting_countries, vod_all, series_all
                    )
                else:
                    protected_shared_ids = {"vod": set(), "series": set()}
                if resetting_countries:
                    for kind, current in (("vod", selected_vod), ("series", selected_series)):
                        reset_ids = {
                            safe_text(r["category_id"])
                            for r in conn.execute(
                                "SELECT category_id FROM available_categories WHERE kind=? AND country_code IN (" +
                                ",".join("?" for _ in resetting_countries) + ")",
                                (kind, *sorted(resetting_countries)),
                            )
                        }
                        if kind == "vod":
                            pending_vod_baselines |= reset_ids & set(current)
                        else:
                            pending_series_baselines |= reset_ids & set(current)
                    print(f"[OK] Anciennes références purgées : {reset_stats}", flush=True)

                sync_categories(
                    conn, "vod", selected_vod, category_baseline, now,
                    provider_ids={safe_text(x.get("category_id")) for x in vod_categories},
                    baseline_pending_ids=pending_vod_baselines
                )
                sync_categories(
                    conn, "series", selected_series, category_baseline, now,
                    provider_ids={safe_text(x.get("category_id")) for x in series_categories},
                    baseline_pending_ids=pending_series_baselines
                )

                if not category_baseline:
                    set_meta(conn, "category_baseline_complete", "1")
                    set_meta(conn, "category_baseline_at", now)
                    print(
                        f"[OK] Baseline catégories créée: {len(selected_vod)} catégories Films, "
                        f"{len(selected_series)} catégories Séries.",
                        flush=True
                    )

                # Films présents
                current_movie_ids = set()
                monitored_vod_norm = {
                    normalize_category_name(x) for x in selected_vod.values()
                }
                # Important pour Movie Identity V1 : on connaît à l'avance tous
                # les IDs présents dans CE scan. Un ancien ID qui coexiste encore
                # avec le nouveau ne sera donc jamais fusionné automatiquement.
                provider_movie_ids = {
                    safe_text(x.get("stream_id") or x.get("id"))
                    for x in vod_items
                    if safe_text(x.get("stream_id") or x.get("id"))
                }

                movie_poster_updates = []
                for m in vod_items:
                    mid = safe_text(m.get("stream_id") or m.get("id"))
                    if not mid:
                        continue
                    current_movie_ids.add(mid)

                    name = safe_text(m.get("name")) or f"Film {mid}"
                    cat = category_name_for(m, selected_vod)
                    added = safe_text(m.get("added")) or None
                    identity = movie_identity_from_item(m, name)
                    activation_baseline = item_is_activation_baseline(
                        m, selected_vod, pending_vod_baselines
                    )

                    row = conn.execute("SELECT * FROM movies WHERE id=?", (mid,)).fetchone()

                    poster_url = poster_url_from_item(m, "movie")
                    if poster_url and (
                        row is None
                        or safe_text(row["poster_url"]) != poster_url
                    ):
                        movie_poster_updates.append((poster_url, mid))

                    if row is None:
                        old_row = None
                        matched_by = None

                        # On ne fait cette recherche que lorsqu'une vraie nouveauté
                        # pourrait être annoncée. Le tout premier baseline et le
                        # baseline d'une catégorie nouvellement activée restent O(n).
                        if baseline and not activation_baseline:
                            old_row, matched_by = find_movie_reassociation_candidate(
                                conn,
                                mid,
                                identity,
                                cat,
                                provider_movie_ids,
                                monitored_vod_norm,
                            )

                        if old_row is not None:
                            reassociate_movie_id(
                                conn,
                                old_row,
                                mid,
                                name,
                                cat,
                                added,
                                identity,
                                now,
                                matched_by,
                            )
                            row = conn.execute(
                                "SELECT * FROM movies WHERE id=?", (mid,)
                            ).fetchone()
                        else:
                            conn.execute("""
                                INSERT INTO movies(
                                    id,name,category,provider_added,first_seen,last_seen,
                                    active,missing_count,normalized_name,year,tmdb_id,imdb_id
                                ) VALUES(?,?,?,?,?,?,1,0,?,?,?,?)
                            """, (
                                mid, name, cat, added, now, now,
                                identity.get("normalized_name"),
                                identity.get("year"),
                                identity.get("tmdb_id"),
                                identity.get("imdb_id"),
                            ))

                            if baseline and not activation_baseline:
                                add_event(
                                    conn, f"movie:{mid}", "movie", mid,
                                    name, "", cat, added, now
                                )

                    if row is not None:
                        old_category = safe_text(row["category"])

                        # Certains fournisseurs réutilisent un même stream_id.
                        # Si un film auparavant connu dans une catégorie non
                        # surveillée apparaît maintenant dans une catégorie
                        # surveillée, il s'agit bien d'une nouveauté pour
                        # notre périmètre de surveillance.
                        enters_monitored_scope = bool(
                            old_category
                            and normalize_category_name(old_category)
                                not in monitored_vod_norm
                        )

                        if baseline and not activation_baseline and enters_monitored_scope:
                            add_event(
                                conn,
                                event_key_transition("movie", mid),
                                "movie",
                                mid,
                                name,
                                "",
                                cat,
                                added,
                                now
                            )

                        conn.execute("""
                            UPDATE movies SET
                                name=?,category=?,
                                provider_added=COALESCE(?,provider_added),
                                normalized_name=?,
                                year=COALESCE(?,year),
                                tmdb_id=COALESCE(?,tmdb_id),
                                imdb_id=COALESCE(?,imdb_id),
                                last_seen=?,active=1,missing_count=0
                            WHERE id=?
                        """, (
                            name,
                            cat,
                            added,
                            identity.get("normalized_name"),
                            identity.get("year"),
                            identity.get("tmdb_id"),
                            identity.get("imdb_id"),
                            now,
                            mid,
                        ))

                # Séries présentes
                current_series_ids = set()
                missing_lm = 0
                provider_series_ids = {
                    safe_text(x.get("series_id") or x.get("id"))
                    for x in series_items
                    if safe_text(x.get("series_id") or x.get("id"))
                }

                series_poster_updates = []
                for s in series_items:
                    sid = safe_text(s.get("series_id") or s.get("id"))
                    if not sid:
                        continue
                    current_series_ids.add(sid)

                    name = safe_text(s.get("name")) or f"Série {sid}"
                    cat = category_name_for(s, selected_series)
                    lm = safe_text(s.get("last_modified"))
                    identity = series_identity_from_item(s, name)

                    if not lm:
                        missing_lm += 1

                    row = conn.execute("SELECT * FROM series WHERE id=?", (sid,)).fetchone()

                    poster_url = poster_url_from_item(s, "series")
                    if poster_url and (
                        row is None
                        or safe_text(row["poster_url"]) != poster_url
                    ):
                        series_poster_updates.append((poster_url, sid))
                    series_reassociated = False

                    activation_baseline = item_is_activation_baseline(
                        s, selected_series, pending_series_baselines
                    )

                    if row is None:
                        old_row = None
                        matched_by = None
                        if baseline and not activation_baseline:
                            old_row, matched_by = find_series_reassociation_candidate(
                                conn,
                                sid,
                                identity,
                                cat,
                                provider_series_ids,
                            )

                        if old_row is not None and reassociate_series_id(
                            conn,
                            old_row,
                            sid,
                            name,
                            cat,
                            lm,
                            identity,
                            now,
                            matched_by,
                        ):
                            row = conn.execute(
                                "SELECT * FROM series WHERE id=?", (sid,)
                            ).fetchone()
                            series_reassociated = True
                        else:
                            # Lors de l'activation d'une catégorie déjà remplie, la série
                            # courante devient simplement l'état de référence. On ne va
                            # pas chercher tous ses épisodes historiques : au prochain
                            # vrai changement, la logique habituelle reprendra la main.
                            if activation_baseline:
                                conn.execute("""
                                    INSERT INTO series(
                                        id,name,category,seen_last_modified,fetched_last_modified,
                                        first_seen,last_seen,pending,pending_since,is_new,retry_count,
                                        active,missing_count,normalized_name,year,tmdb_id
                                    ) VALUES(?,?,?,?,?,?,?,?,?,?,0,1,0,?,?,?)
                                """, (
                                    sid, name, cat, lm, lm, now, now,
                                    0, None, 0,
                                    identity.get("normalized_name"),
                                    identity.get("year"),
                                    identity.get("tmdb_id"),
                                ))
                            else:
                                conn.execute("""
                                    INSERT INTO series(
                                        id,name,category,seen_last_modified,fetched_last_modified,
                                        first_seen,last_seen,pending,pending_since,is_new,retry_count,
                                        active,missing_count,normalized_name,year,tmdb_id
                                    ) VALUES(?,?,?,?,?,?,?,?,?,?,0,1,0,?,?,?)
                                """, (
                                    sid, name, cat, lm, None, now, now,
                                    1 if baseline else 0,
                                    previous_success if baseline else None,
                                    1 if baseline else 0,
                                    identity.get("normalized_name"),
                                    identity.get("year"),
                                    identity.get("tmdb_id"),
                                ))

                                if baseline:
                                    add_event(
                                        conn, f"series:{sid}", "series", sid,
                                        name, "", cat, s.get("added"), now
                                    )
                            continue

                    # Série déjà connue, ou réassociée ci-dessus.
                    old_lm = safe_text(row["seen_last_modified"])
                    # Une réassociation de series_id force un contrôle détaillé :
                    # le panel peut avoir renuméroté aussi les episode_id sans
                    # modifier last_modified. Episode Identity V1 absorbera ce cas.
                    changed = series_reassociated or bool(lm and old_lm and lm != old_lm)

                    if activation_baseline:
                        # Réactivation d'une catégorie déjà suivie autrefois :
                        # l'ancien détail d'épisodes ne sert plus de baseline.
                        conn.execute("DELETE FROM episodes WHERE series_id=?", (sid,))
                        conn.execute("""
                            UPDATE series SET
                                name=?,category=?,seen_last_modified=?,
                                fetched_last_modified=?,last_seen=?,pending=0,
                                pending_since=NULL,is_new=0,retry_count=0,
                                active=1,missing_count=0,
                                normalized_name=?,year=COALESCE(?,year),tmdb_id=COALESCE(?,tmdb_id)
                            WHERE id=?
                        """, (
                            name, cat, lm, lm, now,
                            identity.get("normalized_name"),identity.get("year"),
                            identity.get("tmdb_id"),sid
                        ))
                    elif int(row["is_new"]):
                        # Une vraie nouvelle série pas encore détaillée doit rester
                        # en mode baseline épisodes jusqu'à son traitement.
                        conn.execute("""
                            UPDATE series SET
                                name=?,category=?,seen_last_modified=?,last_seen=?,
                                active=1,missing_count=0,
                                normalized_name=?,year=COALESCE(?,year),tmdb_id=COALESCE(?,tmdb_id)
                            WHERE id=?
                        """, (
                            name,cat,lm or old_lm,now,
                            identity.get("normalized_name"),identity.get("year"),
                            identity.get("tmdb_id"),sid
                        ))
                    elif changed:
                        conn.execute("""
                            UPDATE series SET
                                name=?,category=?,seen_last_modified=?,last_seen=?,
                                pending=1,
                                pending_since=COALESCE(pending_since,?),
                                is_new=0,active=1,missing_count=0,
                                normalized_name=?,year=COALESCE(?,year),tmdb_id=COALESCE(?,tmdb_id)
                            WHERE id=?
                        """, (
                            name,cat,lm,now,previous_success,
                            identity.get("normalized_name"),identity.get("year"),
                            identity.get("tmdb_id"),sid
                        ))
                    else:
                        conn.execute("""
                            UPDATE series SET
                                name=?,category=?,
                                seen_last_modified=CASE
                                    WHEN seen_last_modified IS NULL OR seen_last_modified='' THEN ?
                                    ELSE seen_last_modified
                                END,
                                last_seen=?,active=1,missing_count=0,
                                normalized_name=?,year=COALESCE(?,year),tmdb_id=COALESCE(?,tmdb_id)
                            WHERE id=?
                        """, (
                            name,cat,lm,now,
                            identity.get("normalized_name"),identity.get("year"),
                            identity.get("tmdb_id"),sid
                        ))


                # Stockage des affiches pendant le scan
                # Aucune requête réseau ni écriture si l'URL est inchangée.
                if movie_poster_updates:
                    conn.executemany(
                        "UPDATE movies SET poster_url=? WHERE id=?",
                        movie_poster_updates
                    )

                if series_poster_updates:
                    conn.executemany(
                        "UPDATE series SET poster_url=? WHERE id=?",
                        series_poster_updates
                    )

                # Les catégories nouvellement activées viennent maintenant d'être
                # absorbées comme état de référence. Aux scans suivants, leurs
                # ajouts seront donc de vraies nouveautés.
                clear_pending_category_baselines(conn, "vod", pending_vod_baselines)
                clear_pending_category_baselines(conn, "series", pending_series_baselines)
                for code in resetting_countries:
                    conn.execute("DELETE FROM meta WHERE key=?", (f"country_baseline_reset_pending:{code}",))
                    state = baseline_guard_state()
                    if state and state["country"] == code:
                        # Commit atomique avec les donnees de reference recalculees.
                        set_meta(conn, f"country_baseline_reset_completed:{code}", state["token"])

                # Suppressions confirmées après N scans consécutifs. Pendant le
                # tout premier scan d'une catégorie nouvellement activée, on ne
                # compare pas avec un ancien état : cela fait partie de la baseline.
                if baseline:
                    deletion_vod_categories = [
                        name for cid, name in selected_vod.items()
                        if cid not in pending_vod_baselines
                    ]
                    deletion_series_categories = [
                        name for cid, name in selected_series.items()
                        if cid not in pending_series_baselines
                    ]
                    sync_missing_items(
                        conn, "movies", current_movie_ids, now, "movie",
                        deletion_vod_categories
                    )
                    sync_missing_items(
                        conn, "series", current_series_ids, now, "series",
                        deletion_series_categories
                    )

                conn.commit()

                set_meta(conn, "vod_category_count", len(selected_vod))
                set_meta(conn, "series_category_count", len(selected_series))
                set_meta(conn, "movie_count", len(vod_items))
                set_meta(conn, "series_count", len(series_items))
                set_meta(conn, "series_missing_last_modified", missing_lm)
                set_meta(conn, "deletion_confirmation_scans",
                         CFG.get("deletion_confirmation_scans", 2))

                if not baseline:
                    set_meta(conn, "baseline_complete", "1")
                    set_meta(conn, "baseline_at", now)
                    print(
                        f"[OK] Baseline créée: {len(vod_items)} films, "
                        f"{len(series_items)} séries, aucune ancienne entrée signalée.",
                        flush=True
                    )
                else:
                    processed = process_pending_series(conn, scan_errors, selected_series.values())
                    pending = conn.execute("""
                        SELECT COUNT(*) AS n FROM series WHERE pending=1 AND active=1
                    """).fetchone()["n"]
                    set_meta(conn, "pending_series", pending)
                    set_meta(conn, "last_detail_fetch_count", processed)

                set_meta(conn, "last_success", now)
                set_meta(conn, "last_error", "")
                register_scan_success(conn)
                set_meta(
                    conn,
                    "last_sync_duration_seconds",
                    round((utc_now() - datetime.fromisoformat(started)).total_seconds(), 2)
                )
                conn.commit()

                # Le scan ET ses commits ont reussi. Si le nettoyage echoue,
                # le journal et la copie demeurent pour une nouvelle tentative.
                try:
                    finish_country_baseline_guard(conn)
                except Exception as guard_error:
                    print(f"[ALERTE] Nettoyage protection reference differe : {guard_error}", flush=True)

                # Tous les événements réellement créés pendant CE scan.
                new_events = conn.execute("""
                    SELECT * FROM events
                    WHERE detected_at >= ?
                    ORDER BY detected_at ASC
                """, (started,)).fetchall()

                # Le scan est terminé : remplace l'état d'erreur précédent.
                # Zéro erreur => la section repasse automatiquement à 0.
                publish_watcher_errors(scan_errors)

                print(
                    f"[OK] Scan terminé: {len(vod_items)} films, {len(series_items)} séries, "
                    f"{len(selected_vod)} catégories Films, {len(selected_series)} catégories Séries, "
                    f"{len(new_events)} changement(s).",
                    flush=True
                )

            except Exception as e:
                # Une corruption attestee lors d'un scan necessite un retour
                # arriere HORS du processus (toutes les connexions fermees).
                # Jamais pour une erreur de reseau ou un simple scan incomplet.
                if isinstance(e, sqlite3.DatabaseError) and baseline_guard_state() is not None:
                    try:
                        corrupted = baseline_integrity_is_broken()
                    except Exception as check_error:
                        corrupted = False
                        print(f"[ALERTE] Controle corruption non concluant : {check_error}", flush=True)
                    if corrupted:
                        print("[ALERTE] Corruption de reference detectee ; "
                              "redemarrage du processus pour recuperation hors ligne.", flush=True)
                        os._exit(1)
                message = f"{type(e).__name__}: {e}"
                add_scan_error(scan_errors, message)
                publish_watcher_errors(scan_errors)
                set_meta(conn, "last_error", sanitize_watcher_error(message))
                set_meta(conn, "last_error_at", iso_now())
                conn.commit()
                print("[ERROR] " + traceback.format_exc(), flush=True)
                threading.Thread(
                    target=register_scan_failure, args=(message,), daemon=True
                ).start()
                return

    # Hors verrou DB : l'envoi email ne bloque pas les opérations SQLite.
    queue_email_notifications(new_events)

def fmt_dt(value):
    if not value:
        return "—"
    try:
        d = datetime.fromisoformat(value)
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.astimezone(TZ).strftime("%d/%m/%Y %H:%M")
    except Exception:
        return safe_text(value)

def clean_display_title(title):
    if not title:
        return ""
    return re.sub(r"^\|[A-Za-z]{2}\|\s*", "", safe_text(title))

def fmt_dt_short(value):
    if not value:
        return "—"
    try:
        d = datetime.fromisoformat(value)
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.astimezone(TZ).strftime("%d/%m %H:%M")
    except Exception:
        return safe_text(value)


# TMDb, uniquement à la demande depuis les affiches des nouveautés.
# Jeton TMDb via la variable d'environnement TMDB_API_READ_ACCESS_TOKEN, jamais dans SQLite.
TMDB_API_BASE = "https://api.themoviedb.org/3"
TMDB_CACHE_DAYS = 150       # Durée limitée : ne pas conserver les données indéfiniment.
TMDB_NEGATIVE_CACHE_HOURS = 24


def tmdb_clean_title(value):
    """Retire uniquement les étiquettes techniques usuelles des fournisseurs."""
    title = clean_display_title(value).strip()
    title = re.sub(r"\s*[\[(](?:MULTI|UHD|4K|FHD|HD|VOSTFR|VF|VOST|1080P|720P|2160P)[\])]\s*", " ", title, flags=re.I)
    title = re.sub(r"\s+", " ", title).strip()
    return title


def tmdb_title_key(value):
    title = tmdb_clean_title(value)
    title = unicodedata.normalize("NFKD", title).casefold()
    title = "".join(c for c in title if not unicodedata.combining(c))
    return " ".join(re.findall(r"[a-z0-9]+", title))


def tmdb_http_json(path, params, token):
    """Chemin TMDb fixe; jamais d'URL arbitraire issue du navigateur."""
    url = TMDB_API_BASE + path + ("?" + urlencode(params) if params else "")
    request = Request(url, headers={
        "Authorization": "Bearer " + token,
        "Accept": "application/json",
        "User-Agent": APP_USER_AGENT,
    })
    with urlopen(request, timeout=7) as response:
        return json.loads(response.read(600000).decode("utf-8"))


def tmdb_match_result(items, title, year=None, kind="movie"):
    """Écarte les titres approximatifs ou les correspondances ambiguës."""
    wanted = tmdb_title_key(title)
    if len(wanted) < 3:
        return None
    candidates = []
    for item in items[:20]:
        names = [item.get("title"), item.get("original_title")] if kind == "movie" else [item.get("name"), item.get("original_name")]
        if wanted not in {tmdb_title_key(name) for name in names}:
            continue
        date = str(item.get("release_date" if kind == "movie" else "first_air_date") or "")
        if year and date[:4].isdigit() and abs(int(date[:4]) - int(year)) > 1:
            continue
        candidates.append(item)
    # Deux éditions/remakes homonymes sans année certaine => pas de synopsis erroné.
    return candidates[0] if len(candidates) == 1 else None


def tmdb_valid_poster_path(value):
    """N'accepte qu'un nom d'affiche TMDb, jamais une URL arbitraire."""
    path = safe_text(value).strip()
    return path if re.fullmatch(r"/[A-Za-z0-9_-]+\.(?:jpg|jpeg|png|webp)", path, re.I) else ""


def tmdb_poster_url(path):
    path = tmdb_valid_poster_path(path)
    return "https://image.tmdb.org/t/p/w342" + path if path else ""


def tmdb_query_synopsis(kind, title, year, tmdb_id, imdb_id, language, token):
    """Retourne un résumé fiable ou None; aucune opération sur le fournisseur Xtream."""
    path_kind = "movie" if kind == "movie" else "tv"
    result = None
    lookup_id = int(tmdb_id) if str(tmdb_id or "").isdigit() and int(tmdb_id) > 0 else None
    params = {"language": "fr-FR" if language == "fr" else "en-US"}
    if lookup_id:
        result = tmdb_http_json(f"/{path_kind}/{lookup_id}", params, token)
        names = [result.get("title"), result.get("original_title")] if kind == "movie" else [result.get("name"), result.get("original_name")]
        if tmdb_title_key(title) not in {tmdb_title_key(name) for name in names}:
            return None
    else:
        if kind == "movie" and re.fullmatch(r"tt\d{5,12}", str(imdb_id or "")):
            found = tmdb_http_json(f"/find/{imdb_id}", {**params, "external_source":"imdb_id"}, token)
            result = tmdb_match_result(found.get("movie_results", []), title, year, kind)
        if result is None:
            query = tmdb_clean_title(title)
            if not query:
                return None
            search = tmdb_http_json(f"/search/{path_kind}", {"query":query, **params, "include_adult":"false"}, token)
            result = tmdb_match_result(search.get("results", []), title, year, kind)
        if result is None:
            return None
        lookup_id = result.get("id")
    if not lookup_id or not str(lookup_id).isdigit():
        return None
    overview = str(result.get("overview") or "").strip() if isinstance(result, dict) else ""
    # Le résultat de recherche contient généralement déjà le synopsis.
    overview_language = params["language"]
    if not overview:
        details = tmdb_http_json(f"/{path_kind}/{int(lookup_id)}", params, token)
        overview = str(details.get("overview") or "").strip()
    if not overview and language == "fr":
        details_en = tmdb_http_json(f"/{path_kind}/{int(lookup_id)}", {"language":"en-US"}, token)
        overview = str(details_en.get("overview") or "").strip()
        overview_language = "en-US"
    # Une correspondance exacte peut posséder une affiche sans synopsis.
    # On la conserve pour le remplacement des images manquantes.
    raw_poster = str(result.get("poster_path") or "") if isinstance(result, dict) else ""
    if not raw_poster and 'details' in locals():
        raw_poster = str(details.get("poster_path") or "")
    if not raw_poster and 'details_en' in locals():
        raw_poster = str(details_en.get("poster_path") or "")
    poster_path = tmdb_valid_poster_path(raw_poster)
    return {"synopsis":overview[:5000], "tmdb_id":int(lookup_id),
            "synopsis_language":overview_language if overview else "",
            "poster_path":poster_path}


def tmdb_synopsis_for_item(kind, item_id, language="fr"):
    """Une seule recherche à la demande; cache partagé dans la base existante."""
    if kind not in ("movie", "series") or not item_id or len(item_id) > 128:
        return {"ok":False, "status":"invalid"}
    language = "en" if language == "en" else "fr"
    table = "movies" if kind == "movie" else "series"
    with db() as conn:
        row = conn.execute(f"SELECT id,name,year,tmdb_id{', imdb_id' if kind == 'movie' else ''} FROM {table} WHERE id=? LIMIT 1", (item_id,)).fetchone()
        if row is None:
            return {"ok":False, "status":"unknown"}
        cached = conn.execute("""
            SELECT tmdb_id,synopsis,synopsis_language,status,fetched_at,poster_path,poster_checked
            FROM tmdb_synopsis_cache
            WHERE content_kind=? AND item_id=? AND language=?
        """, (kind, item_id, language)).fetchone()

    now = utc_now()
    if cached:
        try:
            saved_at = datetime.fromisoformat(cached["fetched_at"])
            if saved_at.tzinfo is None:
                saved_at = saved_at.replace(tzinfo=timezone.utc)
            ttl = timedelta(days=TMDB_CACHE_DAYS) if cached["status"] == "found" else timedelta(hours=TMDB_NEGATIVE_CACHE_HOURS)
            if now - saved_at < ttl:
                if cached["status"] == "found":
                    return {"ok":True, "status":"found", "synopsis":cached["synopsis"], "synopsis_language":cached["synopsis_language"], "source":"TMDB", "cached":True}
                return {"ok":True, "status":"missing", "synopsis":"", "cached":True}
        except (ValueError, TypeError):
            pass

    token = env_text("TMDB_API_READ_ACCESS_TOKEN").strip()
    if not token:
        return {"ok":False, "status":"unconfigured"}
    try:
        result = tmdb_query_synopsis(kind, row["name"], row["year"], row["tmdb_id"], row["imdb_id"] if kind == "movie" else "", language, token)
    except (HTTPError, URLError, TimeoutError, ValueError, OSError):
        # Un échec réseau, 401 ou 429 ne doit pas produire un faux résultat négatif.
        return {"ok":False, "status":"unavailable"}

    with db() as conn:
        conn.execute("""
            INSERT INTO tmdb_synopsis_cache(
                content_kind,item_id,language,tmdb_id,synopsis,synopsis_language,
                poster_path,poster_checked,status,fetched_at)
            VALUES(?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(content_kind,item_id,language) DO UPDATE SET
                tmdb_id=excluded.tmdb_id, synopsis=excluded.synopsis,
                synopsis_language=excluded.synopsis_language,
                poster_path=excluded.poster_path, poster_checked=excluded.poster_checked,
                status=excluded.status, fetched_at=excluded.fetched_at
        """, (kind,item_id,language,result["tmdb_id"] if result else None,
              result["synopsis"] if result else "",result["synopsis_language"] if result else "",
              result.get("poster_path", "") if result else "", 1,
              "found" if result and result["synopsis"] else "missing", now.isoformat()))
        # Purger périodiquement les anciennes données conservées dans SQLite.
        conn.execute("DELETE FROM tmdb_synopsis_cache WHERE fetched_at < ?", ((now - timedelta(days=TMDB_CACHE_DAYS)).isoformat(),))
        conn.commit()
    if result and result["synopsis"]:
        return {"ok":True,"status":"found","synopsis":result["synopsis"],"source":"TMDB","synopsis_language":result["synopsis_language"],"cached":False}
    return {"ok":True,"status":"missing","synopsis":"", "cached":False}


def tmdb_poster_for_item(kind, item_id, language="fr"):
    """Affiche de secours, uniquement sur demande du navigateur.

    L'affiche Xtream reste toujours prioritaire. Cette fonction ne se déclenche
    que si son URL manque ou si le navigateur n'a pas pu la charger.
    """
    if kind not in ("movie", "series") or not item_id or len(item_id) > 128:
        return {"ok":False, "status":"invalid"}
    language = "en" if language == "en" else "fr"
    table = "movies" if kind == "movie" else "series"
    with db() as conn:
        row = conn.execute(
            f"SELECT name,year,tmdb_id{', imdb_id' if kind == 'movie' else ''} FROM {table} WHERE id=? LIMIT 1",
            (item_id,),
        ).fetchone()
        if row is None:
            return {"ok":False, "status":"unknown"}
        cached = conn.execute("""
            SELECT tmdb_id,synopsis,synopsis_language,poster_path,poster_checked,
                   status,fetched_at
            FROM tmdb_synopsis_cache
            WHERE content_kind=? AND item_id=? AND language=?
        """, (kind,item_id,language)).fetchone()

    now = utc_now()
    if cached and cached["poster_checked"]:
        try:
            saved_at = datetime.fromisoformat(cached["fetched_at"])
            if saved_at.tzinfo is None:
                saved_at = saved_at.replace(tzinfo=timezone.utc)
            # Affiche trouvée : même durée que le synopsis. Échec : nouvel essai
            # possible le lendemain, sans sollicitations répétées.
            ttl = timedelta(days=TMDB_CACHE_DAYS) if cached["poster_path"] else timedelta(hours=TMDB_NEGATIVE_CACHE_HOURS)
            if now - saved_at < ttl:
                url = tmdb_poster_url(cached["poster_path"])
                return {"ok":True,"status":"found" if url else "missing","poster_url":url,"cached":True}
        except (ValueError,TypeError):
            pass

    token = env_text("TMDB_API_READ_ACCESS_TOKEN").strip()
    if not token:
        return {"ok":False,"status":"unconfigured"}
    # Réutiliser l'identifiant d'une recherche de synopsis déjà mémorisée :
    # pas de deuxième recherche par titre lorsqu'on connaît le bon film.
    known_tmdb_id = cached["tmdb_id"] if cached and cached["tmdb_id"] else row["tmdb_id"]
    try:
        result = tmdb_query_synopsis(
            kind,row["name"],row["year"],known_tmdb_id,
            row["imdb_id"] if kind == "movie" else "",language,token)
    except (HTTPError,URLError,TimeoutError,ValueError,OSError):
        return {"ok":False,"status":"unavailable"}
    path = tmdb_valid_poster_path(result.get("poster_path", "") if result else "")
    synopsis = result.get("synopsis", "") if result else ""
    with db() as conn:
        conn.execute("""
            INSERT INTO tmdb_synopsis_cache(
                content_kind,item_id,language,tmdb_id,synopsis,synopsis_language,
                poster_path,poster_checked,status,fetched_at)
            VALUES(?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(content_kind,item_id,language) DO UPDATE SET
                tmdb_id=COALESCE(excluded.tmdb_id,tmdb_synopsis_cache.tmdb_id),
                synopsis=CASE WHEN excluded.synopsis<>'' THEN excluded.synopsis ELSE tmdb_synopsis_cache.synopsis END,
                synopsis_language=CASE WHEN excluded.synopsis_language<>'' THEN excluded.synopsis_language ELSE tmdb_synopsis_cache.synopsis_language END,
                poster_path=excluded.poster_path,
                poster_checked=1,
                status=CASE WHEN excluded.synopsis<>'' OR tmdb_synopsis_cache.synopsis<>'' THEN 'found' ELSE 'missing' END,
                fetched_at=excluded.fetched_at
        """,(kind,item_id,language,result["tmdb_id"] if result else None,
             synopsis,result.get("synopsis_language", "") if result else "",
             path,1,"found" if synopsis else "missing",now.isoformat()))
        conn.commit()
    url = tmdb_poster_url(path)
    return {"ok":True,"status":"found" if url else "missing","poster_url":url,"cached":False}


def render_page(days, view="dashboard"):
    days = days if days in (1, 7, 30) else 1
    view = view if view in ("dashboard", "news", "settings", "backups") else "dashboard"

    # Les périodes suivent les jours civils locaux : aujourd'hui = depuis 00:00,
    # 7 jours = aujourd'hui + les 6 jours précédents, 30 jours = aujourd'hui
    # + les 29 jours précédents. Cela garantit au maximum 7/30 lignes de dates.
    now_local = datetime.now(TZ)
    start_today = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    start_local = start_today - timedelta(days=(days - 1))
    cutoff_iso = start_local.astimezone(timezone.utc).isoformat()

    with LOCK:
        with db() as conn:
            events = conn.execute("""
                SELECT e.*,
                       CASE
                           WHEN e.kind = 'movie'
                               THEN COALESCE(m.poster_url, '')
                           WHEN e.kind IN ('series', 'episode')
                               THEN COALESCE(s.poster_url, '')
                           ELSE ''
                       END AS poster_url
                FROM events e
                LEFT JOIN movies m
                    ON e.kind = 'movie' AND m.id = e.item_id
                LEFT JOIN series s
                    ON e.kind IN ('series', 'episode')
                    AND s.id = e.item_id
                WHERE e.detected_at >= ?
                ORDER BY e.detected_at DESC
            """, (cutoff_iso,)).fetchall()

            meta = {
                r["key"]: r["value"]
                for r in conn.execute("SELECT * FROM meta")
            }

            last_update_row = conn.execute("""
                SELECT detected_at
                FROM events
                ORDER BY detected_at DESC
                LIMIT 1
            """).fetchone()

            last_update = (
                fmt_dt_short(last_update_row["detected_at"])
                if last_update_row else "—"
            )

            lang = normalize_ui_language(meta.get("ui_language", "fr"))

            enabled_category_names = current_enabled_category_names(conn)
            _, enabled_country_labels = enabled_country_summary(conn, lang)
            settings_rows = conn.execute("""
                SELECT a.kind,a.category_id,a.name,a.country_code,
                       COALESCE(p.enabled,0) AS category_enabled,
                       COALESCE(cp.enabled,0) AS country_enabled
                FROM available_categories a
                LEFT JOIN category_preferences p
                  ON p.kind=a.kind AND p.category_id=a.category_id
                LEFT JOIN country_preferences cp
                  ON cp.country_code=a.country_code
                WHERE a.active=1
                ORDER BY a.country_code,a.kind,UPPER(a.name)
            """).fetchall()
            backup_settings = get_backup_settings(conn)
            scan_settings = get_scan_settings(conn)
            email_settings = get_email_settings(conn)

            # Compteurs dynamiques : ils reflètent immédiatement les catégories
            # réellement cochées dans les pays/zones activés, sans attendre un scan.
            enabled_vod_category_count = sum(
                1 for r in settings_rows
                if safe_text(r["kind"]) == "vod"
                and int(r["category_enabled"]) == 1
                and int(r["country_enabled"]) == 1
            )
            enabled_series_category_count = sum(
                1 for r in settings_rows
                if safe_text(r["kind"]) == "series"
                and int(r["category_enabled"]) == 1
                and int(r["country_enabled"]) == 1
            )

    watcher_errors = get_watcher_errors()
    L = lambda fr, en: ui_text(lang, fr, en)

    vod_event_kinds = {
        "movie", "movie_removed",
        "vod_category", "vod_category_removed", "vod_category_renamed",
    }
    series_event_kinds = {
        "series", "series_removed", "episode", "episode_removed",
        "series_category", "series_category_removed", "series_category_renamed",
    }

    def event_is_ignored(e):
        kind = safe_text(e["kind"])
        selected = enabled_category_names.get("vod", set()) if kind in vod_event_kinds else (
            enabled_category_names.get("series", set()) if kind in series_event_kinds else set()
        )
        if not selected:
            return True
        candidates = [e["category"]]
        if "category" in kind:
            candidates.append(e["title"])
            candidates.extend(safe_text(e["subtitle"]).split("→"))
        return not any(
            normalize_category_name(x) in selected
            for x in candidates if safe_text(x).strip()
        )

    events = [e for e in events if not event_is_ignored(e)]

    def settings_modal():
        by_country = {}
        country_enabled = {}
        for r in settings_rows:
            code = safe_text(r["country_code"]) or "OTHER"
            country_enabled[code] = int(r["country_enabled"]) == 1
            by_country.setdefault(code, {"vod": [], "series": []})
            by_country[code][safe_text(r["kind"])].append(r)

        if not by_country:
            body = f'<div class="settings-empty">{L("Aucune catégorie détectée pour le moment. Attends la fin du premier scan.", "No category detected yet. Wait for the first scan to finish.")}</div>'
            tabs = ''
        else:
            ordered = sorted(by_country, key=lambda c: (c == "OTHER", country_label(c, lang).lower()))
            tabs_parts = []
            panels = []
            for index, code in enumerate(ordered):
                active = " active" if index == 0 else ""
                enabled = country_enabled.get(code, False)
                monitored = " monitored" if enabled else ""
                checked = " checked" if enabled else ""
                label = country_label(code, lang)
                total = len(by_country[code]["vod"]) + len(by_country[code]["series"])
                tabs_parts.append(
                    f'<button type="button" class="country-tab{active}{monitored}" data-country="{html.escape(code, quote=True)}">'
                    f'{html.escape(label)} <span>{total}</span></button>'
                )

                cols = []
                for kind, heading in (("vod", L("VOD / Films", "VOD / Movies")), ("series", L("Séries", "Series"))):
                    rows = by_country[code][kind]
                    items = []
                    field = "vod_categories" if kind == "vod" else "series_categories"
                    for r in rows:
                        cat_checked = " checked" if int(r["category_enabled"]) == 1 else ""
                        cid = html.escape(safe_text(r["category_id"]), quote=True)
                        name = html.escape(safe_text(r["name"]))
                        search = html.escape(safe_text(r["name"]).lower(), quote=True)
                        items.append(
                            f'<label class="category-option" data-cat-search="{search}">'
                            f'<input type="checkbox" name="{field}" value="{cid}"{cat_checked}> '
                            f'<span>{name}</span></label>'
                        )
                    if not items:
                        items = [f'<div class="settings-empty small">{L("Aucune catégorie.", "No category.")}</div>']
                    cols.append(
                        f'<div class="category-column" data-kind="{kind}">'
                        f'<div class="category-column-head"><b>{heading}</b>'
                        f'<span><button type="button" class="mini-select" data-action="all" data-kind="{kind}">{L("Tout", "All")}</button>'
                        f'<button type="button" class="mini-select" data-action="none" data-kind="{kind}">{L("Aucun", "None")}</button></span></div>'
                        f'<div class="category-list">{"".join(items)}</div></div>'
                    )

                panels.append(
                    f'<section class="country-panel{active}" data-country-panel="{html.escape(code, quote=True)}">'
                    f'<div class="country-enable">'
                    f'<label><input type="checkbox" name="countries" value="{html.escape(code, quote=True)}"{checked}> '
                    f'<strong>{L("Surveiller", "Monitor")} {html.escape(label)}</strong></label>'
                    f'<button type="button" class="baseline-reset-btn" data-baseline-country="{html.escape(code, quote=True)}" '
                    f'data-baseline-label="{html.escape(label, quote=True)}">↺ {L("Recréer la référence", "Rebuild baseline")}</button>'
                    f'</div>'
                    f'<div class="category-grid">{"".join(cols)}</div></section>'
                )

            tabs = ''.join(tabs_parts)
            body = ''.join(panels)

        markup = f'''
<div id="baselineConfirmModal" class="modal baseline-confirm-modal" aria-hidden="true">
  <div class="modal-card baseline-confirm-card" role="dialog" aria-modal="true" aria-labelledby="baselineConfirmTitle" aria-describedby="baselineConfirmDescription" tabindex="-1">
    <div class="modal-head">
      <div>
        <div class="eyebrow">{L("Confirmation", "Confirmation")}</div>
        <h2 id="baselineConfirmTitle">↺ {L("Recréer la référence du catalogue", "Rebuild catalogue baseline")}</h2>
      </div>
      <button type="button" class="modal-close" id="baselineConfirmClose" aria-label="{L("Fermer", "Close")}">×</button>
    </div>
    <div class="baseline-confirm-content" id="baselineConfirmDescription">
      <div class="baseline-confirm-caption">{L("Zone concernée", "Selected zone")}</div>
      <div class="baseline-confirm-country" id="baselineConfirmCountry"></div>
      <div class="baseline-confirm-warning" role="note">
        <strong><span class="baseline-confirm-icon">⚠️</span> {L("Attention : cette action réinitialise la référence.", "Warning: this action resets the baseline.")}</strong>
        <p>{L("Toute l’ancienne référence de ce pays sera effacée : films, séries, épisodes et historique, y compris les catégories décochées. Les cases de surveillance resteront inchangées.", "The entire previous country baseline will be cleared: movies, series, episodes and history, including unchecked categories. Monitoring selections will remain unchanged.")}</p>
        <p>{L("Un scan sera lancé automatiquement ; seules les catégories surveillées constitueront la nouvelle référence, sans faux ajouts. Les autres pays seront conservés.", "An automatic scan will start; only monitored categories will form the new baseline, without false additions. Other countries will be preserved.")}</p>
        <p>{L("Avant cette opération, pensez à effectuer une sauvegarde manuelle et à en télécharger une copie sur votre ordinateur.", "Before this operation, consider creating a manual backup and downloading a copy to your computer.")}</p>
      </div>
    </div>
    <div class="baseline-confirm-actions">
      <button type="button" class="secondary-btn" id="baselineConfirmCancel">{L("Annuler", "Cancel")}</button>
      <button type="button" class="baseline-confirm-submit" id="baselineConfirmSubmit">{L("Recréer la référence", "Rebuild baseline")}</button>
    </div>
  </div>
</div>
<div id="restoreConfirmModal" class="modal baseline-confirm-modal" aria-hidden="true">
  <div class="modal-card baseline-confirm-card" role="dialog" aria-modal="true" aria-labelledby="restoreConfirmTitle" aria-describedby="restoreConfirmDescription" tabindex="-1">
    <div class="modal-head">
      <div>
        <div class="eyebrow">{L("Confirmation", "Confirmation")}</div>
        <h2 id="restoreConfirmTitle">↩️ {L("Confirmer la restauration", "Confirm restoration")}</h2>
      </div>
      <button type="button" class="modal-close" id="restoreConfirmClose" aria-label="{L("Fermer", "Close")}">×</button>
    </div>
    <div class="baseline-confirm-content" id="restoreConfirmDescription">
      <div class="baseline-confirm-caption">{L("Sauvegarde sélectionnée", "Selected backup")}</div>
      <div class="baseline-confirm-country" id="restoreConfirmFilename"></div>
      <div class="baseline-confirm-warning" role="note">
        <strong><span class="baseline-confirm-icon">⚠️</span> {L("Attention : la base actuelle sera remplacée.", "Warning: the current database will be replaced.")}</strong>
        <p>{L("Une sauvegarde technique temporaire protège la base actuelle jusqu’à la validation de la restauration.", "A temporary technical backup protects the current database until restoration is validated.")}</p>
        <p>{L("L’application redémarrera automatiquement après la préparation de la restauration.", "The application will restart automatically after the restoration is prepared.")}</p>
        <p>{L("Avant cette opération, pensez à effectuer une sauvegarde manuelle et à en télécharger une copie sur votre ordinateur.", "Before this operation, consider creating a manual backup and downloading a copy to your computer.")}</p>
      </div>
    </div>
    <div class="baseline-confirm-actions">
      <button type="button" class="secondary-btn" id="restoreConfirmCancel">{L("Annuler", "Cancel")}</button>
      <button type="button" class="baseline-confirm-submit" id="restoreConfirmSubmit">{L("Confirmer la restauration", "Confirm restoration")}</button>
    </div>
  </div>
</div>
<div id="settingsModal" class="modal xwn-settings-page" aria-hidden="true">
  <div class="modal-card">
    <div class="modal-head">
      <div><div class="eyebrow">{L("Configuration", "Configuration")}</div><h2>⚙️ {L("Pays et catégories", "Countries and categories")}</h2></div>
      <button type="button" class="modal-close" id="closeSettings">×</button>
    </div>
    <form method="post" action="/settings" id="settingsForm">
      <input type="hidden" name="return_days" value="{days}">
      <div class="settings-tools">
        <input id="categorySearch" class="settings-search" type="search" placeholder="{L("Rechercher une catégorie…", "Search a category…")}" autocomplete="off">
        <div class="settings-hint">{L("Coche un pays puis les catégories VOD/Séries à surveiller.", "Select a country, then the VOD/Series categories to monitor.")}</div>
        <div class="baseline-warning">⚠️ <strong>{L("Attention :", "Warning:")}</strong> <span>{L(
            "« Recréer la référence » efface l’ancienne référence du pays, y compris les catégories non surveillées. Les choix de surveillance restent inchangés.",
            "‘Rebuild baseline’ clears the country’s previous baseline, including unmonitored categories. Monitoring selections stay unchanged."
        )}</span></div>
      </div>
      <div class="settings-layout">
        <aside class="country-tabs">{tabs}</aside>
        <div class="country-content">{body}</div>
      </div>
      <section class="scan-settings">
        <div class="scan-settings-head">
          <div>
            <div class="eyebrow">{L("Surveillance", "Monitoring")}</div>
            <h3>🔄 {L("Périodicité du scan", "Scan interval")}</h3>
          </div>
          <button type="button" class="scan-now-btn" id="runScanNow">{L("Scanner maintenant", "Scan now")}</button>
        </div>
        <div class="scan-grid">
          <label>
            <span>{L("Fréquence", "Frequency")}</span>
            <select name="scan_interval_mode" id="scanIntervalMode">
              <option value="5"{" selected" if scan_settings["interval_minutes"] == 5 else ""}>{L("Toutes les 5 minutes", "Every 5 minutes")}</option>
              <option value="10"{" selected" if scan_settings["interval_minutes"] == 10 else ""}>{L("Toutes les 10 minutes", "Every 10 minutes")}</option>
              <option value="15"{" selected" if scan_settings["interval_minutes"] == 15 else ""}>{L("Toutes les 15 minutes", "Every 15 minutes")}</option>
              <option value="30"{" selected" if scan_settings["interval_minutes"] == 30 else ""}>{L("Toutes les 30 minutes", "Every 30 minutes")}</option>
              <option value="60"{" selected" if scan_settings["interval_minutes"] == 60 else ""}>{L("Toutes les heures", "Every hour")}</option>
              <option value="120"{" selected" if scan_settings["interval_minutes"] == 120 else ""}>{L("Toutes les 2 heures", "Every 2 hours")}</option>
              <option value="custom"{" selected" if scan_settings["interval_minutes"] not in (5,10,15,30,60,120) else ""}>{L("Personnalisée", "Custom")}</option>
            </select>
          </label>
          <label id="scanCustomWrap" class="{'scan-custom-visible' if scan_settings['interval_minutes'] not in (5,10,15,30,60,120) else 'scan-custom-hidden'}">
            <span>{L("Minutes (5 à 1440)", "Minutes (5 to 1440)")}</span>
            <input type="number" id="scanIntervalCustom" name="scan_interval_custom" min="5" max="1440" value="{scan_settings["interval_minutes"]}">
          </label>
        </div>
        <div class="scan-info">
          {L("Dernier scan", "Latest scan")} : <strong id="scanSettingsLast">—</strong> ·
          {L("Prochain", "Next")} : <strong id="scanSettingsNext">—</strong>.
          {L("Une modification de fréquence recalcule immédiatement le prochain passage.", "Changing the frequency immediately recalculates the next run.")}
        </div>
      </section>
      <section class="backup-settings">
        <div class="backup-settings-head">
          <div>

            <h3>💾 {L("Sauvegarde automatique", "Automatic backup")}</h3>
          </div>
        </div>
        <div class="backup-grid">
          <label class="backup-toggle">
            <input type="checkbox" name="backup_enabled" value="1"{" checked" if backup_settings["enabled"] else ""}>
            <span>{L("Activer la sauvegarde automatique", "Enable automatic backup")}</span>
          </label>
          <label>
            <span>{L("Fréquence", "Frequency")}</span>
            <select name="backup_frequency">
              <option value="daily"{" selected" if backup_settings["frequency"] == "daily" else ""}>{L("Tous les jours", "Every day")}</option>
              <option value="2days"{" selected" if backup_settings["frequency"] == "2days" else ""}>{L("Tous les 2 jours", "Every 2 days")}</option>
              <option value="weekly"{" selected" if backup_settings["frequency"] == "weekly" else ""}>{L("Toutes les semaines", "Every week")}</option>
            </select>
          </label>
          <label>
            <span>{L("Heure", "Time")}</span>
            <input type="time" name="backup_time" value="{html.escape(backup_settings["time"], quote=True)}">
          </label>
          <label>
            <span>{L("Conserver", "Keep")}</span>
            <div class="backup-keep"><input type="number" name="backup_keep" min="1" max="365" value="{backup_settings["keep"]}"><span>{L("sauvegardes", "backups")}</span></div>
          </label>
        </div>

      </section>
      <section class="backup-settings" id="backupDownloadPanel">
        <div class="backup-settings-head">
          <div>

            <h3>⬇️ {L("Sauvegardes manuelles et téléchargement", "Manual backups and download")}</h3>
          </div>
        </div>
        <div class="backup-grid">
          <button type="button" class="email-test-btn" id="runBackupSettings">{L("Sauvegarder maintenant", "Back up now")}</button>
          <label><span>{L("Sauvegarde à télécharger", "Backup to download")}</span>
            <select id="backupDownloadFile"><option value="">{L("Chargement des sauvegardes...", "Loading backups...")}</option></select>
          </label>
          <button type="button" class="email-test-btn" id="backupDownloadBtn">{L("Télécharger la sauvegarde", "Download backup")}</button>
        </div>
        <p class="backup-info">{L("Les 10 dernières sauvegardes manuelles sont conservées automatiquement, séparément des sauvegardes automatiques. Le téléchargement crée une copie sur votre ordinateur, sans supprimer le fichier du serveur.", "The 10 most recent manual backups are automatically retained separately from automatic backups. Downloading creates a copy on your computer without removing the server file.")}</p>
      </section>
      <section class="backup-settings" id="restorePanel">
        <div class="backup-settings-head">
          <div>

            <h3>↩️ {L("Restaurer une sauvegarde", "Restore a backup")}</h3>
          </div>
        </div>
        <p class="backup-info">{L("La restauration remplace les pays, cases cochees, references, historiques et parametres SQLite par ceux de la sauvegarde. Les identifiants .env ne changent pas.", "Restoration replaces SQLite country settings, category choices, baselines, history and preferences. .env credentials remain unchanged.")}</p>
        <div class="backup-grid">
          <label><span>{L("Sauvegarde du serveur", "Server backup")}</span>
            <select id="restoreServerFile"><option value="">{L("Chargement des sauvegardes...", "Loading backups...")}</option></select>
          </label>
          <label><span>{L("Fichier depuis le PC", "File from computer")}</span>
            <input id="restorePcFile" type="file" accept=".sqlite3,.db,.sqlite">
          </label>
        </div>
        <div class="backup-grid" style="margin-top:12px">
          <button type="button" class="email-test-btn" id="restorePrepareBtn">{L("Restaurer maintenant", "Restore now")}</button>
        </div>
        <p class="backup-info" id="restoreResult" role="status">{L("Aucune restauration lancee.", "No restore started.")}</p>
        <p class="backup-info">{L("L’application redémarre automatiquement après préparation. Une sauvegarde technique temporaire protège la base jusqu’à validation.", "The application restarts automatically after preparation. A temporary technical backup protects the database until validation.")}</p>
      </section>
      <section class="email-settings">
        <div class="email-settings-head">
          <div>
            <div class="eyebrow">{L("Alertes", "Alerts")}</div>
            <h3>✉️ {L("Notifications par email", "Email notifications")}</h3>
          </div>
          <button type="button" class="email-test-btn" id="testEmailBtn">{L("Envoyer un email de test", "Send test email")}</button>
        </div>
        <div class="email-grid">
          <label class="email-toggle">
            <input type="checkbox" name="email_enabled" value="1"{" checked" if email_settings["enabled"] else ""}>
            <span>{L("Activer les notifications", "Enable notifications")}</span>
          </label>
          <label>
            <span>{L("Fréquence d’envoi", "Send frequency")}</span>
            <select name="email_digest_hours" id="emailDigestHours" data-saved-value="{email_settings["digest_hours"]}">
              <option value="0"{" selected" if email_settings["digest_hours"] == 0 else ""}>{L("Immédiatement", "Immediately")}</option>
              <option value="1"{" selected" if email_settings["digest_hours"] == 1 else ""}>{L("Toutes les heures", "Every hour")}</option>
              <option value="2"{" selected" if email_settings["digest_hours"] == 2 else ""}>{L("Toutes les 2 heures", "Every 2 hours")}</option>
              <option value="3"{" selected" if email_settings["digest_hours"] == 3 else ""}>{L("Toutes les 3 heures", "Every 3 hours")}</option>
              <option value="6"{" selected" if email_settings["digest_hours"] == 6 else ""}>{L("Toutes les 6 heures", "Every 6 hours")}</option>
            </select>
          </label>
          <label>
            <span>{L("Serveur SMTP", "SMTP server")}</span>
            <input type="text" name="email_smtp_host" value="{html.escape(email_settings["smtp_host"], quote=True)}" placeholder="smtp.gmail.com" autocomplete="off">
          </label>
          <label>
            <span>Port</span>
            <input type="number" name="email_smtp_port" min="1" max="65535" value="{email_settings["smtp_port"]}">
          </label>
          <label>
            <span>{L("Sécurité", "Security")}</span>
            <select name="email_security">
              <option value="starttls"{" selected" if email_settings["security"] == "starttls" else ""}>STARTTLS</option>
              <option value="ssl"{" selected" if email_settings["security"] == "ssl" else ""}>SSL/TLS</option>
              <option value="none"{" selected" if email_settings["security"] == "none" else ""}>{L("Aucune", "None")}</option>
            </select>
          </label>
          <label>
            <span>{L("Utilisateur SMTP", "SMTP username")}</span>
            <input type="text" value="{L('Configuré via .env', 'Configured via .env') if email_settings.get('smtp_username_configured') else L('Non configuré dans .env', 'Not configured in .env')}" readonly>
          </label>
          <label>
            <span>{L("Mot de passe / mot de passe d’application", "Password / app password")}</span>
            <input type="text" value="{L('Configuré via .env', 'Configured via .env') if email_settings.get('smtp_password_configured') else L('Non configuré dans .env', 'Not configured in .env')}" readonly>
          </label>
          <label>
            <span>{L("Expéditeur", "Sender")}</span>
            <input type="email" name="email_from" value="{html.escape(email_settings["from_addr"], quote=True)}" placeholder="monadresse@gmail.com">
          </label>
          <label>
            <span>{L("Destinataire(s)", "Recipient(s)")}</span>
            <input type="text" name="email_to" value="{html.escape(email_settings["to_addr"], quote=True)}" placeholder="moi@gmail.com">
          </label>
        </div>
        <div class="email-events">
          <span>{L("Notifier pour :", "Notify for:")}</span>
          <label><input type="checkbox" name="email_notify_movies" value="1"{" checked" if email_settings["notify_movies"] else ""}> {L("Nouveaux films", "New movies")}</label>
          <label><input type="checkbox" name="email_notify_series" value="1"{" checked" if email_settings["notify_series"] else ""}> {L("Nouvelles séries", "New series")}</label>
          <label><input type="checkbox" name="email_notify_episodes" value="1"{" checked" if email_settings["notify_episodes"] else ""}> {L("Nouveaux épisodes", "New episodes")}</label>
          <label><input type="checkbox" name="email_notify_categories" value="1"{" checked" if email_settings["notify_categories"] else ""}> {L("Nouvelles catégories", "New categories")}</label>
          <label><input type="checkbox" name="email_notify_removals" value="1"{" checked" if email_settings["notify_removals"] else ""}> {L("Suppressions", "Removals")}</label>
          <label><input type="checkbox" name="email_notify_scan_errors" value="1"{" checked" if email_settings["notify_scan_errors"] else ""}> {L("Erreurs de scan", "Scan errors")}</label>
          <label><input type="checkbox" name="email_notify_backup_errors" value="1"{" checked" if email_settings["notify_backup_errors"] else ""}> {L("Échec de sauvegarde", "Backup failure")}</label>
        </div>
        <div class="email-info">
          {L("Les changements sont regroupés selon la fréquence choisie ; aucun email n’est envoyé si la période ne contient rien.", "Changes are grouped according to the selected frequency; no email is sent when the period contains no changes.")}
          {L("Les épisodes d’une même série sont regroupés dans le récapitulatif. Les erreurs de scan/sauvegarde restent immédiates.", "Episodes from the same series are grouped in the digest. Scan and backup errors remain immediate.")}
          {L("Les identifiants SMTP sont lus exclusivement depuis le fichier .env et ne sont jamais enregistrés dans SQLite.", "SMTP credentials are read exclusively from the .env file and are never stored in SQLite.")}
        </div>
      </section>
      <div class="xwn-tmdb-credits">
        <strong>{L("Crédits des données", "Data credits")}</strong>
        <p><a href="https://www.themoviedb.org/" target="_blank" rel="noopener noreferrer"><img src="data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHhtbG5zOnhsaW5rPSJodHRwOi8vd3d3LnczLm9yZy8xOTk5L3hsaW5rIiB2aWV3Qm94PSIwIDAgMTkwLjI0IDgxLjUyIj48ZGVmcz48c3R5bGU+LmNscy0xe2ZpbGw6dXJsKCNsaW5lYXItZ3JhZGllbnQpO308L3N0eWxlPjxsaW5lYXJHcmFkaWVudCBpZD0ibGluZWFyLWdyYWRpZW50IiB5MT0iNDAuNzYiIHgyPSIxOTAuMjQiIHkyPSI0MC43NiIgZ3JhZGllbnRVbml0cz0idXNlclNwYWNlT25Vc2UiPjxzdG9wIG9mZnNldD0iMCIgc3RvcC1jb2xvcj0iIzkwY2VhMSIvPjxzdG9wIG9mZnNldD0iMC41NiIgc3RvcC1jb2xvcj0iIzNjYmVjOSIvPjxzdG9wIG9mZnNldD0iMSIgc3RvcC1jb2xvcj0iIzAwYjNlNSIvPjwvbGluZWFyR3JhZGllbnQ+PC9kZWZzPjx0aXRsZT5UTURCPC90aXRsZT48ZyBpZD0iTGF5ZXJfMiIgZGF0YS1uYW1lPSJMYXllciAyIj48ZyBpZD0iTGF5ZXJfMS0yIiBkYXRhLW5hbWU9IkxheWVyIDEiPjxwYXRoIGNsYXNzPSJjbHMtMSIgZD0iTTEwNS42NywzNi4wNmg2Ni45QTE3LjY3LDE3LjY3LDAsMCwwLDE5MC4yNCwxOC40aDBBMTcuNjcsMTcuNjcsMCwwLDAsMTcyLjU3LjczaC02Ni45QTE3LjY3LDE3LjY3LDAsMCwwLDg4LDE4LjRoMEExNy42NywxNy42NywwLDAsMCwxMDUuNjcsMzYuMDZabS04OCw0NWg3Ni45QTE3LjY3LDE3LjY3LDAsMCwwLDExMi4yNCw2My40aDBBMTcuNjcsMTcuNjcsMCwwLDAsOTQuNTcsNDUuNzNIMTcuNjdBMTcuNjcsMTcuNjcsMCwwLDAsMCw2My40SDBBMTcuNjcsMTcuNjcsMCwwLDAsMTcuNjcsODEuMDZaTTEwLjQxLDM1LjQyaDcuOFY2LjkyaDEwLjFWMEguMzF2Ni45aDEwLjFabTI4LjEsMGg3LjhWOC4yNWguMWw5LDI3LjE1aDZsOS4zLTI3LjE1aC4xVjM1LjRoNy44VjBINjYuNzZsLTguMiwyMy4xaC0uMUw1MC4zMSwwSDM4LjUxWk0xNTIuNDMsNTUuNjdhMTUuMDcsMTUuMDcsMCwwLDAtNC41Mi01LjUyLDE4LjU3LDE4LjU3LDAsMCwwLTYuNjgtMy4wOCwzMy41NCwzMy41NCwwLDAsMC04LjA3LTFoLTExLjd2MzUuNGgxMi43NWEyNC41OCwyNC41OCwwLDAsMCw3LjU1LTEuMTVBMTkuMzQsMTkuMzQsMCwwLDAsMTQ4LjExLDc3YTE2LjI3LDE2LjI3LDAsMCwwLDQuMzctNS41LDE2LjkxLDE2LjkxLDAsMCwwLDEuNjMtNy41OEExOC41LDE4LjUsMCwwLDAsMTUyLjQzLDU1LjY3Wk0xNDUsNjguNkE4LjgsOC44LDAsMCwxLDE0Mi4zNiw3MmExMC43LDEwLjcsMCwwLDEtNCwxLjgyLDIxLjU3LDIxLjU3LDAsMCwxLTUsLjU1aC00LjA1di0yMWg0LjZhMTcsMTcsMCwwLDEsNC42Ny42MywxMS42NiwxMS42NiwwLDAsMSwzLjg4LDEuODdBOS4xNCw5LjE0LDAsMCwxLDE0NSw1OWE5Ljg3LDkuODcsMCwwLDEsMSw0LjUyQTExLjg5LDExLjg5LDAsMCwxLDE0NSw2OC42Wm00NC42My0uMTNhOCw4LDAsMCwwLTEuNTgtMi42MkE4LjM4LDguMzgsMCwwLDAsMTg1LjYzLDY0YTEwLjMxLDEwLjMxLDAsMCwwLTMuMTctMXYtLjFhOS4yMiw5LjIyLDAsMCwwLDQuNDItMi44Miw3LjQzLDcuNDMsMCwwLDAsMS42OC01LDguNDIsOC40MiwwLDAsMC0xLjE1LTQuNjUsOC4wOSw4LjA5LDAsMCwwLTMtMi43MiwxMi41NiwxMi41NiwwLDAsMC00LjE4LTEuMywzMi44NCwzMi44NCwwLDAsMC00LjYyLS4zM2gtMTMuMnYzNS40aDE0LjVhMjIuNDEsMjIuNDEsMCwwLDAsNC43Mi0uNSwxMy41MywxMy41MywwLDAsMCw0LjI4LTEuNjUsOS40Miw5LjQyLDAsMCwwLDMuMS0zLDguNTIsOC41MiwwLDAsMCwxLjItNC42OEE5LjM5LDkuMzksMCwwLDAsMTg5LjY2LDY4LjQ3Wk0xNzAuMjEsNTIuNzJoNS4zYTEwLDEwLDAsMCwxLDEuODUuMTgsNi4xOCw2LjE4LDAsMCwxLDEuNy41NywzLjM5LDMuMzksMCwwLDEsMS4yMiwxLjEzLDMuMjIsMy4yMiwwLDAsMSwuNDgsMS44MiwzLjYzLDMuNjMsMCwwLDEtLjQzLDEuOCwzLjQsMy40LDAsMCwxLTEuMTIsMS4yLDQuOTIsNC45MiwwLDAsMS0xLjU4LjY1LDcuNTEsNy41MSwwLDAsMS0xLjc3LjJoLTUuNjVabTExLjcyLDIwYTMuOSwzLjksMCwwLDEtMS4yMiwxLjMsNC42NCw0LjY0LDAsMCwxLTEuNjguNyw4LjE4LDguMTgsMCwwLDEtMS44Mi4yaC03di04aDUuOWExNS4zNSwxNS4zNSwwLDAsMSwyLC4xNSw4LjQ3LDguNDcsMCwwLDEsMi4wNS41NSw0LDQsMCwwLDEsMS41NywxLjE4LDMuMTEsMy4xMSwwLDAsMSwuNjMsMkEzLjcxLDMuNzEsMCwwLDEsMTgxLjkzLDcyLjcyWiIvPjwvZz48L2c+PC9zdmc+" alt="TMDB">The Movie Database (TMDB)</a></p>
        <p>{L("Ce produit utilise l’API TMDB, mais n’est ni approuvé ni certifié par TMDB.", "This product uses the TMDB API but is not endorsed or certified by TMDB.")}</p>
        <p lang="en" {L("", "hidden")}>This product uses the TMDB API but is not endorsed or certified by TMDB.</p>
        <p>{L("Les synopsis sont consultés à la demande et mis en cache temporairement.", "Synopses are retrieved on demand and cached temporarily.")}</p>
      </div>
      <div class="modal-actions">
        <button type="button" class="secondary-btn" id="cancelSettings">{L("Annuler", "Cancel")}</button>
        <button type="submit" class="save-btn">{L("Enregistrer", "Save")}</button>
      </div>
    </form>
  </div>
</div>'''
        # The three backup sections are independent from countries, scans and email.
        first = markup.index('      <section class="backup-settings">')
        last = markup.index('      <section class="email-settings">', first)
        backup_sections = markup[first:last]
        markup = markup[:first] + markup[last:]
        backup_page = f'''
<div id="backupModal" class="modal xwn-settings-page" aria-hidden="true">
  <div class="modal-card">
    <div class="modal-head">
      <div><h2>🗄️ {L("Base de données", "Database")}</h2></div>
    </div>
    <form method="post" action="/backup/settings" id="backupForm">
      {backup_sections}
      <div class="modal-actions">
        <button type="submit" class="save-btn">{L("Enregistrer", "Save")}</button>
      </div>
    </form>
  </div>
</div>'''
        return markup + backup_page


    grouped = {}
    for e in events:
        grouped.setdefault(e["kind"], []).append(e)

    def count(*kinds):
        return sum(len(grouped.get(k, [])) for k in kinds)

    def local_dt(value):
        if not value:
            return None
        try:
            d = datetime.fromisoformat(value)
            if d.tzinfo is None:
                d = d.replace(tzinfo=timezone.utc)
            return d.astimezone(TZ)
        except Exception:
            return None

    scan_status = get_scan_status(lang)
    backup = get_backup_status(lang)

    try:
        db_size = f"{DB_PATH.stat().st_size / (1024 * 1024):.1f} MB"
    except Exception:
        db_size = "—"

    kind_labels = {
        "movie": ("film", "🎬"),
        "series": ("serie", "📺"),
        "episode": ("episode", "▶️"),
        "vod_category": ("categorie", "🗂️"),
        "series_category": ("categorie", "🗂️"),
        "movie_removed": ("suppression", "🗑️"),
        "series_removed": ("suppression", "🗑️"),
        "episode_removed": ("suppression", "🗑️"),
        "vod_category_removed": ("suppression", "🗑️"),
        "series_category_removed": ("suppression", "🗑️"),
        "vod_category_renamed": ("renommage", "✏️"),
        "series_category_renamed": ("renommage", "✏️"),
    }

    def day_info(dt):
        if not dt:
            return "unknown", L("Date inconnue", "Unknown date")
        today = datetime.now(TZ).date()
        event_day = dt.date()
        if event_day == today:
            label = L("Aujourd’hui", "Today")
        elif event_day == today - timedelta(days=1):
            label = L("Hier", "Yesterday")
        else:
            if lang == "en":
                months = (
                    "January", "February", "March", "April", "May", "June",
                    "July", "August", "September", "October", "November", "December"
                )
                label = f"{months[event_day.month - 1]} {event_day.day}"
            else:
                months = (
                    "janvier", "février", "mars", "avril", "mai", "juin",
                    "juillet", "août", "septembre", "octobre", "novembre", "décembre"
                )
                label = f"{event_day.day} {months[event_day.month - 1]}"
            if event_day.year != today.year:
                label += f" {event_day.year}"
        return event_day.isoformat(), label

    def media_poster(poster_url, kind="", item_id="", title=""):
        """Seule l'affiche réagit au survol; jamais l'ensemble de la carte."""
        url = safe_text(poster_url).strip()
        image = (
            f'<img src="{html.escape(url, quote=True)}" alt="" '
            'loading="lazy" decoding="async" referrerpolicy="no-referrer">'
            if url.startswith(("https://", "http://")) else ""
        )
        if kind in ("movie", "series") and safe_text(item_id):
            attributes = (
                ' tabindex="0" role="button"'
                f' data-synopsis-kind="{kind}"'
                f' data-synopsis-id="{html.escape(safe_text(item_id), quote=True)}"'
                f' aria-label="{html.escape(L("Synopsis de", "Synopsis for") + " " + clean_display_title(title), quote=True)}"'
            )
        else:
            attributes = ""
        return (
            f'<div class="xwn-media-poster"{attributes}>'
            '<span class="xwn-media-poster-fallback" aria-hidden="true">▧</span>'
            f'{image}'
            '</div>'
        )

    def render_items(rows):
        """Transforme des événements en cartes, en regroupant les épisodes par série/jour."""
        generated_subtitle_en = {
            "Nouvelle catégorie Films": "New movie category",
            "Nouvelle catégorie Séries": "New series category",
            "Catégorie Films renommée": "Movie category renamed",
            "Catégorie Séries renommée": "Series category renamed",
            "Catégorie Films supprimée": "Movie category removed",
            "Catégorie Séries supprimée": "Series category removed",
            "Film supprimé du catalogue fournisseur": "Movie removed from provider catalogue",
            "Série supprimée du catalogue fournisseur": "Series removed from provider catalogue",
        }
        episode_groups = {}
        for e in rows:
            if safe_text(e["kind"]) != "episode":
                continue
            dt = local_dt(e["detected_at"])
            day_key = dt.date().isoformat() if dt else ""
            series_key = safe_text(e["item_id"]) or safe_text(e["title"])
            episode_groups.setdefault((day_key, series_key), []).append(e)

        emitted_episode_groups = set()
        rendered = []

        for e in rows:
            dt = local_dt(e["detected_at"])
            kind = safe_text(e["kind"])

            if kind == "episode":
                day_key = dt.date().isoformat() if dt else ""
                series_key = safe_text(e["item_id"]) or safe_text(e["title"])
                key = (day_key, series_key)
                if key in emitted_episode_groups:
                    continue
                emitted_episode_groups.add(key)
                grouped_events = episode_groups.get(key, [e])
                episode_count = len(grouped_events)
                episode_word = L("épisode", "episode") if episode_count == 1 else L("épisodes", "episodes")

                episode_codes = sorted({
                    code
                    for code in (_episode_code(x) for x in grouped_events)
                    if code
                })

                episodes_by_season = {}
                for season_num, episode_num in episode_codes:
                    episodes_by_season.setdefault(season_num, []).append(episode_num)

                episode_detail_text = ""
                episode_detail_parts = []

                for season_num in sorted(episodes_by_season):
                    episode_nums = sorted(set(episodes_by_season[season_num]))

                    if len(episode_nums) == 1:
                        episode_text = f'{L("Épisode", "Episode")} {episode_nums[0]}'
                    elif episode_nums == list(range(episode_nums[0], episode_nums[-1] + 1)):
                        episode_text = (
                            f'{L("Épisodes", "Episodes")} '
                            f'{episode_nums[0]} {L("à", "to")} {episode_nums[-1]}'
                        )
                    else:
                        episode_text = (
                            f'{L("Épisodes", "Episodes")} '
                            + ", ".join(str(x) for x in episode_nums)
                        )

                    episode_detail_parts.append(
                        f'{L("Saison", "Season")} {season_num} · {episode_text}'
                    )

                episode_detail_text = " / ".join(episode_detail_parts)

                title = html.escape(clean_display_title(e["title"] or ""))
                raw_cat = safe_text(e["category"])
                display_cat = re.sub(
                    r'^\s*(?:[|\[({<]\s*[A-Z]{2,3}\s*[|\])}>]|[A-Z]{2,3}\s*[-:|/•·])\s*',
                    '',
                    raw_cat,
                    flags=re.IGNORECASE
                )
                cat = html.escape(display_cat)
                detected = html.escape(fmt_dt(e["detected_at"]))
                searchable = html.escape(
                    " ".join([
                        safe_text(e["title"]),
                        safe_text(e["category"]),
                        " ".join(safe_text(x["subtitle"]) for x in grouped_events),
                        "episode",
                    ]).lower(),
                    quote=True
                )
                # La recherche peut correspondre à un titre d'épisode même si
                # la carte regroupée affiche surtout le nom de la série.
                search_base = html.escape(
                    " ".join([safe_text(e["title"]), raw_cat]).lower(),
                    quote=True
                )
                episode_matches = []
                for episode_event in grouped_events:
                    subtitle_text = safe_text(episode_event["subtitle"]).strip()
                    if not subtitle_text:
                        continue
                    code = _episode_code(episode_event)
                    formatted_code = (
                        f"S{code[0]:02d}E{code[1]:02d}" if code else ""
                    )
                    title_parts = re.split(r"\s+[-–—]\s+", subtitle_text, maxsplit=1)
                    if len(title_parts) == 2 and title_parts[1].strip():
                        episode_label = (
                            f"{formatted_code} — {title_parts[1].strip()}"
                            if formatted_code else title_parts[1].strip()
                        )
                    else:
                        episode_label = clean_display_title(subtitle_text)
                    episode_matches.append(
                        '<span class="xwn-episode-search-line"'
                        f' data-episode-search="{html.escape(subtitle_text.lower(), quote=True)}"'
                        f'>{html.escape(episode_label)}</span>'
                    )
                match_details = (
                    '<div class="xwn-episode-search-matches" hidden>'
                    f'<span class="xwn-episode-search-caption">{L("Correspondance dans les épisodes :", "Matching episode titles:")}</span>'
                    + "".join(episode_matches)
                    + '</div>'
                ) if episode_matches else ""
                meta_bits = []
                if episode_detail_text:
                    meta_bits.append(f'<span class="event-season">{html.escape(episode_detail_text)}</span>')
                meta_bits.append(detected)
                if cat:
                    meta_bits.append(f'<span class="event-category">{cat}</span>')
                card = (
                    f'<article class="event-card xwn-media-card" data-filter="episode" data-event-count="{episode_count}" data-search="{searchable}" data-search-base="{search_base}" data-poster="{html.escape(safe_text(e["poster_url"]), quote=True)}">'
                    f'{media_poster(e["poster_url"], "series", e["item_id"], e["title"])}'
                    f'<div class="event-main">'
                    f'<div class="event-title-row">'
                    f'<div class="event-title">{title}</div>'
                    f'<span class="event-badge add">+{episode_count} {episode_word}</span>'
                    f'</div>'
                    f'<div class="event-meta">{" · ".join(meta_bits)}</div>'
                    f'{match_details}'
                    f'</div>'
                    f'</article>'
                )
                rendered.append({
                    "dt": dt,
                    "html": card,
                    "count": episode_count,
                    "filter": "episode",
                    "category": raw_cat,
                })
                continue

            filter_kind, emoji = kind_labels.get(kind, ("autre", "ℹ️"))
            title = html.escape(clean_display_title(e["title"] or ""))
            raw_subtitle = safe_text(e["subtitle"])
            series_initial_summary = False

            if kind == "series" and raw_subtitle.startswith("__series_initial_v2__:"):
                series_initial_summary = True

                try:
                    payload = raw_subtitle.split(":", 1)[1]
                    initial_by_season = {}

                    for season_part in payload.split(";"):
                        if not season_part.strip():
                            continue

                        season_raw, episodes_raw = season_part.split("=", 1)
                        season_num = int(season_raw)

                        episode_nums = sorted({
                            int(x)
                            for x in episodes_raw.split(",")
                            if x.strip()
                        })

                        if season_num > 0 and episode_nums:
                            initial_by_season[season_num] = episode_nums

                    detail_parts = []

                    for season_num in sorted(initial_by_season):
                        episode_nums = initial_by_season[season_num]

                        if len(episode_nums) == 1:
                            episode_text = (
                                f'{L("Épisode", "Episode")} '
                                f'{episode_nums[0]}'
                            )
                        elif episode_nums == list(
                            range(episode_nums[0], episode_nums[-1] + 1)
                        ):
                            episode_text = (
                                f'{L("Épisodes", "Episodes")} '
                                f'{episode_nums[0]} '
                                f'{L("à", "to")} '
                                f'{episode_nums[-1]}'
                            )
                        else:
                            episode_text = (
                                f'{L("Épisodes", "Episodes")} '
                                + ", ".join(str(x) for x in episode_nums)
                            )

                        detail_parts.append(
                            f'{L("Saison", "Season")} '
                            f'{season_num} · {episode_text}'
                        )

                    if detail_parts:
                        raw_subtitle = " / ".join(detail_parts)

                except (ValueError, TypeError):
                    pass

            elif kind == "series" and raw_subtitle.startswith("__series_initial__:"):
                series_initial_summary = True
                try:
                    _, season_csv, episode_total_raw = raw_subtitle.split(":", 2)
                    season_numbers = sorted({
                        int(x)
                        for x in season_csv.split(",")
                        if x.strip()
                    })
                    episode_total = int(episode_total_raw)

                    if len(season_numbers) == 1:
                        season_label = f'{L("Saison", "Season")} {season_numbers[0]}'
                    elif (
                        season_numbers
                        and season_numbers
                        == list(range(season_numbers[0], season_numbers[-1] + 1))
                    ):
                        season_label = (
                            f'{L("Saisons", "Seasons")} '
                            f'{season_numbers[0]} {L("à", "to")} {season_numbers[-1]}'
                        )
                    else:
                        season_label = (
                            f'{L("Saisons", "Seasons")} '
                            + ", ".join(str(x) for x in season_numbers)
                        )

                    episode_label = (
                        L("épisode", "episode")
                        if episode_total == 1
                        else L("épisodes", "episodes")
                    )

                    raw_subtitle = (
                        f"{season_label} · {episode_total} {episode_label}"
                    )
                except (ValueError, TypeError):
                    pass

            if lang == "en" and raw_subtitle in generated_subtitle_en:
                raw_subtitle = generated_subtitle_en[raw_subtitle]

            subtitle = html.escape(raw_subtitle)
            raw_cat = safe_text(e["category"])
            display_cat = re.sub(
                r'^\s*(?:[|\[({<]\s*[A-Z]{2,3}\s*[|\])}>]|[A-Z]{2,3}\s*[-:|/•·])\s*',
                '',
                raw_cat,
                flags=re.IGNORECASE
            )
            cat = html.escape(display_cat)
            detected = html.escape(fmt_dt(e["detected_at"]))
            searchable = html.escape(
                " ".join([
                    safe_text(e["title"]),
                    raw_subtitle,
                    safe_text(e["category"]),
                    kind,
                ]).lower(),
                quote=True
            )

            badge = ""
            if kind in ("vod_category", "series_category"):
                badge = f'<span class="event-badge add">{L("Ajout", "Added")}</span>'
            elif "renamed" in kind:
                badge = f'<span class="event-badge rename">{L("Renommé", "Renamed")}</span>'
            elif "removed" in kind:
                badge = f'<span class="event-badge remove">{L("Supprimé", "Removed")}</span>'

            meta_bits = []
            if series_initial_summary and subtitle:
                meta_bits.append(f'<span class="event-season">{subtitle}</span>')
            meta_bits.append(detected)
            if cat and "category" not in kind:
                meta_bits.append(f'<span class="event-category">{cat}</span>')

            poster_url = safe_text(e["poster_url"]).strip()
            poster_html = (
                media_poster(poster_url, kind, e["item_id"], e["title"]) if kind in ("movie", "series")
                else f'<div class="event-icon">{emoji}</div>'
            )

            card = (
                f'<article class="event-card{" xwn-media-card" if kind in ("movie", "series") else ""}" data-filter="{filter_kind}" data-event-count="1" data-search="{searchable}" data-poster="{html.escape(poster_url, quote=True)}">'
                f'{poster_html}'
                f'<div class="event-main">'
                f'<div class="event-title-row"><div class="event-title">{title}</div>{badge}</div>'
                f'{"<div class=\"event-subtitle\">"+subtitle+"</div>" if subtitle and not series_initial_summary else ""}'
                f'<div class="event-meta">{" · ".join(meta_bits)}</div>'
                f'</div>'
                f'</article>'
            )
            rendered.append({
                "dt": dt,
                "html": card,
                "count": 1,
                "filter": filter_kind,
                "category": raw_cat if kind in ("movie", "series") else "",
            })

        return rendered

    def render_content_categories(content_items, content_kind):
        """Rubriques repliees, fondees sur les categories du fournisseur."""
        labels = {
            "film": (L("film", "movie"), L("films", "movies")),
            "serie": (L("série", "series"), L("séries", "series")),
            "episode": (L("épisode", "episode"), L("épisodes", "episodes")),
        }
        if content_kind not in labels:
            return ""
        grouped = {}
        for item in content_items:
            raw_name = safe_text(item.get("category")).strip()
            key = normalize_category_name(raw_name)
            if key not in grouped:
                label = re.sub(
                    r'^\s*(?:[|\[({<]\s*[A-Z]{2,3}\s*[|\])}>]|[A-Z]{2,3}\s*[-:|/•·])\s*',
                    '', raw_name, flags=re.IGNORECASE
                ).strip() or L("Sans catégorie", "Uncategorized")
                grouped[key] = {"label": label, "items": [], "count": 0}
            grouped[key]["items"].append(item["html"])
            grouped[key]["count"] += int(item["count"])

        parts = []
        singular, plural = labels[content_kind]
        for group in sorted(grouped.values(), key=lambda g: g["label"].casefold()):
            count_value = group["count"]
            word = singular if count_value == 1 else plural
            parts.append(
                f'<details class="xwn-media-category" data-content-kind="{content_kind}">'
                '<summary class="xwn-media-category-heading">'
                f'<h3>{html.escape(group["label"])}</h3>'
                f'<span class="xwn-media-category-count">{count_value} {word}</span>'
                '</summary>'
                f'<div class="xwn-media-grid">{"".join(group["items"])}</div>'
                '</details>'
            )
        return "".join(parts)

    def cards(kinds):
        """Vue Aujourd'hui : contenu par categorie, changements en liste."""
        if isinstance(kinds, str):
            kinds = (kinds,)
        rows = [e for e in events if e["kind"] in kinds]
        if not rows:
            return f'<div class="empty-state">{L("Aucun changement sur cette période.", "No changes during this period.")}</div>'
        rendered = render_items(rows)
        category_kind = {
            ("movie",): "film", ("series",): "serie", ("episode",): "episode"
        }.get(kinds)
        if category_kind:
            return render_content_categories(rendered, category_kind)
        return "".join(item["html"] for item in rendered)

    def day_breakdown(counts):
        labels = (
            ("film", L("film", "movie"), L("films", "movies")),
            ("serie", L("série", "series"), L("séries", "series")),
            ("episode", L("épisode", "episode"), L("épisodes", "episodes")),
            ("categorie", L("catégorie", "category"), L("catégories", "categories")),
            ("suppression", L("suppression", "removal"), L("suppressions", "removals")),
            ("renommage", L("renommage", "rename"), L("renommages", "renames")),
        )
        parts = []
        for key, singular, plural in labels:
            n = int(counts.get(key, 0) or 0)
            if n:
                label = singular if n == 1 else plural
                parts.append(
                    f'<span class="day-breakdown-number">{n}</span> '
                    f'{html.escape(label)}'
                )
        return " · ".join(parts)

    def history_by_day():
        """G2.2 : un choix de date, puis les nouveautés de cette seule journée."""
        groups = {}
        for item in render_items(events):
            day_key, _ = day_info(item["dt"])
            group = groups.setdefault(day_key, {
                "items": [], "content": {"film": [], "serie": [], "episode": []},
                "count": 0, "counts": {}
            })
            if item["filter"] in group["content"]:
                group["content"][item["filter"]].append(item)
            else:
                group["items"].append(item["html"])
            group["count"] += int(item["count"])
            key = item["filter"]
            group["counts"][key] = group["counts"].get(key, 0) + int(item["count"])

        weekday_names = (
            ("lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim.")
            if lang == "fr" else
            ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
        )
        month_names = (
            ("janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.",
             "août", "sept.", "oct.", "nov.", "déc.")
            if lang == "fr" else
            ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug",
             "Sep", "Oct", "Nov", "Dec")
        )
        tiles = []
        panels = []
        empty_label = L(
            "Aucune nouveauté pour cette journée et cette sélection.",
            "No new items for this date and selection."
        )
        for offset in range(days):
            day_dt = start_today - timedelta(days=offset)
            day_key, day_label = day_info(day_dt)
            group = groups.get(day_key, {
                "items": [], "content": {"film": [], "serie": [], "episode": []},
                "count": 0, "counts": {}
            })
            total = int(group["count"])
            total_word = L("changement", "change") if total == 1 else L("changements", "changes")
            breakdown = day_breakdown(group["counts"])
            tile_weekday = (L("Auj.", "Today") if offset == 0 else
                            L("Hier", "Yesterday") if offset == 1 else
                            weekday_names[day_dt.weekday()])
            tile_month = month_names[day_dt.month - 1]
            tile_label = html.escape(f"{day_label} {day_dt.year}", quote=True)
            tiles.append(
                f'<button type="button" class="xwn-day-tile" data-day="{day_key}" '
                f'aria-label="{tile_label}" aria-pressed="false" title="{tile_label}">'
                '<span class="xwn-day-icon" aria-hidden="true">▦</span>'
                f'<span class="xwn-day-weekday">{html.escape(tile_weekday)}</span>'
                f'<span class="xwn-day-date"><strong>{day_dt.day}</strong> {html.escape(tile_month)}</span>'
                f'<span class="xwn-day-tile-count">{total}</span>'
                '</button>'
            )
            panels.append(
                f'<details class="day-group history-day" data-day="{day_key}">'
                '<summary>'
                f'<span class="day-label">{html.escape(day_label)}</span>'
                '<span class="day-summary">'
                f'<span class="day-count">{total} {total_word}</span>'
                f'<span class="day-breakdown">{breakdown}</span>'
                '</span></summary>'
                '<div class="day-body">'
                '<div class="xwn-day-content-heading">'
                f'<h3>{html.escape(day_label)}</h3>'
                f'<span class="xwn-day-content-count">{total} {total_word}</span>'
                '</div>'
                + "".join(render_content_categories(group["content"][kind], kind)
                          for kind in ("film", "serie", "episode")) + "".join(group["items"]) +
                f'<p class="xwn-day-empty" hidden>{html.escape(empty_label)}</p>'
                '</div></details>'
            )

        picker = (
            f'<div class="xwn-day-picker" data-period="{days}">'
            '<div class="xwn-day-picker-heading">'
            f'<span>{L("Choisir une journée", "Choose a date")}</span>'
            f'<span class="xwn-day-period-note">{days} {L("jours", "days")}</span>'
            '</div>'
            '<div class="xwn-day-picker-controls">'
            f'<button type="button" class="xwn-day-scroll" data-direction="-1" aria-label="{L("Jours précédents", "Previous dates")}">‹</button>'
            '<div class="xwn-day-rail" role="group" '
            f'aria-label="{L("Choix du jour", "Day selection")}">'
            + "".join(tiles) +
            '</div>'
            f'<button type="button" class="xwn-day-scroll" data-direction="1" aria-label="{L("Jours suivants", "Next dates")}">›</button>'
            '</div></div>'
        )
        # En mode recherche, cette ligne affiche les résultats sur TOUTE
        # la période ; la réglette des jours revient dès que le champ est vidé.
        search_summary = '<div class="xwn-period-search-summary" hidden role="status" aria-live="polite"></div>'
        return picker + search_summary + "".join(panels)

    def section(section_id, title, emoji, kinds, section_count, open_when_nonempty=False):
        # Ne pas afficher les sections sans changement.
        if not section_count:
            return ""

        open_attr = ""
        return (
            f'<details class="section" id="{section_id}"{open_attr}>'
            f'<summary>'
            f'<span class="summary-left"><span class="summary-icon">{emoji}</span>{title}</span>'
            f'<span class="summary-count">{section_count}</span>'
            f'</summary>'
            f'<div class="section-body">{cards(kinds)}</div>'
            f'</details>'
        )

    def watcher_errors_section():
        if not watcher_errors:
            return ""
        else:
            rows = []
            for item in reversed(watcher_errors):
                rows.append(
                    '<div class="watcher-error-line">'
                    f'<span class="watcher-error-time">{html.escape(fmt_dt(item.get("at")))}</span>'
                    f'<span>{html.escape(safe_text(item.get("message")))}</span>'
                    '</div>'
                )
            body = "".join(rows)

        return (
            '<details class="section watcher-errors">'
            '<summary>'
            f'<span class="summary-left"><span class="summary-icon">⚠️</span>{L("Erreurs de l’application", "Application errors")}</span>'
            f'<span class="summary-count">{len(watcher_errors)}</span>'
            '</summary>'
            f'<div class="section-body">{body}</div>'
            '</details>'
        )

    last_error = safe_text(meta.get("last_error", ""))
    api_ok = not bool(last_error)
    api_label = "API OK" if api_ok else L("API en erreur", "API error")
    api_class = "ok" if api_ok else "error"

    missing_lm = int(meta.get("series_missing_last_modified", "0") or 0)
    warnings = ""
    if missing_lm:
        warnings += (
            f'<div class="warning">⚠️ {missing_lm} {L("séries ne fournissent pas", "series do not provide")} '
            f'<code>last_modified</code>.</div>'
        )

    notif_status = L("Email activé", "Email enabled") if email_settings.get("enabled") else L("Désactivées", "Disabled")

    interval = safe_text(scan_status.get("interval_minutes", scan_settings.get("interval_minutes", 15)))
    duration = safe_text(meta.get("last_sync_duration_seconds", "—"))
    tabs = "".join(
        f'<a class="period-tab {"active" if days==d else ""}" href="/?days={d}&amp;view=news">'
        f'{L("Aujourd’hui", "Today") if d==1 else str(d)+" "+L("jours", "days")}</a>'
        for d in (1, 7, 30)
    )

    total_changes = len(events)

    country_display = ", ".join(enabled_country_labels) if enabled_country_labels else L("Aucun pays", "No country")

    if days == 1:
        events_markup = "".join([
            section("films", L("Films", "Movies"), "🎬", "movie", count("movie")),
            section("series", L("Nouvelles séries", "New series"), "📺", "series", count("series")),
            section("episodes", L("Nouveaux épisodes", "New episodes"), "▶️", "episode", count("episode")),
            section("categories", L("Nouvelles catégories", "New categories"), "🗂️", ("vod_category", "series_category"), count("vod_category", "series_category")),
            section("renommages", L("Catégories renommées", "Renamed categories"), "✏️", ("vod_category_renamed", "series_category_renamed"), count("vod_category_renamed", "series_category_renamed")),
            section("suppressions", L("Suppressions", "Removals"), "❌", ("movie_removed", "series_removed", "episode_removed", "vod_category_removed", "series_category_removed"), count("movie_removed", "series_removed", "episode_removed", "vod_category_removed", "series_category_removed")),
        ])
    else:
        events_markup = history_by_day()

    return f"""<!doctype html>
<html lang="{lang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(APP_NAME)}</title>
<link rel="icon" type="image/png" sizes="64x64" href="/favicon.png?v={html.escape(APP_VERSION)}">
<link rel="apple-touch-icon" href="/app-logo.png?v={html.escape(APP_VERSION)}">
<script>
(() => {{
    try {{
        const savedTheme = "dark";
        if (savedTheme === "light" || savedTheme === "dark") {{
            document.documentElement.setAttribute("data-theme", savedTheme);
        }}
    }} catch (_) {{}}
}})();
</script>
<style>
:root {{
    color-scheme: dark;

    --bg: #263f59;
    --bg-glow: rgba(190,211,231,.14);
    --panel: #304d68;
    --panel-2: #385875;

    --line: #263244;
    --line-strong: #35455d;
    --line-medium: #304158;
    --modal-border: #2b3950;
    --settings-line: #27344a;
    --control-border: #34445e;
    --control-border-soft: #2c3b53;
    --category-border: #293850;
    --country-enable-border: #2d3b53;
    --country-enable-bg: #151f30;
    --category-head-bg: #131e2e;
    --mini-border: #354761;
    --mini-bg: #1a2639;
    --category-hover-bg: #172337;

    --text: #f4f7fb;
    --text-soft: #c8d1dd;
    --text-bright: #e8edf5;
    --strong-text: #ffffff;
    --muted: #8e9caf;
    --muted-2: #8fa2bd;
    --muted-3: #8295b0;
    --label: #9cafc7;

    --accent: #c4d2df;
    --accent-soft: rgba(196,210,223,.18);

    --good: #38c793;
    --good-soft: rgba(56,199,147,.13);
    --good-border: #39765f;
    --good-border-strong: #4c9b7a;
    --good-panel: #173429;
    --good-panel-muted: #132a22;
    --good-panel-active: #1b3b2f;
    --good-text: #a8e8cf;
    --good-text-soft: #b9efd9;
    --good-text-strong: #d8f7e9;
    --good-hover: #204537;

    --warn: #e8a44a;
    --warn-soft: rgba(232,164,74,.13);
    --warn-border: rgba(232,164,74,.35);
    --warn-text: #f0c987;

    --danger: #ef6a76;
    --danger-soft: rgba(239,106,118,.13);
    --danger-border: #87404a;
    --danger-panel: #351a20;
    --danger-text: #ffc3ca;

    --hero-bg: linear-gradient(180deg, #42627e 0%, #304e69 100%);
    --toolbar-bg: linear-gradient(180deg, #3c5a75 0%, #29445f 100%);
    --card-bg: linear-gradient(180deg, #3b5a76 0%, #2c4862 100%);
    --section-bg: linear-gradient(180deg, #385672 0%, #29435d 100%);

    --glass-bg: rgba(255,255,255,.025);
    --day-bg: rgba(255,255,255,.018);
    --hover-bg-strong: rgba(255,255,255,.03);
    --code-bg: rgba(255,255,255,.05);
    --hairline: rgba(255,255,255,.055);
    --hairline-strong: rgba(255,255,255,.06);

    --shadow-card: 0 12px 32px rgba(0,0,0,.38);
    --shadow-stat: 0 12px 30px rgba(0,0,0,.40);
    --shadow-strong: 0 16px 42px rgba(0,0,0,.42);
    --shadow-inset: inset 0 1px 0 rgba(255,255,255,.07);
    --shadow-inset-soft: inset 0 1px 0 rgba(255,255,255,.055);
    --toast-shadow: 0 12px 35px rgba(0,0,0,.35);
    --modal-shadow: 0 24px 80px rgba(0,0,0,.45);

    --overlay: rgba(4,8,15,.78);
    --settings-bg: #0f1724;
    --settings-alt: #0c1420;
    --settings-section: #111d2c;
    --settings-section-2: #101a28;
    --settings-section-3: #111b29;

    --button-bg: #182235;
    --button-hover: #22304a;
    --button-text: #e9eef7;
    --secondary-bg: #172235;
    --secondary-text: #d9e2ef;
    --input-bg: #111b2b;
    --toggle-text: #dce5f1;
    --active-tab-bg: #1d2b43;
    --active-tab-text: #ffffff;

    --baseline-warning-border: #7d3b45;
    --baseline-warning-bg: #2a171b;
    --baseline-warning-text: #ff9da8;
    --baseline-reset-border: #7a5a2f;
    --baseline-reset-bg: #2a2115;
    --baseline-reset-text: #f1c981;
    --baseline-reset-hover: #382a18;

    --primary-border: #4d78ff;
    --primary-bg: #2e5ee8;
    --primary-text: #ffffff;

    --info-border: #3e6fa8;
    --info-bg: #172d47;
    --info-text: #b9dcff;
    --info-hover: #203d5f;

    --email-test-border: #4c6488;
    --email-test-bg: #18263b;
    --email-test-text: #d7e5fa;
    --email-test-hover: #22344f;

    --country-tab-text: #aebbd0;
    --mini-text: #cad5e5;
    --info-strong: #cbd7e6;
    --email-events-text: #c9d6e7;
}}
* {{ box-sizing: border-box; }}
html {{ scroll-behavior: smooth; scrollbar-gutter: stable; }}
body {{
    margin: 0;
    background:
        radial-gradient(circle at top right, var(--bg-glow), transparent 28rem),
        var(--bg);
    color: var(--text);
    font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
}}
button, input {{ font: inherit; }}
.wrap {{
    width: min(1180px, calc(100% - 28px));
    margin: 0 auto;
    padding: 24px 0 42px;
}}
.hero {{
    background: var(--hero-bg);
    border: 1px solid var(--line-strong);
    border-radius: 22px;
    padding: 20px;
    box-shadow:
        var(--shadow-strong),
        var(--shadow-inset);
}}
.hero-top {{
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 18px;
    flex-wrap: wrap;
}}
.eyebrow {{
    color: var(--muted);
    font-size: 12px;
    text-transform: uppercase;
    letter-spacing: .12em;
    font-weight: 800;
}}
h1 {{
    margin: 4px 0 6px;
    font-size: clamp(25px, 5vw, 36px);
    letter-spacing: -.035em;
}}

.toast-stack {{
    position:fixed;
    top:50%;
    left:50%;
    right:auto;
    transform:translate(-50%, -50%);
    z-index:20000;
    display:flex;
    flex-direction:column;
    gap:9px;
    width:min(380px, calc(100vw - 36px));
    pointer-events:none;
}}
.toast {{
    padding:12px 14px;
    border-radius:11px;
    border:1px solid var(--line);
    background:var(--panel-2);
    color:var(--text);
    box-shadow:var(--toast-shadow);
    font-size:13px;
    font-weight:700;
    line-height:1.4;
    opacity:0;
    transform:translateY(-8px);
    transition:opacity .18s ease, transform .18s ease;
}}
.toast.show {{
    opacity:1;
    transform:translateY(0);
}}
.toast.success {{
    border-color:var(--good-border);
    background:var(--good-panel);
    color:var(--good-text-soft);
}}
.toast.error {{
    border-color:var(--danger-border);
    background:var(--danger-panel);
    color:var(--danger-text);
}}
/* Fenetre de suivi: independante du layout des Parametres. */
.xwn-operation-backdrop {{
    position:fixed; inset:0; z-index:25000;
    display:none; align-items:center; justify-content:center;
    padding:20px; background:rgba(4,8,15,.74);
}}
.xwn-operation-backdrop.open {{ display:flex; }}
.xwn-operation-card {{
    width:min(480px, 100%); background:var(--panel-2); color:var(--text);
    border:1px solid var(--line); border-radius:16px;
    padding:26px; box-shadow:var(--modal-shadow); text-align:center;
}}
.xwn-operation-card h2 {{ margin:0 0 16px; font-size:21px; }}
.xwn-operation-message {{ line-height:1.55; font-size:14px; white-space:pre-line; }}
.xwn-operation-spinner {{
    display:block; margin:4px auto 18px; width:34px; height:34px;
    border:3px solid var(--line); border-top-color:var(--good-text);
    border-radius:50%; animation:xwn-progress-spin .85s linear infinite;
}}
@keyframes xwn-progress-spin {{ to {{ transform:rotate(360deg); }} }}
.xwn-operation-card.done .xwn-operation-spinner {{ display:none; }}
.xwn-operation-close {{ margin-top:20px; }}
.xwn-operation-close[hidden] {{ display:none; }}
html {{ scrollbar-gutter:stable; overflow-anchor:none; }}
.hero-sub {{
    color: var(--muted);
    font-size: 13px;
}}
.status-pill,
.language-switch {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    min-height: 34px;
    padding: 0 10px;
    border: 1px solid var(--line);
    border-radius: 999px;
    background: var(--glass-bg);
    color: var(--text);
    font-size: 12px;
    font-weight: 800;
    line-height: 1;
    white-space: nowrap;
}}
.status-dot {{
    width: 8px;
    height: 8px;
    border-radius: 99px;
    background: var(--good);
    box-shadow: 0 0 0 4px var(--good-soft);
}}
.status-pill.error .status-dot {{
    background: var(--danger);
    box-shadow: 0 0 0 4px var(--danger-soft);
}}
.status-pill.warn .status-dot {{
    background: var(--warn);
    box-shadow: 0 0 0 4px var(--warn-soft);
}}
.quick-status {{
    display: grid;
    grid-template-columns: repeat(4, minmax(0,1fr));
    gap: 9px;
    margin-top: 18px;
}}
.quick {{
    background: var(--card-bg);
    border: 1px solid var(--line-strong);
    border-radius: 14px;
    padding: 11px 12px;
    box-shadow:
        var(--shadow-card),
        var(--shadow-inset);
}}
.quick-label {{
    color: var(--muted);
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: .06em;
}}
.quick-value {{
    margin-top: 3px;
    font-weight: 780;
    font-size: 14px;
}}
.hero-actions {{
    display:flex;
    gap:8px;
    flex-wrap:wrap;
    align-items:center;
    justify-content:flex-end;
}}
.language-switch select {{
    border:0;
    outline:0;
    background:transparent;
    color:var(--text);
    font:inherit;
    font-size:12px;
    font-weight:800;
    cursor:pointer;
}}
.language-switch select option {{
    background:var(--panel);
    color:var(--text);
}}
.toolbar {{
    position: sticky;
    top: 0;
    z-index: 10;
    margin: 16px 0;
    padding: 10px;
    display: flex;
    flex-direction:column;
    gap: 9px;
    background: var(--toolbar-bg);
    backdrop-filter: blur(16px);
    border: 1px solid var(--line-medium);
    border-radius: 16px;
    box-shadow:
        var(--shadow-card),
        var(--shadow-inset-soft);
}}
.toolbar-main {{
    width:100%;
    display:flex;
    align-items:center;
    gap:9px;
}}
.periods, .filters {{
    display: flex;
    gap: 7px;
    flex-wrap: wrap;
}}
.filters {{ width:100%; }}
.period-tab, .filter-btn {{
    border: 1px solid var(--line);
    background: var(--panel);
    color: var(--text);
    text-decoration: none;
    border-radius: 10px;
    padding: 8px 11px;
    cursor: pointer;
    font-size: 13px;
}}
.period-tab.active, .filter-btn.active {{
    border-color: var(--accent);
    background: var(--accent-soft);
}}
.search {{
    min-width: 220px;
    flex: 1 1 260px;
    border: 1px solid var(--line);
    background: var(--panel);
    color: var(--text);
    border-radius: 10px;
    padding: 9px 12px;
    outline: none;
}}
.search:focus {{
    border-color: var(--accent);
    box-shadow: 0 0 0 3px var(--accent-soft);
}}
.stats {{
    display: grid;
    grid-template-columns: repeat(6, minmax(0,1fr));
    gap: 10px;
    margin-bottom: 16px;
}}
.stat {{
    display: flex;
    flex-direction: column;
    background: var(--card-bg);
    border: 1px solid var(--line-strong);
    border-radius: 14px;
    padding: 11px 12px;
    min-width: 0;
    box-shadow:
        var(--shadow-card),
        var(--shadow-inset);
}}
.stat strong {{
    order: 2;
    display: block;
    margin-top: 3px;
    font-size: 22px;
    line-height: 1.05;
    font-weight: 780;
}}
.stat span {{
    order: 1;
    color: var(--muted);
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: .06em;
}}
.section {{
    background: var(--section-bg);
    border: 1px solid var(--line-medium);
    border-radius: 17px;
    margin-bottom: 12px;
    overflow: hidden;
    box-shadow:
        var(--shadow-card),
        var(--shadow-inset-soft);
}}
.section > summary {{
    list-style: none;
    cursor: pointer;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    padding: 14px 15px;
    font-weight: 800;
    user-select: none;
}}
.section > summary::-webkit-details-marker {{ display: none; }}
.summary-left {{
    display: flex;
    align-items: center;
    gap: 9px;
}}
.summary-icon {{ font-size: 19px; }}
.summary-count {{
    min-width: 30px;
    text-align: center;
    border: 1px solid var(--line);
    background: var(--panel-2);
    border-radius: 999px;
    padding: 3px 8px;
    font-size: 12px;
}}
.section-body {{
    padding: 0 10px 10px;
}}
.day-group {{
    border: 1px solid var(--hairline);
    border-radius: 12px;
    background: var(--day-bg);
    margin: 8px 0;
    overflow: hidden;
}}
.day-group > summary {{
    list-style: none;
    cursor: pointer;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    padding: 11px 12px;
    user-select: none;
    transition: background .15s ease;
}}
.day-group > summary:hover {{ background: var(--hover-bg-strong); }}
.day-group > summary::-webkit-details-marker {{ display: none; }}
.day-label {{
    font-weight: 800;
    color: var(--text-bright);
}}
.day-label::before {{
    content: "›";
    display: inline-block;
    margin-right: 9px;
    color: var(--muted);
    transition: transform .15s ease;
}}
.day-group[open] .day-label::before {{ transform: rotate(90deg); }}
.day-summary {{
    display: flex;
    align-items: center;
    justify-content: flex-end;
    gap: 9px;
    min-width: 0;
}}
.day-count {{
    color: var(--text);
    border: 1px solid var(--line);
    background: var(--panel-2);
    border-radius: 999px;
    padding: 3px 8px;
    font-size: 11px;
    font-weight: 800;
    white-space: nowrap;
}}
.day-breakdown {{
    color: var(--muted);
    font-size: 12px;
    white-space: nowrap;
}}
.day-breakdown-number {{
    color:var(--strong-text);
    font-weight:800;
}}
.day-body {{
    border-top: 1px solid var(--hairline);
    padding: 5px 4px 6px;
}}
.event-card {{
    display: flex;
    align-items: flex-start;
    gap: 11px;
    padding: 11px;
    border-radius: 12px;
    transition: background .15s ease, transform .15s ease;
}}
.event-card:hover {{
    background: var(--glass-bg);
    transform: translateY(-1px);
}}
.event-card.hidden {{ display: none; }}
.event-icon {{
    width: 34px;
    height: 34px;
    border-radius: 10px;
    display: grid;
    place-items: center;
    background: var(--panel-2);
    flex: 0 0 auto;
}}
.event-main {{
    min-width: 0;
    flex: 1;
}}
.event-title-row {{
    display: flex;
    gap: 8px;
    justify-content: space-between;
    align-items: flex-start;
}}
.event-title {{
    font-weight: 780;
    overflow-wrap: anywhere;
}}
.event-subtitle {{
    color: var(--text-soft);
    font-size: 13px;
    margin-top: 3px;
}}
.event-meta {{
    color: var(--muted);
    font-size: 11px;
    margin-top: 5px;
}}
.event-season {{
    color: var(--text);
    font-weight: 800;
}}
.event-category {{
    display: inline-block;
    color: var(--text);
    background: var(--button-bg);
    border: 1px solid var(--modal-border);
    border-radius: 999px;
    padding: 2px 7px;
    font-size: 10px;
    font-weight: 750;
    letter-spacing: .02em;
    line-height: 1.25;
}}
.event-badge {{
    flex: 0 0 auto;
    border-radius: 999px;
    padding: 3px 7px;
    font-size: 10px;
    font-weight: 850;
    text-transform: uppercase;
    letter-spacing: .04em;
}}
.event-badge.add {{
    color: var(--good);
    background: var(--good-soft);
}}
.event-badge.rename {{
    color: var(--warn);
    background: var(--warn-soft);
}}
.event-badge.remove {{
    color: var(--danger);
    background: var(--danger-soft);
}}
.empty-state {{
    color: var(--muted);
    font-size: 13px;
    padding: 10px 5px 13px;
}}
.system {{
    margin-top: 17px;
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 10px;
}}
.system-value {{
    color:var(--strong-text);
    font-weight:700;
}}
.system-card {{
    background: var(--card-bg);
    border: 1px solid var(--line-strong);
    border-radius: 16px;
    padding: 14px;
    color: var(--muted);
    font-size: 12px;
    line-height: 1.75;
    box-shadow:
        var(--shadow-stat),
        var(--shadow-inset);
}}
.system-card b {{ color: var(--text); }}
.watcher-errors {{
    margin-top: 12px;
}}
.watcher-error-line {{
    display: grid;
    grid-template-columns: 125px 1fr;
    gap: 12px;
    padding: 10px 2px;
    border-bottom: 1px solid var(--hairline-strong);
    color: var(--warn-text);
    font-size: 12px;
    line-height: 1.45;
}}
.watcher-error-line:last-child {{
    border-bottom: 0;
}}
.watcher-error-time {{
    color: var(--muted);
    white-space: nowrap;
}}

.warning {{
    margin-top: 10px;
    padding: 11px;
    border: 1px solid var(--warn-border);
    border-radius: 12px;
    background: var(--warn-soft);
    color: var(--warn-text);
    font-size: 12px;
}}
code {{
    background: var(--code-bg);
    padding: 2px 5px;
    border-radius: 5px;
}}
.no-results {{
    display: none;
    text-align: center;
    color: var(--muted);
    padding: 26px 10px;
}}
.no-results.visible {{ display: block; }}

@media (max-width: 980px) {{
    .stats {{ grid-template-columns: repeat(3, minmax(0,1fr)); }}
    .quick-status {{ grid-template-columns: repeat(2, minmax(0,1fr)); }}
}}
@media (max-width: 680px) {{
    .wrap {{ width: min(100% - 18px, 1180px); padding-top: 10px; }}
    .hero {{ border-radius: 17px; padding: 16px; }}
    .stats {{ grid-template-columns: repeat(2, minmax(0,1fr)); }}
    .toolbar {{ position: static; }}
    .toolbar-main {{ flex-wrap:wrap; }}
    .periods {{ order:1; }}
    .search {{ order:3; flex-basis:100%; width:100%; }}
    .hero-actions {{ justify-content:flex-start; }}
    .system {{ grid-template-columns: 1fr; }}
    .event-title-row {{ display: block; }}
    .event-badge {{ display: inline-block; margin-top: 5px; }}
    .day-group > summary {{ align-items: flex-start; }}
    .day-summary {{ align-items: flex-end; flex-direction: column; gap: 4px; }}
    .day-breakdown {{ white-space: normal; text-align: right; }}
}}


/* Confirmation de reconstruction - indépendante de la mise en page Paramètres. */
.baseline-confirm-modal {{ z-index: 11000; }}
.baseline-confirm-modal.open {{ display: flex; }}
.baseline-confirm-modal .baseline-confirm-card {{
    width: min(540px, 94vw); max-height: 90vh; overflow-y: auto;
    background: linear-gradient(180deg, #375771 0%, #2d4b65 100%);
    border: 1px solid #82a0b6; color: #f0f6fa;
}}
.baseline-confirm-modal .modal-head {{ background: linear-gradient(180deg, #44647f 0%, #35556f 100%); }}
.baseline-confirm-modal .modal-head h2 {{ font-size: 19px; line-height: 1.3; }}
.baseline-confirm-content {{ padding: 22px 24px 12px; }}
.baseline-confirm-caption {{ color: #c5d9e8; font-size: 12px; letter-spacing: .06em; text-transform: uppercase; }}
.baseline-confirm-country {{ font-size: 21px; font-weight: 750; margin: 6px 0 18px; overflow-wrap: anywhere; }}
.baseline-confirm-warning {{ border: 2px solid #ff5964; border-radius: 10px; background: #31516c; color: #ff3030; padding: 14px 16px; line-height: 1.5; }}
.baseline-confirm-warning p {{ margin: 9px 0 0; font-size: 14px; color: #E8F1F8; }}
.baseline-confirm-icon {{ color: initial; }}
.baseline-confirm-actions {{ display: flex; justify-content: flex-end; gap: 10px; padding: 16px 24px 22px; flex-wrap: wrap; }}
.baseline-confirm-actions button {{ cursor: pointer; min-height: 40px; padding: 9px 15px; border-radius: 9px; font-weight: 700; }}
.baseline-confirm-submit {{ color: #f8fafc; background: #315d7c; border: 1px solid #9db8cb; }}
.baseline-confirm-submit:hover {{ background: #47728f; }}
.baseline-confirm-modal :focus-visible {{ outline: 2px solid #e4f2ff; outline-offset: 3px; }}
@media (max-width: 600px) {{ .baseline-confirm-actions button {{ flex: 1 1 auto; }} }}

/* --- Paramètres Pays / Catégories --- */
.modal {{ position:fixed; inset:0; background:var(--overlay); display:none; align-items:center; justify-content:center; padding:20px; z-index:9999; }}
.modal.open {{ display:flex; }}
.modal-card {{ width:min(1120px,96vw); max-height:92vh; overflow:hidden; background:var(--settings-bg); border:1px solid var(--modal-border); border-radius:18px; box-shadow:var(--modal-shadow); display:flex; flex-direction:column; }}
.modal-head {{ display:flex; justify-content:space-between; align-items:center; padding:18px 20px; border-bottom:1px solid var(--settings-line); }}
.modal-head h2 {{ margin:2px 0 0; font-size:22px; }}
.modal-close {{ width:38px; height:38px; border-radius:10px; border:1px solid var(--control-border); background:var(--button-bg); color:var(--strong-text); font-size:25px; cursor:pointer; }}
#settingsForm {{ display:flex; flex-direction:column; flex:1 1 auto; min-height:0; overflow-y:auto; overscroll-behavior:contain; }}
.settings-tools {{ padding:14px 20px; border-bottom:1px solid var(--settings-line); }}
.settings-search {{ width:100%; padding:11px 12px; border-radius:10px; border:1px solid var(--control-border); background:var(--input-bg); color:var(--strong-text); }}
.settings-hint {{ color:var(--muted-2); font-size:12px; margin-top:8px; }}
.baseline-warning {{
    margin-top:9px;
    padding:9px 11px;
    border:2px solid #FF5964;
    border-radius:9px;
    background:#31516C;
    color:#E8F1F8;
    font-size:12px;
    font-weight:700;
    line-height:1.45;
}}
.baseline-warning strong {{ color: #FF3030; }}
.settings-layout {{ display:grid; grid-template-columns:220px 1fr; min-height:460px; overflow:hidden; flex:0 0 auto; }}
.country-tabs {{ padding:10px; border-right:1px solid var(--settings-line); overflow:auto; background:var(--settings-alt); }}
.country-tab {{ width:100%; display:flex; justify-content:space-between; gap:8px; border:0; background:transparent; color:var(--country-tab-text); padding:10px 11px; border-radius:9px; cursor:pointer; text-align:left; }}
.country-tab span {{ opacity:.6; }}
.country-tab.active {{ background:var(--active-tab-bg); color:var(--active-tab-text); }}
.country-tab.monitored {{
    background:var(--good-panel-muted);
    color:var(--good-text);
    box-shadow:inset 0 0 0 1px var(--good-border);
}}
.country-tab.monitored span {{
    color:var(--good-text);
    opacity:.9;
}}
.country-tab.monitored.active {{
    background:var(--good-panel-active);
    color:var(--good-text-strong);
    box-shadow:inset 0 0 0 1px var(--good-border-strong);
}}
.country-content {{ overflow:auto; padding:16px 18px 22px; }}
.country-panel {{ display:none; }}
.country-panel.active {{ display:block; }}
.country-enable {{ margin-bottom:14px; padding:12px 14px; background:var(--country-enable-bg); border:1px solid var(--country-enable-border); border-radius:10px; display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; }}
.baseline-reset-btn {{ border:1px solid var(--baseline-reset-border); background:var(--baseline-reset-bg); color:var(--baseline-reset-text); border-radius:8px; padding:7px 10px; font-size:12px; font-weight:700; cursor:pointer; }}
.baseline-reset-btn:hover {{ background:var(--baseline-reset-hover); }}
.category-grid {{ display:grid; grid-template-columns:1fr 1fr; gap:16px; }}
.category-column {{ min-width:0; border:1px solid var(--category-border); border-radius:12px; overflow:hidden; }}
.category-column-head {{ display:flex; justify-content:space-between; align-items:center; gap:8px; padding:11px 12px; background:var(--category-head-bg); }}
.category-column-head span {{ display:flex; gap:5px; }}
.mini-select {{ border:1px solid var(--mini-border); background:var(--mini-bg); color:var(--mini-text); border-radius:7px; padding:4px 7px; font-size:11px; cursor:pointer; }}
.category-list {{ max-height:360px; overflow:auto; padding:8px; }}
.category-option {{ display:flex; gap:8px; align-items:flex-start; padding:7px 8px; border-radius:7px; cursor:pointer; font-size:13px; }}
.category-option:hover {{ background:var(--category-hover-bg); }}
.category-option input {{ margin-top:2px; }}
.settings-empty {{ color:var(--muted-2); padding:20px; }}
.settings-empty.small {{ padding:10px; font-size:12px; }}
.modal-actions {{ display:flex; justify-content:flex-end; gap:9px; padding:14px 20px; border-top:1px solid var(--settings-line); background:var(--settings-alt); position:sticky; bottom:0; z-index:20; flex-shrink:0; }}
.secondary-btn,.save-btn {{ border-radius:9px; padding:10px 14px; font-weight:700; cursor:pointer; }}
.secondary-btn {{ border:1px solid var(--control-border); background:var(--secondary-bg); color:var(--secondary-text); }}
.save-btn {{ border:1px solid var(--primary-border); background:var(--primary-bg); color:var(--primary-text); }}
.scan-settings {{ padding:16px 20px; border-top:1px solid var(--settings-line); background:var(--settings-section); }}
.scan-settings-head {{ display:flex; align-items:center; justify-content:space-between; gap:12px; margin-bottom:12px; flex-wrap:wrap; }}
.scan-settings-head h3 {{ margin:2px 0 0; font-size:17px; }}
.scan-now-btn {{ border:1px solid var(--info-border); background:var(--info-bg); color:var(--info-text); border-radius:9px; padding:8px 11px; font-weight:750; cursor:pointer; }}
.scan-now-btn:hover {{ background:var(--info-hover); }}
.scan-now-btn:disabled {{ opacity:.65; cursor:default; }}
.scan-grid {{ display:grid; grid-template-columns:1.4fr 1fr; gap:10px; align-items:end; }}
.scan-grid label {{ display:flex; flex-direction:column; gap:6px; color:var(--label); font-size:12px; }}
.scan-grid select,.scan-grid input[type="number"] {{ width:100%; border:1px solid var(--control-border); background:var(--input-bg); color:var(--strong-text); border-radius:9px; padding:9px 10px; }}
.scan-custom-hidden {{ display:none !important; }}
.scan-custom-visible {{ display:flex !important; }}
.scan-info {{ color:var(--muted-3); font-size:11px; margin-top:10px; line-height:1.5; }}
.scan-info strong {{ color:var(--info-strong); }}
.backup-settings {{ padding:16px 20px; border-top:1px solid var(--settings-line); background:var(--settings-section-2); }}
.backup-settings-head {{ display:flex; align-items:center; justify-content:space-between; gap:12px; margin-bottom:12px; flex-wrap:wrap; }}
.backup-settings-head h3 {{ margin:2px 0 0; font-size:17px; }}
.backup-grid {{ display:grid; grid-template-columns:1.4fr 1fr .8fr 1fr; gap:10px; align-items:end; }}
.backup-grid label {{ display:flex; flex-direction:column; gap:6px; color:var(--label); font-size:13px; }}
.backup-grid select,.backup-grid input[type="time"],.backup-grid input[type="number"] {{ width:100%; border:1px solid var(--control-border); background:var(--input-bg); color:var(--strong-text); border-radius:9px; padding:9px 10px; }}
.backup-toggle {{ flex-direction:row !important; align-items:center; gap:9px !important; min-height:39px; padding:9px 10px; border:1px solid var(--control-border-soft); border-radius:9px; background:var(--input-bg); color:var(--toggle-text) !important; }}
.backup-keep {{ display:flex; align-items:center; gap:7px; }}
.backup-keep span {{ white-space:nowrap; }}
.backup-info {{ color:var(--muted-3); font-size:13px; margin-top:10px; line-height:1.5; }}
.backup-info strong {{ color:var(--info-strong); }}
.email-settings {{ padding:16px 20px; border-top:1px solid var(--settings-line); background:var(--settings-section-3); }}
.email-settings-head {{ display:flex; align-items:center; justify-content:space-between; gap:12px; margin-bottom:12px; flex-wrap:wrap; }}
.email-settings-head h3 {{ margin:2px 0 0; font-size:17px; }}
.email-test-btn {{ border:1px solid var(--email-test-border); background:var(--email-test-bg); color:var(--email-test-text); border-radius:9px; padding:8px 11px; font-weight:750; cursor:pointer; }}
.email-test-btn:hover {{ background:var(--email-test-hover); }}
.email-grid {{ display:grid; grid-template-columns:1.25fr 1.25fr .55fr .85fr; gap:10px; align-items:end; }}
.email-grid label {{ display:flex; flex-direction:column; gap:6px; color:var(--label); font-size:12px; }}
.email-grid input,.email-grid select {{ width:100%; border:1px solid var(--control-border); background:var(--input-bg); color:var(--strong-text); border-radius:9px; padding:9px 10px; box-sizing:border-box; }}
.email-toggle {{ flex-direction:row !important; align-items:center; gap:9px !important; min-height:39px; padding:9px 10px; border:1px solid var(--control-border-soft); border-radius:9px; background:var(--input-bg); color:var(--toggle-text) !important; }}
.email-toggle input {{ width:auto !important; }}
.email-events {{ display:flex; gap:10px 16px; flex-wrap:wrap; margin-top:12px; padding:10px 12px; border:1px solid var(--control-border-soft); border-radius:9px; background:var(--settings-section-2); color:var(--email-events-text); font-size:12px; }}
.email-events > span {{ color:var(--muted-2); font-weight:700; width:100%; }}
.email-events label {{ display:flex; align-items:center; gap:6px; }}
.email-info {{ color:var(--muted-3); font-size:11px; margin-top:10px; line-height:1.5; }}
@media (max-width: 1050px) {{ .email-grid {{ grid-template-columns:1fr 1fr; }} }}
@media (max-width: 900px) {{ .backup-grid {{ grid-template-columns:1fr 1fr; }} .scan-grid {{ grid-template-columns:1fr 1fr; }} }}
@media (max-width: 760px) {{
  .settings-layout {{ grid-template-columns:1fr; min-height:520px; }}
  .country-tabs {{ display:flex; gap:6px; border-right:0; border-bottom:1px solid var(--settings-line); overflow:auto; }}
  .country-tab {{ width:auto; min-width:max-content; }}
  .category-grid {{ grid-template-columns:1fr; }}
  .backup-grid {{ grid-template-columns:1fr; }}
  .scan-grid {{ grid-template-columns:1fr; }}
  .email-grid {{ grid-template-columns:1fr; }}
}}
/* Structure à navigation latérale */
.wrap {{
    width: calc(100% - 28px);
    max-width: 1920px;
    padding: 14px 0 24px;
}}
.xwn-layout {{
    display: grid;
    grid-template-columns: 248px minmax(0, 1fr);
    align-items: stretch;
}}
.xwn-sidebar {{
    position: sticky;
    top: 14px;
    align-self: start;
    height: calc(100vh - 28px);
    display: flex;
    flex-direction: column;
    padding: 28px 15px 20px;
    background: linear-gradient(145deg, #365b79, #243e57);
    border: 1px solid #7994aa;
    border-right: 5px ridge #bfceda;
    border-radius: 18px 0 0 18px;
    box-shadow: inset 0 1px rgba(255,255,255,.25),
                0 10px 24px rgba(0,0,0,.15);
}}
.xwn-brand {{
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 0 3px 23px;
    border-bottom: 1px solid #7894ab;
}}
.xwn-brand-logo {{
    width: 43px;
    height: 43px;
    object-fit: contain;
}}
.xwn-brand strong {{
    display: block;
    font-size: 15px;
    line-height: 1.3;
    color: #f5f8fc;
}}
.xwn-brand small {{
    display: block;
    margin-top: 5px;
    color: #c8d8e6;
    font-size: 11px;
}}
.xwn-side-nav {{
    display: flex;
    flex-direction: column;
    gap: 8px;
    margin-top: 24px;
}}
.xwn-side-link {{
    display: flex;
    width: 100%;
    align-items: center;
    gap: 12px;
    padding: 12px;
    background: transparent;
    border: 1px solid transparent;
    border-radius: 10px;
    color: #ecf3f9;
    text-align: left;
    text-decoration: none;
    font-size: 14px;
    font-weight: 600;
    cursor: pointer;
}}
.xwn-side-link span {{
    display: inline-block;
    width: 23px;
    font-size: 21px;
    text-align: center;
}}
.xwn-side-link:hover,
.xwn-side-link.active {{
    background: linear-gradient(180deg, #708fa9, #4c6b86);
    border-color: #a7bdce;
    box-shadow: inset 0 1px rgba(255,255,255,.3);
}}
.xwn-side-bottom {{
    margin-top: auto;
}}
.xwn-metal-button {{
    width: 100%;
    padding: 12px 8px;
    border: 1px solid #e8f0f6;
    border-radius: 10px;
    background: linear-gradient(180deg,
        #f4f7fa 0%, #d7e1e9 42%,
        #a7b9c9 55%, #879eaf 100%);
    color: #243a4d;
    font-weight: 750;
    cursor: pointer;
    box-shadow: inset 0 2px 2px rgba(255,255,255,.8),
                0 4px 11px rgba(0,0,0,.24);
}}
.xwn-metal-button:hover {{
    filter: brightness(1.09);
}}
.xwn-main {{
    position: relative;
    min-width: 0;
    min-height: calc(100vh - 28px);
    padding: 37px 29px;
    background: linear-gradient(145deg,
        #365a78, #2d4d69 60%, #25415c);
    border: 5px ridge #b9cad8;
    border-left: 0;
    border-radius: 0 20px 20px 0;
    box-shadow: inset 0 2px rgba(255,255,255,.23),
                0 12px 28px rgba(0,0,0,.23);
}}
.xwn-screw {{
    position: absolute;
    z-index: 15;
    width: 23px;
    height: 23px;
    border: 2px solid #667d90;
    border-radius: 50%;
    background: radial-gradient(circle at 30% 23%,
        #ffffff, #dae4ed 38%, #91a5b6 72%, #526b80);
    box-shadow: 0 2px 4px rgba(0,0,0,.55),
                inset 0 1px 2px rgba(255,255,255,.8);
    pointer-events: none;
}}
.xwn-screw::before,
.xwn-screw::after {{
    content: "";
    position: absolute;
    top: 50%;
    left: 50%;
    background: #455e72;
    box-shadow: 0 1px rgba(255,255,255,.5);
    transform: translate(-50%, -50%);
}}
.xwn-screw::before {{
    width: 12px;
    height: 3px;
}}
.xwn-screw::after {{
    width: 3px;
    height: 12px;
}}
.xwn-tl {{ top: 8px; left: 9px; }}
.xwn-tr {{ top: 8px; right: 9px; }}
.xwn-bl {{ bottom: 8px; left: 9px; }}
.xwn-br {{ bottom: 8px; right: 9px; }}

@media (max-width: 1100px) {{
    .xwn-layout {{
        grid-template-columns: 205px minmax(0, 1fr);
    }}
    .xwn-main {{
        padding: 32px 16px;
    }}
}}
@media (max-width: 700px) {{
    .xwn-layout {{ display: block; }}
    .xwn-sidebar {{
        position: static;
        height: auto;
        border-right: 1px solid #7994aa;
        border-bottom: 5px ridge #bfceda;
        border-radius: 16px 16px 0 0;
    }}
    .xwn-side-bottom {{ margin-top: 20px; }}
    .xwn-main {{
        min-height: 0;
        border-left: 5px ridge #b9cad8;
        border-radius: 0 0 16px 16px;
        padding: 33px 12px;
    }}
}}


/* Cadre metallique commun */

.xwn-layout {{
    position: relative;
    min-height: calc(100vh - 28px);
    border: 5px ridge #c1d0dc;
    border-radius: 21px;
    background: #294762;
    box-shadow:
        inset 0 2px 2px rgba(255,255,255,.25),
        0 12px 30px rgba(0,0,0,.26);
}}

/* Une seule bordure exterieure */
.xwn-sidebar {{
    top: 0;
    height: calc(100vh - 38px);
    border: 0;
    border-radius: 16px 0 0 16px;
    box-shadow: none;
    padding-top: 37px;
}}

.xwn-main {{
    border: 0;
    border-radius: 0 16px 16px 0;
    min-height: calc(100vh - 38px);
    box-shadow: none;
}}

/* Separateur flottant, a 20px des extremites */
.xwn-layout::before {{
    content: "";
    position: absolute;
    z-index: 3;
    top: 20px;
    bottom: 20px;
    left: 248px;
    width: 6px;
    transform: translateX(-50%);
    border-radius: 6px;
    background: linear-gradient(
        90deg,
        #526c81 0%,
        #a6b8c8 19%,
        #f2f6fa 42%,
        #a1b5c5 67%,
        #516d84 100%
    );
    box-shadow:
        2px 0 5px rgba(0,0,0,.28),
        -1px 0 3px rgba(255,255,255,.17);
    pointer-events: none;
}}

/* Les quatre vis appartiennent au cadre commun */
.xwn-layout > .xwn-screw {{
    z-index: 5;
}}
.xwn-layout > .xwn-tl {{
    top: 8px;
    left: 8px;
}}
.xwn-layout > .xwn-tr {{
    top: 8px;
    right: 8px;
}}
.xwn-layout > .xwn-bl {{
    bottom: 8px;
    left: 8px;
}}
.xwn-layout > .xwn-br {{
    bottom: 8px;
    right: 8px;
}}

/* Badge de version */
.xwn-brand {{
    align-items: flex-start;
}}
.xwn-version-badge {{
    display: inline-block !important;
    width: fit-content;
    margin-top: 8px !important;
    padding: 4px 10px;
    border: 1px solid #e1eaf2;
    border-radius: 999px;
    background: linear-gradient(
        180deg,#edf3f8,#b8cad9 55%,#899eaf
    );
    color: #233e55 !important;
    font-size: 11px !important;
    font-weight: 800;
    box-shadow: inset 0 1px rgba(255,255,255,.85);
}}

/* Decoupe propre de l'habillage du logo */
.xwn-brand-logo {{
    border-radius: 13px;
    clip-path: inset(0 round 13px);
    background: transparent;
    box-shadow: none;
}}

/* Titre de page a droite */
.xwn-page-title {{
    margin: 4px 0 6px;
    color: var(--text);
    font-size: clamp(26px,3vw,34px);
    font-weight: 800;
    letter-spacing: -.025em;
}}

/* Adaptation a la largeur de l'ecran */
@media (max-width: 1100px) {{
    .xwn-layout::before {{
        left: 205px;
    }}
}}
@media (max-width: 700px) {{
    .xwn-layout {{
        display: block;
        min-height: 0;
    }}
    .xwn-layout::before {{
        display: none;
    }}
    .xwn-sidebar {{
        position: static;
        height: auto;
        padding-top: 32px;
        border: 0;
        border-radius: 16px 16px 0 0;
    }}
    .xwn-main {{
        min-height: 0;
        border: 0;
        border-radius: 0 0 16px 16px;
    }}
}}


/* Ajustements de finition */

.xwn-layout {{
    overflow: hidden;
}}

.xwn-sidebar {{
    padding-bottom: 26px;
}}

.xwn-side-bottom {{
    padding: 0 4px 6px;
}}

.xwn-metal-button {{
    width: 100%;
    margin: 0 auto;
    border-radius: 12px;
}}

.xwn-main {{
    background-clip: padding-box;
}}

/* Barre séparatrice : plus épaisse et plus courte */
.xwn-layout::before {{
    top: 30px;
    bottom: 30px;
    width: 8px;
    border-radius: 8px;
}}

/* Ajustement responsive */
@media (max-width: 1100px) {{
    .xwn-layout::before {{
        top: 26px;
        bottom: 26px;
        width: 8px;
    }}
}}

@media (max-width: 700px) {{
    .xwn-sidebar {{
        padding-bottom: 18px;
    }}
    .xwn-side-bottom {{
        padding: 0;
    }}
}}


/* Typographie technique */

/* Police principale locale : pas de chargement externe ni de changement tardif de police. */
body {{
    font-family:
        "Segoe UI",
        Arial,
        sans-serif;
    font-weight: 400;
    letter-spacing: 0;
}}

/* En-tête : titre puis sous-titre */
.hero-top > div:first-child {{
    display: flex;
    flex-direction: column;
    align-items: flex-start;
}}

.hero-top .xwn-page-title {{
    order: 1;
    margin: 0 0 7px;
    font-family: inherit;
    font-size: clamp(29px, 2.4vw, 36px);
    font-weight: 600;
    line-height: 1.18;
    letter-spacing: -.025em;
}}

.hero-top .eyebrow {{
    order: 2;
    margin-bottom: 5px;
    font-size: 12px;
    font-weight: 500;
    letter-spacing: .075em;
    text-transform: none;
    color: var(--text-soft);
}}

.hero-top .hero-sub {{
    order: 3;
    font-size: 13px;
    font-weight: 400;
    letter-spacing: 0;
}}

/* Informations de surveillance */
.quick-label {{
    font-family: inherit;
    font-size: 12px;
    font-weight: 500;
    letter-spacing: .035em;
}}

.quick-value {{
    font-family: inherit;
    font-weight: 600;
    letter-spacing: 0;
}}

/* Identité de l'application à gauche */
.xwn-brand strong {{
    font-family: inherit;
    font-weight: 600;
    letter-spacing: -.015em;
    font-size: 15px;
}}

/* Navigation latérale */
.xwn-side-link {{
    font-family: inherit;
    font-weight: 500;
    letter-spacing: 0;
}}

/* Boutons et contrôles */
button, input, select {{
    font-family: inherit;
}}

/* Conservation de la hiérarchie sur petit écran */
@media (max-width: 700px) {{
    .hero-top .xwn-page-title {{
        font-size: 28px;
    }}
}}


/* Raccords du cadre */

/* Cadre exterieur continu */
.xwn-layout {{
    border: 4px solid #c5d3df;
    border-radius: 21px;
    overflow: hidden;
    background: #294762;
    box-shadow:
        inset 0 0 0 2px #6c8499,
        inset 0 2px 3px rgba(255,255,255,.25),
        0 12px 30px rgba(0,0,0,.26);
}}

/* Supprimer les arrondis des colonnes interieures */
.xwn-sidebar {{
    border: 0;
    border-radius: 0;
    box-shadow: none;
}}

.xwn-main {{
    border: 0;
    border-radius: 0;
    background-clip: border-box;
    box-shadow: none;
}}

/* Ecarter davantage le bouton de la vis inferieure */
.xwn-side-bottom {{
    margin-bottom: 32px;
}}

/* Conserver les vis au-dessus des fonds */
.xwn-layout > .xwn-screw {{
    z-index: 20;
}}

/* Adaptation sur telephone */
@media (max-width: 700px) {{
    .xwn-sidebar,
    .xwn-main {{
        border: 0;
        border-radius: 0;
    }}

    .xwn-side-bottom {{
        margin-bottom: 0;
    }}
}}


/* Vue generale */

/* L'en-tete devient une zone ouverte */
.xwn-main .hero {{
    background: transparent;
    border: 0;
    border-radius: 0;
    box-shadow: none;
    padding: 7px 5px 0;
}}

/* Espacement entre le titre et la vue generale */
.xwn-main .hero-top {{
    margin-bottom: 25px;
}}

.xwn-overview-heading {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 0;
    padding: 11px 18px;
    background: linear-gradient(
        180deg,#52718b,#3e607b
    );
    border: 1px solid #7998af;
    border-bottom: 0;
    border-radius: 15px 15px 0 0;
}}

.xwn-overview-heading h2 {{
    margin: 0;
    color: #f0f5fa;
    font-size: 19px;
    font-weight: 600;
    letter-spacing: -.015em;
}}

/* Un bandeau commun pour toutes les informations */
.xwn-main .quick-status {{
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 0;
    margin: 0 0 19px;
    padding: 18px 10px;
    background: linear-gradient(
        180deg,#365a77,#2b4863
    );
    border: 1px solid #7998af;
    border-radius: 0 0 15px 15px;
    box-shadow:
        inset 0 1px rgba(255,255,255,.12),
        0 7px 15px rgba(0,0,0,.12);
}}

/* Informations : plus de cartes individuelles */
.xwn-main .quick-status .quick {{
    min-width: 0;
    padding: 5px 16px;
    margin: 0;
    background: transparent;
    background-image: none;
    border: 0;
    border-radius: 0;
    box-shadow: none;
}}

/* Simple trait entre les informations */
.xwn-main .quick-status .quick:not(:last-child) {{
    border-right: 1px solid rgba(201,218,231,.34);
}}

.xwn-main .quick-label {{
    color: #c4d6e5;
    font-size: 12px;
    font-weight: 500;
    letter-spacing: .025em;
}}

.xwn-main .quick-value {{
    margin-top: 5px;
    color: #f7fafc;
    font-size: 17px;
    font-weight: 600;
    line-height: 1.3;
}}

/* Adaptation aux ecrans moins larges */
@media (max-width: 1150px) {{
    .xwn-main .quick-status {{
        grid-template-columns: repeat(2, minmax(0,1fr));
        row-gap: 12px;
    }}
    .xwn-main .quick-status .quick:nth-child(2) {{
        border-right: 0;
    }}
}}
@media (max-width: 700px) {{
    .xwn-main .quick-status {{
        grid-template-columns: 1fr;
    }}
    .xwn-main .quick-status .quick {{
        border-right: 0 !important;
        padding: 9px 12px;
    }}
    .xwn-main .quick-status .quick:not(:last-child) {{
        border-bottom: 1px solid rgba(201,218,231,.22);
    }}
}}


/* Compteurs interactifs */

.xwn-stats-heading {{
    display: flex;
    align-items: baseline;
    gap: 14px;
    margin: 22px 2px 12px;
}}

.xwn-stats-heading h2 {{
    margin: 0;
    font-size: 20px;
    font-weight: 600;
    color: #f0f5fa;
}}

.xwn-stats-heading span {{
    color: #c3d5e5;
    font-size: 12px;
}}

.xwn-interactive-stats .xwn-stat-button {{
    appearance: none;
    font-family: inherit;
    text-align: left;
    color: var(--text);
    cursor: pointer;
    transition:
        transform .18s ease,
        border-color .18s ease,
        box-shadow .18s ease,
        background .18s ease;
}}

.xwn-interactive-stats .xwn-stat-button:hover {{
    transform: translateY(-2px);
    border-color: #c3d4e2;
    box-shadow:
        0 8px 18px rgba(0,0,0,.24),
        inset 0 1px rgba(255,255,255,.24);
}}

.xwn-interactive-stats .xwn-stat-button.is-selected {{
    border: 2px solid #d5e1eb;
    background: linear-gradient(
        180deg,#527491,#365774
    );
    box-shadow:
        inset 0 2px rgba(255,255,255,.28),
        0 6px 16px rgba(0,0,0,.24);
}}

.xwn-interactive-stats .xwn-stat-button:focus-visible {{
    outline: 3px solid #e8f1f8;
    outline-offset: 3px;
}}

.xwn-interactive-stats .xwn-stat-button strong {{
    color: #f8fafc;
}}

/* Retrouver l'effet flottant de Vue générale */
.xwn-overview-heading {{
    box-shadow:
        inset 0 1px rgba(255,255,255,.24);
}}

.xwn-main .quick-status {{
    box-shadow:
        inset 0 1px rgba(255,255,255,.12),
        0 10px 24px rgba(0,0,0,.27);
}}


/* Apercu des derniers ajouts */

.xwn-home-content {{
    display: grid;
    grid-template-columns: minmax(0, 1.8fr) minmax(260px, 1fr);
    gap: 18px;
    align-items: start;
    margin-top: 20px;
}}

.xwn-recent-panel,
.xwn-catalog-panel {{
    min-width: 0;
    border: 1px solid #819bb0;
    border-radius: 16px;
    background: linear-gradient(180deg, #3e607d, #2b4965);
    box-shadow:
        inset 0 1px rgba(255,255,255,.22),
        0 11px 25px rgba(0,0,0,.24);
    overflow: hidden;
}}

.xwn-content-heading {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 12px;
    padding: 14px 17px;
    border-bottom: 1px solid rgba(208,225,239,.28);
    background: rgba(255,255,255,.035);
}}

.xwn-content-heading h2 {{
    margin: 0;
    color: #f3f7fb;
    font-size: 19px;
    font-weight: 600;
}}

.xwn-view-all {{
    border: 1px solid #e6eef5;
    border-radius: 9px;
    padding: 9px 13px;
    background: linear-gradient(
        180deg,#f3f7fa,#c7d6e2 55%,#94a9bb
    );
    color: #243d52;
    font-weight: 650;
    cursor: pointer;
    box-shadow: inset 0 1px rgba(255,255,255,.9),
                0 3px 8px rgba(0,0,0,.18);
}}

.xwn-view-all:hover {{
    filter: brightness(1.09);
}}

.xwn-view-all:focus-visible {{
    outline: 3px solid #f1f7fc;
    outline-offset: 3px;
}}

.xwn-recent-list {{
    padding: 4px 16px 9px;
}}

.xwn-recent-row {{
    display: flex;
    align-items: center;
    gap: 14px;
    padding: 11px 0;
    min-width: 0;
}}

.xwn-recent-row + .xwn-recent-row {{
    border-top: 1px solid rgba(209,224,237,.2);
}}

.xwn-poster-placeholder {{
    flex: 0 0 45px;
    width: 45px;
    height: 62px;
    border: 1px solid #91a9be;
    border-radius: 7px;
    display: flex;
    align-items: center;
    justify-content: center;
    background: linear-gradient(145deg,#6888a5,#3d5d7b);
    color: #dce8f2;
    font-size: 22px;
}}

.xwn-recent-details {{
    flex: 1;
    min-width: 0;
}}

.xwn-recent-name {{
    color: #f6f9fc;
    font-size: 15px;
    font-weight: 600;
    overflow-wrap: anywhere;
}}

.xwn-recent-meta {{
    margin-top: 5px;
    color: #c1d5e5;
    font-size: 12px;
    line-height: 1.5;
}}

.xwn-recent-empty {{
    padding: 18px;
    color: #c7d8e6;
    font-size: 13px;
}}

.xwn-catalog-panel .system-card {{
    border: 0;
    border-radius: 0;
    box-shadow: none;
    background: transparent;
    padding: 17px 19px;
    font-size: 14px;
    line-height: 2;
}}

.xwn-catalog-panel .system-card > b:first-child {{
    display: none;
}}

/* La carte restante conserve les informations système. */
.xwn-main > .system {{
    grid-template-columns: 1fr;
    margin-top: 16px;
}}

/* La liste complète est consultable sur demande. */
.xwn-full-events {{
    margin-top: 18px;
}}

.xwn-full-events > summary {{
    list-style: none;
    width: fit-content;
    padding: 10px 15px;
    border: 1px solid #91a8ba;
    border-radius: 10px;
    background: linear-gradient(180deg,#4b6c88,#304f69);
    color: #f0f5fa;
    cursor: pointer;
    font-weight: 600;
}}

.xwn-full-events > summary::-webkit-details-marker {{
    display: none;
}}

.xwn-full-events > summary:focus-visible {{
    outline: 3px solid #e5eef7;
    outline-offset: 3px;
}}

.xwn-full-events #events {{
    padding-top: 15px;
}}

@media (max-width: 1050px) {{
    .xwn-home-content {{
        grid-template-columns: 1fr;
    }}
}}

@media (max-width: 700px) {{
    .xwn-content-heading {{
        align-items: flex-start;
    }}
    .xwn-recent-list {{
        padding: 4px 12px;
    }}
    .xwn-recent-row {{
        gap: 10px;
    }}
}}


/* Navigation des vues */

body[data-xwn-view="dashboard"] .xwn-main .toolbar,
body[data-xwn-view="dashboard"] .xwn-full-events {{
    display: none;
}}

body[data-xwn-view="news"] .xwn-overview-heading,
body[data-xwn-view="news"] .quick-status,
body[data-xwn-view="news"] .xwn-stats-heading,
body[data-xwn-view="news"] .xwn-interactive-stats,
body[data-xwn-view="news"] .xwn-home-content,
body[data-xwn-view="news"] .xwn-main > .system {{
    display: none;
}}

body[data-xwn-view="news"] .xwn-full-events {{
    display: block;
}}

body[data-xwn-view="news"] .xwn-full-events > summary {{
    display: none;
}}

body[data-xwn-view="news"] .xwn-full-events #events {{
    padding-top: 0;
}}


/* Catalogue et etat regroupes */

/* L'ancien emplacement disparaît après déplacement réussi. */
.xwn-main > .system.xwn-system-relocated {{
    display: none;
}}

/* Deux sections dans un même panneau métallique. */
.xwn-catalog-panel .system-card:nth-child(2) {{
    margin: 0;
    padding: 18px 19px 21px;
    border-top: 1px solid rgba(216,231,242,.38);
    background: linear-gradient(
        180deg,
        rgba(255,255,255,.07),
        rgba(255,255,255,.015)
    );
}}

/* Le sous-titre Etat de l'application redevient visible. */
.xwn-catalog-panel .system-card:nth-child(2) > b:first-child {{
    display: block;
    margin-bottom: 10px;
    color: #f2f7fb;
    font-size: 16px;
    font-weight: 600;
    line-height: 1.45;
}}

.xwn-catalog-panel .system-card:nth-child(2) .system-value {{
    font-weight: 600;
}}


/* Lisibilite et statuts */

/* Texte des changements : contraste renforce */
.xwn-main .hero-sub {{
    color: #dce8f2;
    opacity: 1;
    font-size: 13px;
    font-weight: 500;
    letter-spacing: .01em;
}}

/* API et sauvegardes : informations, pas boutons */
.xwn-main .hero-actions .status-pill {{
    background: transparent !important;
    background-image: none !important;
    border: 0 !important;
    border-radius: 0;
    box-shadow: none !important;
    padding: 5px 3px;
    color: #e6f0f7;
    font-weight: 600;
    opacity: 1;
    cursor: default;
}}

/* Conserver les couleurs d'alerte */
.xwn-main .hero-actions .status-pill.error {{
    color: #ffd1d1;
}}

/* Petits voyants conserves */
.xwn-main .hero-actions .status-pill .status-dot {{
    flex-shrink: 0;
}}

/* Eviter tout reflet de faux bouton */
.xwn-main .hero-actions .status-pill::before,
.xwn-main .hero-actions .status-pill::after {{
    display: none !important;
}}

/* Distinction nette entre informations et commandes */
.xwn-main .hero-actions {{
    gap: 12px;
}}

/* Le choix de langue reste une commande */
.xwn-main .hero-actions .language-switch {{
    cursor: pointer;
}}


/* Contraste et hauteur */

/* Blanc franc pour les informations essentielles */
.xwn-main .hero-sub,
.xwn-main .quick-value,
.xwn-main .xwn-stats-heading h2,
.xwn-main .xwn-content-heading h2,
.xwn-main .xwn-recent-name,
.xwn-main .xwn-interactive-stats .stat strong {{
    color: #ffffff !important;
    opacity: 1;
}}

/* Libelles des compteurs : contraste renforce */
.xwn-main .xwn-interactive-stats .stat span {{
    color: #f0f6fc !important;
    opacity: 1 !important;
    font-weight: 600;
    letter-spacing: .015em;
}}

/* Informations secondaires lisibles */
.xwn-main .quick-label,
.xwn-main .xwn-stats-heading > span,
.xwn-main .xwn-recent-meta,
.xwn-main .xwn-catalog-panel .system-card {{
    color: #e6f0fa;
    opacity: 1;
}}

.xwn-main .xwn-catalog-panel .system-card
.system-value {{
    color: #ffffff;
}}

/* Compactage modere des cinq derniers ajouts */
.xwn-main .xwn-home-content {{
    margin-top: 15px;
}}

.xwn-main .xwn-recent-panel .xwn-content-heading {{
    padding-top: 10px;
    padding-bottom: 10px;
}}

.xwn-main .xwn-recent-row {{
    padding-top: 7px;
    padding-bottom: 7px;
    gap: 11px;
}}

.xwn-main .xwn-poster-placeholder {{
    flex-basis: 38px;
    width: 38px;
    height: 49px;
}}

/* Defilement interne uniquement si l'ecran est court */
body[data-xwn-view="dashboard"]
.xwn-recent-list {{
    max-height: clamp(
        210px,
        calc(100dvh - 465px),
        390px
    );
    overflow-y: auto;
    scrollbar-width: thin;
    scrollbar-color: #9db5c8 transparent;
}}

/* Eviter de modifier la vue Nouveautes */
body[data-xwn-view="news"]
.xwn-recent-list {{
    max-height: none;
}}


/* G1.3d.3b - En-tete simplifie */

/* Écart bien visible entre les deux indicateurs. */
.xwn-main .hero-actions .status-pill + .status-pill {{
    margin-left: 32px !important;
}}


/* Affiches dans l'aperçu */

.xwn-poster-placeholder {{
    overflow: hidden;
    padding: 0;
}}

.xwn-poster-placeholder img {{
    display: block;
    width: 100%;
    height: 100%;
    object-fit: cover;
    border-radius: inherit;
}}


/* Grille de six affiches */

.xwn-recent-panel {{
    container: xwn-posters / inline-size;
}}

body[data-xwn-view="dashboard"] .xwn-recent-list {{
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    column-gap: 22px;
    row-gap: 0;
    max-height: clamp(
        240px,
        calc(100dvh - 475px),
        380px
    );
    overflow-y: auto;
    padding: 5px 16px 9px;
}}

body[data-xwn-view="dashboard"] .xwn-recent-row {{
    min-width: 0;
    min-height: 112px;
    padding: 7px 0;
    margin: 0;
    gap: 13px;
    border-top: 0 !important;
    border-bottom: 1px solid rgba(210,228,240,.20);
    align-items: center;
}}

body[data-xwn-view="dashboard"]
.xwn-recent-row .xwn-poster-placeholder {{
    flex: 0 0 70px;
    width: 70px;
    height: 98px;
    border-radius: 8px;
}}

body[data-xwn-view="dashboard"]
.xwn-recent-row .xwn-recent-details {{
    min-width: 0;
    overflow: hidden;
}}

body[data-xwn-view="dashboard"]
.xwn-recent-row .xwn-recent-name {{
    color: #fff;
    font-size: 14px;
    line-height: 1.35;
    overflow-wrap: anywhere;
}}

body[data-xwn-view="dashboard"]
.xwn-recent-row .xwn-recent-meta {{
    color: #e4eef7;
    font-size: 12px;
}}

/* Ecrans et panneaux etroits */
@container xwn-posters (max-width: 640px) {{
    body[data-xwn-view="dashboard"] .xwn-recent-list {{
        grid-template-columns: 1fr;
    }}
}}


/* Hauteur adaptative du tableau de bord */

/* Conserver le grand cadre dans la hauteur du navigateur. */
body[data-xwn-view="dashboard"] .xwn-layout {{
    height: calc(100dvh - 28px);
    min-height: 0;
}}

/* Organiser verticalement la partie droite. */
body[data-xwn-view="dashboard"] .xwn-main {{
    display: flex;
    flex-direction: column;
    height: 100%;
    min-height: 0;
    overflow: hidden;
    padding-bottom: 30px;
}}

/* Le haut conserve ses dimensions naturelles. */
body[data-xwn-view="dashboard"] .hero,
body[data-xwn-view="dashboard"] .xwn-stats-heading,
body[data-xwn-view="dashboard"] .xwn-interactive-stats {{
    flex: 0 0 auto;
}}

/* Utiliser tout l'espace vertical restant. */
body[data-xwn-view="dashboard"] .xwn-home-content {{
    flex: 1 1 0;
    min-height: 0;
    margin-top: 12px;
    margin-bottom: 0;
    grid-template-rows: minmax(0, 1fr);
    align-items: stretch;
}}

/* Les deux panneaux descendent au même niveau. */
body[data-xwn-view="dashboard"]
.xwn-home-content > .xwn-recent-panel,
body[data-xwn-view="dashboard"]
.xwn-home-content > .xwn-catalog-panel {{
    height: 100%;
    min-height: 0;
}}

/* Le panneau des nouveautés peut utiliser toute sa hauteur. */
body[data-xwn-view="dashboard"] .xwn-recent-panel {{
    display: flex;
    flex-direction: column;
}}

/* La liste absorbe l'espace disponible. */
body[data-xwn-view="dashboard"] .xwn-recent-list {{
    flex: 1 1 0;
    min-height: 0;
    max-height: none;
    height: auto;
    overflow-y: auto;
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    align-content: start;
    column-gap: 22px;
    padding: 5px 16px 9px;
}}

/* Affiches légèrement agrandies, selon l'écran. */
body[data-xwn-view="dashboard"]
.xwn-recent-row .xwn-poster-placeholder {{
    flex: 0 0 clamp(70px, 9.1dvh, 84px);
    width: clamp(70px, 9.1dvh, 84px);
    height: clamp(98px, 12.7dvh, 116px);
    border-radius: 9px;
}}

/* Les rangées suivent les dimensions des affiches. */
body[data-xwn-view="dashboard"] .xwn-recent-row {{
    min-height: calc(clamp(98px, 12.7dvh, 116px) + 12px);
    padding: 6px 0;
    gap: 14px;
}}

/* Deux colonnes également sur les largeurs intermédiaires. */
@container xwn-posters (min-width: 520px) and (max-width: 640px) {{
    body[data-xwn-view="dashboard"] .xwn-recent-list {{
        grid-template-columns: repeat(2, minmax(0, 1fr));
    }}
}}


/* Six affiches sans separateurs */

/* Supprimer les traits et espaces verticaux inutiles. */
body[data-xwn-view="dashboard"]
.xwn-recent-list {{
    padding-top: 1px;
    padding-bottom: 1px;
    row-gap: 0;
}}

/* Chaque rangee prend uniquement la hauteur de l'affiche. */
body[data-xwn-view="dashboard"]
.xwn-recent-row {{
    min-height: 0;
    padding: 0;
    margin: 0;
    border: 0 !important;
}}

/* Annuler aussi les anciennes regles de separation. */
body[data-xwn-view="dashboard"]
.xwn-recent-row + .xwn-recent-row {{
    border-top: 0 !important;
    border-bottom: 0 !important;
}}


/* Espacement des affiches */

/* Répartir l'espace disponible dans le panneau. */
body[data-xwn-view="dashboard"] .xwn-recent-list {{
    padding-top: 10px;
    padding-bottom: 6px;
    row-gap: 7px;
    align-content: start;
    box-sizing: border-box;
}}

/* Conserver les affiches et supprimer tout espacement parasite. */
body[data-xwn-view="dashboard"] .xwn-recent-row {{
    padding: 0;
    margin: 0;
    min-height: 0;
    border: 0 !important;
    align-items: center;
}}

/* Aucun séparateur entre les rangées. */
body[data-xwn-view="dashboard"]
.xwn-recent-row + .xwn-recent-row {{
    border: 0 !important;
}}


/* Marge inferieure du cadre */

/* Cadre centre : 14px en haut et en bas.
   Ne concerne que le tableau de bord sur ordinateur. */
@media (min-width: 1101px) and (min-height: 700px) {{
    body[data-xwn-view="dashboard"] .wrap {{
        padding-bottom: 14px !important;
    }}
}}



/* films, séries et épisodes par catégorie, mêmes cartes compactes. */
body[data-xwn-view="news"] .xwn-media-category {{
    margin: 0 0 16px;
    padding: 11px 12px 12px;
    border: 1px solid rgba(168,195,215,.46);
    border-radius: 12px;
    background: rgba(32,59,82,.35);
}}
body[data-xwn-view="news"] .xwn-media-category[hidden] {{
    display: none !important;
}}
/* Groupes repliees par defaut, ouverture au clic sur leur titre. */
body[data-xwn-view="news"] .xwn-media-category-heading {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    margin: 0;
    padding: 2px;
    border-bottom: 0;
    cursor: pointer;
    list-style: none;
    user-select: none;
}}
body[data-xwn-view="news"] .xwn-media-category-heading::-webkit-details-marker {{
    display: none;
}}
body[data-xwn-view="news"] .xwn-media-category-heading::before {{
    content: "";
    display: inline-block;
    flex: 0 0 7px;
    width: 7px;
    height: 7px;
    border-right: 2px solid #d5e5f1;
    border-bottom: 2px solid #d5e5f1;
    transform: rotate(-45deg);
    transition: transform .16s ease;
}}
body[data-xwn-view="news"] .xwn-media-category[open] > .xwn-media-category-heading {{
    margin-bottom: 10px;
    padding-bottom: 8px;
    border-bottom: 1px solid rgba(172,199,218,.32);
}}
body[data-xwn-view="news"] .xwn-media-category[open] > .xwn-media-category-heading::before {{
    transform: rotate(45deg);
}}
body[data-xwn-view="news"] .xwn-media-category-heading:focus-visible {{
    outline: 2px solid #d7e9f5;
    outline-offset: 3px;
    border-radius: 4px;
}}
body[data-xwn-view="news"] .xwn-media-category-heading h3 {{
    flex: 1 1 auto;
    text-align: left;
    margin: 0;
    font-size: 15px;
    font-weight: 750;
    color: #f3f8fc;
    overflow-wrap: anywhere;
}}
body[data-xwn-view="news"] .xwn-media-category-count {{
    flex: 0 0 auto;
    color: #d3e2ed;
    font-size: 12px;
}}
body[data-xwn-view="news"] .xwn-media-grid {{
    display: grid;
    grid-template-columns: repeat(4, minmax(0,1fr));
    gap: 8px 12px;
}}
body[data-xwn-view="news"] .xwn-media-card {{
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 8px 10px;
    min-width: 0;
    border: 1px solid rgba(155,182,203,.22);
    border-radius: 10px;
    background: rgba(75,111,140,.18);
}}
body[data-xwn-view="news"] .xwn-media-card.hidden {{
    display: none;
}}
body[data-xwn-view="news"] .xwn-media-poster {{
    position: relative;
    flex: 0 0 72px;
    width: 72px;
    height: 101px;
    overflow: hidden;
    border-radius: 7px;
    border: 1px solid rgba(194,216,231,.55);
    background: linear-gradient(155deg,#587996,#304d66);
    display: grid;
    place-items: center;
}}
body[data-xwn-view="news"] .xwn-media-poster-fallback {{
    color: #d7e5ef;
    font-size: 24px;
    line-height: 1;
}}
body[data-xwn-view="news"] .xwn-media-poster img {{
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    object-fit: cover;
    display: block;
}}
body[data-xwn-view="news"] .xwn-media-card .event-title {{
    line-height: 1.32;
}}
body[data-xwn-view="news"] .xwn-media-card .event-meta {{
    line-height: 1.45;
}}
/* En recherche, expliquer quelle piste d'épisode a provoqué le résultat. */
body[data-xwn-view="news"] .xwn-episode-search-matches {{
    margin-top: 6px;
    padding-top: 5px;
    border-top: 1px solid rgba(185,210,228,.22);
    color: #e2eff8;
    font-size: 11px;
    line-height: 1.35;
    overflow-wrap: anywhere;
}}
body[data-xwn-view="news"] .xwn-episode-search-matches[hidden],
body[data-xwn-view="news"] .xwn-episode-search-line[hidden] {{
    display: none !important;
}}
body[data-xwn-view="news"] .xwn-episode-search-caption {{
    display: block;
    color: #b9d1e4;
    font-size: 10px;
    margin-bottom: 3px;
}}
body[data-xwn-view="news"] .xwn-episode-search-line {{
    display: block;
}}
/* La categorie figure deja comme titre du groupe. */
body[data-xwn-view="news"] .xwn-media-card .event-category {{
    display: none;
}}
@media (max-width: 1450px) {{
    body[data-xwn-view="news"] .xwn-media-grid {{
        grid-template-columns: repeat(3, minmax(0,1fr));
    }}
}}
@media (max-width: 1100px) {{
    body[data-xwn-view="news"] .xwn-media-grid {{
        grid-template-columns: repeat(2, minmax(0,1fr));
    }}
}}
@media (max-width: 770px) {{
    body[data-xwn-view="news"] .xwn-media-grid {{
        grid-template-columns: minmax(0,1fr);
    }}
}}

/* Barre de sélection des Nouveautés : deux groupes sur une ligne */
body[data-xwn-view="news"] .xwn-filter-groups {{
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(0, 1.15fr);
    align-items: start;
    gap: 16px;
    width: 100%;
}}
body[data-xwn-view="news"] .xwn-filter-group {{
    display: flex;
    min-width: 0;
    flex-direction: column;
    gap: 9px;
}}
body[data-xwn-view="news"] .xwn-catalog-filters {{
    border-left: 1px solid rgba(211,227,239,.58);
    padding-left: 17px;
}}
body[data-xwn-view="news"] .xwn-filter-label {{
    color: #eef5fb;
    font-weight: 650;
    font-size: 13px;
    letter-spacing: .01em;
}}
body[data-xwn-view="news"] .xwn-filter-buttons {{
    display: flex;
    flex-wrap: wrap;
    gap: 7px;
}}
body[data-xwn-view="news"] .xwn-filter-buttons .filter-btn {{
    min-height: 36px;
    padding: 8px 12px;
    border: 1px solid #90aabe;
    border-radius: 9px;
    background: linear-gradient(180deg, #446681, #2d4d67);
    color: #f0f6fb;
    font-weight: 600;
    box-shadow: inset 0 1px rgba(255,255,255,.15);
}}
body[data-xwn-view="news"] .xwn-filter-buttons .filter-btn.active {{
    background: linear-gradient(180deg, #849fb6, #54748f);
    border-color: #e2edf6;
    color: #fff;
    box-shadow: inset 0 1px rgba(255,255,255,.30),
                0 3px 8px rgba(0,0,0,.20);
}}
body[data-xwn-view="news"] .xwn-filter-buttons .filter-btn:focus-visible {{
    outline: 3px solid #ecf4fa;
    outline-offset: 2px;
}}
@media (max-width: 930px) {{
    body[data-xwn-view="news"] .xwn-filter-groups {{
        gap: 12px;
    }}
    body[data-xwn-view="news"] .xwn-catalog-filters {{
        padding-left: 12px;
    }}
}}
@media (max-width: 680px) {{
    body[data-xwn-view="news"] .xwn-filter-groups {{
        grid-template-columns: 1fr;
    }}
    body[data-xwn-view="news"] .xwn-catalog-filters {{
        border-left: 0;
        border-top: 1px solid rgba(211,227,239,.45);
        padding: 12px 0 0;
    }}
}}



/* Sélecteur de journée (7/30 jours) */
body[data-xwn-view="news"] .xwn-day-picker {{
    position: sticky;
    top: 0;
    z-index: 4;
    padding: 8px 0 12px;
    border-bottom: 1px solid rgba(188,210,226,.32);
    margin-bottom: 12px;
    background: #304f69;
}}
body[data-xwn-view="news"] .xwn-day-picker[hidden] {{
    display: none;
}}
body[data-xwn-view="news"] .xwn-period-search-summary {{
    margin: 4px 2px 14px;
    padding: 11px 14px;
    border: 1px solid #7695ac;
    border-radius: 10px;
    color: #f0f7fc;
    background: linear-gradient(180deg, #446782, #2c4b65);
    font-size: 13px;
    font-weight: 600;
}}
body[data-xwn-view="news"] .xwn-period-search-summary[hidden] {{
    display: none;
}}
body[data-xwn-view="news"] .xwn-day-picker-heading {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 10px;
    color: #f0f7fc;
    font-weight: 700;
    font-size: 13px;
}}
body[data-xwn-view="news"] .xwn-day-period-note {{
    color: #c8dce9;
    font-weight: 500;
    font-size: 12px;
}}
body[data-xwn-view="news"] .xwn-day-picker-controls {{
    display: flex;
    align-items: stretch;
    gap: 7px;
}}
body[data-xwn-view="news"] .xwn-day-rail {{
    display: flex;
    flex: 1 1 0;
    min-width: 0;
    gap: 8px;
    overflow-x: auto;
    overflow-y: hidden;
    scrollbar-width: thin;
    scrollbar-color: #9ab4c8 transparent;
    scroll-behavior: smooth;
    padding-bottom: 5px;
}}
body[data-xwn-view="news"] .xwn-day-tile {{
    position: relative;
    min-width: 0;
    min-height: 74px;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 2px;
    padding: 7px 8px;
    border-radius: 10px;
    border: 1px solid #7695ac;
    background: linear-gradient(180deg, #446782, #2c4b65);
    color: #eff6fc;
    box-shadow: inset 0 1px rgba(255,255,255,.14);
    cursor: pointer;
    font-family: inherit;
}}
body[data-xwn-view="news"] .xwn-day-tile:hover {{
    background: linear-gradient(180deg, #567c9a, #3c617f);
}}
body[data-xwn-view="news"] .xwn-day-tile.is-active {{
    border-color: #edf6fd;
    background: linear-gradient(180deg, #829fb7, #547792);
    box-shadow: inset 0 1px rgba(255,255,255,.4), 0 3px 9px rgba(0,0,0,.2);
}}
body[data-xwn-view="news"] .xwn-day-tile:focus-visible,
body[data-xwn-view="news"] .xwn-day-scroll:focus-visible {{
    outline: 3px solid #eaf5fe;
    outline-offset: 2px;
}}
body[data-xwn-view="news"] .xwn-day-icon {{
    position: absolute;
    top: 6px;
    left: 8px;
    color: #d3e2ed;
    font-size: 15px;
    line-height: 1;
}}
body[data-xwn-view="news"] .xwn-day-weekday {{
    color: #dceaf4;
    font-size: 11px;
    font-weight: 600;
}}
body[data-xwn-view="news"] .xwn-day-date {{
    color: #fff;
    font-size: 12px;
    white-space: nowrap;
}}
body[data-xwn-view="news"] .xwn-day-date strong {{
    font-size: 17px;
}}
body[data-xwn-view="news"] .xwn-day-tile-count {{
    position: absolute;
    top: 5px;
    right: 6px;
    color: #e7f2fa;
    font-size: 10px;
    font-weight: 700;
}}
body[data-xwn-view="news"] .xwn-day-picker[data-period="7"] .xwn-day-tile {{
    flex: 1 0 0;
    min-width: 88px;
}}
body[data-xwn-view="news"] .xwn-day-picker[data-period="30"] .xwn-day-tile {{
    flex: 0 0 100px;
}}
body[data-xwn-view="news"] .xwn-day-scroll {{
    flex: 0 0 30px;
    border: 1px solid #859fb4;
    border-radius: 9px;
    background: linear-gradient(180deg,#5b7d98,#31526d);
    color: #f1f7fc;
    font-size: 23px;
    cursor: pointer;
}}
body[data-xwn-view="news"] .xwn-day-picker[data-period="7"] .xwn-day-scroll {{
    display: none;
}}
body[data-xwn-view="news"] .xwn-day-picker ~ .day-group {{
    border: 0;
    border-radius: 0;
    background: transparent;
    margin: 0;
    overflow: visible;
}}
body[data-xwn-view="news"] .xwn-day-picker ~ .day-group > summary {{
    display: none;
}}
body[data-xwn-view="news"] .xwn-day-picker ~ .day-group .day-body {{
    border-top: 0;
    padding: 4px 2px 12px;
}}
body[data-xwn-view="news"] .xwn-day-content-heading {{
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 10px;
    margin: 0 4px 10px;
    color: #f4f8fc;
}}
body[data-xwn-view="news"] .xwn-day-content-heading h3 {{
    font-size: 17px;
    font-weight: 700;
    margin: 0;
}}
body[data-xwn-view="news"] .xwn-day-content-count {{
    color: #cddfea;
    font-size: 12px;
}}
body[data-xwn-view="news"] .xwn-day-empty {{
    color: #d5e5f1;
    padding: 28px 14px;
    border: 1px dashed #7b9ab2;
    border-radius: 12px;
    text-align: center;
}}
body[data-xwn-view="news"] .xwn-day-empty[hidden] {{
    display: none;
}}
@media (max-width: 850px) {{
    body[data-xwn-view="news"] .xwn-day-picker[data-period="7"] .xwn-day-tile {{
        flex: 0 0 95px;
    }}
}}

/* navigation fluide entre les trois périodes. */
body[data-xwn-view="news"] .period-tab.is-period-loading {{
    cursor: progress;
}}

/* Cadre identique entre Tableau de bord et Nouveautés.
   La liste des résultats défile à l'intérieur du cadre, pas le cadre. */
@media (min-width: 1101px) and (min-height: 700px) {{
    body[data-xwn-view="news"] .wrap {{
        padding-bottom: 14px !important;
    }}
    body[data-xwn-view="news"] .xwn-layout {{
        height: calc(100dvh - 28px);
        min-height: 0;
    }}
    body[data-xwn-view="news"] .xwn-main {{
        display: flex;
        flex-direction: column;
        height: 100%;
        min-height: 0;
        overflow: hidden;
        padding-bottom: 30px;
    }}
    body[data-xwn-view="news"] .xwn-main .hero,
    body[data-xwn-view="news"] .xwn-main .toolbar {{
        flex: 0 0 auto;
    }}
    body[data-xwn-view="news"] .xwn-full-events {{
        flex: 1 1 0;
        min-height: 0;
        margin-top: 18px;
        overflow-y: auto;
        overscroll-behavior: contain;
        scrollbar-gutter: stable;
        padding-right: 8px;
    }}
}}


/* Synopsis au survol de la seule affiche, hors de la grille. */
body[data-xwn-view="news"] .xwn-media-poster[data-synopsis-id],
body[data-xwn-view="dashboard"] .xwn-poster-placeholder[data-synopsis-id] {{
    cursor: help;
}}
body[data-xwn-view="news"] .xwn-media-poster[data-synopsis-id]:focus-visible,
body[data-xwn-view="dashboard"] .xwn-poster-placeholder[data-synopsis-id]:focus-visible {{
    outline: 3px solid #e6f4fd;
    outline-offset: 3px;
}}
.xwn-synopsis-popup {{
    position: fixed;
    z-index: 9999;
    box-sizing: border-box;
    width: min(390px, calc(100vw - 24px));
    max-height: min(330px, calc(100vh - 24px));
    overflow-y: auto;
    padding: 14px 16px;
    border: 1px solid #b2cadc;
    border-radius: 12px;
    background: #254760;
    color: #f3f8fc;
    box-shadow: 0 15px 32px rgba(0,0,0,.4);
    font-size: 13px;
    line-height: 1.45;
    pointer-events: none;
}}
.xwn-synopsis-popup[hidden] {{ display: none !important; }}
.xwn-synopsis-popup strong {{ display:block; font-size: 14px; margin-bottom: 8px; }}
.xwn-synopsis-popup p {{ margin: 0; white-space: pre-wrap; }}
.xwn-synopsis-source {{ margin-top: 9px; font-size: 11px; color: #bfd6e7; }}
.xwn-tmdb-credits {{ margin: 14px 4px 4px; padding: 10px 12px; border-top: 1px solid rgba(200,218,231,.32); color:#d5e5ef; font-size:12px; }}
.xwn-tmdb-credits a {{ color:#c1e3ff; }}
.xwn-tmdb-credits img {{ height:28px; width:auto; max-width:110px; object-fit:contain; vertical-align:middle; margin-right:12px; }}



/* Palette Paramètres harmonisée avec le bleu acier.
   Les champs restent plus foncés pour conserver la lisibilité. */
body[data-xwn-view="settings"] #settingsModal {{
    --settings-bg: #304e68;
    --settings-alt: #2b4963;
    --settings-section: #33536f;
    --settings-section-2: #2e4d68;
    --settings-section-3: #355570;
    --settings-line: #66869d;
    --modal-border: #8ca5ba;
    --control-border: #7190a6;
    --control-border-soft: #57778e;
    --category-border: #63839c;
    --country-enable-border: #6587a0;
    --country-enable-bg: #345471;
    --category-head-bg: #3d5d78;
    --mini-border: #7693a8;
    --mini-bg: #2b4963;
    --mini-text: #f0f6fa;
    --category-hover-bg: #42637f;
    --button-bg: #294762;
    --button-hover: #3c617f;
    --secondary-bg: #33536e;
    --secondary-text: #f4f8fc;
    --input-bg: #243f59;
    --active-tab-bg: #5e7f9a;
    --country-tab-text: #e4eef6;
    --muted-2: #d3e2ef;
    --muted-3: #c5d9e8;
    --label: #e3edf6;
    --toggle-text: #f3f8fc;
    --email-events-text: #edf5fb;
    --info-strong: #f0f6fa;
}}
body[data-xwn-view="settings"] #settingsModal > .modal-card {{
    background: linear-gradient(180deg, #375771 0%, #2d4b65 100%);
    border-color: #82a0b6;
}}
body[data-xwn-view="settings"] #settingsModal .modal-head {{
    background: linear-gradient(180deg, #44647f 0%, #35556f 100%);
}}
body[data-xwn-view="settings"] #settingsModal .settings-tools {{
    background: #355571;
}}
body[data-xwn-view="settings"] #settingsModal .settings-layout {{
    background: #31516c;
}}
body[data-xwn-view="settings"] #settingsModal .country-content {{
    background: #31516b;
}}
body[data-xwn-view="settings"] #settingsModal .category-column {{
    background: #2b4862;
}}
body[data-xwn-view="settings"] #settingsModal .country-tab.active:not(.monitored) {{
    box-shadow: inset 0 0 0 1px #98b3c5;
}}
body[data-xwn-view="settings"] #settingsModal .xwn-tmdb-credits img {{
    width: 70px;
    height: auto;
    max-width: 70px;
    vertical-align: middle;
    margin-right: 12px;
}}

/* Paramètres en troisième vue dans le cadre métallique commun.
   Le formulaire existant n'est plus une fenêtre superposée. */
body[data-xwn-view="settings"] .wrap {{
    padding-bottom: 14px !important;
}}
body[data-xwn-view="settings"] .xwn-layout {{
    height: calc(100dvh - 28px);
    min-height: 0;
}}
body[data-xwn-view="settings"] .xwn-main {{
    display: flex;
    flex-direction: column;
    height: 100%;
    min-height: 0;
    overflow: hidden;
    padding-bottom: 25px;
}}
body[data-xwn-view="settings"] .xwn-main > :not(.hero):not(#settingsModal):not(script) {{
    display: none !important;
}}
body[data-xwn-view="settings"] .xwn-main > .hero {{
    flex: 0 0 auto;
}}
body[data-xwn-view="settings"] .hero .xwn-overview-heading,
body[data-xwn-view="settings"] .hero .quick-status,
body[data-xwn-view="settings"] .hero .hero-sub {{
    display: none !important;
}}
body[data-xwn-view="settings"] .xwn-main .hero-top {{
    margin-bottom: 18px;
}}
body[data-xwn-view="settings"] #settingsModal {{
    display: flex;
    position: relative;
    inset: auto;
    z-index: auto;
    width: 100%;
    flex: 1 1 0;
    min-height: 0;
    align-items: stretch;
    justify-content: stretch;
    padding: 0;
    margin: 0;
    overflow: hidden;
    background: transparent;
}}
body[data-xwn-view="settings"] #settingsModal > .modal-card {{
    width: 100%;
    height: 100%;
    min-height: 0;
    max-height: none;
    max-width: none;
    border-radius: 14px;
    box-shadow: inset 0 1px rgba(255,255,255,.10), 0 7px 17px rgba(0,0,0,.15);
}}
body[data-xwn-view="settings"] #settingsModal .modal-close {{
    display: none;
}}
body[data-xwn-view="settings"] #settingsModal .settings-layout {{
    min-height: 320px;
}}
@media (max-width: 700px), (max-height: 690px) {{
    body[data-xwn-view="settings"] .xwn-layout {{
        height: auto;
        min-height: calc(100dvh - 28px);
    }}
    body[data-xwn-view="settings"] .xwn-main {{
        height: auto;
        overflow: visible;
        min-height: 0;
    }}
    body[data-xwn-view="settings"] #settingsModal {{
        flex: 0 0 auto;
        overflow: visible;
        min-height: 580px;
    }}
    body[data-xwn-view="settings"] #settingsModal > .modal-card {{
        height: auto;
        min-height: 580px;
        overflow: visible;
    }}
    body[data-xwn-view="settings"] #settingsForm {{
        overflow-y: visible;
    }}
}}


/* Sauvegardes : vue indépendante et cohérente avec la palette acier. */
body[data-xwn-view="backups"] .wrap {{ padding-bottom: 14px !important; }}
body[data-xwn-view="backups"] .xwn-layout {{ height: calc(100dvh - 28px); min-height: 0; }}
body[data-xwn-view="backups"] .xwn-main {{ display:flex; flex-direction:column; height:100%; min-height:0; overflow:hidden; padding-bottom:25px; }}
body[data-xwn-view="backups"] .xwn-main > :not(.hero):not(#backupModal):not(script) {{ display:none !important; }}
body[data-xwn-view="backups"] .xwn-main > .hero {{ flex:0 0 auto; }}
body[data-xwn-view="backups"] .hero .xwn-overview-heading,
body[data-xwn-view="backups"] .hero .quick-status,
body[data-xwn-view="backups"] .hero .hero-sub {{ display:none !important; }}
body[data-xwn-view="backups"] .xwn-main .hero-top {{ margin-bottom:18px; }}
body[data-xwn-view="backups"] #backupModal {{
    display:flex; position:relative; inset:auto; z-index:auto; width:100%;
    flex:1 1 0; min-height:0; align-items:stretch; justify-content:stretch;
    padding:0; margin:0; overflow:hidden; background:transparent;
    --settings-bg:#304e68; --settings-alt:#2b4963; --settings-section:#33536f;
    --settings-section-2:#2e4d68; --settings-section-3:#355570;
    --settings-line:#66869d; --modal-border:#8ca5ba; --control-border:#7190a6;
    --control-border-soft:#57778e; --input-bg:#243f59; --label:#e3edf6;
    --button-bg:#294762; --button-hover:#3c617f; --info-strong:#f0f6fa;
}}
body[data-xwn-view="backups"] #backupModal > .modal-card {{
    width:100%; height:100%; min-height:0; max-height:none; max-width:none;
    border-radius:14px; background:linear-gradient(180deg,#375771 0%,#2d4b65 100%);
    border-color:#82a0b6; box-shadow:inset 0 1px rgba(255,255,255,.10),0 7px 17px rgba(0,0,0,.15);
}}
body[data-xwn-view="backups"] #backupModal .modal-head {{ background:linear-gradient(180deg,#44647f 0%,#35556f 100%); }}
#backupForm {{ display:flex; flex-direction:column; flex:1 1 auto; min-height:0; overflow-y:auto; overscroll-behavior:contain; padding: 0 18px 8px; gap:6px; }}
body[data-xwn-view="backups"] .backup-grid label {{ color:#e3edf6; }}
body[data-xwn-view="backups"] .backup-info {{ color:#d5e5ef; }}
@media (max-width:700px), (max-height:690px) {{
    body[data-xwn-view="backups"] .xwn-layout {{ height:auto; min-height:calc(100dvh - 28px); }}
    body[data-xwn-view="backups"] .xwn-main {{ height:auto; overflow:visible; }}
    body[data-xwn-view="backups"] #backupModal {{ flex:0 0 auto; overflow:visible; min-height:580px; }}
    body[data-xwn-view="backups"] #backupModal > .modal-card {{ height:auto; min-height:580px; overflow:visible; }}
    body[data-xwn-view="backups"] #backupForm {{ overflow-y:visible; }}
}}

/* Stabilite au rechargement : les panneaux internes conservent leur largeur
   que leur barre de defilement soit visible ou non. */
#backupForm,
#settingsForm,
.country-content,
.category-list,
body[data-xwn-view="dashboard"] .xwn-recent-list,
body[data-xwn-view="news"] .xwn-recent-list,
body[data-xwn-view="news"] .xwn-full-events {{
    scrollbar-gutter: stable;
}}

/* Actions manuelles dans la colonne, statuts superposes sans tasser la langue. */
.xwn-side-bottom {{
    display: flex;
    flex-direction: column;
    gap: 11px;
}}
.xwn-side-bottom .xwn-metal-button {{
    flex: 0 0 auto;
    min-height: 43px;
    font-family: inherit;
    font-size: 13px;
}}
/* La largeur reserve l'ancienne place des deux indicateurs : API et langue ne glissent pas. */
.xwn-main .hero-actions .xwn-status-stack {{
    position: relative;
    flex: 0 0 366px;
    min-height: 34px;
}}
.xwn-main .hero-actions .xwn-status-stack .status-pill {{
    margin-left: 0 !important;
}}
.xwn-main .hero-actions .xwn-status-stack #backupStatusPill {{
    position: absolute;
    top: 24px;
    left: 0;
}}
@media (max-width: 700px) {{
    .xwn-main .hero-actions .xwn-status-stack {{
        flex-basis: 250px;
    }}
}}

/* Lisibilite du tableau de bord - ajustements DEV */
body[data-xwn-view="dashboard"] .xwn-main .quick-label {{
    font-size: 13px;
}}

body[data-xwn-view="dashboard"] .xwn-stats-heading span {{
    font-size: 13px;
}}

body[data-xwn-view="dashboard"] .xwn-recent-row .xwn-recent-name {{
    font-size: 15px;
}}

body[data-xwn-view="dashboard"] .xwn-recent-row .xwn-recent-meta {{
    font-size: 13px;
}}


/* Lisibilite Nouveautes - ajustements DEV */
body[data-xwn-view="news"] .xwn-media-category-count {{
    font-size: 13px;
}}

body[data-xwn-view="news"] .xwn-filter-buttons .filter-btn {{
    font-size: 14px;
}}

body[data-xwn-view="news"] .xwn-filter-label {{
    font-size: 14px;
}}

body[data-xwn-view="news"] .xwn-episode-search-caption {{
    font-size: 12px;
}}

body[data-xwn-view="news"] .search {{
    font-size: 14px;
}}

body[data-xwn-view="news"] .search::placeholder {{
    color: #b9d1e4;
    opacity: 1;
}}


/* Lisibilite Parametres - ajustements DEV */
body[data-xwn-view="settings"] .settings-hint {{
    font-size: 13px;
}}

body[data-xwn-view="settings"] .baseline-warning {{
    font-size: 13px;
}}

body[data-xwn-view="settings"] .mini-select {{
    font-size: 12px;
}}

body[data-xwn-view="settings"] .scan-grid label,
body[data-xwn-view="settings"] .backup-grid label,
body[data-xwn-view="settings"] .email-grid label {{
    font-size: 13px;
}}

body[data-xwn-view="settings"] .scan-info,
body[data-xwn-view="settings"] .backup-info,
body[data-xwn-view="settings"] .email-info {{
    font-size: 13px;
}}

body[data-xwn-view="settings"] .email-events {{
    font-size: 13px;
}}

body[data-xwn-view="settings"] .settings-search {{
    font-size: 14px;
}}

body[data-xwn-view="settings"] .settings-search::placeholder {{
    color: #b9d1e4;
    opacity: 1;
}}


/* Lisibilite indicateurs API et sauvegarde - DEV */
.xwn-main .hero-actions .xwn-status-stack .status-pill {{
    font-size: 14px;
}}


/* Icone persistante du scan - DEV */
.scan-now-btn::before {{
    content: "";
    display: inline-block;
    width: 15px;
    height: 15px;
    margin-right: 8px;
    vertical-align: -2px;
    background-color: currentColor;
    -webkit-mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M20 11a8 8 0 0 0-14-5L4 8'/%3E%3Cpath d='M4 4v4h4'/%3E%3Cpath d='M4 13a8 8 0 0 0 14 5l2-2'/%3E%3Cpath d='M16 16h4v4'/%3E%3C/svg%3E") center / contain no-repeat;
    mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M20 11a8 8 0 0 0-14-5L4 8'/%3E%3Cpath d='M4 4v4h4'/%3E%3Cpath d='M4 13a8 8 0 0 0 14 5l2-2'/%3E%3Cpath d='M16 16h4v4'/%3E%3C/svg%3E") center / contain no-repeat;
}}

/* Finitions scan et sauvegarde - DEV */
#runScanQuick::before,
#runScanNow::before {{
    content: "";
    display: inline-block;
    width: 15px;
    height: 15px;
    margin-right: 7px;
    vertical-align: -2px;
    background-color: currentColor;
    -webkit-mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Cpath fill='black' d='M12 4a8 8 0 0 1 7.7 5.8h-2.1A6 6 0 0 0 7 7.4L9 9H3V3l2.5 2.5A8 8 0 0 1 12 4Zm0 16a8 8 0 0 1-7.7-5.8h2.1A6 6 0 0 0 17 16.6L15 15h6v6l-2.5-2.5A8 8 0 0 1 12 20Z'/%3E%3C/svg%3E") center / contain no-repeat;
    mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Cpath fill='black' d='M12 4a8 8 0 0 1 7.7 5.8h-2.1A6 6 0 0 0 7 7.4L9 9H3V3l2.5 2.5A8 8 0 0 1 12 4Zm0 16a8 8 0 0 1-7.7-5.8h2.1A6 6 0 0 0 17 16.6L15 15h6v6l-2.5-2.5A8 8 0 0 1 12 20Z'/%3E%3C/svg%3E") center / contain no-repeat;
}}
#backupStatusText .backup-status-time {{
    display: inline-block;
    margin-left: 20px;
}}

/* Lisibilite des evenements Nouveautes - DEV */
body[data-xwn-view="news"] .event-card .event-subtitle {{
    color: #e0edf7;
    font-size: 13px;
}}
body[data-xwn-view="news"] .event-card .event-meta {{
    color: #c9deed;
    font-size: 13px;
    line-height: 1.45;
}}
</style>
</head>
<body data-xwn-view="{view}">
<div id="toastStack" class="toast-stack" aria-live="polite" aria-atomic="true"></div>
<div id="xwnOperation" class="xwn-operation-backdrop" role="dialog" aria-modal="true" aria-labelledby="xwnOperationTitle" aria-hidden="true">
  <div class="xwn-operation-card" id="xwnOperationCard">
    <h2 id="xwnOperationTitle"></h2>
    <span class="xwn-operation-spinner" aria-hidden="true"></span>
    <div id="xwnOperationMessage" class="xwn-operation-message" role="status" aria-live="polite"></div>
    <button id="xwnOperationClose" type="button" class="secondary-btn xwn-operation-close" hidden>{L("Fermer", "Close")}</button>
  </div>
</div>
<div id="xwnSynopsisPopup" class="xwn-synopsis-popup" role="status" aria-live="polite" hidden></div>
<div class="wrap">
<div class="xwn-layout">
    <span class="xwn-screw xwn-tl" aria-hidden="true"></span>
    <span class="xwn-screw xwn-tr" aria-hidden="true"></span>
    <span class="xwn-screw xwn-bl" aria-hidden="true"></span>
    <span class="xwn-screw xwn-br" aria-hidden="true"></span>

<aside class="xwn-sidebar">
    <div class="xwn-brand">
        <img src="/app-logo.png" alt="" class="xwn-brand-logo">
        <div>
            <strong>Xtream What's New</strong>
            <small class="xwn-version-badge">v{html.escape(APP_VERSION)}</small>
        </div>
    </div>

    <nav class="xwn-side-nav"
         aria-label="{L('Navigation principale', 'Main navigation')}">
        <a class="xwn-side-link{' active' if view == 'dashboard' else ''}" href="#xwn-home">
            <span>🏠</span> {L('Tableau de bord', 'Dashboard')}
        </a>
        <a class="xwn-side-link{' active' if view == 'news' else ''}" href="#events">
            <span>🆕</span> {L('Nouveautés', "What's new")}
        </a>
        <button type="button" class="xwn-side-link{' active' if view == 'backups' else ''}" id="openBackups">
            <span>💾</span> {L('Sauvegardes', 'Backups')}
        </button>
        <button type="button" class="xwn-side-link{' active' if view == 'settings' else ''}" id="openSettings">
            <span>⚙️</span> {L('Paramètres', 'Settings')}
        </button>
    </nav>

    <div class="xwn-side-bottom">
        <button type="button" class="xwn-metal-button" id="runBackupQuick">
            💾 {L('Sauvegarder maintenant', 'Back up now')}
        </button>
        <button type="button" class="xwn-metal-button" id="runScanQuick">
            {L('Scanner maintenant', 'Scan now')}
        </button>
    </div>
</aside>

<div class="xwn-main" id="xwn-home">


<header class="hero">
    <div class="hero-top">
        <div>
            <div class="eyebrow">Monitoring Xtream · <span id="monitorCountryDisplay">{html.escape(country_display)}</span></div>
            <h1 class="xwn-page-title">{L('Nouveautés', "What's new") if view == 'news' else L('Sauvegardes', 'Backups') if view == 'backups' else L('Paramètres', 'Settings') if view == 'settings' else L('Tableau de bord', 'Dashboard')}</h1>
            <div class="hero-sub">{total_changes} {L("changement(s) sur la période sélectionnée", "change(s) in the selected period")}</div>
        </div>
        <div class="hero-actions">
            <div class="xwn-status-stack">
                <div class="status-pill {api_class}">
                    <span class="status-dot"></span>
                    {html.escape(api_label)}
                </div>
                <div class="status-pill {backup["class"]}" id="backupStatusPill" title="{html.escape(str(backup["count"]))} {L("sauvegarde(s) conservée(s)", "backup(s) kept")}">
                    <span class="status-dot"></span>
                    <span id="backupStatusText">{html.escape(backup["label"])} · {html.escape(backup["detail"].split(" ", 1)[0])}<span class="backup-status-time">{html.escape(backup["detail"].split(" ", 1)[1]) if " " in backup["detail"] else ""}</span></span>
                </div>
            </div>
            <form method="post" action="/language" class="language-switch" title="{L("Langue de l’interface et des emails", "Interface and email language")}">
                <input type="hidden" name="return_days" value="{days}">
                <input type="hidden" name="return_view" id="xwnReturnView" value="dashboard">
                <span aria-hidden="true" style="display:{'inline-flex' if lang == 'fr' else 'none'};align-items:center;">
                    <svg width="22" height="15" viewBox="0 0 30 20" style="border-radius:2px;display:block;">
                        <rect width="10" height="20" x="0" fill="#0055A4"/>
                        <rect width="10" height="20" x="10" fill="#FFFFFF"/>
                        <rect width="10" height="20" x="20" fill="#EF4135"/>
                    </svg>
                </span>
                <span aria-hidden="true" style="display:{'inline-flex' if lang == 'en' else 'none'};align-items:center;">
                    <svg width="22" height="15" viewBox="0 0 60 36" style="border-radius:2px;display:block;">
                        <rect width="60" height="36" fill="#012169"/>
                        <path d="M0 0L60 36M60 0L0 36" stroke="#FFFFFF" stroke-width="7"/>
                        <path d="M0 0L60 36M60 0L0 36" stroke="#C8102E" stroke-width="3"/>
                        <path d="M30 0V36M0 18H60" stroke="#FFFFFF" stroke-width="12"/>
                        <path d="M30 0V36M0 18H60" stroke="#C8102E" stroke-width="7"/>
                    </svg>
                </span>
                <select name="ui_language" aria-label="{L("Langue", "Language")}" onchange="this.form.submit()">
                    <option value="fr"{" selected" if lang == "fr" else ""}>FR</option>
                    <option value="en"{" selected" if lang == "en" else ""}>GB</option>
                </select>
            </form>


        </div>
    </div>


<div class="xwn-overview-heading">
    <h2>{L("Vue générale", "Overview")}</h2>
</div>
<div class="quick-status">
        <div class="quick">
            <div class="quick-label">{L("Dernier scan", "Latest scan")}</div>
            <div class="quick-value" id="lastScanValue">{html.escape(scan_status.get("last_detail", "—"))}</div>
        </div>
        <div class="quick">
            <div class="quick-label">{L("Prochain scan", "Next scan")}</div>
            <div class="quick-value" id="nextScanValue">≈ {html.escape(scan_status.get("next_detail", "—"))}</div>
        </div>
        <div class="quick">
            <div class="quick-label">{L("Durée", "Duration")}</div>
            <div class="quick-value">{html.escape(duration)} s</div>
        </div>
        <div class="quick">
            <div class="quick-label">{L("Dernière nouveauté détectée", "Latest detected change")}</div>
            <div class="quick-value">{html.escape(last_update)}</div>
        </div>
    </div>
</header>

<nav class="toolbar">
    <div class="toolbar-main">
        <div class="periods">{tabs}</div>

        <input id="searchInput" class="search"
               type="search"
               placeholder="{L("Rechercher un film, une série, un épisode…", "Search a movie, series or episode…")}"
               autocomplete="off">

    </div>

    <div class="filters xwn-filter-groups">
        <div class="xwn-filter-group xwn-content-filters">
            <span class="xwn-filter-label">{L("Nouveaux contenus", "New content")}</span>
            <div class="xwn-filter-buttons">
                <button class="filter-btn" data-filter="film">{L("Films", "Movies")}</button>
                <button class="filter-btn" data-filter="serie">{L("Séries", "Series")}</button>
                <button class="filter-btn" data-filter="episode">{L("Épisodes", "Episodes")}</button>
            </div>
        </div>
        <div class="xwn-filter-group xwn-catalog-filters">
            <span class="xwn-filter-label">{L("Changements du catalogue", "Catalogue changes")}</span>
            <div class="xwn-filter-buttons">
                <button class="filter-btn" data-filter="categorie">{L("Catégories", "Categories")}</button>
                <button class="filter-btn" data-filter="suppression">{L("Suppressions", "Removals")}</button>
                <button class="filter-btn" data-filter="renommage">{L("Renommages", "Renames")}</button>
            </div>
        </div>
    </div>
</nav>


<div class="xwn-stats-heading">
    <h2>{L("Nouveautés", "What's new")}</h2>
    <span>{L("Période sélectionnée", "Selected period")}</span>
</div>
<section class="stats xwn-interactive-stats">
    <button type="button" class="stat xwn-stat-button" data-target-filter="film" aria-pressed="false"><strong>{count("movie")}</strong><span>{L("Nouveaux films", "New movies")}</span></button>
    <button type="button" class="stat xwn-stat-button" data-target-filter="serie" aria-pressed="false"><strong>{count("series")}</strong><span>{L("Nouvelles séries", "New series")}</span></button>
    <button type="button" class="stat xwn-stat-button" data-target-filter="episode" aria-pressed="false"><strong>{count("episode")}</strong><span>{L("Nouveaux épisodes", "New episodes")}</span></button>
    <button type="button" class="stat xwn-stat-button" data-target-filter="categorie" aria-pressed="false"><strong>{count("vod_category","series_category")}</strong><span>{L("Nouvelles catégories", "New categories")}</span></button>
    <button type="button" class="stat xwn-stat-button" data-target-filter="suppression" aria-pressed="false"><strong>{count("movie_removed","series_removed","episode_removed","vod_category_removed","series_category_removed")}</strong><span>{L("Suppressions", "Removals")}</span></button>
    <button type="button" class="stat xwn-stat-button" data-target-filter="renommage" aria-pressed="false"><strong>{count("vod_category_renamed","series_category_renamed")}</strong><span>{L("Renommages", "Renames")}</span></button>
</section>


<section class="xwn-home-content"
         aria-label="{L('Aperçu du catalogue', 'Catalogue preview')}">

    <div class="xwn-recent-panel">
        <div class="xwn-content-heading">
            <h2 id="xwnRecentTitle">
                {L("Derniers ajouts", "Latest additions")}
            </h2>
            <button type="button" class="xwn-view-all"
                    id="xwnViewAll">
                {L("Voir toutes les nouveautés", "View all changes")} ›
            </button>
        </div>

        <div id="xwnRecentItems" class="xwn-recent-list"></div>

        <p id="xwnRecentEmpty" class="xwn-recent-empty"
           hidden>
            {L("Aucun événement pour cette sélection.",
               "No events for this selection.")}
        </p>
    </div>

    <aside class="xwn-catalog-panel">
        <div class="xwn-content-heading">
            <h2>{L("Catalogue suivi", "Monitored catalogue")}</h2>
        </div>
        <div id="xwnCatalogContent"></div>
    </aside>
</section>

<details class="xwn-full-events" id="xwnFullEvents">
    <summary>{L("Afficher la liste complète des événements",
                "Show the complete event list")}</summary>
<main id="events">
    {events_markup}
    <div id="noResults" class="no-results">{L("Aucun résultat avec ces filtres.", "No results with these filters.")}</div>
</main>
</details>

{watcher_errors_section()}

<section class="system">
    <div class="system-card">
        <b>{L("Catalogue suivi", "Monitored catalogue")}</b><br>
        <span class="system-value">{html.escape(meta.get("movie_count","—"))}</span> {L("films", "movies")} ·
        <span class="system-value">{html.escape(meta.get("series_count","—"))}</span> {L("séries", "series")}<br>
        {L("Pays", "Countries")} : <span class="system-value" id="catalogCountryDisplay">{html.escape(country_display)}</span><br>
        <span class="system-value" id="catalogVodCategoryCount">{enabled_vod_category_count}</span> {L("catégories Films", "Movie categories")} ·
        <span class="system-value" id="catalogSeriesCategoryCount">{enabled_series_category_count}</span> {L("catégories Séries", "Series categories")}
    </div>
    <div class="system-card">
        <b>{L("État de l’application", "Application status")}</b><br>
        {L("Scan automatique", "Automatic scan")} : <span class="system-value" id="scanSystemInterval">{html.escape(interval)}</span> min<br>
        {L("Notifications", "Notifications")} : <span class="system-value" id="notificationSystemStatus">{notif_status}</span><br>
        {L("Sauvegardes automatiques", "Automatic backups")} : <span class="system-value" id="backupSystemCount">{html.escape(str(backup["count"]))}</span> {L("fichiers", "files")} ·
        <span class="system-value" id="backupSystemTotalSize">{html.escape(backup["total_size"])}</span><br>
        {L("Sauvegardes manuelles", "Manual backups")} : <span class="system-value" id="backupSystemManualCount">{html.escape(str(backup["manual_count"]))}</span> {L("fichiers", "files")} ·
        <span class="system-value" id="backupSystemManualTotalSize">{html.escape(backup["manual_total_size"])}</span>
    </div>
</section>

{warnings}

{settings_modal()}

</div><!-- xwn-main -->
</div><!-- xwn-layout -->
</div>

<script>

/* aperçu à partir des événements existants */
window.addEventListener('DOMContentLoaded', () => {{
    const list = document.getElementById('xwnRecentItems');
    const empty = document.getElementById('xwnRecentEmpty');
    const title = document.getElementById('xwnRecentTitle');
    const catalog = document.getElementById('xwnCatalogContent');
    const full = document.getElementById('xwnFullEvents');
    const allButton = document.getElementById('xwnViewAll');

    if (!list || !empty || !title || !full) return;

    const fr = document.documentElement.lang !== 'en';

    // Réutiliser la carte Catalogue suivi déjà rendue :
    // les mises à jour de ses identifiants continueront à fonctionner.
    const catalogCard = document.querySelector(
        '.system > .system-card'
    );
    if (catalog && catalogCard) {{
        const systemPanel = catalogCard.parentElement;
        const systemCards = systemPanel
            ? [...systemPanel.querySelectorAll(':scope > .system-card')]
            : [];

        if (systemCards.length === 2) {{
            // Conserver les éléments et leurs identifiants.
            // Le déplacement ne duplique pas les données.
            catalog.appendChild(systemCards[0]);
            catalog.appendChild(systemCards[1]);

            systemPanel.classList.add('xwn-system-relocated');
        }} else {{
            console.warn(
                'G1.3c : structure système inattendue, aucun déplacement'
            );
        }}
    }}

    // Conserver les cartes originales dans la liste complète.
    let originals = [
        ...document.querySelectorAll('#events .event-card')
    ];

    function eventTimestamp(card) {{
        const meta = card.querySelector('.event-meta');
        const text = meta ? meta.textContent : '';
        const match = text.match(
            /(\\d{{2}})\\/(\\d{{2}})(?:\\/(\\d{{4}}))?\\s+(\\d{{2}}):(\\d{{2}})/
        );
        if (!match) return 0;
        const year = match[3]
            ? Number(match[3])
            : new Date().getFullYear();

        return Date.UTC(
            year,
            Number(match[2]) - 1,
            Number(match[1]),
            Number(match[4]),
            Number(match[5])
        );
    }}

    function selectedFilter() {{
        const active = document.querySelector('.filter-btn.active');
        return active ? active.dataset.filter : 'all';
    }}

    function buildRow(card) {{
        const row = document.createElement('div');
        row.className = 'xwn-recent-row';

        const poster = document.createElement('div');
        poster.className = 'xwn-poster-placeholder';
        poster.textContent = '▧';

        // les six affiches du Tableau de bord réutilisent les
        // identifiants TMDb de leurs cartes originales (films/séries/épisodes).
        // Aucun appel au fournisseur et aucune requête supplémentaire au scan.
        const sourcePoster = card.querySelector('.xwn-media-poster[data-synopsis-id]');
        if (sourcePoster) {{
            poster.dataset.synopsisKind = sourcePoster.dataset.synopsisKind;
            poster.dataset.synopsisId = sourcePoster.dataset.synopsisId;
            poster.tabIndex = 0;
            poster.setAttribute('role', 'button');
            poster.setAttribute('aria-label', sourcePoster.getAttribute('aria-label') || 'Synopsis');
        }} else {{
            poster.setAttribute('aria-hidden', 'true');
        }}

        // image facultative du fournisseur.
        const posterUrl = card.dataset.poster || '';

        if (posterUrl) {{
            const img = document.createElement('img');
            img.alt = '';
            img.loading = 'eager';
            img.decoding = 'async';
            img.referrerPolicy = 'no-referrer';

            // On conserve le symbole jusqu'au chargement.
            // En cas d'erreur, il reste affiché.
            img.addEventListener('load', () => {{
                poster.replaceChildren(img);
            }}, {{once: true}});

            img.src = posterUrl;
        }}

        const details = document.createElement('div');
        details.className = 'xwn-recent-details';

        const name = document.createElement('div');
        name.className = 'xwn-recent-name';
        name.textContent =
            card.querySelector('.event-title')?.textContent?.trim()
            || '—';

        const meta = document.createElement('div');
        meta.className = 'xwn-recent-meta';

        const category = card.querySelector('.event-category');
        const originalMeta = card.querySelector('.event-meta');
        const kind = card.dataset.filter;

        const labels = fr
            ? {{film:'Film',serie:'Série',episode:'Épisode',
               categorie:'Catégorie',suppression:'Suppression',
               renommage:'Renommage'}}
            : {{film:'Movie',serie:'Series',episode:'Episode',
               categorie:'Category',suppression:'Removal',
               renommage:'Rename'}};

        const parts = [labels[kind] || kind];

        if (category?.textContent?.trim()) {{
            parts.push(category.textContent.trim());
        }}

        const date = originalMeta?.textContent?.match(
            /\\d{{2}}\\/\\d{{2}}(?:\\/\\d{{4}})?\\s+\\d{{2}}:\\d{{2}}/
        );
        if (date) parts.push(date[0]);

        meta.textContent = parts.join(' · ');

        details.append(name, meta);
        row.append(poster, details);
        return row;
    }}

    function updatePreview() {{
        const filter = selectedFilter();

        let available = originals.filter(card => {{
            const kind = card.dataset.filter;
            if (filter === 'all') {{
                return ['film','serie','episode'].includes(kind);
            }}
            return kind === filter;
        }});

        available = available
            .map((card, index) => ({{
                card, index, time: eventTimestamp(card)
            }}))
            .sort((a,b) => b.time - a.time || a.index - b.index)
            .slice(0,6);

        list.replaceChildren(
            ...available.map(item => buildRow(item.card))
        );

        empty.hidden = available.length !== 0;

        const labels = fr
            ? {{all:'Derniers ajouts',
               film:'Derniers films',
               serie:'Dernières séries',
               episode:'Derniers épisodes',
               categorie:'Dernières catégories',
               suppression:'Dernières suppressions',
               renommage:'Derniers renommages'}}
            : {{all:'Latest additions',
               film:'Latest movies',
               serie:'Latest series',
               episode:'Latest episodes',
               categorie:'Latest categories',
               suppression:'Latest removals',
               renommage:'Latest renames'}};

        title.textContent = labels[filter] || labels.all;
    }}

    // La sélection existante pilote aussi l'aperçu.
    document.querySelectorAll('.filter-btn').forEach(button => {{
        new MutationObserver(updatePreview).observe(button, {{
            attributes:true,
            attributeFilter:['class']
        }});
    }});

    allButton?.addEventListener('click', () => {{
        full.open = true;
        full.scrollIntoView({{
            behavior:'smooth',
            block:'start'
        }});
    }});

    // Le lien Nouveautés du menu continue d'ouvrir
    // les résultats complets.
    document.querySelectorAll(
        '.xwn-side-nav a[href="#events"]'
    ).forEach(link => {{
        link.addEventListener('click', () => {{
            full.open = true;
        }});
    }});

    // Les événements sont remplacés sans rechargement de page :
    // reconstruire aussi la source des vignettes du tableau de bord.
    window.addEventListener('xwn:events-refreshed', () => {{
        originals = [...document.querySelectorAll('#events .event-card')];
        updatePreview();
    }});

    updatePreview();
}});



/* Navigation persistante et URL */
window.addEventListener('DOMContentLoaded', () => {{
    const full = document.getElementById('xwnFullEvents');
    const dashboard = document.querySelector(
        '.xwn-side-nav a[href="#xwn-home"]'
    );
    const news = document.querySelector(
        '.xwn-side-nav a[href="#events"]'
    );
    const viewAll = document.getElementById('xwnViewAll');
    const heading = document.querySelector('.xwn-page-title');
    const backups = document.getElementById('openBackups');
    const backupPanel = document.getElementById('backupModal');
    const settings = document.getElementById('openSettings');
    const settingsPanel = document.getElementById('settingsModal');
    const returnView = document.getElementById('xwnReturnView');

    if (!full || !dashboard || !news || !backups || !backupPanel || !settings || !settingsPanel) {{
        console.error('G1.3b.2 : navigation introuvable');
        return;
    }}

    const dashboardTitle = UI_LANG === 'fr' ? 'Tableau de bord' : 'Dashboard';
    let lastContentView = 'dashboard';

    function switchView(view) {{
        const isNews = view === 'news';
        const isSettings = view === 'settings';
        const isBackups = view === 'backups';
        const previousView = document.body.dataset.xwnView;
        const wasSettings = previousView === 'settings';
        const wasProtected = previousView === 'settings' || previousView === 'backups';

        /* Tableau de bord sur aujourd'hui */
        if (view === 'dashboard') {{
            const url = new URL(window.location.href);
            const currentDays = url.searchParams.get('days') || '1';

            // Le tableau de bord doit utiliser les données du jour réellement
            // rendues par le serveur, même après navigation AJAX 7/30 jours.
            if (currentDays !== '1' || {days} !== 1) {{
                url.searchParams.set('days', '1');
                url.searchParams.set('view', 'dashboard');

                window.location.assign(
                    url.pathname + url.search
                );
                return;
            }}
        }}


        if (!isSettings && !isBackups) lastContentView = view;
        document.body.dataset.xwnView = view;
        full.open = isNews;
        backupPanel.classList.toggle('open', isBackups);
        backupPanel.setAttribute('aria-hidden', isBackups ? 'false' : 'true');
        settingsPanel.classList.toggle('open', isSettings);
        settingsPanel.setAttribute('aria-hidden', isSettings ? 'false' : 'true');
        if (returnView) returnView.value = view;

        // l'aperçu global reste possible sur le Tableau de bord.
        // Sur Nouveautés, sélectionner Films si aucun filtre n'est actif.
        if (isNews && !document.querySelector('.filter-btn.active')) {{
            document.querySelector('.filter-btn[data-filter="film"]')?.click();
        }}

        const url = new URL(window.location.href);
        url.searchParams.set('view', view);
        history.replaceState(
            null, '',
            url.pathname + url.search + url.hash
        );

        if (heading) {{
            heading.textContent = isBackups
                ? (document.documentElement.lang === 'en' ? 'Backups' : 'Sauvegardes')
                : isSettings
                ? (document.documentElement.lang === 'en'
                    ? 'Settings' : 'Paramètres')
                : isNews
                    ? (document.documentElement.lang === 'en'
                        ? "What's new" : 'Nouveautés')
                    : dashboardTitle;
        }}

        dashboard.classList.toggle('active', view === 'dashboard');
        news.classList.toggle('active', isNews);
        backups.classList.toggle('active', isBackups);
        settings.classList.toggle('active', isSettings);

        dashboard.setAttribute(
            'aria-current', view === 'dashboard' ? 'page' : 'false'
        );
        news.setAttribute(
            'aria-current', isNews ? 'page' : 'false'
        );
        backups.setAttribute('aria-current', isBackups ? 'page' : 'false');
        settings.setAttribute(
            'aria-current', isSettings ? 'page' : 'false'
        );

        if ((isSettings || isBackups) !== wasProtected) {{
            window.xwnOnSettingsViewChange?.(isSettings || isBackups);
        }}

        if (isNews) {{
            document.querySelectorAll('#events > details.section')
                .forEach(section => {{
                    if (section.style.display !== 'none') {{
                        section.open = true;
                    }}
                }});
        }}

        window.scrollTo({{top:0, behavior:'instant'}});
    }}

    dashboard.addEventListener('click', event => {{
        event.preventDefault();
        switchView('dashboard');
    }});

    news.addEventListener('click', event => {{
        event.preventDefault();
        switchView('news');
    }});

    viewAll?.addEventListener('click', () => {{
        switchView('news');
    }});

    backups.addEventListener('click', () => switchView('backups'));
    settings.addEventListener('click', () => switchView('settings'));
    window.xwnSwitchView = switchView;
    window.xwnLeaveSettings = () => switchView(lastContentView);

    const initial = new URLSearchParams(
        window.location.search
    ).get('view');

    switchView(initial === 'news' ? 'news' : initial === 'settings' ? 'settings' : initial === 'backups' ? 'backups' : 'dashboard');
}});

const searchInput = document.getElementById('searchInput');
const filterButtons = [...document.querySelectorAll('.filter-btn')];

/* utiliser le moteur de filtres existant */
window.addEventListener('DOMContentLoaded', () => {{
    const statButtons = [
        ...document.querySelectorAll('.xwn-stat-button')
    ];

    function syncStatSelection() {{
        const active = document.querySelector(
            '.filter-btn.active'
        );

        const current = active
            ? active.dataset.filter
            : 'all';

        statButtons.forEach(button => {{
            const selected =
                button.dataset.targetFilter === current;

            button.classList.toggle(
                'is-selected', selected
            );

            button.setAttribute(
                'aria-pressed', String(selected)
            );
        }});
    }}

    statButtons.forEach(button => {{
        button.addEventListener('click', () => {{
            const target = button.dataset.targetFilter;

            const existing = filterButtons.find(
                item => item.dataset.filter === target
            );

            if (existing) {{
                existing.click();
                syncStatSelection();
            }}
        }});
    }});

    filterButtons.forEach(button => {{
        const observer = new MutationObserver(
            syncStatSelection
        );

        observer.observe(button, {{
            attributes: true,
            attributeFilter: ['class']
        }});
    }});

    syncStatSelection();
}});

// ces nœuds sont renouvelés lorsque la période change sans recharger.
let cards = [...document.querySelectorAll('#events .event-card')];
let details = [...document.querySelectorAll('#events .section')];
let dayGroups = [...document.querySelectorAll('#events .day-group')];
let dayPicker = document.querySelector('#events .xwn-day-picker');
let dayTiles = [...document.querySelectorAll('#events .xwn-day-tile')];
let dayStorageKey = dayPicker ? 'xwnSelectedDay_' + dayPicker.dataset.period : '';
const storedDay = dayStorageKey ? sessionStorage.getItem(dayStorageKey) : '';
let activeDay = dayTiles.find(tile => tile.dataset.day === storedDay)?.dataset.day ||
    dayTiles[0]?.dataset.day || '';
let noResults = document.getElementById('noResults');
const UI_LANG = {json.dumps(lang, ensure_ascii=False)};
const TXT = {{
    change: {json.dumps(L('changement', 'change'), ensure_ascii=False)},
    changes: {json.dumps(L('changements', 'changes'), ensure_ascii=False)},
    movie: {json.dumps(L('film', 'movie'), ensure_ascii=False)},
    movies: {json.dumps(L('films', 'movies'), ensure_ascii=False)},
    seriesOne: {json.dumps(L('série', 'series'), ensure_ascii=False)},
    seriesMany: {json.dumps(L('séries', 'series'), ensure_ascii=False)},
    episode: {json.dumps(L('épisode', 'episode'), ensure_ascii=False)},
    episodes: {json.dumps(L('épisodes', 'episodes'), ensure_ascii=False)},
    category: {json.dumps(L('catégorie', 'category'), ensure_ascii=False)},
    categories: {json.dumps(L('catégories', 'categories'), ensure_ascii=False)},
    removal: {json.dumps(L('suppression', 'removal'), ensure_ascii=False)},
    removals: {json.dumps(L('suppressions', 'removals'), ensure_ascii=False)},
    rename: {json.dumps(L('renommage', 'rename'), ensure_ascii=False)},
    renames: {json.dumps(L('renommages', 'renames'), ensure_ascii=False)},
    noCountry: {json.dumps(L('Aucun pays', 'No country'), ensure_ascii=False)},
    emailEnabled: {json.dumps(L('Email activé', 'Email enabled'), ensure_ascii=False)},
    disabled: {json.dumps(L('Désactivées', 'Disabled'), ensure_ascii=False)},
    scanRunning: {json.dumps(L('Scan en cours…', 'Scan running…'), ensure_ascii=False)},
    scanFinished: {json.dumps(L('Scan terminé ✅', 'Scan completed ✅'), ensure_ascii=False)},
    scanNow: {json.dumps(L('Scanner maintenant', 'Scan now'), ensure_ascii=False)},
    scanStarted: {json.dumps(L('Scan lancé ✓', 'Scan started ✓'), ensure_ascii=False)},
    launching: {json.dumps(L('Lancement…', 'Starting…'), ensure_ascii=False)},
    invalidMin: {json.dumps(L('Valeur invalide. Minimum : 5 minutes.', 'Invalid value. Minimum: 5 minutes.'), ensure_ascii=False)},
    min5: {json.dumps(L('Minimum : 5 minutes.', 'Minimum: 5 minutes.'), ensure_ascii=False)},
    max1440: {json.dumps(L('Maximum : 1440 minutes.', 'Maximum: 1440 minutes.'), ensure_ascii=False)},
    scanStartFailed: {json.dumps(L('Impossible de lancer le scan', 'Unable to start scan'), ensure_ascii=False)},
    scanFailed: {json.dumps(L('Scan impossible', 'Scan failed'), ensure_ascii=False)},
    backup: {json.dumps(L('Sauvegarde', 'Backup'), ensure_ascii=False)},
    backupsKept: {json.dumps(L('sauvegarde(s) conservée(s)', 'backup(s) kept'), ensure_ascii=False)},
    backupConfirm: {json.dumps(L('Créer une sauvegarde de la base SQLite maintenant ?', 'Create a SQLite database backup now?'), ensure_ascii=False)},
    backingUp: {json.dumps(L('Sauvegarde…', 'Backing up…'), ensure_ascii=False)},
    backupFailed: {json.dumps(L('Échec de la sauvegarde', 'Backup failed'), ensure_ascii=False)},
    backupDone: {json.dumps(L('Sauvegarde effectuée ✓', 'Backup completed ✓'), ensure_ascii=False)},
    backupImpossible: {json.dumps(L('Sauvegarde impossible', 'Backup failed'), ensure_ascii=False)},
    sending: {json.dumps(L('Envoi…', 'Sending…'), ensure_ascii=False)},
    emailSendFailed: {json.dumps(L("Échec de l'envoi", 'Send failed'), ensure_ascii=False)},
    emailSent: {json.dumps(L('Email envoyé ✓', 'Email sent ✓'), ensure_ascii=False)},
    emailTestImpossible: {json.dumps(L('Email de test impossible', 'Test email failed'), ensure_ascii=False)},
    save: {json.dumps(L('Enregistrer', 'Save'), ensure_ascii=False)},
    saving: {json.dumps(L('Enregistrement…', 'Saving…'), ensure_ascii=False)},
    saveFailed: {json.dumps(L('Échec de l’enregistrement', 'Save failed'), ensure_ascii=False)},
    saved: {json.dumps(L('Enregistré ✓', 'Saved ✓'), ensure_ascii=False)},
    saveImpossible: {json.dumps(L('Enregistrement impossible', 'Unable to save'), ensure_ascii=False)},
    immediateWarning: {json.dumps(L(
        'Attention : les notifications en attente seront envoyées immédiatement après l’enregistrement. Continuer ?',
        'Warning: pending notifications will be sent immediately after saving. Continue?'
    ), ensure_ascii=False)},
    rebuildTitle: {json.dumps(L('Recréer la référence pour', 'Rebuild baseline for'), ensure_ascii=False)},
    rebuildBody1: {json.dumps(L('Les événements mémorisés pour ce pays seront nettoyés, même pour les catégories décochées.', 'Remembered events for this country will be cleared, including unchecked categories.'), ensure_ascii=False)},
    rebuildBody2: {json.dumps(L('Au prochain scan, le catalogue présent deviendra la nouvelle référence.', 'On the next scan, the current catalogue will become the new baseline.'), ensure_ascii=False)},
    searchPeriod: {json.dumps(L('Recherche sur', 'Search across'), ensure_ascii=False)},
    results: {json.dumps(L('résultats', 'results'), ensure_ascii=False)},
    result: {json.dumps(L('résultat', 'result'), ensure_ascii=False)},
    matchingDays: {json.dumps(L('journées', 'days'), ensure_ascii=False)},
    matchingDay: {json.dumps(L('journée', 'day'), ensure_ascii=False)},
    days: {json.dumps(L('jours', 'days'), ensure_ascii=False)}
}};

const xwnOperation = document.getElementById('xwnOperation');
const xwnOperationCard = document.getElementById('xwnOperationCard');
const xwnOperationTitle = document.getElementById('xwnOperationTitle');
const xwnOperationMessage = document.getElementById('xwnOperationMessage');
const xwnOperationClose = document.getElementById('xwnOperationClose');
let xwnOperationKind = null;
let xwnOperationToken = '';
let xwnOperationCountry = '';
let xwnOperationLastErrorAt = '';
let xwnOperationFinishing = false;
let xwnOperationGeneration = 0;

function showOperation(title, message, kind = 'generic') {{
    ++xwnOperationGeneration;
    xwnOperationKind = kind;
    xwnOperationTitle.textContent = title;
    xwnOperationMessage.textContent = message;
    xwnOperationCard.classList.remove('done');
    xwnOperationClose.hidden = true;
    xwnOperation.classList.add('open');
    xwnOperation.setAttribute('aria-hidden', 'false');
}}
function setOperationMessage(message) {{
    xwnOperationMessage.textContent = message;
}}
function finishOperation(message, error = false, autoClose = false) {{
    xwnOperationCard.classList.add('done');
    xwnOperationMessage.textContent = message;
    xwnOperationClose.hidden = !error && autoClose;
    if (autoClose) {{
        const generation = xwnOperationGeneration;
        setTimeout(() => {{
            if (generation === xwnOperationGeneration) hideOperation();
        }}, 2000);
    }}
}}
function hideOperation() {{
    xwnOperation.classList.remove('open');
    xwnOperation.setAttribute('aria-hidden', 'true');
    xwnOperationKind = null;
    xwnOperationFinishing = false;
}}
xwnOperationClose?.addEventListener('click', hideOperation);

function showToast(message, type = 'success') {{
    if (!message) return;
    // Ne jamais ecraser le suivi d'une operation longue.
    if (xwnOperationKind && xwnOperationKind !== 'generic') return;
    showOperation(type === 'error'
        ? (UI_LANG === 'fr' ? 'Erreur' : 'Error')
        : (UI_LANG === 'fr' ? 'Information' : 'Information'), message);
    finishOperation(message, type === 'error', type !== 'error');
}}

const sectionFilterMap = {{
    films: 'film',
    series: 'serie',
    episodes: 'episode',
    categories: 'categorie',
    suppressions: 'suppression',
    renommages: 'renommage'
}};

let activeFilter = sessionStorage.getItem('iptvActiveFilter') || 'all';
const savedSearch = sessionStorage.getItem('iptvSearch') || '';

searchInput.value = savedSearch;

function restoreActiveButton() {{
    const matching = filterButtons.find(
        b => b.dataset.filter === activeFilter
    );

    if (!matching) {{
        activeFilter = 'all';
    }}

    filterButtons.forEach(
        b => b.classList.toggle('active', b.dataset.filter === activeFilter)
    );
}}

function cardEventCount(card) {{
    const n = Number(card.dataset.eventCount || '1');
    return Number.isFinite(n) && n > 0 ? n : 1;
}}

function applyFilters() {{
    const q = searchInput.value.trim().toLowerCase();
    // Sur 7/30 jours, une recherche parcourt l'ensemble des journées déjà
    // chargées. Sans recherche, l'utilisateur retrouve sa journée sélectionnée.
    const searchingAcrossDays = Boolean(q && dayTiles.length);
    if (dayPicker) dayPicker.hidden = searchingAcrossDays;
    let visibleCards = 0;
    let visibleSections = 0;
    let matchingDays = 0;

    cards.forEach(card => {{
        const matchesKind = activeFilter === 'all' || card.dataset.filter === activeFilter;
        const matchesText = !q || card.dataset.search.includes(q);
        const show = matchesKind && matchesText;
        card.classList.toggle('hidden', !show);
        if (show) visibleCards += cardEventCount(card);

        // Si un titre d'épisode correspond, l'afficher sous le nom de la série.
        // Aucun détail superflu lorsque la recherche porte sur la série/catégorie.
        const episodeMatches = card.querySelector('.xwn-episode-search-matches');
        if (episodeMatches) {{
            const inspectEpisodes = show && Boolean(q) &&
                !(card.dataset.searchBase || '').includes(q);
            let matchingEpisodes = 0;
            episodeMatches.querySelectorAll('.xwn-episode-search-line').forEach(line => {{
                const matched = inspectEpisodes &&
                    (line.dataset.episodeSearch || '').includes(q);
                line.hidden = !matched;
                if (matched) matchingEpisodes++;
            }});
            episodeMatches.hidden = matchingEpisodes === 0;
        }}
    }});

    // chaque type de contenu a ses propres categories repliables.
    // La recherche ne deploie que les rubriques contenant des correspondances.
    document.querySelectorAll('#events .xwn-media-category').forEach(group => {{
        const visibleItems = [...group.querySelectorAll('.event-card')]
            .filter(card => !card.classList.contains('hidden'));
        const visibleCount = visibleItems.reduce((sum, card) => sum + cardEventCount(card), 0);
        group.hidden = visibleCount === 0;
        const countLabel = group.querySelector('.xwn-media-category-count');
        const labelByKind = {{
            film: [TXT.movie, TXT.movies],
            serie: [TXT.seriesOne, TXT.seriesMany],
            episode: [TXT.episode, TXT.episodes]
        }};
        const labels = labelByKind[group.dataset.contentKind] || [TXT.change, TXT.changes];
        if (countLabel) {{
            countLabel.textContent = `${{visibleCount}} ${{visibleCount === 1 ? labels[0] : labels[1]}}`;
        }}
        if (q && visibleCount > 0) {{
            if (!group.open) {{
                group.open = true;
                group.dataset.xwnSearchOpened = '1';
            }}
        }} else if (group.dataset.xwnSearchOpened === '1') {{
            group.open = false;
            delete group.dataset.xwnSearchOpened;
        }}
    }});

    // Dans les vues 7/30 jours, chaque journée devient une ligne repliable.
    // La recherche masque les jours sans résultat et ouvre automatiquement
    // ceux qui contiennent une correspondance.
    dayGroups.forEach(group => {{
        const groupCards = [...group.querySelectorAll('.event-card')];
        const visibleGroupCards = groupCards.filter(c => !c.classList.contains('hidden'));
        const visibleCount = visibleGroupCards
            .reduce((sum, c) => sum + cardEventCount(c), 0);
        const badge = group.querySelector('.day-count');
        const breakdown = group.querySelector('.day-breakdown');

        if (badge) {{
            badge.textContent = `${{visibleCount}} ${{visibleCount === 1 ? TXT.change : TXT.changes}}`;
        }}

        if (breakdown) {{
            const counts = {{}};
            visibleGroupCards.forEach(card => {{
                const key = card.dataset.filter || 'autre';
                counts[key] = (counts[key] || 0) + cardEventCount(card);
            }});
            const labels = [
                ['film', TXT.movie, TXT.movies],
                ['serie', TXT.seriesOne, TXT.seriesMany],
                ['episode', TXT.episode, TXT.episodes],
                ['categorie', TXT.category, TXT.categories],
                ['suppression', TXT.removal, TXT.removals],
                ['renommage', TXT.rename, TXT.renames]
            ];
            breakdown.replaceChildren();
            const parts = labels.filter(([key]) => counts[key]);

            parts.forEach(([key, one, many], index) => {{
                if (index > 0) {{
                    breakdown.appendChild(document.createTextNode(' · '));
                }}

                const number = document.createElement('span');
                number.className = 'day-breakdown-number';
                number.textContent = String(counts[key]);
                breakdown.appendChild(number);
                breakdown.appendChild(
                    document.createTextNode(` ${{counts[key] === 1 ? one : many}}`)
                );
            }});
        }}

        if (dayTiles.length) {{
            const selected = group.dataset.day === activeDay;
            // En recherche, afficher toutes les dates avec des correspondances.
            // Hors recherche, revenir au seul jour sélectionné, sans le changer.
            const showGroup = searchingAcrossDays ? visibleCount > 0 : selected;
            if (searchingAcrossDays && showGroup) matchingDays++;
            group.style.display = showGroup ? '' : 'none';
            group.open = showGroup;
            const empty = group.querySelector('.xwn-day-empty');
            if (empty) empty.hidden = visibleCount > 0;
            const headingCount = group.querySelector('.xwn-day-content-count');
            if (headingCount) {{
                headingCount.textContent = `${{visibleCount}} ${{visibleCount === 1 ? TXT.change : TXT.changes}}`;
            }}
            const tile = dayTiles.find(x => x.dataset.day === group.dataset.day);
            if (tile) {{
                tile.querySelector('.xwn-day-tile-count').textContent = String(visibleCount);
                tile.classList.toggle('is-active', selected);
                tile.setAttribute('aria-pressed', String(selected));
            }}
        }} else {{
            group.style.display = visibleCount > 0 ? '' : 'none';
            if (q && visibleCount > 0) group.open = true;
        }}
    }});

    details.forEach(section => {{
        const sectionKind = sectionFilterMap[section.id];
        const filterAllowsSection =
            activeFilter === 'all' || sectionKind === activeFilter;

        if (!filterAllowsSection) {{
            section.style.display = 'none';
            return;
        }}

        const sectionCards = [...section.querySelectorAll('.event-card')];
        const visible = sectionCards
            .filter(c => !c.classList.contains('hidden'))
            .reduce((sum, c) => sum + cardEventCount(c), 0);
        const badge = section.querySelector('.summary-count');

        if (badge) {{
            badge.textContent = visible;
        }}

        if (sectionCards.length === 0) {{
            // Sans recherche : on garde la section pertinente visible,
            // même à 0, afin que le compteur reste compréhensible.
            // Avec une recherche : une section vide n'apporte rien.
            section.style.display = q ? 'none' : '';
        }} else {{
            section.style.display = visible > 0 ? '' : 'none';
        }}

        if (section.style.display !== 'none') {{
            visibleSections++;
        }}
    }});

    const periodSearchSummary = document.querySelector('#events .xwn-period-search-summary');
    if (periodSearchSummary) {{
        periodSearchSummary.hidden = !searchingAcrossDays;
        if (searchingAcrossDays) {{
            const days = dayPicker?.dataset.period || '';
            periodSearchSummary.textContent =
                `${{TXT.searchPeriod}} ${{days}} ${{TXT.days}} · ${{visibleCards}} ` +
                `${{visibleCards === 1 ? TXT.result : TXT.results}} · ` +
                `${{matchingDays}} ${{matchingDays === 1 ? TXT.matchingDay : TXT.matchingDays}}`;
        }}
    }}
    noResults.classList.toggle(
        'visible',
        (searchingAcrossDays && visibleCards === 0) ||
        (!dayTiles.length &&
            (q || activeFilter !== 'all') &&
            visibleCards === 0 && visibleSections === 0)
    );
}}

searchInput.addEventListener('input', () => {{
    sessionStorage.setItem('iptvSearch', searchInput.value);
    applyFilters();
}});

filterButtons.forEach(btn => {{
    btn.addEventListener('click', () => {{
        activeFilter = btn.dataset.filter;
        sessionStorage.setItem('iptvActiveFilter', activeFilter);

        filterButtons.forEach(
            b => b.classList.toggle('active', b === btn)
        );

        applyFilters();
        if (document.body.dataset.xwnView === 'news') {{
            // La section choisie s'ouvre; ses categories restent fermees.
            details.forEach(section => {{
                if (section.style.display !== 'none') section.open = true;
            }});
        }}
    }});
}});

restoreActiveButton();
applyFilters();

// réutiliser les contrôles de date après remplacement des résultats.
function bindDayControls() {{
    dayTiles.forEach(tile => {{
        tile.addEventListener('click', () => {{
            activeDay = tile.dataset.day;
            sessionStorage.setItem(dayStorageKey, activeDay);
            applyFilters();
            const panel = document.getElementById('xwnFullEvents');
            if (panel) panel.scrollTop = 0;
        }});
    }});
    // Faire défiler seulement la réglette, jamais la page entière.
    if (activeDay && dayTiles.length) {{
        const rail = dayPicker?.querySelector('.xwn-day-rail');
        const chosen = dayTiles.find(tile => tile.dataset.day === activeDay);
        if (rail && chosen) rail.scrollLeft = Math.max(0, chosen.offsetLeft - rail.offsetLeft);
    }}
    dayPicker?.querySelectorAll('.xwn-day-scroll').forEach(button => {{
        button.addEventListener('click', () => {{
            const rail = dayPicker?.querySelector('.xwn-day-rail');
            if (rail) rail.scrollBy({{
                left: Number(button.dataset.direction) * rail.clientWidth * .75,
                behavior: 'smooth'
            }});
        }});
    }});
}}
bindDayControls();

// Changer uniquement la liste d'événements, sans recréer la page et ses menus.
function refreshPeriodContent() {{
    cards = [...document.querySelectorAll('#events .event-card')];
    details = [...document.querySelectorAll('#events .section')];
    dayGroups = [...document.querySelectorAll('#events .day-group')];
    dayPicker = document.querySelector('#events .xwn-day-picker');
    dayTiles = [...document.querySelectorAll('#events .xwn-day-tile')];
    dayStorageKey = dayPicker ? 'xwnSelectedDay_' + dayPicker.dataset.period : '';
    const stored = dayStorageKey ? sessionStorage.getItem(dayStorageKey) : '';
    activeDay = dayTiles.find(tile => tile.dataset.day === stored)?.dataset.day ||
        dayTiles[0]?.dataset.day || '';
    noResults = document.getElementById('noResults');
    bindDayControls();
    applyFilters();
    // Avertir le tableau de bord que les cartes sources ont été remplacées.
    window.dispatchEvent(new Event('xwn:events-refreshed'));
    if (document.body.dataset.xwnView === 'news') {{
        details.forEach(section => {{
            if (section.style.display !== 'none') section.open = true;
        }});
    }}
}}

// Garder un emplacement neutre lorsqu'une affiche fournisseur ne charge pas.
document.getElementById('events')?.addEventListener('error', event => {{
    if (event.target.matches?.('.xwn-media-poster img')) event.target.remove();
}}, true);

const periodLinks = [...document.querySelectorAll('.period-tab')];
const eventsContainer = document.getElementById('events');
const periodSummary = document.querySelector('.hero-sub');
let activePeriod = Number(new URL(location.href).searchParams.get('days') || '1');
let periodRequest = 0;
// Conserver les périodes consultées pour un retour immédiat lors du prochain clic.
const periodCache = new Map([[activePeriod, {{
    markup: eventsContainer.innerHTML,
    summary: periodSummary?.textContent || ''
}}]]);

async function selectPeriod(days, updateUrl = true) {{
    if (![1, 7, 30].includes(days)) return;
    if (days === activePeriod) {{
        // Annuler un chargement précédent si l'utilisateur revient au jour courant.
        ++periodRequest;
        periodLinks.forEach(link => link.classList.remove('is-period-loading'));
        return;
    }}
    const requestId = ++periodRequest;
    const targetUrl = new URL(location.href);
    targetUrl.searchParams.set('days', String(days));
    targetUrl.searchParams.set('view', 'news');
    try {{
        periodLinks.forEach(link => link.classList.add('is-period-loading'));
        let content = periodCache.get(days);
        if (!content) {{
            const response = await fetch(targetUrl.pathname + targetUrl.search, {{
                cache: 'no-store', headers: {{'Accept': 'text/html'}}
            }});
            if (!response.ok) throw new Error(String(response.status));
            const remote = new DOMParser().parseFromString(await response.text(), 'text/html');
            const remoteEvents = remote.getElementById('events');
            const remoteSummary = remote.querySelector('.hero-sub');
            if (!remoteEvents || !remoteSummary) throw new Error('Résultats absents');
            content = {{markup: remoteEvents.innerHTML, summary: remoteSummary.textContent}};
            periodCache.set(days, content);
        }}
        if (requestId !== periodRequest) return;
        eventsContainer.innerHTML = content.markup;
        if (periodSummary) periodSummary.textContent = content.summary;
        activePeriod = days;
        periodLinks.forEach(link => {{
            const isActive = Number(new URL(link.href).searchParams.get('days')) === days;
            link.classList.toggle('active', isActive);
            if (isActive) link.setAttribute('aria-current', 'page');
            else link.removeAttribute('aria-current');
        }});
        if (updateUrl) history.pushState({{xwnPeriod: days}}, '', targetUrl.pathname + targetUrl.search);
        refreshPeriodContent();
        const full = document.getElementById('xwnFullEvents');
        if (full) full.scrollTop = 0;
    }} catch (err) {{
        // Repli sur la navigation normale, sans bloquer l'utilisateur.
        if (requestId === periodRequest) window.location.assign(targetUrl.pathname + targetUrl.search);
    }} finally {{
        if (requestId === periodRequest) periodLinks.forEach(link => link.classList.remove('is-period-loading'));
    }}
}}

periodLinks.forEach(link => {{
    link.addEventListener('click', event => {{
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button !== 0) return;
        event.preventDefault();
        const days = Number(new URL(link.href).searchParams.get('days'));
        selectPeriod(days);
    }});
}});
window.addEventListener('popstate', () => {{
    if (document.body.dataset.xwnView !== 'news') return;
    const days = Number(new URL(location.href).searchParams.get('days') || '1');
    if (days !== activePeriod) selectPeriod(days, false);
}});

const settingsModal = document.getElementById('settingsModal');
const openSettings = document.getElementById('openSettings');
const closeSettings = document.getElementById('closeSettings');
const cancelSettings = document.getElementById('cancelSettings');
const categorySearch = document.getElementById('categorySearch');

let pageRefreshTimer = null;
let refreshAfterScanPending = false;
let knownLastSuccessIso = {json.dumps(scan_status.get("last_success_iso", ""), ensure_ascii=False)};
let scanFinishedTimer = null;
let previousScanRunning = false;
let scanFinishedDisplayUntil = 0;
const PAGE_REFRESH_MS = 300000;

// sauvegarder la vue avant un rechargement automatique ou apres scan.
// La sauvegarde est consommee une seule fois : une visite normale garde les
// categories fermees par defaut.
const XWN_RELOAD_STATE_KEY = 'xwnNewsReloadState';

function xwnMediaCategoryKey(group) {{
    const day = group.closest('.history-day')?.dataset.day || 'today';
    const label = group.querySelector('.xwn-media-category-heading h3')?.textContent?.trim() || '';
    return day + '::' + (group.dataset.contentKind || '') + '::' + label;
}}

function reloadPreservingNewsState() {{
    try {{
        if (document.body.dataset.xwnView === 'news') {{
            const openCategories = [...document.querySelectorAll('#events .xwn-media-category[open]')]
                .filter(group => !group.hidden &&
                    (!dayTiles.length || group.closest('.history-day')?.dataset.day === activeDay))
                .map(xwnMediaCategoryKey);
            sessionStorage.setItem(XWN_RELOAD_STATE_KEY, JSON.stringify({{
                path: location.pathname + location.search,
                savedAt: Date.now(),
                openCategories: openCategories,
                scrollTop: document.getElementById('xwnFullEvents')?.scrollTop || 0,
                dayRailScrollLeft: dayPicker?.querySelector('.xwn-day-rail')?.scrollLeft || 0
            }}));
        }} else {{
            sessionStorage.removeItem(XWN_RELOAD_STATE_KEY);
        }}
    }} catch (_) {{
        // Le stockage navigateur est facultatif : le rafraichissement continue.
    }}
    location.reload();
}}

window.addEventListener('DOMContentLoaded', () => {{
    let state;
    try {{
        const raw = sessionStorage.getItem(XWN_RELOAD_STATE_KEY);
        sessionStorage.removeItem(XWN_RELOAD_STATE_KEY);
        if (!raw) return;
        state = JSON.parse(raw);
    }} catch (_) {{ return; }}
    if (document.body.dataset.xwnView !== 'news' ||
        state.path !== location.pathname + location.search ||
        Date.now() - state.savedAt > 120000 || !Array.isArray(state.openCategories)) return;

    const opened = new Set(state.openCategories);
    document.querySelectorAll('#events .xwn-media-category').forEach(group => {{
        if (!group.hidden && opened.has(xwnMediaCategoryKey(group))) group.open = true;
    }});
    // Restaurer la position apres le recalcul de la hauteur des categories.
    requestAnimationFrame(() => {{
        requestAnimationFrame(() => {{
            const full = document.getElementById('xwnFullEvents');
            if (full) full.scrollTop = Number(state.scrollTop) || 0;
            const rail = dayPicker?.querySelector('.xwn-day-rail');
            if (rail) rail.scrollLeft = Number(state.dayRailScrollLeft) || 0;
        }});
    }});
}});

function schedulePageRefresh() {{
    if (pageRefreshTimer) clearTimeout(pageRefreshTimer);
    pageRefreshTimer = null;
    // Les paramètres sont une page à part entière : ne jamais interrompre le formulaire.
    if (['settings','backups'].includes(document.body.dataset.xwnView)) return;
    pageRefreshTimer = setTimeout(async () => {{
        try {{ await refreshAfterBaselineReset(); }} catch (err) {{ console.warn(err); }}
        schedulePageRefresh();
    }}, PAGE_REFRESH_MS);
}}

// La navigation ne modifie pas les paramètres. Elle suspend simplement le reload.
window.xwnOnSettingsViewChange = (isOpen) => {{
    if (isOpen) {{
        if (pageRefreshTimer) clearTimeout(pageRefreshTimer);
        pageRefreshTimer = null;
    }} else if (refreshAfterScanPending) {{
        refreshAfterScanPending = false;
        refreshAfterBaselineReset().catch(err => console.warn(err));
        schedulePageRefresh();
    }} else {{
        schedulePageRefresh();
    }}
}};

// Compatibilité des anciens boutons Fermer / Annuler : retour à la vue précédente.
function setSettingsOpen(open) {{
    if (open) window.xwnSwitchView?.('settings');
    else window.xwnLeaveSettings?.();
}}
if (closeSettings) closeSettings.addEventListener('click', () => setSettingsOpen(false));
if (cancelSettings) cancelSettings.addEventListener('click', () => {{
    document.getElementById('settingsForm')?.reset();
    setSettingsOpen(false);
}});

schedulePageRefresh();

document.querySelectorAll('input[name="countries"]').forEach(checkbox => {{
    checkbox.addEventListener('change', () => {{
        const panel = checkbox.closest('.country-panel');
        if (!panel) return;

        const code = panel.dataset.countryPanel;
        const tab = document.querySelector(
            `.country-tab[data-country="${{CSS.escape(code)}}"]`
        );

        if (tab) tab.classList.toggle('monitored', checkbox.checked);
    }});
}});

document.querySelectorAll('.country-tab').forEach(btn => {{
    btn.addEventListener('click', () => {{
        document.querySelectorAll('.country-tab').forEach(x => x.classList.toggle('active', x === btn));
        document.querySelectorAll('.country-panel').forEach(panel => {{
            panel.classList.toggle('active', panel.dataset.countryPanel === btn.dataset.country);
        }});
        if (categorySearch) {{
            categorySearch.value = '';
            categorySearch.dispatchEvent(new Event('input'));
        }}
    }});
}});

if (categorySearch) categorySearch.addEventListener('input', () => {{
    const q = categorySearch.value.trim().toLowerCase();
    document.querySelectorAll('.country-panel.active .category-option').forEach(row => {{
        row.style.display = !q || row.dataset.catSearch.includes(q) ? '' : 'none';
    }});
}});

const runBackupNow = document.getElementById('runBackupNow');
const runScanNow = document.getElementById('runScanNow');
const runBackupQuick = document.getElementById('runBackupQuick');
const runBackupSettings = document.getElementById('runBackupSettings');
const runScanQuick = document.getElementById('runScanQuick');

const scanActionButtons = [runScanNow, runScanQuick].filter(Boolean);
const backupActionButtons = [runBackupNow, runBackupQuick, runBackupSettings].filter(Boolean);

backupActionButtons.forEach(btn => {{
    btn.dataset.idleText = btn.textContent;
}});

const testEmailBtn = document.getElementById('testEmailBtn');
const scanIntervalMode = document.getElementById('scanIntervalMode');
const scanIntervalCustom = document.getElementById('scanIntervalCustom');
const scanCustomWrap = document.getElementById('scanCustomWrap');
const settingsForm = document.getElementById('settingsForm');

function syncScanCustomVisibility() {{
    if (!scanIntervalMode || !scanCustomWrap) return;
    const custom = scanIntervalMode.value === 'custom';
    scanCustomWrap.classList.toggle('scan-custom-hidden', !custom);
    scanCustomWrap.classList.toggle('scan-custom-visible', custom);
}}
if (scanIntervalMode) scanIntervalMode.addEventListener('change', syncScanCustomVisibility);
syncScanCustomVisibility();

function normalizeScanCustomInput(showMessage = false) {{
    if (!scanIntervalCustom) return true;
    const raw = scanIntervalCustom.value.trim();
    const value = Number(raw);
    let corrected = null;
    let message = '';

    if (!raw || !Number.isFinite(value)) {{
        corrected = 5;
        message = TXT.invalidMin;
    }} else if (value < 5) {{
        corrected = 5;
        message = TXT.min5;
    }} else if (value > 1440) {{
        corrected = 1440;
        message = TXT.max1440;
    }}

    if (corrected !== null) {{
        scanIntervalCustom.value = String(corrected);
        if (showMessage) alert(message);
        return false;
    }}
    return true;
}}

if (scanIntervalCustom) {{
    scanIntervalCustom.addEventListener('blur', () => normalizeScanCustomInput(true));
}}

function applySettingsSummary(summary) {{
    if (!summary) return;
    const countryDisplay = summary.country_display || TXT.noCountry;
    const monitorCountries = document.getElementById('monitorCountryDisplay');
    const catalogCountries = document.getElementById('catalogCountryDisplay');
    const vodCount = document.getElementById('catalogVodCategoryCount');
    const seriesCount = document.getElementById('catalogSeriesCategoryCount');
    if (monitorCountries) monitorCountries.textContent = countryDisplay;
    if (catalogCountries) catalogCountries.textContent = countryDisplay;
    if (vodCount && summary.vod_categories !== undefined) vodCount.textContent = String(summary.vod_categories);
    if (seriesCount && summary.series_categories !== undefined) seriesCount.textContent = String(summary.series_categories);
    const notifStatus = document.getElementById('notificationSystemStatus');
    if (notifStatus && summary.email_enabled !== undefined) {{
        notifStatus.textContent = summary.email_enabled ? TXT.emailEnabled : TXT.disabled;
    }}
}}

function applyScanStatus(status, scanJustFinished = false) {{
    if (!status) return;
    if (Date.now() < scanFinishedDisplayUntil) {{
    const quickNext = document.getElementById('nextScanValue');
    if (quickNext) quickNext.textContent = TXT.scanFinished;
}}
    const last = status.last_detail || '—';
    const next = status.next_detail || '—';
    const wasRunning = previousScanRunning;
    previousScanRunning = !!status.running;
    const interval = String(status.interval_minutes ?? '—');

    const settingsLast = document.getElementById('scanSettingsLast');
    const settingsNext = document.getElementById('scanSettingsNext');
    const quickLast = document.getElementById('lastScanValue');
    const quickNext = document.getElementById('nextScanValue');
    const systemInterval = document.getElementById('scanSystemInterval');

    if (settingsLast) settingsLast.textContent = last;
    if (settingsNext) settingsNext.textContent = next;
    if (quickLast) quickLast.textContent = last;
    if (quickNext) {{
    if (scanJustFinished) {{
        scanFinishedDisplayUntil = Date.now() + 3000;

        quickNext.textContent = TXT.scanFinished;

        clearTimeout(scanFinishedTimer);
        scanFinishedTimer = setTimeout(() => {{
            scanFinishedDisplayUntil = 0;
        }}, 3000);

    }} else if (Date.now() >= scanFinishedDisplayUntil) {{
        quickNext.textContent = `≈ ${{next}}`;
    }}
}}
    if (systemInterval) systemInterval.textContent = interval;
    scanActionButtons.forEach(btn => {{
        btn.disabled = !!status.running;
        btn.textContent = status.running ? TXT.scanRunning : TXT.scanNow;
    }});
}}

async function refreshScanStatus() {{
    try {{
        const response = await fetch('/api/scan/status', {{ cache: 'no-store' }});
        if (!response.ok) return;

        const status = await response.json();
        if (!xwnOperationKind && status.baseline?.active && status.baseline.token) {{
            xwnOperationToken = status.baseline.token;
            xwnOperationCountry = status.baseline.country;
            xwnOperationLastErrorAt = status.last_error_at || '';
            xwnOperationFinishing = false;
            showOperation((UI_LANG === 'fr' ? 'Recréation de la référence — ' : 'Rebuilding baseline — ') + xwnOperationCountry,
                UI_LANG === 'fr' ? 'Reconstruction en cours…' : 'Rebuild in progress…', 'baseline');
        }}

        const latestSuccessIso = status.last_success_iso || '';
        const scanJustFinished = latestSuccessIso && latestSuccessIso !== knownLastSuccessIso;

        if (scanJustFinished) {{
        knownLastSuccessIso = latestSuccessIso;
}}

applyScanStatus(status, scanJustFinished);

if (xwnOperationKind === 'baseline') {{
            if (!xwnOperationToken || xwnOperationCard.classList.contains('done')) return;
            const baseline = status.baseline || {{}};
            if (xwnOperationToken && baseline.last_completed_token === xwnOperationToken && !baseline.active) {{
                if (!xwnOperationFinishing) {{
                    xwnOperationFinishing = true;
                    setOperationMessage(UI_LANG === 'fr'
                        ? 'Référence reconstruite. Actualisation du tableau de bord…'
                        : 'Baseline rebuilt. Updating dashboard…');
                    try {{ await refreshAfterBaselineReset(); }} catch (err) {{ console.warn(err); }}
                    window.xwnSwitchView?.('dashboard');
                    finishOperation(UI_LANG === 'fr' ? 'Référence recréée avec succès ✓' : 'Baseline rebuilt successfully ✓');
                    const generation = xwnOperationGeneration;
                    setTimeout(() => {{ if (generation === xwnOperationGeneration) hideOperation(); }}, 1800);
                }}
                return;
            }}
            if (baseline.error) {{
                finishOperation(baseline.error, true);
                return;
            }}
            if (!status.running && status.last_error && status.last_error_at &&
                status.last_error_at > xwnOperationToken.slice(xwnOperationToken.indexOf(':') + 1) &&
                status.last_error_at !== xwnOperationLastErrorAt) {{
                xwnOperationLastErrorAt = status.last_error_at;
                finishOperation((UI_LANG === 'fr' ? 'Reconstruction interrompue : ' : 'Rebuild interrupted: ') + status.last_error, true);
                return;
            }}
            setOperationMessage(status.running
                ? (UI_LANG === 'fr' ? 'Scan du fournisseur en cours. Reconstruction de la référence…' : 'Provider scan in progress. Rebuilding baseline…')
                : (UI_LANG === 'fr' ? 'En attente du scan de reconstruction…' : 'Waiting for the rebuild scan…'));
            return;
        }}
        if (xwnOperationKind === 'scan' && !xwnOperationCard.classList.contains('done')) {{
            if (!status.running && scanJustFinished) {{
                finishOperation(UI_LANG === 'fr' ? 'Scan terminé avec succès ✓' : 'Scan completed successfully ✓');
                setTimeout(hideOperation, 1800);
            }} else if (!status.running && status.last_error && status.last_error_at !== xwnOperationLastErrorAt) {{
                finishOperation(status.last_error, true);
            }}
        }}
        if (scanJustFinished) {{
            if (['settings','backups'].includes(document.body.dataset.xwnView)) {{
                refreshAfterScanPending = true;
            }} else {{
                try {{ await refreshAfterBaselineReset(); }} catch (err) {{ console.warn(err); }}
            }}
        }}
    }} catch (err) {{
        // Le polling du scan ne doit jamais perturber l'interface.
    }}
}}

async function handleRunScanNow() {{
    showOperation(UI_LANG === 'fr' ? 'Analyse du catalogue' : 'Catalogue scan',
        UI_LANG === 'fr' ? 'Démarrage du scan…' : 'Starting scan…', 'scan');
    xwnOperationLastErrorAt = '';
    scanActionButtons.forEach(btn => {{
        btn.disabled = true;
        btn.textContent = TXT.launching;
    }});

    try {{
        const response = await fetch('/scan/run?ajax=1', {{
            method: 'POST',
            headers: {{ 'Accept': 'application/json' }},
            body: new URLSearchParams({{ return_days: String({days}) }}),
        }});
        const result = await response.json();

        if (!response.ok || !result.ok) {{
            throw new Error(result.error || TXT.scanStartFailed);
        }}

        applyScanStatus(result.status);
        xwnOperationLastErrorAt = result.status?.last_error_at || '';
        setOperationMessage(result.started
            ? (UI_LANG === 'fr' ? 'Analyse en cours…' : 'Scanning…')
            : (UI_LANG === 'fr' ? 'Un scan est déjà en cours…' : 'A scan is already running…'));

    }} catch (err) {{
        finishOperation(`${{TXT.scanFailed}}: ${{err.message || err}}`, true);

        scanActionButtons.forEach(btn => {{
            btn.disabled = false;
            btn.textContent = TXT.scanNow;
        }});
    }}
}}

scanActionButtons.forEach(btn => btn.addEventListener('click', handleRunScanNow));

function applyBackupStatus(status) {{
    if (!status) return;
    const detail = status.detail || '—';
    const count = String(status.count ?? 0);
    const label = status.label || TXT.backup;

    const settingsDetail = document.getElementById('backupSettingsDetail');
    const settingsCount = document.getElementById('backupSettingsCount');
    const settingsLatestSize = document.getElementById('backupSettingsLatestSize');
    const settingsTotalSize = document.getElementById('backupSettingsTotalSize');
    const systemDetail = document.getElementById('backupSystemDetail');
    const systemCount = document.getElementById('backupSystemCount');
    const systemLatestSize = document.getElementById('backupSystemLatestSize');
    const systemTotalSize = document.getElementById('backupSystemTotalSize');
    const pill = document.getElementById('backupStatusPill');
    const pillText = document.getElementById('backupStatusText');

    if (settingsDetail) settingsDetail.textContent = detail;
    if (settingsCount) settingsCount.textContent = count;
    if (settingsLatestSize) settingsLatestSize.textContent = status.latest_size || '—';
    if (settingsTotalSize) settingsTotalSize.textContent = status.total_size || '—';
    if (systemDetail) systemDetail.textContent = detail;
    if (systemCount) systemCount.textContent = count;
    if (systemLatestSize) systemLatestSize.textContent = status.latest_size || '—';
    if (systemTotalSize) systemTotalSize.textContent = status.total_size || '—';
    const manualCount = document.getElementById('backupSystemManualCount');
    const manualTotalSize = document.getElementById('backupSystemManualTotalSize');
    if (manualCount) manualCount.textContent = String(status.manual_count ?? 0);
    if (manualTotalSize) manualTotalSize.textContent = status.manual_total_size || '—';
    if (pillText) {{
        const parts = detail.split(/\\s+/);
        pillText.textContent = `${{label}} · ${{parts[0] || '—'}}`;
        if (parts.length > 1) {{
            const time = document.createElement('span');
            time.className = 'backup-status-time';
            time.textContent = parts.slice(1).join(' ');
            pillText.appendChild(time);
        }}
    }}
    if (pill) {{
        pill.classList.remove('ok', 'warn', 'error');
        if (status.class) pill.classList.add(status.class);
        pill.title = `${{count}} ${{TXT.backupsKept}}`;
    }}
}}

async function refreshBackupStatus() {{
    try {{
        const response = await fetch('/api/backup/status', {{ cache: 'no-store' }});
        if (!response.ok) return;
        applyBackupStatus(await response.json());
    }} catch (err) {{
        // Une erreur de polling ne doit jamais perturber l'utilisation de la page.
    }}
}}

async function handleRunBackupNow() {{
    showOperation(UI_LANG === 'fr' ? 'Sauvegarde manuelle' : 'Manual backup',
        UI_LANG === 'fr' ? 'Création et vérification de la sauvegarde…' : 'Creating and checking the backup…', 'backup');
    backupActionButtons.forEach(btn => {{
        btn.disabled = true;
        btn.textContent = TXT.backingUp;
    }});

    try {{
        const response = await fetch('/backup/run?ajax=1', {{
            method: 'POST',
            headers: {{ 'Accept': 'application/json' }},
            body: new URLSearchParams({{ return_days: String({days}) }}),
        }});
        const result = await response.json();

        if (!response.ok || !result.ok) {{
            throw new Error(result.error || TXT.backupFailed);
        }}

        applyBackupStatus(result.status);
        await loadRestoreFiles(result.path ? result.path.split('/').pop() : '');

        backupActionButtons.forEach(btn => {{
            btn.textContent = TXT.backupDone;
        }});
        finishOperation(UI_LANG === 'fr' ? 'Sauvegarde créée avec succès ✓' : 'Backup created successfully ✓');
        const generation = xwnOperationGeneration;
        setTimeout(() => {{ if (generation === xwnOperationGeneration) hideOperation(); }}, 1800);

        setTimeout(() => {{
            backupActionButtons.forEach(btn => {{
                btn.textContent = btn.dataset.idleText;
                btn.disabled = false;
            }});
        }}, 2000);

    }} catch (err) {{
        finishOperation(`${{TXT.backupImpossible}}: ${{err.message || err}}`, true);

        backupActionButtons.forEach(btn => {{
            btn.textContent = btn.dataset.idleText;
            btn.disabled = false;
        }});
    }}
}}

backupActionButtons.forEach(btn => btn.addEventListener('click', handleRunBackupNow));

// Restoration is staged, then applied during an automatic application restart.
const restoreSelect = document.getElementById('restoreServerFile');
const downloadSelect = document.getElementById('backupDownloadFile');
const downloadBtn = document.getElementById('backupDownloadBtn');
const restorePcFile = document.getElementById('restorePcFile');
const restorePrepareBtn = document.getElementById('restorePrepareBtn');
const restoreResult = document.getElementById('restoreResult');
async function loadRestoreFiles(preferredName = '') {{
    if (!restoreSelect && !downloadSelect) return;
    try {{
        const response = await fetch('/api/backup/list', {{cache:'no-store'}});
        const result = await response.json();
        if (!response.ok || !result.ok) throw new Error(result.error || 'Backup list unavailable');
        for (const select of [restoreSelect, downloadSelect]) {{
            if (!select) continue;
            const previous = select.value;
            select.replaceChildren();
            const start = document.createElement('option');
            start.value = '';
            start.textContent = '{L("Choisir une sauvegarde serveur", "Select a server backup")}';
            select.appendChild(start);
            for (const item of (result.files || [])) {{
                const option = document.createElement('option');
                option.value = item.name;
                option.textContent = item.name + ' (' + (item.bytes / 1048576).toFixed(1) + ' Mo)';
                select.appendChild(option);
            }}
            if (select === downloadSelect && preferredName &&
                [...select.options].some(option => option.value === preferredName)) {{
                select.value = preferredName;
            }} else if ([...select.options].some(option => option.value === previous)) {{
                select.value = previous;
            }}
        }}
    }} catch (err) {{
        if (restoreResult) restoreResult.textContent = String(err);
    }}
}}
if (downloadBtn) downloadBtn.addEventListener('click', () => {{
    if (!downloadSelect || !downloadSelect.value) {{
        showToast('{L("Sélectionnez une sauvegarde à télécharger.", "Select a backup to download.")}', 'error');
        return;
    }}
    // La navigation déclenche un téléchargement natif sans lire le fichier en JS.
    const link = document.createElement('a');
    link.href = '/api/backup/download?name=' + encodeURIComponent(downloadSelect.value);
    link.download = downloadSelect.value;
    document.body.appendChild(link);
    link.click();
    link.remove();
}});
if (restoreSelect) loadRestoreFiles();
if (restorePcFile) restorePcFile.addEventListener('change', () => {{
    if (restorePcFile.files.length && restoreSelect) restoreSelect.value = '';
}});
if (restoreSelect) restoreSelect.addEventListener('change', () => {{
    if (restoreSelect.value && restorePcFile) restorePcFile.value = '';
}});
// Confirmation de restauration : même présentation et navigation que la référence.
const restoreConfirmModal = document.getElementById('restoreConfirmModal');
if (restoreConfirmModal) document.body.appendChild(restoreConfirmModal);
const restoreConfirmFilename = document.getElementById('restoreConfirmFilename');
const restoreConfirmCancel = document.getElementById('restoreConfirmCancel');
const restoreConfirmClose = document.getElementById('restoreConfirmClose');
const restoreConfirmSubmit = document.getElementById('restoreConfirmSubmit');
let restoreConfirmResolve = null;
let restoreConfirmPreviousFocus = null;

function finishRestoreConfirmation(approved) {{
    if (!restoreConfirmModal || !restoreConfirmResolve) return;
    restoreConfirmModal.classList.remove('open');
    restoreConfirmModal.setAttribute('aria-hidden', 'true');
    const resolve = restoreConfirmResolve;
    restoreConfirmResolve = null;
    if (restoreConfirmPreviousFocus && restoreConfirmPreviousFocus.isConnected) {{
        restoreConfirmPreviousFocus.focus();
    }}
    resolve(approved);
}}

function askRestoreConfirmation(filename) {{
    if (!restoreConfirmModal || restoreConfirmResolve) return Promise.resolve(false);
    restoreConfirmPreviousFocus = document.activeElement;
    restoreConfirmFilename.textContent = filename;
    restoreConfirmModal.setAttribute('aria-hidden', 'false');
    restoreConfirmModal.classList.add('open');
    restoreConfirmCancel.focus();
    return new Promise(resolve => {{ restoreConfirmResolve = resolve; }});
}}

if (restoreConfirmCancel) restoreConfirmCancel.addEventListener('click', () => finishRestoreConfirmation(false));
if (restoreConfirmClose) restoreConfirmClose.addEventListener('click', () => finishRestoreConfirmation(false));
if (restoreConfirmSubmit) restoreConfirmSubmit.addEventListener('click', () => finishRestoreConfirmation(true));
if (restoreConfirmModal) {{
    restoreConfirmModal.addEventListener('click', event => {{
        if (event.target === restoreConfirmModal) finishRestoreConfirmation(false);
    }});
    document.addEventListener('keydown', event => {{
        if (!restoreConfirmModal.classList.contains('open')) return;
        if (event.key === 'Escape') {{
            event.preventDefault();
            event.stopImmediatePropagation();
            finishRestoreConfirmation(false);
        }} else if (event.key === 'Tab') {{
            const elements = [...restoreConfirmModal.querySelectorAll('button:not(:disabled)')];
            if (!elements.length) return;
            const first = elements[0];
            const last = elements[elements.length - 1];
            if (event.shiftKey && document.activeElement === first) {{
                event.preventDefault(); last.focus();
            }} else if (!event.shiftKey && document.activeElement === last) {{
                event.preventDefault(); first.focus();
            }}
        }}
    }}, true);
}}

if (restorePrepareBtn) restorePrepareBtn.addEventListener('click', async () => {{
    const fromPc = restorePcFile && restorePcFile.files.length > 0;
    if (!fromPc && !restoreSelect.value) return;
    const selectedFilename = fromPc ? restorePcFile.files[0].name : restoreSelect.value;
    restorePrepareBtn.disabled = true;
    restoreResult.textContent = '{L("Vérification de la sauvegarde en cours…", "Checking backup integrity…")}';
    try {{
        let checkResponse;
        if (fromPc) {{
            const checkForm = new FormData();
            checkForm.append('file', restorePcFile.files[0]);
            checkResponse = await fetch('/backup/restore/check-upload', {{
                method:'POST', headers:{{'X-Restore-Request':'1'}}, body:checkForm
            }});
        }} else {{
            checkResponse = await fetch('/api/backup/check?name=' + encodeURIComponent(restoreSelect.value), {{cache:'no-store'}});
        }}
        const checkResult = await checkResponse.json();
        if (!checkResponse.ok || !checkResult.ok) {{
            throw new Error(checkResult.error || '{L("Sauvegarde invalide.", "Invalid backup.")}');
        }}
    }} catch (err) {{
        restoreResult.textContent = String(err.message || err);
        restorePrepareBtn.disabled = false;
        return;
    }}
    restoreResult.textContent = '';
    if (!await askRestoreConfirmation(selectedFilename)) {{
        restorePrepareBtn.disabled = false;
        return;
    }}
    showOperation(UI_LANG === 'fr' ? 'Restauration de la sauvegarde' : 'Restoring backup',
        UI_LANG === 'fr' ? 'Préparation et vérification de la restauration…' : 'Preparing and checking restoration…', 'restore');
    let restoreAccepted = false;
    try {{
        let body, headers = {{'X-Restore-Request':'1'}};
        if (fromPc) {{
            body = new FormData();
            body.append('file', restorePcFile.files[0]);
        }} else {{
            body = new URLSearchParams({{name:restoreSelect.value}});
            headers['Content-Type'] = 'application/x-www-form-urlencoded';
        }}
        const res = await fetch(fromPc ? '/backup/restore/upload' : '/backup/restore/prepare', {{method:'POST', headers, body}});
        const data = await res.json();
        if (!res.ok || !data.ok) throw new Error(data.error || 'Restore failed');
        restoreAccepted = true;
        restoreResult.textContent = '{L("Restauration en cours. L’application redémarre automatiquement…", "Restoring backup. The application is restarting automatically…")}';
        setOperationMessage(restoreResult.textContent);
        // Le serveur ferme sa prise HTTP puis se relance dans le même conteneur.
        // La restauration n'est terminée qu'après le retour du service.
        await new Promise(resolve => setTimeout(resolve, 1500));
        const deadline = Date.now() + 90000;
        let restarted = false;
        while (Date.now() < deadline) {{
            try {{
                const health = await fetch('/health?_=' + Date.now(), {{cache:'no-store'}});
                if (health.ok) {{ restarted = true; break; }}
            }} catch (_) {{ /* interruption HTTP normale pendant la relance */ }}
            await new Promise(resolve => setTimeout(resolve, 1000));
        }}
        if (restarted) {{
            // La restauration reprend directement sur une vue reconstruite
            // à partir de la base restaurée, sans afficher l'ancien panneau.
            window.location.replace('/?days=1&view=dashboard');
            return;
        }}
        restoreResult.textContent = '{L("Le retour du service n’a pas été confirmé. Vérifiez le journal de l’application avant toute nouvelle restauration.", "The service has not been confirmed online. Check the application logs before attempting another restore.")}';
        finishOperation(restoreResult.textContent, true);
    }} catch (err) {{
        restoreResult.textContent = String(err.message || err);
        finishOperation(restoreResult.textContent, true);
    }}
    finally {{ if (!restoreAccepted) restorePrepareBtn.disabled = false; }}
}});


if (testEmailBtn) testEmailBtn.addEventListener('click', async () => {{
    const originalText = testEmailBtn.textContent;
    testEmailBtn.disabled = true;
    testEmailBtn.textContent = TXT.sending;
    showOperation(UI_LANG === 'fr' ? 'Email de test' : 'Test email',
        UI_LANG === 'fr' ? 'Envoi en cours…' : 'Sending…', 'email');
    try {{
        const params = new URLSearchParams(new FormData(settingsForm));
        const response = await fetch('/notifications/test', {{
            method: 'POST',
            headers: {{
                'Accept': 'application/json',
                'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8',
            }},
            body: params.toString(),
        }});
        const result = await response.json();
        if (!response.ok || !result.ok) {{
            throw new Error(result.error || TXT.emailSendFailed);
        }}
        testEmailBtn.textContent = TXT.emailSent;
        finishOperation(TXT.emailSent);
        const generation = xwnOperationGeneration;
        setTimeout(() => {{ if (generation === xwnOperationGeneration) hideOperation(); }}, 1800);
        setTimeout(() => {{
            testEmailBtn.textContent = originalText;
            testEmailBtn.disabled = false;
        }}, 1800);
    }} catch (err) {{
        finishOperation(`${{TXT.emailTestImpossible}}: ${{err.message || err}}`, true);
        testEmailBtn.textContent = originalText;
        testEmailBtn.disabled = false;
    }}
}});

const backupForm = document.getElementById('backupForm');
if (backupForm) backupForm.addEventListener('submit', async (e) => {{
    e.preventDefault();
    const button = backupForm.querySelector('.save-btn');
    const originalText = button ? button.textContent : TXT.save;
    if (button) {{
        button.disabled = true;
        button.textContent = TXT.saving;
    }}
    try {{
        const response = await fetch('/backup/settings', {{
            method:'POST', headers:{{
                'Accept':'application/json',
                'Content-Type':'application/x-www-form-urlencoded;charset=UTF-8'
            }}, body:new URLSearchParams(new FormData(backupForm)).toString()
        }});
        const result = await response.json();
        if (!response.ok || !result.ok) throw new Error(result.error || TXT.saveFailed);
        applyBackupStatus(result.status);
        if (button) {{
            button.textContent = TXT.saved;
            await new Promise(resolve => setTimeout(resolve, 2000));
        }}
    }} catch(err) {{
        showToast(`${{TXT.saveImpossible}}: ${{err.message || err}}`, 'error');
    }} finally {{
        if (button) {{
            button.textContent = originalText;
            button.disabled = false;
        }}
    }}
}});

if (settingsForm) settingsForm.addEventListener('submit', async (e) => {{
    e.preventDefault();

    const digestSelect = settingsForm.querySelector('#emailDigestHours');
    const emailEnabled = settingsForm.querySelector('input[name="email_enabled"]');

    if (
        digestSelect &&
        emailEnabled &&
        emailEnabled.checked &&
        digestSelect.value === '0' &&
        digestSelect.dataset.savedValue !== '0'
    ) {{
        const ok = confirm(TXT.immediateWarning);
        if (!ok) {{
            digestSelect.value = digestSelect.dataset.savedValue || '2';
            return;
        }}
    }}

    const submitBtn = settingsForm.querySelector('.save-btn');
    const originalText = submitBtn ? submitBtn.textContent : TXT.save;
    if (submitBtn) {{
        submitBtn.disabled = true;
        submitBtn.textContent = TXT.saving;
    }}
    try {{
        if (scanIntervalMode && scanIntervalMode.value === 'custom' && scanIntervalCustom) {{
            // Le navigateur autorise la saisie clavier hors bornes malgré min/max.
            // On corrige donc visuellement la valeur avant de l'envoyer au serveur.
            normalizeScanCustomInput(true);
        }}
        const params = new URLSearchParams(new FormData(settingsForm));
        const response = await fetch('/settings?ajax=1', {{
            method: 'POST',
            headers: {{
                'Accept': 'application/json',
                'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8',
            }},
            body: params.toString(),
        }});
        const result = await response.json();
        if (!response.ok || !result.ok) {{
            throw new Error(result.error || TXT.saveFailed);
        }}
        applySettingsSummary(result.summary);
        applyBackupStatus(result.status);
        applyScanStatus(result.scan_status);
        if (digestSelect) digestSelect.dataset.savedValue = digestSelect.value;
        if (submitBtn) {{
            submitBtn.textContent = TXT.saved;
            setTimeout(() => {{
                submitBtn.textContent = originalText;
                submitBtn.disabled = false;
            }}, 1400);
        }}
        // Important : la fenêtre Paramètres reste ouverte. Aucun reload complet.
    }} catch (err) {{
        showToast(`${{TXT.saveImpossible}}: ${{err.message || err}}`, 'error');
        if (submitBtn) {{
            submitBtn.textContent = originalText;
            submitBtn.disabled = false;
        }}
    }}
}});

// Actualise les états sans recharger la page.
refreshScanStatus();
setInterval(refreshScanStatus, 5000);
refreshBackupStatus();
setInterval(refreshBackupStatus, 10000);

// La page Paramètres masque ses autres enfants : sortir la confirmation du layout.
const baselineConfirmModal = document.getElementById('baselineConfirmModal');
if (baselineConfirmModal) document.body.appendChild(baselineConfirmModal);
const baselineConfirmCountry = document.getElementById('baselineConfirmCountry');
const baselineConfirmCancel = document.getElementById('baselineConfirmCancel');
const baselineConfirmClose = document.getElementById('baselineConfirmClose');
const baselineConfirmSubmit = document.getElementById('baselineConfirmSubmit');
let baselinePendingCode = null;
let baselinePreviousFocus = null;
let baselineSubmitting = false;

function closeBaselineConfirm() {{
    if (!baselineConfirmModal || baselineSubmitting) return;
    baselineConfirmModal.classList.remove('open');
    baselineConfirmModal.setAttribute('aria-hidden', 'true');
    baselinePendingCode = null;
    if (baselinePreviousFocus && baselinePreviousFocus.isConnected) baselinePreviousFocus.focus();
}}
function openBaselineConfirm(code, label) {{
    if (!baselineConfirmModal || baselineSubmitting) return;
    baselinePendingCode = code;
    baselinePreviousFocus = document.activeElement;
    baselineConfirmCountry.textContent = label;
    baselineConfirmModal.setAttribute('aria-hidden', 'false');
    baselineConfirmModal.classList.add('open');
    baselineConfirmCancel.focus();
}}
// Synchroniser les compteurs et les événements sans interrompre la vue courante.
async function refreshAfterBaselineReset() {{
    const url = new URL(location.href);
    url.searchParams.set('days', String(activePeriod));
    const response = await fetch(url.pathname + url.search, {{
        cache: 'no-store', headers: {{'Accept': 'text/html'}}
    }});
    if (!response.ok) throw new Error('HTTP ' + response.status);
    const remote = new DOMParser().parseFromString(await response.text(), 'text/html');
    const localStats = [...document.querySelectorAll('.xwn-interactive-stats .xwn-stat-button strong')];
    const remoteStats = [...remote.querySelectorAll('.xwn-interactive-stats .xwn-stat-button strong')];
    const remoteEvents = remote.getElementById('events');
    const remoteSummary = remote.querySelector('.hero-sub');
    if (!remoteEvents || !remoteSummary || localStats.length !== 6 || remoteStats.length !== 6)
        throw new Error('Données du tableau de bord indisponibles');
    localStats.forEach((element, index) => {{ element.textContent = remoteStats[index].textContent; }});
    if (periodSummary) periodSummary.textContent = remoteSummary.textContent;
    const scrollBefore = window.scrollY;
    const eventScrollBefore = document.getElementById('xwnFullEvents')?.scrollTop || 0;
    if (eventsContainer && eventsContainer.innerHTML !== remoteEvents.innerHTML)
        eventsContainer.innerHTML = remoteEvents.innerHTML;
    periodCache.clear();
    periodCache.set(activePeriod, {{markup: remoteEvents.innerHTML, summary: remoteSummary.textContent}});
    ++periodRequest;
    refreshPeriodContent();
    const eventPanel = document.getElementById('xwnFullEvents');
    if (eventPanel) eventPanel.scrollTop = eventScrollBefore;
    requestAnimationFrame(() => {{
        if (document.body.dataset.xwnView !== 'dashboard') window.scrollTo(0, scrollBefore);
    }});
}}

async function submitBaselineReset() {{
    if (!baselinePendingCode || baselineSubmitting) return;
    baselineSubmitting = true;
    baselineConfirmSubmit.disabled = true;
    const selectedCountry = baselinePendingCode;
    const selectedLabel = baselineConfirmCountry.textContent.trim();
    // Fermer la confirmation avant d'ouvrir la fenetre de suivi.
    baselineSubmitting = false;
    closeBaselineConfirm();
    baselineSubmitting = true;
    showOperation((UI_LANG === 'fr' ? 'Recréation de la référence — ' : 'Rebuilding baseline — ') + selectedLabel,
        UI_LANG === 'fr' ? 'Protection et nettoyage de l’ancienne référence…' : 'Protecting and clearing previous baseline…', 'baseline');
    xwnOperationCountry = selectedCountry;
    xwnOperationToken = '';
    xwnOperationFinishing = false;
    const form = document.createElement('form');
    form.method = 'post';
    form.action = '/baseline/reset';
    const country = document.createElement('input');
    country.type = 'hidden';
    country.name = 'country';
    country.value = selectedCountry;
    form.appendChild(country);
    const daysInput = document.createElement('input');
    daysInput.type = 'hidden';
    daysInput.name = 'return_days';
    daysInput.value = {days};
    form.appendChild(daysInput);
    const returnView = document.createElement('input');
    returnView.type = 'hidden';
    returnView.name = 'return_view';
    returnView.value = 'settings';
    form.appendChild(returnView);
    try {{
        const response = await fetch('/baseline/reset?ajax=1', {{
            method: 'POST',
            body: new URLSearchParams(new FormData(form)),
            headers: {{'Accept': 'application/json'}}
        }});
        const result = await response.json();
        if (!response.ok || !result.ok) throw new Error(result.error || ('HTTP ' + response.status));

        xwnOperationToken = result.token || '';
        if (!xwnOperationToken) throw new Error('Identifiant de reconstruction absent');
        setOperationMessage(result.scan_started
            ? (UI_LANG === 'fr'
                ? 'Ancienne référence nettoyée. Scan de reconstruction lancé automatiquement…'
                : 'Previous baseline cleared. Rebuild scan started automatically…')
            : (UI_LANG === 'fr'
                ? 'Ancienne référence nettoyée. Scan de reconstruction en attente de disponibilité…'
                : 'Previous baseline cleared. Rebuild scan waiting for availability…'));
        // Le suivi continu est assure par /api/scan/status (toutes les 5 s).
    }} catch (error) {{
        console.error('Baseline reset failed:', error);
        finishOperation(error.message && !error.message.startsWith('HTTP ')
                ? error.message
                : (UI_LANG === 'fr'
                    ? 'La demande de reconstruction a échoué ou sa confirmation est indisponible.'
                    : 'Baseline rebuild request failed or confirmation unavailable.'), true);
    }} finally {{
        baselineSubmitting = false;
        baselineConfirmSubmit.disabled = false;
    }}
}}

document.querySelectorAll('.baseline-reset-btn').forEach(btn => {{
    btn.addEventListener('click', () => {{
        const code = btn.dataset.baselineCountry || '';
        const label = btn.dataset.baselineLabel || code;
        if (code) openBaselineConfirm(code, label);
    }});
}});
if (baselineConfirmCancel) baselineConfirmCancel.addEventListener('click', closeBaselineConfirm);
if (baselineConfirmClose) baselineConfirmClose.addEventListener('click', closeBaselineConfirm);
if (baselineConfirmSubmit) baselineConfirmSubmit.addEventListener('click', submitBaselineReset);
if (baselineConfirmModal) {{
    baselineConfirmModal.addEventListener('click', event => {{
        if (event.target === baselineConfirmModal) closeBaselineConfirm();
    }});
    document.addEventListener('keydown', event => {{
        if (!baselineConfirmModal.classList.contains('open')) return;
        if (event.key === 'Escape') {{
            event.preventDefault();
            event.stopImmediatePropagation();
            closeBaselineConfirm();
        }} else if (event.key === 'Tab') {{
            const elements = [...baselineConfirmModal.querySelectorAll('button:not(:disabled)')];
            if (!elements.length) return;
            const first = elements[0];
            const last = elements[elements.length - 1];
            if (event.shiftKey && document.activeElement === first) {{
                event.preventDefault(); last.focus();
            }} else if (!event.shiftKey && document.activeElement === last) {{
                event.preventDefault(); first.focus();
            }}
        }}
    }}, true);
}}

document.querySelectorAll('.mini-select').forEach(btn => {{
    btn.addEventListener('click', () => {{
        const panel = btn.closest('.country-panel');
        if (!panel) return;
        const column = panel.querySelector(`.category-column[data-kind="${{btn.dataset.kind}}"]`);
        if (!column) return;
        const checked = btn.dataset.action === 'all';
        column.querySelectorAll('.category-option').forEach(row => {{
            if (row.style.display !== 'none') {{
                const box = row.querySelector('input[type="checkbox"]');
                if (box) box.checked = checked;
            }}
        }});
    }});
}});

/* Survol de l'affiche seulement, cache SQLite côté serveur. */
(() => {{
    const popup = document.getElementById('xwnSynopsisPopup');
    if (!popup) return;
    const memo = new Map();
    let timer = null;
    let chosen = null;
    let touchPinned = false;

    function closePopup() {{
        if (timer !== null) clearTimeout(timer);
        timer = null;
        chosen = null;
        touchPinned = false;
        popup.hidden = true;
    }}
    function positionPopup(poster) {{
        if (!poster || !poster.isConnected) return;
        const box = poster.getBoundingClientRect();
        const width = Math.min(390, window.innerWidth - 24);
        const popupHeight = popup.getBoundingClientRect().height;
        const rightSide = box.right + 12;
        const leftSide = box.left - width - 12;
        const left = rightSide + width <= window.innerWidth - 12
            ? rightSide : (leftSide >= 12 ? leftSide : 12);
        const top = Math.max(12, Math.min(box.top, window.innerHeight - popupHeight - 12));
        popup.style.left = `${{left}}px`;
        popup.style.top = `${{top}}px`;
    }}
    function display(poster, text, source) {{
        if (chosen !== poster) return;
        popup.replaceChildren();
        const title = document.createElement('strong');
        title.textContent =
            poster.closest('.xwn-media-card')?.querySelector('.event-title')?.textContent
            || poster.closest('.xwn-recent-row')?.querySelector('.xwn-recent-name')?.textContent
            || '';
        const message = document.createElement('p');
        message.textContent = text;
        popup.append(title, message);
        if (source) {{
            const foot = document.createElement('div');
            foot.className = 'xwn-synopsis-source';
            foot.textContent = source;
            popup.append(foot);
        }}
        popup.hidden = false;
        positionPopup(poster);
    }}
    async function showPoster(poster) {{
        if (chosen !== poster || !poster.isConnected) return;
        const kind = poster.dataset.synopsisKind;
        const item = poster.dataset.synopsisId;
        const key = `${{kind}}:${{item}}:${{UI_LANG}}`;
        if (!memo.has(key)) {{
            const url = `/api/tmdb/overview?${{new URLSearchParams({{kind, item_id:item, lang:UI_LANG}})}}`;
            memo.set(key, fetch(url, {{headers:{{Accept:'application/json'}}}})
                .then(r => r.ok ? r.json() : {{ok:false,status:'unavailable'}})
                .catch(() => ({{ok:false,status:'unavailable'}})));
        }}
        display(poster, UI_LANG === 'fr' ? 'Recherche du synopsis…' : 'Loading synopsis…', '');
        const data = await memo.get(key);
        if (chosen !== poster || !poster.isConnected) return;
        let msg = '';
        if (data.status === 'found') msg = data.synopsis;
        else if (data.status === 'unconfigured') msg = UI_LANG === 'fr' ? 'TMDb non configuré : renseignez la variable TMDB_API_READ_ACCESS_TOKEN dans la configuration de votre conteneur Docker, puis recréez le conteneur pour appliquer la modification.' : 'TMDb is not configured: set the TMDB_API_READ_ACCESS_TOKEN environment variable in your Docker container configuration, then recreate the container to apply the change.';
        else if (data.status === 'unavailable') msg = UI_LANG === 'fr' ? 'Service TMDB momentanément indisponible.' : 'TMDB is temporarily unavailable.';
        else msg = UI_LANG === 'fr' ? 'Aucun synopsis fiable disponible pour ce titre.' : 'No reliable synopsis available for this title.';
        display(poster, msg, data.status === 'found' ? `Source : TMDB${{data.synopsis_language === 'en-US' && UI_LANG === 'fr' ? ' (anglais)' : ''}}` : '');
    }}
    function validPoster(element) {{
        const view = document.body.dataset.xwnView;
        if (view === 'news') return element?.closest?.('.xwn-media-poster[data-synopsis-id]') || null;
        if (view === 'dashboard') return element?.closest?.('.xwn-poster-placeholder[data-synopsis-id]') || null;
        return null;
    }}
    document.addEventListener('mouseover', ev => {{
        if (touchPinned) return;
        const poster = validPoster(ev.target);
        if (!poster || poster.contains(ev.relatedTarget)) return;
        closePopup();
        chosen = poster;
        timer = setTimeout(() => showPoster(poster), 420);
    }});
    document.addEventListener('mouseout', ev => {{
        const poster = validPoster(ev.target);
        if (poster && chosen === poster && !poster.contains(ev.relatedTarget) && !touchPinned) closePopup();
    }});
    document.addEventListener('focusin', ev => {{
        const poster = validPoster(ev.target);
        if (!poster) return;
        closePopup(); chosen = poster; timer = setTimeout(() => showPoster(poster), 300);
    }});
    document.addEventListener('focusout', ev => {{
        if (validPoster(ev.target) === chosen) closePopup();
    }});
    document.addEventListener('click', ev => {{
        const poster = validPoster(ev.target);
        if (!poster) {{ if (touchPinned) closePopup(); return; }}
        // Le clic permet une consultation sans survol (écrans tactiles).
        if (touchPinned && chosen === poster) {{ closePopup(); return; }}
        closePopup(); touchPinned = true; chosen = poster; showPoster(poster);
    }});
    document.addEventListener('keydown', ev => {{
        if (ev.key === 'Escape') closePopup();
        if ((ev.key === 'Enter' || ev.key === ' ') && validPoster(ev.target)) {{
            ev.preventDefault();
            validPoster(ev.target).click();
        }}
    }});
    window.addEventListener('scroll', () => {{ if (!touchPinned) closePopup(); }}, true);
}})();

/* secours TMDb seulement pour les affiches Xtream manquantes/illisibles. */
(() => {{
    const selector = '.xwn-media-poster[data-synopsis-id], .xwn-poster-placeholder[data-synopsis-id]';
    const attached = new WeakSet();
    const requests = new Map();
    const observer = 'IntersectionObserver' in window
        ? new IntersectionObserver(entries => {{
            entries.forEach(entry => {{
                if (!entry.isIntersecting) return;
                observer.unobserve(entry.target);
                tryVisiblePoster(entry.target);
            }});
        }}, {{rootMargin:'160px'}}) : null;

    function fallbackPoster(poster) {{
        if (!poster.isConnected || poster.dataset.tmdbPosterTried === '1') return;
        const kind = poster.dataset.synopsisKind;
        const item = poster.dataset.synopsisId;
        if (!kind || !item) return;
        poster.dataset.tmdbPosterTried = '1';
        const key = `${{kind}}:${{item}}:${{UI_LANG}}`;
        if (!requests.has(key)) {{
            const query = new URLSearchParams({{kind,item_id:item,lang:UI_LANG}});
            requests.set(key, fetch(`/api/tmdb/poster?${{query}}`, {{headers:{{Accept:'application/json'}}}})
                .then(r => r.ok ? r.json() : {{status:'unavailable'}})
                .catch(() => ({{status:'unavailable'}})));
        }}
        requests.get(key).then(data => {{
            if (!poster.isConnected || data.status !== 'found' || !data.poster_url) return;
            const replacement = new Image();
            replacement.alt = '';
            replacement.loading = 'eager';
            replacement.decoding = 'async';
            replacement.referrerPolicy = 'no-referrer';
            replacement.addEventListener('load', () => {{
                if (!poster.isConnected) return;
                poster.replaceChildren(replacement);
                poster.dataset.tmdbPosterSource = 'tmdb';
            }}, {{once:true}});
            replacement.src = data.poster_url;
        }});
    }}

    function tryVisiblePoster(poster) {{
        const image = poster.querySelector('img');
        if (!image || (image.complete && !image.naturalWidth)) fallbackPoster(poster);
        // Si l'image du fournisseur est encore en cours de chargement,
        // son écouteur error déclenchera le secours si nécessaire.
    }}

    function scanPosters() {{
        document.querySelectorAll(selector).forEach(poster => {{
            if (attached.has(poster)) return;
            attached.add(poster);
            const image = poster.querySelector('img');
            if (image) image.addEventListener('error', () => fallbackPoster(poster), {{once:true}});
            if (observer) observer.observe(poster);
            else tryVisiblePoster(poster);
        }});
    }}

    scanPosters();
    const content = document.querySelector('.xwn-layout');
    if (content) {{
        const changes = new MutationObserver(scanPosters);
        changes.observe(content, {{childList:true,subtree:true}});
    }}
}})();
</script>
</body>
</html>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)

        if parsed.path in ("/favicon.png", "/app-logo.png"):
            asset_name = {
                "/favicon.png": "favicon.png",
                "/app-logo.png": "app-logo.png",
            }[parsed.path]
            asset_path = ASSET_DIR / asset_name
            try:
                body = asset_path.read_bytes()
            except OSError:
                self.send_error(404)
                return

            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/api/tmdb/poster":
            query = parse_qs(parsed.query)
            kind = safe_text(query.get("kind", [""])[0])
            item_id = safe_text(query.get("item_id", [""])[0])
            lang = safe_text(query.get("lang", ["fr"])[0])
            result = tmdb_poster_for_item(kind,item_id,lang)
            payload = json.dumps(result,ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        if parsed.path == "/api/tmdb/overview":
            query = parse_qs(parsed.query)
            kind = safe_text(query.get("kind", [""])[0])
            item_id = safe_text(query.get("item_id", [""])[0])
            lang = safe_text(query.get("lang", ["fr"])[0])
            result = tmdb_synopsis_for_item(kind, item_id, lang)
            payload = json.dumps(result, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        if parsed.path == "/api/scan/status":
            payload = json.dumps(get_scan_status(), ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        if parsed.path == "/api/backup/download":
            try:
                filename = parse_qs(parsed.query).get("name", [""])[0]
                path = resolve_restore_candidate(filename)
                # O_NOFOLLOW prevents a symlink substitution between validation/open.
                flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                with os.fdopen(os.open(path, flags), "rb") as source:
                    import stat
                    info = os.fstat(source.fileno())
                    if not stat.S_ISREG(info.st_mode):
                        raise ValueError("Fichier de sauvegarde non valide")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
                    self.send_header("Content-Length", str(info.st_size))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except (OSError, ValueError):
                self.send_error(404, "Sauvegarde introuvable ou non autorisée")
            return

        if parsed.path in ("/api/backup/list", "/api/backup/check"):
            try:
                if parsed.path == "/api/backup/list":
                    result = {"ok": True, "files": list_restore_candidates()}
                else:
                    name = parse_qs(parsed.query).get("name", [""])[0]
                    result = inspect_restore_candidate(name)
                status = 200 if result.get("ok") else 422
            except (OSError, ValueError, sqlite3.Error) as exc:
                status = 400
                result = {"ok": False, "error": safe_text(exc)[:180]}
            payload = json.dumps(result, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        if parsed.path == "/api/backup/status":
            payload = json.dumps(get_backup_status(), ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        if parsed.path == "/health":
            if RESTORE_PENDING.is_set() or RESTORE_PENDING_PATH.exists():
                self.send_error(503, "Restauration en cours")
                return
            body = b"ok\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path != "/":
            self.send_error(404)
            return

        q = parse_qs(parsed.query)
        try:
            days = int(q.get("days", ["1"])[0])
        except Exception:
            days = 1

        requested_view = safe_text(q.get("view", ["dashboard"])[0]).strip()
        if requested_view not in ("dashboard", "news", "settings", "backups"):
            requested_view = "dashboard"
        body = render_page(days, requested_view).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path not in ("/backup/settings", "/settings", "/baseline/reset", "/backup/run", "/scan/run", "/notifications/test", "/language", "/backup/restore/prepare", "/backup/restore/upload", "/backup/restore/check-upload"):
            self.send_error(404)
            return
        if parsed.path in ("/backup/restore/prepare", "/backup/restore/upload", "/backup/restore/check-upload"):
            try:
                if self.headers.get("X-Restore-Request") != "1":
                    raise ValueError("Requete de restauration non autorisee")
                origin = self.headers.get("Origin", "")
                if origin and urlparse(origin).netloc != self.headers.get("Host"):
                    raise ValueError("Origine de restauration incorrecte")
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= RESTORE_MAX_UPLOAD + (1024 * 1024):
                    raise ValueError("Taille du fichier ou de la requete incorrecte")
                raw_bytes = self.rfile.read(length)
                if parsed.path == "/backup/restore/prepare":
                    form_restore = parse_qs(raw_bytes.decode("utf-8"))
                    source_path = resolve_restore_candidate(form_restore.get("name", [""])[0])
                    result = prepare_restore(source_path)
                else:
                    uploaded_path = read_restore_upload(self.headers.get("Content-Type", ""), raw_bytes)
                    try:
                        if parsed.path == "/backup/restore/check-upload":
                            verify_sqlite_restore_file(uploaded_path)
                            result = {"ok": True, "message": "Intégrité SQLite et schéma valides."}
                        else:
                            result = prepare_restore(uploaded_path)
                    finally:
                        uploaded_path.unlink(missing_ok=True)
                code = 200
            except (ValueError, sqlite3.Error, OSError) as exc:
                code = 400
                result = {"ok": False, "error": safe_text(exc)[:240]}
            payload = json.dumps(result, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            self.wfile.flush()
            if code == 200 and result.get("restarting"):
                # Répondre complètement avant de fermer le serveur HTTP.
                # shutdown() doit être appelé depuis un autre thread que serve_forever().
                restart_timer = threading.Timer(0.5, self.server.shutdown)
                restart_timer.daemon = True
                restart_timer.start()
            return
        if RESTORE_PENDING.is_set() or RESTORE_PENDING_PATH.exists():
            self.send_error(409, "Restauration en attente du redemarrage : modifications suspendues")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except Exception:
            length = 0
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        form = parse_qs(raw, keep_blank_values=True)

        if parsed.path == "/language":
            with db() as conn:
                save_ui_language(conn, form)
                conn.commit()
            try:
                days = int(form.get("return_days", ["1"])[0])
            except Exception:
                days = 1
            if days not in (1, 7, 30):
                days = 1
            self.send_response(303)
            view = safe_text(form.get("return_view", ["dashboard"])[0]).strip()
            if view not in ("dashboard", "news", "settings", "backups"):
                view = "dashboard"
            self.send_header("Location", f"/?days={days}&view={view}")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return

        if parsed.path == "/notifications/test":
            try:
                with db() as conn:
                    settings = email_settings_from_form(conn, form)
                send_email_test(settings)
                lang = normalize_ui_language(settings.get("language", "fr"))
                payload = json.dumps({"ok": True, "message": ui_text(lang, "Email de test envoyé", "Test email sent")}, ensure_ascii=False).encode("utf-8")
                status = 200
            except Exception as exc:
                message = sanitize_watcher_error(f"{type(exc).__name__}: {exc}")
                record_email_result(False, message)
                payload = json.dumps({"ok": False, "error": message}, ensure_ascii=False).encode("utf-8")
                status = 400
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        if parsed.path == "/scan/run":
            lang = get_ui_language()
            started = start_scan("manual")
            payload = json.dumps({
                "ok": True,
                "started": started,
                "message": ui_text(lang, "Scan lancé", "Scan started") if started else ui_text(lang, "Un scan est déjà en cours", "A scan is already running"),
                "status": get_scan_status(lang),
            }, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        if parsed.path == "/backup/settings":
            with LOCK:
                with db() as conn:
                    save_backup_settings(conn, form)
                    conn.commit()
            payload = json.dumps({"ok": True, "status": get_backup_status()}, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        if parsed.path == "/backup/run":
            with LOCK:
                backup_result = create_db_backup("manual")

            ajax = parse_qs(parsed.query).get("ajax", ["0"])[0] == "1"
            if ajax:
                payload_obj = dict(backup_result)
                payload_obj["status"] = get_backup_status()
                payload = json.dumps(payload_obj, ensure_ascii=False).encode("utf-8")
                self.send_response(200 if backup_result.get("ok") else 500)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
        else:
            settings_summary = None
            with LOCK:
                with db() as conn:
                    if parsed.path == "/settings":
                        save_category_settings(conn, form)
                        settings_summary = settings_ui_summary(conn)
                    else:
                        country = safe_text(form.get("country", [""])[0]).strip().upper()
                        try:
                            result = reset_country_baseline(conn, country)
                        except (ValueError, RuntimeError, sqlite3.Error, OSError) as exc:
                            message = safe_text(exc)[:300]
                            print(f"[ERREUR] Recreation reference refusee : {message}", flush=True)
                            payload = json.dumps({"ok": False, "error": message}, ensure_ascii=False).encode("utf-8")
                            self.send_response(409)
                            self.send_header("Content-Type", "application/json; charset=utf-8")
                            self.send_header("Cache-Control", "no-store")
                            self.send_header("Content-Length", str(len(payload)))
                            self.end_headers()
                            self.wfile.write(payload)
                            return
                        print(
                            f"[OK] Référence demandée pour {country_label(country)}: "
                            f"{result['categories']} catégorie(s), "
                            f"{result['events_deleted']} événement(s) nettoyé(s).",
                            flush=True
                        )

            if parsed.path == "/baseline/reset":
                # La transaction est terminee : lancer le scan sans attendre l'echeance.
                # Si un scan est deja actif, le planificateur reprendra cette demande.
                guard = baseline_guard_state()
                request_token = guard["token"] if guard else ""
                scan_started = start_scan("baseline")
                SCAN_WAKE.set()
                ajax = parse_qs(parsed.query).get("ajax", ["0"])[0] == "1"
                if ajax:
                    payload = json.dumps({
                        "ok": True,
                        "country": country,
                        "categories": result["categories"],
                        "events_deleted": result["events_deleted"],
                        "token": request_token,
                        "scan_started": scan_started,
                    }, ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return

            if parsed.path == "/settings":
                ajax = parse_qs(parsed.query).get("ajax", ["0"])[0] == "1"
                if ajax:
                    response_lang = (settings_summary or {}).get("ui_language", get_ui_language())
                    payload = json.dumps({
                        "ok": True,
                        "summary": settings_summary or {},
                        "status": get_backup_status(response_lang),
                        "scan_status": get_scan_status(response_lang),
                    }, ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return

        try:
            days = int(form.get("return_days", ["1"])[0])
        except Exception:
            days = 1
        if days not in (1, 7, 30):
            days = 1
        view = safe_text(form.get("return_view", ["dashboard"])[0]).strip()
        if view not in ("dashboard", "news", "settings", "backups"):
            view = "dashboard"
        self.send_response(303)
        self.send_header("Location", f"/?days={days}&view={view}")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def log_message(self, fmt, *args):
        pass

def loop():
    # Comme l'ancienne version, un redémarrage du conteneur lance un scan
    # immédiatement. Ensuite, les échéances sont calculées depuis la base.
    start_scan("startup")
    while True:
        try:
            with db() as conn:
                settings = get_scan_settings(conn)
            state = baseline_guard_state()
            if state is not None:
                with db() as pending_conn:
                    requested = get_meta(pending_conn, "last_manual_baseline_requested_at", "")
                    attempted = get_meta(pending_conn, "scan_last_attempt", "")
                if requested and (not attempted or attempted < requested):
                    start_scan("baseline")
                elif scan_is_due(settings) and not get_scan_status().get("running"):
                    start_scan("auto")
            elif scan_is_due(settings) and not get_scan_status().get("running"):
                start_scan("auto")

            next_due = scan_next_due(settings)
            wait_seconds = max(1.0, min(float(SCAN_CHECK_SECONDS), (next_due - datetime.now(TZ)).total_seconds()))
        except Exception as exc:
            print(f"[ERREUR] Planificateur scan : {safe_text(exc)[:500]}", flush=True)
            wait_seconds = float(SCAN_CHECK_SECONDS)

        SCAN_WAKE.wait(wait_seconds)
        SCAN_WAKE.clear()

def main():
    BASE.mkdir(parents=True, exist_ok=True)
    apply_pending_restore_on_startup()
    # Pre-vol : ne pas ouvrir les traitements sur une base endommagee.
    # En l'absence de corruption prouvee, ne jamais restaurer la copie de reference.
    recover_corrupt_country_baseline()
    try:
        init_db()
        # On ne declenche aucun scan avant d'avoir valide la restauration.
        with closing(db()) as conn:
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("Integrite SQLite incorrecte apres initialisation")
    except Exception:
        if read_restore_journal() == "protected":
            print("[ALERTE] Echec initialisation restauree ; retour a l'ancienne base.", flush=True)
            rollback_interrupted_restore()
            init_db()
        elif recover_corrupt_country_baseline():
            init_db()
        else:
            raise

    class AppHTTPServer(ThreadingHTTPServer):
        def handle_error(self, request, client_address):
            import sys
            error = sys.exc_info()[1]
            if isinstance(error, (BrokenPipeError, ConnectionResetError)):
                return
            super().handle_error(request, client_address)

    try:
        server = AppHTTPServer(("0.0.0.0", int(CFG["port"])), Handler)
        finalize_restore_after_boot()
    except Exception:
        if read_restore_journal() == "protected":
            print("[ALERTE] Echec validation restauree ; retour a l'ancienne base.", flush=True)
            rollback_interrupted_restore()
            init_db()
            # Un serveur lie peut rester utilisable apres le retour arriere.
            if "server" not in locals():
                server = AppHTTPServer(("0.0.0.0", int(CFG["port"])), Handler)
        else:
            raise

    # Reprise apres redemarrage : terminer uniquement le nettoyage d'une
    # reconstruction deja commitee. Une reconstruction encore en attente reste
    # protegee jusqu'a un scan valide, meme si le reseau est indisponible.
    try:
        with closing(db()) as conn:
            finish_country_baseline_guard(conn)
    except Exception as guard_error:
        print(f"[ALERTE] Protection reference conservee au demarrage : {guard_error}", flush=True)

    t = threading.Thread(target=loop, daemon=True)
    t.start()
    backup_thread = threading.Thread(target=backup_loop, daemon=True)
    backup_thread.start()
    email_thread = threading.Thread(target=email_digest_loop, daemon=True)
    email_thread.start()

    print(f"[OK] Page web prête sur le port {CFG['port']}", flush=True)
    server.serve_forever()
    server.server_close()
    if RESTORE_PENDING.is_set() and RESTORE_PENDING_PATH.exists():
        # Le processus d'origine est remplacé, sans dépendance au socket Docker
        # ni à la politique restart du conteneur. Aucune connexion/worker Python
        # de l'ancien processus ne survit à execv().
        print("[INFO] Restauration : relance automatique de l'application.", flush=True)
        os.execv(sys.executable, [sys.executable, *sys.argv])

if __name__ == "__main__":
    main()
