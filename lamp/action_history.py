from dataclasses import dataclass


@dataclass(frozen=True)
class ActionIntent:
    session: str
    fixture: str
    seq: int
    source: str
    action: str
    delta: int


def ensure_action_schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS action_intents (
        session TEXT NOT NULL,
        seq INTEGER NOT NULL,
        delta TEXT NOT NULL,
        PRIMARY KEY (session, seq),
        FOREIGN KEY (session, seq) REFERENCES emissions(session, seq)
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS withdrawals (
        session TEXT NOT NULL,
        seq INTEGER NOT NULL,
        target_seq INTEGER NOT NULL,
        PRIMARY KEY (session, seq),
        FOREIGN KEY (session, seq) REFERENCES emissions(session, seq),
        FOREIGN KEY (session, target_seq) REFERENCES action_intents(session, seq)
    )''')
    db.execute('''CREATE INDEX IF NOT EXISTS withdrawals_by_target
                  ON withdrawals (session, target_seq)''')


def record_intent(db, emission, delta):
    db.execute('INSERT INTO action_intents VALUES (?, ?, ?)',
               (emission.session, emission.seq, str(delta)))


def _intent(row):
    values = dict(row)
    values['delta'] = int(values['delta'])
    return ActionIntent(**values)


def find_intent(db, session, source, action):
    row = db.execute('''SELECT e.session, e.fixture, e.seq, e.source, e.action, i.delta
                        FROM emissions AS e JOIN action_intents AS i USING (session, seq)
                        WHERE e.session = ? AND e.source = ? AND e.action = ?''',
                     (session, source, action)).fetchone()
    return _intent(row) if row is not None else None


def record_withdrawal(db, emission, target):
    db.execute('INSERT INTO withdrawals VALUES (?, ?, ?)',
               (emission.session, emission.seq, target.seq))


def list_effective_intents(db, session, fixture, *, excluding):
    rows = db.execute('''SELECT e.session, e.fixture, e.seq, e.source, e.action, i.delta
                         FROM emissions AS e JOIN action_intents AS i USING (session, seq)
                         WHERE e.session = ? AND e.fixture = ? AND e.seq <> ?
                           AND NOT EXISTS (SELECT 1 FROM withdrawals AS w
                                           WHERE w.session = i.session AND w.target_seq = i.seq)
                         ORDER BY e.seq''', (session, fixture, excluding))
    return [_intent(row) for row in rows]
