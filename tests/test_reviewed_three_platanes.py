"""The review which unblocks the daily update survives free regeneration."""
import unittest
from copy import deepcopy
from event_review import reviewed_record,reviewed_editorial,reviewed_practical,reviewed_calendar
from event_editorial import local_editorial,event_copy_issues
from event_selection import enrich

URL='https://www.nyons.com/agenda/une-apres-midi-aux-3-platanes/'
EVENT=dict(url=URL,title='Une après-midi aux 3 Platanes',start_date='2027-02-06',end_date='2027-02-06',summary='Expos, chorale, soupe, conte et théâtre')

class ThreePlatanesReview(unittest.TestCase):
 def test_original_copy_is_reused_when_source_changes_without_api(self):
  row=reviewed_record(EVENT);self.assertIsNotNone(row)
  editorial=reviewed_editorial(EVENT)
  self.assertFalse(event_copy_issues(EVENT,row['source_text'],editorial))
  self.assertEqual(local_editorial(EVENT,row['source_text'],row['practical_base'],'6 février 2027'),editorial)
  self.assertEqual(local_editorial(EVENT,'New download of the same dated announcement',{},'6 février 2027'),editorial)
  self.assertNotEqual(editorial['story'],row['source_text'])
 def test_hours_price_and_contact_survive_in_calendar_and_listing(self):
  row=reviewed_record(EVENT);editorial=reviewed_editorial(EVENT)
  for fact in ('16 h','17 h','18 h','19 h 30','21 h','10 €','bol','cuillère'):
   self.assertIn(fact,editorial['story'])
  self.assertIn('06 20 04 60 99',editorial['why_it_matters'])
  self.assertIn('gaia.durivau@wanadoo.fr',editorial['why_it_matters'])
  calendar=reviewed_calendar(EVENT).replace('\r\n ','')
  self.assertIn('DTSTART;TZID=Europe/Paris:20270206T160000',calendar)
  self.assertIn('DTEND;TZID=Europe/Paris:20270206T220000',calendar)
  listed=enrich([EVENT],{URL:{'practical':row['practical_base']}},{})[0]
  self.assertEqual(listed['end_time'],'22:00')
  self.assertEqual(listed['summary'],editorial['intro'])
 def test_next_edition_does_not_inherit_this_programme(self):
  self.assertIsNone(reviewed_record(dict(EVENT,start_date='2028-02-06',end_date='2028-02-06')))
  self.assertIsNone(reviewed_record(dict(EVENT,url=URL+'other/')))
 def test_callers_cannot_overwrite_saved_review(self):
  event=deepcopy(EVENT);practical={'phone':'0620046099'}
  reviewed_practical(event,practical)
  self.assertEqual(EVENT,event);self.assertEqual(practical,{'phone':'0620046099'})
  editorial=reviewed_editorial(EVENT);editorial['story']='Changed by caller'
  self.assertNotEqual(reviewed_editorial(EVENT)['story'],editorial['story'])

if __name__=='__main__':unittest.main()
