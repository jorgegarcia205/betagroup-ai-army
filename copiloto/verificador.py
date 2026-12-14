"""Verificador determinista de evidencia.

Lección del Army (ver evals/ en este repo): un verificador barato y determinista
DELANTE de la salida del modelo reduce a cero los falsos positivos dañinos,
mejor que cambiar de modelo o ajustar el prompt.

Aquí: cada cita textual que el modelo diga haber tomado de un documento, de
SECOP o de la reunión debe existir de verdad en el material que se le entregó.
Si una alerta de tipo "riesgo"/"contradicción" se queda sin ninguna cita
verificable, NO se presenta como hecho: se degrada a "verificar".
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from .memoria.fuentes import normalizar

ESQUEMA_EVIDENCIAS = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "fuente": {"type": "string"},
            "ubicacion": {"type": "string"},
            "cita_textual": {"type": "string"},
        },
        "required": ["fuente", "ubicacion", "cita_textual"],
        "additionalProperties": False,
    },
}

TIPOS_QUE_EXIGEN_EVIDENCIA = {"riesgo_legal", "contradiccion", "riesgo_financiero", "brecha_tecnica",
                              "dice_vs_muestra", "dato_sin_soporte"}


def _plano(texto: str) -> str:
    """Minúsculas, sin tildes ni puntuación: sólo letras, números y espacios."""
    return re.sub(r"[^a-z0-9]+", " ", normalizar(texto)).strip()


def cita_existe(cita: str, corpus_exacto: str, corpus_difuso: list[str], umbral: float = 0.85) -> bool:
    """¿La cita aparece (literal o casi literal) en el material entregado?"""
    c = _plano(cita)
    if len(c) < 12:          # citas diminutas no prueban nada
        return False
    if c in corpus_exacto:
        return True
    for texto in corpus_difuso:  # tolera puntuación/OCR, sólo sobre textos cortos
        t = _plano(texto)
        m = SequenceMatcher(None, c, t, autojunk=False).find_longest_match(0, len(c), 0, len(t))
        if m.size >= umbral * len(c):
            return True
    return False


def verificar_alertas(alertas: list[dict], corpus_exacto: str, corpus_difuso: list[str]) -> list[dict]:
    corpus_exacto = _plano(corpus_exacto)
    salida = []
    for a in alertas:
        verificadas = [e for e in a.get("evidencias", [])
                       if cita_existe(e.get("cita_textual", ""), corpus_exacto, corpus_difuso)]
        descartadas = len(a.get("evidencias", [])) - len(verificadas)
        a = {**a, "evidencias": verificadas, "citas_descartadas": descartadas}
        if a["tipo"] in TIPOS_QUE_EXIGEN_EVIDENCIA and not verificadas:
            a["verificar"] = True
            a["prioridad"] = "baja"
            a["confianza"] = "baja"
        else:
            a["verificar"] = False
        salida.append(a)
    return salida
