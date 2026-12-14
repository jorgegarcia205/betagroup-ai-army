"""Pruebas sin red: un LLM falso sustituye a Claude."""
from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

import pytest

from copiloto import cierre, entradas
from copiloto.entradas import parsear_linea, recall
from copiloto.memoria import Carpeta, Memoria
from copiloto.memoria.fuentes import palabras_clave, trocear
from copiloto.motor import Intervencion, Motor
from copiloto.roles import cargar_roles, parsear_rol
from copiloto.sesion import Sesion, preparar_desde_instruccion
from copiloto.verificador import verificar_alertas

EJ = Path(__file__).resolve().parent.parent / "ejemplos"
CITA_REAL = "Garantía de seriedad de la oferta: diez por ciento (10%) del presupuesto oficial"
CITA_INVENTADA = "La entidad podrá aceptar cualquier código UNSPSC a su criterio"


class LLMFalso:
    """Devuelve respuestas fijas y registra lo que recibió."""

    def __init__(self):
        self.llamadas: list[dict] = []

    def json(self, *, sistema, contexto_estable, mensaje, esquema, esfuerzo="low", max_tokens=4000):
        self.llamadas.append({"contexto": contexto_estable, "mensaje": mensaje, "esquema": esquema})
        props = esquema["properties"]
        if "alertas" in props:
            return {
                "alertas": [
                    {"tipo": "contradiccion", "prioridad": "alta",
                     "titulo": "La garantía dicha (5%) contradice el pliego (10%)",
                     "mensaje": "El pliego exige 10%.", "sugerencia_para_decir": "¿Saldrá adenda?",
                     "evidencias": [{"fuente": "documentos", "ubicacion": "pliego §4.1",
                                     "cita_textual": CITA_REAL}],
                     "confianza": "alta"},
                    {"tipo": "riesgo_legal", "prioridad": "alta",
                     "titulo": "Código UNSPSC flexible",
                     "mensaje": "Afirmación sin soporte.", "sugerencia_para_decir": "",
                     "evidencias": [{"fuente": "documentos", "ubicacion": "pliego §3",
                                     "cita_textual": CITA_INVENTADA}],
                     "confianza": "media"},
                ],
                "apuntes": ["La entidad dice que observaciones vencen el 18 de diciembre."],
            }
        if "respuesta" in props:
            return {"respuesta": "No hay anticipo; 80% mensual y 20% a la liquidación.",
                    "evidencias": [{"fuente": "documentos", "ubicacion": "pliego §2.2",
                                    "cita_textual": "No se pactará anticipo ni pago anticipado."}]}
        if "decisiones" in props:
            return {"resumen": "Reunión aclaratoria.", "decisiones": [],
                    "compromisos": [{"quien": "Entidad", "que": "Ampliar plazo de ofertas",
                                     "cuando": "por confirmar", "dicho_por": "Carlos Ruiz"}],
                    "riesgos": ["Garantía"], "preguntas_abiertas": [],
                    "observaciones_sugeridas": [{"tema": "Garantía", "borrador": "Solicitamos aclarar...",
                                                 "fundamento": "Pliego 4.1"}],
                    "misiones_sugeridas": [{"agent_type": "rues_verifier", "descripcion": "Verificar socio",
                                            "parametros": "NIT 900000000"}]}
        if "veredicto" in props:
            return {"veredicto": "No está alineada con el criterio de experiencia.", "calificacion": 5,
                    "alineacion_con_objetivo": "Parcial.", "alineacion_con_documentos": "Omite el UNSPSC.",
                    "problemas_criticos": [
                        {"diapositiva": 3, "problema": "Garantía mal citada", "por_que_importa": "Rechazo",
                         "como_arreglarlo": "Poner 10%", "evidencias": [
                             {"fuente": "documentos", "ubicacion": "pliego §4.1", "cita_textual": CITA_REAL},
                             {"fuente": "documentos", "ubicacion": "pliego §9", "cita_textual": CITA_INVENTADA}]}],
                    "por_diapositiva": [{"diapositiva": 1, "titulo": "Portada", "que_falla": "Sin mensaje",
                                         "sugerencia": "Decir qué se pide"}],
                    "afirmaciones_sin_soporte": [{"diapositiva": 2, "afirmacion": "Líderes del sector",
                                                  "riesgo": "Sin evidencia"}],
                    "preguntas_dificiles": ["¿Qué contratos acreditan?"], "top_cambios": ["Corregir garantía"]}
        if "tema" in props:
            return {"tema": "Reunión DPS", "rol": "rol_que_no_existe", "objetivo": "x",
                    "fuentes": ["secop", "fuente_inventada"], "puntos_a_vigilar": ["plazos"],
                    "participantes": []}
        raise AssertionError("esquema inesperado")

    def describir_imagen(self, *, imagen, tipo_mime, instruccion):
        return "Diapositiva: 'Cronograma — cierre 22 de diciembre'"


