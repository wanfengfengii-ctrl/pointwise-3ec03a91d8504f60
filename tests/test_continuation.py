from concurrent.futures import ThreadPoolExecutor

from tests.support import Gate, RehearsalCase


class ContinuationCase(RehearsalCase):
    """Shared fixtures: one lamp, one edition, two sealed ordinary source rounds."""

    def setUp(self):
        super().setUp()
        self.post('/fixture', fixture='F1', label='前区灯')
        edition = self.make_edition({'F1': 80})
        self.edition = edition['edition']
        self.plus = self.source_round('source-plus', 10)
        self.zero = self.source_round('source-zero', 0)

    def source_round(self, session, local_delta):
        self.post('/open', session=session, edition=self.edition)
        ref = {'session': session, 'fixture': 'F1'}
        first = self.post('/adjust', **ref, action='A', delta=30)
        self.post('/local', onsite=True, **ref, action='L', delta=local_delta)
        self.post('/adjust', **ref, action='C', delta=-10)
        self.post('/withdraw', **ref, action='W', target='A')
        closed = self.post('/close', session=session)
        report = self.get('/report', report=closed['report'])
        self.assertEqual([(row['seq'], row['level']) for row in report['timeline']],
                         [(1, 80), (2, 100), (3, 100), (4, 90), (5, 70 + local_delta)])
        return {'session': session, 'report': report, 'first_A': first}

    def open_from(self, session, source, seq):
        return self.post('/open-from-report', session=session,
                         report=source['report']['report'], seq=seq)

    def withdraw_inherited(self, action, target, source, *, session, fixture='F1'):
        return self.post('/withdraw', session=session, fixture=fixture, action=action,
                         target=target, target_report=source['report']['report'])


class TestOpenFromReport(ContinuationCase):
    def test_open_at_selected_point(self):
        for source, session, expected in ((self.plus, 'next-plus', 90),
                                          (self.zero, 'next-zero', 90)):
            with self.subTest(source=source['session']):
                opened = self.open_from(session, source, 4)
                self.assertEqual(opened['session'], session)
                self.assertEqual(opened['edition'], self.edition)
                self.assertEqual(opened['report'], source['report']['report'])
                self.assertEqual(opened['seq'], 4)
                self.assertEqual(opened['initial'], [{
                    'session': session, 'fixture': 'F1', 'seq': 1, 'source': 'initial',
                    'kind': 'initial', 'action': 'F1', 'level': expected, 'target': None,
                }])
                self.assertEqual(self.current(session)['level'], expected)

    def test_last_emission_at_or_before_point_lights(self):
        opened = self.open_from('next', self.plus, 2)
        self.assertEqual(opened['initial'][0]['level'], 100)
        opened = self.open_from('next2', self.plus, self.plus['report']['cutoff'])
        self.assertEqual(opened['initial'][0]['level'], 80)

    def test_repeat_returns_first_opening(self):
        first = self.open_from('next', self.plus, 4)
        self.assertEqual(self.open_from('next', self.plus, 4), first)
        self.assertEqual(self.open_from('next', self.plus, 4), first)

    def test_switch_report_or_seq_conflicts(self):
        self.open_from('next', self.plus, 4)
        self.reject(409, 'session_edition_conflict',
                    self.open_from, 'next', self.zero, 4)
        self.reject(409, 'session_edition_conflict',
                    self.open_from, 'next', self.plus, 3)

    def test_unknown_and_invalid_sources(self):
        self.reject(404, 'unknown_report',
                    self.post, '/open-from-report', session='next', report='report-nope', seq=4)
        self.reject(400, 'invalid_seq',
                    self.post, '/open-from-report', session='next',
                    report=self.plus['report']['report'], seq='4')
        self.reject(400, 'invalid_seq',
                    self.post, '/open-from-report', session='next',
                    report=self.plus['report']['report'], seq=True)
        for seq in (0, 6):
            with self.subTest(seq=seq):
                self.reject(400, 'seq_out_of_range', self.open_from, 'next', self.plus, seq)

    def test_continuation_report_is_not_a_source(self):
        self.open_from('next', self.plus, 4)
        closed = self.post('/close', session='next')
        self.reject(400, 'continuation_source',
                    self.post, '/open-from-report', session='again',
                    report=closed['report'], seq=1)

    def test_cannot_mix_plain_and_continuation_opening(self):
        self.open_from('next', self.plus, 4)
        self.reject(409, 'session_edition_conflict',
                    self.post, '/open', session='next', edition=self.edition)
        self.reject(409, 'session_edition_conflict', self.open_from, 'source-plus',
                    self.plus, 4)
        self.prepare(30, session='plain')
        self.reject(409, 'session_edition_conflict', self.open_from, 'plain', self.plus, 4)

    def test_open_resumes_after_lost_confirmation(self):
        gate = self.relay.arm(Gate('/inherit', drop_reply=True))
        self.reject(503, 'opening_unconfirmed', self.open_from, 'next', self.plus, 4)
        self.assertTrue(gate.committed_reply.is_set())
        local = self.adjust('M', -5, session='next', onsite=True)
        self.assertEqual((local['level'], local['seq']), (85, 2))
        self.restart()
        opened = self.open_from('next', self.plus, 4)
        self.assertEqual(opened['initial'][0]['level'], 90)
        self.assertEqual((self.current('next')['level'], self.current('next')['seq']), (85, 2))

    def test_open_resumes_when_lamp_never_received(self):
        gate = self.relay.arm(Gate('/inherit', drop_before=True))
        self.reject(503, 'opening_unconfirmed', self.open_from, 'next', self.plus, 4)
        self.assertFalse(gate.committed_reply.is_set())
        self.reject(404, 'unknown_session', self.adjust, 'M', -5, session='next', onsite=True)
        self.restart()
        opened = self.open_from('next', self.plus, 4)
        self.assertEqual(opened['initial'][0]['level'], 90)
        adjusted = self.adjust('A', 5, session='next')
        self.assertEqual((adjusted['level'], adjusted['seq']), (95, 2))


