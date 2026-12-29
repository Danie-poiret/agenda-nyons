"""Reviewed event copy and facts; scoped to the dated municipal announcement."""
from datetime import date, timedelta
from pathlib import Path
from functools import lru_cache
from copy import deepcopy
import json
import re

PLANNING_URL = 'https://www.nyons.com/agenda/le-planning-cest-aussi-notre-histoire/'
PROGRAMME_URL = 'https://www.cc-bdp.fr/wp-content/uploads/2026/11/2026-11_70-50Ans_Depliant-A4_Internet.pdf'
HOURS = 'Du 28 novembre au 3 décembre 2026 : de 16 h à 18 h 30, sauf dimanche et jeudi de 10 h à 14 h.'


@lru_cache(maxsize=1)
def _catalogue():
    path = Path(__file__).with_name('reviewed_events.json')
    result = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    december = path.with_name('reviewed_events_december.json')
    if december.exists():
        additions = json.loads(december.read_text(encoding='utf-8'))
        if result.keys() & additions.keys():
            raise ValueError('Duplicate reviewed event: December must not replace an earlier review')
        result.update(additions)
    return result


def reviewed_record(event):
    row = _catalogue().get(event.get('url'))
    if row:
        periods = [(row.get('start_date'), row.get('end_date'))]
        source = row.get('source_period')
        if source:
            periods.append((source.get('start_date'), source.get('end_date')))
        if (event.get('start_date'), event.get('end_date')) in periods:
            return deepcopy(row)
    return None


def apply_reviewed_dates(events):
    """Apply a sourced correction only while the matching announcement is unchanged."""
    result = []
    reviewed_slugs = set()
    for event in events:
        row = reviewed_record(event)
        if row:
            event = dict(event, summary=row['editorial']['intro'])
        if row and row.get('source_period'):
            event = dict(event, start_date=row['start_date'], end_date=row['end_date'])
        # Two dated announcements may refer to the same explicitly reviewed page.
        # Do not merge unrelated events merely because their titles are similar.
        if row and row.get('slug'):
            if row['slug'] in reviewed_slugs:
                continue
            reviewed_slugs.add(row['slug'])
        result.append(event)
    return result


def reviewed_sources(event):
    row = reviewed_record(event)
    if row:
        return row.get('sources', [])
    if is_reviewed_planning(event):
        return [{'label': 'Programme du Planning familial — horaires de visite (PDF)', 'url': PROGRAMME_URL}]
    return []


def is_reviewed_planning(event):
    return (event.get('url') == PLANNING_URL
            and event.get('start_date') == '2026-11-28'
            and event.get('end_date') == '2026-12-03')


def reviewed_practical(event, practical):
    result = dict(practical or {})
    row = reviewed_record(event)
    if row:
        result.update(row.get('practical_updates', {}))
    if is_reviewed_planning(event):
        result.update(date_time=HOURS, location_name='Espace Roumanille',
                      address='26110 Nyons', phone='04 75 26 43 26', email='')
    return result


def reviewed_editorial(event):
    row = reviewed_record(event)
    if row:
        editorial = row['editorial']
        practical = reviewed_practical(event, row.get('practical_base', {}))
        fields = [practical.get('date_time'), practical.get('location_name'), practical.get('address'),
                  row.get('practical_notes')]
        editorial['practical'] = ' '.join(str(value).strip().rstrip('.') + '.' for value in fields if value)
        return editorial
    if not is_reviewed_planning(event):
        return None
    return {
        'seo_title': 'Histoire du Planning familial : exposition à Nyons jusqu’au 3 décembre',
        'meta_description': 'À l’Espace Roumanille de Nyons, une exposition revient sur les débuts du Planning familial et ses luttes pour les droits. Jusqu’au 3 décembre 2026.',
        'intro': 'À Nyons, l’Espace Roumanille accueille une exposition consacrée au parcours du Planning familial. Du 28 novembre au 3 décembre 2026, des affiches permettent de suivre son histoire, depuis ses débuts en 1956 jusqu’aux mobilisations actuelles.',
        'story': 'Le parcours commence avec « Maternité heureuse », nom porté par l’association à sa naissance en 1956. Il suit ensuite les étapes de son engagement en faveur des femmes et des minorités. Les affiches servent de repères pour comprendre comment les revendications du mouvement ont accompagné les changements de la loi. Cette présentation fait partie de la semaine organisée pour les cinquante ans du Planning familial à Nyons.',
        'why_it_matters': 'L’exposition met en regard les campagnes d’hier et les droits défendus aujourd’hui. Les affiches donnent une forme concrète à cette histoire collective : elles permettent de regarder les mots et les images choisis pour porter ces revendications.',
        'practical': HOURS + ' Lieu : Espace Roumanille, à Nyons. Le vernissage était annoncé le samedi 28 novembre à midi, après la marche. Renseignements par téléphone au 04 75 26 43 26.',
        'reader_question': 'Vous souvenez-vous d’une affiche ou d’une mobilisation du Planning familial à Nyons ?',
        'verified_at': '2026-11-30',
        '_reviewed': 'planning-2026-11-30',
    }


