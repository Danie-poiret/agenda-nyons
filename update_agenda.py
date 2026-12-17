#!/usr/bin/env python3
"""Agenda automatique de Nyons + pages SEO hebdomadaires.

- Récupère l'agenda public de la Ville de Nyons.
- Met à jour agenda.json.
- Génère des pages HTML semaine par semaine dans /semaines/.
- Génère tous les événements en cours ou à venir dans /evenements/ avec une fiche éditoriale par événement.
- Utilise OpenAI uniquement si OPENAI_API_KEY est disponible.
- Ne rappelle l'API que lorsqu'une semaine change.
- En cas d'échec de l'API, la publication continue avec un texte de secours.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import sys
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote_plus, urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from cinema_agenda import merge_cinema_events, generate_cinema_pages, paris_today
from rollover_pages import install_live_agenda
from event_editorial import clean_source_text, local_editorial, render_event_story, event_copy_issues
from event_cache import preferred_event_entries
from event_review import reviewed_editorial, reviewed_practical, reviewed_calendar, reviewed_sessions, reviewed_sources

try:
    from openai import OpenAI
except Exception:
    OpenAI = None

BASE = "https://www.nyons.com/sorties-actus/agenda/"
SITE = "https://agenda.vivreanyons.fr/"
BANNER_URL = "https://agenda.vivreanyons.fr/banniere-livres/"
ROOT = Path(__file__).resolve().parent
OUT = ROOT / "agenda.json"
WEEKS_DIR = ROOT / "semaines"
EVENTS_DIR = ROOT / "evenements"
CACHE_FILE = ROOT / "_seo_cache.json"
EVENT_CACHE_FILE = ROOT / "_event_seo_cache.json"
EVENT_DETAIL_CACHE_FILE = ROOT / "_event_detail_cache.json"
ANECDOTES_FILE = ROOT / "nyons_anecdotes.json"
SITEMAP = ROOT / "sitemap.xml"
ROBOTS = ROOT / "robots.txt"

MAX_PAGES = 15
TIMEOUT = 25
EVENT_DETAIL_TTL_HOURS = 48
EVENT_DETAIL_PARSER_VERSION = 9
PRACTICAL_ONLY_REFRESH_VERSION = 1
MAX_EVENT_AI_CALLS = int(os.getenv("MAX_EVENT_AI_CALLS", "100"))
EVENT_PROMPT_VERSION = 10
WEEK_PROMPT_VERSION = 3
ANECDOTE_ASSIGNMENT_VERSION = 2
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-5.6-terra")

MONTHS = {
    "janvier": 1, "février": 2, "fevrier": 2, "mars": 3, "avril": 4,
    "mai": 5, "juin": 6, "juillet": 7, "août": 8, "aout": 8,
    "septembre": 9, "octobre": 10, "novembre": 11,
    "décembre": 12, "decembre": 12,
}
MONTH_NAMES = {
    1: "janvier", 2: "février", 3: "mars", 4: "avril", 5: "mai",
    6: "juin", 7: "juillet", 8: "août", 9: "septembre",
    10: "octobre", 11: "novembre", 12: "décembre",
}
WEEKDAYS = r"(?:lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche)"
MONTH_RE = r"(?:janvier|février|fevrier|mars|avril|mai|juin|juillet|août|aout|septembre|octobre|novembre|décembre|decembre)"
DATE_RE = re.compile(rf"(?:{WEEKDAYS}\s+)?(\d{{1,2}})\s+({MONTH_RE})\s+(20\d{{2}})", re.I)
UNTIL_RE = re.compile(rf"Jusqu['’]au\s+(?:{WEEKDAYS}\s+)?(\d{{1,2}})\s+({MONTH_RE})\s+(20\d{{2}})", re.I)

CATEGORIES = [
    "Administratif", "Cadre de vie", "Enfance / Jeunesse",
    "Patrimoine / Culture vivante", "Solidarité / Santé",
    "Sport / Loisirs", "Vie associative", "Citoyenneté", "Culture", "Loisirs",
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/140.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.5",
}


def clean(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def parse_match(m: re.Match) -> str:
    d = int(m.group(1))
    month = MONTHS[m.group(2).lower()]
    y = int(m.group(3))
    return f"{y:04d}-{month:02d}-{d:02d}"


def parse_iso(s: str) -> date:
    return date.fromisoformat(s)


def is_event_url(href: str) -> bool:
    p = urlparse(href).path.rstrip("/")
    if p in ("/agenda", "/sorties-actus/agenda"):
        return False
    return p.startswith("/agenda/") or p.startswith("/sorties-actus/agenda/")


def date_from_match(m: re.Match) -> str:
    """Convertit un match DATE_RE / UNTIL_RE en date ISO."""
    return parse_match(m)


def page_event_headings(soup):
    """Retourne uniquement les vrais titres d'événements de la liste."""
    items = []
    seen = set()

    for h2 in soup.find_all("h2"):
        a = h2.find("a", href=True)
        if not a:
            continue

        href = urljoin(BASE, a["href"])
        if not is_event_url(href):
            continue

        href = href.split("#", 1)[0].split("?", 1)[0]
        title = clean(a.get_text(" ", strip=True))

        if len(title) < 4 or href in seen:
            continue

        items.append((title, href))
        seen.add(href)

    return items


def page_event_categories(soup):
    """Read each card's own labels, never the page-wide category filters."""
    result = {}
    for card in soup.select('.wpgb-card'):
        heading = card.find('h2')
        link = heading.find('a', href=True) if heading else None
        if not link:
            continue
        href = urljoin(BASE, link['href']).split('#', 1)[0].split('?', 1)[0]
        labels = [clean(tag.get_text(' ', strip=True)) for tag in card.select('.wpgb-term-label')]
        result[href] = list(dict.fromkeys(label for label in labels if label in CATEGORIES))
    return result


def find_title_positions(page_text: str, items):
    """Repère les titres dans le texte complet en conservant l'ordre de la page."""
    located = []
    cursor = 0

    for title, href in items:
        pos = page_text.find(title, cursor)
        if pos < 0:
            pos = page_text.find(title)
        if pos < 0:
            print(f"Titre introuvable dans le texte: {title}", file=sys.stderr)
            continue

        located.append((title, href, pos))
        cursor = pos + len(title)

    return located


def is_until_match(text: str, match: re.Match) -> bool:
    """Vrai si la date trouvée appartient à une mention Jusqu'au."""
    left = text[max(0, match.start() - 35):match.start()].lower()
    return bool(re.search(r"jusqu['’]au\s*$", left))


def extract_start_from_before(segment: str):
    """Prend la dernière vraie date située juste avant le titre."""
    matches = [
        m for m in DATE_RE.finditer(segment)
        if not is_until_match(segment, m)
    ]
    if not matches:
        return None
    return date_from_match(matches[-1])


def extract_end_and_summary(segment: str, start_iso: str):
    """Extrait le résumé et une éventuelle date de fin après le titre."""
    end = start_iso

    em = UNTIL_RE.search(segment)
    if em:
        end = date_from_match(em)

    cut_positions = []

    if em:
        cut_positions.append(em.start())

    next_date = DATE_RE.search(segment)
    if next_date:
        cut_positions.append(next_date.start())

    summary_part = segment[:min(cut_positions)] if cut_positions else segment
    summary_part = clean_source_text(summary_part)

    for c in CATEGORIES:
        if summary_part.lower().startswith(c.lower()):
            summary_part = clean(summary_part[len(c):].lstrip(" ,·-"))

    return end, summary_part[:420]


def scrape_page(session, page: int):
    url = BASE if page == 1 else f"{BASE}?_pagination={page}"
    r = session.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()

    soup = BeautifulSoup(r.text, "html.parser")
    items = page_event_headings(soup)
    card_categories = page_event_categories(soup)

    page_text = clean(soup.get_text(" ", strip=True))
    located = find_title_positions(page_text, items)

    print(
        f"Page {page}: HTTP {r.status_code}, {len(r.text)} octets, "
        f"{len(items)} titre(s) H2 événement(s)"
    )

    found = []

    for i, (title, href, pos) in enumerate(located):
        prev_boundary = 0 if i == 0 else located[i - 1][2] + len(located[i - 1][0])
        next_boundary = len(page_text) if i + 1 == len(located) else located[i + 1][2]

        before = page_text[prev_boundary:pos]
        start = extract_start_from_before(before)

        if not start:
            print(f"Page {page}: date de début introuvable pour {title}", file=sys.stderr)
            continue

        after = page_text[pos + len(title):next_boundary]
        end, summary = extract_end_and_summary(after, start)

        cats = card_categories.get(href, [])

        found.append({
            "title": title,
            "start_date": start,
            "end_date": end,
            "summary": summary,
            "categories": cats,
            "url": href,
        })

    return found


def scrape_all():
    session = requests.Session()
    all_events = {}
    stagnant = 0

    for page in range(1, MAX_PAGES + 1):
        try:
            events = scrape_page(session, page)
        except Exception as exc:
            print(f"Page {page}: erreur: {exc}", file=sys.stderr)
            if page == 1:
                raise
            break

        before_count = len(all_events)
        for e in events:
            all_events[e["url"]] = e

        added = len(all_events) - before_count
        print(f"Page {page}: {len(events)} événements extraits, {added} nouveaux")

        stagnant = stagnant + 1 if added == 0 else 0
        if stagnant >= 2:
            break

        time.sleep(0.6)

    events = sorted(
        all_events.values(),
        key=lambda e: (e["start_date"], e["title"].lower())
    )

    if len(events) < 3:
        raise RuntimeError(
            f"Extraction suspecte: seulement {len(events)} événements. "
            "agenda.json n'est pas remplacé."
        )

    print(f"TOTAL: {len(events)} événements uniques extraits.")
    print("Premiers événements extraits:")
    for e in events[:15]:
        print(f" - {e['start_date']} -> {e['end_date']} | {e['title']}")

    return events

def retain_ongoing_events(events):
    """Keep an ongoing announcement when its dated source still confirms it.

    Municipal listing pages can omit an event before its last day. A missing
    card alone must not remove a still-confirmed weekend event from today.
    """
    previous = load_json_file(OUT).get('events', [])
    known = {event['url'] for event in events}
    today = paris_today().isoformat()
    result = list(events)
    session = requests.Session()
    for event in previous:
        if (event.get('kind') == 'cinema' or event.get('url') in known
                or not event.get('start_date', '9999') <= today <= event.get('end_date', '')):
            continue
        try:
            response = session.get(event['url'], headers=HEADERS, timeout=TIMEOUT)
            if response.status_code != 200:
                continue
            data = extract_event_detail_data(response.text, event['url'])
            dates = [parse_match(match) for match in DATE_RE.finditer(
                (data.get('practical') or {}).get('date_time', ''))]
            if not dates or dates[0] != event['start_date'] or dates[-1] != event['end_date']:
                continue
        except requests.RequestException:
            continue
        result.append(event)
        known.add(event['url'])
        print('ANNONCE EN COURS CONFIRMÉE — ' + event['title'])
    return sorted(result, key=lambda event: (event['start_date'], event['title'].lower()))


def write_agenda(events):
    payload = {
        "source": BASE,
        "cinema_source": "https://www.cinema-arlequin.fr/",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "count": len(events),
        "events": events,
    }
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8"
    )
    tmp.replace(OUT)
    print(f"OK: {len(events)} événements écrits dans {OUT.name}")


def monday_of(d: date) -> date:
    return d - timedelta(days=d.weekday())


def french_date(d: date) -> str:
    return f"{d.day} {MONTH_NAMES[d.month]} {d.year}"


def week_label(start: date) -> str:
    end = start + timedelta(days=6)
    if start.year == end.year:
        if start.month == end.month:
            return f"du {start.day} au {end.day} {MONTH_NAMES[end.month]} {end.year}"
        return (
            f"du {start.day} {MONTH_NAMES[start.month]} "
            f"au {end.day} {MONTH_NAMES[end.month]} {end.year}"
        )
    return (
        f"du {french_date(start)} au {french_date(end)}"
    )


def slug_week(start: date) -> str:
    month = MONTH_NAMES[start.month]
    month = (
        month.replace("é", "e")
        .replace("û", "u")
        .replace("ô", "o")
        .replace("à", "a")
    )
    return f"semaine-{start.day}-{month}-{start.year}"


def event_weeks(event):
    if event.get('kind') == 'cinema':
        for week in sorted({monday_of(parse_iso(s['date'])) for s in event['sessions']}):
            yield week
        return
    start = parse_iso(event["start_date"])
    end = parse_iso(event["end_date"])
    w = monday_of(start)
    last = monday_of(end)
    while w <= last:
        yield w
        w += timedelta(days=7)


