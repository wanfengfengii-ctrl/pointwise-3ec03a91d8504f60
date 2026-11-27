from lamp.action_history import (
    ensure_action_schema,
    find_intent,
    list_effective_intents,
    record_intent,
    record_withdrawal,
)
from lamp.continuation import (
    chosen_levels,
    ensure_continuation_schema,
    read_round,
    record_round,
    record_withdrawal as record_continuation_withdrawal,
    replay as replay_continuation,
    source_plan,
    withdrawable,
)
from lamp.emissions import (
    append_emission,
    emission_fact,
    ensure_emission_schema,
    last_sequence,
    read_current,
    read_emissions_through,
    read_first_emission,
    read_initial_emissions,
)
from lamp.levels import advance_level, replay_levels
from service_support import Problem, database, integer_field, text_field, valid_level


def initialize_execution_store(path):
    with database(path, write=True) as db:
        db.execute('''CREATE TABLE IF NOT EXISTS lamp_sessions (
            session TEXT PRIMARY KEY,
            edition TEXT NOT NULL,
            cutoff INTEGER
        )''')
        db.execute('''CREATE TABLE IF NOT EXISTS lamp_bindings (
            session TEXT NOT NULL REFERENCES lamp_sessions(session),
            fixture TEXT NOT NULL,
            initial INTEGER NOT NULL CHECK (initial BETWEEN 0 AND 100),
            PRIMARY KEY (session, fixture)
        )''')
        db.execute('''CREATE TABLE IF NOT EXISTS target_refusals (
            session TEXT NOT NULL,
            action TEXT NOT NULL,
            fixture TEXT NOT NULL,
            target TEXT NOT NULL,
            PRIMARY KEY (session, action),
            FOREIGN KEY (session, fixture) REFERENCES lamp_bindings(session, fixture)
        )''')
        ensure_emission_schema(db)
        ensure_action_schema(db)
        ensure_continuation_schema(db)


def _session(db, session):
    return db.execute('SELECT edition, cutoff FROM lamp_sessions WHERE session = ?',
                      (session,)).fetchone()


def _start_session(db, session, edition, levels, ordinal_start):
    """Insert a round with its initial emissions; return the next free emission ordinal."""
    db.execute('INSERT INTO lamp_sessions (session, edition) VALUES (?, ?)', (session, edition))
    ordinal = ordinal_start
    for fixture, initial in sorted(levels.items()):
        db.execute('INSERT INTO lamp_bindings VALUES (?, ?, ?)', (session, fixture, initial))
        append_emission(db, session, fixture, 'initial', 'initial', fixture, initial,
                        ordinal=ordinal)
        ordinal += 1
    return ordinal


def _initial_facts(db, session):
    return [emission_fact(row) for row in read_initial_emissions(db, session)]


def initialize_session(path, session, edition, levels):
    if not levels or any(not fixture.strip() or not valid_level(level)
                         for fixture, level in levels.items()):
        raise Problem(400, 'invalid_initial_bindings')
    with database(path, write=True) as db:
        existing = _session(db, session)
        if existing is None:
            _start_session(db, session, edition, levels, 1)
        else:
            saved = {row['fixture']: row['initial'] for row in db.execute(
                'SELECT fixture, initial FROM lamp_bindings WHERE session = ?', (session,))}
            if existing['edition'] != edition or saved != levels:
                raise Problem(409, 'initialization_conflict')
        initial = _initial_facts(db, session)
    return {'session': session, 'edition': edition, 'initial': initial}


def read_opening(path, session, report):
    """Describe a sealed ordinary round an opening may continue."""
    with database(path) as db:
        state = _session(db, session)
        if state is None or state['cutoff'] is None:
            raise Problem(404, 'unknown_source')
        if read_round(db, session) is not None:
            raise Problem(404, 'unknown_source')
        row = db.execute('''SELECT MAX(seq) FROM emissions
                            WHERE session = ? AND kind = 'initial' ''',
                         (session,)).fetchone()
        origin = row[0]
        if origin is None:
            raise Problem(404, 'unknown_source')
        fixtures = db.execute(
            "SELECT COUNT(*) FROM emissions WHERE session = ? AND kind = 'initial'",
            (session,)).fetchone()[0]
    return {'session': session, 'report': report, 'origin': origin,
            'cutoff': state['cutoff'], 'fixtures': fixtures}


