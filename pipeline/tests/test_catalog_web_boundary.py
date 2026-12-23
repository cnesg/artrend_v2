import datetime as dt
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from artrend_mag import db, news_digest
from artrend_mag.web_export import Exporter


class CatalogIdentityBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(':memory:')
        db.init_schema(self.con)
        self.con.row_factory = sqlite3.Row
        self.addCleanup(self.con.close)
        self.asof = dt.date(2026, 11, 25)
        self.local_id = db.ensure_entity(
            self.con, entity_type='person', name='Shared Artist',
            namespace='src:existing', id_value='local', birth_year=1980)
        self.google_id = db.ensure_entity(
            self.con, entity_type='person', name='Shared Artist',
            namespace='src:google_arts_culture', id_value='google', birth_year=1990)
        db.upsert_source(self.con, 'boundary_source', name='Residency Source',
                         source_kind='residency', access_method='local')
        self.exporter = Exporter.__new__(Exporter)
        self.exporter.vb = SimpleNamespace(
            con=self.con, entities={}, venues={}, event_evidence={},
            sources={'boundary_source': dict(name='Residency Source', source_kind='residency')},
            ko_of=lambda *_: None, source_label=lambda article, bare=False: 'Residency Source')
        self.exporter.images = {}

    def add_event(self, key, *, entity_id=None, event_type='exhibition', role='artist',
                  start='2020-01-01', end=None, **fields):
        event_id = db.upsert_event(
            self.con, {}, source_id='boundary_source', source_event_key=key,
            event_type=event_type, title=fields.pop('title', key), parser_version='test',
            start_date=start, end_date=end, url=f'https://source.test/{key}', **fields)
        if role is not None:
            db.add_participant(self.con, event_id, entity_id or self.local_id, role,
                               'Shared Artist', None, 'structured_field')
        return event_id

    def add_work(self, key, entity_id):
        work_id = db.upsert_work(
            self.con, {}, id_namespace='test', id_value=key, source_id='boundary_source',
            artist_entity_id=entity_id, title=key, url=f'https://source.test/works/{key}')
        self.con.execute('UPDATE works SET first_seen_at=? WHERE work_id=?',
                         ('2020-01-01T00:00:00+09:00', work_id))
        db.add_image_rights(self.con, source_id='boundary_source', work_id=work_id,
                            image_url=f'https://source.test/images/{key}.jpg',
                            usage_status='public_domain_cc0', basis='test')
        return work_id

    def trend(self):
        self.exporter.vb.participants = {}
        for row in self.con.execute('SELECT * FROM event_participants'):
            self.exporter.vb.participants.setdefault(row['event_id'], []).append(dict(row))
        def artists(ev):
            return [(r['entity_id'], r['name_as_listed']) for r in self.con.execute(
                "SELECT * FROM event_participants WHERE event_id=? AND role IN ('artist', 'exhibitor')",
                (ev['event_id'],))]
        return SimpleNamespace(events=[dict(r) for r in self.con.execute('SELECT * FROM events')], E='KR', d=self.asof,
                               artists=artists, kind=lambda ev: 'museum', org=lambda ev: 'Residency Source')

    def story(self, entity_id):
        article = dict(article_id=entity_id or 'unresolved', title='Shared Artist residency announcement',
                       canonical_url=f'https://press.test/{entity_id or "unresolved"}',
                       source_id='boundary_source', published_at=self.asof.isoformat(), excerpt=None)
        return dict(lead=article, members=[article], names=[('Shared Artist', entity_id)] if entity_id else [],
                    outlets=['Residency Source'])

    def test_google_namesake_does_not_overwrite_existing_profile(self):
        result = self.exporter.artist_record(
            self.local_id, 'Shared Artist', dt.date(2026, 11, 25), set())
        self.assertEqual(result['profile'], '1980년생')

    def test_explicit_google_identity_can_be_read_without_name_guess(self):
        result = self.exporter.artist_record(
            self.google_id, '', dt.date(2026, 11, 25), set())
        self.assertEqual(result['profile'], '1990년생')

    def test_google_only_name_is_not_auto_matched(self):
        db.ensure_entity(self.con, entity_type='person', name='Google Only',
                         namespace='src:google_arts_culture', id_value='other', birth_year=1970)
        result = self.exporter.artist_record(None, 'Google Only', dt.date(2026, 11, 25), set())
        self.assertIsNone(result['profile'])

    def test_same_name_distinct_ids_do_not_merge_profile_career_works_or_residencies(self):
        other_id = db.ensure_entity(
            self.con, entity_type='person', name='Shared Artist',
            namespace='src:other', id_value='other', birth_year=1995, nationality_text='French')
        self.add_event('Own exhibition', start='2024-01-01')
        self.add_event('Namesake award', entity_id=other_id, event_type='award', role='winner', start='2025-01-01')
        self.add_event('Namesake residency', entity_id=other_id, event_type='residency', role='resident')
        self.add_work('own work', self.local_id)
        self.add_work('namesake work', other_id)
        result = self.exporter.artist_record(self.local_id, 'Shared Artist', self.asof, set())
        self.assertEqual(result['entity_id'], self.local_id)
        self.assertEqual(result['profile'], '1980년생')
        self.assertEqual([c['title'] for c in result['career']], ['Own exhibition'])
        self.assertIn('작품 1점', result['record'])
        self.assertNotIn('수상', result['record'])
        self.assertEqual(result['residencies'], [])

    def test_explicit_google_id_with_shared_name_does_not_import_existing_history(self):
        self.add_event('Existing history')
        self.add_event('Google history', entity_id=self.google_id, event_type='award', role='winner')
        result = self.exporter.artist_record(self.google_id, 'Shared Artist', self.asof, set())
        self.assertEqual(result['profile'], '1990년생')
        self.assertEqual([c['title'] for c in result['career']], ['Google history'])

    def test_unknown_explicit_id_does_not_fall_back_to_existing_name(self):
        self.add_event('Existing residency', event_type='residency', role='resident')
        result = self.exporter.artist_record('missing_id', 'Shared Artist', self.asof, set())
        self.assertIsNone(result['profile'])
        self.assertIsNone(result['record'])
        self.assertEqual(result['career'], [])
        self.assertEqual(result['residencies'], [])

    def test_unambiguous_name_fallback_excludes_google_and_non_person_namesakes(self):
        db.ensure_entity(self.con, entity_type='institution', name='Shared Artist',
                         namespace='src:institution', id_value='institution')
        own_event = self.add_event('Own residency', event_type='residency', role='resident')
        self.add_event('Google residency', entity_id=self.google_id, event_type='residency', role='resident')
        result = self.exporter.artist_record(None, 'Shared Artist', self.asof, set())
        self.assertEqual(result['entity_id'], self.local_id)
        self.assertEqual(result['profile'], '1980년생')
        self.assertEqual([r['event_id'] for r in result['residencies']], [own_event])

    def test_ambiguous_name_fallback_exports_no_identity_data(self):
        other_id = db.ensure_entity(self.con, entity_type='person', name='Shared Artist',
                                    namespace='src:other', id_value='other', birth_year=1970)
        for eid in (self.local_id, other_id):
            self.add_event(eid, entity_id=eid, start='2026-11-20', end='2026-12-01')
            self.add_event(f'{eid}-residency', entity_id=eid, event_type='residency', role='resident')
            self.add_work(eid, eid)
        result = self.exporter.artist_detail(
            dict(name='Shared Artist', entity_id=None), self.trend(),
            [self.story(self.local_id), self.story(other_id)], self.asof)
        self.assertIsNone(result['entity_id'])
        self.assertIsNone(result['profile'])
        self.assertIsNone(result['record'])
        for field in ('shows', 'press', 'works', 'career', 'residencies'):
            self.assertEqual(result[field], [])
        self.assertEqual(result['residencies_coverage']['total'], 0)

    def test_aliases_and_candidate_imports_do_not_establish_name_identity(self):
        db.add_alias(self.con, self.local_id, 'Alternate Artist', None, 'name', '', 'boundary_source', None)
        candidate = db.ensure_entity(
            self.con, entity_type='person', name='Candidate Artist', namespace='src:import',
            id_value='candidate', birth_year=1960, verification_status='candidate')
        for name in ('Alternate Artist', 'Candidate Artist'):
            with self.subTest(name=name):
                self.assertIsNone(self.exporter.artist_record(None, name, self.asof, set())['profile'])
        self.assertEqual(self.exporter.artist_record(candidate, 'Candidate Artist', self.asof, set())['profile'], '1960년생')

    def test_detail_relations_and_images_use_only_explicit_identity(self):
        other_id = db.ensure_entity(self.con, entity_type='person', name='Shared Artist',
                                    namespace='src:other', id_value='other')
        own_event = self.add_event('Own show', start='2026-11-20', end='2026-12-01')
        other_event = self.add_event('Namesake show', entity_id=other_id, start='2026-11-20', end='2026-12-01')
        self.add_work('own work', self.local_id)
        self.add_work('namesake work', other_id)
        self.exporter.images[other_event] = 'https://source.test/namesake.jpg'
        own_story = self.story(self.local_id)
        result = self.exporter.artist_detail(
            dict(name='Shared Artist', entity_id=self.local_id), self.trend(),
            [own_story, self.story(other_id), self.story(None)], self.asof)
        self.assertEqual([r['id'] for r in result['shows']], [own_event])
        self.assertEqual([r['title'] for r in result['works']], ['own work'])
        self.assertEqual([r['url'] for r in result['press']], [own_story['lead']['canonical_url']])
        self.assertEqual(result['image'], 'https://source.test/images/own work.jpg')
        self.assertEqual(result['residencies'], [])  # A residency headline is not participation.

    def test_dated_exhibition_award_and_acquisition_careers_are_preserved(self):
        self.add_event('Exhibition', start='2025-01-01')
        self.add_event('Award', event_type='award', role='winner', start='2023')
        self.add_event('Acquisition', event_type='acquisition', start='2021-03')
        self.add_event('Future exhibition', start='2027-01-01')
        self.add_event('Undated exhibition', start=None)
        result = self.exporter.artist_record(self.local_id, 'Shared Artist', self.asof, set())
        self.assertEqual([(r['year'], r['kind']) for r in result['career']],
                         [('2025', '전시'), ('2023', '수상'), ('2021', '소장')])

    def test_exhibition_candidate_keeps_unique_participant_id_despite_global_namesakes(self):
        db.ensure_entity(self.con, entity_type='person', name='Shared Artist',
                         namespace='src:other', id_value='other', birth_year=1970)
        event_id = self.add_event('Selected exhibition', start='2026-11-20', end='2026-12-01')
        tr = self.trend()
        event = next(ev for ev in tr.events if ev['event_id'] == event_id)
        selected = self.exporter.event_row(event, tr)
        result = self.exporter.artists(tr, dict(featured=[selected], opened=[], upcoming=[]), [], self.asof)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['entity_id'], self.local_id)
        self.assertEqual(result[0]['profile'], '1980년생')
        self.assertEqual([r['id'] for r in result[0]['shows']], [event_id])
        self.assertEqual(result[0]['selection']['basis'], 'editorial_exhibition')
        self.assertEqual(result[0]['selection']['exhibition_id'], event_id)
        self.assertNotIn('score', result[0]['selection'])

    def test_exhibition_candidate_with_two_same_name_participants_stays_unresolved(self):
        other_id = db.ensure_entity(self.con, entity_type='person', name='Shared Artist',
                                    namespace='src:other', id_value='other', birth_year=1970)
        event_id = self.add_event('Ambiguous exhibition', start='2026-11-20', end='2026-12-01')
        db.add_participant(self.con, event_id, other_id, 'artist', 'Shared Artist', None, 'structured_field')
        tr = self.trend()
        event = next(ev for ev in tr.events if ev['event_id'] == event_id)
        selected = self.exporter.event_row(event, tr)
        result = self.exporter.artists(tr, dict(featured=[selected], opened=[], upcoming=[]), [], self.asof)
        self.assertIsNone(result[0]['entity_id'])
        self.assertIsNone(result[0]['profile'])
        self.assertEqual(result[0]['shows'], [])
        self.assertEqual(result[0]['residencies'], [])

    def test_old_residency_survives_six_entry_career_limit_and_current_exclusions(self):
        residency = self.add_event('Old residency', event_type='residency', role='resident', start='2010')
        for year in range(2020, 2027):
            self.add_event(f'Exhibition {year}', start=f'{year}-01-01')
        result = self.exporter.artist_record(self.local_id, 'Shared Artist', self.asof, {residency})
        self.assertEqual(len(result['career']), 6)
        self.assertNotIn('레지던시', [r['kind'] for r in result['career']])
        self.assertEqual([r['event_id'] for r in result['residencies']], [residency])
        self.assertEqual(result['residencies_coverage']['total'], 1)

    def test_residency_history_requires_actual_artist_participation(self):
        expected = {
            self.add_event('Resident program', event_type='program', role='resident'),
            self.add_event('Resident selection', event_type='open_call_selection', role='resident'),
            self.add_event('Artist residency', event_type='residency', role='artist'),
            self.add_event('Exhibitor residency', event_type='residency', role='exhibitor'),
        }
        duplicate = self.add_event('Two roles', event_type='residency', role='artist')
        db.add_participant(self.con, duplicate, self.local_id, 'resident', 'Shared Artist', None, 'structured_field')
        expected.add(duplicate)
        for role in ('curator', 'organizer', 'nominee'):
            self.add_event(role, event_type='residency', role=role)
        self.add_event('Shared Artist residency notice', event_type='residency', role=None)
        self.add_event('Residency retrospective exhibition')
        self.add_event('Namesake residency', entity_id=self.google_id, event_type='residency', role='resident')
        result = self.exporter.artist_record(self.local_id, 'Shared Artist', self.asof, set())
        self.assertEqual({r['event_id'] for r in result['residencies']}, expected)
        self.assertEqual(len(result['residencies']), len(expected))
        self.assertEqual(next(r['role'] for r in result['residencies'] if r['event_id'] == duplicate), 'resident')

    def test_residency_chronology_preserves_partial_missing_and_ongoing_dates(self):
        same_day = self.add_event('Same day', event_type='residency', role='resident', start=self.asof.isoformat())
        dated = self.add_event('Dated', event_type='residency', role='resident', start='2026-03-20',
                               end='2026-06-01', start_precision='day', end_precision='day')
        month = self.add_event('Month', event_type='residency', role='resident', start='2026-03', start_precision='month')
        end_only = self.add_event('End only', event_type='residency', role='resident', start=None, end='2026-01-15')
        year = self.add_event('Year', event_type='residency', role='resident', start='2025', start_precision='year')
        ongoing = self.add_event('Ongoing', event_type='residency', role='resident', start='2020', end='2027')
        undated = self.add_event('Undated', event_type='residency', role='resident', start=None)
        self.add_event('Future start', event_type='residency', role='resident', start='2027')
        self.add_event('Future end only', event_type='residency', role='resident', start=None, end='2027')
        result = self.exporter.artist_record(self.local_id, 'Shared Artist', self.asof, set())
        rows = result['residencies']
        self.assertEqual([r['event_id'] for r in rows], [same_day, dated, month, end_only, year, ongoing, undated])
        self.assertEqual((rows[2]['start'], rows[2]['start_precision'], rows[2]['end']), ('2026-03', 'month', None))
        self.assertEqual((rows[3]['start'], rows[3]['end']), (None, '2026-01-15'))
        self.assertEqual((rows[4]['start'], rows[4]['start_precision']), ('2025', 'year'))
        self.assertEqual((rows[-1]['start'], rows[-1]['end']), (None, None))
        self.assertEqual(result['residencies_coverage']['total'], 7)
        self.assertEqual(result['residencies_coverage']['undated'], 1)

    def test_residency_exports_actual_venue_source_and_event_facts(self):
        organizer = db.ensure_entity(self.con, entity_type='institution', name='Residency Organizer',
                                     namespace='test', id_value='organizer')
        self.exporter.vb.entities[organizer] = dict(canonical_name='Residency Organizer')
        self.con.execute("INSERT INTO venues(venue_id,name) VALUES('studio', 'Actual Studio')")
        self.exporter.vb.venues['studio'] = dict(name='Actual Studio')
        title = 'Full residency title without the short career truncation ' * 2
        event_id = self.add_event('facts', event_type='residency', role='resident', title=title,
                                  start='2024-03', end='2024-06', start_precision='month', end_precision='month',
                                  country_code='GB', city='London', venue_id='studio', organizer_entity_id=organizer)
        organizer_only = self.add_event('organizer-only', event_type='residency', role='resident',
                                        start='2023', organizer_entity_id=organizer)
        no_venue = self.add_event('no-venue', event_type='residency', role='resident', start='2022')
        rows = self.exporter.artist_record(self.local_id, 'Shared Artist', self.asof, set())['residencies']
        self.assertEqual(rows[0], dict(
            event_id=event_id, title=title, type='residency', role='resident', start='2024-03', end='2024-06',
            start_precision='month', end_precision='month', country='GB', city='London', venue='Actual Studio',
            venue_basis='venue', url='https://source.test/facts', source_id='boundary_source',
            source='Residency Source', source_kind='residency'))
        self.assertEqual((rows[1]['event_id'], rows[1]['venue'], rows[1]['venue_basis']),
                         (organizer_only, 'Residency Organizer', 'organizer'))
        self.assertEqual((rows[2]['event_id'], rows[2]['venue'], rows[2]['venue_basis']), (no_venue, None, None))

    def test_residency_limit_reports_coverage_without_affecting_chronology(self):
        for year in range(1900, 2000):
            self.add_event(str(year), event_type='residency', role='resident', start=str(year))
        result = self.exporter.artist_record(self.local_id, 'Shared Artist', self.asof, set())
        self.assertFalse(result['residencies_coverage']['truncated'])
        self.add_event('2000', event_type='residency', role='resident', start='2000')
        result = self.exporter.artist_record(self.local_id, 'Shared Artist', self.asof, set())
        self.assertEqual(len(result['residencies']), 100)
        self.assertEqual((result['residencies'][0]['start'], result['residencies'][-1]['start']), ('2000', '1901'))
        self.assertEqual(result['residencies_coverage'], dict(
            asof=self.asof.isoformat(), total=101, returned=100, limit=100, truncated=True, undated=0,
            scope='stored_participant_relations_through_asof_including_undated', order='start_or_end_desc_undated_last'))


class StoryEvidenceBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.asof = dt.date(2026, 11, 25)
        self.exporter = Exporter.__new__(Exporter)
        self.exporter.asof = self.asof
        self.exporter.vb = SimpleNamespace(
            ko_of=lambda *_: None, source_label=lambda article, bare=False: article['source_id'])

    def story(self, key, *, title='중랑구 미술인초대전 개최', outlets=1, topic='exhibition', excerpt=None):
        members = [dict(article_id=f'{key}-{i}', source_id=f'outlet-{i}', title=title,
                        canonical_url=f'https://press.test/{key}/{i}', published_at=self.asof.isoformat(),
                        excerpt=excerpt or '중랑구가 미술인초대전을 연다고 밝혔다.', lang='ko')
                   for i in range(outlets)]
        return dict(lead=members[0], members=members, outlets=[m['source_id'] for m in members], names=[],
                    topic=topic, topic_label=news_digest.TOPICS[0][1] if topic == 'market' else '전시')

    def judgement(self, level, points):
        return dict(summary='미술관이 새 운영 계획을 발표했다.', why=[], so_what='변경된 운영 방침을 살펴볼 수 있다.',
                    level=level, points=points, hard=['structure'])

    def test_repeated_exposure_without_hard_evidence_stays_short(self):
        rows = self.exporter.story_rows([self.story('repeated', outlets=12)], self.asof, {})
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]['short'])
        self.assertEqual(rows[0]['level'], '짧은 소식')

    def test_buzz_hook_cannot_bypass_the_hard_evidence_guard(self):
        with patch('artrend_mag.buzz.analyse', return_value=dict(slots=['heat'])):
            rows = self.exporter.story_rows([self.story('hot', outlets=12)], self.asof, {})
        self.assertTrue(rows[0]['short'])
        self.assertEqual(rows[0]['level'], '짧은 소식')

    def test_evidence_tier_precedes_a_higher_reach_score(self):
        important, repeated = self.story('important'), self.story('repeated', outlets=128)
        judgements = [self.judgement('주요', 5), self.judgement('참고', 2)]
        with patch('artrend_mag.editorial.auto_judgement', side_effect=judgements), \
                patch('artrend_mag.buzz.analyse', return_value=None):
            rows = self.exporter.story_rows([important, repeated], self.asof, {})
        self.assertEqual([r['url'] for r in rows], [important['lead']['canonical_url'], repeated['lead']['canonical_url']])
        self.assertGreater(rows[1]['score'], rows[0]['score'])
        self.assertFalse(any(r['short'] for r in rows))

    def test_market_reach_has_no_reserved_main_news_seat(self):
        important, market = self.story('important'), self.story('market', outlets=3, topic='market')
        with patch('artrend_mag.web_export.TOP_STORIES', 1), \
                patch('artrend_mag.editorial.auto_judgement', side_effect=[self.judgement('주요', 5), self.judgement('참고', 2)]), \
                patch('artrend_mag.buzz.analyse', return_value=None):
            rows = self.exporter.story_rows([important, market], self.asof, {})
        self.assertEqual([r['url'] for r in rows], [important['lead']['canonical_url']])

    def test_eligible_evidence_is_not_skipped_by_an_initial_reach_pool_cap(self):
        stories = [self.story(f'weak-{i}') for i in range(4)] + [self.story('important')]
        judgements = [dict(self.judgement('짧은 소식', 1), hard=[]) for _ in range(4)] + [self.judgement('주요', 5)]
        with patch('artrend_mag.web_export.TOP_STORIES', 1), \
                patch('artrend_mag.editorial.auto_judgement', side_effect=judgements), \
                patch('artrend_mag.buzz.analyse', return_value=None):
            rows = self.exporter.story_rows(stories, self.asof, {})
        self.assertEqual(rows[0]['url'], stories[-1]['lead']['canonical_url'])
        self.assertFalse(rows[0]['short'])

    def test_reach_breaks_ties_only_within_the_same_evidence_tier(self):
        one, many = self.story('one'), self.story('many', outlets=8)
        with patch('artrend_mag.editorial.auto_judgement', side_effect=[self.judgement('참고', 2), self.judgement('참고', 2)]), \
                patch('artrend_mag.buzz.analyse', return_value=None):
            rows = self.exporter.story_rows([one, many], self.asof, {})
        self.assertEqual([r['url'] for r in rows], [many['lead']['canonical_url'], one['lead']['canonical_url']])

    def test_art_and_after_the_fact_guards_remain_in_force(self):
        stories = [self.story('unrelated', title='지역 축구 협회 운영 정책 변화', excerpt='지역 축구 협회가 운영 정책을 고쳤다.'),
                   self.story('finished', title='미술관 전시 성황리에 폐막')]
        with patch('artrend_mag.editorial.auto_judgement', side_effect=[self.judgement('주요', 5), self.judgement('주요', 5)]), \
                patch('artrend_mag.buzz.analyse', return_value=None):
            rows = self.exporter.story_rows(stories, self.asof, {})
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r['short'] for r in rows))

    def test_missing_readable_bullets_cannot_be_promoted(self):
        with patch('artrend_mag.editorial.auto_judgement', return_value=self.judgement('주요', 5)), \
                patch('artrend_mag.buzz.analyse', return_value=None), \
                patch('artrend_mag.web_export.bullets_of', return_value=[]):
            rows = self.exporter.story_rows([self.story('unreadable')], self.asof, {})
        self.assertTrue(rows[0]['short'])