def group_weeks(events):
    today = paris_today()
    first = monday_of(today)
    weeks = {}

    for event in events:
        for w in event_weeks(event):
            if w >= first:
                weeks.setdefault(w, []).append(event)

    for w in weeks:
        weeks[w] = sorted(
            weeks[w],
            key=lambda e: (e["start_date"], e["title"].lower())
        )
    return dict(sorted(weeks.items()))


def safe_summary_for_ai(text: str) -> str:
    text = clean(text)
    return text[:260]


def event_facts_for_ai(events):
    facts = []
    for e in events:
        facts.append({
            "title": e["title"],
            "start_date": e["start_date"],
            "end_date": e["end_date"],
            "categories": e["categories"],
            "summary_source": safe_summary_for_ai(e.get("summary", "")),
            "official_url": e["url"],
        })
    return facts


def week_hash(start: date, events):
    # Le texte editorial d'une semaine est genere une seule fois. Les donnees
    # factuelles (evenements, dates, categories, lieux...) sont affichees
    # directement dans le HTML et ne doivent pas provoquer de nouvel appel
    # OpenAI lorsqu'elles evoluent. Pour forcer volontairement une nouvelle
    # redaction, il suffit d'augmenter la version du prompt.
    payload = {
        "week": start.isoformat(),
        "prompt_version": WEEK_PROMPT_VERSION,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_cache():
    if not CACHE_FILE.exists():
        return {}
    try:
        return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_cache(cache):
    CACHE_FILE.write_text(
        json.dumps(cache, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8"
    )


def load_json_file(path: Path):
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_json_file(path: Path, data):
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def slugify(text: str, max_len=82) -> str:
    raw = unicodedata.normalize("NFKD", str(text or ""))
    raw = "".join(ch for ch in raw if not unicodedata.combining(ch))
    raw = raw.encode("ascii", "ignore").decode("ascii").lower()
    raw = re.sub(r"[^a-z0-9]+", "-", raw).strip("-")
    return (raw[:max_len].rstrip("-") or "evenement")


def event_slug(event) -> str:
    from event_review import reviewed_record
    reviewed = reviewed_record(event)
    if reviewed and reviewed.get("slug"):
        return reviewed["slug"]
    return f"{slugify(event['title'])}-{event['start_date']}"


def event_local_url(event) -> str:
    return f"{SITE}evenements/{event_slug(event)}/"


def event_page_path(event) -> Path:
    return EVENTS_DIR / event_slug(event) / "index.html"


def ics_escape(value: str) -> str:
    return (
        clean(value)
        .replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\n", "\\n")
    )


def event_calendar_ics(event, practical) -> str:
    reviewed = reviewed_calendar(event)
    if reviewed is not None:
        return reviewed
    """Construit un fichier calendrier universel (Apple, Google, Outlook)."""
    start_day = parse_iso(event["start_date"])
    end_day = parse_iso(event["end_date"])
    times = re.findall(r"\b([01]?\d|2[0-3])h([0-5]\d)\b", practical.get("date_time", ""))

    if times:
        start_hour, start_minute = map(int, times[0])
        start_dt = datetime.combine(start_day, datetime.min.time()).replace(
            hour=start_hour, minute=start_minute
        )
        if len(times) >= 2:
            end_hour, end_minute = map(int, times[-1])
            end_dt = datetime.combine(end_day, datetime.min.time()).replace(
                hour=end_hour, minute=end_minute
            )
        else:
            end_dt = start_dt + timedelta(hours=1)
        if end_dt <= start_dt:
            end_dt = start_dt + timedelta(hours=1)
        date_lines = (
            f"DTSTART;TZID=Europe/Paris:{start_dt:%Y%m%dT%H%M%S}\r\n"
            f"DTEND;TZID=Europe/Paris:{end_dt:%Y%m%dT%H%M%S}"
        )
    else:
        date_lines = (
            f"DTSTART;VALUE=DATE:{start_day:%Y%m%d}\r\n"
            f"DTEND;VALUE=DATE:{(end_day + timedelta(days=1)):%Y%m%d}"
        )

    location = " — ".join(filter(None, [
        clean(practical.get("location_name", "")),
        clean(practical.get("address", "")),
    ]))
    description = clean(event.get("summary", ""))
    local_url = event_local_url(event)
    uid = f"{event_slug(event)}@agenda.vivreanyons.fr"
    return (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Vivre a Nyons//Agenda de Nyons//FR\r\n"
        "CALSCALE:GREGORIAN\r\n"
        "METHOD:PUBLISH\r\n"
        "BEGIN:VEVENT\r\n"
        f"UID:{uid}\r\n"
        f"DTSTAMP:{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}\r\n"
        f"{date_lines}\r\n"
        f"SUMMARY:{ics_escape(event['title'])}\r\n"
        f"DESCRIPTION:{ics_escape(description)}\\n{ics_escape(local_url)}\r\n"
        f"LOCATION:{ics_escape(location)}\r\n"
        f"URL:{local_url}\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )


def event_status(event) -> str:
    today = paris_today()
    start = parse_iso(event["start_date"])
    end = parse_iso(event["end_date"])
    if today < start:
        return "À venir"
    if start <= today <= end:
        return "En cours"
    return "Événement terminé"


def rolling_events(events):
    """Tous les événements en cours ou à venir, sans limite à 50."""
    today = paris_today()
    future = [e for e in events if parse_iso(e["end_date"]) >= today]
    return sorted(
        future,
        key=lambda e: (e["start_date"], e["title"].lower()),
    )


ANECDOTE_STOPWORDS = {
    "administratif", "ancien", "ancienne", "antoine", "apres", "atelier", "aussi", "avec",
    "cadre", "carte", "cartes", "cette", "concert",
    "culture", "dans", "depuis", "des", "drome", "enfance", "entre",
    "evenement", "exposition", "faire", "fete", "histoire", "journee",
    "grand", "grande", "jean", "jours", "leur", "leurs", "loisirs", "maison",
    "nyons", "nyonsais", "passion",
    "marche", "patrimoine", "pendant", "place", "pour", "sante", "selon", "solidarite",
    "spectacle", "sport", "ville", "vivante", "vous", "famille", "familles",
    "familial", "familiale",
}


def semantic_terms(value):
    """Mots utiles pour rapprocher le sujet d'une fiche d'une anecdote."""
    normalized = unicodedata.normalize("NFKD", clean(value).lower())
    normalized = "".join(c for c in normalized if not unicodedata.combining(c))
    words = re.findall(r"[a-z0-9]+", normalized)
    terms = set()
    for word in words:
        if len(word) < 4 or word in ANECDOTE_STOPWORDS:
            continue
        terms.add(word)
        # Rapproche quelques pluriels simples sans transformer le texte affiche.
        if len(word) > 5 and word.endswith("s"):
            terms.add(word[:-1])
    return terms


def normalized_match_text(value):
    """Texte sans accents ni ponctuation pour les sujets explicitement réservés."""
    normalized = unicodedata.normalize("NFKD", clean(value).lower())
    normalized = "".join(c for c in normalized if not unicodedata.combining(c))
    return " ".join(re.findall(r"[a-z0-9]+", normalized))


ANECDOTE_THEME_GROUPS = (
    {"petanque", "boule", "boulodrome"},
    {"musique", "musical", "concert", "chant", "opera", "jazz", "quartet"},
    {"theatre", "scene", "comedie", "impro", "spectacle"},
    {"livre", "lecture", "litterature", "ecrivain", "auteur", "barjavel", "camus"},
    {"peinture", "peintre", "tableau", "artiste", "picasso", "chagall", "bruegel"},
    {"agriculture", "agricole", "paysan", "vendange", "vigne", "vin"},
    {"cuisine", "culinaire", "tapenade", "olive", "olivier", "gnocchi", "risotto"},
    {"science", "scientifique", "geologie", "gres", "glaciation", "fossile"},
)


def anecdote_semantic_score(event, editorial, anecdote):
    event_title_terms = semantic_terms(event.get("title", ""))
    event_theme_terms = event_title_terms | semantic_terms(
        clean(editorial.get("seo_title", ""))
    )
    # Le titre SEO et la meta sont retenus car ils résument le vrai sujet.
    # Les longs paragraphes et les catégories sont volontairement exclus :
    # un nom de rue comme « place de la Libération » ne doit pas envoyer un
    # atelier de cuisine vers une anecdote sur la Seconde Guerre mondiale.
    event_body = " ".join([
        event.get("summary", ""),
        " ".join(clean(editorial.get(key, "")) for key in (
            "seo_title", "meta_description"
        )),
    ])
    event_terms = event_theme_terms | semantic_terms(event_body)
    anecdote_title_terms = semantic_terms(anecdote.get("article_title", ""))
    anecdote_terms = anecdote_title_terms | semantic_terms(anecdote.get("text", ""))

    shared = event_terms & anecdote_terms
    title_shared = event_title_terms & anecdote_title_terms
    score = len(shared) * 2 + len(title_shared) * 5

    # Les familles de mots compensent les formulations différentes
    # (par exemple concert / musicien ou pétanque / boule).
    for group in ANECDOTE_THEME_GROUPS:
        if event_theme_terms & group and anecdote_terms & group:
            score += 7
    return score


def assign_event_anecdotes(events, event_cache):
    """Attribue une anecdote unique, en privilégiant le sujet de chaque fiche."""
    payload = load_json_file(ANECDOTES_FILE)
    entries = payload.get("entries", []) if isinstance(payload, dict) else []
    entries = [entry for entry in entries if isinstance(entry, dict) and entry.get("id")]
    catalog = {entry["id"]: entry for entry in entries}
    if not entries:
        raise RuntimeError("nyons_anecdotes.json ne contient aucune histoire locale")

    assigned = {}
    used = set()

    # Les sujets très explicites disposent d'un fait documentaire réservé.
    # Cette étape passe avant le cache afin de corriger une ancienne anecdote
    # de secours sans bouleverser les autres attributions déjà stables.
    for event in events:
        editorial = (event_cache.get(event["url"], {}) or {}).get("editorial") or {}
        subject = normalized_match_text(" ".join([
            event.get("title", ""),
            event.get("summary", ""),
            clean(editorial.get("seo_title", "")),
            clean(editorial.get("meta_description", "")),
        ]))
        for anecdote in entries:
            phrases = anecdote.get("match_phrases") or []
            if anecdote["id"] in used:
                continue
            if any(normalized_match_text(phrase) in subject for phrase in phrases):
                assigned[event["url"]] = anecdote
                used.add(anecdote["id"])
                break

    for event in events:
        if event["url"] in assigned:
            continue
        entry = event_cache.get(event["url"], {})
        anecdote_id = clean(entry.get("anecdote_id", ""))
        if (
            entry.get("anecdote_assignment_version") == ANECDOTE_ASSIGNMENT_VERSION
            and anecdote_id in catalog
            and anecdote_id not in used
        ):
            assigned[event["url"]] = catalog[anecdote_id]
            used.add(anecdote_id)

    missing = [event for event in events if event["url"] not in assigned]
    available = [entry for entry in entries if entry["id"] not in used]
    if len(available) < len(missing):
        raise RuntimeError(
            f"Pas assez d'histoires Terre d'Eygues uniques : {len(events)} fiches "
            f"pour {len(entries)} histoires"
        )

    # Premier passage : les meilleurs rapprochements sémantiques globaux.
    candidates = []
    for event in missing:
        editorial = (event_cache.get(event["url"], {}) or {}).get("editorial") or {}
        for anecdote in available:
            score = anecdote_semantic_score(event, editorial, anecdote)
            if score >= 9:
                candidates.append((score, event["url"], anecdote["id"]))
    candidates.sort(key=lambda item: (-item[0], item[1], item[2]))

    for score, event_url, anecdote_id in candidates:
        if event_url in assigned or anecdote_id in used:
            continue
        assigned[event_url] = catalog[anecdote_id]
        used.add(anecdote_id)

    # Second passage : si aucun vrai lien de sujet n'existe, une histoire
    # nyonsaise distincte sert de secours. Elle ne sera jamais dupliquée.
    available = [entry for entry in entries if entry["id"] not in used]
    unresolved = [event for event in missing if event["url"] not in assigned]
    for event, anecdote in zip(unresolved, available):
        assigned[event["url"]] = anecdote
        used.add(anecdote["id"])

    for event in events:
        anecdote = assigned[event["url"]]
        event_cache[event["url"]]["anecdote_id"] = anecdote["id"]
        event_cache[event["url"]]["anecdote_assignment_version"] = ANECDOTE_ASSIGNMENT_VERSION

    if len({entry["id"] for entry in assigned.values()}) != len(events):
        raise RuntimeError("Une histoire Terre d'Eygues a été attribuée deux fois")
    return assigned


def event_facts(event, detail_text="", practical=None):
    practical = practical or {}

    # IMPORTANT :
    # GPT ne reçoit plus le gros texte brut de la page.
    # On lui donne uniquement les faits propres et structurés.
    clean_summary = clean(event.get("summary", ""))[:1200]

    return {
        "title": event["title"],
        "start_date": event["start_date"],
        "end_date": event["end_date"],
        "categories": event.get("categories") or [],
        "summary_source": clean_summary,
        "practical": {
            "date_time": clean(practical.get("date_time", "")),
            "location_name": clean(practical.get("location_name", "")),
            "address": clean(practical.get("address", "")),
            "phone": clean(practical.get("phone", "")),
            "email": clean(practical.get("email", "")),
            "website": clean(practical.get("website", "")),
        },
        "official_url": event["url"],
    }



def event_hash(event, detail_text="", practical=None):
    # Une fiche deja redigee reste en cache, meme si Nyons.com modifie le
    # resume, les categories, les dates ou les informations pratiques. Ces
    # donnees factuelles sont affichees directement dans le HTML. Une nouvelle
    # URL officielle cree une nouvelle fiche ; une hausse volontaire de
    # EVENT_PROMPT_VERSION force une nouvelle redaction.
    payload = {
        "official_url": event["url"],
        "prompt_version": EVENT_PROMPT_VERSION,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def legacy_event_hash(event, practical=None):
    """Ancienne empreinte, conservee uniquement pour migrer le cache existant."""
    payload = {
        "event": event_facts(event, "", practical),
        "prompt_version": EVENT_PROMPT_VERSION,
        "model": OPENAI_MODEL,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()



def detail_cache_fresh(entry) -> bool:
    stamp = entry.get("fetched_at")
    if not stamp:
        return False
    try:
        fetched = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if fetched.tzinfo is None:
            fetched = fetched.replace(tzinfo=timezone.utc)
        age = datetime.now(timezone.utc) - fetched.astimezone(timezone.utc)
        return age <= timedelta(hours=EVENT_DETAIL_TTL_HOURS)
    except Exception:
        return False


def _jsonld_objects(soup):
    """Retourne les objets JSON-LD présents dans la fiche."""
    objects = []
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = script.string or script.get_text(" ", strip=True)
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue

        stack = data if isinstance(data, list) else [data]
        while stack:
            obj = stack.pop(0)
            if isinstance(obj, dict):
                objects.append(obj)
                graph = obj.get("@graph")
                if isinstance(graph, list):
                    stack.extend(graph)
            elif isinstance(obj, list):
                stack.extend(obj)
    return objects


def extract_event_detail_data(html_text: str, source_url: str):
    """
    Extraction robuste des informations pratiques depuis la page officielle.

    Méthode :
    - on convertit la page en lignes propres ;
    - on repère le titre exact de la fiche ;
    - on prend le bloc qui suit ce titre ;
    - on coupe AVANT les recommandations / footer ;
    - on extrait horaires, lieu, adresse, téléphone, email et site
      uniquement dans ce bloc.
    """
    soup = BeautifulSoup(html_text, "html.parser")

    practical = {
        "date_time": "",
        "location_name": "",
        "address": "",
        "phone": "",
        "email": "",
        "website": "",
    }

    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()

    h1 = soup.find("h1")
    title = clean(h1.get_text(" ", strip=True)) if h1 else ""

    # Texte visible complet, ligne par ligne.
    full_lines = [
        clean(x.replace("\xa0", " "))
        for x in soup.get_text("\n", strip=True).splitlines()
    ]
    full_lines = [x for x in full_lines if x]

    # Marqueurs de fin.
    stop_markers = (
        "ces événements pourraient vous intéresser",
        "ces evenements pourraient vous interesser",
        "vous aimerez aussi",
        "agenda",
        "abonnement aux informations",
        "recevez les dernières actualités",
        "recevez les dernieres actualites",
        "mentions légales",
        "mentions legales",
        "politique de confidentialité",
        "politique de confidentialite",
    )

    # ------------------------------------------------------------
    # BLOC FICHE : à partir du titre exact
    # ------------------------------------------------------------
    start_idx = None

    if title:
        # cherche d'abord l'égalité exacte
        for i, line in enumerate(full_lines):
            if line == title:
                start_idx = i
                break

        # secours : ligne contenant le titre
        if start_idx is None:
            title_low = title.lower()
            for i, line in enumerate(full_lines):
                if title_low in line.lower():
                    start_idx = i
                    break

    # Si aucun H1 exploitable, on prend tout mais on garde les coupe-fous.
    if start_idx is None:
        start_idx = 0

    event_lines = []
    for line in full_lines[start_idx:]:
        low = line.lower()

        # Ne coupe jamais sur "agenda" si on est encore dans les 12 premières lignes :
        # certains contenus ont ce mot près du haut de la page.
        if any(marker in low for marker in stop_markers if marker != "agenda") or (len(event_lines) > 12 and low == "agenda"):
            break

        event_lines.append(line)

        # Garde-fou anti-footer géant.
        if len(event_lines) >= 120:
            break

    event_text = clean(" ".join(event_lines))

    # ------------------------------------------------------------
    # HORAIRES
    # ------------------------------------------------------------
    wd = r"(?:lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche)"
    month = (
        r"(?:janvier|février|fevrier|mars|avril|mai|juin|juillet|"
        r"août|aout|septembre|octobre|novembre|décembre|decembre)"
    )
    hh = r"\d{1,2}\s*h(?:\s*\d{2})?"

    date_patterns = [
        re.compile(
            rf"\bDu\s+{wd}\s+\d{{1,2}}\s+{month}\s+20\d{{2}}\s+"
            rf"de\s+{hh}\s+au\s+{wd}\s+\d{{1,2}}\s+{month}\s+20\d{{2}}\s+"
            rf"à\s+{hh}\b",
            re.I,
        ),
        re.compile(
            rf"\bDu\s+{wd}\s+\d{{1,2}}\s+{month}\s+20\d{{2}}\s+"
            rf"au\s+{wd}\s+\d{{1,2}}\s+{month}\s+20\d{{2}}\b",
            re.I,
        ),
        re.compile(
            rf"\b(?:Le\s+)?{wd}\s+\d{{1,2}}\s+{month}\s+20\d{{2}}\s+"
            rf"de\s+{hh}\s+à\s+{hh}\b",
            re.I,
        ),
        re.compile(
            rf"\b(?:Le\s+)?{wd}\s+\d{{1,2}}\s+{month}\s+20\d{{2}}\s+"
            rf"à\s+{hh}\b",
            re.I,
        ),
    ]

    for pattern in date_patterns:
        m = pattern.search(event_text)
        if m:
            practical["date_time"] = clean(m.group(0))
            break

    # Repère la ligne date / horaire pour chercher le lieu juste après.
    date_line_idx = None
    for i, line in enumerate(event_lines):
        low = line.lower()
        if re.search(r"\b20\d{2}\b", line) and (
            re.search(r"\b\d{1,2}\s*h(?:\s*\d{2})?\b", low)
            or any(day in low for day in (
                "lundi", "mardi", "mercredi", "jeudi",
                "vendredi", "samedi", "dimanche"
            ))
        ):
            date_line_idx = i
            if not practical["date_time"]:
                practical["date_time"] = line
            break

    # ------------------------------------------------------------
    # CONTACTS sur tout le bloc, avant recommandations
    # ------------------------------------------------------------
    email_match = re.search(
        r"\b[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}\b",
        event_text,
        re.I,
    )
    if email_match:
        practical["email"] = clean(email_match.group(0))

    phone_match = re.search(
        r"(?<!\d)(?:\+33\s*[1-9]|0[1-9])(?:[\s.\-]*\d{2}){4}(?!\d)",
        event_text,
    )
    if phone_match:
        practical["phone"] = clean(phone_match.group(0))

    # ------------------------------------------------------------
    # LIEU / ADRESSE
    # ------------------------------------------------------------
    def looks_like_contact(line):
        low = line.lower()

        if re.search(r"\b[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}\b", line, re.I):
            return True

        if re.search(
            r"(?<!\d)(?:\+33\s*[1-9]|0[1-9])(?:[\s.\-]*\d{2}){4}(?!\d)",
            line
        ):
            return True

        if "http://" in low or "https://" in low or "www." in low:
            return True

        return False

    def looks_like_address(line):
        low = line.lower()

        street_words = (
            "rue ", "avenue ", "av. ", "boulevard ", "place ", "pl. ",
            "chemin ", "route ", "promenade ", "allée ", "allee ",
            "impasse ", "quai ", "cours "
        )

        return bool(
            re.search(r"\b\d{1,4}\s+", line)
            and any(word in low for word in street_words)
        ) or bool(re.search(r"\b26110\b", line))

    search_from = date_line_idx + 1 if date_line_idx is not None else 1
    search_to = min(len(event_lines), search_from + 12)

    place_candidates = []
    for line in event_lines[search_from:search_to]:
        low = line.lower()

        if looks_like_contact(line):
            continue

        if low in (
            "gratuit", "payant", "tarif", "tarifs", "réservation",
            "reservation", "sur inscription", "tout public",
            "culture", "sport / loisirs", "vie associative",
        ):
            continue

        # Ignore les longs paragraphes descriptifs.
        if len(line) > 180:
            continue

        place_candidates.append(line)

    # Cas 1 : une ligne contient déjà nom + adresse
    for line in place_candidates:
        if looks_like_address(line):
            # "Maison de Pays 128 Promenade de la Digue"
            m = re.search(
                r"\b\d{1,4}\s+(?:rue\b|avenue\b|av\.|boulevard\b|place\b|pl\.|chemin\b|route\b|promenade\b|allée\b|allee\b|impasse\b|quai\b|cours\b)",
                line,
                re.I,
            )
            if m:
                practical["location_name"] = clean(line[:m.start()]).rstrip(" ,-")
                practical["address"] = clean(line[m.start():])
            else:
                # "125 rue ... - 26110 Nyons" seul
                practical["address"] = clean(line)
            break

    # Cas 2 : nom de lieu sur une ligne, adresse sur la suivante.
    if not practical["location_name"]:
        for idx, line in enumerate(place_candidates):
            if looks_like_address(line):
                if idx > 0:
                    prev = place_candidates[idx - 1]
                    if prev and not looks_like_address(prev) and not looks_like_contact(prev):
                        practical["location_name"] = clean(prev)
                if not practical["address"]:
                    practical["address"] = clean(line)
                break

    # Cas 3 : une ligne compacte "Lieu, 125 rue ..."
    if not practical["location_name"] or not practical["address"]:
        for line in place_candidates:
            m = re.match(
                r"^(.*?)[,\-]\s*(\d{1,4}\s+"
                r"(?:rue|avenue|av\.|boulevard|place|chemin|route|promenade|"
                r"allée|allee|impasse|quai|cours)\b.*)$",
                line,
                re.I,
            )
            if m:
                practical["location_name"] = clean(m.group(1))
                practical["address"] = clean(m.group(2))
                break

    # Cas 4 : on connaît l'adresse mais pas le nom ; prend la ligne précédente
    # seulement si elle ressemble à un nom de lieu.
    if practical["address"] and not practical["location_name"]:
        for idx, line in enumerate(place_candidates):
            if line == practical["address"] and idx > 0:
                prev = clean(place_candidates[idx - 1])
                if 2 <= len(prev) <= 120:
                    practical["location_name"] = prev
                break
    # Cas 5 : la fiche officielle donne seulement « Lieu, à Nyons ».
    # Cette formulation est fréquente pour la Maison de Pays. Elle suffit
    # pour créer un Place fiable sans inventer une adresse de rue.
    if not practical["location_name"] and not practical["address"]:
        for line in event_lines:
            m = re.fullmatch(r"(.{2,100}?),\s*à\s+Nyons", line, re.I)
            if not m:
                continue
            place_name = clean(m.group(1))
            if len(place_name.split()) <= 10 and not looks_like_contact(place_name):
                practical["location_name"] = place_name
                # Adresse officielle publiée par la Ville sur ses autres
                # fiches Maison de Pays. Cela évite un balisage Event sans
                # adresse lorsque la fiche courante dit seulement « à Nyons ».
                if place_name.casefold() == "maison de pays":
                    practical["address"] = (
                        "128 Promenade de la Digue - 26110 NYONS"
                    )
                else:
                    practical["address"] = "Nyons"
                break

    # Les départs de marche peuvent être donnés sans numéro de rue.
    if not practical["address"]:
        for line in place_candidates:
            departure = re.fullmatch(r"Départ\s+de\s+(?:la\s+)?((?:place|rue|avenue|boulevard)\s+.{2,100})", line, re.I)
            if departure:
                practical["address"] = clean(departure.group(1)) + " - 26110 Nyons"
                break

    # Nettoyage / sécurité
    for key in ("location_name", "address"):
        val = clean(practical.get(key, ""))
        if len(val) > 180:
            val = ""
        if "pourraient vous intéresser" in val.lower():
            val = ""
        practical[key] = val

    # ------------------------------------------------------------
    # SITE WEB EXTERNE : uniquement une URL réellement présente
    # dans le bloc texte de CET événement. On ne parcourt plus tous
    # les liens du site nyons.com, ce qui évite de récupérer par erreur
    # service-public.gouv.fr ou un lien du menu/footer.
    # ------------------------------------------------------------
    blocked_hosts = (
        "nyons.com", "facebook.com", "instagram.com",
        "twitter.com", "x.com", "youtube.com", "6tematik.fr",
        "service-public.gouv.fr", "wponetap.com",
    )

    for candidate in re.findall(r"https?://[^\s<>\"']+", event_text, re.I):
        candidate = candidate.rstrip(".,;:!?)]]}")
        parsed = urlparse(candidate)
        host = parsed.netloc.lower().split(":", 1)[0]

        if not host:
            continue

        if any(host == b or host.endswith("." + b) for b in blocked_hosts):
            continue

        practical["website"] = candidate
        break

    detail_text = event_text[:20000]

    return {
        "text": detail_text,
        "practical": {k: clean(v) for k, v in practical.items()},
    }


def get_event_detail(session, event, detail_cache):
    key = event["url"]
    cached = detail_cache.get(key, {})

    cached_practical = cached.get("practical") or {}
    practical_complete_enough = (
        isinstance(cached_practical, dict)
        and bool(cached_practical.get("date_time"))
        and bool(cached_practical.get("location_name") or cached_practical.get("address"))
        and bool(cached_practical.get("phone") or cached_practical.get("email"))
    )

    parser_is_current = (
        cached.get("parser_version") == EVENT_DETAIL_PARSER_VERSION
    )

    if (
        cached.get("text")
        and detail_cache_fresh(cached)
        and practical_complete_enough
        and parser_is_current
    ):
        return {
            "text": cached.get("text", ""),
            "practical": cached_practical,
        }

    try:
        r = session.get(event["url"], headers=HEADERS, timeout=TIMEOUT)
        r.raise_for_status()

        data = extract_event_detail_data(r.text, event["url"])
        detail = data.get("text", "")
        practical = data.get("practical") or {}

        print(
            "DETAILS PRATIQUES — "
            f"{event['title']} | "
            f"horaire={practical.get('date_time') or 'MANQUANT'} | "
            f"lieu={practical.get('location_name') or 'MANQUANT'} | "
            f"adresse={practical.get('address') or 'MANQUANT'} | "
            f"tel={practical.get('phone') or 'MANQUANT'} | "
            f"email={practical.get('email') or 'MANQUANT'}"
        )

        if len(detail) < 80:
            detail = clean(event.get("summary", ""))

        detail_cache[key] = {
            "text": detail,
            "practical": practical,
            "parser_version": EVENT_DETAIL_PARSER_VERSION,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        }

        time.sleep(0.12)

        return {
            "text": detail,
            "practical": practical,
        }

    except Exception as exc:
        print(
            f"Détail {event['title']}: erreur ({exc}), résumé de liste utilisé.",
            file=sys.stderr,
        )
        return {
            "text": cached.get("text") or clean(event.get("summary", "")),
            "practical": cached.get("practical") or {},
        }


def fallback_event_editorial(event, detail_text="", practical=None):
    when = format_event_date(event)
    return local_editorial(event, detail_text, practical or {}, when)


def sanitize_editorial_text(value: str) -> str:
    """Supprime les phrases méta, négatives ou spéculatives."""
    value = clean(value)
    if not value:
        return value

    forbidden_patterns = [
        r"\bmanque d['’]indications\b",
        r"\bmanque d['’]informations\b",
        r"\baucun horaire\b",
        r"\baucun lieu\b",
        r"\baucune adresse\b",
        r"\baucun téléphone\b",
        r"\bles informations .*? ne (?:donnent|détaillent|précisent|mentionnent) pas\b",
        r"\bles modalités .*? ne sont pas précisées\b",
        r"\bmieux vaut .*?extrapoler\b",
        r"\bvérifier les informations actualisées\b",
        r"\bà surveiller\b",
        r"\ble classement .*? laisse entendre\b",
        r"\bon peut supposer\b",
        r"\bsemble être une information distincte\b",
        r"\bne permet pas d['’]établir un lien\b",
        r"\bil ne faut donc pas le considérer\b",
        r"\ben revanche, .*?(?:manque|aucun|aucune|ne sont pas|ne donne pas|ne précise pas)\b",
    ]

    parts = re.split(r"(?<=[.!?])\s+", value)
    kept = []
    for sentence in parts:
        low = sentence.lower()
        if any(re.search(pattern, low, re.I) for pattern in forbidden_patterns):
            continue
        kept.append(sentence.strip())

    return clean(" ".join(kept))



def official_fallback_notice(event, practical):
    """
    Si les infos pratiques importantes sont insuffisantes,
    renvoie une simple précaution sans lien externe.
    """
    has_when = bool(clean(practical.get("date_time", "")))
    has_where = bool(
        clean(practical.get("location_name", ""))
        or clean(practical.get("address", ""))
    )

    if has_when and has_where:
        return ""

    return (
        "Les horaires, le lieu exact ou les conditions d’accès peuvent encore évoluer. "
        "Vérifiez les informations avant de vous déplacer."
    )



def generate_event_editorial(event, detail_text, practical=None):
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key or OpenAI is None:
        print(f"Événement {event['title']}: OpenAI indisponible, texte de secours.")
        return fallback_event_editorial(event, detail_text, practical)

    schema = {
        "type": "object",
        "properties": {
            "seo_title": {"type": "string"},
            "meta_description": {"type": "string"},
            "intro": {"type": "string"},
            "story": {"type": "string"},
            "why_it_matters": {"type": "string"},
            "practical": {"type": "string"},
            "reader_question": {"type": "string"},
        },
        "required": [
            "seo_title", "meta_description", "intro", "story",
            "why_it_matters", "practical", "reader_question",
        ],
        "additionalProperties": False,
    }

    facts = event_facts(event, "", practical)
    system = (
        "Tu écris pour Vivre à Nyons comme un rédacteur local expérimenté. "
        "Tu dois écrire UNIQUEMENT à partir des faits structurés fournis. "
        "Tu ne disposes volontairement d'aucun texte brut de page web, pour éviter les informations parasites. "
        "Le style 'à la Papy' doit être chaleureux, concret, local, vivant et utile. "
        "Tu dois comprendre ce qu'est réellement l'événement à partir du titre, du résumé, des catégories "
        "et du bloc practical. "
        "Si le titre indique clairement pétanque, atelier culinaire, lecture, exposition, concert, etc., "
        "tu dois le traiter comme tel, sans le rendre vague. "
        "N'invente jamais de programme, de tarif, d'ambiance, de fréquentation, de public, d'historique "
        "ou de contenu non présent dans les faits. "
        "N'écris JAMAIS qu'une information manque. Si une donnée n'est pas fournie, tu l'ignores simplement. "
        "N'écris JAMAIS 'les informations ne détaillent pas', 'mieux vaut ne pas extrapoler', "
        "'aucun horaire', 'aucun lieu', 'à surveiller', 'le classement laisse entendre', "
        "'on peut supposer', ou toute formule équivalente. "
        "Ne commente jamais les limites de la source. "
        "Aucun événement extérieur au titre/résumé/practical ne doit être mentionné. "
        "Si le résumé est court, écris court. "
        "Le lecteur doit repartir avec une idée claire de ce qui se passe, sans remplissage."
    )

    user = (
        "Rédige la fiche éditoriale de cet événement à partir UNIQUEMENT du JSON ci-dessous.\n\n"
        "Longueur cible : 180 à 320 mots selon la quantité réelle d'information.\n\n"
        "- seo_title : clair, précis, naturel, idéalement entre 45 et 65 caractères. ""Il doit contenir le mot Nyons de façon naturelle. ""Ne recopie pas simplement le titre officiel : reformule intelligemment selon le type d’événement. ""Varie la structure : parfois le nom de l’événement d’abord, parfois le type de sortie d’abord.\n"
        "- meta_description : 140 à 160 caractères environ. ""Elle doit mentionner Nyons naturellement au moins une fois, sans bourrage de mots-clés.\n"
        "- intro : 50 à 90 mots. Présente directement ce qu'est l'événement.\n"
        "- story : 70 à 120 mots. Développe uniquement les éléments concrets du résumé et du titre.\n"
        "- why_it_matters : 40 à 80 mots. Explique simplement l'intérêt de la sortie sans inventer.\n"
        "- practical : 25 à 55 mots maximum. Ne parle jamais d'informations manquantes. "
        "Si practical est pauvre, reste très bref ou vide.\n"
        "- reader_question : une seule question simple et spécifique.\n\n"
        "RÈGLES ABSOLUES :\n"
        "1. Aucun fait qui n'est pas dans le JSON.\n"
        "2. Aucun événement parasite ou autre date extérieure.\n"
        "3. Aucun commentaire sur ce qui manque.\n"
        "4. Si le titre dit pétanque, tu écris sur la pétanque ; ne transforme pas cela en événement vague.\n"
        "5. Pas de remplissage SEO.\n\n"
        f"FAITS PROPRES:\n{json.dumps(facts, ensure_ascii=False, indent=2)}"
    )

    try:
        client = OpenAI(api_key=api_key)
        response = client.responses.create(
            model=OPENAI_MODEL,
            store=False,
            input=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            text={
                "format": {
                    "type": "json_schema",
                    "name": "agenda_nyons_event_page",
                    "strict": True,
                    "schema": schema,
                }
            },
        )
        data = json.loads(response.output_text)

        for field in ("intro", "story", "why_it_matters", "practical", "reader_question"):
            data[field] = sanitize_editorial_text(data.get(field, ""))

        # Si GPT n'a plus rien d'utile à dire côté pratique après filtrage,
        # on laisse vide : la page ajoutera éventuellement le renvoi officiel.
        if not data.get("practical"):
            data["practical"] = ""

        data["meta_description"] = trim_meta(
            sanitize_editorial_text(data.get("meta_description", ""))
        )

        seo_title = clean(data.get("seo_title", ""))
        if "nyons" not in seo_title.lower():
            # Ajout sobre de Nyons si GPT l'a oublié.
            candidate = f"{seo_title} à Nyons" if seo_title else f"{event['title']} à Nyons"
            if len(candidate) <= 68:
                seo_title = candidate
            else:
                base = seo_title[:56].rstrip(" ,;:-")
                seo_title = f"{base} à Nyons"

        data["seo_title"] = seo_title
        data["_fallback"] = False
        return data
    except Exception as exc:
        print(f"Événement {event['title']}: OpenAI erreur ({exc}), texte de secours.", file=sys.stderr)
        return fallback_event_editorial(event, detail_text, practical)


def event_section_titles(event):
    """Titres éditoriaux naturels selon le type d'événement."""
    title = clean(event.get("title", "")).lower()
    cats = " ".join(event.get("categories") or []).lower()
    # Broad municipal categories must not turn a market into an exhibition,
    # or a cooking workshop into a sporting event.
    haystack = title

    if any(k in haystack for k in ("atelier", "culinaire", "cuisine", "gastronomie")):
        return ("🍴 Au programme de cet atelier", "👀 Pourquoi ça peut vous plaire")
    if any(k in haystack for k in ("lecture", "livre", "médiathèque", "bibliothèque")):
        return ("📚 Ce qui vous attend", "👀 Pourquoi cette rencontre peut intéresser")
    if any(k in haystack for k in ("concert", "musique", "chorale", "festival")):
        return ("🎵 Ce qui est annoncé", "👀 Pourquoi cette sortie peut séduire")
    if any(k in haystack for k in ("pétanque", "boule", "sport", "tournoi", "course")):
        return ("🏆 Ce qui est prévu", "👀 Pourquoi regarder ce rendez-vous de près")
    if any(k in haystack for k in ("exposition", "expo", "musée", "patrimoine")):
        return ("🖼️ Ce que vous pourrez découvrir", "👀 Pourquoi cette visite peut valoir le détour")
    if any(k in haystack for k in ("marché", "foire", "vide-grenier", "brocante")):
        return ("🛍️ Ce que vous trouverez sur place", "👀 Pourquoi y faire un tour")
    if any(k in haystack for k in ("spectacle", "théâtre", "cinéma", "projection")):
        return ("🎭 Ce qui est proposé", "👀 Pourquoi cette sortie peut vous intéresser")

    return ("📍 Ce qui est prévu", "👀 Pourquoi cette sortie peut vous intéresser")


def build_event_location_ld(practical):
    """
    Construit schema.org/Place uniquement à partir des infos pratiques
    déjà extraites et affichées sur la fiche. Si la salle exacte
    n'est pas encore fournie par la source, conserve au minimum la commune
    certaine (Nyons) afin que chaque Event ait un lieu valide sans inventer
    une adresse de salle.
    """
    practical = practical or {}
    location_name = clean(practical.get("location_name", ""))
    address_text = clean(practical.get("address", ""))

    if not location_name and not address_text:
        return {
            "@type": "Place",
            "name": "Nyons",
            "address": {
                "@type": "PostalAddress",
                "postalCode": "26110",
                "addressLocality": "Nyons",
                "addressCountry": "FR",
            },
        }

    place = {
        "@type": "Place",
        "name": location_name or "Nyons",
    }

    if address_text:
        postal = {
            "@type": "PostalAddress",
            "streetAddress": address_text,
            "addressCountry": "FR",
        }

        # Ajoute uniquement ce qu'on peut déduire sans risque.
        cp = re.search(r"\b(\d{5})\b", address_text)
        if cp:
            postal["postalCode"] = cp.group(1)

        if re.search(r"\bNyons\b", address_text, re.I):
            postal["addressLocality"] = "Nyons"

        place["address"] = postal

    return place


def corrected_website_for_display(practical, detail_text):
    """Corrige uniquement le site web affiché à partir du texte déjà mis en cache."""
    practical = dict(practical or {})
    blocked_hosts = (
        "nyons.com", "facebook.com", "instagram.com",
        "twitter.com", "x.com", "youtube.com", "6tematik.fr",
        "service-public.gouv.fr", "wponetap.com",
    )

    found = ""
    for candidate in re.findall(r"https?://[^\s<>\"']+", detail_text or "", re.I):
        candidate = candidate.rstrip(".,;:!?)]]}")
        parsed = urlparse(candidate)
        host = parsed.netloc.lower().split(":", 1)[0]
        if not host:
            continue
        if any(host == b or host.endswith("." + b) for b in blocked_hosts):
            continue
        found = candidate
        break

    current = clean(practical.get("website", ""))
    current_host = urlparse(current).netloc.lower().split(":", 1)[0] if current else ""
    current_bad = bool(current_host and any(
        current_host == b or current_host.endswith("." + b)
        for b in blocked_hosts
    ))

    if found:
        practical["website"] = found
    elif current_bad:
        practical["website"] = ""

    return practical


def render_event_page(event, editorial, related_events=None, practical=None):
    editorial = reviewed_editorial(event) or editorial
    practical = reviewed_practical(event, practical)
    related_events = related_events or []
    practical = practical or {}
    story_title, why_title = event_section_titles(event)
    story_title = editorial.get('story_title') or story_title
    why_title = editorial.get('why_title') or why_title
    source_notice = official_fallback_notice(event, practical)
    canonical = event_local_url(event)
    status = event_status(event)
    cats = " · ".join(event.get("categories") or [])
    meta = trim_meta(editorial.get("meta_description", ""))
    seo_title = clean(editorial.get("seo_title", "")) or f"{event['title']} à Nyons"

    related_html = ""
    for other in related_events[:3]:
        related_html += f'''<a class="related-card" href="{esc(event_local_url(other))}">
          <strong>{esc(other['title'])}</strong>
          <span>{esc(format_event_date(other))}</span>
        </a>'''

    archive_note = ""
    if status == "Événement terminé":
        archive_note = '''<div class="archive-note"><strong>📚 Événement terminé.</strong> Cette fiche reste en ligne comme archive locale. Pour les prochains rendez-vous, consultez l’agenda actuel.</div>'''

    date_display = clean(practical.get("date_time", "")) or format_event_date(event)

    action_links = []
    if status != "Événement terminé":
        action_links.append(
            '<a class="event-action calendar-action" href="evenement.ics" download>📅 Ajouter à mon calendrier</a>'
        )
        if practical.get("address"):
            map_query = " ".join(filter(None, [
                clean(practical.get("location_name", "")),
                clean(practical.get("address", "")),
            ]))
            map_url = "https://www.google.com/maps/search/?api=1&query=" + quote_plus(map_query)
            action_links.append(
                f'<a class="event-action map-action" href="{esc(map_url)}" target="_blank" rel="noopener">🗺️ Voir l’itinéraire</a>'
            )
    actions_html = f'<div class="event-actions">{"".join(action_links)}</div>' if action_links else ""

    info_rows = []
    if practical.get("location_name"):
        info_rows.append(
            f'<div class="info-row"><span>📍</span><div><strong>Lieu</strong><br>{esc(practical["location_name"])}</div></div>'
        )
    if practical.get("address"):
        info_rows.append(
            f'<div class="info-row"><span>🗺️</span><div><strong>Adresse</strong><br>{esc(practical["address"])}</div></div>'
        )
    if practical.get("phone"):
        phone_href = re.sub(r"[^0-9+]", "", practical["phone"])
        info_rows.append(
            f'<div class="info-row"><span>☎️</span><div><strong>Téléphone</strong><br><a href="tel:{esc(phone_href)}">{esc(practical["phone"])}</a></div></div>'
        )
    if practical.get("email"):
        info_rows.append(
            f'<div class="info-row"><span>✉️</span><div><strong>Email</strong><br><a href="mailto:{esc(practical["email"])}">{esc(practical["email"])}</a></div></div>'
        )
    if practical.get("website"):
        label = urlparse(practical["website"]).netloc or practical["website"]
        info_rows.append(
            f'<div class="info-row"><span>🌐</span><div><strong>Site</strong><br><a href="{esc(practical["website"])}" target="_blank" rel="noopener">{esc(label)}</a></div></div>'
        )

    practical_section = ""
    if info_rows or practical.get("date_time"):
        practical_section = (
            '<section class="section practical-box"><h2>📌 Infos pratiques</h2>'
            '<div class="info-grid">'
            f'<div class="info-row info-date"><span>📅</span><div><strong>Dates et horaires</strong><br>{esc(date_display)}</div></div>'
            + "".join(info_rows)
            + f'</div>{actions_html}</section>'
        )

    verified_at = clean(editorial.get("verified_at", ""))
    source_html = (f'<a href="{esc(event["url"])}" target="_blank" rel="noopener noreferrer">'
                   'Ville de Nyons — fiche officielle</a> · Licence Ouverte 2.0')
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", verified_at):
        checked = french_date(parse_iso(verified_at))
        source_html = (f'Informations vérifiées le {esc(checked)} · '
                       f'<a href="{esc(event["url"])}" target="_blank" rel="noopener noreferrer">Ville de Nyons — fiche officielle</a> · Licence Ouverte 2.0')

    event_ld = {
        "@context": "https://schema.org",
        "@type": "Event",
        "name": event["title"],
        "startDate": event["start_date"],
        "endDate": event["end_date"],
        "url": canonical,
        "sameAs": event["url"],
        "eventStatus": "https://schema.org/EventScheduled",
        "description": meta,
    }

    # Google Event : utilise exactement le même lieu que le bloc Infos pratiques.
    event_location_ld = build_event_location_ld(practical)
    if event_location_ld:
        event_ld["location"] = event_location_ld
    sessions = reviewed_sessions(event)
    if sessions:
        event_ld['eventSchedule'] = [
            {'@type': 'Schedule', 'startDate': day.isoformat(), 'endDate': day.isoformat(),
             'startTime': start + ':00', 'endTime': end + ':00', 'scheduleTimezone': 'Europe/Paris'}
            for day, start, end in sessions]
    for source in reviewed_sources(event):
        source_html += (f' · <a href="{esc(source["url"])}" target="_blank" rel="noopener noreferrer">'
                        f'{esc(source["label"])}</a>')
    breadcrumb_ld = {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Agenda de Nyons", "item": SITE},
            {"@type": "ListItem", "position": 2, "name": "Événements", "item": f"{SITE}evenements/"},
            {"@type": "ListItem", "position": 3, "name": event["title"], "item": canonical},
        ],
    }

    cats_html = f'<div class="cats">{esc(cats)}</div>' if cats else ""
    related_section = ""
    if related_html:
        related_section = f'<section class="section"><h2>📍 D’autres rendez-vous proches</h2><div class="related">{related_html}</div></section>'

    # Le contenu est rempli par fix_saviezvous.py après la génération des pages.
    anecdote_section = (
        '<section class="section anecdote"><h2>💡 Le saviez-vous ?</h2>'
        '</section>'
    )

    return f'''<!doctype html>
<html lang="fr">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>{esc(seo_title)}</title>
  <meta name="description" content="{esc(meta)}">
  <link rel="canonical" href="{esc(canonical)}">
  <meta name="robots" content="index,follow">
  <meta property="og:type" content="article">
  <meta property="og:title" content="{esc(seo_title)}">
  <meta property="og:description" content="{esc(meta)}">
  <meta property="og:url" content="{esc(canonical)}">
  <script type="application/ld+json">{json.dumps(event_ld, ensure_ascii=False)}</script>
  <script type="application/ld+json">{json.dumps(breadcrumb_ld, ensure_ascii=False)}</script>
  <style>
    *{{box-sizing:border-box}} :root{{--olive:#566b3a;--olive-dark:#354622;--terracotta:#a94f35;--cream:#f6f1e8;--paper:#fffdf9;--ink:#262722;--muted:#686b63;--line:#e4dccd;--shadow:0 12px 34px rgba(52,48,38,.10)}}
    body{{margin:0;font-family:Arial,Helvetica,sans-serif;background:var(--cream);color:var(--ink);line-height:1.72}} a{{color:var(--olive-dark)}}
    .top{{max-width:1180px;margin:auto;padding:15px 18px 0}} .ad-shell{{background:#fff;border:1px solid var(--line);border-radius:16px;overflow:hidden;box-shadow:var(--shadow)}} .ad-frame{{display:block;width:100%;aspect-ratio:3/1;border:0}} .ad-note{{font-size:11px;text-align:right;color:#777;margin:6px 4px 0}}
    .wrap{{max-width:980px;margin:auto;padding:18px 18px 64px}} .nav{{display:flex;gap:9px;flex-wrap:wrap;margin:8px 0 18px}} .nav a{{padding:9px 13px;background:#fff;border:1px solid var(--line);border-radius:999px;text-decoration:none;font-weight:800;font-size:13px}}
    .hero{{background:linear-gradient(125deg,var(--olive-dark),var(--olive) 62%,#788d58);color:#fff;border-radius:24px;padding:clamp(27px,5vw,52px);box-shadow:var(--shadow)}}
    .status{{display:inline-block;padding:6px 10px;border-radius:999px;background:rgba(255,255,255,.15);font-size:12px;font-weight:900;text-transform:uppercase;letter-spacing:.04em}} h1{{font-size:clamp(31px,5vw,50px);line-height:1.08;margin:.35em 0 .3em}} .date{{font-size:18px;font-weight:800;margin:0 0 8px}} .cats{{opacity:.9;font-size:14px}}
    .lead{{font-size:19px;background:var(--paper);border-left:5px solid var(--terracotta);padding:22px 24px;border-radius:16px;margin:24px 0;box-shadow:0 6px 22px rgba(52,48,38,.055)}}
    .section{{background:var(--paper);border:1px solid var(--line);border-radius:18px;padding:22px 24px;margin:18px 0}} .section h2{{margin:0 0 9px;font-size:25px;line-height:1.2}} .section p{{margin:0}}.practical-box{{border-top:5px solid var(--terracotta)}}.info-grid{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin-top:14px}}.info-row{{display:flex;gap:11px;align-items:flex-start;background:#fff;border:1px solid var(--line);border-radius:14px;padding:14px;min-width:0}}.info-row span{{flex:0 0 24px;font-size:19px}}.info-row a{{overflow-wrap:anywhere}}.info-date{{grid-column:1/-1;background:#f6f0e4}}.event-actions{{display:flex;gap:11px;flex-wrap:wrap;margin-top:16px}}.event-action{{display:inline-flex;align-items:center;justify-content:center;padding:12px 17px;border-radius:999px;text-decoration:none;font-weight:900;border:2px solid var(--olive);color:var(--olive-dark);background:#fff}}.event-action:hover{{transform:translateY(-1px);box-shadow:0 6px 16px rgba(52,48,38,.12)}}.map-action{{background:var(--olive);color:#fff}}
    .official-note{{margin-top:12px!important;padding:14px 16px;background:#f3eee3;border-left:4px solid var(--terracotta);border-radius:10px}}.question{{background:#efe7cf;border-radius:18px;padding:22px 24px;margin:20px 0;font-weight:800;font-size:18px}} .source{{font-size:13px;color:var(--muted);margin-top:24px;padding:18px;border:1px solid var(--line);border-radius:14px;background:rgba(255,255,255,.65)}}
    .anecdote{{border-left:5px solid var(--terracotta);background:#fff8ec}} .heritage-source{{font-size:12px;color:var(--muted);margin-top:14px!important}} .heritage-source a{{font-weight:700}}
    .archive-note{{padding:14px 17px;margin:20px 0;background:#f2e5df;border-left:5px solid var(--terracotta);border-radius:12px}} .related{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin-top:14px}} .related-card{{display:flex;flex-direction:column;gap:6px;padding:16px;background:#fff;border:1px solid var(--line);border-radius:14px;text-decoration:none}} .related-card span{{font-size:13px;color:var(--muted)}}
    @media(max-width:720px){{.related,.info-grid{{grid-template-columns:1fr}}.info-date{{grid-column:auto}}.top{{padding:9px 9px 0}}.wrap{{padding:10px 11px 45px}}.hero{{border-radius:18px;padding:24px 20px}}.lead,.section{{padding:18px}}}}
  </style>
</head>
<body>
  <aside class="top" aria-label="Sélection de livres sur Nyons"><div class="ad-shell"><iframe class="ad-frame" src="{BANNER_URL}" loading="eager" title="Voir ma sélection de vieux livres sur Nyons"></iframe></div><div class="ad-note">Publicité · lien affilié</div></aside>
  <main class="wrap">
    <nav class="nav"><a href="{SITE}">← Agenda</a><a href="{SITE}evenements/">📌 Tous les événements</a><a href="{SITE}semaines/">📅 Par semaine</a></nav>
    <header class="hero"><span class="status">{esc(status)}</span><h1>{esc(event['title'])}</h1><p class="date">📅 {esc(date_display)}</p>{cats_html}</header>
    {archive_note}
    {practical_section}
    <div class="lead">{esc(editorial.get('intro',''))}</div>
    <section class="section"><h2>{esc(story_title)}</h2>{render_event_story(event, editorial.get('story',''))}</section>
    <section class="section"><h2>{esc(why_title)}</h2><p>{esc(editorial.get('why_it_matters',''))}</p></section>
    {anecdote_section}
    <section class="section"><h2>ℹ️ Informations pratiques</h2>
      <p>{esc(editorial.get('practical',''))}</p>
      {f'<p class="official-note"><strong>👉 À vérifier :</strong> {esc(source_notice)}</p>' if source_notice else ''}
    </section>
    <div class="question">💬 {esc(editorial.get('reader_question',''))}</div>
    {related_section}
    <div class="source">{source_html}</div>
  </main>
</body>
</html>'''


def render_events_index(active_events, event_cache):
    cards = []
    for e in active_events:
        entry = event_cache.get(e["url"], {})
        editorial = entry.get("editorial") or fallback_event_editorial(e)
        intro = clean(editorial.get("intro", ""))
        excerpt = intro[:190]
        if len(intro) > 190:
            excerpt = excerpt.rsplit(" ", 1)[0] + "…"
        cards.append(f'''<a class="card" href="{esc(event_local_url(e))}">
          <div class="datebox"><strong>{parse_iso(e['start_date']).day}</strong><span>{esc(MONTH_NAMES[parse_iso(e['start_date']).month][:3].upper())}</span></div>
          <div><h2>{esc(e['title'])}</h2><p class="when">{esc(format_event_date(e))}</p><p>{esc(excerpt)}</p><b>Lire la fiche →</b></div>
        </a>''')

    return f'''<!doctype html>
<html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Tous les événements à Nyons</title><meta name="description" content="Tous les événements à venir à Nyons : sorties, culture, loisirs et rendez-vous locaux avec une fiche détaillée pour chacun."><link rel="canonical" href="{SITE}evenements/"><meta name="robots" content="index,follow"><style>
*{{box-sizing:border-box}}:root{{--olive:#566b3a;--olive-dark:#354622;--terracotta:#a94f35;--cream:#f6f1e8;--paper:#fffdf9;--ink:#262722;--muted:#6b6d65;--line:#e4dccd;--shadow:0 12px 34px rgba(52,48,38,.10)}}body{{margin:0;font-family:Arial,Helvetica,sans-serif;background:var(--cream);color:var(--ink);line-height:1.62}}.top{{max-width:1180px;margin:auto;padding:15px 18px 0}}.ad-shell{{background:#fff;border:1px solid var(--line);border-radius:16px;overflow:hidden;box-shadow:var(--shadow)}}.ad-frame{{display:block;width:100%;aspect-ratio:3/1;border:0}}.ad-note{{font-size:11px;text-align:right;color:#777;margin:6px 4px 0}}.wrap{{max-width:1080px;margin:auto;padding:18px 18px 60px}}.nav{{display:flex;gap:9px;flex-wrap:wrap;margin:8px 0 18px}}.nav a{{padding:9px 13px;background:#fff;border:1px solid var(--line);border-radius:999px;text-decoration:none;font-weight:800;font-size:13px;color:var(--olive-dark)}}.hero{{background:linear-gradient(125deg,var(--olive-dark),var(--olive) 62%,#788d58);color:#fff;border-radius:24px;padding:clamp(28px,5vw,52px);box-shadow:var(--shadow)}}h1{{font-size:clamp(32px,5vw,52px);line-height:1.08;margin:.15em 0 .3em}}.hero p{{max-width:800px;margin:0;font-size:18px}}.grid{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;margin-top:22px}}.card{{display:flex;gap:15px;background:var(--paper);border:1px solid var(--line);border-radius:17px;padding:18px;color:var(--ink);text-decoration:none;box-shadow:0 6px 22px rgba(52,48,38,.055)}}.card:hover{{transform:translateY(-2px)}}.card h2{{margin:0 0 6px;font-size:19px;line-height:1.25}}.card p{{margin:5px 0;color:var(--muted)}}.card b{{color:var(--olive-dark);font-size:14px}}.datebox{{flex:0 0 58px;height:64px;background:var(--terracotta);color:#fff;border-radius:13px;text-align:center;padding:8px 3px;line-height:1}}.datebox strong{{display:block;font-size:24px}}.datebox span{{display:block;margin-top:6px;font-size:11px;font-weight:900;letter-spacing:.08em}}.when{{font-weight:800!important;color:var(--ink)!important;font-size:13px}}@media(max-width:760px){{.grid{{grid-template-columns:1fr}}.top{{padding:9px 9px 0}}.wrap{{padding:10px 11px 45px}}.hero{{border-radius:18px}}}}
</style></head><body><aside class="top"><div class="ad-shell"><iframe class="ad-frame" src="{BANNER_URL}" loading="eager" title="Voir ma sélection de vieux livres sur Nyons"></iframe></div><div class="ad-note">Publicité · lien affilié</div></aside><main class="wrap"><nav class="nav"><a href="{SITE}">← Agenda interactif</a><a href="{SITE}semaines/">📅 Agenda par semaine</a></nav><section class="hero"><div>NYONS · SORTIES À VENIR</div><h1>Tous les prochains événements à Nyons</h1><p>Retrouvez tous les événements actuellement annoncés à Nyons, classés par date, avec une fiche détaillée pour chacun.</p></section><section class="grid">{''.join(cards)}</section></main></body></html>'''


def generate_event_pages(events):
    EVENTS_DIR.mkdir(exist_ok=True)
    active = rolling_events(events)
    event_cache = load_json_file(EVENT_CACHE_FILE)
    detail_cache = load_json_file(EVENT_DETAIL_CACHE_FILE)
    session = requests.Session()
    ai_calls = 0

    total_active = len(active)

    for idx, event in enumerate(active, start=1):
        if event.get('kind') == 'cinema':
            event_cache[event['url']] = {'event': event, 'editorial': {'intro': event['summary']}, 'cinema_managed': True}
            continue
        detail_data = get_event_detail(session, event, detail_cache)
        detail = detail_data.get("text", "")
        practical = detail_data.get("practical") or {}
        practical = reviewed_practical(event, practical)
        event = dict(event, summary=clean_source_text(event.get("summary", "")))
        digest = event_hash(event)
        cached = event_cache.get(event["url"], {})

        # Migration transparente : toute fiche deja redigee est reutilisee,
        # quelle que soit l'ancienne empreinte. Les variations techniques de
        # Nyons.com ne doivent jamais provoquer une nouvelle depense. Seule une
        # hausse volontaire de EVENT_PROMPT_VERSION permet une reecriture.
        cached_event = cached.get("event")
        cached_prompt_version = cached.get("prompt_version")
        reusable_cached_editorial = (
            cached_event
            and cached_event.get("url") == event.get("url")
            and cached.get("editorial")
            and not cached.get("editorial", {}).get("_fallback", False)
            and cached_prompt_version in (None, EVENT_PROMPT_VERSION)
        )

        if reviewed_editorial(event) is not None:
            editorial = reviewed_editorial(event)
            editorial_generated_at = datetime.now(timezone.utc).isoformat()
            print(f"FICHE {idx:03d}/{total_active}: rédaction et horaires relus — {event['title']}")
        elif (
            reusable_cached_editorial
        ):
            editorial = cached["editorial"]
            editorial_generated_at = cached.get("generated_at") or datetime.now(timezone.utc).isoformat()
            print(f"FICHE {idx:03d}/{total_active}: inchangée, aucun appel API — {event['title']}")

        elif not os.getenv("OPENAI_API_KEY", "").strip() or OpenAI is None:
            editorial = fallback_event_editorial(event, detail, practical)
            editorial_generated_at = datetime.now(timezone.utc).isoformat()
            print(f"FICHE {idx:03d}/{total_active}: programme officiel mis en forme sans API — {event['title']}")

        elif ai_calls < MAX_EVENT_AI_CALLS:
            editorial = generate_event_editorial(event, detail, practical)
            editorial_generated_at = datetime.now(timezone.utc).isoformat()
            ai_calls += 1
            print(f"FICHE {idx:03d}/{total_active}: contenu éditorial généré — {event['title']}")

        else:
            editorial = fallback_event_editorial(event, detail, practical)
            editorial_generated_at = cached.get("generated_at") or datetime.now(timezone.utc).isoformat()
            print(f"FICHE {idx:03d}/{total_active}: limite API atteinte, texte conservé/secours — {event['title']}")

        # Never publish copied source prose when generation is unavailable.
        copy_issues = event_copy_issues(event, detail, editorial)
        if copy_issues:
            raise ValueError(
                f"RELECTURE REQUISE — {event['title']} : descriptif trop proche de la source "
                f"({copy_issues}). Génération arrêtée avant publication."
            )

        # Use the recorded municipal fetch date, including for unpaid copy.
        # A missing or failed fetch must not manufacture today's verification date.
        source_date = clean((detail_cache.get(event["url"]) or {}).get("fetched_at", ""))[:10]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", source_date):
            editorial = dict(editorial, verified_at=source_date)

        event_cache[event["url"]] = {
            "hash": digest,
            "slug": event_slug(event),
            "event": event,
            "editorial": editorial,
            "practical": practical,
            "generated_at": editorial_generated_at,
            "model": OPENAI_MODEL,
            "prompt_version": EVENT_PROMPT_VERSION,
            "anecdote_id": clean(cached.get("anecdote_id", "")),
            "anecdote_assignment_version": cached.get("anecdote_assignment_version"),
        }

    page_entries = preferred_event_entries(event_cache, active)
    cached_events = []
    for entry in page_entries:
        e = entry.get("event")
        if e and entry.get("editorial") and e.get("kind") != "cinema":
            cached_events.append(e)
    cached_events.sort(key=lambda e: (e["start_date"], e["title"].lower()))

    for entry in page_entries:
        event = entry.get("event")
        editorial = entry.get("editorial")
        practical = entry.get("practical") or {}
        if not event or not editorial:
            continue
        if event.get('kind') == 'cinema':
            continue

        # Correction d'affichage du site web uniquement, sans modifier le hash GPT.
        cached_detail_text = (detail_cache.get(event["url"], {}) or {}).get("text", "")
        practical = corrected_website_for_display(practical, cached_detail_text)

        nearby = [
            other for other in cached_events
            if other["url"] != event["url"]
            and parse_iso(other["end_date"]) >= paris_today()
            and abs((parse_iso(other["start_date"]) - parse_iso(event["start_date"])).days) <= 10
        ][:3]
        folder = EVENTS_DIR / event_slug(event)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "index.html").write_text(
            render_event_page(event, editorial, nearby, practical),
            encoding="utf-8",
        )
        (folder / "evenement.ics").write_text(
            event_calendar_ics(event, practical),
            encoding="utf-8",
            newline="",
        )

        if practical.get("location_name") or practical.get("address"):
            print(
                f"SCHEMA LOCATION OK — {event['title']} | "
                f"{practical.get('location_name', '')} | {practical.get('address', '')}"
            )
        else:
            print(f"SCHEMA LOCATION ABSENTE — {event['title']} | aucun lieu fiable injecté")

    (EVENTS_DIR / "index.html").write_text(
        render_events_index(active, event_cache),
        encoding="utf-8",
    )
    save_json_file(EVENT_CACHE_FILE, event_cache)
    save_json_file(EVENT_DETAIL_CACHE_FILE, detail_cache)
    print(
        f"OK: {len(active)} événement(s) en cours/à venir, "
        f"{len(cached_events)} fiche(s) conservée(s), {ai_calls} appel(s) API ce passage."
    )

def fallback_editorial(start: date, events):
    label = week_label(start)
    titles = [e["title"] for e in events[:3]]
    intro = (
        f"Vous cherchez que faire à Nyons {label} ? "
        f"Cette sélection rassemble {len(events)} rendez-vous annoncés dans "
        "l’agenda officiel de la Ville de Nyons. Retrouvez ci-dessous les dates "
        "essentielles et les liens vers les fiches officielles pour préparer votre semaine."
    )
    weekend = (
        "Pour organiser votre week-end, consultez les événements datés du samedi "
        "et du dimanche dans la liste ci-dessous. Les horaires, tarifs et éventuelles "
        "modifications restent à vérifier sur la fiche officielle de chaque rendez-vous."
    )
    practical = (
        "Avant de vous déplacer, vérifiez la fiche officielle : certains événements "
        "peuvent être modifiés, reportés ou soumis à réservation."
    )
    conclusion = (
        "Cette page est mise à jour automatiquement à partir de l’agenda public de Nyons. "
        "Revenez régulièrement pour découvrir les nouveaux rendez-vous annoncés."
    )
    highlights = [
        {"event_title": t, "reason": "Un rendez-vous à retrouver dans l’agenda de la semaine."}
        for t in titles
    ]
    meta = (
        f"Agenda de Nyons {label} : sorties, animations et événements de la semaine, "
        "avec dates et liens vers les fiches officielles."
    )
    return {
        "meta_description": meta,
        "intro": intro,
        "weekend": weekend,
        "practical": practical,
        "conclusion": conclusion,
        "highlights": highlights,
    }


def generate_editorial(start: date, events):
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key or OpenAI is None:
        print("OpenAI indisponible: texte de secours utilisé.")
        return fallback_editorial(start, events)

    schema = {
        "type": "object",
        "properties": {
            "meta_description": {"type": "string"},
            "intro": {"type": "string"},
            "weekend": {"type": "string"},
            "practical": {"type": "string"},
            "conclusion": {"type": "string"},
            "highlights": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "event_title": {"type": "string"},
                        "reason": {"type": "string"},
                    },
                    "required": ["event_title", "reason"],
                    "additionalProperties": False,
                },
            },
        },
        "required": [
            "meta_description", "intro", "weekend",
            "practical", "conclusion", "highlights"
        ],
        "additionalProperties": False,
    }

    facts = event_facts_for_ai(events)
    system = (
        "Tu es rédacteur local francophone spécialisé dans le tourisme et le SEO utile. "
        "Tu écris pour une page 'Agenda de Nyons'. "
        "Tu dois apporter une vraie valeur éditoriale sans recopier la source. "
        "RÈGLES ABSOLUES : utilise uniquement les faits fournis; n'invente jamais "
        "d'horaire, de tarif, de lieu, de programme, de public cible, de réservation "
        "ou de caractéristique non présente; ne cite pas mot pour mot les résumés source; "
        "ne fais pas de bourrage de mots-clés; écris naturellement; si une information "
        "manque, ne la suppose pas. Les titres d'événements choisis dans highlights "
        "doivent être reproduits exactement."
    )
    user = (
        f"Semaine : {week_label(start)}\n\n"
        "À partir des événements JSON ci-dessous, crée un contenu éditorial ORIGINAL en français.\n"
        "- meta_description : environ 140 à 160 caractères.\n"
        "- intro : 120 à 180 mots, utile et naturel.\n"
        "- weekend : 80 à 130 mots sur la façon de choisir les sorties du week-end, "
        "sans inventer de détails.\n"
        "- practical : 50 à 90 mots de conseils de vérification pratiques.\n"
        "- conclusion : 50 à 90 mots.\n"
        "- highlights : 2 ou 3 événements maximum, avec leur titre EXACT et une raison "
        "courte fondée uniquement sur les faits fournis.\n\n"
        f"ÉVÉNEMENTS:\n{json.dumps(facts, ensure_ascii=False, indent=2)}"
    )

    try:
        client = OpenAI(api_key=api_key)
        response = client.responses.create(
            model=OPENAI_MODEL,
            store=False,
            input=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            text={
                "format": {
                    "type": "json_schema",
                    "name": "agenda_nyons_seo",
                    "strict": True,
                    "schema": schema,
                }
            },
        )
        data = json.loads(response.output_text)

        valid_titles = {e["title"] for e in events}
        data["highlights"] = [
            h for h in data.get("highlights", [])
            if h.get("event_title") in valid_titles
        ][:3]

        if not data["highlights"]:
            data["highlights"] = fallback_editorial(start, events)["highlights"]

        return data
    except Exception as exc:
        print(f"OpenAI: erreur ({exc}). Texte de secours utilisé.", file=sys.stderr)
        return fallback_editorial(start, events)


