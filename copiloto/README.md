# Copiloto de reuniones BetaGroup (v0.1)

Un asistente que **entra a la reunión, escucha, lee lo que se comparte en pantalla,
se pone el sombrero que le pidas** (abogado, analista financiero, evaluador
técnico...), **se conecta a la memoria de BetaGroup que elijas** y te
**susurra en privado**: alertas con su cita, la frase exacta que podrías decir y
apuntes. Al terminar deja **acta, compromisos, borradores de observaciones y
misiones para el Army**.

> No es "otro notetaker". Notas y resúmenes ya los regalan Claude, Copilot, Gemini
> y Otter. Lo nuestro es el **experto en contratación pública conectado a la
> memoria de Beta** (pliegos, SECOP, RUES, talento, lecciones aprendidas) que
> **no afirma nada que no pueda citar**.

## Cómo funciona

```
 Reunión (Meet / Zoom / Teams)                     Memoria BetaGroup (la que elijas)
   │  Recall.ai · consola · archivo                 carpetas · Supabase · SECOP
   ▼                                                        │
 Transcripción en vivo ──► MOTOR (cada ~25 s o al preguntarle) ◄┘
                              │  Claude + rol + documentos clave (en caché)
                              ▼
                   VERIFICADOR de citas (determinista)
                   cita inexistente ⇒ la alerta baja a "verificar"
                              ▼
   Privado para ti: consola · Telegram · registro      →  CIERRE: acta.md + misiones.json
```

| Pieza | Archivo | Qué hace |
|---|---|---|
| Roles | `roles/*.md` | Un archivo por sombrero. Crear uno nuevo = copiar y editar, sin código. |
| Sesión | `sesion.py` | "Vamos a hablar de esto": tema, objetivo, rol, fuentes y documentos. Se arma a mano o desde una frase. |
| Memoria | `memoria/`, `fuentes.json` | Catálogo de fuentes de la empresa; cada reunión conecta sólo las que se eligen. |
| Motor | `motor.py` | Analiza por tramos, responde preguntas directas, cambia de rol en vivo, "ve" capturas de pantalla. |
| Verificador | `verificador.py` | Comprueba que cada cita exista de verdad en el material. Es la lección de `evals/`: un verificador barato delante del modelo elimina los falsos positivos dañinos. |
| Entradas | `entradas/` | Consola, archivo de transcripción y bot de Recall.ai (Meet/Zoom/Teams). |
| Salidas | `salidas/` | Consola, Telegram (sólo media/alta) y registro JSONL. |
| Cierre | `cierre.py` | Acta, compromisos (quién lo dijo), observaciones en borrador y misiones en estado `review`. |

## Uso rápido

Desde la raíz del repositorio:

```bash
pip install -r copiloto/requirements.txt
ant auth login            # o exporta ANTHROPIC_API_KEY

python -m copiloto roles                 # sombreros disponibles
python -m copiloto fuentes               # memoria disponible
python -m copiloto demo                  # reunión FICTICIA con el rol de abogado
```

### Antes de una reunión real

```bash
python -m copiloto preparar \
  "Reunión aclaratoria con la entidad sobre el proceso de interventoría. Actúa como abogado, conecta normativa, memoria_beta y SECOP" \
  --documentos ~/procesos/EJ-CM-014/ --salida sesion.json
# Revisa sesion.json (puntos a vigilar, fuentes) y ajústalo si hace falta.
```

### Durante la reunión

```bash
# Opción A — sin bot (tú escribes/pegas o usas un transcriptor local):
python -m copiloto reunion --sesion sesion.json --entrada consola

# Opción B — bot visible en Meet/Zoom/Teams vía Recall.ai:
export RECALL_API_KEY=...            # y RECALL_REGION si no es us-east-1
ngrok http 8787                      # URL pública para el webhook
python -m copiloto reunion --sesion sesion.json \
  --entrada recall:https://meet.google.com/abc-defg-hij --url-publica https://xxxx.ngrok.app

# Opción C — analizar una reunión ya grabada:
python -m copiloto reunion --sesion sesion.json --entrada archivo:transcripcion.txt
```

