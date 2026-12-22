import json
from datetime import timedelta
from typing import Any

from hestia_core.bootstrap import local_contract
from hestia_core.domain.control import Session
from hestia_core.domain.reminder import Action
from tests.support.fixtures import START

T = int(START.timestamp())
USER = Session("local-mac", "test", START + timedelta(days=7))
WINDOW = dict(zone="Asia/Shanghai", due=T, deadline=T + 5400, margin=2100, minimum=600, notice=120)


def action(kind: str, request: str = "r", **args: Any) -> Action:
    return local_contract().action(
        json.dumps(
            dict(protocol_version=1, request_id=request, kind=kind, occurred_at=T, **args)
        ).encode()
    )


def alarm(request: str = "r", **args: Any) -> Action:
    return action("alarm", request, **(dict(title="Test", once=False, schedule=WINDOW) | args))


def edit(kind: str, rev: int = 1, **args: Any) -> Action:
    return action(kind, f"{kind}-{rev}", target="r", revision=rev, **args)


CANCEL = action("cancel", "c", target="r")
