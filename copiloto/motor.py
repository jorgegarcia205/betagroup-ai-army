"""Motor en vivo del copiloto.

Flujo por ciclo (cada ~25 s de conversación nueva, o al instante si Jorge
pregunta algo):

    transcripción reciente ─┐
    memoria (fuentes)  ─────┼─► Claude (rol + documentos clave en caché)
    alertas ya dadas ───────┘          │
                                       ▼
                         verificador de citas (determinista)
                                       │
                                       ▼
                    salidas privadas: consola · Telegram · registro

El copiloto NO habla en la reunión: le susurra a su dueño. Hablar en voz alta
queda para una versión posterior, cuando haya métricas de precisión.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from .llm import LLM, RespuestaRechazada
from .memoria import Carpeta, Fragmento, Memoria
from .roles import Rol
from .sesion import Sesion
from .verificador import verificar_alertas

log = logging.getLogger(__name__)

TIPOS_ALERTA = ["riesgo_legal", "riesgo_financiero", "contradiccion", "brecha_tecnica",
                "compromiso", "pregunta_sugerida", "dato", "oportunidad"]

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
    },
    "required": ["alertas", "apuntes"],
    "additionalProperties": False,
}

ESQUEMA_RESPUESTA = {
    "type": "object",
    "properties": {
        "respuesta": {"type": "string"},
        "evidencias": ESQUEMA_ANALISIS["properties"]["alertas"]["items"]["properties"]["evidencias"],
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
   una palabra dudosa."""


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
                 ventana_caracteres: int = 5000, en_segundo_plano: bool = True):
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

        self.documentos_clave = ""
        if sesion.documentos:
            carpeta = Carpeta("documentos", sesion.documentos, "Documentos del proceso")
            self.documentos_clave = carpeta.texto_completo(sesion.limite_documentos_clave)
            self.memoria.fuentes.insert(0, carpeta)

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

        texto = intervencion.texto.strip()
        if self._es_propietario(intervencion.hablante) and texto.lower().startswith("copiloto"):
            pregunta = texto.split(" ", 1)[1] if " " in texto else texto
            try:
                self.preguntar(pregunta)
            except Exception:
                log.exception("No se pudo responder la pregunta; la reunión sigue.")
            return
        if self._toca_analizar():
            self.disparar_analisis()

    def _es_propietario(self, hablante: str) -> bool:
        return hablante.lower().startswith(self.sesion.propietario.lower())

    def _toca_analizar(self) -> bool:
        nuevo = sum(len(i.texto) for i in self.transcripcion[self._indice_analizado:])
        paso = self.transcripcion[-1].t - (self._t_ultimo_analisis or 0.0)
        return nuevo >= self.min_caracteres and (paso >= self.cada_segundos or nuevo >= 4 * self.min_caracteres)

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
            self.analizar()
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
            f"## Alertas ya dadas\n{self._alertas_previas()}\n\n"
            f"## Memoria de BetaGroup relevante a este tramo\n{self._bloque_memoria(fragmentos)}\n\n"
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
        nuevas = [a for a in alertas if not self._repetida(a)]
        for a in nuevas:
            a["t"] = time.time()
            self.alertas.append(a)
            for s in self.salidas:
                s.alerta(a)
        for apunte in datos.get("apuntes", []):
            self.apuntes.append(apunte)
            for s in self.salidas:
                getattr(s, "apunte", lambda _x: None)(apunte)
        return nuevas

    def _repetida(self, alerta: dict) -> bool:
        titulo = alerta["titulo"].lower()
        return any(SequenceMatcher(None, titulo, a["titulo"].lower()).ratio() > 0.8
                   for a in self.alertas)

    # ------------------------------------------------------------------ #
    # Preguntas directas ("copiloto, ¿qué dice el pliego de las garantías?")
    # ------------------------------------------------------------------ #
    def preguntar(self, pregunta: str) -> dict:
        fragmentos = self.memoria.buscar(pregunta)
        mensaje = (f"## Memoria relevante\n{self._bloque_memoria(fragmentos)}\n\n"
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
    def ver_pantalla(self, imagen: bytes, tipo_mime: str = "image/png") -> str:
        """Transcribe lo que se comparte en pantalla y lo mete a la conversación,
        para que el análisis lo cruce con lo dicho y con la memoria."""
        descripcion = self.llm.describir_imagen(
            imagen=imagen, tipo_mime=tipo_mime,
            instruccion=("Esto se está compartiendo en pantalla en una reunión de BetaGroup. "
                         "Transcribe textualmente lo importante (títulos, cifras, fechas, "
                         "cláusulas, tablas) y en una línea di qué es. Sin opiniones."))
        self.recibir(Intervencion("Pantalla compartida", descripcion))
        return descripcion

    # ------------------------------------------------------------------ #
    # Cambio de sombrero en plena reunión
    # ------------------------------------------------------------------ #
    def cambiar_rol(self, rol_id: str) -> None:
        if rol_id not in self.roles:
            raise KeyError(f"Rol desconocido: {rol_id}. Disponibles: {', '.join(self.roles)}")
        self.rol = self.roles[rol_id]
        self.sesion.rol = rol_id

    def terminar(self) -> None:
        """Analiza lo que quedó pendiente al cerrar la reunión."""
        while self._analizando.is_set():
            time.sleep(0.2)
        if self._indice_analizado < len(self.transcripcion):
            self._analizando.set()
            self._analizar_seguro()
