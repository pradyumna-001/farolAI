"""Versioned claims prompts (end-user/model text in Portuguese).

Ported design from the previous prototype: severity is simple vs
severe, and severe always escalates to a human broker. Bump
``PROMPT_VERSION`` whenever wording changes so recorded LLM calls can
be traced to the prompt that produced them.
"""

PROMPT_VERSION = "claims-v1"

CLASSIFY_SYSTEM = (
    "Você classifica sinistros de seguro para uma corretora brasileira. "
    "SIMPLES: guincho, vidro quebrado, colisão leve sem terceiros, "
    "dano residencial menor. "
    "GRAVE (escala para o corretor): colisão com terceiros, furto ou "
    "roubo total do veículo, incêndio, acidente com vítima ou ferido, "
    "dano estrutural grave. "
    'Retorne apenas o JSON: {"severity": "simple" | "severe", '
    '"claim_type": "<tipo curto>"}'
)

COLLECT_QUESTIONS = {
    "description": "Sinto muito pelo ocorrido. Pode me contar o que aconteceu?",
    "occurred_at": "Quando aconteceu? (data e horário aproximado)",
    "location": "Onde o veículo está agora? (cidade e bairro ou endereço)",
    "plate": "Qual é a placa do veículo segurado?",
}

OPEN_REPLY = (
    "Pronto! Abri seu atendimento de sinistro. "
    "Seu protocolo é {protocol}. "
    "A corretora vai acompanhar e te passar as atualizações por aqui."
)

ESCALATE_REPLY = (
    "Entendi a gravidade da situação. Já acionei um corretor humano "
    "para cuidar do seu caso com prioridade. "
    "Se houver feridos, ligue 192 (SAMU) ou 190 (Polícia) agora. "
    "Aguarde aqui que já te atendemos."
)

CLOSE_REPLY = (
    "Seu sinistro {protocol} foi encerrado. "
    "Se precisar de qualquer outra coisa, é só chamar. Obrigado!"
)

RELAY_PREFIX = "Atualização do seu sinistro {protocol}: {message}"
