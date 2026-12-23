import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from artrend_mag import catalog_backfill as backlog
from artrend_mag.sources import google_arts as google
from test_google_arts import FakeContext, NOW, WORK_URL, _connection, _institution


class FixedBacklogTest(unittest.TestCase):
    def setUp(self):
        self.con = _connection()
        self.addCleanup(self.con.close)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'snapshot.json'
        clock = patch.object(google, 'iso_now', return_value=NOW)
        clock.start(); self.addCleanup(clock.stop)
        clock2 = patch.object(backlog, 'iso_now', return_value=NOW)
        clock2.start(); self.addCleanup(clock2.stop)

    def test_new_discoveries_do_not_expand_snapshot(self):
        ctx = FakeContext(self.con)
        google._enqueue(ctx, google.JAPAN_PARTNER_URL)
        self.con.commit()
        state = backlog.snapshot(self.con, self.path)
        backlog.install_targets(self.con, state)
        backlog.collect_batch(ctx)
        self.assertEqual(ctx.calls, [google.JAPAN_PARTNER_URL])
        self.assertEqual(backlog.counts(self.con), {'total': 1, 'collected': 1, 'failed': 0, 'pending': 0})
        self.assertIsNotNone(self.con.execute("SELECT 1 FROM source_records WHERE record_key='asset/dgGNiC9LTF9F8A'").fetchone())
        self.assertEqual(backlog.snapshot(self.con, self.path)['keys'], state['keys'])
        self.assertNotIn(WORK_URL, ctx.calls)

    def test_resume_skips_success_and_leaves_retry_schedule(self):
        from artrend_mag.http import FetchError
        second = google.BASE + '/partner/second'
        ctx = FakeContext(self.con, {second: FetchError('temporary failure')})
        google._enqueue(ctx, google.JAPAN_PARTNER_URL)
        google._enqueue(ctx, second)
        self.con.commit()
        backlog.install_targets(self.con, backlog.snapshot(self.con, self.path))
        backlog.collect_batch(ctx)
        self.assertEqual(backlog.counts(self.con), {'total': 2, 'collected': 1, 'failed': 1, 'pending': 0})
        retry = FakeContext(self.con)
        backlog.collect_batch(retry)
        self.assertEqual(retry.calls, [])
        row = self.con.execute("SELECT status,next_check_at,attempts FROM source_records WHERE record_key='partner/second'").fetchone()
        self.assertEqual(row['status'], 'failed')
        self.assertGreater(row['next_check_at'], NOW)
        self.assertEqual(row['attempts'], 1)

    def test_manual_batch_bound_does_not_change_automatic_daily_limits(self):
        ctx = FakeContext(self.con)
        for i in range(3):
            url = google.BASE + f'/partner/test-{i}'
            google._enqueue(ctx, url)
            ctx.responses[url] = _institution(works=False)
        self.con.commit()
        backlog.install_targets(self.con, backlog.snapshot(self.con, self.path))
        day_limit = google.MAX_DETAILS_PER_DAY
        with patch.object(backlog, 'BATCH_SIZE', 2):
            backlog.collect_batch(ctx)
        self.assertEqual(len(ctx.calls), 2)
        self.assertEqual(backlog.counts(self.con)['pending'], 1)
        self.assertEqual(google.MAX_DETAILS_PER_DAY, day_limit)
