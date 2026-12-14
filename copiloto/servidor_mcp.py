"""Servidor MCP: el copiloto como herramienta de Claude.

MCP (Model Context Protocol) es la forma estándar de conectar herramientas
externas a Claude. Con esto, desde Claude (escritorio, claude.ai o Claude Code)
puedes decir:

  "Busca en la memoria de Beta qué experiencia tenemos en interventoría"
  "Revisa críticamente esta presentación contra el pliego del proceso X"
  "Analiza esta transcripción de la reunión con DPS como abogado y dame el acta"

Dos modos:
  - local (stdio): Claude Desktop / Claude Code en tu computador.
        python -m copiloto.servidor_mcp
  - remoto (HTTP): para agregarlo como conector personalizado en claude.ai
    (y usarlo también desde el celular). Exige un token secreto:
        COPILOTO_MCP_TOKEN=<secreto largo> python -m copiloto.servidor_mcp --http --puerto 8000
    URL del conector: https://<tu-dominio>/mcp/<secreto largo>

Las herramientas que analizan usan la API de Claude por dentro (necesitan
ANTHROPIC_API_KEY en el servidor): ahí es donde se agregan el rol, la memoria
de Beta y el verificador de citas, que el chat por sí solo no tiene.
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from . import cierre, revisor
from .llm import ClienteClaude
from .memoria import Memoria, cargar_catalogo
from .motor import Intervencion, Motor
from .roles import cargar_roles
from .sesion import Sesion, preparar_desde_instruccion

INSTRUCCIONES = """Copiloto de BetaGroup: memoria de la empresa y expertos de contratación pública.
Usa `buscar_en_memoria` antes de afirmar algo sobre BetaGroup (experiencia, lecciones, procesos).
Usa `revisar_presentacion` para críticas de presentaciones contra objetivos y pliegos.
Usa `analizar_reunion` con una transcripción para obtener alertas con cita y el acta.
Usa `verificar_afirmacion` cuando alguien diga algo dudoso ("el contrato no se puede ejecutar"):
investiga en los documentos, la memoria y normas oficiales y da un veredicto con pruebas.
Las citas que devuelven estas herramientas ya fueron verificadas contra el material."""

servidor = MCPServer(name="copiloto-betagroup", title="Copiloto BetaGroup",
                     instructions=INSTRUCCIONES, version="0.3.0")


def _fuentes_por_defecto() -> list[str]:
    # Por seguridad, las fuentes con datos personales no se conectan por defecto.
    return [n for n, c in cargar_catalogo().items()
            if "DATOS PERSONALES" not in c.get("descripcion", "") and n != "memoria_demo"]


@servidor.tool()
def roles_disponibles() -> list[dict]:
    """Lista los roles ("sombreros") que puede asumir el copiloto."""
    return [{"id": r.id, "nombre": r.nombre, "descripcion": r.descripcion} for r in cargar_roles().values()]


@servidor.tool()
def fuentes_disponibles() -> list[dict]:
    """Lista las fuentes de memoria de BetaGroup que se pueden conectar."""
    return [{"nombre": n, "tipo": c.get("tipo"), "descripcion": c.get("descripcion", "")}
            for n, c in cargar_catalogo().items()]


@servidor.tool()
def buscar_en_memoria(consulta: str, fuentes: list[str] | None = None, resultados_por_fuente: int = 5) -> list[dict]:
    """Busca en la memoria de BetaGroup y devuelve fragmentos con su cita (fuente y ubicación).

    consulta: qué buscar, en lenguaje natural.
    fuentes: nombres de fuentes (ver fuentes_disponibles). Por defecto, todas las que no
             tienen datos personales.
    """
    memoria = Memoria.desde_catalogo(fuentes or _fuentes_por_defecto())
    return [{"fuente": f.fuente, "ubicacion": f.ubicacion, "texto": f.texto}
            for f in memoria.buscar(consulta, resultados_por_fuente)]


@servidor.tool()
def preparar_sesion(instruccion: str, documentos: str = "") -> dict:
    """Arma la sesión de una reunión desde una instrucción ("mañana reunión con X sobre Y,
    actúa como abogado"). Devuelve tema, rol, fuentes y puntos a vigilar."""
    s = preparar_desde_instruccion(instruccion, ClienteClaude(), cargar_roles(), cargar_catalogo(),
                                   documentos=documentos)
    return s.__dict__


@servidor.tool()
def revisar_presentacion(ruta: str, objetivo: str = "", documentos: str = "",
                         fuentes: list[str] | None = None) -> str:
    """Revisión crítica de una presentación (PDF, PPTX o imagen) en el servidor del copiloto.

    ruta: ruta del archivo en el equipo donde corre el copiloto.
    objetivo: qué debe lograr la presentación (aprobar, ganar puntaje, cerrar venta...).
    documentos: carpeta/archivo del pliego o criterios contra los que se revisa.
    Devuelve el informe en Markdown: calificación, alineación, problemas por diapositiva,
    afirmaciones sin soporte y preguntas difíciles.
    """
    archivo = Path(ruta).expanduser()
    if not archivo.exists():
        raise ValueError(f"No encuentro {ruta} en el servidor del copiloto.")
    sesion = Sesion(tema=archivo.stem, rol="critico_presentaciones", objetivo=objetivo,
                    fuentes=fuentes or _fuentes_por_defecto(), documentos=documentos)
    datos = revisor.revisar([archivo], ClienteClaude(), cargar_roles()["critico_presentaciones"],
                            sesion, Memoria.desde_catalogo(sesion.fuentes))
    return revisor.revision_markdown(datos, archivo.name)


@servidor.tool()
def verificar_afirmacion(afirmacion: str, quien: str = "la contraparte", contexto: str = "",
                         documentos: str = "", fuentes: list[str] | None = None,
                         instrucciones: list[str] | None = None, buscar_en_web: bool = True) -> dict:
    """¿Es cierto? Investiga una afirmación con herramientas (busca y cuenta en los documentos,
    lee cláusulas, consulta la memoria de Beta, SECOP y normas en sitios oficiales) y devuelve
    veredicto (cierto/falso/exagerado/parcialmente_cierto/sin_verificar), evidencia verificada,
    qué revisó, contraargumento y la pregunta para desarmarla.

    documentos: carpeta/archivo del contrato o pliego en el servidor del copiloto.
    contexto: lo que se venía hablando, para entender la afirmación.
    """
    from .investigador import Investigador
    from .memoria import Carpeta

    llm = ClienteClaude()
    memoria = Memoria.desde_catalogo(fuentes or _fuentes_por_defecto())
    carpeta = Carpeta("documentos", documentos, "Documentos del proceso") if documentos else None
    if carpeta:
        memoria.fuentes.insert(0, carpeta)
    rol = cargar_roles()["negociador"]
    contexto_estable = f"# Tu rol: {rol.nombre}\n{rol.instrucciones}"
    if carpeta:
        contexto_estable += "\n\n# Documentos clave\n" + carpeta.texto_completo(200_000)
    inv = Investigador(llm, memoria, carpeta, web=buscar_en_web)
    return inv.investigar(quien, afirmacion, contexto_estable, contexto, instrucciones or [])


@servidor.tool()
def analizar_reunion(transcripcion: str, rol: str = "abogado_contratacion", objetivo: str = "",
                     tema: str = "Reunión", documentos: str = "", fuentes: list[str] | None = None,
                     propietario: str = "Jorge", instrucciones: list[str] | None = None) -> dict:
    """Analiza una transcripción completa ('Nombre: texto' por línea, como la exportan
    Meet/Zoom/Teams) con el rol indicado y la memoria de BetaGroup.

    Devuelve las alertas (con citas verificadas o marcadas 'verificar') y el acta en Markdown
    con compromisos, observaciones sugeridas y misiones para el Army (en revisión).
    """
    from .entradas import parsear_linea

    roles = cargar_roles()
    if rol not in roles:
        raise ValueError(f"Rol desconocido: {rol}. Usa uno de: {', '.join(roles)}")
    sesion = Sesion(tema=tema, rol=rol, objetivo=objetivo, fuentes=fuentes or _fuentes_por_defecto(),
                    documentos=documentos, propietario=propietario, instrucciones=instrucciones or [])
    llm = ClienteClaude()
    motor = Motor(sesion, roles, Memoria.desde_catalogo(sesion.fuentes), llm, salidas=[],
                  min_caracteres=1500, en_segundo_plano=False)
    for linea in transcripcion.splitlines():
        if p := parsear_linea(linea):
            ts, quien, texto = p
            motor.recibir(Intervencion(quien, texto, ts) if ts is not None else Intervencion(quien, texto))
    motor.terminar()
    with tempfile.TemporaryDirectory() as tmp:
        cierre.cerrar(motor, llm, tmp)
        acta = (Path(tmp) / "acta.md").read_text(encoding="utf-8")
    return {"alertas": motor.alertas, "afirmaciones_verificadas": motor.veredictos, "acta_markdown": acta}


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description="Servidor MCP del copiloto BetaGroup")
    p.add_argument("--http", action="store_true", help="modo remoto (conector de claude.ai)")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--puerto", type=int, default=int(os.getenv("PORT", "8000")))
    a = p.parse_args(argv)
    if not a.http:
        servidor.run("stdio")
        return
    token = os.getenv("COPILOTO_MCP_TOKEN", "")
    if len(token) < 24:
        sys.exit("Define COPILOTO_MCP_TOKEN (24+ caracteres aleatorios): sin él la memoria de "
                 "BetaGroup quedaría expuesta a cualquiera con la URL.")
    from mcp.server.transport_security import TransportSecuritySettings

    servidor.run("streamable-http", host=a.host, port=a.puerto, streamable_http_path=f"/mcp/{token}",
                 transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))


if __name__ == "__main__":
    main()
