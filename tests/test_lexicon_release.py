from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from parkrenew.desk import RenewDesk
from parkrenew.fixtures import load_settings, stage_initial
from parkrenew.storage import Problem


def entry(identifier, title, detail):
    return {'operation': 'upsert', 'sequence': 1, 'identifier': identifier, 'title': title, 'detail': detail,
            'source': '登记点', 'district': '东区', 'category': '产权分区甲', 'tags': ['control'],
            'audience': ['public'], 'opens': 1000, 'closes': 9000, 'capacity': 3, 'shift_hours': 8.0,
            'fallback': 5, 'quality': 0.5, 'flags': []}


CARRY = {'source': '老续法', 'target': '东园 苹果'}
ALPHA = {'source': '晨练', 'target': '北街 樱桃 蜜'}
BETA = {'source': '月卡', 'target': '蜜'}
GAMMA = {'source': '夜班', 'target': '西巷 香蕉'}


def scenario():
    return {
        'catalog': {'draft': 'd1', 'expected_generation': 0, 'changes': [
            entry('sp-01', '东园 苹果', '东园 苹果 窗口'),
            entry('sp-02', '西巷 香蕉', '西巷 香蕉 蜜 窗口'),
            entry('sp-03', '北街 樱桃', '北街 樱桃 蜜 窗口'),
        ]},
        'publication': {'draft': 'd1', 'effective_at': 1000},
        'lexicon': {'expected_generation': 0, 'effective_at': 1000, 'entries': [CARRY]},
        'policy': {'expected_generation': 0, 'effective_at': 1000, 'rules': []},
        'observations': {'expected_generation': 0, 'effective_at': 1000, 'rows': []},
        'experiment': {'expected_generation': 0, 'effective_at': 1000, 'trials': []},
        'query': {'request_id': 'seed-q', 'subject': 'seed-s', 'text': '老续法', 'at': 2000},
    }


