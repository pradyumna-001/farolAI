from app.services.commissions import parse_commissions_csv

PT_CSV = """Seguradora;Apólice;Cliente;Competência;Prêmio;Comissão
Example Seguros;AUTO-1;Maria Silva;01/2027;2.400,00;480,00
Example Seguros;AUTO-2;João Souza;01/2027;1.000,50;200,10
"""

EN_CSV = """insurer,policy,client,competence,premium,commission
Example Seguros,AUTO-3,Ana Lima,2027-01,1200.00,240.00
"""


def test_parse_portuguese_semicolon_decimal_comma() -> None:
    rows, errors = parse_commissions_csv(PT_CSV)
    assert errors == []
    assert len(rows) == 2
    assert rows[0].competence == "2027-01"
    assert rows[0].premium_cents == 240000
    assert rows[0].commission_cents == 48000
    assert rows[1].commission_cents == 20010
    assert rows[0].external_id != rows[1].external_id


def test_parse_english_comma_decimal_point() -> None:
    rows, errors = parse_commissions_csv(EN_CSV)
    assert errors == []
    assert rows[0].commission_cents == 24000


def test_bad_rows_reported_not_fatal() -> None:
    content = PT_CSV + "Example Seguros;AUTO-9;Ruim;01/2027;abc;xyz\n"
    rows, errors = parse_commissions_csv(content)
    assert len(rows) == 2
    assert len(errors) == 1
    assert errors[0].line == 4


def test_competence_from_date_column() -> None:
    content = (
        "Seguradora;Apólice;Data Pagamento;Comissão\nExample Seguros;AUTO-7;15/02/2027;100,00\n"
    )
    rows, errors = parse_commissions_csv(content)
    assert errors == []
    assert rows[0].competence == "2027-02"
