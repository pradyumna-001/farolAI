import asyncio
import json
from typing import Any

import httpx
import pytest

from app.services.channels import ChannelError
from app.services.channels.evolution import EvolutionChannel, parse_evolution_webhook


def _payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "event": "messages.upsert",
        "instance": "brokerage-a",
        "data": {
            "key": {
                "remoteJid": "5521999998888@s.whatsapp.net",
                "fromMe": False,
                "id": "ABC123",
            },
            "pushName": "Maria",
            "message": {"conversation": "Olá, preciso de ajuda"},
        },
    }
    payload.update(overrides)
    return payload


def test_parse_text_message() -> None:
    message = parse_evolution_webhook(_payload())
    assert message is not None
    assert message.instance_name == "brokerage-a"
    assert message.contact_id == "5521999998888"
    assert message.contact_name == "Maria"
    assert message.provider_message_id == "ABC123"
    assert message.kind == "text"
    assert message.body == "Olá, preciso de ajuda"


def test_parse_ignores_own_group_and_other_events() -> None:
    own = _payload()
    own["data"]["key"]["fromMe"] = True
    assert parse_evolution_webhook(own) is None

    group = _payload()
    group["data"]["key"]["remoteJid"] = "120363@g.us"
    assert parse_evolution_webhook(group) is None

    assert parse_evolution_webhook(_payload(event="connection.update")) is None


def test_parse_media_keeps_kind_and_caption() -> None:
    payload = _payload()
    payload["data"]["message"] = {"imageMessage": {"caption": "foto do carro"}}
    message = parse_evolution_webhook(payload)
    assert message is not None
    assert message.kind == "image"
    assert message.body == "foto do carro"


def test_evolution_send_posts_to_instance_endpoint() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["apikey"] = request.headers.get("apikey")
        seen["json"] = json.loads(request.content)
        return httpx.Response(201, json={"key": {"id": "OUT1"}})

    channel = EvolutionChannel(
        base_url="http://evolution.test",
        api_key="test-key",
        transport=httpx.MockTransport(handler),
    )
    result = asyncio.run(channel.send_text("brokerage-a", "5521999998888", "Oi"))
    assert result.provider_message_id == "OUT1"
    assert seen["url"] == "http://evolution.test/message/sendText/brokerage-a"
    assert seen["apikey"] == "test-key"
    assert seen["json"] == {"number": "5521999998888", "text": "Oi"}


def test_evolution_send_failure_is_typed() -> None:
    channel = EvolutionChannel(
        base_url="http://evolution.test",
        api_key="test-key",
        transport=httpx.MockTransport(lambda request: httpx.Response(500)),
    )
    with pytest.raises(ChannelError, match="HTTP 500"):
        asyncio.run(channel.send_text("brokerage-a", "5521", "Oi"))

    unconfigured = EvolutionChannel(base_url="http://evolution.test", api_key="")
    with pytest.raises(ChannelError, match="not configured"):
        asyncio.run(unconfigured.send_text("brokerage-a", "5521", "Oi"))


def test_llm_cost_computation_is_exact_decimal() -> None:
    from decimal import Decimal

    from app.services.llm import compute_cost_cents

    # 100 input @10c/1k + 50 output @30c/1k = 1 + 1.5 = 2.5 cents.
    assert compute_cost_cents(100, 50, Decimal("10"), Decimal("30")) == Decimal("2.5")
    assert compute_cost_cents(0, 0, Decimal("10"), Decimal("30")) == Decimal("0")


def test_classify_intent_portuguese_rules() -> None:
    from app.services.orchestrator import classify_intent

    assert classify_intent("Sofri um acidente agora") == "claim"
    assert classify_intent("quero falar com um atendente") == "human"
    assert classify_intent("/cadastrar") == "onboarding"
    assert classify_intent("minha apólice vence mês que vem, renovação?") == "renewal"
    assert classify_intent("Olá, bom dia") == "greeting"
    assert classify_intent("qual o horário de funcionamento?") == "unknown"
    assert classify_intent(None) == "unknown"
    # Human request wins over a claim mention in the same message.
    assert classify_intent("sinistro, quero um atendente") == "human"
