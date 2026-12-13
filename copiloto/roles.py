"""Roles ("sombreros") del copiloto.

Cada rol es un archivo .md en `copiloto/roles/` con un encabezado simple y,
debajo, las instrucciones en lenguaje natural. Agregar un rol nuevo (por ejemplo
"auditor de RUP" o "negociador") es copiar un archivo y editarlo: no hay código.

    ---
    nombre: Abogado de contratación pública
    id: abogado_contratacion
    descripcion: ...
    fuentes_sugeridas: documentos, normativa
    alertas: riesgo_legal, contradiccion, compromiso
    ---
    Instrucciones...
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

DIR_ROLES = Path(__file__).parent / "roles"


@dataclass
class Rol:
    id: str
    nombre: str
    descripcion: str
    instrucciones: str
    fuentes_sugeridas: list[str] = field(default_factory=list)
    alertas: list[str] = field(default_factory=list)


def _lista(valor: str) -> list[str]:
    return [v.strip() for v in valor.split(",") if v.strip()]


def parsear_rol(texto: str, id_por_defecto: str = "") -> Rol:
    meta: dict[str, str] = {}
    cuerpo = texto
    if texto.startswith("---"):
        _, encabezado, cuerpo = texto.split("---", 2)
        for linea in encabezado.strip().splitlines():
            if ":" in linea:
                clave, valor = linea.split(":", 1)
                meta[clave.strip()] = valor.strip()
    return Rol(
        id=meta.get("id", id_por_defecto),
        nombre=meta.get("nombre", id_por_defecto),
        descripcion=meta.get("descripcion", ""),
        instrucciones=cuerpo.strip(),
        fuentes_sugeridas=_lista(meta.get("fuentes_sugeridas", "")),
        alertas=_lista(meta.get("alertas", "")),
    )


def cargar_roles(directorio: Path = DIR_ROLES) -> dict[str, Rol]:
    roles = {}
    for ruta in sorted(directorio.glob("*.md")):
        rol = parsear_rol(ruta.read_text(encoding="utf-8"), ruta.stem)
        roles[rol.id] = rol
    return roles
