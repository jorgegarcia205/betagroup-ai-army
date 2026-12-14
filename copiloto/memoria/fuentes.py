"""Fuentes de memoria de BetaGroup.

Una *fuente* es cualquier cosa que sepa responder "¿qué sabes sobre esto?" con
fragmentos citables. En cada reunión se conectan sólo las fuentes que se
eligen ("conecta los documentos del proceso y SECOP, no la base de talento").

Tipos incluidos:
  - carpeta   : documentos locales (pliegos, adendas, actas, normativa, notas).
  - supabase  : cualquier tabla de la base del Army vía PostgREST (talento,
                misiones, análisis de licitaciones...). Sólo lectura.
  - secop     : datos abiertos de SECOP II (datos.gov.co), contratos públicos.

Todas devuelven `Fragmento`s con `fuente` y `ubicacion`, porque el copiloto no
puede afirmar nada que no pueda citar.
"""
from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .indice import IndiceBM25


@dataclass(frozen=True)
class Fragmento:
    fuente: str        # nombre de la fuente ("documentos", "secop"...)
    ubicacion: str     # "pliego.pdf p.12", "secop:CO1.PCCNTR.123", "talento#45"
    texto: str

    def cita(self) -> str:
        return f"[{self.fuente} · {self.ubicacion}]"


class Fuente:
    nombre: str = ""
    descripcion: str = ""

    def buscar(self, consulta: str, k: int = 4) -> list[Fragmento]:
        raise NotImplementedError


# --------------------------------------------------------------------------- #
# Lectura de archivos
# --------------------------------------------------------------------------- #
EXTENSIONES = {".txt", ".md", ".pdf", ".docx", ".csv", ".json"}


def leer_archivo(ruta: Path) -> list[tuple[str, str]]:
    """Devuelve [(ubicacion, texto)] por página (PDF) o por archivo completo."""
    ext = ruta.suffix.lower()
    if ext == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError:  # dependencia opcional
            return [(ruta.name, f"(PDF no leído: instala 'pypdf' para indexar {ruta.name})")]
        lector = PdfReader(str(ruta))
        return [(f"{ruta.name} p.{i + 1}", p.extract_text() or "")
                for i, p in enumerate(lector.pages)]
    if ext == ".docx":
        try:
            import docx
        except ImportError:
            return [(ruta.name, f"(DOCX no leído: instala 'python-docx' para indexar {ruta.name})")]
        return [(ruta.name, "\n".join(p.text for p in docx.Document(str(ruta)).paragraphs))]
    return [(ruta.name, ruta.read_text(encoding="utf-8", errors="ignore"))]


def trocear(texto: str, tamano: int = 900, solape: int = 150) -> list[str]:
    """Parte el texto en trozos de ~`tamano` caracteres respetando párrafos."""
    parrafos = [p.strip() for p in re.split(r"\n\s*\n", texto) if p.strip()]
    trozos, actual = [], ""
    for p in parrafos:
        if len(actual) + len(p) + 1 <= tamano:
            actual = f"{actual}\n{p}" if actual else p
            continue
        if actual:
            trozos.append(actual)
        while len(p) > tamano:  # párrafo gigante: ventana deslizante
            trozos.append(p[:tamano])
            p = p[tamano - solape:]
        actual = p
    if actual:
        trozos.append(actual)
    return trozos


# --------------------------------------------------------------------------- #
# Fuentes
# --------------------------------------------------------------------------- #
class Carpeta(Fuente):
    """Documentos locales indexados con BM25 (sin embeddings, sin costo)."""

    def __init__(self, nombre: str, ruta: str | Path, descripcion: str = ""):
        self.nombre = nombre
        self.descripcion = descripcion or f"Documentos en {ruta}"
        self.ruta = Path(ruta)
        self.archivos: list[Path] = []
        self._fragmentos: list[Fragmento] = []
        self._indice = IndiceBM25()
        self._indexar()

    def _indexar(self) -> None:
        if not self.ruta.exists():
            return
        rutas = [self.ruta] if self.ruta.is_file() else sorted(self.ruta.rglob("*"))
        for ruta in rutas:
            if ruta.suffix.lower() not in EXTENSIONES or not ruta.is_file():
                continue
            self.archivos.append(ruta)
            for ubicacion, texto in leer_archivo(ruta):
                for i, trozo in enumerate(trocear(texto)):
                    ubic = ubicacion if i == 0 else f"{ubicacion} (parte {i + 1})"
                    self._fragmentos.append(Fragmento(self.nombre, ubic, trozo))
        self._indice.construir([f.texto for f in self._fragmentos])

    @property
    def fragmentos(self) -> list[Fragmento]:
        return self._fragmentos

    def texto_completo(self, limite_caracteres: int) -> str:
        """Texto íntegro de la carpeta (para 'documentos clave' en caché)."""
        partes, total = [], 0
        for f in self._fragmentos:
            bloque = f"{f.cita()}\n{f.texto}\n"
            if total + len(bloque) > limite_caracteres:
                partes.append(f"... (se omitió el resto; quedan {len(self._fragmentos)} fragmentos "
                              "disponibles por búsqueda)")
                break
            partes.append(bloque)
            total += len(bloque)
        return "\n".join(partes)

    def buscar(self, consulta: str, k: int = 4) -> list[Fragmento]:
        return [self._fragmentos[i] for i, _ in self._indice.buscar(consulta, k)]


