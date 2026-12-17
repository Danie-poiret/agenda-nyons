"""The failed December update must not reintroduce raw municipal paragraphs."""
import json
from copy import deepcopy
from pathlib import Path
import unittest
from tempfile import TemporaryDirectory
from audit_event_pages import audit
from event_review import reviewed_editorial, reviewed_record, reviewed_sessions, reviewed_calendar
from event_editorial import event_copy_issues, local_editorial

class DecemberReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows=json.loads((Path(__file__).resolve().parents[1]/'reviewed_events_december.json').read_text(encoding='utf-8'))

    def row(self, fragment):
        return next(v for k,v in self.rows.items() if fragment in k)

    def test_december_copy_is_original_and_survives_no_api(self):
        self.assertEqual(len(self.rows),45)
        for row in self.rows.values():
            event=row['event']
            with self.subTest(event=event['title']):
                ed=reviewed_editorial(event)
                self.assertFalse(event_copy_issues(event,row['source_text'],ed))
                self.assertEqual(local_editorial(event,'Updated source without API',{},'Ignored'),ed)
                for field in ('intro','story','practical','reader_question','why_it_matters'):
                    self.assertTrue(ed[field])
                other=deepcopy(event);other['start_date']='2027-12-01'
                self.assertIsNone(reviewed_record(other))

    def test_trait_union_christmas_programme_and_calendar_survive_refresh(self):
        row=self.row('journee-de-noel-du-trait-dunion')
        event=row['event'];ed=reviewed_editorial(event)
        self.assertFalse(event_copy_issues(event,row['source_text'],ed))
        for fact in ('2 €','trottinette électrique','console rétro gaming','Air Fryer','machine à café','bons d’achat','pain d’épices maison','sablés','chocolats','Squishie','bracelets','chapeaux'):
            self.assertIn(fact,ed['story'])
        self.assertIn('colonies de vacances',ed['why_it_matters'])
        self.assertIn('Cabanon en bois',ed['practical'])
        calendar=reviewed_calendar(event).replace('\r\n ','')
        self.assertIn('DTSTART;TZID=Europe/Paris:20261220T100000',calendar)
        self.assertIn('DTEND;TZID=Europe/Paris:20261220T170000',calendar)
        self.assertEqual(local_editorial(event,'Fresh scrape',{},'Ignored'),ed)

    def test_gallery_and_sale_use_daily_sessions_not_continuous_opening(self):
        gallery=self.row('heures-douces')['event']
        visits=reviewed_sessions(gallery)
        self.assertTrue(all(d.weekday() in (2,3,4,5) and (s,e)==('10:00','18:00') for d,s,e in visits))
        self.assertEqual(reviewed_calendar(gallery).count('BEGIN:VEVENT'),len(visits))
        sale=self.row('vente-de-noel')['event']
        self.assertEqual(reviewed_sessions(sale)[-1][1:],('09:00','16:00'))

    def test_telethon_programme_times_and_conflicts_are_visible(self):
        market=reviewed_editorial(self.row('marche-de-noel-de-luen')['event'])
        self.assertIn('Dès 10 h, Le Zen',market['story'])
        self.assertIn('Tonic Danses Nyons',market['story'])
        self.assertIn('les sources divergent',market['why_it_matters'])
        sport=self.row('sports-de-raquettes')['event']
        self.assertIn('DTEND;TZID=Europe/Paris:20261205T180000',reviewed_calendar(sport))
        petanque=reviewed_editorial(self.row('petanque-du-telethon')['event'])
        self.assertIn('triplette mêlée',petanque['story'])
        streaming=reviewed_editorial(self.row('video-live')['event'])
        self.assertIn('à partir de 10 h',streaming['story'])
        self.assertNotIn('de 1h',streaming['story'])

    def test_optional_fact_box_does_not_block_but_empty_required_copy_does(self):
        event={'title':'Local event','url':'https://example.test/event/','start_date':'2099-12-01','end_date':'2099-12-01'}
        html='<h1>Local event</h1><p class="lead">Introduction</p><div class="practical-box">Hours</div><p class="question">Your memories?</p><div class="source"><a href="https://example.test/event/">Source</a></div><a class="calendar-action">Calendar</a>'
        with TemporaryDirectory() as directory:
            root=Path(directory);page=root/'evenements'/'local'/'index.html';page.parent.mkdir(parents=True)
            (root/'agenda.json').write_text(json.dumps({'events':[event]}),encoding='utf-8')
            (root/'_event_seo_cache.json').write_text(json.dumps({event['url']:{'slug':'local','event':event,'editorial':{'intro':'Introduction'}}}),encoding='utf-8')
            page.write_text(html,encoding='utf-8')
            self.assertEqual(audit(root),(1,[]))
            page.write_text(html+'<section class="anecdote"><p></p></section>',encoding='utf-8')
            self.assertTrue(any('.anecdote p' in e for e in audit(root)[1]))
            page.write_text(html.replace('Introduction',''),encoding='utf-8')
            self.assertTrue(any('.lead' in e for e in audit(root)[1]))

if __name__=='__main__': unittest.main()
