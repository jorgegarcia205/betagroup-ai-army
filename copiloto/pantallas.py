"""Pantallas compartidas: cada diapositiva junto con lo que se dice sobre ella.

Cuando alguien presenta, se queda en una diapositiva y la explica. Lo valioso
no es leer la diapositiva sola ni oír la explicación sola, sino CRUZARLAS:

    diapositiva visible ──┐
    lo que se dijo mientras estaba en pantalla ──┼─► Claude (rol + objetivo + documentos + memoria)
    diapositivas anteriores · instrucciones ─────┘                  │
                                                                    ▼
      qué muestra · qué quiere que creas · nota · alertas (dice vs. muestra,
      cifras sin soporte, omisiones, argumentos débiles) · afirmaciones a verificar

Cuándo se critica (para no gastar de más):
  - al CAMBIAR de diapositiva, la que se cierra con todo lo que se dijo de ella;
  - si el presentador se queda mucho en una (≥ 45 s y ≥ 600 caracteres nuevos),
    una crítica parcial sin esperar al cambio; máximo 3 por diapositiva;
  - una pantalla con caras/video o sin contenido se marca y no se vuelve a criticar;
  - si vuelven a una diapositiva ya vista, la explicación nueva se suma a esa.

Cada crítica es UNA llamada (imagen + texto): no hay lectura previa aparte.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field

from .presupuesto import PresupuestoAgotado, como
from .verificador import verificar_alertas

log = logging.getLogger(__name__)

NOTAS = ["solida", "discutible", "floja", "enganosa", "sin_contenido"]
TIPOS_PANTALLA = ["diapositiva", "documento", "hoja_de_calculo", "grafica", "video_o_personas", "otro"]

MIN_CARACTERES_AL_CERRAR = 80     # menos que esto y < MIN_SEGUNDOS: se pasó de largo
MIN_SEGUNDOS_AL_CERRAR = 20
PARCIAL_SEGUNDOS = 45             # crítica sin esperar el cambio de diapositiva
PARCIAL_CARACTERES = 600
SEGUIMIENTO_CARACTERES = 300      # al cerrar, sólo re-critica si se dijo bastante más
MAX_CRITICAS = 3

INSTRUCCION = """Arriba está lo que se ve en pantalla y abajo lo que se dijo MIENTRAS estaba visible.
Sé SÚPER crítico, al servicio del objetivo de {propietario} y de sus instrucciones:
- "dice_vs_muestra": lo que el presentador DICE que no cuadra con lo que MUESTRA (cifras,
  fechas, porcentajes, nombres), o que la diapositiva no respalda.
- "dato_sin_soporte": cifras sin fuente, sumas o porcentajes que no dan, gráficas con ejes
  engañosos, comparaciones tramposas, "líderes del sector" sin prueba.
- "omision": lo que la diapositiva calla y debería decir (riesgos, costos, plazos, supuestos,
  lo que exige el pliego o contrato), o la pregunta que evita.
- "argumento_debil": saltos lógicos, conclusiones que no se siguen, generalidades, relleno.
- Contrasta con los documentos clave y la memoria de BetaGroup: si algo los contradice,
  alerta "contradiccion" con la cita.
- Si la presentación es de la otra parte: la pregunta que la tumba. Si es nuestra: cómo
  blindarla. Usa "sugerencia_para_decir" para la frase exacta.
- "que_muestra": transcribe textualmente lo importante de la pantalla (título, cifras, fechas,
  ejes, fuentes, letra pequeña). Las citas sobre la pantalla deben salir de ahí, y las de lo
  dicho, de la narración.
- "tesis": en una línea, qué quiere que creas quien presenta.
- Si en pantalla sólo hay caras, video o nada útil: tipo "video_o_personas" o nota
  "sin_contenido", y "alertas": [].
