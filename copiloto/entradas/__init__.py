"""Entradas: de dónde llega lo que se dice en la reunión.

- archivo  : reproduce una transcripción (pruebas, o analizar una reunión ya hecha).
- consola  : escribir/pegar en vivo; también para preguntarle al copiloto.
- recall   : bot que entra a Meet/Zoom/Teams vía Recall.ai (ver recall.py).

Todas terminan llamando a `motor.recibir(Intervencion(...))`.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from ..motor import Intervencion, Motor

PATRON = re.compile(r"^\s*(?:\[?(?P<ts>\d{1,2}:\d{2}(?::\d{2})?)\]?\s*)?(?P<quien>[^:\[\]]{1,60}):\s*(?P<texto>.+)$")


def _segundos(ts: str | None) -> float | None:
    if not ts:
        return None
    partes = [int(p) for p in ts.split(":")]
    while len(partes) < 3:
        partes.insert(0, 0)
    h, m, s = partes
    return h * 3600 + m * 60 + s


def parsear_linea(linea: str) -> tuple[float | None, str, str] | None:
    """'[00:01:23] Ana (DPS): texto' → (83.0, 'Ana (DPS)', 'texto')."""
    m = PATRON.match(linea)
    if not m:
        return None
    return _segundos(m["ts"]), m["quien"].strip(), m["texto"].strip()


def desde_archivo(motor: Motor, ruta: str | Path, velocidad: float = 0.0) -> None:
    """Reproduce una transcripción. velocidad=1 → tiempo real; 0 → sin esperas."""
    anterior = None
    for linea in Path(ruta).read_text(encoding="utf-8").splitlines():
        p = parsear_linea(linea)
        if not p:
            continue
        ts, quien, texto = p
        if velocidad and ts is not None and anterior is not None:
            time.sleep(max(0.0, (ts - anterior) / velocidad))
        anterior = ts if ts is not None else anterior
        # Con marca de tiempo, el motor usa el reloj de la reunión grabada.
        motor.recibir(Intervencion(quien, texto, ts) if ts is not None else Intervencion(quien, texto))
    motor.terminar()


AYUDA_CONSOLA = """Escribe lo que se dice como 'Nombre: texto' (o pega bloques).
  ? pregunta        → pregúntale al copiloto
  /rol <id>         → cambia de sombrero (ej. /rol analista_financiero)
  /verifica [texto] → ¿es cierto? investiga lo último que dijo la otra parte (o el texto)
  /instruccion <t>  → instrucción en vivo (ej. "sé duro con todo lo de plazos")
  /instrucciones    → ver instrucciones vigentes
  /pantalla <ruta>  → muestra una captura (se critica con lo que se diga mientras está)
  /presupuesto      → cuántas llamadas a la API van
  /revisar <ruta>   → revisión crítica de una presentación (PDF/PPTX)
  /analizar         → fuerza un análisis ya
  /fin              → termina la reunión"""


def desde_consola(motor: Motor) -> None:
    print(AYUDA_CONSOLA)
    while True:
        try:
            linea = input("> ").strip()
        except EOFError:
            break
        if not linea:
            continue
        if linea == "/fin":
            break
        if linea == "/analizar":
            motor.disparar_analisis()
        elif linea == "/presupuesto":
            print(f"   {motor.presupuesto.resumen()}" if motor.presupuesto else "   Sin tope configurado.")
        elif linea.startswith("/rol"):
            try:
                motor.cambiar_rol(linea.split(maxsplit=1)[1])
                print(f"   Rol actual: {motor.rol.nombre}")
            except (IndexError, KeyError) as exc:
                print(f"   {exc}")
        elif linea.startswith("/verifica"):
            resto = linea[len("/verifica"):].strip()
            if resto:
                p = parsear_linea(resto)
                quien, texto = (p[1], p[2]) if p else ("(alguien)", resto)
                motor.verificar_afirmacion(quien, texto, pedido=True)
            elif (ultima := motor._ultima_de_otro()) is not None:
                motor.verificar_afirmacion(ultima.hablante, ultima.texto, pedido=True)
            else:
                print("   No hay nada que verificar todavía.")
        elif linea.startswith("/instrucciones"):
            print("\n".join(f"   - {i}" for i in motor.instrucciones) or "   (ninguna)")
        elif linea.startswith("/instruccion"):
            motor.agregar_instruccion(linea[len("/instruccion"):].strip())
        elif linea.startswith("/revisar"):
            from .. import revisor

            ruta = Path(linea.split(maxsplit=1)[1]).expanduser() if " " in linea else None
            if not ruta or not ruta.exists():
                print("   Uso: /revisar ruta/a/presentacion.pdf")
                continue
            print("   Revisando la presentación…")
            datos = revisor.revisar([ruta], motor.llm, motor.roles["critico_presentaciones"],
                                    motor.sesion, motor.memoria)
            print(revisor.revision_markdown(datos, ruta.name))
        elif linea.startswith("/pantalla"):
            ruta = Path(linea.split(maxsplit=1)[1]).expanduser() if " " in linea else None
            if not ruta or not ruta.exists():
                print("   Uso: /pantalla ruta/a/captura.png")
                continue
            mime = "image/jpeg" if ruta.suffix.lower() in {".jpg", ".jpeg"} else "image/png"
            motor.ver_pantalla(ruta.read_bytes(), mime)
        elif linea.startswith("?"):
            try:
                motor.preguntar(linea[1:].strip())
            except Exception as exc:
                print(f"   No pude responder: {exc}")
        else:
            p = parsear_linea(linea)
            quien, texto = (p[1], p[2]) if p else ("(sin nombre)", linea)
            motor.recibir(Intervencion(quien, texto))
    motor.terminar()
