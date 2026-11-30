"""Reviewed copy survives a fresh scrape, without spreading to another edition."""
from pathlib import Path
from copy import deepcopy
import json
import unittest
from event_review import reviewed_record, reviewed_editorial, reviewed_practical, reviewed_calendar, reviewed_sessions
from event_editorial import local_editorial, event_copy_issues
from event_selection import enrich

ROOT=Path(__file__).resolve().parents[1]

class ReviewedEventsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalogue=json.loads((ROOT/'reviewed_events.json').read_text(encoding='utf-8'))
        cls.cache=json.loads((ROOT/'_event_seo_cache.json').read_text(encoding='utf-8'))
        cls.details=json.loads((ROOT/'_event_detail_cache.json').read_text(encoding='utf-8'))

    def row(self,fragment):
        url=next(k for k in self.catalogue if fragment in k)
        return deepcopy(self.cache[url]['event']),self.catalogue[url]

    def test_all_24_are_original_and_reused_without_generation(self):
        self.assertEqual(len(self.catalogue),24)
        for url,row in self.catalogue.items():
            with self.subTest(url=url):
                event=self.cache[url]['event'];source=self.details[url]['text']
                ed=reviewed_editorial(event)
                self.assertFalse(event_copy_issues(event,source,ed))
                self.assertEqual(local_editorial(event,'Changed source copy',{},'Ignored'),ed)
                for field in ('intro','story','why_it_matters','reader_question','practical'):
                    self.assertTrue(ed[field].strip())

    def test_no_other_edition_or_url_receives_an_override(self):
        for url in self.catalogue:
            event=deepcopy(self.cache[url]['event'])
            event['start_date']='2027-12-02'
            self.assertIsNone(reviewed_record(event))
            self.assertIsNone(reviewed_editorial(event))
            event=deepcopy(self.cache[url]['event']);event['url']+='different/'
            self.assertIsNone(reviewed_record(event))

    def test_inputs_and_review_catalogue_are_not_mutated(self):
        event,row=self.row('exposition-libre-detre')
        original={'phone':'0475264326','email':'secretariatnyons@laplanningfamilial26.org'}
        expected=deepcopy(original)
        p=reviewed_practical(event,original)
        self.assertEqual(original,expected)
        self.assertEqual(p['email'],'secretariatnyons@leplanningfamilial26.org')
        ed=reviewed_editorial(event);ed['intro']='Accidentally edited'
        self.assertNotEqual(reviewed_editorial(event)['intro'],ed['intro'])

    def test_tiramisu_three_hour_duration_reaches_calendar_and_listings(self):
        event,row=self.row('atelier-culinaire-buche')
        event['end_time']='16:30'
        listed=enrich([event],{event['url']:{'practical':row['practical_base']}},self.cache)[0]
        self.assertEqual(listed['end_time'],'17:00')
        self.assertIn('17h00',listed['date_label'])
        self.assertEqual(listed['summary'],row['editorial']['intro'])
        calendar=reviewed_calendar(event).replace('\r\n ','')
        self.assertIn('DTEND;TZID=Europe/Paris:20261223T170000',calendar)
        self.assertNotIn('T163000',calendar)

    def test_exhibition_daily_visits_and_exceptions(self):
        event,row=self.row('exposition-libre-detre')
        visits=reviewed_sessions(event)
        self.assertEqual(len(visits),7)
        self.assertEqual([(d.isoformat(),s,e) for d,s,e in visits if d.weekday() in (3,6)],
                         [('2026-11-29','10:00','14:00'),('2026-12-03','10:00','14:00')])
        self.assertEqual(reviewed_calendar(event).count('BEGIN:VEVENT'),7)

    def test_weekends_without_daily_closing_times_are_date_spans(self):
        for fragment in ('movember','clos-des-ruynes','noel-des-3-platanes'):
            event,row=self.row(fragment);calendar=reviewed_calendar(event)
            with self.subTest(event=fragment):
                self.assertIn('DTSTART;VALUE=DATE:',calendar)
                self.assertNotIn('DTSTART;TZID=',calendar)
                self.assertNotIn('DTEND;TZID=',calendar)

    def test_missing_venues_and_wrong_movember_topic_are_corrected(self):
        for fragment,venue in [('le-combat-continue','Maison de Pays'),('la-maison-des-femmes','Arlequin'),
                               ('movember','Jean Monpeyssen'),('50-ans-de-planning-familial','1er étage')]:
            event,row=self.row(fragment)
            self.assertIn(venue,reviewed_practical(event,row['practical_base'])['location_name'])
        event,row=self.row('movember');ed=reviewed_editorial(event)
        self.assertNotIn('Téléthon',str(ed));self.assertNotIn('3×3',str(ed))

if __name__=='__main__':unittest.main()
