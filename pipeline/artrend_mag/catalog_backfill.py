"""Process an explicitly requested fixed Google catalog backlog, never a growing crawl.

Run with python -m artrend_mag.catalog_backfill. The fixed manifest is resumed
on rerun. Automatic daily limits remain unchanged; this user-requested batch
has its own finite manifest, normal robots rules and 3-second pacing.
"""
from __future__ import annotations

import json
import os

from pathlib import Path
from types import SimpleNamespace

from . import db, runner
from .config import WORK_ROOT, iso_now
from .http import Blocked
from .sources import google_arts as google

STATE_PATH = WORK_ROOT / 'work' / 'auto' / 'google_catalog_backfill.json'
ROOT = Path(__file__).resolve().parents[1]
BATCH_SIZE = 150


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding='utf-8')
    tmp.replace(path)


def snapshot(con, path=STATE_PATH):
    path = Path(path)
    if path.exists():
        state = json.loads(path.read_text(encoding='utf-8'))
        if state.get('source_id') != google.SOURCE_ID or not isinstance(state.get('keys'), list):
            raise ValueError('Invalid catalog backlog manifest')
        return state
    rows = con.execute(
        "SELECT record_key FROM source_records WHERE source_id=? "
        "AND kind IN ('institution','work','artist') AND checked_at IS NULL "
        "AND status='pending' AND next_check_at IS NOT NULL "
        "ORDER BY CASE kind WHEN 'work' THEN 0 WHEN 'artist' THEN 1 ELSE 2 END,priority,record_key",
        (google.SOURCE_ID,),
    ).fetchall()
    state = {'source_id': google.SOURCE_ID, 'created_at': iso_now(),
             'keys': [r[0] for r in rows], 'runs': [], 'status': 'ready'}
    atomic_json(path, state)
    return state


def install_targets(con, state):
    con.execute('CREATE TEMP TABLE IF NOT EXISTS catalog_backfill_targets (record_key TEXT PRIMARY KEY, ordinal INTEGER)')
    con.execute('DELETE FROM catalog_backfill_targets')
    con.executemany('INSERT INTO catalog_backfill_targets VALUES (?,?)',
                    [(key, i) for i, key in enumerate(state['keys'])])
    con.commit()


def counts(con):
    row = con.execute(
        "SELECT COUNT(*),COALESCE(SUM(r.checked_at IS NOT NULL),0),"
        "COALESCE(SUM(r.checked_at IS NULL AND r.status IN ('failed','blocked')),0),"
        "COALESCE(SUM(r.checked_at IS NULL AND r.status NOT IN ('failed','blocked')),0) "
        "FROM catalog_backfill_targets t JOIN source_records r ON r.record_key=t.record_key WHERE r.source_id=?",
        (google.SOURCE_ID,),
    ).fetchone()
    return dict(zip(('total', 'collected', 'failed', 'pending'), row))


def collect_batch(ctx):
    ctx.fetcher.api_policy_url = None
    ctx.fetcher.store_raw = False
    rows = ctx.con.execute(
        "SELECT r.* FROM source_records r JOIN catalog_backfill_targets t ON t.record_key=r.record_key "
        "WHERE r.source_id=? AND r.checked_at IS NULL AND r.next_check_at IS NOT NULL "
        "AND r.next_check_at<=? AND r.attempts<? ORDER BY t.ordinal LIMIT ?",
        (google.SOURCE_ID, iso_now(), google.MAX_ATTEMPTS, BATCH_SIZE),
    ).fetchall()
    failures = 0
    for row in rows:
        # _visit preserves facts, evidence, frontier and retry state. New links
        # discovered by a page never join catalog_backfill_targets.
        try:
            failures += not google._visit(ctx, row)
        except Blocked:
            # Respect site-wide robot/access blocks; never retry another batch
            # against that host after it refuses this run.
            raise
    if failures:
        ctx.note(f'{failures} target pages failed; stored retry schedule retained')
    ctx.note(f'Fixed backlog progress: {counts(ctx.con)}')


def publish(con):
    payload = google.catalog_payload(con)
    for path in (ROOT / 'outputs/web_data/catalog.json', ROOT / 'outputs/artrend-web/data/catalog.json'):
        atomic_json(path, payload)


def main():
    import fcntl

    lock_path = STATE_PATH.with_suffix('.lock')
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit('A fixed catalog backlog run is already active')
        lock.seek(0); lock.truncate(); lock.write(str(os.getpid())); lock.flush()
        con = db.connect()
        try:
            db.init_schema(con)
            runner.register_all(con, {google.SOURCE_ID: (google, google.SOURCES[0])})
            state = snapshot(con)
            install_targets(con, state)
            state.update(status='running', updated_at=iso_now())
            atomic_json(STATE_PATH, state)
            print('CATALOG_BACKLOG started ' + json.dumps(counts(con)), flush=True)
            module = SimpleNamespace(PARSER_VERSION=google.PARSER_VERSION + ';fixed-backlog-1', collect=collect_batch)
            while True:
                before = counts(con)
                if before['collected'] == before['total']:
                    state['status'] = 'complete'
                    break
                due = con.execute(
                    "SELECT COUNT(*) FROM source_records r JOIN catalog_backfill_targets t ON t.record_key=r.record_key "
                    "WHERE r.source_id=? AND r.checked_at IS NULL AND r.next_check_at<=? AND r.attempts<?",
                    (google.SOURCE_ID, iso_now(), google.MAX_ATTEMPTS),
                ).fetchone()[0]
                if not due:
                    state['status'] = 'needs_retry_or_review'
                    break
                run_id = runner.new_run_id('catalog_backfill')
                result = runner.run_source(con, run_id, 'incremental', google.SOURCE_ID, module, dict(google.SOURCES[0]))
                runner.write_manifest(run_id, {'fixed_backlog': str(STATE_PATH), 'result': result, 'progress': counts(con)})
                state['runs'].append(run_id)
                state.update(updated_at=iso_now(), progress=counts(con))
                publish(con)
                atomic_json(STATE_PATH, state)
                print('CATALOG_BACKLOG progress ' + json.dumps(state['progress']) + ' state=' + result['state'], flush=True)
                if result['state'] in ('blocked', 'error'):
                    state['status'] = 'needs_retry_or_review'
                    state['last_error'] = result.get('error')
                    break
                if counts(con) == before:
                    state['status'] = 'stalled'
                    break
            state.update(updated_at=iso_now(), progress=counts(con))
            publish(con)
            atomic_json(STATE_PATH, state)
            print('CATALOG_BACKLOG finished ' + json.dumps({'status': state['status'], **state['progress']}), flush=True)
        finally:
            con.close()


if __name__ == '__main__':
    main()