class SalidaMemoria:
    def __init__(self):
        self.alertas, self.respuestas, self.apuntes = [], [], []

    def alerta(self, a):
        self.alertas.append(a)

    def respuesta(self, p, d):
        self.respuestas.append((p, d))

    def apunte(self, t):
        self.apuntes.append(t)


def nuevo_motor(llm=None, salida=None):
    sesion = Sesion.cargar(EJ / "sesion_demo.json")
    sesion.documentos = str(EJ / "documentos")
    memoria = Memoria([Carpeta("memoria_demo", EJ / "memoria_beta")])
    return Motor(sesion, cargar_roles(), memoria, llm or LLMFalso(), [salida or SalidaMemoria()],
                 en_segundo_plano=False)


# ---------------------------------------------------------------- roles ----
def test_roles_cargan_y_parsean():
    roles = cargar_roles()
    assert {"abogado_contratacion", "analista_financiero", "evaluador_tecnico",
            "asistente_general"} <= set(roles)
    r = parsear_rol("---\nid: x\nnombre: X\nalertas: a, b\n---\nHaz algo.")
    assert r.alertas == ["a", "b"] and r.instrucciones == "Haz algo."


# -------------------------------------------------------------- memoria ----
def test_trocear_respeta_tamano():
    texto = "\n\n".join(["párrafo " * 50] * 10)
    assert all(len(t) <= 900 for t in trocear(texto))


def test_busqueda_bm25_encuentra_clausula():
    carpeta = Carpeta("documentos", EJ / "documentos")
    top = carpeta.buscar("¿de cuánto es la garantía de seriedad?", k=1)
    assert top and "seriedad" in top[0].texto.lower()
    assert palabras_clave("Garantía de SERIEDAD") == ["garantia", "seriedad"]


def test_memoria_tolera_fuente_caida():
    class Rota:
        nombre, descripcion = "rota", ""

        def buscar(self, consulta, k=4):
            raise RuntimeError("caída")

    m = Memoria([Rota(), Carpeta("memoria_demo", EJ / "memoria_beta")])
    assert m.buscar("lecciones adenda experiencia")


# ---------------------------------------------------------- verificador ----
def test_verificador_acepta_cita_real_y_degrada_inventada():
    corpus = (EJ / "documentos" / "pliego_EJ-CM-014-2026.md").read_text(encoding="utf-8")
    alertas = verificar_alertas(
        [{"tipo": "contradiccion", "prioridad": "alta", "confianza": "alta",
          "evidencias": [{"cita_textual": CITA_REAL}]},
         {"tipo": "riesgo_legal", "prioridad": "alta", "confianza": "alta",
          "evidencias": [{"cita_textual": CITA_INVENTADA}]}],
        corpus_exacto=corpus, corpus_difuso=[])
    assert alertas[0]["verificar"] is False and len(alertas[0]["evidencias"]) == 1
    assert alertas[1]["verificar"] is True and alertas[1]["prioridad"] == "baja"
    assert alertas[1]["citas_descartadas"] == 1


