# Copiloto de reuniones BetaGroup (v0.5)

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

**Recomendado: modo local.** El copiloto escucha y ve desde **tu PC**: sin bot,
sin Recall.ai y sin que nadie lo vea entrar. Sirve con Meet, Teams, Zoom o en
una reunión presencial.

```bash
pip install -r copiloto/requirements-local.txt     # una vez
python -m copiloto reunion --sesion sesion.json --entrada local
```

- **Oídos:** el audio del PC es lo que dicen los demás ("Contraparte") y tu
  micrófono eres tú. Así distingue quién habló sin configurar nada. La
  transcripción la hace **Whisper en tu PC**: sin API, sin internet y sin costo.
  La primera vez descarga el modelo. `--whisper small` es el equilibrio; usa
  `medium` o `large-v3` si tienes GPU.
- **Ojos:** mira la pantalla cada 5 segundos (`--cada-pantalla`; capturar es
  local y gratis). Cuando aparece una pantalla **nueva y quieta**, la critica
  **junto con lo que se dice mientras está visible**: ver "Diapositivas" abajo.
  `--monitor 2` mira la segunda pantalla y `--sin-pantalla` la apaga.
- **Cerebro:** Claude, por API. Es lo único que sale a internet, y le llega
  texto e imágenes de la pantalla, nunca el audio.
- **No participa.** Te habla solo a ti, por consola, Telegram o voz. Le puedes
  hablar en voz alta por su nombre, *"⟨nombre⟩, verifica eso"*, y te oye por tu
  micrófono (ver "Nombre" abajo).
  Mientras escucha, la consola acepta `/verifica`, `/instruccion` y los demás
  comandos.
- **Usa audífonos**, para que el micrófono no recoja a los demás. Si no, hay un
  filtro que descarta las frases repetidas entre ambos canales.
- En Windows el audio del PC se captura sin instalar nada más. En macOS se
  necesita un dispositivo de loopback, como BlackHole.
- Que no se vea no lo hace invisible ante la ley: **avisa que usas un
  asistente que toma notas** (Ley 1581).

El copiloto también **lee la mesa** (🧠): deduce el objetivo real de la
contraparte aunque no lo diga, detecta cambios de postura y tácticas, y propone
la jugada que más te acerca a **tu** objetivo de la sesión. Por ejemplo:
"tumbar esta presentación" o "mantener el contrato".

### Diapositivas: lo que se muestra + lo que se dice de ella

Quien presenta se queda en una diapositiva y la explica. El asistente no lee la
diapositiva sola ni oye la explicación sola: **las cruza**. Cada diapositiva se
critica con todo lo que se dijo mientras estaba en pantalla, con tu objetivo,
tus instrucciones, los documentos clave y la memoria de BetaGroup:

| Alerta | Qué detecta |
|---|---|
| 🔀 `dice_vs_muestra` | Lo que DICE no cuadra con lo que MUESTRA ("40 % de ahorro" con una diapositiva que dice 15 %). |
| 🧮 `dato_sin_soporte` | Cifras sin fuente, sumas que no dan, gráficas con ejes engañosos, "líderes del sector" sin prueba. |
| 🕳️ `omision` | Lo que calla: riesgos, costos, plazos, supuestos, lo que exige el pliego. |
| 🪶 `argumento_debil` | Saltos lógicos, conclusiones que no se siguen, relleno. |

Además da una **nota** (sólida, discutible, floja o engañosa), la **tesis**
("quiere que creas que…"), la pregunta que la tumba (o cómo blindarla, si es
nuestra) y manda a verificar las afirmaciones de hecho.

Cuándo critica, para no gastar de más:
- al **cambiar** de diapositiva, la que se cierra con todo lo dicho sobre ella;
- si el presentador **se queda mucho** en una (45 s y unas 600 letras), da una
  crítica parcial sin esperar el cambio (máximo 3 por diapositiva);
- si **vuelven** a una ya vista, lo nuevo se suma a esa;
- solo cuenta una pantalla **quieta** (igual en dos capturas seguidas): las
  animaciones terminan de armarse y el mosaico de caras de la videollamada no
  gasta llamadas. Si aun así ve solo caras, la marca y no la vuelve a criticar.

Cada crítica es una sola llamada (imagen + texto). Todas las diapositivas quedan
en el acta con su nota. Si tienes el archivo antes de la reunión, `revisar`
(abajo) hace la revisión completa del deck y la crítica en vivo se encarga de
cómo lo explican.

### Nombre: cómo lo llamas en voz alta

El nombre se cambia sin tocar código: `--nombre`, el campo `"nombre"` de la
sesión o la variable `COPILOTO_NOMBRE`. Admite variantes separadas por coma,
por si Whisper lo escribe distinto (`--nombre "Atenea,Atenia"`). También
entiende *"Oye ⟨nombre⟩, …"* y tolera errores leves de la transcripción. Solo
obedece a tu micrófono, nunca a la contraparte. Mientras eliges uno, responde a
"copiloto". Conviene un nombre poco común y de 3 sílabas o más, para que no se
active solo.

