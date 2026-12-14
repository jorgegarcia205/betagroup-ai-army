"""Línea de comandos del copiloto (ejecutar desde la raíz del repo).

    python -m copiloto roles
    python -m copiloto fuentes
    python -m copiloto preparar "Reunión con la entidad sobre el proceso X; actúa como abogado" \
        --documentos ruta/al/proceso --salida sesion.json
    python -m copiloto reunion --sesion sesion.json --entrada local      # escucha y ve desde tu PC
    python -m copiloto reunion --sesion sesion.json --entrada consola
    python -m copiloto reunion --sesion sesion.json --entrada archivo:transcripcion.txt
    python -m copiloto reunion --sesion sesion.json --entrada recall:https://meet.google.com/abc-defg-hij \
        --url-publica https://xxxx.ngrok.app
    python -m copiloto revisar presentacion.pdf --objetivo "Ganar el aval del comité" \
        --documentos ruta/al/proceso --fuentes memoria_beta,secop
    python -m copiloto demo
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime
from pathlib import Path

from . import cierre, entradas, revisor
from .llm import ClienteClaude
from .memoria import DIR_COPILOTO, Memoria, cargar_catalogo
from .motor import Motor
from .presupuesto import Presupuesto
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
                   url_publica: str = "", puerto: int = 8787, hacer_cierre: bool = True,
                   voz: bool = False, opciones_local: dict | None = None) -> None:
    presupuesto = Presupuesto(sesion.max_llamadas)
    llm = ClienteClaude(presupuesto=presupuesto)
    roles = cargar_roles()
    if sesion.rol not in roles:
        sys.exit(f"Rol '{sesion.rol}' no existe. Usa: {', '.join(roles)}")
    memoria = Memoria.desde_catalogo(sesion.fuentes)
    salidas = [Consola(), Telegram(), RegistroJSONL(directorio / "registro.jsonl")]
    if voz:
        from .salidas.voz import Voz

        salidas.append(Voz(directorio_audios=directorio / "voz"))
    motor = Motor(sesion, roles, memoria, llm, salidas,
                  en_segundo_plano=not entrada.startswith("archivo:"))

    print(f"\n=== Asistente BetaGroup · {motor.rol.nombre} ===\n{sesion.resumen()}\n"
          f"Fuentes:\n{memoria.describir()}\n"
          f"Tope: {presupuesto.max} llamadas a la API ({presupuesto.reserva} reservadas para ti y el acta).\n"
          f"Para hablarle en voz alta: «{motor.nombres[0]}, verifica eso» · «{motor.nombres[0]}, ¿…?»\n")

    if entrada == "consola":
        entradas.desde_consola(motor)
    elif entrada.startswith("archivo:"):
        entradas.desde_archivo(motor, entrada.split(":", 1)[1], velocidad)
    elif entrada == "local":
        from .entradas import local

        print("Cargando Whisper local (la primera vez descarga el modelo)…")
        detener = local.iniciar(motor, **(opciones_local or {}))
        print("🎧 Escuchando el audio del PC y tu micrófono"
              + (" · 👁️ mirando la pantalla" if (opciones_local or {}).get("pantalla", True) else "")
              + ". Comandos abajo; /fin para terminar.\n")
        try:
            entradas.desde_consola(motor)
        finally:
            detener.set()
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
        sys.exit("Entrada inválida: usa local, consola, archivo:<ruta> o recall:<url>")

    if hacer_cierre and motor.transcripcion:
        print("\nGenerando acta y misiones…")
        try:
            cierre.cerrar(motor, llm, directorio)
            print(f"Listo: {directorio / 'acta.md'} y {directorio / 'misiones.json'}")
        except Exception as exc:
            print(f"No se pudo generar el acta ({exc}); la transcripción queda en {directorio / 'registro.jsonl'}.")
    print(f"\n{presupuesto.resumen()}")


def cmd_reunion(a) -> None:
    sesion = Sesion.cargar(a.sesion)
    sesion.instrucciones += a.instruccion or []
    if a.nombre:
        sesion.nombre = a.nombre
    if a.max_llamadas:
        sesion.max_llamadas = a.max_llamadas
    directorio = Path(a.registro or f"reuniones/{datetime.now():%Y%m%d-%H%M}")
    opciones_local = {"modelo_whisper": a.whisper, "pantalla": not a.sin_pantalla,
                      "cada_pantalla_s": a.cada_pantalla, "monitor": a.monitor,
                      "microfono": not a.sin_microfono, "etiqueta_otros": a.etiqueta_otros}
    correr_reunion(sesion, a.entrada, directorio, a.velocidad, a.url_publica, a.puerto,
                   not a.sin_cierre, a.voz, opciones_local)


def cmd_revisar(a) -> None:
    roles = cargar_roles()
    if a.sesion:
        sesion = Sesion.cargar(a.sesion)
    else:
        sesion = Sesion(tema=a.tema or Path(a.archivos[0]).stem, rol="critico_presentaciones",
                        objetivo=a.objetivo or "", fuentes=[f for f in a.fuentes.split(",") if f])
    if a.documentos:
        sesion.documentos = a.documentos
    memoria = Memoria.desde_catalogo(sesion.fuentes)
    print(f"Revisando {', '.join(a.archivos)} (esto toma 1-3 minutos)…")
    datos = revisor.revisar(a.archivos, ClienteClaude(), roles["critico_presentaciones"], sesion, memoria)
    md = revisor.revision_markdown(datos, Path(a.archivos[0]).name)
    salida = Path(a.salida or f"reuniones/revision-{Path(a.archivos[0]).stem}.md")
    salida.parent.mkdir(parents=True, exist_ok=True)
    salida.write_text(md, encoding="utf-8")
    print(md)
    print(f"Guardado en {salida}")


def cmd_demo(a) -> None:
    ej = DIR_COPILOTO / "ejemplos"
    if a.negociacion:
        ej = ej / "negociacion"
        sesion = Sesion.cargar(ej / "sesion.json")
        transcripcion = ej / "transcripcion.txt"
    else:
        sesion = Sesion.cargar(ej / "sesion_demo.json")
        transcripcion = ej / "transcripcion_demo.txt"
    sesion.documentos = str(ej / "documentos")
    sesion.web = not a.sin_web
    if a.max_llamadas:
        sesion.max_llamadas = a.max_llamadas
    correr_reunion(sesion, f"archivo:{transcripcion}",
                   Path(a.registro or f"reuniones/demo{'-negociacion' if a.negociacion else ''}"),
                   a.velocidad, voz=a.voz)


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
    pr.add_argument("--entrada", default="consola",
                    help="local (escucha y ve desde tu PC) | consola | archivo:<ruta> | recall:<url>")
    pr.add_argument("--whisper", default="small", help="local: tiny|base|small|medium|large-v3")
    pr.add_argument("--sin-pantalla", action="store_true", help="local: no mirar la pantalla")
    pr.add_argument("--cada-pantalla", type=float, default=5.0, help="local: segundos entre capturas")
    pr.add_argument("--monitor", type=int, default=1, help="local: qué pantalla mirar (1 = principal)")
    pr.add_argument("--sin-microfono", action="store_true", help="local: sólo audio del sistema")
    pr.add_argument("--etiqueta-otros", default="Contraparte", help="local: nombre para el audio del PC")
    pr.add_argument("--velocidad", type=float, default=0.0, help="archivo: 1=tiempo real, 0=sin esperas")
    pr.add_argument("--url-publica", default="", help="recall: URL pública del webhook")
    pr.add_argument("--puerto", type=int, default=8787)
    pr.add_argument("--registro", help="carpeta para registro, acta y misiones")
    pr.add_argument("--sin-cierre", action="store_true")
    pr.add_argument("--voz", action="store_true", help="alertas altas al oído con ElevenLabs")
    pr.add_argument("--instruccion", action="append",
                    help="instrucción previa (repetible): 'sé duro con los plazos'")
    pr.add_argument("--nombre", help="cómo lo llamas en voz alta; variantes con coma: 'Atenea,Atenia'")
    pr.add_argument("--max-llamadas", type=int, help="tope de llamadas a la API en la reunión (defecto 150)")
    pr.set_defaults(f=cmd_reunion)

    pv = sub.add_parser("revisar", help="revisión crítica de una presentación (PDF, PPTX o imágenes)")
    pv.add_argument("archivos", nargs="+")
    pv.add_argument("--sesion", help="usar el objetivo/documentos/fuentes de una sesión")
    pv.add_argument("--tema")
    pv.add_argument("--objetivo", help="qué tiene que lograr la presentación")
    pv.add_argument("--documentos", help="pliego/criterios contra los que se revisa")
    pv.add_argument("--fuentes", default="", help="fuentes de memoria separadas por coma")
    pv.add_argument("--salida")
    pv.set_defaults(f=cmd_revisar)

    pd = sub.add_parser("demo", help="reunión de ejemplo (ficticia) con el rol de abogado")
    pd.add_argument("--velocidad", type=float, default=0.0)
    pd.add_argument("--registro")
    pd.add_argument("--voz", action="store_true")
    pd.add_argument("--negociacion", action="store_true",
                    help="demo de negociación: verifica en vivo lo que dice la contraparte")
    pd.add_argument("--sin-web", action="store_true", help="no consultar normas en la web")
    pd.add_argument("--max-llamadas", type=int)
    pd.set_defaults(f=cmd_demo)

    a = p.parse_args(argv)
    a.f(a)


if __name__ == "__main__":
    main()
