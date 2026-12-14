"""Revisión crítica de presentaciones.

Claude "ve" la presentación completa (cada diapositiva como imagen, con
gráficos y tablas, no sólo el texto) y la contrasta con:
  - el objetivo de la reunión (sesión),
  - los documentos clave del proceso (pliego, criterios de puntaje),
  - la memoria de BetaGroup conectada (experiencia, lecciones, SECOP).

Sirve antes de la reunión (para llegar alineados) y después (para mejorar).
Formatos: PDF (recomendado), PPTX (se convierte a PDF con LibreOffice si está
instalado; si no, se revisa sólo el texto), PNG/JPG (capturas sueltas).
"""
from __future__ import annotations

import base64
import shutil
import subprocess
import tempfile
from pathlib import Path

from .llm import LLM
from .memoria import Carpeta, Memoria
from .motor import ESQUEMA_ANALISIS
from .roles import Rol
from .sesion import Sesion
from .verificador import verificar_alertas

_EVIDENCIAS = ESQUEMA_ANALISIS["properties"]["alertas"]["items"]["properties"]["evidencias"]

ESQUEMA_REVISION = {
    "type": "object",
    "properties": {
        "veredicto": {"type": "string"},
        "calificacion": {"type": "integer", "minimum": 1, "maximum": 10},
        "alineacion_con_objetivo": {"type": "string"},
        "alineacion_con_documentos": {"type": "string"},
        "problemas_criticos": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "diapositiva": {"type": "integer"},
                "problema": {"type": "string"},
                "por_que_importa": {"type": "string"},
                "como_arreglarlo": {"type": "string"},
                "evidencias": _EVIDENCIAS,
            },
            "required": ["diapositiva", "problema", "por_que_importa", "como_arreglarlo", "evidencias"],
            "additionalProperties": False}},
        "por_diapositiva": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "diapositiva": {"type": "integer"},
                "titulo": {"type": "string"},
                "que_falla": {"type": "string"},
                "sugerencia": {"type": "string"},
            },
            "required": ["diapositiva", "titulo", "que_falla", "sugerencia"],
            "additionalProperties": False}},
        "afirmaciones_sin_soporte": {"type": "array", "items": {
            "type": "object",
            "properties": {"diapositiva": {"type": "integer"}, "afirmacion": {"type": "string"},
                           "riesgo": {"type": "string"}},
            "required": ["diapositiva", "afirmacion", "riesgo"], "additionalProperties": False}},
        "preguntas_dificiles": {"type": "array", "items": {"type": "string"}},
        "top_cambios": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["veredicto", "calificacion", "alineacion_con_objetivo", "alineacion_con_documentos",
                 "problemas_criticos", "por_diapositiva", "afirmaciones_sin_soporte",
                 "preguntas_dificiles", "top_cambios"],
    "additionalProperties": False,
}

MIME_IMAGEN = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}


def pptx_a_pdf(ruta: Path, destino: Path) -> Path | None:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return None
    subprocess.run([soffice, "--headless", "--convert-to", "pdf", "--outdir", str(destino), str(ruta)],
                   check=True, capture_output=True, timeout=180)
    pdf = destino / f"{ruta.stem}.pdf"
    return pdf if pdf.exists() else None


def texto_de_presentacion(ruta: Path) -> str:
    """Texto plano (para buscar en memoria y verificar citas)."""
    ext = ruta.suffix.lower()
    try:
        if ext == ".pdf":
            from pypdf import PdfReader

            return "\n".join(f"[Diapositiva {i + 1}] {p.extract_text() or ''}"
                             for i, p in enumerate(PdfReader(str(ruta)).pages))
        if ext == ".pptx":
            from pptx import Presentation

            return "\n".join(
                f"[Diapositiva {i + 1}] " + " ".join(sh.text_frame.text for sh in d.shapes if sh.has_text_frame)
                for i, d in enumerate(Presentation(str(ruta)).slides))
    except ImportError:
        pass
    return ""


def _bloque_pdf(ruta: Path) -> dict:
    return {"type": "document", "title": ruta.name, "source": {
        "type": "base64", "media_type": "application/pdf",
        "data": base64.standard_b64encode(ruta.read_bytes()).decode()}}


def bloques_de_presentacion(rutas: list[Path]) -> tuple[list[dict], str]:
    """Convierte los archivos en bloques que Claude puede ver + su texto."""
    bloques, textos = [], []
    with tempfile.TemporaryDirectory() as tmp:
        for ruta in rutas:
            ext = ruta.suffix.lower()
            if ext == ".pptx":
                textos.append(texto_de_presentacion(ruta))
                pdf = pptx_a_pdf(ruta, Path(tmp))
                if pdf is None:  # sin LibreOffice: sólo texto
                    bloques.append({"type": "text", "text": f"(Presentación {ruta.name}, sólo texto)\n{textos[-1]}"})
                else:
                    bloques.append(_bloque_pdf(pdf))
            elif ext == ".pdf":
                textos.append(texto_de_presentacion(ruta))
                bloques.append(_bloque_pdf(ruta))
            elif ext in MIME_IMAGEN:
                bloques.append({"type": "image", "source": {
                    "type": "base64", "media_type": MIME_IMAGEN[ext],
                    "data": base64.standard_b64encode(ruta.read_bytes()).decode()}})
            else:
                raise ValueError(f"Formato no soportado: {ruta.name} (usa PDF, PPTX, PNG o JPG)")
    return bloques, "\n".join(t for t in textos if t)


