import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from worksignal.store import Store
from worksignal.access import resume_dependents
from worksignal.desktop import DeliveryError


class SharedAccessTests(unittest.TestCase):
    def test_one_wake_per_owner_and_all_matching_cards_receive_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'state.sqlite3')
            cards=[dict(id=str(i),title='Access',project='Demo',status='BLOCKER',thread_id=owner,actions=['unlock']) for i,owner in enumerate(['a','a','b'])]
            cards.append(dict(id='other',title='Browser auth',status='BLOCKER',thread_id='c',actions=['browser']))
            store.import_cards(cards)
            config={'actions':{'unlock':{'kind':'unlock_bitwarden'},'browser':{'kind':'open_url','url':'https://example.org'}}}
            desktop=Mock();desktop.send.return_value='confirmed turn'
            result=resume_dependents(store,config,desktop,'event')
            self.assertEqual(2,result['delivered']);self.assertEqual(2,desktop.send.call_count)
            snapshot=store.snapshot()
            self.assertTrue(all(c['replies'][0]['state']=='delivered' for c in snapshot if c['id']!='other'))
            self.assertEqual([],next(c for c in snapshot if c['id']=='other')['replies'])
            self.assertTrue(all(c['status']=='BLOCKER' for c in snapshot))
            resume_dependents(store,config,desktop,'event-again')
            self.assertEqual(2,desktop.send.call_count)
    def test_unknown_receipt_never_retries_or_disappears(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'state.sqlite3');store.import_cards([dict(id='1',title='Access',status='BLOCKER',thread_id='a',actions=['unlock'])])
            config={'actions':{'unlock':{'kind':'unlock_bitwarden'}}}
            desktop=Mock();desktop.send.side_effect=DeliveryError('uncertain',ambiguous=True)
            self.assertEqual(1,resume_dependents(store,config,desktop,'event')['unknown'])
            self.assertEqual('unknown',store.snapshot()[0]['replies'][0]['state'])
            resume_dependents(store,config,desktop,'another-event')
            self.assertEqual(1,desktop.send.call_count)
