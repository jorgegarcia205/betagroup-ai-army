"""Motor en vivo del copiloto.

Flujo por ciclo (cada ~25 s de conversación nueva, o al instante si Jorge
pregunta algo):

    transcripción reciente ─┐
    memoria (fuentes)  ─────┼─► Claude (rol + documentos clave en caché)
    tus instrucciones ──────┘          │
                       ┌───────────────┴───────────────┐
                       ▼                               ▼
          alertas + apuntes                afirmaciones que importan
                       │                               │ (en paralelo)
                       │                    INVESTIGADOR con herramientas:
                       │                    busca, cuenta, lee, consulta
                       ▼                               ▼
                 verificador de citas (determinista, para ambos)
                                       ▼
              salidas privadas: consola · Telegram · voz · registro

El copiloto NO habla en la reunión: le susurra a su dueño. Hablar en voz alta
queda para una versión posterior, cuando haya métricas de precisión.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from .llm import LLM, RespuestaRechazada
from .memoria import Carpeta, Fragmento, Memoria
from .pantallas import Pantallas
from .presupuesto import PresupuestoAgotado, como
from .roles import Rol
from .sesion import Sesion
from .verificador import ESQUEMA_EVIDENCIAS, _plano, verificar_alertas

log = logging.getLogger(__name__)

TIPOS_ALERTA = ["riesgo_legal", "riesgo_financiero", "contradiccion", "brecha_tecnica",
                "compromiso", "pregunta_sugerida", "dato", "oportunidad", "lectura_de_la_mesa",
                # de las pantallas compartidas (ver pantallas.py)
                "dice_vs_muestra", "dato_sin_soporte", "omision", "argumento_debil"]

LLAMADOS = {"oye", "hey", "ey", "oiga", "ok", "okay", "hola"}

ESQUEMA_ANALISIS = {
    "type": "object",
    "properties": {
        "alertas": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "tipo": {"type": "string", "enum": TIPOS_ALERTA},
                    "prioridad": {"type": "string", "enum": ["alta", "media", "baja"]},
                    "titulo": {"type": "string"},
                    "mensaje": {"type": "string"},
                    "sugerencia_para_decir": {"type": "string"},
                    "evidencias": {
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
                    },
                    "confianza": {"type": "string", "enum": ["alta", "media", "baja"]},
                },
                "required": ["tipo", "prioridad", "titulo", "mensaje", "sugerencia_para_decir",
                             "evidencias", "confianza"],
                "additionalProperties": False,
            },
        },
        "apuntes": {"type": "array", "items": {"type": "string"}},
        "afirmaciones_a_verificar": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "quien": {"type": "string"},
                    "afirmacion": {"type": "string"},
                    "por_que_importa": {"type": "string"},
                    "prioridad": {"type": "string", "enum": ["alta", "media", "baja"]},
                },
                "required": ["quien", "afirmacion", "por_que_importa", "prioridad"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["alertas", "apuntes", "afirmaciones_a_verificar"],
    "additionalProperties": False,
}

ESQUEMA_RESPUESTA = {
    "type": "object",
    "properties": {
        "respuesta": {"type": "string"},
        "evidencias": ESQUEMA_EVIDENCIAS,
    },
    "required": ["respuesta", "evidencias"],
    "additionalProperties": False,
}

REGLAS = """Reglas de trabajo (siempre):
1. Trabajas para {propietario} y BetaGroup. Tus mensajes son PRIVADOS para {propietario}.
2. Sólo genera una alerta si aporta algo concreto y nuevo. Si no hay nada útil, devuelve
   "alertas": []. El silencio es mejor que el ruido.
3. No repitas alertas ya dadas (se listan abajo), salvo que haya un hecho nuevo.
4. Toda afirmación sobre documentos, normas, SECOP o memoria debe llevar evidencia con
   la cita TEXTUAL copiada del material entregado (documentos clave, fragmentos de memoria
   o transcripción). Nunca inventes citas, cláusulas, artículos ni cifras. Si crees que algo
   es un riesgo pero no tienes la cita, dilo en el mensaje y no inventes la evidencia.
5. "sugerencia_para_decir": la frase exacta, cordial y breve que {propietario} podría decir
   (cadena vacía si no aplica).
6. "apuntes": notas breves de lo NUEVO en este tramo (decisiones, fechas, cifras,
   compromisos con responsable). Serán la base del acta.
7. Las transcripciones automáticas tienen errores: no construyas una alerta alta sobre
   una palabra dudosa.
