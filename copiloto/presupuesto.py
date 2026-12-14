"""Tope de llamadas a la API por reunión.

Cada llamada a Claude cuenta: un análisis, la crítica de una diapositiva, cada
paso de una verificación, una pregunta tuya, el acta. Al llegar al tope, el
asistente deja de gastar solo y avisa. Lo automático tiene un límite un poco
más bajo para guardar una **reserva** de llamadas: así tus preguntas, las
verificaciones que tú pides y el acta final siguen funcionando aunque se agote
lo automático.

Además, el motor se va moderando: pasado el 60 % sólo verifica lo de prioridad
alta y pasado el 80 % analiza la mitad de seguido.
"""
from __future__ import annotations

import threading
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar

# Lo que el asistente hace por su cuenta. El resto (preguntas, verificaciones
# pedidas por ti, acta) puede usar también la reserva.
AUTOMATICOS = {"analisis", "pantalla", "investigacion"}

_tipo_actual: ContextVar[str] = ContextVar("tipo_de_llamada", default="pedido")


@contextmanager
def como(tipo: str):
    """Marca las llamadas hechas dentro del bloque: `with como("analisis"): ...`."""
    marca = _tipo_actual.set(tipo)
    try:
        yield
    finally:
        _tipo_actual.reset(marca)


class PresupuestoAgotado(RuntimeError):
    """No quedan llamadas para este tipo de trabajo."""


class Presupuesto:
    def __init__(self, max_llamadas: int = 150, reserva: int | None = None):
        if max_llamadas < 1:
            raise ValueError("max_llamadas debe ser al menos 1")
        self.max = max_llamadas
        self.reserva = min(max_llamadas - 1, reserva if reserva is not None else max(3, round(0.1 * max_llamadas)))
        self.usadas = 0
        self.por_tipo: Counter[str] = Counter()
        self.tokens = Counter()
        self.oyentes: list = []          # funciones(mensaje) para avisarle al dueño
        self._avisos: set[str] = set()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ #
    def limite(self, tipo: str | None = None) -> int:
        tipo = tipo or _tipo_actual.get()
        return self.max - self.reserva if tipo in AUTOMATICOS else self.max

    def restantes(self, tipo: str | None = None) -> int:
        return max(0, self.limite(tipo) - self.usadas)

    def fraccion(self) -> float:
        return self.usadas / self.max

    def gastar(self) -> None:
        """Cobra una llamada o lanza PresupuestoAgotado."""
        tipo = _tipo_actual.get()
        with self._lock:
            if self.usadas >= self.limite(tipo):
                agotado = True
            else:
                agotado = False
                self.usadas += 1
                self.por_tipo[tipo] += 1
        if agotado:
            if tipo in AUTOMATICOS:
                self._avisar("automatico", f"Llegué al tope de lo automático ({self.limite(tipo)} llamadas). "
                             f"Dejo de analizar solo; quedan {self.restantes('pedido')} para tus preguntas y el acta.")
            else:
                self._avisar("agotado", f"Se agotó el presupuesto de la reunión ({self.max} llamadas).")
            raise PresupuestoAgotado(tipo)
        for umbral in (0.5, 0.8):
            if self.usadas >= umbral * self.max:
                self._avisar(f"{umbral}", f"Van {self.usadas} de {self.max} llamadas ({round(umbral * 100)} %)."
                             + (" Me modero: verifico sólo lo importante y analizo menos seguido."
                                if umbral >= 0.8 else ""))

    def registrar_uso(self, uso) -> None:
        if uso is None:
            return
        with self._lock:
            for campo in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                          "cache_creation_input_tokens"):
                self.tokens[campo] += getattr(uso, campo, None) or 0

    def _avisar(self, clave: str, mensaje: str) -> None:
        with self._lock:
            if clave in self._avisos:
                return
            self._avisos.add(clave)
        for oyente in list(self.oyentes):
            try:
                oyente(mensaje)
            except Exception:
                pass

    def resumen(self) -> str:
        tipos = ", ".join(f"{t} {n}" for t, n in self.por_tipo.most_common()) or "ninguna"
        t = self.tokens
        return (f"Llamadas a la API: {self.usadas} de {self.max} ({tipos}). "
                f"Tokens: {t['input_tokens']:,} de entrada, {t['cache_read_input_tokens']:,} leídos de caché, "
                f"{t['output_tokens']:,} de salida.").replace(",", ".")
