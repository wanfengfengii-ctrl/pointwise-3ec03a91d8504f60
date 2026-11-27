from desk.adjustments import submit_desk_request
from service_support import Problem, text_field


def submit_withdrawal(path, lamp, body):
    target = text_field(body, 'target')
    target_report = body.get('target_report')
    if target_report is not None and (not isinstance(target_report, str) or not target_report.strip()):
        raise Problem(400, 'invalid_target_report')
    return submit_desk_request(path, lamp, body, 'withdraw', target, target_report)