def inherit_opening(path, session, report, source_session, chosen_seq, cutoff, fixtures):
    """Start a continuation round at the source level of the selected point."""
    with database(path, write=True) as db:
        state = _session(db, source_session)
        if state is None or state['cutoff'] != cutoff:
            raise Problem(409, 'report_not_sealed')
        if chosen_seq < 1 or chosen_seq > cutoff:
            raise Problem(400, 'seq_out_of_range')
        scene, actions = source_plan(db, source_session, chosen_seq)
        levels = chosen_levels(db, source_session, chosen_seq)
        if len(levels) != fixtures:
            raise Problem(409, 'initialization_conflict')
        existing = _session(db, session)
        if existing is not None:
            saved = read_round(db, session)
            actual = {row.fixture: row.level
                      for row in read_initial_emissions(db, session)}
            if (existing['edition'] != report or saved is None
                    or saved['source_session'] != source_session
                    or saved['source_seq'] != chosen_seq or actual != levels):
                raise Problem(409, 'initialization_conflict')
            return {'session': session, 'report': report, 'initial': _initial_facts(db, session)}
        _start_session(db, session, report, levels, 1)
        record_round(db, session, report, source_session, chosen_seq, scene, actions)
        initial = _initial_facts(db, session)
    return {'session': session, 'report': report, 'initial': initial}


def _active_binding(db, session, fixture):
    state = _session(db, session)
    if state is None:
        raise Problem(404, 'unknown_session')
    if state['cutoff'] is not None:
        raise Problem(409, 'session_closed')
    row = db.execute('SELECT initial FROM lamp_bindings WHERE session = ? AND fixture = ?',
                     (session, fixture)).fetchone()
    if row is None:
        raise Problem(404, 'unknown_binding')
    return row['initial']


def _receipt(db, emission):
    result = emission_fact(emission)
    if emission.kind == 'adjust':
        intent = find_intent(db, emission.session, emission.source, emission.action)
        if intent is None:
            raise Problem(503, 'intent_unavailable')
        result['delta'] = intent.delta
    return result


def read_execution_receipt(db, session, source, action):
    emission = read_first_emission(db, session, source, action)
    if emission is None:
        raise Problem(404, 'unknown_emission')
    return _receipt(db, emission)


def _repeat(db, session, fixture, source, action, kind, parameter):
    emission = read_first_emission(db, session, source, action)
    if emission is None:
        return None
    if (emission.fixture, emission.kind) != (fixture, kind):
        raise Problem(409, 'request_conflict')
    result = _receipt(db, emission)
    for key, value in parameter:
        if result.get(key) != value:
            raise Problem(409, 'request_conflict')
    return result


def _refusal(db, session, action):
    return db.execute('SELECT fixture, target FROM target_refusals WHERE session = ? AND action = ?',
                      (session, action)).fetchone()


def _replay_fixture(db, session, fixture, *, exclude_ordinal=None, exclude_seq=None):
    """Recalculate one fixture from the round's scene level over its live increments."""
    if read_round(db, session) is not None:
        return replay_continuation(db, session, fixture, exclude_ordinal=exclude_ordinal,
                                   exclude_seq=exclude_seq)
    initial = _active_binding(db, session, fixture)
    remaining = list_effective_intents(db, session, fixture,
                                       excluding=-1 if exclude_seq is None else exclude_seq)
    return replay_levels(initial, (intent.delta for intent in remaining))


def apply_delta(path, session, fixture, source, action, delta):
    with database(path, write=True) as db:
        prior = _repeat(db, session, fixture, source, action, 'adjust', (('delta', delta),))
        if prior is not None:
            return prior
        if source == 'desk' and _refusal(db, session, action) is not None:
            raise Problem(409, 'request_conflict')
        _active_binding(db, session, fixture)
        current = read_current(db, session, fixture)
        level = advance_level(current.level, delta)
        emitted = append_emission(db, session, fixture, source, 'adjust', action, level)
        record_intent(db, emitted, delta)
        return {**emission_fact(emitted), 'delta': delta}