def trim_meta(text: str, limit=160):
    text = clean(text)
    if len(text) <= limit:
        return text
    cut = text[:limit - 1].rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:-") + "…"


def format_event_date(e):
    if e.get('kind') == 'cinema':
        return e['date_label']
    start = parse_iso(e["start_date"])
    end = parse_iso(e["end_date"])
    if start == end:
        return french_date(start)
    return f"du {french_date(start)} au {french_date(end)}"


def esc(s):
    return html.escape(str(s or ""), quote=True)


def render_week_page(start: date, events, editorial):
    end = start + timedelta(days=6)
    label = week_label(start)
    slug = slug_week(start)
    canonical = f"{SITE}semaines/{slug}/"
    title = f"Agenda de Nyons {label} : que faire cette semaine ?"
    meta = trim_meta(editorial["meta_description"])

    highlight_html = ""
    for h in editorial["highlights"]:
        highlight_html += f"""
        <article class="highlight">
          <div class="highlight-star">★</div>
          <div>
            <h3>{esc(h["event_title"])}</h3>
            <p>{esc(h["reason"])}</p>
          </div>
        </article>
        """

    events_html = ""
    for e in events:
        cats = " · ".join(e.get("categories") or [])
        cats_html = f'<div class="cats">{esc(cats)}</div>' if cats else ""
        week_sessions = [s for s in e.get('sessions', []) if start <= parse_iso(s['date']) <= start + timedelta(days=6)]
        event_start = parse_iso(week_sessions[0]['date'] if week_sessions else e["start_date"])
        displayed_dates = ("Séances cette semaine : " + " ; ".join(f"{french_date(parse_iso(s['date']))} à {s['time'].replace(':', ' h ')} ({s['version']})" for s in week_sessions)) if week_sessions else format_event_date(e)
        date_badge = (
            f'<div class="date-badge"><span>{event_start.day}</span>'
            f'<small>{esc(MONTH_NAMES[event_start.month][:3].upper())}</small></div>'
        )
        local_exists = event_page_path(e).exists()
        title_url = event_local_url(e) if local_exists else f"{SITE}evenements/"
        local_cta = (
            f'<a class="official" href="{esc(event_local_url(e))}">Lire notre fiche <span aria-hidden="true">→</span></a>'
            if local_exists else ""
        )
        events_html += f"""
        <article class="event">
          {date_badge}
          <div class="event-content">
            <h3><a href="{esc(title_url)}">{esc(e['title'])}</a></h3>
            <p class="date-line">📅 {esc(displayed_dates)}</p>
            {cats_html}
            {local_cta}
          </div>
        </article>
        """

    # La page hebdomadaire est une liste de navigation.
    # On évite de déclarer ici des Event incomplets (sans location).
    # Le balisage Event complet reste sur chaque fiche individuelle.
    item_list = []
    for position, e in enumerate(events, start=1):
        item_list.append({
            "@type": "ListItem",
            "position": position,
            "name": e["title"],
            "url": event_local_url(e),
        })

    json_ld = {
        "@context": "https://schema.org",
        "@type": "ItemList",
        "name": title,
        "itemListElement": item_list,
    }

    return f"""<!doctype html>
<html lang="fr">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>{esc(title)}</title>
  <meta name="description" content="{esc(meta)}">
  <link rel="canonical" href="{esc(canonical)}">
  <meta name="robots" content="index,follow">
  <script type="application/ld+json">{json.dumps(json_ld, ensure_ascii=False)}</script>
  <style>
    * {{ box-sizing:border-box; }}
    :root {{
      --olive:#566b3a;
      --olive-dark:#354622;
      --terracotta:#a94f35;
      --cream:#f6f1e8;
      --paper:#fffdf9;
      --ink:#262722;
      --muted:#6b6d65;
      --line:#e4dccd;
      --shadow:0 12px 34px rgba(52,48,38,.10);
    }}
    html {{ scroll-behavior:smooth; }}
    body {{
      margin:0;
      font-family:Arial,Helvetica,sans-serif;
      background:var(--cream);
      color:var(--ink);
      line-height:1.68;
    }}
    a {{ color:var(--olive-dark); }}
    .top {{
      max-width:1180px;
      margin:0 auto;
      padding:16px 18px 0;
    }}
    .ad-shell {{
      background:#fff;
      border:1px solid var(--line);
      border-radius:16px;
      overflow:hidden;
      box-shadow:var(--shadow);
    }}
    .ad-frame {{
      display:block;
      width:100%;
      aspect-ratio:3 / 1;
      border:0;
      background:#fff;
    }}
    .ad-note {{
      margin:7px 5px 0;
      text-align:right;
      font-size:11px;
      color:#7c7c75;
    }}
    .wrap {{
      max-width:1120px;
      margin:auto;
      padding:18px 18px 64px;
    }}
    .nav {{
      display:flex;
      gap:10px;
      flex-wrap:wrap;
      margin:10px 0 18px;
    }}
    .nav a {{
      display:inline-flex;
      align-items:center;
      padding:9px 14px;
      border:1px solid var(--line);
      background:rgba(255,255,255,.78);
      border-radius:999px;
      text-decoration:none;
      font-weight:700;
      font-size:14px;
    }}
    .hero {{
      position:relative;
      overflow:hidden;
      color:#fff;
      background:linear-gradient(125deg,var(--olive-dark),var(--olive) 58%,#788d58);
      padding:clamp(26px,5vw,52px);
      border-radius:24px;
      box-shadow:var(--shadow);
    }}
    .hero::after {{
      content:"";
      position:absolute;
      width:240px;height:240px;
      border-radius:50%;
      right:-80px;top:-95px;
      background:rgba(255,255,255,.08);
    }}
    .kicker {{
      font-weight:800;
      letter-spacing:.08em;
      text-transform:uppercase;
      font-size:12px;
      opacity:.88;
    }}
    h1 {{
      max-width:900px;
      line-height:1.08;
      font-size:clamp(31px,5vw,52px);
      margin:.22em 0 .42em;
    }}
    .hero p {{
      max-width:850px;
      margin:0;
      font-size:clamp(16px,2vw,19px);
    }}
    .section-title {{
      display:flex;
      align-items:center;
      gap:10px;
      margin:42px 0 17px;
    }}
    .section-title h2 {{
      margin:0;
      font-size:clamp(24px,3.5vw,32px);
      line-height:1.2;
    }}
    .section-title span {{
      font-size:26px;
    }}
    .highlights {{
      display:grid;
      grid-template-columns:repeat(3,minmax(0,1fr));
      gap:14px;
    }}
    .highlight {{
      display:flex;
      gap:13px;
      background:var(--paper);
      border:1px solid var(--line);
      border-radius:17px;
      padding:18px;
      box-shadow:0 6px 22px rgba(52,48,38,.06);
    }}
    .highlight-star {{
      flex:0 0 38px;
      width:38px;height:38px;
      display:grid;place-items:center;
      border-radius:12px;
      background:#efe7cf;
      color:#8c6a18;
      font-size:20px;
    }}
    .highlight h3 {{
      margin:0 0 6px;
      line-height:1.25;
      font-size:18px;
    }}
    .highlight p {{ margin:0;color:var(--muted);font-size:14px; }}
    .editorial {{
      background:var(--paper);
      border-left:5px solid var(--terracotta);
      border-radius:16px;
      padding:21px 23px;
      box-shadow:0 6px 22px rgba(52,48,38,.055);
    }}
    .events {{
      display:grid;
      grid-template-columns:repeat(2,minmax(0,1fr));
      gap:14px;
    }}
    .event {{
      display:flex;
      gap:16px;
      align-items:flex-start;
      background:var(--paper);
      border:1px solid var(--line);
      border-radius:18px;
      padding:18px;
      box-shadow:0 6px 22px rgba(52,48,38,.055);
      transition:transform .15s ease,box-shadow .15s ease;
    }}
    .event:hover {{
      transform:translateY(-2px);
      box-shadow:0 10px 28px rgba(52,48,38,.095);
    }}
    .date-badge {{
      flex:0 0 58px;
      width:58px;
      padding:8px 4px;
      text-align:center;
      color:#fff;
      background:var(--terracotta);
      border-radius:14px;
      line-height:1;
    }}
    .date-badge span {{
      display:block;
      font-size:24px;
      font-weight:900;
    }}
    .date-badge small {{
      display:block;
      margin-top:5px;
      font-size:11px;
      font-weight:800;
      letter-spacing:.08em;
    }}
    .event-content {{ min-width:0; }}
    .event h3 {{
      margin:0 0 7px;
      font-size:19px;
      line-height:1.25;
    }}
    .event h3 a {{ text-decoration:none; }}
    .event h3 a:hover {{ text-decoration:underline; }}
    .date-line {{ margin:0 0 5px;font-weight:700;font-size:14px; }}
    .cats {{ color:var(--muted);font-size:13px;margin-bottom:10px; }}
    .official {{
      display:inline-block;
      margin-top:5px;
      font-weight:800;
      font-size:14px;
      text-decoration:none;
    }}
    .source {{
      margin-top:42px;
      padding:18px 20px;
      border:1px solid var(--line);
      background:rgba(255,255,255,.65);
      border-radius:15px;
      color:var(--muted);
      font-size:13px;
    }}
    @media (max-width:840px) {{
      .highlights,.events {{ grid-template-columns:1fr; }}
    }}
    @media (max-width:520px) {{
      .top {{ padding:9px 9px 0; }}
      .wrap {{ padding:10px 11px 45px; }}
      .hero {{ border-radius:18px;padding:24px 20px; }}
      .event {{ padding:15px;gap:12px; }}
      .date-badge {{ flex-basis:51px;width:51px; }}
      .date-badge span {{ font-size:21px; }}
      .nav a {{ font-size:12px;padding:8px 11px; }}
      .ad-shell {{ border-radius:10px; }}
    }}
  </style>
</head>
<body>
  <aside class="top" aria-label="Sélection de livres sur Nyons">
    <div class="ad-shell">
      <iframe class="ad-frame" src="{BANNER_URL}" loading="eager"
              title="Voir ma sélection de vieux livres sur Nyons"></iframe>
    </div>
    <div class="ad-note">Publicité · lien affilié</div>
  </aside>

  <main class="wrap">
    <nav class="nav">
      <a href="{SITE}">← Agenda interactif</a>
      <a href="{SITE}semaines/">📅 Toutes les semaines</a>
      <a href="{SITE}evenements/">📌 Tous les événements</a>
    </nav>

    <section class="hero">
      <div class="kicker">Nyons · agenda de la semaine</div>
      <h1>{esc(title)}</h1>
      <p>{esc(editorial['intro'])}</p>
    </section>

    <section>
      <div class="section-title"><span>⭐</span><h2>Les rendez-vous à retenir</h2></div>
      <div class="highlights">{highlight_html}</div>
    </section>

    <section>
      <div class="section-title"><span>☀️</span><h2>Que faire à Nyons ce week-end ?</h2></div>
      <div class="editorial"><p>{esc(editorial['weekend'])}</p></div>
    </section>

    <section>
      <div class="section-title"><span>📅</span><h2>Tous les événements {esc(label)}</h2></div>
      <div class="events">{events_html}</div>
    </section>

    <section>
      <div class="section-title"><span>ℹ️</span><h2>Avant de vous déplacer</h2></div>
      <div class="editorial"><p>{esc(editorial['practical'])}</p></div>
    </section>

    <section class="editorial" style="margin-top:22px">
      <p>{esc(editorial['conclusion'])}</p>
    </section>

    <div class="source">DATAtourisme · mise à jour le 16/03/2026 · Licence Ouverte 2.0</div>
  </main>
</body>
</html>
"""

