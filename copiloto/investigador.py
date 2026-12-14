"""Verificador de afirmaciones en vivo: "¿eso es cierto?".

Cuando alguien en la reunión afirma algo que importa ("el contrato no se puede
ejecutar", "tocaría hacer 100 cambios", "la ley no lo permite"), el copiloto
sale a investigar por su cuenta, con herramientas:

  buscar_en_documentos  → busca y CUENTA en el contrato/pliego (hace la prueba)
  leer_documento        → lee la cláusula o página completa
  listar_documentos     → qué documentos hay y cuántas partes tienen
  buscar_en_memoria     → actas, experiencia, lecciones de BetaGroup
  consultar_secop       → contratos públicos comparables
  búsqueda web          → normas y jurisprudencia SÓLO en sitios oficiales

y devuelve un veredicto: cierto / falso / exagerado / parcialmente cierto /
sin verificar, con la evidencia, los pasos que hizo, el contraargumento y la
pregunta para desarmar la afirmación.

El verificador determinista se aplica igual: una cita que no aparece en lo que
las herramientas devolvieron se descarta, y un veredicto sin evidencia
verificable se degrada a "sin_verificar". En una negociación, decir "es falso"
sin prueba es peor que no decir nada.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from .memoria import Carpeta, Memoria
from .memoria.fuentes import Fragmento, Secop, normalizar
from .verificador import ESQUEMA_EVIDENCIAS, verificar_alertas

VEREDICTOS = ["cierto", "falso", "exagerado", "parcialmente_cierto", "sin_verificar"]

DOMINIOS_OFICIALES = [
    "secretariasenado.gov.co", "funcionpublica.gov.co", "suin-juriscol.gov.co",
    "colombiacompra.gov.co", "corteconstitucional.gov.co", "consejodeestado.gov.co",
    "cortesuprema.gov.co", "sic.gov.co", "supersociedades.gov.co", "boe.es",
]

ESQUEMA_VEREDICTO = {
    "type": "object",
    "properties": {
        "veredicto": {"type": "string", "enum": VEREDICTOS},
        "resumen": {"type": "string"},
        "explicacion": {"type": "string"},
        "que_hice": {"type": "array", "items": {"type": "string"}},
        "evidencias": ESQUEMA_EVIDENCIAS,
        "contraargumento": {"type": "string"},
        "pregunta_para_desarmarla": {"type": "string"},
        "confianza": {"type": "string", "enum": ["alta", "media", "baja"]},
    },
    "required": ["veredicto", "resumen", "explicacion", "que_hice", "evidencias",
                 "contraargumento", "pregunta_para_desarmarla", "confianza"],
    "additionalProperties": False,
}

SISTEMA = """Eres el investigador de BetaGroup en una reunión en curso. Te pasan una
afirmación que alguien hizo y debes comprobar si es cierta, rápido y con pruebas.

Método:
1. Descompón la afirmación en lo que se puede comprobar (¿qué cláusula?, ¿cuántos
   cambios?, ¿qué norma?, ¿qué plazo?).
2. HAZ LA PRUEBA con las herramientas: busca en los documentos, cuenta, lee la
   cláusula completa, consulta la memoria y, si hace falta, la norma oficial.
   Prefiere 2-5 búsquedas certeras a muchas vagas. Tienes poco tiempo.
3. Veredicto:
   - cierto / falso / exagerado / parcialmente_cierto SÓLO si tienes evidencia;
   - sin_verificar si no alcanzó la información (y di qué faltaría).
4. Evidencia: citas TEXTUALES copiadas de lo que devolvieron las herramientas
   (fuente y ubicación tal como aparecen). Para la web, la ubicación es la URL.