def _apply_withdrawal(db, session, fixture, action, target_action):
    prior = _repeat(db, session, fixture, 'desk', action, 'withdraw',
                    (('target', target_action), ('target_report', None)))
    if prior is not None:
        return prior
    refusal = _refusal(db, session, action)
    if refusal is not None:
        if (refusal['fixture'], refusal['target']) != (fixture, target_action):
            raise Problem(409, 'request_conflict')
        return None
    _active_binding(db, session, fixture)
    target = find_intent(db, session, 'desk', target_action)
    if target is None or target.fixture != fixture:
        db.execute('INSERT INTO target_refusals VALUES (?, ?, ?, ?)',
                   (session, action, fixture, target_action))
        return None
    level = _replay_fixture(db, session, fixture, exclude_seq=target.seq)
    emitted = append_emission(db, session, fixture, 'desk', 'withdraw', action, level,
                              target=target_action)
    record_withdrawal(db, emitted, target)
    return emission_fact(emitted)


def _apply_inherited_withdrawal(db, session, fixture, action, target_action, target_report):
    prior = _repeat(db, session, fixture, 'desk', action, 'withdraw',
                    (('target', target_action), ('target_report', target_report)))
    if prior is not None:
        return prior
    refusal = _refusal(db, session, action)
    if refusal is not None:
        if (refusal['fixture'], refusal['target']) != (fixture, target_action):
            raise Problem(409, 'request_conflict')
        return None
    _active_binding(db, session, fixture)
    inherited = withdrawable(db, session, fixture, target_action, target_report)
    if inherited is None:
        db.execute('INSERT INTO target_refusals VALUES (?, ?, ?, ?)',
                   (session, action, fixture, target_action))
        return None
    level = _replay_fixture(db, session, fixture, exclude_ordinal=inherited.ordinal)
    emitted = append_emission(db, session, fixture, 'desk', 'withdraw', action, level,
                              target=target_action, target_report=target_report)
    record_continuation_withdrawal(db, session, emitted.seq, inherited.ordinal)
    return emission_fact(emitted)


def execute_desk_command(path, body):
    session = text_field(body, 'session')
    fixture = text_field(body, 'fixture')
    action = text_field(body, 'action')
    kind = text_field(body, 'kind')
    if kind == 'adjust':
        return apply_delta(path, session, fixture, 'desk', action, integer_field(body, 'delta'))
    if kind != 'withdraw':
        raise Problem(400, 'invalid_kind')
    target = text_field(body, 'target')
    target_report = body.get('target_report')
    if target_report is not None and (not isinstance(target_report, str)
                                      or not target_report.strip()):
        raise Problem(400, 'invalid_target_report')
    with database(path, write=True) as db:
        if target_report is None:
            result = _apply_withdrawal(db, session, fixture, action, target)
        else:
            result = _apply_inherited_withdrawal(db, session, fixture, action, target,
                                                 target_report)
    if result is None:
        raise Problem(404, 'unknown_target')
    return result


def seal_session(path, session):
    with database(path, write=True) as db:
        state = _session(db, session)
        if state is None:
            raise Problem(404, 'unknown_session')
        cutoff = state['cutoff']
        if cutoff is None:
            cutoff = last_sequence(db, session)
            db.execute('UPDATE lamp_sessions SET cutoff = ? WHERE session = ?', (cutoff, session))
    return {'session': session, 'cutoff': cutoff}


def read_sealed_cut(path, session, cutoff):
    with database(path) as db:
        state = _session(db, session)
        if state is None:
            raise Problem(404, 'unknown_session')
        if state['cutoff'] is None or state['cutoff'] != cutoff:
            raise Problem(409, 'cutoff_conflict')
        rows = read_emissions_through(db, session, cutoff)
    return {'session': session, 'cutoff': cutoff,
            'emissions': [emission_fact(row) for row in rows]}
