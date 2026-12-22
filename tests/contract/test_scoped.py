"""v1 controlled extension: exactly one create form and an explicit cancellation scope."""

import pytest

from hestia_core.adapters.contracts import Contract, ContractError
from hestia_core.domain.control import Message
from tests.support.fixtures import EXAMPLES, SCOPED, VALID, wire

CONTRACT = Contract(EXAMPLES.parents[1] / "v1/message.schema.json")


@pytest.mark.parametrize("kind", ["create", "cancel", "control"])
def test_scoped_valid(kind: str) -> None:
    assert CONTRACT.decode(wire(SCOPED[kind])) == SCOPED[kind]


@pytest.mark.parametrize(
    "message",
    [
        {**VALID["create"], "occurred_at": "0001-01-01T00:00:00+08:00"},
        {**SCOPED["create"], "intent_ids": []},
        {**SCOPED["create"], "intent_ids": ["a", "a"]},
        {**SCOPED["create"], "intent_ids": [str(n) for n in range(33)]},
        {**SCOPED["create"], "intent_id": "a"},
        {**VALID["cancel"], "scope": "one_intent"},
        {**SCOPED["cancel"], "scope": "all_intents"},
        {**SCOPED["cancel"], "control_epoch": 7},
        {**SCOPED["control"], "scope": "all_intents"},
        {**VALID["blocked"], "scope": "one_intent"},
    ],
)
def test_scoped_rejections(message: Message) -> None:
    with pytest.raises(ContractError):
        CONTRACT.decode(wire(message))
