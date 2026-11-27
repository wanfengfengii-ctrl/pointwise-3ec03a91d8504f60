import json
from pathlib import Path
from tempfile import TemporaryDirectory

from demo import running
from lamp.service import make_lamp_server
from rehearsal.application import make_console_server
from service_support import request_json


def source_round(console, lamp, session, edition, local_delta):
    request_json(console, "/open", body={"session": session, "edition": edition})
    lamp_ref = {"session": session, "fixture": "F1"}
    first = request_json(console, "/adjust", body={**lamp_ref, "action": "A", "delta": 30})
    request_json(lamp, "/local", body={**lamp_ref, "action": "L", "delta": local_delta})
    request_json(console, "/adjust", body={**lamp_ref, "action": "C", "delta": -10})
    request_json(console, "/withdraw", body={**lamp_ref, "action": "W", "target": "A"})
    closed = request_json(console, "/close", body={"session": session})
    report = request_json(console, "/report", query={"report": closed["report"]})
    observed = [(row["seq"], row["level"]) for row in report["timeline"]]
    if observed != [(1, 80), (2, 100), (3, 100), (4, 90), (5, 70 + local_delta)]:
        raise RuntimeError(f"Unexpected source timeline for {session}: {observed}")
    return {"local_delta": local_delta, "first_A": first, "report": report}


def make_samples(console, lamp):
    request_json(console, "/fixture", body={"fixture": "F1", "label": "前区灯"})
    request_json(console, "/draft", body={"scene": "opening", "levels": {"F1": 80}})
    edition = request_json(console, "/proof", body={"scene": "opening"})["edition"]
    return [source_round(console, lamp, "source-plus", edition, 10),
            source_round(console, lamp, "source-zero", edition, 0)]


def main():
    with TemporaryDirectory() as folder:
        root = Path(folder)
        with running(make_lamp_server(root / "lamp.sqlite")) as lamp:
            with running(make_console_server(root / "console.sqlite", lamp)) as console:
                samples = make_samples(console, lamp)
    print(json.dumps(samples, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
