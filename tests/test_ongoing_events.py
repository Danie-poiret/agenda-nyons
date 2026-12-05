import unittest
from datetime import date
from unittest.mock import patch,Mock
import update_agenda as a

class OngoingAnnouncementTests(unittest.TestCase):
    def setUp(self):
        self.event={'title':'Vente de Noël','url':'https://www.nyons.com/agenda/vente/','start_date':'2026-12-04','end_date':'2026-12-06'}

    def run_restore(self, status=200, dates='Du vendredi 04 décembre 2026 au dimanche 06 décembre 2026', event=None):
        response=Mock(status_code=status,text='Source')
        with patch.object(a,'load_json_file',return_value={'events':[event or self.event]}),patch.object(a,'paris_today',return_value=date(2026,12,5)),patch.object(a.requests,'Session') as session,patch.object(a,'extract_event_detail_data',return_value={'practical':{'date_time':dates}}):
            session.return_value.get.return_value=response
            restored=a.retain_ongoing_events([])
            return restored,session.return_value.get.call_count

    def test_confirms_ongoing_source_before_restoring_missing_listing(self):
        self.assertEqual(self.run_restore()[0],[self.event])

    def test_does_not_restore_removed_or_rescheduled_source(self):
        self.assertEqual(self.run_restore(status=404)[0],[])
        self.assertEqual(self.run_restore(dates='Dimanche 13 décembre 2026')[0],[])

    def test_does_not_fetch_past_future_or_cinema_announcements(self):
        for event in [dict(self.event,end_date='2026-12-04'),dict(self.event,start_date='2026-12-06'),dict(self.event,kind='cinema')]:
            with self.subTest(event=event):self.assertEqual(self.run_restore(event=event),([],0))
