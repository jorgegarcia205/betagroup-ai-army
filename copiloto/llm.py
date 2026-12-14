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


class ClienteClaude:
    def __init__(self, modelo: str = MODELO):
        import anthropic  # import diferido: las pruebas no necesitan el SDK

        self._anthropic = anthropic
        self.cliente = anthropic.Anthropic()
        self.modelo = modelo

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

        respuesta = self.cliente.beta.messages.create(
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

        respuesta = self.cliente.beta.messages.create(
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
