"""Cliente de Claude para el copiloto.

Un solo punto de entrada (`ClienteClaude.json`) que:
  - pide salida estructurada (JSON Schema) para que el motor nunca tenga que
    "adivinar" el formato de la respuesta;
  - usa caché de prompt sobre el bloque estable (rol + documentos clave), que
    se repite en cada llamada de la reunión y es lo que más tokens pesa;
  - activa el respaldo del lado del servidor (`fallbacks="default"`): si el
    modelo declina una solicitud, la API la reintenta en el modelo recomendado
    en la misma llamada;
  - maneja `stop_reason == "refusal"` antes de leer el contenido.

El motor y las pruebas dependen sólo del protocolo `LLM` (un método `json`),
así que se puede sustituir por un doble de pruebas sin tocar red.
"""
from __future__ import annotations

import json
import os
from typing import Any, Protocol

MODELO = os.getenv("COPILOTO_MODELO", "claude-opus-5-5")
BETA_FALLBACK = "server-side-fallback-2026-07-01"


class RespuestaRechazada(RuntimeError):
    """El modelo (y su respaldo) declinó la solicitud."""


class LLM(Protocol):
    def json(self, *, sistema: str, contexto_estable: str, mensaje: "str | list[dict]",
             esquema: dict, esfuerzo: str = "low", max_tokens: int = 4000) -> dict: ...

    def describir_imagen(self, *, imagen: bytes, tipo_mime: str, instruccion: str) -> str: ...

    def investigar(self, *, sistema: str, contexto_estable: str, mensaje: str,
                   herramientas: list[dict], ejecutar, esquema: dict, esfuerzo: str = "medium",
                   limite_segundos: float = 75.0, max_pasos: int = 12) -> tuple[dict, set[str]]: ...


