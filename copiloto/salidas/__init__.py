"""Canales privados por los que el copiloto le habla a su dueño.

- Consola: panel en la terminal durante la reunión.
- Telegram: alertas medias/altas al celular (el Army ya usa Telegram).
- RegistroJSONL: todo queda registrado (transcripción, alertas, apuntes) para
  el acta, la auditoría y para medir la precisión del copiloto.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

ICONOS = {"riesgo_legal": "⚖️", "riesgo_financiero": "💰", "contradiccion": "⚠️",
          "brecha_tecnica": "🛠️", "compromiso": "📌", "pregunta_sugerida": "❓",
          "dato": "📎", "oportunidad": "🎯", "lectura_de_la_mesa": "🧠",
          "dice_vs_muestra": "🔀", "dato_sin_soporte": "🧮", "omision": "🕳️", "argumento_debil": "🪶"}
NOTA = {"solida": "SÓLIDA", "discutible": "DISCUTIBLE", "floja": "FLOJA", "enganosa": "ENGAÑOSA"}
COLOR = {"alta": "\033[1;31m", "media": "\033[1;33m", "baja": "\033[2m"}
FIN = "\033[0m"


def formatear_alerta(a: dict, color: bool = False) -> str:
    icono = ICONOS.get(a["tipo"], "•")
    cabeza = f"{icono} [{a['prioridad'].upper()}] {a['titulo']}"
    if a.get("verificar"):
        cabeza += "  (SIN CITA VERIFICABLE: verificar)"
    if color:
        cabeza = f"{COLOR.get(a['prioridad'], '')}{cabeza}{FIN}"
    lineas = [cabeza, f"   {a['mensaje']}"]
    if a.get("sugerencia_para_decir"):
        lineas.append(f"   💬 Puedes decir: «{a['sugerencia_para_decir']}»")
    for e in a.get("evidencias", []):
        lineas.append(f"   📄 {e['fuente']} · {e['ubicacion']}: “{e['cita_textual'][:220]}”")
    return "\n".join(lineas)


SELLO = {"cierto": "✅ CIERTO", "falso": "❌ FALSO", "exagerado": "📏 EXAGERADO",
         "parcialmente_cierto": "◐ PARCIALMENTE CIERTO", "sin_verificar": "❔ SIN VERIFICAR"}


def formatear_veredicto(v: dict) -> str:
    lineas = [f"🔎 {SELLO.get(v['veredicto'], v['veredicto'])} — {v['quien']}: «{v['afirmacion']}»",
              f"   {v['resumen']}"]
    if v.get("veredicto_original"):
        lineas.append(f"   (El análisis decía «{v['veredicto_original']}», pero sin cita verificable no se afirma.)")
    if v.get("contraargumento"):
        lineas.append(f"   🗣️ Responde: {v['contraargumento']}")
    if v.get("pregunta_para_desarmarla"):
        lineas.append(f"   ❓ Pregunta: «{v['pregunta_para_desarmarla']}»")
    for e in v.get("evidencias", [])[:4]:
        lineas.append(f"   📄 {e['fuente']} · {e['ubicacion']}: “{e['cita_textual'][:220]}”")
    if v.get("que_hice"):
        lineas.append("   🧪 Qué revisé: " + " → ".join(v["que_hice"][:6]))
    return "\n".join(lineas)


def formatear_pantalla(p: dict) -> str:
    cabeza = f"🖥️ Pantalla {p['n']}" + (" (va en curso)" if p.get("parcial") else "")
    if p.get("nota") in NOTA:
        cabeza += f" · {NOTA[p['nota']]}"
    lineas = [cabeza]
    if p.get("tesis"):
        lineas.append(f"   Quiere que creas: {p['tesis']}")
    return "\n".join(lineas)


class Consola:
    def __init__(self, mostrar_transcripcion: bool = True, color: bool = True):
        self.mostrar_transcripcion = mostrar_transcripcion
        self.color = color

    def transcripcion(self, i) -> None:
        if self.mostrar_transcripcion:
            print(f"\033[2m  {i.linea()}\033[0m" if self.color else f"  {i.linea()}", flush=True)

    def alerta(self, a: dict) -> None:
        print("\n" + formatear_alerta(a, self.color) + "\n", flush=True)

    def apunte(self, texto: str) -> None:
        print(f"   📝 {texto}", flush=True)

    def investigando(self, quien: str, afirmacion: str) -> None:
        print(f"   🔎 Verificando lo que dijo {quien}: «{afirmacion[:120]}»…", flush=True)

    def veredicto(self, v: dict) -> None:
        print("\n" + formatear_veredicto(v) + "\n", flush=True)

    def instruccion(self, texto: str) -> None:
        print(f"   🧭 Instrucción registrada: {texto}", flush=True)

    def pantalla(self, p: dict) -> None:
        print("\n" + formatear_pantalla(p), flush=True)

    def aviso(self, mensaje: str) -> None:
        print(f"   ⛽ {mensaje}", flush=True)

    def respuesta(self, pregunta: str, datos: dict) -> None:
        print(f"\n🤖 {pregunta}\n   {datos['respuesta']}", flush=True)
        for e in datos.get("evidencias", []):
            print(f"   📄 {e['fuente']} · {e['ubicacion']}: “{e['cita_textual'][:220]}”", flush=True)
        print(flush=True)


class Telegram:
    """Requiere TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID. Sólo alertas media/alta."""

    def __init__(self, prioridad_minima: str = "media"):
        self.token = os.getenv("TELEGRAM_BOT_TOKEN", "")
        self.chat = os.getenv("TELEGRAM_CHAT_ID", "")
        self.niveles = {"alta"} if prioridad_minima == "alta" else {"alta", "media"}

    def _enviar(self, texto: str) -> None:
        if not (self.token and self.chat):
            return
        import requests

        try:
            requests.post(f"https://api.telegram.org/bot{self.token}/sendMessage",
                          json={"chat_id": self.chat, "text": texto[:4000]}, timeout=5)
        except requests.RequestException:
            pass  # el canal de respaldo nunca tumba la reunión

    def alerta(self, a: dict) -> None:
        if a["prioridad"] in self.niveles and not a.get("verificar"):
            self._enviar(formatear_alerta(a))

    def respuesta(self, pregunta: str, datos: dict) -> None:
        self._enviar(f"🤖 {pregunta}\n{datos['respuesta']}")

    def veredicto(self, v: dict) -> None:
        self._enviar(formatear_veredicto(v))

    def pantalla(self, p: dict) -> None:
        if p.get("nota") in ("floja", "enganosa"):
            self._enviar(formatear_pantalla(p))

    def aviso(self, mensaje: str) -> None:
        self._enviar(f"⛽ {mensaje}")


class RegistroJSONL:
    def __init__(self, ruta: str | Path):
        self.ruta = Path(ruta)
        self.ruta.parent.mkdir(parents=True, exist_ok=True)

    def _escribir(self, tipo: str, datos) -> None:
        with self.ruta.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"t": time.time(), "tipo": tipo, "datos": datos}, ensure_ascii=False) + "\n")

    def transcripcion(self, i) -> None:
        self._escribir("transcripcion", {"hablante": i.hablante, "texto": i.texto, "t": i.t})

    def alerta(self, a: dict) -> None:
        self._escribir("alerta", a)

    def apunte(self, texto: str) -> None:
        self._escribir("apunte", texto)

    def respuesta(self, pregunta: str, datos: dict) -> None:
        self._escribir("respuesta", {"pregunta": pregunta, **datos})

    def veredicto(self, v: dict) -> None:
        self._escribir("veredicto", v)

    def instruccion(self, texto: str) -> None:
        self._escribir("instruccion", texto)

    def pantalla(self, p: dict) -> None:
        self._escribir("pantalla", p)

    def aviso(self, mensaje: str) -> None:
        self._escribir("aviso", mensaje)
