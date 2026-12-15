import unittest,json
from pathlib import Path
import update_agenda as u
from event_review import reviewed_editorial,reviewed_calendar,_catalogue
from event_editorial import event_copy_issues

class JanuaryReviewTests(unittest.TestCase):
 def test_two_dates_and_calendar_hours_survive_regeneration(self):
  for day in (16,23):
   row=_catalogue()[f'https://www.nyons.com/agenda/constellation-familiale-{3 if day==16 else 4}/'];e=row['event'];ed=reviewed_editorial(e)
   self.assertFalse(event_copy_issues(e,row['source_text'],ed))
   self.assertEqual(u.event_slug(e),f'constellation-familiale-2027-01-{day}')
   calendar=reviewed_calendar(e).replace('\r\n ','')
   self.assertIn(f'DTSTART;TZID=Europe/Paris:202701{day}T133000',calendar)
   self.assertIn(f'DTEND;TZID=Europe/Paris:202701{day}T193000',calendar)
 def test_corrected_title_keeps_existing_url(self):
  row=_catalogue()['https://www.nyons.com/agenda/reunion-pour-ma-mise-en-place-du-conseil-municipal-des-jeunes/'];e=row['event']
  self.assertIn('pour la mise en place',e['title']);self.assertIn('pour-ma-mise-en-place',u.event_slug(e))
  for row in _catalogue().values():
   if row.get('event') and row['event']['url']!=e['url']:
    self.assertEqual(row['slug'],u.slugify(row['event']['title'])+'-'+row['event']['start_date'])