En consola: `? pregunta` (le preguntas al copiloto), `/rol analista_financiero`
(cambias de sombrero), `/pantalla captura.png` (le muestras lo que se comparte),
`/fin`. En la reunión también puedes decir en voz alta *"Copiloto, ¿qué dice el
pliego sobre las garantías?"*.

Para recibir las alertas en el celular, configura `TELEGRAM_BOT_TOKEN` y `TELEGRAM_CHAT_ID`.

## Conectar la memoria de BetaGroup

`fuentes.json` es el catálogo. Tipos disponibles:

- **carpeta**: documentos locales (`.md`, `.txt`, `.pdf`, `.docx`). Pon actas,
  experiencia, lecciones y normativa oficial en `memoria_local/` (no se sube a git).
- **supabase**: cualquier tabla del Army en modo lectura (`SUPABASE_URL` y
  `SUPABASE_KEY`, que debe ser **de sólo lectura**). Hay que ajustar `tabla` y
  columnas al esquema real.
- **secop**: SECOP II en vivo (datos.gov.co); `SECOP_APP_TOKEN` es opcional.

Los **documentos del proceso** (el pliego, las adendas) entran **íntegros** al
contexto, hasta 200.000 caracteres, y quedan en caché de prompt: así el copiloto
"se lee" el pliego entero y no sólo fragmentos. El resto de la memoria se
consulta por búsqueda en cada tramo.

Agregar una fuente nueva (por ejemplo, Drive o la base de análisis de
licitaciones) es implementar una clase con `buscar(consulta) -> [Fragmento]`.

## Privacidad y aspectos legales (Colombia)

- Grabar y procesar lo que dicen otras personas es **tratamiento de datos
  personales** (Ley 1581 de 2012). El bot entra **visible** y se presenta en el
  chat. En reuniones con entidades públicas, valida el procedimiento con el
  área jurídica antes de usarlo.
- **No conectes `talento`** (datos personales) en reuniones con terceros.
- El copiloto **apoya**; no reemplaza el criterio del abogado. Las observaciones
  son borradores y las misiones quedan en `review` hasta que alguien las apruebe.
- Las transcripciones, registros y actas se guardan en `reuniones/`, que está en
  `.gitignore`. **Este repositorio es público**: no subas datos de reuniones.

## Costos estimados por hora de reunión

- Recall.ai: unos US$0,50 de bot + US$0,15 de transcripción (precios 2026).
- Claude (`claude-opus-5-5`, esfuerzo `low` en vivo): unos 120 ciclos por hora.
  Con un pliego de unos 50.000 tokens en caché, la lectura en caché cuesta unos
  US$0,20 por millón de tokens. El total debería quedar en pocos dólares por
  hora; hay que medirlo en el piloto con `usage` en el registro.

## Estado y próximos pasos

**Hecho (v0.1):** roles, sesión desde lenguaje natural, memoria conectable
(carpetas, Supabase y SECOP), motor en vivo con preguntas directas, cambio de
rol y lectura de pantalla, verificador de citas, consola, Telegram, registro,
cierre con acta y misiones, y bot de Recall.ai. Hay 16 pruebas sin red
(`python -m pytest copiloto/tests`).

**Pendiente:**
1. **Probar en vivo con llaves reales.** Los campos de la API de Recall.ai
   (`recording_config`, mensaje de chat, formato del evento) hay que validarlos
   contra docs.recall.ai en la primera prueba.
2. Conectar las tablas reales del Army (talento, análisis de licitaciones) y
   escribir las misiones directamente en la cola `missions`.
3. Llenar `memoria_local/normativa` con los textos oficiales vigentes.
4. Medir en 10 reuniones internas: alertas útiles frente a ruido, latencia y
   costo. Esa es la evidencia para venderlo.
5. Panel web en vivo (Lovable) en lugar de la consola.
6. Captura automática de pantalla desde Recall.ai y, más adelante, voz (que el
   copiloto hable sólo cuando se le pregunte).
