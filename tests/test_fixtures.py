"""Los fixtures deben ser anonimizados y coherentes."""

import json
import re
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures" / "correos.json"
RUT = re.compile(r"\b(\d{1,2}\.?\d{3}\.?\d{3})-([\dkK])\b")


def _dv(numero: int) -> str:
    s, m = 0, 2
    for d in reversed(str(numero)):
        s += int(d) * m
        m = 2 if m == 7 else m + 1
    r = 11 - s % 11
    return {11: "0", 10: "K"}.get(r, str(r))


def test_corpus_completo():
    correos = json.loads(FIXTURES.read_text(encoding="utf-8"))
    assert len(correos) == 27
    assert len({(c["remitente"], c["asunto"]) for c in correos}) >= 12


def test_rut_sinteticos_tienen_digito_verificador_valido():
    texto = FIXTURES.read_text(encoding="utf-8")
    ruts = RUT.findall(texto)
    assert ruts, "el corpus debería tener RUT sintéticos"
    for cuerpo, dv in ruts:
        assert _dv(int(cuerpo.replace(".", ""))) == dv.upper(), f"{cuerpo}-{dv}"


def test_respuestas_de_ia_coinciden_con_el_texto():
    """La anonimización debe aplicar el mismo reemplazo al correo y a la respuesta de la IA."""
    for c in json.loads(FIXTURES.read_text(encoding="utf-8")):
        monto = c["ia"].get("monto")
        if monto:
            # Solo la parte numérica: la IA a veces cambia el símbolo (USD$ → US$),
            # caso que debe atrapar la regla "valor literal" del lector (tarea 1.4).
            numero = re.sub(r"[^\d.,]", "", monto)
            assert numero in c["cuerpo"], (c["id"], monto)
