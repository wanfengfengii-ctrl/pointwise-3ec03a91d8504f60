from dataclasses import dataclass

from service_support import Problem, valid_level


@dataclass(frozen=True)
class TimelineEntry:
    session: str
    fixture: str
    seq: int
    source: str
    kind: str
    action: str
    level: int
    target: str | None
    target_report: str | None = None


REQUIRED_FIELDS = ('session', 'fixture', 'seq', 'source', 'kind', 'action', 'level', 'target')


def build_timeline(session, cutoff, rows):
    if not isinstance(rows, list) or len(rows) != cutoff:
        raise Problem(503, 'cut_inconsistent')
    timeline = []
    for position, row in enumerate(rows, 1):
        if not isinstance(row, dict) or not set(REQUIRED_FIELDS) <= set(row) <= set(REQUIRED_FIELDS) | {'target_report'}:
            raise Problem(503, 'cut_inconsistent')
        if row['session'] != session or type(row['seq']) is not int or row['seq'] != position:
            raise Problem(503, 'cut_inconsistent')
        for key in ('fixture', 'source', 'kind', 'action'):
            if not isinstance(row[key], str) or not row[key].strip():
                raise Problem(503, 'cut_inconsistent')
        target = row['target']
        if target is not None and (not isinstance(target, str) or not target.strip()):
            raise Problem(503, 'cut_inconsistent')
        target_report = row.get('target_report')
        if target_report is not None and (not isinstance(target_report, str)
                                          or not target_report.strip()):
            raise Problem(503, 'cut_inconsistent')
        if not valid_level(row['level']):
            raise Problem(503, 'cut_inconsistent')
        timeline.append(TimelineEntry(**row))
    return timeline


def entry_fact(entry):
    fact = {
        'session': entry.session, 'fixture': entry.fixture, 'seq': entry.seq,
        'source': entry.source, 'kind': entry.kind, 'action': entry.action,
        'level': entry.level, 'target': entry.target,
    }
    if entry.target_report is not None:
        fact['target_report'] = entry.target_report
    return fact
