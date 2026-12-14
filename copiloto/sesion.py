"""La sesión: "vamos a hablar de esto".

Antes de cada reunión se arma una sesión: tema, objetivo, rol (sombrero),
fuentes conectadas y documentos clave. Se puede armar a mano (CLI) o a partir
de una instrucción en lenguaje natural:

    "Mañana tengo reunión con DPS sobre el proceso de interventoría,
     actúa como abogado y conecta el pliego y SECOP"

La sesión se guarda como JSON para reutilizarla, versionarla y auditarla.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .llm import LLM
from .roles import Rol


@dataclass
class Sesion:
    tema: str
    rol: str = "asistente_general"
    objetivo: str = ""
    fuentes: list[str] = field(default_factory=list)          # nombres en fuentes.json
    documentos: str = ""                                       # carpeta/archivo del proceso
    puntos_a_vigilar: list[str] = field(default_factory=list)
    participantes: list[str] = field(default_factory=list)
    propietario: str = "Jorge"                                 # a quién asesora el copiloto
    limite_documentos_clave: int = 200_000                    # caracteres en contexto (caché)
    instrucciones: list[str] = field(default_factory=list)    # "sé duro con...", "verifica todo lo de plazos"
    investigar: bool = True                                    # verificar afirmaciones con herramientas
    web: bool = True                                           # normas en sitios oficiales
    # Cómo lo llamas en voz alta ("Atenea, verifica eso"). Admite variantes separadas
    # por coma por si la transcripción lo escribe distinto: "Atenea, Atenia".
    nombre: str = field(default_factory=lambda: os.getenv("COPILOTO_NOMBRE", "copiloto"))
    max_llamadas: int = 150                                    # tope de llamadas a la API por reunión

    def guardar(self, ruta: str | Path) -> None:
        Path(ruta).write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def cargar(cls, ruta: str | Path) -> "Sesion":
        return cls(**json.loads(Path(ruta).read_text(encoding="utf-8")))

    def resumen(self) -> str:
        lineas = [f"Tema: {self.tema}", f"Rol: {self.rol}",
                  f"Te llaman: {self.nombre.split(',')[0].strip()}"]
        if self.objetivo:
            lineas.append(f"Objetivo de {self.propietario}: {self.objetivo}")
        if self.participantes:
            lineas.append(f"Participantes: {', '.join(self.participantes)}")
        if self.instrucciones:
            lineas.append("Instrucciones previas:\n" + "\n".join(f"  - {i}" for i in self.instrucciones))
        if self.puntos_a_vigilar:
            lineas.append("Puntos a vigilar:\n" + "\n".join(f"  - {p}" for p in self.puntos_a_vigilar))
        return "\n".join(lineas)


ESQUEMA_SESION = {
    "type": "object",
    "properties": {
        "tema": {"type": "string"},
        "rol": {"type": "string"},
        "objetivo": {"type": "string"},
        "fuentes": {"type": "array", "items": {"type": "string"}},
        "puntos_a_vigilar": {"type": "array", "items": {"type": "string"}},
        "participantes": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["tema", "rol", "objetivo", "fuentes", "puntos_a_vigilar", "participantes"],
    "additionalProperties": False,
}


def preparar_desde_instruccion(instruccion: str, llm: LLM, roles: dict[str, Rol],
                               catalogo: dict[str, dict], documentos: str = "") -> Sesion:
    """Convierte una instrucción en lenguaje natural en una Sesion."""
    lista_roles = "\n".join(f"- {r.id}: {r.nombre}. {r.descripcion}" for r in roles.values())
    lista_fuentes = "\n".join(f"- {n}: {c.get('descripcion', c.get('tipo'))}" for n, c in catalogo.items())
    sistema = (
        "Preparas la sesión del copiloto de reuniones de BetaGroup. A partir de la "
        "instrucción de Jorge, elige el rol más adecuado (usa exactamente uno de los ids "
        "disponibles), las fuentes a conectar (sólo nombres de la lista; no conectes fuentes "
        "con datos personales, como talento, si la reunión es con terceros y no hace falta), "
        "redacta el tema y el objetivo, y lista de 3 a 6 puntos concretos a vigilar."
    )
    mensaje = (f"Roles disponibles:\n{lista_roles}\n\nFuentes disponibles:\n{lista_fuentes}\n\n"
               f"Instrucción de Jorge:\n{instruccion}")
    datos = llm.json(sistema=sistema, contexto_estable="", mensaje=mensaje,
                     esquema=ESQUEMA_SESION, esfuerzo="medium", max_tokens=2000)
    rol = datos["rol"] if datos["rol"] in roles else "asistente_general"
    fuentes = [f for f in datos["fuentes"] if f in catalogo]
    return Sesion(tema=datos["tema"], rol=rol, objetivo=datos["objetivo"], fuentes=fuentes,
                  documentos=documentos, puntos_a_vigilar=datos["puntos_a_vigilar"],
                  participantes=datos["participantes"])
