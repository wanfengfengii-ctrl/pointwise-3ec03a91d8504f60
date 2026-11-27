from service_support import Problem, TransportError


def make_lamp_command(request):
    command = {
        'session': request.session,
        'action': request.action,
        'fixture': request.fixture,
        'kind': request.kind,
    }
    field = 'delta' if request.kind == 'adjust' else 'target'
    command[field] = request.parameter
    if request.target_report is not None:
        command['target_report'] = request.target_report
    return command


def send_request(lamp, request):
    try:
        return lamp.submit_command(make_lamp_command(request))
    except TransportError:
        return None
    except Problem as exc:
        if exc.status >= 500:
            return None
        raise


def find_lamp_receipt(lamp, request):
    try:
        return lamp.read_first_emission(request.session, 'desk', request.action)
    except TransportError:
        return None
    except Problem as exc:
        if exc.status == 404 or exc.status >= 500:
            return None
        raise