def render_weeks_index(weeks):
    cards = []
    today_monday = monday_of(paris_today())
    for start, events in weeks.items():
        slug = slug_week(start)
        current = " current" if start == today_monday else ""
        badge = '<span class="now">Cette semaine</span>' if start == today_monday else ""
        cards.append(f"""
        <a class="week-card{current}" href="{slug}/">
          <div class="week-top">
            <span class="calendar">📅</span>
            {badge}
          </div>
          <h2>Agenda de Nyons {esc(week_label(start))}</h2>
          <p>{len(events)} événement(s) annoncé(s)</p>
          <span class="cta">Voir la semaine →</span>
        </a>
        """)

    return f"""<!doctype html>
<html lang="fr">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>Agenda de Nyons semaine par semaine</title>
  <meta name="description" content="Agenda de Nyons semaine par semaine : sorties, animations et événements avec liens vers les fiches officielles.">
  <link rel="canonical" href="{SITE}semaines/">
  <meta name="robots" content="index,follow">
  <style>
    * {{ box-sizing:border-box; }}
    :root {{
      --olive:#566b3a;
      --olive-dark:#354622;
      --terracotta:#a94f35;
      --cream:#f6f1e8;
      --paper:#fffdf9;
      --ink:#262722;
      --muted:#6b6d65;
      --line:#e4dccd;
      --shadow:0 12px 34px rgba(52,48,38,.10);
    }}
    body {{
      margin:0;
      font-family:Arial,Helvetica,sans-serif;
      background:var(--cream);
      color:var(--ink);
      line-height:1.65;
    }}
    .top {{
      max-width:1180px;
      margin:0 auto;
      padding:16px 18px 0;
    }}
    .ad-shell {{
      background:#fff;
      border:1px solid var(--line);
      border-radius:16px;
      overflow:hidden;
      box-shadow:var(--shadow);
    }}
    .ad-frame {{
      display:block;
      width:100%;
      aspect-ratio:3 / 1;
      border:0;
      background:#fff;
    }}
    .ad-note {{
      margin:7px 5px 0;
      text-align:right;
      font-size:11px;
      color:#7c7c75;
    }}
    .wrap {{ max-width:1120px;margin:auto;padding:18px 18px 64px; }}
    .back {{
      display:inline-block;
      margin:8px 0 18px;
      padding:9px 14px;
      border:1px solid var(--line);
      background:#fff;
      border-radius:999px;
      color:var(--olive-dark);
      text-decoration:none;
      font-weight:800;
      font-size:14px;
    }}
    .hero {{
      background:linear-gradient(125deg,var(--olive-dark),var(--olive) 58%,#788d58);
      color:#fff;
      border-radius:24px;
      padding:clamp(28px,5vw,54px);
      box-shadow:var(--shadow);
    }}
    .hero .kicker {{
      text-transform:uppercase;
      font-weight:800;
      font-size:12px;
      letter-spacing:.08em;
      opacity:.88;
    }}
    h1 {{
      margin:.2em 0 .3em;
      line-height:1.08;
      font-size:clamp(32px,5vw,52px);
    }}
    .hero p {{
      max-width:780px;
      margin:0;
      font-size:clamp(16px,2vw,19px);
    }}
    .weeks {{
      display:grid;
      grid-template-columns:repeat(3,minmax(0,1fr));
      gap:16px;
      margin-top:24px;
    }}
    .week-card {{
      display:block;
      position:relative;
      padding:22px;
      min-height:210px;
      background:var(--paper);
      border:1px solid var(--line);
      border-radius:18px;
      color:var(--ink);
      text-decoration:none;
      box-shadow:0 7px 25px rgba(52,48,38,.065);
      transition:transform .16s ease,box-shadow .16s ease,border-color .16s ease;
    }}
    .week-card:hover {{
      transform:translateY(-3px);
      box-shadow:0 13px 30px rgba(52,48,38,.11);
      border-color:#cfc3af;
    }}
    .week-card.current {{
      border:2px solid var(--terracotta);
    }}
    .week-top {{
      display:flex;
      justify-content:space-between;
      align-items:center;
      min-height:35px;
    }}
    .calendar {{ font-size:28px; }}
    .now {{
      padding:5px 9px;
      border-radius:999px;
      background:#f2dfd8;
      color:#7f3321;
      font-weight:800;
      font-size:11px;
      text-transform:uppercase;
      letter-spacing:.05em;
    }}
    .week-card h2 {{
      margin:18px 0 8px;
      font-size:20px;
      line-height:1.28;
    }}
    .week-card p {{ color:var(--muted);margin:0 0 16px; }}
    .cta {{ color:var(--olive-dark);font-weight:900; }}
    .source {{
      margin-top:34px;
      padding:17px 19px;
      background:rgba(255,255,255,.68);
      border:1px solid var(--line);
      border-radius:15px;
      color:var(--muted);
      font-size:13px;
    }}
    .source a {{ color:var(--olive-dark); }}
    @media(max-width:850px) {{ .weeks {{ grid-template-columns:repeat(2,minmax(0,1fr)); }} }}
    @media(max-width:560px) {{
      .top {{ padding:9px 9px 0; }}
      .wrap {{ padding:10px 11px 44px; }}
      .hero {{ border-radius:18px;padding:25px 20px; }}
      .weeks {{ grid-template-columns:1fr;gap:12px; }}
      .week-card {{ min-height:0;padding:18px; }}
      .ad-shell {{ border-radius:10px; }}
    }}
  </style>
</head>
<body>
  <aside class="top" aria-label="Sélection de livres sur Nyons">
    <div class="ad-shell">
      <iframe class="ad-frame" src="{BANNER_URL}" loading="eager"
              title="Voir ma sélection de vieux livres sur Nyons"></iframe>
    </div>
    <div class="ad-note">Publicité · lien affilié</div>
  </aside>

  <main class="wrap">
    <a class="back" href="{SITE}">← Agenda interactif</a>
    <a class="back" href="{SITE}evenements/">📌 Tous les événements</a>

    <section class="hero">
      <div class="kicker">Sorties · animations · vie locale</div>
      <h1>Agenda de Nyons semaine par semaine</h1>
      <p>Choisissez une semaine pour découvrir les événements annoncés à Nyons, avec une présentation claire et des liens vers nos fiches détaillées.</p>
    </section>

    <section class="weeks">
      {''.join(cards)}
    </section>

    <div class="source">DATAtourisme · mise à jour le 16/03/2026 · Licence Ouverte 2.0</div>
  </main>
</body>
</html>
"""

