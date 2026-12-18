"""Dates and special screenings checked against the supplied winter programme."""
import json,unittest
from pathlib import Path
import cinema_agenda as cinema

class WinterCinemaTests(unittest.TestCase):
    def setUp(self):
        self.cfg=json.loads((Path(__file__).resolve().parents[1]/'cinema-programme.json').read_text(encoding='utf8'))
        self.films={f['title']:f for f in self.cfg['films']}

    def test_exact_dated_sessions_and_annual_closure(self):
        sessions=[s for f in self.films.values() for s in f['sessions'] if '2026-12-23'<=s['date']<='2027-01-19']
        self.assertEqual(len(sessions),126)
        self.assertFalse(any('2027-01-06'<=s['date']<='2027-01-12' for s in sessions))
        self.assertEqual(self.cfg['period_end'],'2027-01-19')

    def test_dune_versions_and_breakfast_price(self):
        sessions=self.films['Dune : Troisième partie']['sessions']
        self.assertEqual(len(sessions),17)
        breakfast=[s for s in sessions if s['date']=='2026-12-27' and s['time']=='11:00']
        self.assertEqual(breakfast[0]['price'],5)
        self.assertTrue(any(s['version']=='VF' for s in sessions))
        self.assertTrue(any(s['version']=='VO sous-titrée' for s in sessions))

    def test_both_breakfast_films_remain_separate(self):
        f=self.films['Angry Birds – La grande envolée']
        s=next(s for s in f['sessions'] if s['date']=='2026-12-27' and s['time']=='11:00')
        self.assertEqual(s['price'],5)
        self.assertIn('2D',s['version'])
        self.assertTrue(any(s['version']=='3D' for s in f['sessions']))

    def test_japan_evening_is_two_films_and_one_package(self):
        for title,time in [('Les Souvenirs','19:00'),('Fais-moi un signe','21:30')]:
            f=self.films[title]
            self.assertEqual([(s['date'],s['time']) for s in f['sessions']],[('2027-01-18',time)])
            self.assertIn('20 €',f['price_note'])
            self.assertIn('17 janvier à 21 h',f['special_note'])
            self.assertIn('20 h 30',f['special_note'])

    def test_existing_film_addresses_are_preserved(self):
        self.assertTrue(cinema.film_event(self.films['Astérix – Le Royaume de Nubie'])['page_url'].endswith('-2026-12-16/'))
        self.assertTrue(cinema.film_event(self.films['Everybody Digs Bill Evans'])['page_url'].endswith('-2026-11-22/'))
        self.assertTrue(cinema.film_event(self.films['Changer l’eau des fleurs'])['page_url'].endswith('-2026-12-08/'))

    def test_notice_does_not_change_older_programmes(self):
        self.assertEqual(cinema.closure_notice({}),'')
        self.assertIn('6 au 12 janvier',cinema.closure_notice(self.cfg))

if __name__=='__main__':unittest.main()