def reviewed_sessions(event):
    row = reviewed_record(event)
    if row and row.get('sessions'):
        return [(date.fromisoformat(day), start, end) for day, start, end in row['sessions']]
    if row and row.get('slug') == 'exposition-libre-detre-2026-11-27':
        first = date(2026, 11, 27)
        return [(first + timedelta(days=i), '10:00' if (first + timedelta(days=i)).weekday() in (3, 6) else '16:00',
                 '14:00' if (first + timedelta(days=i)).weekday() in (3, 6) else '18:30') for i in range(7)]
    if not is_reviewed_planning(event):
        return []
    first = date(2026, 11, 28)
    return [(first + timedelta(days=i), '10:00' if (first + timedelta(days=i)).weekday() in (3, 6) else '16:00',
             '14:00' if (first + timedelta(days=i)).weekday() in (3, 6) else '18:30')
            for i in range(6)]


def reviewed_calendar(event):
    row = reviewed_record(event)
    if row:
        return _catalogue_calendar(event, row)
    sessions = reviewed_sessions(event)
    if not sessions:
        return None
    parts = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//Vivre a Nyons//Agenda//FR', 'CALSCALE:GREGORIAN']
    for day, start, end in sessions:
        stamp = day.strftime('%Y%m%d')
        parts.extend(['BEGIN:VEVENT', f'UID:planning-{stamp}@agenda.vivreanyons.fr',
                      'DTSTAMP:20261130T000000Z',
                      'DTSTART;TZID=Europe/Paris:' + stamp + 'T' + start.replace(':', '') + '00',
                      'DTEND;TZID=Europe/Paris:' + stamp + 'T' + end.replace(':', '') + '00',
                      'SUMMARY:Exposition - Le Planning c’est aussi notre histoire',
                      'LOCATION:Espace Roumanille - 26110 Nyons',
                      'URL:https://agenda.vivreanyons.fr/evenements/le-planning-cest-aussi-notre-histoire-2026-11-28/',
                      'END:VEVENT'])
    parts.append('END:VCALENDAR')
    return '\r\n'.join(parts) + '\r\n'


def _ics_escape(value):
    return str(value).replace('\\', '\\\\').replace(';', '\\;').replace(',', '\\,').replace('\n', '\\n')


def _catalogue_calendar(event, row):
    """Use daily visits where known; a date span never implies overnight opening."""
    practical = reviewed_practical(event, row.get('practical_base', {}))
    start_day = date.fromisoformat(event['start_date'])
    end_day = date.fromisoformat(event['end_date'])
    sessions = reviewed_sessions(event)
    periods = []
    if sessions:
        for day, start, end in sessions:
            stamp = day.strftime('%Y%m%d')
            periods.append((stamp, [f'DTSTART;TZID=Europe/Paris:{stamp}T{start.replace(":", "")}00',
                                    f'DTEND;TZID=Europe/Paris:{stamp}T{end.replace(":", "")}00']))
    else:
        times = re.findall(r'\b([01]?\d|2[0-3])\s*h\s*([0-5]\d)?\b', practical.get('date_time', ''))
        stamp = start_day.strftime('%Y%m%d')
        if len(times) >= 2 and (start_day == end_day or row.get('overnight')):
            periods.append((stamp, [f'DTSTART;TZID=Europe/Paris:{stamp}T{times[0][0].zfill(2)}{times[0][1] or "00"}00',
                                    f'DTEND;TZID=Europe/Paris:{end_day:%Y%m%d}T{times[-1][0].zfill(2)}{times[-1][1] or "00"}00']))
        else:
            periods.append((stamp, [f'DTSTART;VALUE=DATE:{stamp}',
                                    f'DTEND;VALUE=DATE:{(end_day + timedelta(days=1)):%Y%m%d}']))
    local_url = 'https://agenda.vivreanyons.fr/evenements/' + row['slug'] + '/'
    location = ' — '.join(filter(None, [practical.get('location_name'), practical.get('address')]))
    description = row['editorial']['intro'] + '\n' + practical.get('date_time', '')
    parts = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//Vivre a Nyons//Agenda//FR', 'CALSCALE:GREGORIAN', 'METHOD:PUBLISH']
    for stamp, date_lines in periods:
        parts.extend(['BEGIN:VEVENT', f'UID:{row["slug"]}-{stamp}@agenda.vivreanyons.fr',
                      'DTSTAMP:20261130T000000Z', *date_lines,
                      'SUMMARY:' + _ics_escape(event['title']), 'LOCATION:' + _ics_escape(location),
                      'DESCRIPTION:' + _ics_escape(description), 'URL:' + local_url, 'END:VEVENT'])
    parts.append('END:VCALENDAR')
    # RFC 5545 continuation lines, including multibyte French characters.
    folded = []
    for line in parts:
        current = ''
        for char in line:
            if len((current + char).encode('utf-8')) > 75:
                folded.append(current)
                current = ' '
            current += char
        folded.append(current)
    return '\r\n'.join(folded) + '\r\n'