class TestWithdrawInherited(ContinuationCase):
    def test_withdraw_inherited_from_both_sources(self):
        cases = ((self.plus, 'next-plus', 80), (self.zero, 'next-zero', 70))
        for source, session, expected in cases:
            with self.subTest(source=source['session']):
                self.open_from(session, source, 4)
                withdrawn = self.withdraw_inherited('drop-inherited', 'A', source,
                                                    session=session)
                self.assertEqual((withdrawn['level'], withdrawn['seq']), (expected, 2))
                self.assertEqual(withdrawn['target_report'], source['report']['report'])
                self.assertEqual(withdrawn['target'], 'A')
                self.assertEqual(self.current(session)['level'], expected)
                self.assertEqual(self.first('drop-inherited', session=session)['level'], expected)
                receipt = self.receipt('drop-inherited', session=session)
                self.assertEqual(receipt, {'status': 'applied', **withdrawn})

    def test_point_after_source_withdrawal_has_no_inherited_target(self):
        opened = self.open_from('next', self.plus, 5)
        self.assertEqual(opened['initial'][0]['level'], 80)
        self.reject(404, 'unknown_target',
                    self.withdraw_inherited, 'drop', 'A', self.plus, session='next')

    def test_inherited_action_belongs_to_source_round(self):
        self.open_from('next', self.plus, 4)
        self.reject(404, 'unknown_emission', self.first, 'A', session='next')
        self.reject(404, 'unknown_receipt', self.receipt, 'A', session='next')
        self.assertEqual(self.first('A', session='source-plus')['level'], 100)

    def test_plain_withdrawal_only_sees_new_round_actions(self):
        self.open_from('next', self.plus, 4)
        self.reject(404, 'unknown_target', self.withdraw, 'W', 'A', session='next')
        self.assertEqual(self.current('next')['level'], 90)

    def test_wrong_report_or_local_target_refused(self):
        self.open_from('next', self.plus, 4)
        self.reject(404, 'unknown_target',
                    self.post, '/withdraw', session='next', fixture='F1',
                    action='drop', target='A', target_report=self.zero['report']['report'])
        self.reject(404, 'unknown_target',
                    self.withdraw_inherited, 'drop2', 'L', self.plus, session='next')
        self.reject(404, 'unknown_target',
                    self.withdraw_inherited, 'drop3', 'C', self.zero, session='next')
        self.reject(404, 'unknown_target',
                    self.withdraw_inherited, 'drop4', 'missing', self.plus, session='next')
        self.assertEqual(self.current('next')['level'], 90)

    def test_changed_withdraw_parameters_conflict(self):
        self.open_from('next', self.plus, 4)
        first = self.withdraw_inherited('drop', 'A', self.plus, session='next')
        self.reject(409, 'request_conflict', self.post, '/withdraw', session='next',
                    fixture='F1', action='drop', target='A')
        self.reject(409, 'request_conflict', self.post, '/withdraw', session='next',
                    fixture='F1', action='drop', target='C',
                    target_report=self.plus['report']['report'])
        self.reject(409, 'request_conflict', self.post, '/withdraw', session='next',
                    fixture='F1', action='drop', target='A',
                    target_report=self.zero['report']['report'])
        self.assertEqual(self.receipt('drop', session='next'), {'status': 'applied', **first})

    def test_same_named_actions_withdraw_separately(self):
        self.open_from('next', self.plus, 4)
        adjusted = self.adjust('A', 5, session='next')
        self.assertEqual((adjusted['level'], adjusted['seq']), (95, 2))
        inherited = self.withdraw_inherited('drop-inherited', 'A', self.plus, session='next')
        self.assertEqual((inherited['level'], inherited['seq']), (85, 3))
        own = self.withdraw('drop-own', 'A', session='next')
        self.assertEqual((own['level'], own['seq']), (80, 4))
        self.assertEqual(self.receipt('A', session='source-plus')['level'], 100)
        self.assertEqual(self.receipt('A', session='source-plus')['seq'], 2)

    def test_same_target_excluded_once(self):
        self.open_from('next', self.plus, 4)
        first = self.withdraw_inherited('drop1', 'A', self.plus, session='next')
        again = self.withdraw_inherited('drop2', 'A', self.plus, session='next')
        self.assertEqual((first['level'], first['seq']), (80, 2))
        self.assertEqual((again['level'], again['seq']), (80, 3))
        self.assertEqual(self.current('next')['level'], 80)

    def test_withdraw_a_different_inherited_action(self):
        self.open_from('next', self.plus, 4)
        # Base 80, live inherited A(+30), L(+10), C(-10); dropping C keeps 80+30+10, clamped.
        dropped = self.withdraw_inherited('drop-c', 'C', self.plus, session='next')
        self.assertEqual(dropped['level'], 100)
        self.assertEqual(self.current('next')['level'], 100)
        # Dropping A afterwards replays 80 + L(+10): both removed increments stay removed.
        dropped_a = self.withdraw_inherited('drop-a', 'A', self.plus, session='next')
        self.assertEqual(dropped_a['level'], 90)
        self.assertEqual(self.current('next')['level'], 90)

    def test_inherited_actions_replayed_in_source_order(self):
        self.post('/fixture', fixture='F2', label='侧区灯')
        edition = self.make_edition({'F1': 80})
        self.post('/open', session='order', edition=edition['edition'])
        ref = {'session': 'order', 'fixture': 'F1'}
        for action, delta in (('A', -30), ('B', 20), ('C', 5)):
            self.post('/adjust', **ref, action=action, delta=delta)
        closed = self.post('/close', session='order')
        source = {'report': self.get('/report', report=closed['report'])}
        opened = self.open_from('next', source, 4)
        self.assertEqual(opened['initial'][0]['level'], 75)
        # Dropping B replays base 80 + A(-30) + C(+5).
        dropped = self.withdraw_inherited('drop-b', 'B', source, session='next')
        self.assertEqual(dropped['level'], 55)
        self.assertEqual(self.current('next')['level'], 55)

    def test_clamp_each_step(self):
        # Local +40 in source saturates from 80 to 100 before the desk increment is undone.
        self.post('/fixture', fixture='F2', label='侧区灯')
        extra = self.make_edition({'F1': 95, 'F2': 10})
        self.post('/open', session='sat', edition=extra['edition'])
        ref = {'session': 'sat', 'fixture': 'F1'}
        self.post('/adjust', **ref, action='A', delta=30)
        self.post('/local', onsite=True, **ref, action='L', delta=10)
        closed = self.post('/close', session='sat')
        source = {'report': self.get('/report', report=closed['report'])}
        opened = self.open_from('next', source, 4)
        self.assertEqual(opened['initial'][0]['level'], 100)
        withdrawn = self.withdraw_inherited('drop', 'A', source, session='next')
        self.assertEqual(withdrawn['level'], 100)

    def test_withdraw_resumes_after_lost_reply(self):
        self.open_from('next', self.plus, 4)
        gate = self.relay.arm(Gate('/command', matches={'action': 'drop'}, hold=True,
                                   drop_reply=True))
        with ThreadPoolExecutor(max_workers=1) as workers:
            future = workers.submit(self.withdraw_inherited, 'drop', 'A', self.plus,
                                    session='next')
            try:
                self.assertTrue(gate.entered.wait(8))
                local = self.adjust('M', -5, session='next', onsite=True)
                self.assertEqual((local['level'], local['seq']), (85, 2))
            finally:
                gate.release.set()
            pending = future.result(timeout=10)
        self.assertEqual(pending, {'status': 'pending', 'session': 'next', 'action': 'drop'})
        actual = self.first('drop', session='next')
        self.assertEqual(actual['level'], 75)
        self.assertEqual(actual['seq'], 3)
        self.assertEqual(actual['target_report'], self.plus['report']['report'])
        self.restart()
        replayed = self.withdraw_inherited('drop', 'A', self.plus, session='next')
        self.assertEqual(replayed, {'status': 'applied', **actual})
        self.assertEqual(self.receipt('drop', session='next'), replayed)

    def test_lost_reply_recovered_by_receipt(self):
        self.open_from('next', self.plus, 4)
        gate = self.relay.arm(Gate('/command', matches={'action': 'drop'}, drop_reply=True))
        self.assertEqual(self.withdraw_inherited('drop', 'A', self.plus,
                                                 session='next')['status'], 'pending')
        self.assertTrue(gate.committed_reply.is_set())
        self.adjust('J', 4, session='next', onsite=True)
        self.restart()
        receipt = self.receipt('drop', session='next')
        self.assertEqual((receipt['status'], receipt['level'], receipt['seq']),
                         ('applied', 80, 2))
        self.assertEqual(receipt['target_report'], self.plus['report']['report'])
        self.assertEqual((self.current('next')['level'], self.current('next')['seq']), (84, 3))
        self.assertEqual(self.withdraw_inherited('drop', 'A', self.plus, session='next'), receipt)


