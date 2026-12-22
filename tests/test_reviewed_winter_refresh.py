"""Dated corrections unblock the December 19 update without weakening copy checks."""
import json
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import unittest
from event_review import apply_reviewed_dates, reviewed_calendar, reviewed_editorial, reviewed_practical, reviewed_record
from event_selection import enrich, select

class JanuaryReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows=json.loads((Path(__file__).resolve().parents[1]/'reviewed_events_december.json').read_text(encoding='utf8'))

    def row(self, slug):
        return next(v for k,v in self.rows.items() if k.endswith('/'+slug+'/'))

    def test_galette_aliases_correct_date_and_deduplicate_before_cache_exists(self):
        row=self.row('atelier-culinaire-galette-des-rois')
        alias=dict(deepcopy(row['event']),start_date='2027-01-23',end_date='2027-01-23')
        correct=self.row('atelier-culinaire-galette-des-rois-2')['event']
        for inputs in ([alias,correct],[correct,alias]):
            events=apply_reviewed_dates(deepcopy(inputs))
            self.assertEqual(len(events),1)
            self.assertEqual(events[0]['start_date'],'2027-01-09')
            listed=select(enrich(events,{},{}),datetime.fromisoformat('2026-12-21T12:00:00+01:00'))
            self.assertEqual(len(listed),1)
            self.assertEqual(listed[0]['page_url'],'https://agenda.vivreanyons.fr/evenements/atelier-culinaire-galette-des-rois-2027-01-09/')
            self.assertIn('20270109T140000',reviewed_calendar(events[0]))
            self.assertNotIn('20270123',reviewed_calendar(events[0]))
            self.assertIn('20 €',reviewed_editorial(events[0])['practical'])
            self.assertIn('complète',reviewed_editorial(events[0])['why_it_matters'])

    def test_correction_does_not_apply_to_a_future_edition(self):
        event=deepcopy(self.row('atelier-culinaire-galette-des-rois')['event'])
        event.update(start_date='2028-01-23',end_date='2028-01-23')
        self.assertIsNone(reviewed_record(event))
        self.assertEqual(apply_reviewed_dates([event]),[event])

    def test_organiser_hours_agree_in_listing_and_calendar(self):
        for slug,end in [('atelier-culinaire-gressins-tapenades-et-tartinables','16:00'),
                         ('atelier-cosmetique-lhuile-dolive-pour-vos-cheveux','15:30'),
                         ('atelier-creatif-pate-a-modeler-a-lhuile-dolive','15:00'),
                         ('atelier-creatif-du-noyaux-dolive-au-baton-de-pluie','15:00'),
                         ('soiree-100-japon','23:15')]:
            row=self.row(slug);event=deepcopy(row['event'])
            with self.subTest(slug=slug):
                listed=enrich([event],{},{} )[0]
                self.assertEqual(listed['end_time'],end)
                self.assertIn('T'+end.replace(':','')+'00',reviewed_calendar(event))

    def test_unrelated_events_are_not_deduplicated_by_title(self):
        event=dict(title='Atelier',url='https://example.test/a',start_date='2027-01-09',end_date='2027-01-09')
        other=dict(event,url='https://example.test/b')
        self.assertEqual(len(apply_reviewed_dates([event,other])),2)

if __name__=='__main__':unittest.main()