5. "resumen": una frase que se lea en 3 segundos ("Falso: sólo 4 de 25 cláusulas
   tocan el plazo").
6. "contraargumento": cómo responder en la mesa, firme y cordial.
7. "pregunta_para_desarmarla": la pregunta que obliga a la otra parte a precisar.
Nunca inventes cláusulas, normas, cifras ni citas."""


class Investigador:
    def __init__(self, llm, memoria: Memoria, documentos: Carpeta | None = None,
                 web: bool = True, dominios: list[str] | None = None,
                 limite_segundos: float = 75.0):
        self.llm = llm
        self.memoria = memoria
        self.documentos = documentos
        self.web = web
        self.dominios = dominios or DOMINIOS_OFICIALES
        self.limite_segundos = limite_segundos
        self.secop = next((f for f in memoria.fuentes if isinstance(f, Secop)), None)

    # ------------------------------------------------------------ herramientas ----
    def herramientas(self) -> list[dict]:
        def h(nombre, descripcion, propiedades, requeridas):
            return {"name": nombre, "description": descripcion, "strict": True,
                    "input_schema": {"type": "object", "properties": propiedades,
                                     "required": requeridas, "additionalProperties": False}}

        lista = [
            h("listar_documentos", "Lista los documentos del proceso (contrato, pliego, adendas) "
              "y cuántas partes tiene cada uno.", {}, []),
            h("buscar_en_documentos",
              "Busca un texto o expresión regular en TODOS los documentos del proceso. Devuelve "
              "cuántas partes coinciden en total y las primeras coincidencias con su ubicación. "
              "Úsalo para comprobar y CONTAR (por ejemplo, cuántas cláusulas mencionan 'plazo').",
              {"patron": {"type": "string", "description": "texto o regex (sin distinguir tildes/mayúsculas)"},
               "max_resultados": {"type": "integer"}}, ["patron", "max_resultados"]),
            h("leer_documento", "Lee completa una parte de un documento por su ubicación "
              "(por ejemplo 'contrato.md (parte 3)' o 'pliego.pdf p.12').",
              {"ubicacion": {"type": "string"}}, ["ubicacion"]),
            h("buscar_en_memoria", "Busca en la memoria de BetaGroup (actas pasadas, experiencia, "
              "lecciones, normativa local).", {"consulta": {"type": "string"}}, ["consulta"]),
        ]
        if self.secop:
            lista.append(h("consultar_secop", "Busca contratos comparables en SECOP II.",
                           {"consulta": {"type": "string"}}, ["consulta"]))
        if self.web:
            lista.append({"type": "web_search_20260318", "name": "web_search", "max_uses": 3,
                          "allowed_domains": self.dominios})
        return lista

    def _partes(self) -> list[Fragmento]:
        return self.documentos.fragmentos if self.documentos else []

    def ejecutar(self, nombre: str, entrada: dict) -> str:
        if nombre == "listar_documentos":
            conteo: dict[str, int] = {}
            for f in self._partes():
                nombre_doc = f.ubicacion.split(" (parte")[0].split(" p.")[0]
                conteo[nombre_doc] = conteo.get(nombre_doc, 0) + 1
            return "\n".join(f"- {d}: {n} partes" for d, n in conteo.items()) or "(no hay documentos del proceso)"

        if nombre == "buscar_en_documentos":
            patron = normalizar(entrada["patron"])
            try:
                regex = re.compile(patron, re.IGNORECASE)
            except re.error:
                regex = re.compile(re.escape(patron), re.IGNORECASE)
            hits = [f for f in self._partes() if regex.search(normalizar(f.texto))]
            ocurrencias = sum(len(regex.findall(normalizar(f.texto))) for f in hits)
            maximo = max(1, min(int(entrada.get("max_resultados") or 8), 20))
            cuerpo = "\n\n".join(f"{f.cita()}\n{f.texto}" for f in hits[:maximo])
            return (f"Coincidencias: {ocurrencias} en {len(hits)} de {len(self._partes())} partes.\n\n"
                    f"{cuerpo or '(ninguna)'}")

        if nombre == "leer_documento":
            buscada = entrada["ubicacion"].strip().lower()
            # "contrato.md" → todo el documento; "contrato.md (parte 3)" → esa parte.
            exactas = [f for f in self._partes() if f.ubicacion.lower() == buscada]
            todo = [f for f in self._partes() if f.ubicacion.lower().startswith(buscada)]
            partes = exactas if ("parte" in buscada or " p." in buscada) and exactas else todo or exactas
            if not partes:
                return "No existe esa ubicación. Usa listar_documentos o buscar_en_documentos."
            return "\n\n".join(f"{f.cita()}\n{f.texto}" for f in partes[:10])

        if nombre == "buscar_en_memoria":
            frags = [f for f in self.memoria.buscar(entrada["consulta"]) if f.fuente != "secop"]
            return "\n\n".join(f"{f.cita()}\n{f.texto}" for f in frags) or "(sin resultados)"

        if nombre == "consultar_secop" and self.secop:
            frags = self.secop.buscar(entrada["consulta"], 6)
            return "\n\n".join(f"{f.cita()}\n{f.texto}" for f in frags) or "(sin resultados)"

        raise ValueError(f"Herramienta desconocida: {nombre}")

    # ------------------------------------------------------------ investigar ------
    def investigar(self, quien: str, afirmacion: str, contexto_estable: str,
                   conversacion: str, instrucciones: list[str]) -> dict:
        corpus: list[str] = []

        def ejecutar_y_guardar(nombre, entrada):
            salida = self.ejecutar(nombre, entrada)
            corpus.append(salida)
            return salida

        mensaje = (
            ("## Instrucciones vigentes de tu dueño\n" + "\n".join(f"- {i}" for i in instrucciones) + "\n\n"
             if instrucciones else "")
            + f"## Conversación reciente\n{conversacion}\n\n"
            f"## Afirmación a verificar\n{quien} dijo: «{afirmacion}»"
        )
        datos, urls = self.llm.investigar(
            sistema=SISTEMA, contexto_estable=contexto_estable, mensaje=mensaje,
            herramientas=self.herramientas(), ejecutar=ejecutar_y_guardar,
            esquema=ESQUEMA_VEREDICTO, esfuerzo="medium", limite_segundos=self.limite_segundos)

        # Verificación: citas de documentos/memoria contra lo que devolvieron las
        # herramientas (y la conversación); citas web contra las URLs realmente vistas.
        web = [e for e in datos["evidencias"] if e["ubicacion"].startswith("http")]
        resto = [e for e in datos["evidencias"] if not e["ubicacion"].startswith("http")]
        texto_docs = "\n".join(f.texto for f in self._partes()) if self.documentos else ""
        v = verificar_alertas([{"tipo": "dato", "evidencias": resto}],
                              corpus_exacto="\n".join(corpus) + f"\n{conversacion}\n{texto_docs}",
                              corpus_difuso=corpus[-8:])[0]
        web_ok = [e for e in web if e["ubicacion"] in urls]
        datos["evidencias"] = v["evidencias"] + web_ok
        datos["citas_descartadas"] = v["citas_descartadas"] + (len(web) - len(web_ok))
        if datos["veredicto"] != "sin_verificar" and not datos["evidencias"]:
            datos["veredicto_original"] = datos["veredicto"]
            datos["veredicto"] = "sin_verificar"
            datos["confianza"] = "baja"
        datos.update(quien=quien, afirmacion=afirmacion)
        return datos


def misma_afirmacion(a: str, b: str) -> bool:
    return SequenceMatcher(None, normalizar(a), normalizar(b)).ratio() > 0.75
