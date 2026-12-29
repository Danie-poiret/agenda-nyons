import unittest
from copy import deepcopy
from datetime import datetime
from event_review import _catalogue,reviewed_record,reviewed_editorial,reviewed_calendar
from event_editorial import event_copy_issues
from event_selection import enrich,select

class December29Reviews(unittest.TestCase):
 def rows(self):
  return [r for r in _catalogue().values() if r['editorial'].get('_reviewed')=='actualisation-2026-12-29']
 def test_all_six_reviews_are_original_and_date_scoped(self):
  rows=self.rows();self.assertEqual(len(rows),6)
  for row in rows:
   event=deepcopy(row['event']);self.assertFalse(event_copy_issues(event,row['source_text'],reviewed_editorial(event)))
   future=dict(event,start_date='2028-01-08',end_date='2028-01-09')
   self.assertIsNone(reviewed_record(future))
 def test_overnight_events_keep_the_next_days_end_time(self):
  for row in self.rows():
   if not row.get('overnight'):continue
   event=deepcopy(row['event']);calendar=reviewed_calendar(event).replace('\r\n ','')
   self.assertIn('DTSTART;TZID=Europe/Paris:'+event['start_date'].replace('-','')+'T',calendar)
   self.assertIn('DTEND;TZID=Europe/Paris:'+event['end_date'].replace('-','')+'T020000',calendar)
   self.assertNotIn('VALUE=DATE',calendar)
   listed=enrich([event],{},{})[0];self.assertEqual(listed['end_time'],'02:00')
   end=event['end_date'];self.assertEqual(select([listed],datetime.fromisoformat(end+'T03:00:00+01:00')),[])
 def test_old_dates_are_not_reintroduced(self):
  rows={r['event']['url']:r for r in self.rows()}
  for key,day,old in [('loto-de-lassociation-le-trait-dunion','2027-01-17','novembre'),('conference-de-luntl-sur-les-penseurs-economiques-face-a-la-situation-francaise','2027-04-28','février')]:
   row=rows['https://www.nyons.com/agenda/'+key+'/'];event=row['event'];self.assertEqual(event['start_date'],day)
   self.assertNotIn(old,reviewed_editorial(event)['intro'])

if __name__=='__main__':unittest.main()