def write_sitemap():
    from seo_sitemap import update
    update(ROOT)


def generate_seo_pages(events):
    WEEKS_DIR.mkdir(exist_ok=True)
    weeks = group_weeks(events)
    cache = load_cache()

    for start, week_events in weeks.items():
        key = start.isoformat()
        digest = week_hash(start, week_events)
        cached = cache.get(key, {})

        reusable_week_editorial = (
            cached.get("editorial")
            and cached.get("prompt_version") in (None, WEEK_PROMPT_VERSION)
        )

        if reusable_week_editorial:
            editorial = cached["editorial"]
            # Migration gratuite vers l'empreinte stable : on conserve le
            # texte et sa date de generation, sans appeler OpenAI.
            cache[key] = {
                **cached,
                "hash": digest,
                "prompt_version": WEEK_PROMPT_VERSION,
            }
            print(f"SEO {key}: inchangé, aucun appel API.")
        else:
            editorial = generate_editorial(start, week_events)
            cache[key] = {
                "hash": digest,
                "editorial": editorial,
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "model": OPENAI_MODEL,
                "prompt_version": WEEK_PROMPT_VERSION,
            }
            print(f"SEO {key}: contenu éditorial généré.")

        folder = WEEKS_DIR / slug_week(start)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "index.html").write_text(
            render_week_page(start, week_events, editorial),
            encoding="utf-8",
        )

    (WEEKS_DIR / "index.html").write_text(
        render_weeks_index(weeks),
        encoding="utf-8",
    )
    save_cache(cache)
    print(f"OK: {len(weeks)} page(s) SEO hebdomadaire(s) préparée(s).")


def main():
    from event_review import apply_reviewed_dates
    events = retain_ongoing_events(merge_cinema_events(apply_reviewed_dates(scrape_all())))
    write_agenda(events)
    generate_event_pages(events)
    generate_cinema_pages()
    generate_seo_pages(events)
    install_live_agenda(ROOT)
    from site_footer import install_site_footer
    install_site_footer(ROOT)
    if os.getenv("NYONS_DEFER_SITEMAP_STATE") != "1":
        write_sitemap()


if __name__ == "__main__":
    main()