class TestLexiconRelease(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = 2000
        self.desk = RenewDesk(Path(folder.name) / 'release.sqlite3', load_settings(), lambda: self.now)
        stage_initial(self.desk, scenario())

    def review(self, batch, entries, probes, generation=1):
        return self.desk.manage('lexicon_review', {'batch': batch, 'expected_generation': generation,
                                                   'entries': entries, 'probes': probes})

    def release(self, batch, effective=2000):
        return self.desk.manage('lexicon_release', {'batch': batch, 'effective_at': effective})

    def ask(self, text, **extra):
        return self.desk.search(dict(text=text, at=self.now, **extra), 'reader')

    def test_regression_holds_culprit_and_split_unsafe_partner(self):
        probes = [
            {'conversation': 'c0', 'turns': [{'text': '晨练 东园 苹果'}]},
            {'conversation': 'c1', 'turns': [{'text': '晨练'}, {'text': '那个 月卡'}]},
            {'conversation': 'c2', 'turns': [{'text': '夜班'}]},
        ]
        assessment = self.review('batch-1', [CARRY, ALPHA, BETA, GAMMA], probes)
        self.assertFalse(assessment['as_submitted'])
        self.assertEqual(assessment['outcome'], 'ready')
        self.assertEqual([alias['source'] for alias in assessment['approved']], ['夜班'])
        held = {item['alias']['source']: item['reason'] for item in assessment['held']}
        self.assertEqual(held, {'晨练': 'regression', '月卡': 'follow_up_mismatch'})
        self.assertEqual([[alias['source'] for alias in unit] for unit in assessment['units']], [['晨练', '月卡']])
        result = self.release('batch-1')
        self.assertFalse(result['duplicate'])
        self.assertEqual(result['edition']['generation'], 2)
        self.assertEqual([alias['source'] for alias in result['released']], ['夜班'])
        self.assertEqual([alias['alias']['source'] for alias in result['held']], ['晨练', '月卡'])
        # The approved alias catches the schedule; the held ones stay offline.
        self.assertEqual(self.ask('夜班', request_id='live-1', subject='s')['renewal_entry'][0]['identifier'], 'sp-02')
        self.assertEqual(self.ask('晨练 东园 苹果', request_id='live-2', subject='s')['renewal_entry'][0]['identifier'], 'sp-01')
        self.assertEqual(self.ask('那个 月卡', request_id='live-3', subject='s')['renewal_entry'], [])

    def test_clean_batch_releases_together_and_retry_returns_original(self):
        probes = [{'conversation': 'c1', 'turns': [{'text': '晨练'}, {'text': '那个 月卡'}]}]
        assessment = self.review('batch-2', [CARRY, ALPHA, BETA], probes)
        self.assertTrue(assessment['as_submitted'])
        self.assertEqual(sorted(alias['source'] for alias in assessment['approved']), ['晨练', '月卡'])
        first = self.release('batch-2')
        self.assertEqual(first['edition']['generation'], 2)
        again = self.release('batch-2')
        self.assertTrue(again['duplicate'])
        self.assertEqual(again['edition'], first['edition'])
        self.assertEqual(again['released'], first['released'])
        self.assertEqual(again['held'], first['held'])
        with self.assertRaises(Problem) as conflict:
            self.release('batch-2', effective=2100)
        self.assertEqual(conflict.exception.code, 'release_conflict')
        with self.desk.ledger.transaction() as tx:
            self.assertEqual(tx.sql.execute("SELECT COUNT(*) FROM edition_events WHERE journal='lexicon'").fetchone()[0], 2)
        # The coupled conversation resolves end to end once both aliases are live.
        opening = self.ask('晨练', request_id='live-1', subject='s')
        self.assertEqual(opening['renewal_entry'][0]['identifier'], 'sp-03')
        follow = self.ask('那个 月卡', request_id='live-2', subject='s', from_request='live-1')
        self.assertEqual(follow['renewal_entry'][0]['identifier'], 'sp-03')

    def test_upstream_update_and_rollback_invalidate_assessment(self):
        probes = [{'conversation': 'c1', 'turns': [{'text': '晨练'}, {'text': '那个 月卡'}]}]
        form = {'batch': 'batch-3', 'expected_generation': 1, 'entries': [CARRY, ALPHA, BETA], 'probes': probes}
        first = self.desk.manage('lexicon_review', form)
        self.assertEqual(self.desk.manage('lexicon_review', form), first)
        # An upstream catalog update invalidates the acceptance before release.
        self.desk.manage('stage', {'draft': 'd2', 'expected_generation': 1, 'changes': [
            entry('sp-04', '南场 荔枝', '南场 荔枝 窗口') | {'sequence': 2}]})
        self.desk.manage('publish', {'draft': 'd2', 'effective_at': 2100})
        self.now = 2100
        with self.assertRaises(Problem) as stale:
            self.release('batch-3', effective=2100)
        self.assertEqual(stale.exception.code, 'assessment_stale')
        refreshed = self.desk.manage('lexicon_review', form)
        self.assertNotEqual(refreshed['binding'], first['binding'])
        self.assertEqual(self.release('batch-3', effective=2100)['edition']['generation'], 2)
        # An upstream rollback invalidates the next batch as well.
        followup = {'batch': 'batch-4', 'expected_generation': 2,
                    'entries': [CARRY, ALPHA, BETA, GAMMA], 'probes': probes}
        self.desk.manage('lexicon_review', followup)
        self.desk.manage('restore', {'target_generation': 1, 'expected_generation': 2, 'effective_at': 2200})
        self.now = 2200
        with self.assertRaises(Problem) as rolled_back:
            self.release('batch-4', effective=2200)
        self.assertEqual(rolled_back.exception.code, 'assessment_stale')

    def test_batch_validation(self):
        probes = [{'conversation': 'c1', 'turns': [{'text': '晨练'}]}]
        with self.assertRaises(Problem) as retired:
            self.review('b-x', [ALPHA], probes)
        self.assertEqual(retired.exception.code, 'batch_not_additive')
        with self.assertRaises(Problem) as unchanged:
            self.review('b-x', [CARRY], probes)
        self.assertEqual(unchanged.exception.code, 'no_alias_changes')
        with self.assertRaises(Problem) as empty:
            self.review('b-x', [CARRY, ALPHA], [])
        self.assertEqual(empty.exception.code, 'empty_probes')
        with self.assertRaises(Problem) as duplicate:
            self.review('b-x', [CARRY, ALPHA], probes + probes)
        self.assertEqual(duplicate.exception.code, 'duplicate_conversation')
        with self.assertRaises(Problem) as field:
            self.review('b-x', [CARRY, ALPHA], [{'conversation': 'c1', 'turns': [{'text': '晨练', 'hour': 3}]}])
        self.assertEqual(field.exception.code, 'unrecognized_turn_field')
        with self.assertRaises(Problem) as stale:
            self.review('b-x', [CARRY, ALPHA], probes, generation=9)
        self.assertEqual(stale.exception.code, 'stale_generation')
        with self.assertRaises(Problem) as missing:
            self.release('b-x')
        self.assertEqual(missing.exception.code, 'batch_missing')

    def test_rewritten_existing_alias_is_held_on_regression(self):
        changed = {'source': '老续法', 'target': '西巷 香蕉'}
        probes = [{'conversation': 'c0', 'turns': [{'text': '老续法'}]}]
        assessment = self.review('batch-5', [changed], probes)
        self.assertFalse(assessment['as_submitted'])
        self.assertEqual(assessment['outcome'], 'held')
        self.assertEqual(assessment['held'][0]['reason'], 'regression')
        with self.assertRaises(Problem) as nothing:
            self.release('batch-5')
        self.assertEqual(nothing.exception.code, 'nothing_to_release')

    def test_batch_identity_conflict_and_released_batch_is_closed(self):
        probes = [{'conversation': 'c1', 'turns': [{'text': '晨练'}, {'text': '那个 月卡'}]}]
        self.review('batch-6', [CARRY, ALPHA, BETA], probes)
        with self.assertRaises(Problem) as conflict:
            self.review('batch-6', [CARRY, ALPHA, BETA, GAMMA], probes)
        self.assertEqual(conflict.exception.code, 'batch_conflict')
        self.release('batch-6')
        with self.assertRaises(Problem) as closed:
            self.review('batch-6', [CARRY, ALPHA, BETA], probes, generation=2)
        self.assertEqual(closed.exception.code, 'batch_already_released')


if __name__ == '__main__':
    unittest.main()