### Tope de llamadas a la API

Cada reunión tiene un **máximo de llamadas** a Claude (`--max-llamadas`, o el
campo `"max_llamadas"` de la sesión; por defecto 150). Todo cuenta: análisis,
diapositivas, cada paso de una verificación, tus preguntas y el acta.

- El 10 % queda en **reserva** para ti: aunque se agote lo automático, tus
  preguntas, las verificaciones que tú pides y el acta siguen funcionando.
- Se modera solo: al 60 % verifica por su cuenta solo lo de prioridad alta; al
  80 % analiza la mitad de seguido. Te avisa (⛽) al 50 %, al 80 % y en el tope.
- `/presupuesto` muestra cuántas van. Al final imprime llamadas y tokens, para
  calibrar el tope con datos reales.

Otras entradas:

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
`/fin`. En la reunión también puedes decir en voz alta *"⟨nombre⟩, ¿qué dice el
pliego sobre las garantías?"*.

Para recibir las alertas en el celular, configura `TELEGRAM_BOT_TOKEN` y `TELEGRAM_CHAT_ID`.

## Verificar en vivo lo que dice la otra parte ("¿eso es cierto?")

Es lo que más valor da en una negociación. Si la contraparte dice *"el contrato
no se puede ejecutar"* o *"tocaría hacer 100 cambios"*, el copiloto:

1. **Detecta la afirmación.** Lo hace solo, cuando la afirmación mueve la mesa, o
   cuando tú dices *"⟨nombre⟩, verifica eso"* o escribes `/verifica`.
2. **Sale a investigar en paralelo, sin frenar la reunión.** Usa herramientas:
   busca y **cuenta** en el contrato, lee la cláusula completa, consulta la
   memoria de Beta y SECOP, y busca la norma en **sitios oficiales**
   (Secretaría del Senado, Función Pública, SUIN, Colombia Compra, altas cortes,
   BOE). Tiene un límite de unos 75 segundos para no llegar tarde.
3. **Te da un veredicto**: ✅ cierto · ❌ falso · 📏 exagerado · ◐ parcialmente
   cierto · ❔ sin verificar. Trae la evidencia textual, lo que revisó, **cómo
   responder** y **la pregunta para desarmar la afirmación**.

```
🔎 📏 EXAGERADO — Andrés Pardo (Contratante): «tocaría hacer más de cien cambios al contrato»
   Exagerado: el contrato tiene 18 cláusulas y la 10 permite un otrosí puntual.
   🗣️ Responde: Basta un otrosí al plazo; las demás cláusulas siguen vigentes.
   ❓ Pregunta: «¿Cuáles serían esos cien cambios? ¿Podemos listarlos?»
   📄 documentos · contrato (parte 2): “Las modificaciones no requieren renegociar las demás cláusulas”
   🧪 Qué revisé: Conté las cláusulas → Leí la cláusula 10
```

**Regla de oro:** si el veredicto no tiene una cita que exista de verdad en lo
que revisó, baja a "sin verificar". En una negociación, decir "es falso" sin
prueba es peor que no decir nada.

**Instrucciones**, antes o en mitad de la reunión:
- Antes: `--instruccion "sé muy duro con todo lo de plazos"` (se puede repetir),
  o el campo `instrucciones` de la sesión.
- En vivo: `/instruccion no aceptes la terminación sin alternativas`, o en voz
  alta *"⟨nombre⟩, instrucción: …"*.
- Mandan sobre el criterio del copiloto y llegan a cada análisis y a cada
  verificación.

Demo, con datos ficticios: `python -m copiloto demo --negociacion`.

Desde Claude: la herramienta MCP `verificar_afirmacion` hace lo mismo. Sirve,
por ejemplo, para preguntarle desde el celular en plena reunión.

## Revisar presentaciones (crítico, para llegar alineados)

```bash
python -m copiloto revisar propuesta.pdf --objetivo "Que el comité apruebe la alianza" \
  --documentos ~/procesos/EJ-CM-014/ --fuentes memoria_beta,secop
```

Claude **ve** cada diapositiva como imagen, con gráficos y tablas, y no solo su
texto. La contrasta con el objetivo, el pliego o los criterios de puntaje y la
memoria de Beta. El informe trae:

- calificación de 1 a 10 y veredicto;
- alineación con el objetivo y con los documentos;
- los cambios que más importan;
- problemas críticos con la diapositiva y cómo arreglarlos (y su cita);
- afirmaciones que un evaluador puede desmontar;
- tabla diapositiva por diapositiva;
- las preguntas difíciles que van a hacer.