class Supabase(Fuente):
    """Lectura de una tabla del Army vía PostgREST (búsqueda por palabras clave).

    Configuración (fuentes.json):
        {"tipo": "supabase", "tabla": "candidatos",
         "columnas_busqueda": ["profesion", "resumen"],
         "columnas_mostrar": ["id", "nombre", "profesion", "resumen"],
         "columna_id": "id"}
    Credenciales por entorno: SUPABASE_URL y SUPABASE_KEY (usa una llave de
    SÓLO LECTURA; el copiloto nunca escribe en estas tablas).
    """

    def __init__(self, nombre: str, tabla: str, columnas_busqueda: list[str],
                 columnas_mostrar: list[str] | None = None, columna_id: str = "id",
                 descripcion: str = ""):
        self.nombre = nombre
        self.descripcion = descripcion or f"Tabla {tabla} de la base de BetaGroup"
        self.tabla = tabla
        self.columnas_busqueda = columnas_busqueda
        self.columnas_mostrar = columnas_mostrar or ["*"]
        self.columna_id = columna_id
        self.url = os.getenv("SUPABASE_URL", "").rstrip("/")
        self.llave = os.getenv("SUPABASE_KEY", "")

    def buscar(self, consulta: str, k: int = 4) -> list[Fragmento]:
        if not (self.url and self.llave):
            return []
        import requests

        terminos = palabras_clave(consulta)[:3]
        if not terminos:
            return []
        condiciones = ",".join(f"{c}.ilike.*{t}*" for t in terminos for c in self.columnas_busqueda)
        r = requests.get(
            f"{self.url}/rest/v1/{self.tabla}",
            params={"select": ",".join(self.columnas_mostrar), "or": f"({condiciones})", "limit": k},
            headers={"apikey": self.llave, "Authorization": f"Bearer {self.llave}"},
            timeout=4,
        )
        r.raise_for_status()
        return [
            Fragmento(self.nombre, f"{self.tabla}#{fila.get(self.columna_id, '?')}",
                      "; ".join(f"{c}: {v}" for c, v in fila.items() if v not in (None, "")))
            for fila in r.json()
        ]


class Secop(Fuente):
    """Contratos de SECOP II (datos abiertos). Token opcional: SECOP_APP_TOKEN."""

    DATASET = "https://www.datos.gov.co/resource/jbjy-vk9h.json"
    CAMPOS = ["id_contrato", "nombre_entidad", "proveedor_adjudicado",
              "objeto_del_contrato", "valor_del_contrato", "fecha_de_firma"]

    def __init__(self, nombre: str = "secop", descripcion: str = ""):
        self.nombre = nombre
        self.descripcion = descripcion or "Contratos públicos de Colombia (SECOP II)"

    def buscar(self, consulta: str, k: int = 4) -> list[Fragmento]:
        import requests

        terminos = " ".join(palabras_clave(consulta)[:4])
        if not terminos:
            return []
        params = {"$q": terminos, "$limit": k, "$select": ",".join(self.CAMPOS)}
        if token := os.getenv("SECOP_APP_TOKEN"):
            params["$$app_token"] = token
        r = requests.get(self.DATASET, params=params, timeout=5)
        r.raise_for_status()
        return [
            Fragmento(self.nombre, f"SECOP {fila.get('id_contrato', '?')}",
                      "; ".join(f"{c}: {fila[c]}" for c in self.CAMPOS if fila.get(c)))
            for fila in r.json()
        ]


# --------------------------------------------------------------------------- #
# Utilidades de texto
# --------------------------------------------------------------------------- #
VACIAS = set("""a al algo ante antes como con contra cual cuando de del desde donde
dos e el ella ellas ellos en entre era es esa ese eso esta este esto estos fue ha
hay la las le les lo los mas me mi muy nada ni no nos o otra otro para pero poco
por porque que se ser si sin sobre su sus tambien te tiene todo tu un una uno unos
y ya yo vamos bueno entonces pues digamos osea o sea aqui alla eh este""".split())


def normalizar(texto: str) -> str:
    texto = unicodedata.normalize("NFD", texto.lower())
    return "".join(c for c in texto if unicodedata.category(c) != "Mn")


def palabras_clave(texto: str) -> list[str]:
    vistas, salida = set(), []
    for t in re.findall(r"[a-z0-9]+", normalizar(texto)):
        if len(t) > 2 and t not in VACIAS and t not in vistas:
            vistas.add(t)
            salida.append(t)
    return salida
