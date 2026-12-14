"""Voz del copiloto con ElevenLabs.

El copiloto te habla AL OÍDO (audífono), no a la reunión: sólo las alertas de
prioridad alta y las respuestas a tus preguntas, en frases cortas. Que hable
en la reunión para todos queda para después, cuando haya métricas de precisión.

Configuración:
  ELEVENLABS_API_KEY   (en el entorno de Claude Code la pone el proxy)
  ELEVENLABS_VOICE_ID  voz a usar; elige una colombiana/latina en la Voice Library
  ELEVENLABS_MODEL     eleven_flash_v2_5 (rápido, en vivo) | eleven_multilingual_v2
                       (más natural) | eleven_v3 (la más expresiva)
"""
from __future__ import annotations

import os
import queue
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

API = "https://api.elevenlabs.io/v1/text-to-speech/{voz}"
VOZ_POR_DEFECTO = "21m00Tcm4TlvDq8ikWAM"  # voz prediseñada; cámbiala por una en español
REPRODUCTORES = [["afplay"], ["mpg123", "-q"], ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet"]]


def sintetizar(texto: str, voz: str | None = None, modelo: str | None = None) -> bytes:
    """Texto → MP3 con ElevenLabs."""
    import requests

    r = requests.post(
        API.format(voz=voz or os.getenv("ELEVENLABS_VOICE_ID", VOZ_POR_DEFECTO)),
        params={"output_format": "mp3_44100_128"},
        headers={"xi-api-key": os.getenv("ELEVENLABS_API_KEY", "sk_placeholder"),
                 "Content-Type": "application/json"},
        json={"text": texto, "model_id": modelo or os.getenv("ELEVENLABS_MODEL", "eleven_flash_v2_5"),
              "language_code": "es",
              "voice_settings": {"stability": 0.5, "similarity_boost": 0.75, "speed": 1.05}},
        timeout=30,
    )
    if r.status_code != 200:
        raise RuntimeError(f"ElevenLabs respondió {r.status_code}: {r.text[:300]}")
    return r.content


def reproducir(mp3: bytes) -> bool:
    for cmd in REPRODUCTORES:
        if shutil.which(cmd[0]):
            with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
                f.write(mp3)
            try:
                subprocess.run(cmd + [f.name], check=False, timeout=120)
            finally:
                Path(f.name).unlink(missing_ok=True)
            return True
    return False


def frase_de_alerta(a: dict) -> str:
    """Lo que se dice al oído: corto, para entenderlo sin perder el hilo de la reunión."""
    frase = a["titulo"].rstrip(".") + "."
    if a.get("sugerencia_para_decir"):
        frase += f" Puedes decir: {a['sugerencia_para_decir']}"
    return frase


class Voz:
    """Salida de voz con cola: nunca bloquea al motor y no se pisa a sí misma."""

    def __init__(self, prioridad_minima: str = "alta", directorio_audios: str | Path | None = None):
        self.niveles = {"alta"} if prioridad_minima == "alta" else {"alta", "media"}
        self.directorio = Path(directorio_audios) if directorio_audios else None
        self._cola: queue.Queue[str] = queue.Queue()
        self._n = 0
        threading.Thread(target=self._trabajar, daemon=True).start()

    def _trabajar(self) -> None:
        while True:
            texto = self._cola.get()
            try:
                mp3 = sintetizar(texto)
                if self.directorio:
                    self.directorio.mkdir(parents=True, exist_ok=True)
                    self._n += 1
                    (self.directorio / f"voz_{self._n:03d}.mp3").write_bytes(mp3)
                reproducir(mp3)
            except Exception as exc:  # la voz es un extra: si falla, la reunión sigue
                print(f"   (voz no disponible: {exc})", flush=True)

    def alerta(self, a: dict) -> None:
        if a["prioridad"] in self.niveles and not a.get("verificar"):
            self._cola.put(frase_de_alerta(a))

    def respuesta(self, pregunta: str, datos: dict) -> None:
        self._cola.put(datos["respuesta"])

    def veredicto(self, v: dict) -> None:
        # Al oído sólo lo accionable: el veredicto y la pregunta para desarmarla.
        if v["veredicto"] in ("falso", "exagerado", "parcialmente_cierto", "cierto") and v.get("evidencias"):
            frase = v["resumen"]
            if v.get("pregunta_para_desarmarla") and v["veredicto"] != "cierto":
                frase += f" Pregunta: {v['pregunta_para_desarmarla']}"
            self._cola.put(frase)