def test_verificador_tolera_puntuacion_distinta():
    alertas = verificar_alertas(
        [{"tipo": "dato", "prioridad": "media", "confianza": "media",
          "evidencias": [{"cita_textual": "no se pactara anticipo, ni pago anticipado"}]}],
        corpus_exacto="", corpus_difuso=["2.2 No se pactará anticipo ni pago anticipado."])
    assert len(alertas[0]["evidencias"]) == 1


# ------------------------------------------------------------- entradas ----
@pytest.mark.parametrize("linea,esperado", [
    ("[00:01:23] Ana (DPS): hola", (83.0, "Ana (DPS)", "hola")),
    ("Jorge: ¿y el plazo?", (None, "Jorge", "¿y el plazo?")),
    ("1:02:03 Carlos: listo", (3723.0, "Carlos", "listo")),
    ("línea sin hablante", None),
])
def test_parsear_linea(linea, esperado):
    assert parsear_linea(linea) == esperado


def test_evento_recall_a_intervencion():
    evento = {"event": "transcript.data", "data": {"data": {
        "words": [{"text": "el"}, {"text": "plazo"}, {"text": "vence"}],
        "participant": {"name": "Laura"}}}}
    i = recall.evento_a_intervencion(evento)
    assert i.hablante == "Laura" and i.texto == "el plazo vence"
    assert recall.evento_a_intervencion({"event": "bot.status_change"}) is None


def test_webhook_rechaza_token_invalido_y_acepta_valido():
    motor = nuevo_motor()
    servidor, token = recall.servidor_webhook(motor, puerto=0)
    puerto = servidor.server_address[1]
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    cuerpo = json.dumps({"event": "transcript.data", "data": {"data": {
        "words": [{"text": "hola"}], "participant": {"name": "Ana"}}}}).encode()
    try:
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(urllib.request.Request(
                f"http://127.0.0.1:{puerto}/recall?token=malo", data=cuerpo, method="POST"))
        urllib.request.urlopen(urllib.request.Request(
            f"http://127.0.0.1:{puerto}/recall?token={token}", data=cuerpo, method="POST"))
    finally:
        servidor.shutdown()
    assert motor.transcripcion[-1].texto == "hola"


# ---------------------------------------------------------------- motor ----
def test_reunion_demo_completa(tmp_path):
    llm, salida = LLMFalso(), SalidaMemoria()
    motor = nuevo_motor(llm, salida)
    entradas.desde_archivo(motor, EJ / "transcripcion_demo.txt")

    # El pliego va íntegro en el contexto estable (cacheado).
    assert "PLIEGO DE CONDICIONES" in llm.llamadas[0]["contexto"]
    assert "Abogado de contratación" in llm.llamadas[0]["contexto"]

    # "Jorge: Copiloto, ..." se respondió como pregunta directa, con cita verificada.
    assert salida.respuestas and "anticipo" in salida.respuestas[0][0]
    assert salida.respuestas[0][1]["evidencias"]

    # Alertas: la de cita real pasa; la de cita inventada queda como "verificar".
    por_titulo = {a["titulo"]: a for a in salida.alertas}
    assert por_titulo["La garantía dicha (5%) contradice el pliego (10%)"]["verificar"] is False
    assert por_titulo["Código UNSPSC flexible"]["verificar"] is True
    # No se repiten alertas entre ciclos.
    assert len(salida.alertas) == len(por_titulo)
    assert salida.apuntes

    datos = cierre.cerrar(motor, llm, tmp_path)
    acta = (tmp_path / "acta.md").read_text(encoding="utf-8")
    misiones = json.loads((tmp_path / "misiones.json").read_text(encoding="utf-8"))
    assert "Compromisos" in acta and "Carlos Ruiz" in acta
    assert misiones[0]["status"] == "review" and datos["misiones_sugeridas"]