def revisar(rutas: list[str | Path], llm: LLM, rol: Rol, sesion: Sesion, memoria: Memoria) -> dict:
    rutas = [Path(r).expanduser() for r in rutas]
    bloques, texto = bloques_de_presentacion(rutas)

    documentos_clave = ""
    if sesion.documentos:
        carpeta = Carpeta("documentos", sesion.documentos, "Documentos del proceso")
        documentos_clave = carpeta.texto_completo(sesion.limite_documentos_clave)
        memoria.fuentes.insert(0, carpeta)
    fragmentos = memoria.buscar(texto[:3000] or sesion.tema, k_por_fuente=6)

    contexto = "\n\n".join(p for p in [
        f"# Tu rol: {rol.nombre}\n{rol.instrucciones}",
        f"# Sesión\n{sesion.resumen()}",
        f"# Documentos clave (texto íntegro)\n{documentos_clave}" if documentos_clave else "",
    ] if p)
    memoria_txt = "\n\n".join(f"{f.cita()}\n{f.texto}" for f in fragmentos) or "(sin resultados)"
    instruccion = (
        f"## Memoria de BetaGroup relevante\n{memoria_txt}\n\n"
        "Revisa la presentación adjunta. Numera las diapositivas desde 1 (0 = comentario general). "
        "En 'por_diapositiva' incluye sólo las que tengan algo que mejorar. Las evidencias deben ser "
        "citas textuales del material (documentos clave, memoria o la propia presentación)."
    )
    datos = llm.json(sistema="Eres el revisor crítico de presentaciones de BetaGroup.",
                     contexto_estable=contexto, mensaje=bloques + [{"type": "text", "text": instruccion}],
                     esquema=ESQUEMA_REVISION, esfuerzo="high", max_tokens=16000)

    # Las citas que no existen en el material se descartan (y se marca el problema).
    corpus = f"{documentos_clave}\n{texto}\n" + "\n".join(f.texto for f in fragmentos)
    for p in datos["problemas_criticos"]:
        v = verificar_alertas([{"tipo": "dato", "evidencias": p["evidencias"]}], corpus,
                              [f.texto for f in fragmentos])[0]
        p["citas_descartadas"] = v["citas_descartadas"]
        p["evidencias"] = v["evidencias"]
    return datos


def revision_markdown(datos: dict, titulo: str) -> str:
    l = [f"# Revisión crítica — {titulo}", "",
         f"**Calificación: {datos['calificacion']}/10.** {datos['veredicto']}", "",
         "## Alineación", f"- **Con el objetivo:** {datos['alineacion_con_objetivo']}",
         f"- **Con los documentos del proceso:** {datos['alineacion_con_documentos']}", "",
         "## Los cambios que más importan"]
    l += [f"{i}. {c}" for i, c in enumerate(datos["top_cambios"], 1)]
    l += ["", "## Problemas críticos"]
    for p in datos["problemas_criticos"]:
        donde = "General" if p["diapositiva"] == 0 else f"Diapositiva {p['diapositiva']}"
        l += [f"### {donde}: {p['problema']}", f"*Por qué importa:* {p['por_que_importa']}  ",
              f"*Cómo arreglarlo:* {p['como_arreglarlo']}"]
        l += [f"> 📄 {e['fuente']} · {e['ubicacion']}: “{e['cita_textual']}”" for e in p["evidencias"]]
        if p.get("citas_descartadas"):
            l.append(f"*({p['citas_descartadas']} cita(s) descartada(s) por no aparecer en el material: verificar.)*")
        l.append("")
    if datos["afirmaciones_sin_soporte"]:
        l += ["## Afirmaciones que un evaluador puede desmontar"]
        l += [f"- **D{a['diapositiva']}:** “{a['afirmacion']}” — {a['riesgo']}" for a in datos["afirmaciones_sin_soporte"]]
        l.append("")
    l += ["## Diapositiva por diapositiva", "| # | Título | Qué falla | Sugerencia |", "|---|---|---|---|"]
    l += [f"| {d['diapositiva']} | {d['titulo']} | {d['que_falla']} | {d['sugerencia']} |" for d in datos["por_diapositiva"]]
    l += ["", "## Preguntas difíciles para preparar"] + [f"- {q}" for q in datos["preguntas_dificiles"]]
    return "\n".join(l) + "\n"
