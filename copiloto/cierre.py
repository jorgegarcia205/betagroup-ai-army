"""Cierre de la reunión: de lo dicho a la acción.

Produce:
  - acta.md          : resumen, decisiones, compromisos (quién/qué/cuándo),
                       riesgos, preguntas abiertas y borradores de observaciones.
  - misiones.json    : misiones sugeridas para el Army (buscar socio, verificar
                       RUES, evaluar talento...). Quedan en estado "review":
                       nada se ejecuta sin que una persona lo apruebe.
"""
from __future__ import annotations

import json
from pathlib import Path

from .llm import LLM
from .motor import Motor

ESQUEMA_CIERRE = {
    "type": "object",
    "properties": {
        "resumen": {"type": "string"},
        "decisiones": {"type": "array", "items": {"type": "string"}},
        "compromisos": {"type": "array", "items": {
            "type": "object",
            "properties": {"quien": {"type": "string"}, "que": {"type": "string"},
                           "cuando": {"type": "string"}, "dicho_por": {"type": "string"}},
            "required": ["quien", "que", "cuando", "dicho_por"], "additionalProperties": False}},
        "riesgos": {"type": "array", "items": {"type": "string"}},
        "preguntas_abiertas": {"type": "array", "items": {"type": "string"}},
        "observaciones_sugeridas": {"type": "array", "items": {
            "type": "object",
            "properties": {"tema": {"type": "string"}, "borrador": {"type": "string"},
                           "fundamento": {"type": "string"}},
            "required": ["tema", "borrador", "fundamento"], "additionalProperties": False}},
        "misiones_sugeridas": {"type": "array", "items": {
            "type": "object",
            "properties": {"agent_type": {"type": "string"}, "descripcion": {"type": "string"},
                           "parametros": {"type": "string"}},
            "required": ["agent_type", "descripcion", "parametros"], "additionalProperties": False}},
    },
    "required": ["resumen", "decisiones", "compromisos", "riesgos", "preguntas_abiertas",
                 "observaciones_sugeridas", "misiones_sugeridas"],
    "additionalProperties": False,
}

AGENTES_ARMY = """Agentes del Army a los que puedes proponer misiones (agent_type):
- secop_partners: buscar socios con experiencia en SECOP (parametros: tema, valor mínimo).
- rues_verifier: verificar RUP/renovación de una empresa por NIT (parametros: NIT o nombre).
- talent_evaluator: evaluar la base de talento contra perfiles exigidos (parametros: perfil).
- tender_analyst: análisis go/no-go de un proceso (parametros: número/URL del proceso).
- methodology_generator: borrador de metodología técnica (parametros: proceso y criterios).
- tarea_humana: algo que debe hacer una persona (parametros: responsable)."""