class ClienteClaude:
    def __init__(self, modelo: str = MODELO, presupuesto=None):
        import anthropic  # import diferido: las pruebas no necesitan el SDK

        self._anthropic = anthropic
        self.cliente = anthropic.Anthropic()
        self.modelo = modelo
        self.presupuesto = presupuesto   # Presupuesto: tope de llamadas por reunión

    def _crear(self, **kwargs):
        """Toda llamada pasa por aquí: se cobra del presupuesto y se anotan los tokens."""
        if self.presupuesto is not None:
            self.presupuesto.gastar()
        respuesta = self.cliente.beta.messages.create(**kwargs)
        if self.presupuesto is not None:
            self.presupuesto.registrar_uso(getattr(respuesta, "usage", None))
        return respuesta

    def json(self, *, sistema: str, contexto_estable: str, mensaje: "str | list[dict]",
             esquema: dict, esfuerzo: str = "low", max_tokens: int = 4000) -> dict:
        """`mensaje` puede ser texto o bloques de contenido (PDF, imágenes + texto)."""
        bloques_sistema: list[dict[str, Any]] = [{"type": "text", "text": sistema}]
        if contexto_estable:
            # Bloque estable (rol + documentos clave de la sesión) → se cachea.
            bloques_sistema.append({
                "type": "text",
                "text": contexto_estable,
                "cache_control": {"type": "ephemeral", "ttl": "1h"},
            })

        respuesta = self._crear(
            model=self.modelo,
            max_tokens=max_tokens,
            system=bloques_sistema,
            messages=[{"role": "user", "content": mensaje}],
            output_config={
                "effort": esfuerzo,
                "format": {"type": "json_schema", "schema": esquema},
            },
            betas=[BETA_FALLBACK],
            fallbacks="default",
        )

        if respuesta.stop_reason == "refusal":
            detalle = getattr(respuesta, "stop_details", None)
            raise RespuestaRechazada(str(getattr(detalle, "category", "sin categoría")))
        if respuesta.stop_reason == "max_tokens":
            raise RuntimeError("Respuesta truncada (max_tokens); súbelo en la llamada.")

        texto = next((b.text for b in respuesta.content if b.type == "text"), "")
        return json.loads(texto)

    def describir_imagen(self, *, imagen: bytes, tipo_mime: str, instruccion: str) -> str:
        """Lee una captura de lo que se comparte en pantalla (diapositiva, pliego, Excel)."""
        import base64

        respuesta = self._crear(
            model=self.modelo,
            max_tokens=3000,
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": tipo_mime,
                                             "data": base64.standard_b64encode(imagen).decode()}},
                {"type": "text", "text": instruccion},
            ]}],
            output_config={"effort": "low"},
            betas=[BETA_FALLBACK],
            fallbacks="default",
        )
        if respuesta.stop_reason == "refusal":
            raise RespuestaRechazada("imagen")
        return next((b.text for b in respuesta.content if b.type == "text"), "")

    def investigar(self, *, sistema: str, contexto_estable: str, mensaje: str,
                   herramientas: list[dict], ejecutar, esquema: dict, esfuerzo: str = "medium",
                   limite_segundos: float = 75.0, max_pasos: int = 12) -> tuple[dict, set[str]]:
        """Ciclo con herramientas: Claude investiga y termina con un JSON según `esquema`.

        `ejecutar(nombre, entrada) -> str` corre las herramientas propias (memoria,
        documentos, SECOP). La búsqueda web, si viene en `herramientas`, corre en los
        servidores de Anthropic. Devuelve (veredicto, urls_web_vistas) para que el
        verificador sólo acepte enlaces que la búsqueda realmente devolvió.
        """
        import time

        bloques_sistema: list[dict[str, Any]] = [{"type": "text", "text": sistema}]
        if contexto_estable:
            bloques_sistema.append({"type": "text", "text": contexto_estable,
                                    "cache_control": {"type": "ephemeral", "ttl": "1h"}})
        mensajes: list[dict[str, Any]] = [{"role": "user", "content": mensaje}]
        urls: set[str] = set()
        contenedor = None
        inicio = time.monotonic()
        aviso_dado = False

        for paso in range(max_pasos + 3):
            extra = {"container": contenedor} if contenedor else {}
            r = self._crear(
                model=self.modelo, max_tokens=8000, system=bloques_sistema, messages=mensajes,
                tools=herramientas,
                output_config={"effort": esfuerzo, "format": {"type": "json_schema", "schema": esquema}},
                betas=[BETA_FALLBACK], fallbacks="default", **extra,
            )
            if getattr(r, "container", None) is not None:
                contenedor = r.container.id
            for b in r.content:  # enlaces que la búsqueda web devolvió de verdad
                if b.type == "web_search_tool_result" and isinstance(b.content, list):
                    urls.update(x.url for x in b.content if getattr(x, "url", None))

            if r.stop_reason == "refusal":
                raise RespuestaRechazada("investigación")
            mensajes.append({"role": "assistant", "content": r.content})
            if r.stop_reason == "pause_turn":
                continue
            if r.stop_reason != "tool_use":
                texto = next((b.text for b in r.content if b.type == "text"), "")
                return json.loads(texto), urls

            resultados: list[dict[str, Any]] = []
            for b in r.content:
                if b.type == "tool_use":
                    try:
                        salida, error = ejecutar(b.name, b.input), False
                    except Exception as exc:  # el error vuelve a Claude para que corrija
                        salida, error = f"Error: {exc}", True
                    resultados.append({"type": "tool_result", "tool_use_id": b.id,
                                       "content": salida, "is_error": error})
            poco_presupuesto = self.presupuesto is not None and self.presupuesto.restantes() <= 2
            if not aviso_dado and (time.monotonic() - inicio > limite_segundos or paso >= max_pasos
                                   or poco_presupuesto):
                resultados.append({"type": "text", "text": (
                    "Se acabó el tiempo: la reunión sigue. No uses más herramientas; da ya tu "
                    "veredicto con lo que encontraste (usa 'sin_verificar' si no alcanza).")})
                aviso_dado = True
            mensajes.append({"role": "user", "content": resultados})

        raise RuntimeError("La investigación no terminó en el número máximo de pasos.")
