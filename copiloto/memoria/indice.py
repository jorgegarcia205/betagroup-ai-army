"""Índice BM25 mínimo, sin dependencias.

Suficiente para pliegos, actas y notas (miles de fragmentos). Si la memoria
crece a millones de documentos, se cambia por pgvector/búsqueda híbrida sin
tocar el motor: sólo implementa otra `Fuente`.
"""
from __future__ import annotations

import math
from collections import Counter


class IndiceBM25:
    def __init__(self, k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.docs: list[Counter] = []
        self.longitudes: list[int] = []
        self.df: Counter = Counter()
        self.promedio = 0.0

    def construir(self, textos: list[str]) -> None:
        self.docs = [Counter(palabras_clave_todas(t)) for t in textos]
        self.longitudes = [sum(d.values()) for d in self.docs]
        self.df = Counter(t for d in self.docs for t in d)
        self.promedio = (sum(self.longitudes) / len(self.docs)) if self.docs else 0.0

    def buscar(self, consulta: str, k: int = 4) -> list[tuple[int, float]]:
        if not self.docs:
            return []
        terminos = palabras_clave_todas(consulta)
        n = len(self.docs)
        puntajes = []
        for i, doc in enumerate(self.docs):
            s = 0.0
            for t in terminos:
                tf = doc.get(t, 0)
                if not tf:
                    continue
                idf = math.log(1 + (n - self.df[t] + 0.5) / (self.df[t] + 0.5))
                s += idf * tf * (self.k1 + 1) / (
                    tf + self.k1 * (1 - self.b + self.b * self.longitudes[i] / self.promedio))
            if s > 0:
                puntajes.append((i, s))
        return sorted(puntajes, key=lambda x: -x[1])[:k]


def palabras_clave_todas(texto: str) -> list[str]:
    """Como `palabras_clave` pero conservando repeticiones (para tf)."""
    import re

    from .fuentes import VACIAS, normalizar

    return [t for t in re.findall(r"[a-z0-9]+", normalizar(texto)) if len(t) > 2 and t not in VACIAS]
