"""Línea de comandos del copiloto (ejecutar desde la raíz del repo).

    python -m copiloto roles
    python -m copiloto fuentes
    python -m copiloto preparar "Reunión con la entidad sobre el proceso X; actúa como abogado" \
        --documentos ruta/al/proceso --salida sesion.json
    python -m copiloto reunion --sesion sesion.json --entrada consola
    python -m copiloto reunion --sesion sesion.json --entrada archivo:transcripcion.txt
    python -m copiloto reunion --sesion sesion.json --entrada recall:https://meet.google.com/abc-defg-hij \
        --url-publica https://xxxx.ngrok.app
    python -m copiloto demo
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime
from pathlib import Path

from . import cierre, entradas
from .llm import ClienteClaude
from .memoria import DIR_COPILOTO, Memoria, cargar_catalogo
from .motor import Motor
from .roles import cargar_roles
from .salidas import Consola, RegistroJSONL, Telegram
from .sesion import Sesion, preparar_desde_instruccion


def cmd_roles(_a) -> None:
    for r in cargar_roles().values():
        print(f"{r.id:24} {r.nombre}\n{'':24} {r.descripcion}\n")


def cmd_fuentes(_a) -> None:
    for n, c in cargar_catalogo().items():
        print(f"{n:16} [{c.get('tipo')}] {c.get('descripcion', '')}")


def cmd_preparar(a) -> None:
    sesion = preparar_desde_instruccion(a.instruccion, ClienteClaude(), cargar_roles(),
                                        cargar_catalogo(), documentos=a.documentos or "")
    sesion.guardar(a.salida)
    print(sesion.resumen())
    print(f"Fuentes conectadas: {', '.join(sesion.fuentes) or '(ninguna)'}")
    print(f"\nSesión guardada en {a.salida}. Revísala/edítala antes de la reunión.")


def correr_reunion(sesion: Sesion, entrada: str, directorio: Path, velocidad: float = 0.0,
                   url_publica: str = "", puerto: int = 8787, hacer_cierre: bool = True) -> None:
    llm = ClienteClaude()
    roles = cargar_roles()
    if sesion.rol not in roles:
        sys.exit(f"Rol '{sesion.rol}' no existe. Usa: {', '.join(roles)}")
    memoria = Memoria.desde_catalogo(sesion.fuentes)
    salidas = [Consola(), Telegram(), RegistroJSONL(directorio / "registro.jsonl")]
    motor = Motor(sesion, roles, memoria, llm, salidas,
                  en_segundo_plano=not entrada.startswith("archivo:"))

    print(f"\n=== Copiloto BetaGroup · {motor.rol.nombre} ===\n{sesion.resumen()}\n"
          f"Fuentes:\n{memoria.describir()}\n")

    if entrada == "consola":
        entradas.desde_consola(motor)
    elif entrada.startswith("archivo:"):
        entradas.desde_archivo(motor, entrada.split(":", 1)[1], velocidad)
    elif entrada.startswith("recall:"):
        from .entradas import recall

        if not url_publica:
            sys.exit("Con Recall.ai necesitas --url-publica (por ejemplo, la de ngrok).")
        servidor, token = recall.servidor_webhook(motor, puerto)
        import threading

        threading.Thread(target=servidor.serve_forever, daemon=True).start()
        bot = recall.crear_bot(entrada.split(":", 1)[1],
                               f"{url_publica.rstrip('/')}/recall?token={token}",
                               propietario=sesion.propietario)
        print(f"Bot enviado (id {bot.get('id')}). Ctrl+C para terminar la reunión.")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            recall.sacar_bot(bot.get("id", ""))
            servidor.shutdown()
            motor.terminar()
    else:
        sys.exit("Entrada inválida: usa consola, archivo:<ruta> o recall:<url>")

    if hacer_cierre and motor.transcripcion:
        print("\nGenerando acta y misiones…")
        cierre.cerrar(motor, llm, directorio)
        print(f"Listo: {directorio / 'acta.md'} y {directorio / 'misiones.json'}")


def cmd_reunion(a) -> None:
    sesion = Sesion.cargar(a.sesion)
    directorio = Path(a.registro or f"reuniones/{datetime.now():%Y%m%d-%H%M}")
    correr_reunion(sesion, a.entrada, directorio, a.velocidad, a.url_publica, a.puerto,
                   not a.sin_cierre)


def cmd_demo(a) -> None:
    ej = DIR_COPILOTO / "ejemplos"
    sesion = Sesion.cargar(ej / "sesion_demo.json")
    sesion.documentos = str(ej / "documentos")
    correr_reunion(sesion, f"archivo:{ej / 'transcripcion_demo.txt'}",
                   Path(a.registro or "reuniones/demo"), a.velocidad)


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="copiloto", description="Copiloto de reuniones de BetaGroup")
    sub = p.add_subparsers(required=True)

    sub.add_parser("roles", help="lista los roles disponibles").set_defaults(f=cmd_roles)
    sub.add_parser("fuentes", help="lista las fuentes de memoria").set_defaults(f=cmd_fuentes)

    pp = sub.add_parser("preparar", help="arma la sesión desde una instrucción")
    pp.add_argument("instruccion")
    pp.add_argument("--documentos", help="carpeta o archivo del proceso (pliego, adendas...)")
    pp.add_argument("--salida", default="sesion.json")
    pp.set_defaults(f=cmd_preparar)

    pr = sub.add_parser("reunion", help="corre el copiloto en una reunión")
    pr.add_argument("--sesion", required=True)
    pr.add_argument("--entrada", default="consola", help="consola | archivo:<ruta> | recall:<url>")
    pr.add_argument("--velocidad", type=float, default=0.0, help="archivo: 1=tiempo real, 0=sin esperas")
    pr.add_argument("--url-publica", default="", help="recall: URL pública del webhook")
    pr.add_argument("--puerto", type=int, default=8787)
    pr.add_argument("--registro", help="carpeta para registro, acta y misiones")
    pr.add_argument("--sin-cierre", action="store_true")
    pr.set_defaults(f=cmd_reunion)

    pd = sub.add_parser("demo", help="reunión de ejemplo (ficticia) con el rol de abogado")
    pd.add_argument("--velocidad", type=float, default=0.0)
    pd.add_argument("--registro")
    pd.set_defaults(f=cmd_demo)

    a = p.parse_args(argv)
    a.f(a)


if __name__ == "__main__":
    main()
