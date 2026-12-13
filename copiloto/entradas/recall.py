"""Entrada por Recall.ai: un bot que entra a Google Meet, Zoom o Microsoft Teams.

Por qué Recall.ai: una sola API para las tres plataformas, con transcripción
en tiempo real (~US$0,50/h de bot + ~US$0,15/h de transcripción, precios 2026).
Construir bots propios por plataforma no es donde está nuestra ventaja.

Cómo funciona:
  1. `crear_bot(url_reunion, url_webhook)` envía el bot a la reunión.
  2. Recall.ai manda cada frase transcrita (evento `transcript.data`) a
     nuestro webhook → `servidor_webhook` la convierte en `Intervencion`.
  3. El bot entra VISIBLE y anuncia en el chat que está tomando notas
     (consentimiento; ver "Privacidad" en el README).

Requisitos: RECALL_API_KEY, RECALL_REGION (us-east-1 por defecto) y una URL
pública que apunte al webhook (en pruebas: `ngrok http 8787`).

NOTA: los nombres de campos siguen la API v1 de Recall.ai tal como estaba
documentada al escribir esto; verifícalos contra docs.recall.ai antes de la
primera reunión real (sobre todo `recording_config` y el formato del evento).
"""
from __future__ import annotations

import json
import logging
import os
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from ..motor import Intervencion, Motor

log = logging.getLogger(__name__)

AVISO_CHAT = ("Hola, soy el asistente de BetaGroup. Estoy transcribiendo y tomando notas "
              "de esta reunión para {propietario}. Si alguien prefiere que no, avísenle y salgo.")


def _base() -> str:
    return f"https://{os.getenv('RECALL_REGION', 'us-east-1')}.recall.ai/api/v1"


def _cabeceras() -> dict:
    llave = os.environ["RECALL_API_KEY"]
    prefijo = os.getenv("RECALL_AUTH_PREFIX", "Token")
    return {"Authorization": f"{prefijo} {llave}".strip(), "Content-Type": "application/json"}


def crear_bot(url_reunion: str, url_webhook: str, nombre_bot: str = "Copiloto BetaGroup",
              propietario: str = "Jorge", idioma: str = "es") -> dict:
    import requests

    cuerpo = {
        "meeting_url": url_reunion,
        "bot_name": nombre_bot,
        "recording_config": {
            "transcript": {"provider": {"recallai_streaming": {"language_code": idioma}}},
            "realtime_endpoints": [
                {"type": "webhook", "url": url_webhook, "events": ["transcript.data"]}
            ],
        },
        "chat": {"on_bot_join": {"send_to": "everyone",
                                 "message": AVISO_CHAT.format(propietario=propietario)}},
    }
    r = requests.post(f"{_base()}/bot/", headers=_cabeceras(), json=cuerpo, timeout=20)
    r.raise_for_status()
    return r.json()


def sacar_bot(bot_id: str) -> None:
    import requests

    requests.post(f"{_base()}/bot/{bot_id}/leave_call/", headers=_cabeceras(), timeout=20)


def evento_a_intervencion(evento: dict) -> Intervencion | None:
    """Convierte un evento `transcript.data` de Recall.ai en una Intervencion."""
    if evento.get("event") != "transcript.data":
        return None
    datos = evento.get("data", {}).get("data", {})
    palabras = datos.get("words") or []
    texto = " ".join(w.get("text", "") for w in palabras).strip()
    if not texto:
        return None
    quien = (datos.get("participant") or {}).get("name") or "Participante"
    return Intervencion(quien, texto)


def servidor_webhook(motor: Motor, puerto: int = 8787, token: str | None = None) -> tuple[ThreadingHTTPServer, str]:
    """Levanta el receptor. Devuelve (servidor, token). La URL pública debe
    terminar en `/recall?token=<token>`: así rechazamos llamadas ajenas."""
    token = token or secrets.token_urlsafe(16)

    class Receptor(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 (nombre exigido por http.server)
            url = urlparse(self.path)
            if url.path != "/recall" or parse_qs(url.query).get("token", [""])[0] != token:
                self.send_response(403)
                self.end_headers()
                return
            largo = int(self.headers.get("Content-Length", 0))
            try:
                evento = json.loads(self.rfile.read(largo) or b"{}")
                if (i := evento_a_intervencion(evento)) is not None:
                    motor.recibir(i)
            except Exception:
                log.exception("Evento de Recall.ai inválido")
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):  # silencio en consola
            pass

    servidor = ThreadingHTTPServer(("0.0.0.0", puerto), Receptor)
    return servidor, token
