from dataclasses import dataclass

from service_support import Problem


@dataclass(frozen=True)
class Session:
    session: str
    edition: str
    state: str


@dataclass(frozen=True)
class SessionOrigin:
    report: str
    seq: int
    source_session: str


def ensure_session_schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS sessions (
        session TEXT PRIMARY KEY,
        edition TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('opening', 'open', 'closing', 'closed'))
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS session_origins (
        session TEXT PRIMARY KEY REFERENCES sessions(session),
        report TEXT NOT NULL,
        seq INTEGER NOT NULL CHECK (seq > 0),
        source_session TEXT NOT NULL
    )''')


def read_session(db, session):
    row = db.execute('SELECT session, edition, state FROM sessions WHERE session = ?',
                     (session,)).fetchone()
    return Session(**row) if row is not None else None


def reserve_session(db, session, edition):
    found = read_session(db, session)
    if found is not None:
        if found.edition != edition:
            raise Problem(409, 'session_edition_conflict')
        return found, False
    db.execute("INSERT INTO sessions VALUES (?, ?, 'opening')", (session, edition))
    return Session(session, edition, 'opening'), True


def read_origin(db, session):
    row = db.execute('''SELECT report, seq, source_session FROM session_origins
                        WHERE session = ?''', (session,)).fetchone()
    return SessionOrigin(**row) if row is not None else None


def reserve_continuation(db, session, edition, report, seq, source_session):
    found = read_session(db, session)
    existing = read_origin(db, session)
    if found is not None:
        if (found.edition != edition or existing is None
                or (existing.report, existing.seq, existing.source_session)
                != (report, seq, source_session)):
            raise Problem(409, 'session_edition_conflict')
        return found, False
    if existing is not None:
        raise Problem(409, 'session_edition_conflict')
    db.execute("INSERT INTO sessions VALUES (?, ?, 'opening')", (session, edition))
    db.execute('INSERT INTO session_origins VALUES (?, ?, ?, ?)',
               (session, report, seq, source_session))
    return Session(session, edition, 'opening'), True


def mark_open(db, session):
    db.execute("UPDATE sessions SET state = 'open' WHERE session = ? AND state = 'opening'",
               (session,))


def begin_closing(db, session):
    found = read_session(db, session)
    if found is None:
        raise Problem(404, 'unknown_session')
    if found.state == 'opening':
        raise Problem(409, 'session_not_open')
    if found.state == 'open':
        db.execute("UPDATE sessions SET state = 'closing' WHERE session = ?", (session,))
        return Session(found.session, found.edition, 'closing')
    return found


def mark_closed(db, session):
    cursor = db.execute("UPDATE sessions SET state = 'closed' WHERE session = ? AND state = 'closing'",
                        (session,))
    if cursor.rowcount != 1:
        raise Problem(503, 'closing_state_unavailable')
