"""Client memory eval on real PostgreSQL + pgvector (issue #14).

Labeled synthetic facts/queries: precision@1 is asserted on this
fixture set (numbers reported in the PR), and a fact stated in one
conversation must answer a question in a later turn.
"""

import asyncio
import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.api.routes.webhooks import get_channel
from app.main import create_app
from app.services.channels.fake import FakeChannel
from app.services.memory import retrieve_facts
from tests.integration.conftest import Database, reset_app_engine
from tests.integration.test_claims_e2e import _send
from tests.integration.test_orchestrator import _admin_headers
from tests.integration.test_webhook import _seed_instance

LABELED_FACTS = [
    ("preference", "Prefiro contato no período da tarde"),
    ("profile", "Moro em Saquarema, no bairro Boqueirão"),
    ("profile", "Meu carro é um hatch prata ano 2020"),
    ("preference", "Não gosto de ligação telefônica, prefiro mensagem"),
    ("note", "Cliente viaja a trabalho toda semana para o Rio"),
]

LABELED_QUERIES = [
    ("qual período prefiro contato?", "tarde"),
    ("onde moro, qual bairro?", "Boqueirão"),
    ("qual é meu carro hatch?", "hatch"),
    ("gosto de ligação telefônica ou mensagem?", "mensagem"),
    ("viajo a trabalho para onde?", "Rio"),
]


@pytest.fixture(scope="module")
def fake_channel() -> FakeChannel:
    return FakeChannel()


@pytest.fixture(scope="module")
def client(database: Database, fake_channel: FakeChannel) -> Iterator[TestClient]:
    asyncio.run(_seed_instance(database, database.tenant_a, "brokerage-a"))
    reset_app_engine()
    app = create_app()
    app.dependency_overrides[get_channel] = lambda: fake_channel
    with TestClient(app) as test_client:
        yield test_client


def test_memory_eval_and_previous_conversation_fact(
    client: TestClient, database: Database, fake_channel: FakeChannel
) -> None:
    contact = "5521000009999"
    headers_a = _admin_headers(client, database, database.email_a)
    headers_b = _admin_headers(client, database, database.email_b)

    # Register via conversation so the thread links to a client.
    for message in (
        "/register",
        "Cliente Memória",
        "987.654.321-00",
        "pular",
        "Example Seguros",
        "auto",
        "MEM-1",
        "31/12/2027",
    ):
        _send(client, database, contact, message)
    assert "Cadastro concluído" in fake_channel.sent[-1][2]

    clients = client.get("/admin/clients", headers=headers_a).json()
    mine = [c for c in clients if c["document"] == "98765432100"]
    assert len(mine) == 1
    client_id = mine[0]["id"]

    # Seed labeled facts through the admin API.
    for kind, fact in LABELED_FACTS:
        created = client.post(
            f"/admin/clients/{client_id}/facts",
            headers=headers_a,
            json={"kind": kind, "fact": fact},
        )
        assert created.status_code == 201, created.text

    # Cross-tenant facts access is 404.
    assert client.get(f"/admin/clients/{client_id}/facts", headers=headers_b).status_code == 404

    # Retrieval eval: precision@1 on the labeled set.
    reset_app_engine()

    async def evaluate() -> float:
        hits = 0
        for query, expected in LABELED_QUERIES:
            facts = await retrieve_facts(
                uuid.UUID(database.tenant_a), uuid.UUID(client_id), query, limit=1
            )
            if facts and expected in facts[0].fact:
                hits += 1
        return hits / len(LABELED_QUERIES)

    precision_at_1 = asyncio.run(evaluate())
    assert precision_at_1 == 1.0, f"precision@1={precision_at_1}"

    # Fact stated in conversation is extracted and answers later.
    reset_app_engine()
    _send(client, database, contact, "Prefiro atendimento depois das 18h")
    _send(client, database, contact, "qual horário prefiro atendimento?")
    assert "18h" in fake_channel.sent[-1][2]

    facts = client.get(f"/admin/clients/{client_id}/facts", headers=headers_a).json()
    assert any("18h" in fact["fact"] for fact in facts)
    assert len(facts) == len(LABELED_FACTS) + 1