Formatos: PDF (recomendado), PPTX (se convierte con LibreOffice si está
instalado) y capturas PNG o JPG. En plena reunión: `/revisar archivo.pdf`, o
`/rol critico_presentaciones` y `/pantalla captura.png` diapositiva a diapositiva.

## Usarlo desde Claude (servidor MCP)

El copiloto se expone como **servidor MCP**, que es la forma estándar de
conectar herramientas a Claude. Desde el chat puedes pedir *"busca en la memoria
de Beta..."*, *"revisa esta presentación..."* o *"analiza esta transcripción
como abogado y dame el acta"*.

| Herramienta | Qué hace |
|---|---|
| `verificar_afirmacion` | ¿Es cierto? Investiga con herramientas y da veredicto con pruebas. |
| `buscar_en_memoria` | Fragmentos con cita de las fuentes elegidas (por defecto, ninguna con datos personales). |
| `revisar_presentacion` | Informe crítico de un PDF, PPTX o imagen. |
| `analizar_reunion` | Transcripción → alertas con cita verificada + acta + misiones. |
| `preparar_sesion` | Instrucción → sesión (tema, rol, fuentes, puntos a vigilar). |
| `roles_disponibles`, `fuentes_disponibles` | Catálogo. |

**Claude Code** (en tu computador):
```bash
claude mcp add copiloto-betagroup -e PYTHONPATH=/ruta/al/repo -e ANTHROPIC_API_KEY=... \
  -- python3 -m copiloto.servidor_mcp
```

**Claude Desktop** (`claude_desktop_config.json`):
```json
{"mcpServers": {"copiloto-betagroup": {
  "command": "python3", "args": ["-m", "copiloto.servidor_mcp"],
  "env": {"PYTHONPATH": "/ruta/al/repo", "ANTHROPIC_API_KEY": "..."}}}}
```

**claude.ai, web y celular** (conector personalizado): despliega el servidor,
por ejemplo en Railway como el resto del Army:
```bash
COPILOTO_MCP_TOKEN=$(python3 -c "import secrets;print(secrets.token_urlsafe(32))") \
  python -m copiloto.servidor_mcp --http          # escucha en $PORT
```
Luego, en claude.ai → Configuración → Conectores → *Agregar conector
personalizado*, usa la URL `https://<tu-dominio>/mcp/<COPILOTO_MCP_TOKEN>`.
Sin un token de 24 caracteres o más el servidor no arranca. El token en la URL
es una protección mínima; para venderlo a clientes hay que pasar a OAuth.

> Los conectores de claude.ai también están disponibles en la app del celular,
> así que con el modo de voz de la app deberías poder **hablarle** y que consulte
> la memoria de Beta. Hay que confirmar en tu plan que el modo de voz use los
> conectores. Si funciona, es la forma más rápida de tener "voz contigo" sin
> construir nada más.

## Voz (ElevenLabs)

```bash
python -m copiloto reunion --sesion sesion.json --entrada consola --voz
```

Las alertas de prioridad **alta** y las respuestas a tus preguntas se te dicen
**al oído** con una voz de ElevenLabs. Son frases cortas: el título de la
alerta y la frase sugerida. No habla en la reunión. Configura
`ELEVENLABS_API_KEY`, `ELEVENLABS_VOICE_ID` (elige una voz colombiana o latina
en la Voice Library) y `ELEVENLABS_MODEL`: `eleven_flash_v2_5` para lo más
rápido en vivo, `eleven_v3` para lo más expresivo. Los audios quedan en
`reuniones/<fecha>/voz/`.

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

**Hecho (v0.5):** crítica de cada diapositiva cruzada con lo que se dice de
ella (dice vs. muestra, datos sin soporte, omisiones, argumentos débiles, nota
y tesis), solo pantallas quietas (el video de las caras no gasta), nombre
configurable para hablarle, y tope de llamadas por reunión con reserva para ti.
Hay 35 pruebas sin red.

**Hecho (v0.4):** modo local (escucha el audio del PC y tu micrófono con
Whisper local, mira la pantalla solo cuando cambia, sin bot ni Recall.ai) y
lectura de la mesa (objetivos no dichos y estrategia). Hay 29 pruebas sin red.
Falta probar Whisper y la captura de audio en un PC real.

**Hecho (v0.3):** verificación de afirmaciones en vivo con herramientas (rol
"negociador"), instrucciones previas y en vivo, veredictos en el acta, en
Telegram y por voz, y la herramienta MCP `verificar_afirmacion`. Hay 25 pruebas
sin red.

**Hecho (v0.2):** revisión crítica de presentaciones, servidor MCP (local y
remoto con token) y voz al oído con ElevenLabs. Hay 20 pruebas sin red.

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
6. Captura automática de pantalla desde Recall.ai; que el copiloto hable en la
   reunión sólo cuando se le pregunte (salida de audio del bot).
7. OAuth en el servidor MCP remoto (requisito para venderlo a clientes).
