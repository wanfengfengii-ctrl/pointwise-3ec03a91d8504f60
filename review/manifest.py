from dataclasses import dataclass

from review.timeline import TimelineEntry
from service_support import Problem


@dataclass(frozen=True)
class SourceRecord:
    seq: int
    fixture: str
    source: str
    kind: str
    action: str
    target: str | None
    target_report: str | None = None


def collect_sources(timeline: list[TimelineEntry]):
    seen = {}
    sources = []
    for entry in timeline:
        identity = (entry.source, entry.action)
        if identity in seen:
            raise Problem(503, 'cut_inconsistent')
        if entry.kind == 'withdraw':
            if entry.source != 'desk':
                raise Problem(503, 'cut_inconsistent')
            if entry.target_report is not None:
                # A continuation withdrawal names a still-effective action of the source round,
                # which is not part of this round's own timeline.
                if not entry.target_report.strip():
                    raise Problem(503, 'cut_inconsistent')
            else:
                target = seen.get(('desk', entry.target))
                if (target is None or target.kind != 'adjust'
                        or target.fixture != entry.fixture or target.source != 'desk'
                        or target.target_report is not None):
                    raise Problem(503, 'cut_inconsistent')
        elif entry.kind == 'adjust':
            if entry.source not in ('desk', 'local') or entry.target is not None:
                raise Problem(503, 'cut_inconsistent')
        elif entry.kind == 'initial':
            if entry.source != 'initial' or entry.action != entry.fixture or entry.target is not None:
                raise Problem(503, 'cut_inconsistent')
        else:
            raise Problem(503, 'cut_inconsistent')
        seen[identity] = entry
        sources.append(SourceRecord(entry.seq, entry.fixture, entry.source, entry.kind,
                                    entry.action, entry.target, entry.target_report))
    return sources


def source_fact(record):
    fact = {'seq': record.seq, 'fixture': record.fixture, 'source': record.source,
            'kind': record.kind, 'action': record.action, 'target': record.target}
    if record.target_report is not None:
        fact['target_report'] = record.target_report
    return fact
