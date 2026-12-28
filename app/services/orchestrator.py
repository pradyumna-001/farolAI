"""Minimal orchestrator: route basic intent, hand off to humans.

Deterministic Portuguese keyword rules run first — routing a claim or
a handoff request must never depend on a model call. Only unknown
intent falls through to the LLM (when configured) for a reply, with
its cost recorded by ``services.llm``; without an LLM the client gets
a menu. Every routing decision is persisted (``conversations.intent``
plus a ``system`` message ``route:<intent>``) so a conversation's
path is auditable. Domain flows (claims, onboarding, renewal) land in
later slices; replies here acknowledge and collect the first fact.

End-user text is Portuguese; code and docs stay English.
"""

import re
import unicodedata

from sqlalchemy import update

from app.db.models import Conversation, Message
from app.db.session import tenant_session
from app.services.channels import InboundMessage
from app.services.claims import find_claim, handle_claim_message
from app.services.llm import LlmClient, LlmError
from app.services.memory import (
    embed_text,
    extract_and_remember,
    facts_prompt_block,
    retrieve_facts,
)
from app.services.onboarding import (
    find_active_session,
    handle_onboarding,
    parse_command,
)
from app.services.renewal import handle_renewal_reply

_INTENT_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "human",
        ("atendente", "humano", "pessoa de verdade", "falar com alguem", "reclamacao"),
    ),
    (
        "claim",
        (
            "sinistro",
            "batida",
            "acidente",
            "roubo",
            "roubaram",
            "furto",
            "guincho",
            "vidro quebrado",
            "vidro",
            "colisao",
            "pane",
            "incendio",
            "furtaram",
            "quebraram",
        ),
    ),
    (
        "onboarding",
        ("/cadastrar", "cadastrar", "contratar", "cotacao", "novo seguro", "quero seguro"),
    ),
    ("renewal", ("renovacao", "renovar", "vencimento", "vence", "renova")),
    ("greeting", ("oi", "ola", "bom dia", "boa tarde", "boa noite", "menu")),
)

_REPLIES = {
    "human": ("Claro! Vou te transferir para um atendente humano. Aguarde um momento, por favor."),
    "claim": (
        "Sinto muito pelo ocorrido. Vou abrir seu atendimento de sinistro. "
        "Pode me contar o que aconteceu e quando foi?"
    ),
    "onboarding": (
        "Vamos cadastrar você! Para começar, me diga seu nome completo e o CPF ou CNPJ."
    ),
    "renewal": ("Posso ajudar com a renovação. Qual é o número da apólice ou a placa do veículo?"),
    "greeting": (
        "Olá! Sou o assistente da corretora. Posso ajudar com sinistro, "
        "contratação ou renovação de seguro. O que você precisa?"
    ),
    "unknown": (
        "Não entendi bem. Posso ajudar com sinistro, contratação ou "
        "renovação — ou digite 'atendente' para falar com uma pessoa."
    ),
}

_LLM_SYSTEM = (
    "Você é o assistente virtual de uma corretora de seguros brasileira "
    "no WhatsApp. Responda em português, de forma curta e cordial, "
    "ajudando com sinistros, contratação e renovação de seguros. "
    "Nunca invente valores, prazos ou coberturas."
)


def _normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def classify_intent(body: str | None) -> str:
    if not body:
        return "unknown"
    normalized = _normalize(body)
    for intent, keywords in _INTENT_KEYWORDS:
        for keyword in keywords:
            if keyword.startswith("/"):
                if normalized.strip().startswith(keyword):
                    return intent
            elif re.search(rf"\b{re.escape(keyword)}\b", normalized):
                return intent
    return "unknown"


async def _record_route(conversation: Conversation, intent: str) -> None:
    async with tenant_session(conversation.tenant_id) as session:
        values: dict[str, str] = {"intent": intent}
        if intent == "human":
            values["status"] = "human"
        await session.execute(
            update(Conversation).where(Conversation.id == conversation.id).values(**values)
        )
        session.add(
            Message(
                tenant_id=conversation.tenant_id,
                conversation_id=conversation.id,
                direction="system",
                kind="route",
                body=f"route:{intent}",
                status="recorded",
            )
        )


async def orchestrate_reply(
    conversation: Conversation,
    inbound: InboundMessage,
    llm: LlmClient | None = None,
) -> str | None:
    """Route one inbound message; None means stay silent (human owns it)."""
    if conversation.status != "bot":
        return None

    # Memory V1: learn explicit facts from known clients every turn.
    await extract_and_remember(conversation, inbound.body)
    intent = classify_intent(inbound.body)
    command = parse_command(inbound.body)
    if command is not None and intent != "human":
        await _record_route(conversation, "onboarding")
        return await handle_onboarding(conversation, inbound, command)
    if intent != "human":
        onboarding = await find_active_session(
            conversation.tenant_id, conversation.id, "onboarding"
        )
        if onboarding is not None:
            await _record_route(conversation, "onboarding")
            return await handle_onboarding(conversation, inbound, None)
    # An active claim owns the thread: answers to FNOL questions are
    # claim turns, not new intents. A human request still wins.
    if intent != "human":
        collecting = await find_claim(conversation.tenant_id, conversation.id)
        if collecting is not None:
            await _record_route(conversation, "claim")
            return await handle_claim_message(conversation, inbound)
        if intent == "claim":
            await _record_route(conversation, "claim")
            open_claim = await find_claim(conversation.tenant_id, conversation.id, stages=("open",))
            if open_claim is not None:
                return (
                    f"Seu sinistro {open_claim.protocol} já está aberto e "
                    "sendo acompanhado pela corretora. "
                    "Se for um novo sinistro, me conte o que aconteceu."
                )
            return await handle_claim_message(conversation, inbound)
    if intent != "human":
        renewal_reply = await handle_renewal_reply(conversation, inbound)
        if renewal_reply is not None:
            await _record_route(conversation, "renewal")
            return renewal_reply
    await _record_route(conversation, intent)

    if intent == "unknown" and inbound.body:
        facts = []
        if conversation.client_id is not None:
            facts = await retrieve_facts(
                conversation.tenant_id, conversation.client_id, inbound.body
            )
        if llm is not None:
            try:
                result = await llm.chat(
                    tenant_id=conversation.tenant_id,
                    conversation_id=conversation.id,
                    purpose="orchestrator_unknown_intent",
                    system=_LLM_SYSTEM + facts_prompt_block(facts),
                    user=inbound.body,
                )
                return result.text
            except LlmError:
                return _REPLIES["unknown"]
        if facts:
            query_embedding = embed_text(inbound.body)
            top = facts[0]
            similarity = sum(
                a * b for a, b in zip(query_embedding, top.embedding or [], strict=False)
            )
            if similarity > 0.15:
                return f"Pelo que tenho registrado: {top.fact}."
        return _REPLIES["unknown"]
    return _REPLIES[intent]
