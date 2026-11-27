from dataclasses import asdict

from lamp.action_history import (
    ensure_action_schema,
    find_intent,
    list_effective_intents,
    record_intent,
    record_withdrawal,
)
from lamp.emissions import (
    append_emission,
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


def _session(db, session):
    return db.execute('SELECT edition, cutoff FROM lamp_sessions WHERE session = ?',
                      (session,)).fetchone()


def initialize_session(path, session, edition, levels):
    if not levels or any(not fixture.strip() or not valid_level(level)
                         for fixture, level in levels.items()):
        raise Problem(400, 'invalid_initial_bindings')
    with database(path, write=True) as db:
        existing = _session(db, session)
        if existing is None:
            db.execute('INSERT INTO lamp_sessions (session, edition) VALUES (?, ?)',
                       (session, edition))
            for fixture, initial in sorted(levels.items()):
                db.execute('INSERT INTO lamp_bindings VALUES (?, ?, ?)',
                           (session, fixture, initial))
                append_emission(db, session, fixture, 'initial', 'initial', fixture, initial)
        else:
            rows = db.execute('SELECT fixture, initial FROM lamp_bindings WHERE session = ?',
                              (session,))
            saved = {row['fixture']: row['initial'] for row in rows}
            if existing['edition'] != edition or saved != levels:
                raise Problem(409, 'initialization_conflict')
        initial = [asdict(row) for row in read_initial_emissions(db, session)]
    return {'session': session, 'edition': edition, 'initial': initial}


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
    result = asdict(emission)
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
    if result[parameter[0]] != parameter[1]:
        raise Problem(409, 'request_conflict')
    return result


def _refusal(db, session, action):
    return db.execute('SELECT fixture, target FROM target_refusals WHERE session = ? AND action = ?',
                      (session, action)).fetchone()


def apply_delta(path, session, fixture, source, action, delta):
    with database(path, write=True) as db:
        prior = _repeat(db, session, fixture, source, action, 'adjust', ('delta', delta))
        if prior is not None:
            return prior
        if source == 'desk' and _refusal(db, session, action) is not None:
            raise Problem(409, 'request_conflict')
        _active_binding(db, session, fixture)
        current = read_current(db, session, fixture)
        level = advance_level(current.level, delta)
        emitted = append_emission(db, session, fixture, source, 'adjust', action, level)
        record_intent(db, emitted, delta)
        return {**asdict(emitted), 'delta': delta}


def _apply_withdrawal(db, session, fixture, action, target_action):
    prior = _repeat(db, session, fixture, 'desk', action, 'withdraw', ('target', target_action))
    if prior is not None:
        return prior
    refusal = _refusal(db, session, action)
    if refusal is not None:
        if (refusal['fixture'], refusal['target']) != (fixture, target_action):
            raise Problem(409, 'request_conflict')
        return None
    initial = _active_binding(db, session, fixture)
    target = find_intent(db, session, 'desk', target_action)
    if target is None or target.fixture != fixture:
        db.execute('INSERT INTO target_refusals VALUES (?, ?, ?, ?)',
                   (session, action, fixture, target_action))
        return None
    remaining = list_effective_intents(db, session, fixture, excluding=target.seq)
    level = replay_levels(initial, (intent.delta for intent in remaining))
    emitted = append_emission(db, session, fixture, 'desk', 'withdraw', action, level,
                              target=target_action)
    record_withdrawal(db, emitted, target)
    return asdict(emitted)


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
    with database(path, write=True) as db:
        result = _apply_withdrawal(db, session, fixture, action, target)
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
    return {'session': session, 'cutoff': cutoff, 'emissions': [asdict(row) for row in rows]}
