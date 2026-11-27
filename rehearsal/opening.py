from rehearsal.bindings import bind_continuation_fixtures, bind_session_fixtures, read_bindings
from rehearsal.sessions import (
    mark_open,
    read_origin,
    read_session,
    reserve_continuation,
    reserve_session,
)
from review.archive import read_report
from scene.editions import read_edition
from service_support import Problem, TransportError, database, text_field, valid_level


def _verify_initial(reply, session, edition, bindings):
    rows = reply.get('initial')
    if (reply.get('session') != session or reply.get('edition') != edition
            or not isinstance(rows, list) or len(rows) != len(bindings)):
        raise Problem(503, 'opening_unconfirmed')
    for seq, (binding, row) in enumerate(zip(bindings, rows), 1):
        expected = {
            'session': session, 'fixture': binding.fixture, 'seq': seq,
            'source': 'initial', 'kind': 'initial', 'action': binding.fixture,
            'level': binding.initial, 'target': None,
        }
        if row != expected or type(row['seq']) is not int or not valid_level(row['level']):
            raise Problem(503, 'opening_unconfirmed')
    return rows


def open_session(path, lamp, session, edition):
    with database(path, write=True) as db:
        selected = read_edition(db, edition)
        if selected is None:
            raise Problem(404, 'unknown_edition')
        if read_origin(db, session) is not None:
            raise Problem(409, 'session_edition_conflict')
        _, created = reserve_session(db, session, edition)
        if created:
            bind_session_fixtures(db, session, selected.levels)
        bindings = read_bindings(db, session)
    levels = {binding.fixture: binding.initial for binding in bindings}
    try:
        reply = lamp.initialize_session(session, edition, levels)
    except TransportError as exc:
        raise Problem(503, 'opening_unconfirmed') from exc
    except Problem as exc:
        if exc.status == 409:
            raise
        raise Problem(503, 'opening_unconfirmed') from exc
    initial = _verify_initial(reply, session, edition, bindings)
    with database(path, write=True) as db:
        mark_open(db, session)
    return {'session': session, 'edition': edition, 'bindings': levels, 'initial': initial}


def _source_report(db, report):
    """The sealed ordinary-round report a continuation may draw from."""
    content = read_report(db, report)
    if content is None:
        raise Problem(404, 'unknown_report')
    if read_origin(db, content['session']) is not None:
        raise Problem(400, 'continuation_source')
    return content


def _inspect(lamp, source, report, content):
    try:
        overview = lamp.inspect_opening(source, report)
    except TransportError as exc:
        raise Problem(503, 'opening_unconfirmed') from exc
    except Problem as exc:
        if exc.status == 404:
            raise Problem(409, 'source_unsealed') from exc
        raise Problem(503, 'opening_unconfirmed') from exc
    if (overview.get('session') != source or overview.get('report') != report
            or type(overview.get('cutoff')) is not int
            or overview['cutoff'] != content.get('cutoff')):
        raise Problem(503, 'opening_unconfirmed')
    return overview


def _bounds(content):
    timeline = content.get('timeline')
    if not isinstance(timeline, list) or not timeline:
        raise Problem(503, 'source_unconfirmed')
    initial = [row['seq'] for row in timeline
               if isinstance(row, dict) and row.get('kind') == 'initial']
    if not initial:
        raise Problem(503, 'source_unconfirmed')
    return max(initial), content.get('cutoff')


def _expected_levels(content, seq):
    """Each fixture's displayed level after the last timeline emission at or before ``seq``."""
    levels = {}
    for row in content['timeline']:
        if not isinstance(row, dict) or type(row.get('seq')) is not int or row['seq'] > seq:
            continue
        if not isinstance(row.get('fixture'), str) or not valid_level(row.get('level')):
            raise Problem(503, 'source_unconfirmed')
        levels[row['fixture']] = row['level']
    return levels


def open_from_report(path, lamp, body):
    session = text_field(body, 'session')
    report = text_field(body, 'report')
    seq = body.get('seq')
    if type(seq) is not int:
        raise Problem(400, 'invalid_seq')

    with database(path, write=True) as db:
        content = _source_report(db, report)
        source = content['session']
        origin, cutoff = _bounds(content)
        if type(cutoff) is not int:
            raise Problem(503, 'source_unconfirmed')
        if seq < origin or seq > cutoff:
            raise Problem(400, 'seq_out_of_range')
        expected_levels = _expected_levels(content, seq)
        found = read_session(db, session)
        stored_origin = read_origin(db, session)
        if found is not None:
            if (stored_origin is None or found.edition != content['edition']
                    or (stored_origin.report, stored_origin.seq, stored_origin.source_session)
                    != (report, seq, source)):
                raise Problem(409, 'session_edition_conflict')

    overview = _inspect(lamp, source, report, content)
    if overview.get('origin') != origin:
        raise Problem(503, 'opening_unconfirmed')

    with database(path, write=True) as db:
        source_session = read_session(db, source)
        if source_session is None or source_session.state != 'closed':
            raise Problem(409, 'source_unsealed')
        reserve_continuation(db, session, content['edition'], report, seq, source)
        bindings = read_bindings(db, session)
        stored = {binding.fixture: binding.initial for binding in bindings}

    try:
        reply = lamp.inherit_session(session, report, source, seq, cutoff,
                                     overview['fixtures'])
    except TransportError as exc:
        raise Problem(503, 'opening_unconfirmed') from exc
    except Problem as exc:
        if exc.status == 409:
            raise Problem(409, 'session_edition_conflict') from exc
        raise Problem(503, 'opening_unconfirmed') from exc

    rows = reply.get('initial')
    if (reply.get('session') != session or not isinstance(rows, list)
            or len(rows) != overview['fixtures']):
        raise Problem(503, 'opening_unconfirmed')
    levels = {}
    for position, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise Problem(503, 'opening_unconfirmed')
        fixture, level = row.get('fixture'), row.get('level')
        if (not isinstance(fixture, str) or not valid_level(level) or row.get('seq') != position
                or row.get('session') != session or row.get('source') != 'initial'
                or row.get('kind') != 'initial' or row.get('action') != fixture
                or row.get('target') is not None or fixture in levels):
            raise Problem(503, 'opening_unconfirmed')
        levels[fixture] = level
    if levels != expected_levels or list(levels) != sorted(expected_levels):
        raise Problem(503, 'opening_unconfirmed')

    with database(path, write=True) as db:
        if stored and stored != levels:
            raise Problem(409, 'session_edition_conflict')
        if not stored:
            bind_continuation_fixtures(db, session, levels)
        mark_open(db, session)
    return {'session': session, 'edition': content['edition'], 'report': report,
            'seq': seq, 'initial': rows}