def test_analisis_por_tramos_con_reloj_de_la_reunion():
    llm = LLMFalso()
    motor = nuevo_motor(llm)
    motor.min_caracteres, motor.cada_segundos = 50, 25
    motor.recibir(Intervencion("Ana", "x" * 60, 0))
    motor.recibir(Intervencion("Ana", "y" * 60, 10))   # 10 s: aún no
    assert len(llm.llamadas) == 0
    motor.recibir(Intervencion("Ana", "z" * 60, 30))   # 30 s: analiza
    assert len(llm.llamadas) == 1


def test_cambio_de_rol_y_pantalla():
    llm = LLMFalso()
    motor = nuevo_motor(llm)
    motor.cambiar_rol("analista_financiero")
    assert "analista financiero" in motor.contexto_estable().lower()
    with pytest.raises(KeyError):
        motor.cambiar_rol("astronauta")
    motor.ver_pantalla(b"\x89PNG", "image/png")
    assert motor.transcripcion[-1].hablante == "Pantalla compartida"


def test_preparar_sesion_filtra_roles_y_fuentes_desconocidos():
    catalogo = {"secop": {"tipo": "secop"}, "normativa": {"tipo": "carpeta", "ruta": "x"}}
    s = preparar_desde_instruccion("reunión con DPS, actúa como abogado", LLMFalso(),
                                   cargar_roles(), catalogo)
    assert s.rol == "asistente_general" and s.fuentes == ["secop"]


# ------------------------------------------------------------- revisor ----
def test_revision_de_presentacion_filtra_citas_inventadas(tmp_path):
    from copiloto import revisor

    imagen = tmp_path / "diapositiva.png"
    imagen.write_bytes(b"\x89PNG\r\n")
    llm = LLMFalso()
    sesion = Sesion(tema="Propuesta", rol="critico_presentaciones", objetivo="Ganar puntaje",
                    documentos=str(EJ / "documentos"))
    datos = revisor.revisar([imagen], llm, cargar_roles()["critico_presentaciones"], sesion,
                            Memoria([Carpeta("memoria_demo", EJ / "memoria_beta")]))
    bloques = llm.llamadas[0]["mensaje"]
    assert bloques[0]["type"] == "image" and bloques[-1]["type"] == "text"
    assert "PLIEGO DE CONDICIONES" in llm.llamadas[0]["contexto"]
    problema = datos["problemas_criticos"][0]
    assert len(problema["evidencias"]) == 1 and problema["citas_descartadas"] == 1
    md = revisor.revision_markdown(datos, "propuesta.pdf")
    assert "Calificación: 5/10" in md and "descartada" in md


def test_revisor_rechaza_formato_desconocido(tmp_path):
    from copiloto import revisor

    f = tmp_path / "notas.xyz"
    f.write_text("x")
    with pytest.raises(ValueError):
        revisor.bloques_de_presentacion([f])


# ----------------------------------------------------------------- voz ----
def test_frase_de_voz_es_corta_y_util():
    from copiloto.salidas.voz import frase_de_alerta

    frase = frase_de_alerta({"titulo": "Garantía: 5% dicho vs 10% en pliego.",
                             "sugerencia_para_decir": "¿Lo confirman por adenda?"})
    assert frase == "Garantía: 5% dicho vs 10% en pliego. Puedes decir: ¿Lo confirman por adenda?"


# ----------------------------------------------------------------- MCP ----
def test_servidor_mcp_expone_herramientas_y_busca():
    import asyncio

    from copiloto import servidor_mcp

    async def probar():
        nombres = {t.name for t in await servidor_mcp.servidor.list_tools()}
        assert {"buscar_en_memoria", "revisar_presentacion", "analizar_reunion"} <= nombres

    asyncio.run(probar())
    res = servidor_mcp.buscar_en_memoria("compromiso verbal adenda", fuentes=["memoria_demo"])
    assert res and res[0]["fuente"] == "memoria_demo"
    assert "talento" not in servidor_mcp._fuentes_por_defecto()