8. "afirmaciones_a_verificar": afirmaciones de hecho que, si son falsas o exageradas,
   cambian la decisión o la negociación ("el contrato no se puede ejecutar", "habría que
   cambiar 100 cláusulas", "la ley lo prohíbe", "eso cuesta el doble"). Sobre todo de la
   contraparte. Cópialas casi literal. No incluyas opiniones ni cortesías, ni las ya
   verificadas. Otro agente las investigará con herramientas; tú no las juzgues aquí.
9. Cumple las instrucciones vigentes de {propietario} (abajo): mandan sobre tu criterio.
10. "lectura_de_la_mesa": lee lo que NO se dice. Deduce el objetivo real de cada parte
    (qué busca la contraparte aunque no lo diga, qué teme, dónde está flexible), detecta
    cambios de postura y tácticas, y propón la jugada que más acerca a {propietario} a SU
    objetivo de la sesión. Da una lectura sólo cuando aparezca o cambie algo relevante,
    citando la frase que lo revela (la cita viene de la transcripción).
11. Lo que se muestra en pantalla lo critica otro análisis especializado (diapositiva +
    lo que se dice de ella). Aquí céntrate en la conversación y no repitas esas alertas."""


@dataclass
class Intervencion:
    hablante: str
    texto: str
    t: float = field(default_factory=time.time)

    def linea(self) -> str:
        return f"{self.hablante}: {self.texto}"


class Motor:
    def __init__(self, sesion: Sesion, roles: dict[str, Rol], memoria: Memoria, llm: LLM,
                 salidas: list, cada_segundos: float = 25.0, min_caracteres: int = 280,
                 ventana_caracteres: int = 5000, en_segundo_plano: bool = True,
                 investigador=None):
        self.sesion = sesion
        self.roles = roles
        self.rol = roles[sesion.rol]
        self.memoria = memoria
        self.llm = llm
        self.salidas = salidas
        self.cada_segundos = cada_segundos
        self.min_caracteres = min_caracteres
        self.ventana_caracteres = ventana_caracteres
        self.en_segundo_plano = en_segundo_plano

        self.transcripcion: list[Intervencion] = []
        self.alertas: list[dict] = []
        self.apuntes: list[str] = []
        self._indice_analizado = 0
        self._t_ultimo_analisis: float | None = None   # reloj de la reunión, no de la máquina
        self._lock = threading.Lock()
        self._analizando = threading.Event()

        self.instrucciones: list[str] = list(sesion.instrucciones)
        self.veredictos: list[dict] = []
        self._en_investigacion: list[str] = []
        self._investigaciones: list[Future] = []
        self._pool_investigacion = ThreadPoolExecutor(max_workers=2)

        self.nombres = [n.strip() for n in sesion.nombre.split(",") if n.strip()]
        self.pantallas = Pantallas(self)
        self.presupuesto = getattr(llm, "presupuesto", None)
        if self.presupuesto is not None:
            self.presupuesto.oyentes.append(self.avisar)

        self.documentos_clave = ""
        self.carpeta_documentos: Carpeta | None = None
        if sesion.documentos:
            carpeta = Carpeta("documentos", sesion.documentos, "Documentos del proceso")
            self.carpeta_documentos = carpeta
            self.documentos_clave = carpeta.texto_completo(sesion.limite_documentos_clave)
            self.memoria.fuentes.insert(0, carpeta)

        if investigador is None and sesion.investigar:
            from .investigador import Investigador

            investigador = Investigador(llm, memoria, self.carpeta_documentos, web=sesion.web)
        self.investigador = investigador

    # ------------------------------------------------------------------ #
    # Contexto
    # ------------------------------------------------------------------ #
    def contexto_estable(self) -> str:
        """Lo que no cambia durante la reunión → va en caché de prompt."""
        partes = [
            f"# Tu rol: {self.rol.nombre}\n{self.rol.instrucciones}",
            "# " + REGLAS.format(propietario=self.sesion.propietario),
            f"# Sesión\n{self.sesion.resumen()}",
            f"# Fuentes de memoria conectadas\n{self.memoria.describir()}",
        ]
        if self.documentos_clave:
            partes.append(f"# Documentos clave del proceso (texto íntegro)\n{self.documentos_clave}")
        return "\n\n".join(partes)

    def _ventana(self) -> str:
        lineas, total = [], 0
        for i in reversed(self.transcripcion):
            total += len(i.texto)
            if total > self.ventana_caracteres:
                break
            lineas.append(i.linea())
        return "\n".join(reversed(lineas))

    def _alertas_previas(self) -> str:
        return "\n".join(f"- [{a['tipo']}] {a['titulo']}" for a in self.alertas[-25:]) or "(ninguna)"

    @staticmethod
    def _bloque_memoria(fragmentos: list[Fragmento]) -> str:
        return "\n\n".join(f"{f.cita()}\n{f.texto}" for f in fragmentos) or "(sin resultados)"

    # ------------------------------------------------------------------ #
    # Entrada
    # ------------------------------------------------------------------ #
    def recibir(self, intervencion: Intervencion) -> None:
        with self._lock:
            self.transcripcion.append(intervencion)
            if self._t_ultimo_analisis is None:
                self._t_ultimo_analisis = intervencion.t
        for s in self.salidas:
            getattr(s, "transcripcion", lambda _i: None)(intervencion)

        if self._es_propietario(intervencion.hablante):
            orden = self.orden_para_mi(intervencion.texto)
            if orden is not None:
                self._orden_de_voz(orden)
                return
        self.pantallas.narracion(intervencion)
        if self._toca_analizar():
            self.disparar_analisis()

    def orden_para_mi(self, texto: str) -> str | None:
        """Si la frase empieza llamando al asistente por su nombre, devuelve la orden.

        Tolera "Oye <nombre>, ..." y errores de la transcripción ("Atenea" → "Atenia").
        """
        palabras = texto.strip().split()
        inicio = 1 if len(palabras) > 1 and _plano(palabras[0]) in LLAMADOS else 0
        for nombre in self.nombres:
            n = len(nombre.split())
            dicho = _plano(" ".join(palabras[inicio:inicio + n]))
            buscado = _plano(nombre)
            if not dicho or not buscado:
                continue
            if dicho == buscado or (len(buscado) > 4 and SequenceMatcher(None, dicho, buscado).ratio() >= 0.8):
                return " ".join(palabras[inicio + n:]).lstrip(",:;. ")
        return None

    def _orden_de_voz(self, orden: str) -> None:
        """'Copiloto, verifica eso' · 'Copiloto, instrucción: ...' · 'Copiloto, ¿...?'"""
        bajo = orden.lower()
        try:
            if bajo.startswith(("instrucción", "instruccion")):
                self.agregar_instruccion(re.sub(r"^instrucci[oó]n[:,]?\s*", "", orden, flags=re.I))
            elif bajo.startswith(("verifica", "revisa si", "comprueba")):
                resto = re.sub(r"^(verifica|revisa si|comprueba)( (eso|esto|lo que dijo [^,:]+))?[:,]?\s*",
                               "", orden, flags=re.I).strip(" .,:;¿?¡!")
                if len(resto) >= 4:
                    self.verificar_afirmacion(self.sesion.propietario, resto, pedido=True)
                elif (ultima := self._ultima_de_otro()) is not None:
                    self.verificar_afirmacion(ultima.hablante, ultima.texto, pedido=True)
            elif orden:
                self.preguntar(orden)
        except PresupuestoAgotado:
            pass  # ya se avisó
        except Exception:
            log.exception("No se pudo atender la orden; la reunión sigue.")

    def _ultima_de_otro(self) -> Intervencion | None:
        return next((i for i in reversed(self.transcripcion)
                     if not self._es_propietario(i.hablante) and i.hablante != "Pantalla compartida"), None)

    def _es_propietario(self, hablante: str) -> bool:
        return hablante.lower().startswith(self.sesion.propietario.lower())

    def _toca_analizar(self) -> bool:
        nuevo = sum(len(i.texto) for i in self.transcripcion[self._indice_analizado:])
        paso = self.transcripcion[-1].t - (self._t_ultimo_analisis or 0.0)
        cada = self.cada_segundos
        if self.presupuesto is not None and self.presupuesto.fraccion() >= 0.8:
            cada *= 2   # queda poco presupuesto: analiza la mitad de seguido
        return nuevo >= self.min_caracteres and (paso >= cada or nuevo >= 4 * self.min_caracteres)

    def disparar_analisis(self) -> None:
        if self._analizando.is_set():
            return  # ya hay un análisis en curso; lo nuevo entra en el siguiente
        self._analizando.set()
        if self.en_segundo_plano:
            threading.Thread(target=self._analizar_seguro, daemon=True).start()
        else:
            self._analizar_seguro()

    def _analizar_seguro(self) -> None:
        try:
            with como("analisis"):
                self.analizar()
        except PresupuestoAgotado:
            log.info("Sin presupuesto para analizar este tramo.")
        except RespuestaRechazada as exc:
            log.warning("Análisis rechazado por el modelo: %s", exc)
        except Exception:
            log.exception("Fallo en el análisis; la reunión sigue.")
        finally:
            self._analizando.clear()

    # ------------------------------------------------------------------ #
    # Análisis en vivo
    # ------------------------------------------------------------------ #
    def analizar(self) -> list[dict]:
        with self._lock:
            hasta = len(self.transcripcion)
            nuevo = "\n".join(i.linea() for i in self.transcripcion[self._indice_analizado:hasta])
            ventana = self._ventana()
            self._indice_analizado = hasta
            if hasta:
                self._t_ultimo_analisis = self.transcripcion[hasta - 1].t
        if not nuevo.strip():
            return []

        fragmentos = self.memoria.buscar(nuevo[-1500:])
        mensaje = (
            f"{self._bloque_instrucciones()}"
            f"## Alertas ya dadas\n{self._alertas_previas()}\n\n"
            f"## Afirmaciones ya verificadas o en verificación\n{self._afirmaciones_previas()}\n\n"
            f"## Memoria de BetaGroup relevante a este tramo\n{self._bloque_memoria(fragmentos)}\n\n"
            f"{self._bloque_pantalla()}"
            f"## Conversación reciente (contexto)\n{ventana}\n\n"
            f"## Tramo NUEVO a analizar\n{nuevo}"
        )
        datos = self.llm.json(sistema="Eres el copiloto privado de BetaGroup en una reunión en curso.",
                              contexto_estable=self.contexto_estable(), mensaje=mensaje,
                              esquema=ESQUEMA_ANALISIS, esfuerzo="low", max_tokens=4000)

        alertas = verificar_alertas(datos.get("alertas", []),
                                    corpus_exacto=f"{self.documentos_clave}\n{ventana}\n"
                                                  + "\n".join(f.texto for f in fragmentos),
                                    corpus_difuso=[f.texto for f in fragmentos] + [ventana])
        return self.publicar(alertas, datos.get("apuntes", []), datos.get("afirmaciones_a_verificar", []))

    def publicar(self, alertas: list[dict], apuntes: list[str], afirmaciones: list[dict]) -> list[dict]:
        """Entrega alertas y apuntes nuevos, y manda a verificar lo que importa."""
        with self._lock:
            nuevas = [a for a in alertas if not self._repetida(a)]
            for a in nuevas:
                a["t"] = time.time()
                self.alertas.append(a)
        for a in nuevas:
            for s in self.salidas:
                s.alerta(a)
        for apunte in apuntes:
            self.apuntes.append(apunte)
            for s in self.salidas:
                getattr(s, "apunte", lambda _x: None)(apunte)
        # Con poco presupuesto, sólo se verifica por cuenta propia lo de prioridad alta.
        prioridades = ("alta",) if self.presupuesto and self.presupuesto.fraccion() >= 0.6 else ("alta", "media")
        for af in afirmaciones:
            if af["prioridad"] in prioridades and not self._es_propietario(af["quien"]):
                self.verificar_afirmacion(af["quien"], af["afirmacion"])
        return nuevas

    def _bloque_pantalla(self) -> str:
        p = self.pantallas.actual
        if p is None or p.sin_contenido():
            return ""
        return (f"## En pantalla ahora (pantalla {p.n})\n"
                f"{p.que_muestra or '(aún sin leer; la crítica de la pantalla llega aparte)'}\n\n")

    def _repetida(self, alerta: dict) -> bool:
        titulo = alerta["titulo"].lower()
        return any(SequenceMatcher(None, titulo, a["titulo"].lower()).ratio() > 0.8
                   for a in self.alertas)

    # ------------------------------------------------------------------ #
    # Preguntas directas ("copiloto, ¿qué dice el pliego de las garantías?")
    # ------------------------------------------------------------------ #
    def preguntar(self, pregunta: str) -> dict:
        fragmentos = self.memoria.buscar(pregunta)
        mensaje = (f"{self._bloque_instrucciones()}"
                   f"## Memoria relevante\n{self._bloque_memoria(fragmentos)}\n\n"
                   f"## Conversación reciente\n{self._ventana()}\n\n"
                   f"## Pregunta de {self.sesion.propietario}\n{pregunta}\n\n"
                   "Responde en 1-4 frases, directo, con evidencia textual si la hay.")
        datos = self.llm.json(sistema="Eres el copiloto privado de BetaGroup en una reunión en curso.",
                              contexto_estable=self.contexto_estable(), mensaje=mensaje,
                              esquema=ESQUEMA_RESPUESTA, esfuerzo="low", max_tokens=2000)
        verif = verificar_alertas([{"tipo": "dato", "evidencias": datos.get("evidencias", [])}],
                                  corpus_exacto=f"{self.documentos_clave}\n{self._ventana()}\n"
                                                + "\n".join(f.texto for f in fragmentos),
                                  corpus_difuso=[f.texto for f in fragmentos])[0]
        datos["evidencias"] = verif["evidencias"]
        datos["citas_descartadas"] = verif["citas_descartadas"]
        for s in self.salidas:
            s.respuesta(pregunta, datos)
        return datos

    # ------------------------------------------------------------------ #
    # Ver: lo que se comparte en pantalla
    # ------------------------------------------------------------------ #
    def ver_pantalla(self, imagen: bytes, tipo_mime: str = "image/png", t: float | None = None,
                     miniatura=None):
        """Cambió lo que se comparte. No gasta nada todavía: la diapositiva se critica
        junto con lo que se diga de ella (ver pantallas.py)."""
        return self.pantallas.nueva(imagen, tipo_mime, t, miniatura)

    # ------------------------------------------------------------------ #
    # Cambio de sombrero en plena reunión
    # ------------------------------------------------------------------ #
    def cambiar_rol(self, rol_id: str) -> None:
        if rol_id not in self.roles:
            raise KeyError(f"Rol desconocido: {rol_id}. Disponibles: {', '.join(self.roles)}")
        self.rol = self.roles[rol_id]
        self.sesion.rol = rol_id

    def terminar(self) -> None:
        """Analiza lo que quedó pendiente y espera las verificaciones en curso."""
        self.pantallas.terminar()
        while self._analizando.is_set():
            time.sleep(0.2)
        if self._indice_analizado < len(self.transcripcion):
            self._analizando.set()
            self._analizar_seguro()
        for f in list(self._investigaciones):
            try:
                f.result(timeout=180)
            except Exception:
                pass

    # ------------------------------------------------------------------ #
    # Instrucciones: antes o en mitad de la reunión
    # ------------------------------------------------------------------ #
    def agregar_instruccion(self, instruccion: str) -> None:
        instruccion = instruccion.strip()
        if instruccion:
            self.instrucciones.append(instruccion)
            for s in self.salidas:
                getattr(s, "instruccion", lambda _x: None)(instruccion)

    def _bloque_instrucciones(self) -> str:
        if not self.instrucciones:
            return ""
        return (f"## Instrucciones vigentes de {self.sesion.propietario} (mandan)\n"
                + "\n".join(f"- {i}" for i in self.instrucciones) + "\n\n")

    # ------------------------------------------------------------------ #
    # Verificación de afirmaciones ("¿eso es cierto?")
    # ------------------------------------------------------------------ #
    def _afirmaciones_previas(self) -> str:
        return "\n".join(f"- {a}" for a in self._en_investigacion[-25:]) or "(ninguna)"

    def verificar_afirmacion(self, quien: str, afirmacion: str, pedido: bool = False) -> Future | None:
        """Lanza una investigación (en paralelo con la reunión) y avisa cuando hay veredicto.

        `pedido=True` cuando la pide el dueño: puede usar la reserva del presupuesto."""
        from .investigador import misma_afirmacion

        if self.investigador is None:
            return None
        with self._lock:
            if any(misma_afirmacion(afirmacion, a) for a in self._en_investigacion):
                return None
            self._en_investigacion.append(afirmacion)
        for s in self.salidas:
            getattr(s, "investigando", lambda _q, _a: None)(quien, afirmacion)
        tipo = "pedido" if pedido else "investigacion"
        if self.en_segundo_plano:
            futuro = self._pool_investigacion.submit(self._investigar, quien, afirmacion, tipo)
        else:
            futuro = Future()
            futuro.set_result(self._investigar(quien, afirmacion, tipo))
        self._investigaciones.append(futuro)
        return futuro

    def _investigar(self, quien: str, afirmacion: str, tipo: str = "investigacion") -> dict | None:
        try:
            with como(tipo):
                v = self.investigador.investigar(quien, afirmacion, self.contexto_estable(),
                                                 self._ventana(), self.instrucciones)
        except PresupuestoAgotado:
            log.info("Sin presupuesto para verificar «%s».", afirmacion)
            return None
        except Exception:
            log.exception("La verificación de «%s» falló; la reunión sigue.", afirmacion)
            return None
        v["t"] = time.time()
        self.veredictos.append(v)
        for s in self.salidas:
            getattr(s, "veredicto", lambda _v: None)(v)
        return v

    # ------------------------------------------------------------------ #
    # Avisos del sistema (presupuesto, etc.)
    # ------------------------------------------------------------------ #
    def avisar(self, mensaje: str) -> None:
        for s in self.salidas:
            getattr(s, "aviso", lambda _m: None)(mensaje)