- No repitas alertas ya dadas. Si no hay nada nuevo que valga la pena, "alertas": [].
{parcial}"""


def esquema_critica(esquema_analisis: dict) -> dict:
    """El de análisis (alertas, apuntes, afirmaciones) más los campos de la pantalla."""
    props = dict(esquema_analisis["properties"])
    props.update({
        "que_muestra": {"type": "string"},
        "tipo_pantalla": {"type": "string", "enum": TIPOS_PANTALLA},
        "tesis": {"type": "string"},
        "nota": {"type": "string", "enum": NOTAS},
    })
    return {"type": "object", "properties": props,
            "required": ["que_muestra", "tipo_pantalla", "tesis", "nota",
                         *esquema_analisis["required"]],
            "additionalProperties": False}


@dataclass
class Pantalla:
    n: int
    imagen: bytes
    tipo_mime: str
    t_inicio: float
    huella: object = None                # miniatura (numpy) o hash de los bytes
    narracion: list = field(default_factory=list)
    criticas: int = 0
    criticado_hasta: int = 0             # cuántas intervenciones de la narración ya se criticaron
    t_ultima_critica: float | None = None
    que_muestra: str = ""
    tesis: str = ""
    nota: str = ""
    tipo: str = ""
    en_curso: bool = False

    def caracteres_nuevos(self) -> int:
        return sum(len(i.texto) for i in self.narracion[self.criticado_hasta:])

    def sin_contenido(self) -> bool:
        return self.tipo == "video_o_personas" or self.nota == "sin_contenido"

    def resumen(self) -> dict:
        return {"n": self.n, "que_muestra": self.que_muestra, "tesis": self.tesis,
                "nota": self.nota, "tipo": self.tipo, "criticas": self.criticas}


class Pantallas:
    """Lleva la cuenta de qué se muestra y qué se dice sobre cada pantalla."""

    def __init__(self, motor):
        self.motor = motor
        self.todas: list[Pantalla] = []
        self.actual: Pantalla | None = None
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=1)   # en orden, una a la vez
        self._pendientes: list[Future] = []

    # ------------------------------------------------------------------ #
    # Entrada
    # ------------------------------------------------------------------ #
    def nueva(self, imagen: bytes, tipo_mime: str = "image/png", t: float | None = None,
              miniatura=None, mismo_umbral: float = 0.04) -> Pantalla:
        """Llega una pantalla distinta a la visible. Cierra la anterior y abre (o retoma) ésta."""
        t = time.time() if t is None else t
        huella = miniatura if miniatura is not None else hashlib.sha1(imagen).hexdigest()
        with self._lock:
            anterior = self.actual
            vista = next((p for p in reversed(self.todas) if _parecidas(p.huella, huella, mismo_umbral)), None)
            if vista is not None and vista is anterior:
                return anterior
            if vista is not None:                 # volvieron a una diapositiva ya vista
                vista.imagen, vista.tipo_mime = imagen, tipo_mime
                self.actual = vista
            else:
                self.actual = Pantalla(len(self.todas) + 1, imagen, tipo_mime, t, huella)
                self.todas.append(self.actual)
            self.actual.t_inicio = t
        if anterior is not None:
            self._tal_vez_criticar(anterior, t, cerrando=True)
        return self.actual

    def narracion(self, intervencion) -> None:
        """Lo que se dice se anota en la pantalla visible."""
        p = self.actual
        if p is None:
            return
        p.narracion.append(intervencion)
        self._tal_vez_criticar(p, intervencion.t, cerrando=False)

    def terminar(self) -> None:
        p = self.actual
        if p is not None:
            # Reloj de la reunión: el de la última intervención (en una grabación no es "ahora").
            ultima = self.motor.transcripcion[-1].t if self.motor.transcripcion else p.t_inicio
            self._tal_vez_criticar(p, max(ultima, p.t_inicio), cerrando=True)
        for f in list(self._pendientes):
            try:
                f.result(timeout=180)
            except Exception:
                pass

    # ------------------------------------------------------------------ #
    # Cuándo criticar
    # ------------------------------------------------------------------ #
    def _tal_vez_criticar(self, p: Pantalla, ahora: float, cerrando: bool) -> None:
        with self._lock:
            if self._toca(p, ahora, cerrando):
                p.en_curso = True
            else:
                return
        self._disparar(p, parcial=not cerrando)

    @staticmethod
    def _toca(p: Pantalla, ahora: float, cerrando: bool) -> bool:
        if p.en_curso or p.sin_contenido() or p.criticas >= MAX_CRITICAS:
            return False
        nuevos = p.caracteres_nuevos()
        desde = p.t_ultima_critica if p.t_ultima_critica is not None else p.t_inicio
        transcurrido = ahora - desde
        if cerrando:
            if p.criticas == 0:
                return nuevos >= MIN_CARACTERES_AL_CERRAR or transcurrido >= MIN_SEGUNDOS_AL_CERRAR
            return nuevos >= SEGUIMIENTO_CARACTERES
        umbral = PARCIAL_CARACTERES * (1 if p.criticas == 0 else 2.5)
        return nuevos >= umbral and transcurrido >= PARCIAL_SEGUNDOS

    def _disparar(self, p: Pantalla, parcial: bool) -> None:
        if self.motor.en_segundo_plano:
            self._pendientes.append(self._pool.submit(self._criticar_seguro, p, parcial))
        else:
            self._criticar_seguro(p, parcial)

    def _criticar_seguro(self, p: Pantalla, parcial: bool) -> None:
        try:
            with como("pantalla"):
                self.criticar(p, parcial)
        except PresupuestoAgotado:
            log.info("Sin presupuesto para criticar la pantalla %s.", p.n)
        except Exception:
            log.exception("Falló la crítica de la pantalla %s; la reunión sigue.", p.n)
        finally:
            p.en_curso = False

    # ------------------------------------------------------------------ #
    # La crítica
    # ------------------------------------------------------------------ #
    def criticar(self, p: Pantalla, parcial: bool = False) -> dict:
        m = self.motor
        hasta = len(p.narracion)
        narracion = "\n".join(i.linea() for i in p.narracion) or "(nadie habló mientras estaba visible)"
        ya_criticado = "\n".join(i.linea() for i in p.narracion[:p.criticado_hasta])
        anteriores = "\n".join(f"- Pantalla {o.n} [{o.nota or 'sin criticar'}]: {o.tesis or o.que_muestra[:120]}"
                               for o in self.todas if o is not p and (o.tesis or o.que_muestra)) or "(ninguna)"
        fragmentos = m.memoria.buscar(f"{p.que_muestra[:500]}\n{narracion[-1500:]}")
        texto = (
            f"{m._bloque_instrucciones()}"
            f"## Alertas ya dadas\n{m._alertas_previas()}\n\n"
            f"## Pantallas anteriores\n{anteriores}\n\n"
            + (f"## Lo que ya se leyó de esta pantalla\n{p.que_muestra}\n\n" if p.que_muestra else "")
            + f"## Memoria de BetaGroup relevante\n{m._bloque_memoria(fragmentos)}\n\n"
            f"## Pantalla {p.n}: lo que se dijo mientras estaba visible"
            + (" (ya criticaste hasta antes de lo nuevo)" if ya_criticado else "") + f"\n{narracion}\n\n"
            + INSTRUCCION.format(
                propietario=m.sesion.propietario,
                parcial=("\nEl presentador sigue en esta pantalla: critica lo que va hasta ahora."
                         if parcial else ""))
        )
        bloques = [
            {"type": "image", "source": {"type": "base64", "media_type": p.tipo_mime,
                                         "data": base64.standard_b64encode(p.imagen).decode()}},
            {"type": "text", "text": texto},
        ]
        from .motor import ESQUEMA_ANALISIS

        datos = m.llm.json(sistema="Eres el asistente privado de BetaGroup y estás viendo una presentación en vivo.",
                           contexto_estable=m.contexto_estable(), mensaje=bloques,
                           esquema=esquema_critica(ESQUEMA_ANALISIS), esfuerzo="medium", max_tokens=6000)

        p.criticas += 1
        p.criticado_hasta = hasta
        p.t_ultima_critica = p.narracion[hasta - 1].t if hasta else p.t_inicio
        p.que_muestra = datos.get("que_muestra") or p.que_muestra
        p.tesis, p.nota, p.tipo = datos.get("tesis", ""), datos.get("nota", ""), datos.get("tipo_pantalla", "")
        if p.sin_contenido():
            return datos

        for s in m.salidas:
            getattr(s, "pantalla", lambda _r: None)({**p.resumen(), "parcial": parcial})
        corpus = f"{p.que_muestra}\n{narracion}\n{m.documentos_clave}\n" + "\n".join(f.texto for f in fragmentos)
        m.publicar(verificar_alertas(datos.get("alertas", []), corpus_exacto=corpus,
                                     corpus_difuso=[p.que_muestra, narracion] + [f.texto for f in fragmentos]),
                   datos.get("apuntes", []), datos.get("afirmaciones_a_verificar", []))
        return datos


def diferencia(a, b) -> float:
    """Diferencia media entre dos miniaturas en gris: 0 = iguales, 1 = opuestas."""
    import numpy as np

    return float(np.mean(np.abs(a.astype("float32") - b.astype("float32")))) / 255.0


def _parecidas(a, b, umbral: float) -> bool:
    if a is None or b is None:
        return False
    if isinstance(a, str) or isinstance(b, str):
        return a == b
    return diferencia(a, b) < umbral
