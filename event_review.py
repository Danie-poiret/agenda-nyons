"""Reviewed event copy and facts; scoped to the dated municipal announcement."""
from datetime import date, timedelta

PLANNING_URL = 'https://www.nyons.com/agenda/le-planning-cest-aussi-notre-histoire/'
PROGRAMME_URL = 'https://www.cc-bdp.fr/wp-content/uploads/2026/11/2026-11_70-50Ans_Depliant-A4_Internet.pdf'
HOURS = 'Du 28 novembre au 3 décembre 2026 : de 16 h à 18 h 30, sauf dimanche et jeudi de 10 h à 14 h.'


def is_reviewed_planning(event):
    return (event.get('url') == PLANNING_URL
            and event.get('start_date') == '2026-11-28'
            and event.get('end_date') == '2026-12-03')


def reviewed_practical(event, practical):
    result = dict(practical or {})
    if is_reviewed_planning(event):
        result.update(date_time=HOURS, location_name='Espace Roumanille',
                      address='26110 Nyons', phone='04 75 26 43 26', email='')
    return result


def reviewed_editorial(event):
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
    if not is_reviewed_planning(event):
        return []
    first = date(2026, 11, 28)
    return [(first + timedelta(days=i), '10:00' if (first + timedelta(days=i)).weekday() in (3, 6) else '16:00',
             '14:00' if (first + timedelta(days=i)).weekday() in (3, 6) else '18:30')
            for i in range(6)]


def reviewed_calendar(event):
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