class TestContinuationReport(ContinuationCase):
    def test_new_round_report_and_original_preserved(self):
        self.open_from('next', self.plus, 4)
        self.adjust('A', 5, session='next')
        self.withdraw_inherited('drop-inherited', 'A', self.plus, session='next')
        self.withdraw('drop-own', 'A', session='next')
        closed = self.post('/close', session='next')
        report = self.get('/report', report=closed['report'])
        self.assertEqual([(row['seq'], row['action'], row['level']) for row in report['timeline']],
                         [(1, 'F1', 90), (2, 'A', 95), (3, 'drop-inherited', 85),
                          (4, 'drop-own', 80)])
        inherited = report['timeline'][2]
        self.assertEqual(inherited['target_report'], self.plus['report']['report'])
        self.assertNotIn('target_report', report['timeline'][3])
        sources = {row['action']: row for row in report['sources']}
        self.assertEqual(sources['drop-inherited']['target_report'],
                         self.plus['report']['report'])
        self.assertNotIn('target_report', sources['drop-own'])
        original = self.get('/report', report=self.plus['report']['report'])
        self.assertEqual([row['level'] for row in original['timeline']], [80, 100, 100, 90, 80])
        self.assertEqual(self.receipt('A', session='source-plus'), self.plus['first_A'])

    def test_continue_again_from_the_same_round(self):
        self.open_from('next', self.plus, 4)
        other = self.open_from('next2', self.plus, 4)
        self.assertEqual(other['initial'][0]['level'], 90)
        self.assertEqual(self.receipt('A', session='source-plus')['level'], 100)


class TestContinuationAcrossFixtures(ContinuationCase):
    def test_each_fixture_inherits_its_own_actions(self):
        self.post('/fixture', fixture='F2', label='侧区灯')
        edition = self.make_edition({'F1': 80, 'F2': 20})
        self.post('/open', session='wide', edition=edition['edition'])
        self.post('/adjust', session='wide', fixture='F1', action='A', delta=30)
        self.post('/adjust', session='wide', fixture='F2', action='B', delta=-5)
        closed = self.post('/close', session='wide')
        source = {'report': self.get('/report', report=closed['report'])}
        opened = self.open_from('next', source, 4)
        self.assertEqual([(row['fixture'], row['level']) for row in opened['initial']],
                         [('F1', 100), ('F2', 15)])
        dropped = self.withdraw_inherited('drop', 'A', source, session='next')
        self.assertEqual(dropped['level'], 80)
        self.assertEqual(self.current('next', 'F2')['level'], 15)
        self.assertEqual(self.current('next')['level'], 80)
