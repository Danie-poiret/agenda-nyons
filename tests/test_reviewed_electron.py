from copy import deepcopy
from datetime import date
import unittest
import event_review as er
import update_agenda as u
from event_editorial import event_copy_issues

class ElectronReviewTests(unittest.TestCase):
 def test_announced_end_times_are_kept_in_calendars(self):
  expected={'il-court-il-court-le-feydeau':('20270109','203000','220000'),'he-toi-gervaise':('20270110','160000','173000'),'par-la-fenetre':('20270117','170000','181500'),'catch-impro':('20270123','203000','215000'),'ou-est-passe-doudou':('20270226','103000','111000'),'ou-est-passe-doudou-2':('20270303','103000','111000'),'dans-mon-h-l-m':('20270312','203000','214500')}
  for key,(day,start,end) in expected.items():
   row=er._catalogue()['https://www.nyons.com/agenda/'+key+'/'];cal=er.reviewed_calendar(row['event']).replace('\r\n ','')
   self.assertIn('DTSTART;TZID=Europe/Paris:'+day+'T'+start,cal);self.assertIn('DTEND;TZID=Europe/Paris:'+day+'T'+end,cal)
 def test_primary_theatre_date_is_used_everywhere(self):
  row=er._catalogue()['https://www.nyons.com/agenda/chers-parents/'];source=dict(row['event'],start_date='2027-01-23',end_date='2027-01-23');corrected=er.apply_reviewed_dates([source])[0]
  self.assertEqual(source['start_date'],'2027-01-23')
  self.assertEqual(corrected['start_date'],'2027-02-06')
  self.assertEqual(u.event_slug(corrected),'chers-parents-2027-02-06')
  calendar=er.reviewed_calendar(corrected).replace('\r\n ','')
  self.assertIn('DTSTART;TZID=Europe/Paris:20270206T203000',calendar)
  self.assertNotIn('20270123',calendar)
  page=u.render_event_page(corrected,er.reviewed_editorial(corrected),[],row['practical_base'])
  self.assertIn('"startDate": "2027-02-06"',page)
  self.assertIn('20 h 30 à 22 h',page)
  self.assertIn('23 janvier',page)
 def test_a_different_municipal_period_is_not_silently_overridden(self):
  row=er._catalogue()['https://www.nyons.com/agenda/chers-parents/'];new=dict(row['event'],start_date='2027-03-06',end_date='2027-03-06')
  self.assertIsNone(er.reviewed_record(new));self.assertEqual(er.apply_reviewed_dates([new]),[new])
 def test_stage_has_six_daytime_calendar_entries(self):
  row=er._catalogue()['https://www.nyons.com/agenda/stage-de-theatre-pour-les-jeunes/'];calendar=er.reviewed_calendar(row['event']).replace('\r\n ','')
  self.assertEqual(calendar.count('BEGIN:VEVENT'),6)
  for day in (23,24,25):
   for start,end in [('093000','120000'),('140000','160000')]:
    self.assertIn(f'DTSTART;TZID=Europe/Paris:202702{day}T{start}',calendar)
    self.assertIn(f'DTEND;TZID=Europe/Paris:202702{day}T{end}',calendar)
 def test_original_copy_and_specific_headings_survive_refresh(self):
  rows=[r for r in er._catalogue().values() if r['editorial'].get('_reviewed')=='electron-libre-2026-12-17'];self.assertEqual(len(rows),9)
  for row in rows:
   e=row['event'];ed=er.reviewed_editorial(e)
   self.assertFalse(event_copy_issues(e,row['source_text'],ed))
   page=u.render_event_page(e,ed,[],row['practical_base'])
   self.assertIn(ed['story_title'],page);self.assertIn(ed['why_title'],page)
