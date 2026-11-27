"""Continuation rounds at the lamp: inherited increments bound to a sealed source report."""
from dataclasses import dataclass

from lamp.levels import advance_level
from service_support import Problem


@dataclass(frozen=True)
class InheritedAction:
    ordinal: int
    fixture: str
    source_seq: int
    source_action: str
    delta: int
    desk: bool


def ensure_continuation_schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS continuation_rounds (
        session TEXT PRIMARY KEY,
        report TEXT NOT NULL,
        source_session TEXT NOT NULL,
        source_seq INTEGER NOT NULL CHECK (source_seq > 0)
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS continuation_scene (
        session TEXT NOT NULL,
        fixture TEXT NOT NULL,
        initial INTEGER NOT NULL CHECK (initial BETWEEN 0 AND 100),
        PRIMARY KEY (session, fixture),
        FOREIGN KEY (session, fixture) REFERENCES lamp_bindings(session, fixture)
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS continuation_actions (
        session TEXT NOT NULL,
        ordinal INTEGER NOT NULL CHECK (ordinal > 0),
        fixture TEXT NOT NULL,
        source_seq INTEGER NOT NULL,
        source_action TEXT NOT NULL,
        delta INTEGER NOT NULL,
        desk INTEGER NOT NULL CHECK (desk IN (0, 1)),
        PRIMARY KEY (session, ordinal)
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS continuation_withdrawals (
        session TEXT NOT NULL,
        seq INTEGER NOT NULL,
        ordinal INTEGER NOT NULL,
        PRIMARY KEY (session, seq, ordinal),
        FOREIGN KEY (session, seq) REFERENCES emissions(session, seq)
    )''')


def read_round(db, session):
    return db.execute('SELECT report, source_session, source_seq FROM continuation_rounds '
                      'WHERE session = ?', (session,)).fetchone()


def source_plan(db, source_session, chosen_seq):
    """The original scene level and live increments of a sealed source round at ``chosen_seq``."""
    scene = {row['fixture']: row['initial'] for row in db.execute(
        'SELECT fixture, initial FROM lamp_bindings WHERE session = ? ORDER BY fixture',
        (source_session,))}
    withdrawn = {row['target_seq'] for row in db.execute(
        'SELECT target_seq FROM withdrawals WHERE session = ? AND seq <= ?',
        (source_session, chosen_seq))}
    actions = []
    for fixture in sorted(scene):
        rows = db.execute('''SELECT e.seq, e.action, e.source, i.delta
                             FROM emissions AS e JOIN action_intents AS i USING (session, seq)
                             WHERE e.session = ? AND e.fixture = ? AND e.kind = 'adjust'
                               AND e.seq <= ?
                             ORDER BY e.seq''', (source_session, fixture, chosen_seq))
        for row in rows:
            if row['seq'] in withdrawn:
                continue
            actions.append((fixture, row['seq'], row['action'], int(row['delta']),
                            row['source'] == 'desk'))
    return scene, actions


def chosen_levels(db, source_session, chosen_seq):
    """Each fixture's actual displayed level at the last emission at or before ``chosen_seq``."""
    levels = {}
    for row in db.execute('SELECT fixture FROM lamp_bindings WHERE session = ? ORDER BY fixture',
                          (source_session,)):
        last = db.execute('''SELECT level FROM emissions WHERE session = ? AND fixture = ?
                             AND seq <= ? ORDER BY seq DESC LIMIT 1''',
                          (source_session, row['fixture'], chosen_seq)).fetchone()
        if last is None:
            raise Problem(409, 'report_not_sealed')
        levels[row['fixture']] = last['level']
    return levels


def record_round(db, session, report, source_session, chosen_seq, scene, actions):
    db.execute('INSERT INTO continuation_rounds VALUES (?, ?, ?, ?)',
               (session, report, source_session, chosen_seq))
    for fixture, initial in scene.items():
        db.execute('INSERT INTO continuation_scene VALUES (?, ?, ?)',
                   (session, fixture, initial))
    for ordinal, (fixture, source_seq, source_action, delta, desk) in enumerate(actions, 1):
        db.execute('INSERT INTO continuation_actions VALUES (?, ?, ?, ?, ?, ?, ?)',
                   (session, ordinal, fixture, source_seq, source_action, delta,
                    1 if desk else 0))


def _inherited(db, session, fixture=None):
    sql = ('SELECT ordinal, fixture, source_seq, source_action, delta, desk '
           'FROM continuation_actions WHERE session = ?')
    arguments = [session]
    if fixture is not None:
        sql += ' AND fixture = ?'
        arguments.append(fixture)
    sql += ' ORDER BY ordinal'
    return [InheritedAction(row['ordinal'], row['fixture'], row['source_seq'],
                            row['source_action'], row['delta'], bool(row['desk']))
            for row in db.execute(sql, arguments)]


def _withdrawn_ordinals(db, session):
    return {row['ordinal'] for row in db.execute(
        'SELECT ordinal FROM continuation_withdrawals WHERE session = ?', (session,))}


def _new_round_intents(db, session, fixture, *, excluding=None):
    rows = db.execute('''SELECT i.seq, i.delta FROM emissions AS e
                         JOIN action_intents AS i USING (session, seq)
                         WHERE e.session = ? AND e.fixture = ?
                           AND NOT EXISTS (SELECT 1 FROM withdrawals AS w
                                           WHERE w.session = i.session AND w.target_seq = i.seq)
                         ORDER BY e.seq''', (session, fixture))
    return [(row['seq'], int(row['delta'])) for row in rows if row['seq'] != excluding]


def replay(db, session, fixture, *, exclude_ordinal=None, exclude_seq=None):
    """Replay from the original scene level over live inherited then live new-round increments."""
    scene = db.execute('SELECT initial FROM continuation_scene WHERE session = ? AND fixture = ?',
                       (session, fixture)).fetchone()
    if scene is None:
        raise Problem(404, 'unknown_inheritance')
    dropped = _withdrawn_ordinals(db, session)
    value = scene['initial']
    for action in _inherited(db, session, fixture):
        if action.ordinal in dropped or action.ordinal == exclude_ordinal:
            continue
        value = advance_level(value, action.delta)
    for _, delta in _new_round_intents(db, session, fixture, excluding=exclude_seq):
        value = advance_level(value, delta)
    return value


def withdrawable(db, session, fixture, action, report):
    """The inherited desk action a continuation withdrawal may name, or None."""
    found = read_round(db, session)
    if found is None or found['report'] != report:
        return None
    for inherited in _inherited(db, session, fixture):
        if inherited.desk and inherited.source_action == action:
            return inherited
    return None


def record_withdrawal(db, session, seq, ordinal):
    db.execute('INSERT INTO continuation_withdrawals VALUES (?, ?, ?)', (session, seq, ordinal))
