import unittest
from event_review import reviewed_editorial, reviewed_practical, reviewed_sessions, reviewed_calendar, PLANNING_URL
from event_editorial import local_editorial

class PlanningReviewTests(unittest.TestCase):
    def setUp(self):
        self.event={'url':PLANNING_URL,'title':'Le Planning c’est aussi notre histoire','start_date':'2026-11-28','end_date':'2026-12-03'}
    def test_source_prose_is_not_republished_by_fallback(self):
        source='L’exposition retrace la vie du Planning Familial depuis sa création en 1956 sous le nom de « Maternité heureuse » et l’évolution des droits acquis par les femmes et les minorités jusqu’à aujourd’hui.'
        data=local_editorial(self.event,source,{},'du 28 novembre au 3 décembre')
        self.assertNotIn(source,data['story'])
        self.assertIn('1956',data['story'])
        self.assertIn('Maternité heureuse',data['story'])
        self.assertNotIn('_fallback',data)
    def test_bad_contact_and_continuous_hours_are_replaced_with_verified_facts(self):
        data=reviewed_practical(self.event,{'email':'secretariatnyons@leplanningfamilial26.orf','date_time':'du 28 novembre 13h00 au 3 décembre 14h00'})
        self.assertEqual(data['location_name'],'Espace Roumanille')
        self.assertEqual(data['email'],'')
        self.assertNotIn('13h00',data['date_time'])
        self.assertIn('dimanche et jeudi',data['date_time'])
    def test_calendar_has_separate_visiting_sessions(self):
        ss=reviewed_sessions(self.event)
        self.assertEqual(len(ss),6)
        self.assertEqual(ss[1][1:],('10:00','14:00'))
        self.assertEqual(ss[2][1:],('16:00','18:30'))
        self.assertEqual(ss[-1][1:],('10:00','14:00'))
        text=reviewed_calendar(self.event)
        self.assertEqual(text.count('BEGIN:VEVENT'),6)
        self.assertIn('DTSTART;TZID=Europe/Paris:20261203T100000',text)
    def test_review_does_not_leak_to_other_events_or_next_year(self):
        other=dict(self.event,url='https://www.nyons.com/agenda/autre/')
        self.assertIsNone(reviewed_editorial(other))
        self.assertIsNone(reviewed_calendar(other))
        following=dict(self.event,start_date='2027-11-28',end_date='2027-12-03')
        self.assertIsNone(reviewed_editorial(following))
        original={'phone':'01 02 03 04 05'}
        self.assertEqual(reviewed_practical(other,original),original)

if __name__=='__main__':unittest.main()
