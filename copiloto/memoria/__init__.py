"""La memoria de BetaGroup, vista desde el copiloto.

`fuentes.json` (en la raíz de `copiloto/`) declara TODAS las fuentes que la
empresa tiene disponibles. Cada sesión elige cuáles conectar. Así se controla
qué información entra a cada reunión (por ejemplo, la base de talento no debe
estar conectada en una reunión con un tercero).
"""
from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

from .fuentes import Carpeta, Fragmento, Fuente, Secop, Supabase

log = logging.getLogger(__name__)

DIR_COPILOTO = Path(__file__).resolve().parent.parent
CONFIG_FUENTES = DIR_COPILOTO / "fuentes.json"


def cargar_catalogo(ruta: Path = CONFIG_FUENTES) -> dict[str, dict]:
    if not ruta.exists():
        return {}
    return json.loads(ruta.read_text(encoding="utf-8"))


def construir_fuente(nombre: str, conf: dict) -> Fuente:
    tipo = conf.get("tipo")
    desc = conf.get("descripcion", "")
    if tipo == "carpeta":
        ruta = Path(conf["ruta"])
        if not ruta.is_absolute():
            ruta = DIR_COPILOTO / ruta
        return Carpeta(nombre, ruta, desc)
    if tipo == "supabase":
        return Supabase(nombre, conf["tabla"], conf["columnas_busqueda"],
                        conf.get("columnas_mostrar"), conf.get("columna_id", "id"), desc)
    if tipo == "secop":
        return Secop(nombre, desc)
    raise ValueError(f"Tipo de fuente desconocido para '{nombre}': {tipo}")


class Memoria:
    """Busca en paralelo en las fuentes conectadas, con tiempo límite.

    En vivo no se puede esperar a una fuente lenta: lo que no llega en
    `tiempo_limite` segundos se ignora en ese ciclo.
    """

    def __init__(self, fuentes: list[Fuente], tiempo_limite: float = 4.0):
        self.fuentes = fuentes
        self.tiempo_limite = tiempo_limite
        self._pool = ThreadPoolExecutor(max_workers=max(1, len(fuentes)))

    @classmethod
    def desde_catalogo(cls, nombres: list[str], extra: list[Fuente] | None = None,
                       catalogo: dict[str, dict] | None = None) -> "Memoria":
        catalogo = cargar_catalogo() if catalogo is None else catalogo
        fuentes = list(extra or [])
        for n in nombres:
            if n not in catalogo:
                log.warning("Fuente '%s' no está en fuentes.json; se ignora.", n)
                continue
            fuentes.append(construir_fuente(n, catalogo[n]))
        return cls(fuentes)

    def describir(self) -> str:
        return "\n".join(f"- {f.nombre}: {f.descripcion}" for f in self.fuentes) or "- (ninguna)"

    def buscar(self, consulta: str, k_por_fuente: int = 4) -> list[Fragmento]:
        if not consulta.strip() or not self.fuentes:
            return []
        futuros = {self._pool.submit(f.buscar, consulta, k_por_fuente): f for f in self.fuentes}
        hechos, _ = wait(futuros, timeout=self.tiempo_limite)
        resultado: list[Fragmento] = []
        for fut in hechos:
            try:
                resultado.extend(fut.result())
            except Exception as exc:  # una fuente caída no tumba la reunión
                log.warning("Fuente %s falló: %s", futuros[fut].nombre, exc)
        vistos, unicos = set(), []
        for f in resultado:
            if (f.fuente, f.ubicacion) not in vistos:
                vistos.add((f.fuente, f.ubicacion))
                unicos.append(f)
        return unicos


__all__ = ["Memoria", "Fragmento", "Fuente", "Carpeta", "Secop", "Supabase",
           "cargar_catalogo", "construir_fuente"]