def cerrar(motor: Motor, llm: LLM, directorio: str | Path) -> dict:
    directorio = Path(directorio)
    directorio.mkdir(parents=True, exist_ok=True)
    transcripcion = "\n".join(i.linea() for i in motor.transcripcion)
    alertas = "\n".join(f"- [{a['tipo']}/{a['prioridad']}] {a['titulo']}: {a['mensaje']}"
                        for a in motor.alertas) or "(ninguna)"
    apuntes = "\n".join(f"- {a}" for a in motor.apuntes) or "(ninguno)"
    pantallas = "\n".join(f"- Pantalla {x.n} [{x.nota}]: {x.tesis} | Mostraba: {x.que_muestra[:400]}"
                          for x in motor.pantallas.todas if x.criticas and not x.sin_contenido()) or "(ninguna)"
    veredictos = "\n".join(f"- {v['quien']}: «{v['afirmacion']}» → {v['veredicto']}: {v['resumen']}"
                           for v in motor.veredictos) or "(ninguna)"

    mensaje = (
        f"{AGENTES_ARMY}\n\n## Apuntes tomados en vivo\n{apuntes}\n\n"
        f"## Alertas dadas en vivo\n{alertas}\n\n"
        f"## Afirmaciones verificadas en vivo\n{veredictos}\n\n"
        f"## Pantallas compartidas (crítica en vivo)\n{pantallas}\n\n"
        f"## Transcripción completa\n{transcripcion}\n\n"
        "Elabora el cierre. Compromisos sólo si alguien los dijo (indica quién lo dijo). "
        "Las observaciones sugeridas son borradores para que el equipo jurídico de BetaGroup "
        "las revise; cita la cláusula o norma que las fundamenta sólo si aparece en el material."
    )
    datos = llm.json(sistema="Eres el secretario técnico de BetaGroup y cierras una reunión.",
                     contexto_estable=motor.contexto_estable(), mensaje=mensaje,
                     esquema=ESQUEMA_CIERRE, esfuerzo="high", max_tokens=16000)

    (directorio / "acta.md").write_text(acta_markdown(motor, datos), encoding="utf-8")
    misiones = [{"agent_type": m["agent_type"], "status": "review", "origen": "copiloto",
                 "descripcion": m["descripcion"], "parametros": m["parametros"],
                 "reunion": motor.sesion.tema} for m in datos["misiones_sugeridas"]]
    (directorio / "misiones.json").write_text(json.dumps(misiones, ensure_ascii=False, indent=2),
                                              encoding="utf-8")
    return datos


def acta_markdown(motor: Motor, d: dict) -> str:
    s = motor.sesion
    lineas = [f"# Acta — {s.tema}", "", f"*Rol del copiloto:* {motor.rol.nombre}  ",
              f"*Participantes:* {', '.join(s.participantes) or 'no registrados'}", "",
              "> Borrador generado por el copiloto de BetaGroup. Revisar antes de enviar.", "",
              "## Resumen", d["resumen"], "", "## Decisiones"]
    lineas += [f"- {x}" for x in d["decisiones"]] or ["- (ninguna)"]
    lineas += ["", "## Compromisos", "| Quién | Qué | Cuándo | Dicho por |", "|---|---|---|---|"]
    lineas += [f"| {c['quien']} | {c['que']} | {c['cuando']} | {c['dicho_por']} |" for c in d["compromisos"]]
    lineas += ["", "## Riesgos"] + ([f"- {x}" for x in d["riesgos"]] or ["- (ninguno)"])
    lineas += ["", "## Preguntas abiertas"] + ([f"- {x}" for x in d["preguntas_abiertas"]] or ["- (ninguna)"])
    lineas += ["", "## Observaciones sugeridas (borrador para revisión jurídica)"]
    for o in d["observaciones_sugeridas"]:
        lineas += [f"### {o['tema']}", o["borrador"], f"*Fundamento:* {o['fundamento']}", ""]
    lineas += ["", "## Misiones sugeridas para el Army (en revisión)"]
    lineas += [f"- **{m['agent_type']}** — {m['descripcion']} ({m['parametros']})" for m in d["misiones_sugeridas"]]
    if motor.veredictos:
        lineas += ["", "## Afirmaciones verificadas", "| Quién | Afirmación | Veredicto | Por qué |", "|---|---|---|---|"]
        lineas += [f"| {v['quien']} | {v['afirmacion']} | **{v['veredicto'].replace('_', ' ')}** | {v['resumen']} |"
                   for v in motor.veredictos]
    vistas = [x for x in motor.pantallas.todas if x.criticas and not x.sin_contenido()]
    if vistas:
        lineas += ["", "## Pantallas compartidas", "| # | Nota | Quería que creyéramos | Qué mostraba |", "|---|---|---|---|"]
        lineas += [f"| {x.n} | {x.nota} | {x.tesis} | {x.que_muestra[:160].replace(chr(10), ' ')} |" for x in vistas]
    if motor.alertas:
        lineas += ["", "## Alertas dadas durante la reunión"]
        lineas += [f"- [{a['prioridad']}] {a['titulo']}" + (" *(sin cita verificable)*" if a.get("verificar") else "")
                   for a in motor.alertas]
    return "\n".join(lineas) + "\n"
