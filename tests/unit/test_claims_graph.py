from app.graph.claims import ClaimState, classify_severity, run_claim_turn


def _turn(state: ClaimState, message: str) -> ClaimState:
    return run_claim_turn({**state, "latest_message": message})


def test_collect_info_asks_missing_fields_in_order() -> None:
    state = _turn({}, "Bateram no meu carro no estacionamento")
    assert state["stage"] == "collecting"
    assert state["awaiting"] == "occurred_at"
    assert state["reply"] is not None and "Quando" in state["reply"]

    state = _turn(state, "hoje às 10h")
    assert state["awaiting"] == "location"

    state = _turn(state, "Centro, Saquarema")
    assert state["awaiting"] == "plate"


def test_simple_claim_opens_with_protocol() -> None:
    state: ClaimState = {"protocol": "FAROL-ABC123"}
    state = _turn(state, "Vidro quebrado no estacionamento")
    state = _turn(state, "ontem à noite")
    state = _turn(state, "Centro")
    state = _turn(state, "ABC1D23")
    assert state["stage"] == "open"
    assert state["severity"] == "simple"
    assert state["claim_type"] == "glass"
    assert state["reply"] is not None and "FAROL-ABC123" in state["reply"]
    assert state["escalate"] is False


def test_severe_claim_escalates_with_summary() -> None:
    state: ClaimState = {"protocol": "FAROL-XYZ999"}
    state = _turn(state, "Colisão com terceiros, meu passageiro ficou ferido")
    state = _turn(state, "agora há pouco")
    state = _turn(state, "Rodovia, km 10")
    state = _turn(state, "XYZ9A88")
    assert state["stage"] == "escalated"
    assert state["severity"] == "severe"
    assert state["escalate"] is True
    assert state["summary"] is not None
    assert "SEVERE CLAIM ESCALATION" in state["summary"]
    assert "XYZ9A88" in state["summary"]


def test_relay_and_close_actions() -> None:
    state: ClaimState = {"stage": "open", "protocol": "FAROL-ABC123"}
    relayed = run_claim_turn({**state, "action": "relay", "relay_message": "guincho a caminho"})
    assert relayed["reply"] is not None
    assert "guincho a caminho" in relayed["reply"]
    assert relayed["stage"] == "open"

    closed = run_claim_turn({**state, "action": "close"})
    assert closed["stage"] == "closed"
    assert closed["reply"] is not None and "encerrado" in closed["reply"]


def test_classify_severity_rules() -> None:
    assert classify_severity({"description": "preciso de guincho"}) == (
        "simple",
        "tow",
    )
    assert classify_severity({"description": "roubaram o carro"})[0] == "severe"
    assert classify_severity({"description": "carro pegou fogo"})[0] == "severe"
    assert classify_severity({"description": "batida leve"}) == (
        "simple",
        "collision",
    )
