"""Entrada local: el copiloto escucha y ve desde TU computador, sin bot.

  Oídos  : audio del sistema (lo que dicen los demás) + tu micrófono (tú).
           Al venir por canales distintos, el copiloto sabe quién habló
           ("Contraparte" o tú) sin que nadie se lo diga.
  Transcripción: Whisper LOCAL (faster-whisper). Sin API, sin internet, sin costo.
  Ojos   : capturas de pantalla cada pocos segundos (local, gratis). Cuando aparece
           una pantalla nueva y quieta (otra diapositiva, otro documento), el motor
           la critica junto con lo que se diga mientras está visible.

Funciona igual con Meet, Teams, Zoom o una reunión presencial (sólo micrófono).
Nadie ve un "bot" en la reunión. Por eso mismo: avisa que usas un asistente
que toma notas (Ley 1581 de 2012 sobre datos personales).

Recomendado: usar audífonos, para que el micrófono no recoja a los demás.
Si no, hay un filtro que descarta frases duplicadas entre ambos canales.

Instalación en el PC:  pip install -r copiloto/requirements-local.txt
Windows: el audio del sistema se captura con WASAPI loopback (soundcard).
macOS: requiere un dispositivo de loopback como BlackHole.
"""
from __future__ import annotations

import io
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from difflib import SequenceMatcher

from ..motor import Intervencion, Motor

log = logging.getLogger(__name__)
TASA = 16_000  # Hz que espera Whisper


# --------------------------------------------------------------------------- #
# Segmentación por voz (silencios)
# --------------------------------------------------------------------------- #
@dataclass
class Segmentador:
    """Junta trozos de audio hasta un silencio o un máximo de duración."""

    umbral: float = 0.012          # energía RMS mínima para considerar "voz"
    silencio_fin: float = 0.8      # segundos de silencio que cierran la frase
    max_segundos: float = 15.0
    min_segundos: float = 1.0

    def __post_init__(self):
        self._buffer: list = []
        self._dur = 0.0          # duración total del segmento (incluye pausas)
        self._dur_voz = 0.0      # sólo los trozos con voz
        self._silencio = 0.0
        self._hay_voz = False

    def agregar(self, trozo) -> "object | None":
        """Recibe audio mono float32 a 16 kHz; devuelve un segmento cuando se cierra."""
        import numpy as np

        dur = len(trozo) / TASA
        rms = float(np.sqrt(np.mean(np.square(trozo)))) if len(trozo) else 0.0
        if rms >= self.umbral:
            self._hay_voz, self._silencio = True, 0.0
            self._dur_voz += dur
        else:
            self._silencio += dur
        if self._hay_voz:
            self._buffer.append(trozo)
            self._dur += dur
        cerrar = self._hay_voz and (self._silencio >= self.silencio_fin or self._dur >= self.max_segundos)
        if not cerrar:
            return None
        segmento = np.concatenate(self._buffer) if self._dur_voz >= self.min_segundos else None
        self._buffer, self._dur, self._dur_voz, self._silencio, self._hay_voz = [], 0.0, 0.0, 0.0, False
        return segmento


# --------------------------------------------------------------------------- #
# Transcripción local
# --------------------------------------------------------------------------- #
class TranscriptorWhisper:
    """faster-whisper en CPU/GPU local. Modelos: tiny, base, small (por defecto),
    medium, large-v3 (mejor calidad, necesita GPU para ir en vivo)."""

    def __init__(self, modelo: str = "small", idioma: str = "es"):
        from faster_whisper import WhisperModel

        self.idioma = idioma
        self.modelo = WhisperModel(modelo, device="auto", compute_type="int8")
        self._lock = threading.Lock()  # un modelo, dos canales: de a uno

    def transcribir(self, audio) -> str:
        with self._lock:
            segmentos, _ = self.modelo.transcribe(audio, language=self.idioma, vad_filter=True,
                                                  beam_size=1, condition_on_previous_text=False)
            return " ".join(s.text.strip() for s in segmentos).strip()


class FiltroEco:
    """Descarta una frase si casi la misma llegó por el otro canal hace poco
    (el micrófono recogiendo los parlantes)."""

    def __init__(self, ventana_s: float = 12.0, similitud: float = 0.8):
        self.ventana_s, self.similitud = ventana_s, similitud
        self._recientes: deque[tuple[float, str, str]] = deque(maxlen=30)
        self._lock = threading.Lock()

    def es_eco(self, canal: str, texto: str, ahora: float | None = None) -> bool:
        ahora = time.time() if ahora is None else ahora
        t = texto.lower()
        with self._lock:
            eco = any(c != canal and ahora - ts <= self.ventana_s
                      and SequenceMatcher(None, t, x).ratio() >= self.similitud
                      for ts, c, x in self._recientes)
            if not eco:
                self._recientes.append((ahora, canal, t))
        return eco


# --------------------------------------------------------------------------- #
# Captura de audio
# --------------------------------------------------------------------------- #
def _grabadora(canal: str):
    """'sistema' → loopback de los parlantes; 'microfono' → micrófono por defecto."""
    import soundcard as sc

    if canal == "sistema":
        parlante = sc.default_speaker()
        fuente = sc.get_microphone(id=str(parlante.name), include_loopback=True)
    else:
        fuente = sc.default_microphone()
    return fuente.recorder(samplerate=TASA, channels=1, blocksize=1024)


def escuchar(canal: str, hablante: str, motor: Motor, transcriptor, filtro: FiltroEco,
             detener: threading.Event, segmentador: Segmentador | None = None,
             grabadora_factory=_grabadora, trozo_s: float = 0.5) -> None:
    """Bucle de un canal: graba → segmenta → transcribe → motor.recibir."""
    segmentador = segmentador or Segmentador()
    with grabadora_factory(canal) as grabadora:
        while not detener.is_set():
            datos = grabadora.record(numframes=int(TASA * trozo_s))
            mono = datos[:, 0] if getattr(datos, "ndim", 1) > 1 else datos
            segmento = segmentador.agregar(mono.astype("float32"))
            if segmento is None:
                continue
            try:
                texto = transcriptor.transcribir(segmento)
            except Exception:
                log.exception("Fallo transcribiendo (%s)", canal)
                continue
            if len(texto) < 3 or filtro.es_eco(canal, texto):
                continue
            motor.recibir(Intervencion(hablante, texto))


# --------------------------------------------------------------------------- #
# Ojos: pantalla
# --------------------------------------------------------------------------- #
def cambio_de_pantalla(anterior, actual, umbral: float = 0.06) -> bool:
    """¿Cambió lo suficiente? Compara miniaturas en gris (0 = igual, 1 = opuesto)."""
    from ..pantallas import diferencia

    return anterior is None or diferencia(anterior, actual) >= umbral


def _miniatura(imagen):
    import numpy as np

    return np.asarray(imagen.convert("L").resize((64, 36)))


def _capturar(monitor: int):
    import mss
    from PIL import Image

    with mss.mss() as s:
        crudo = s.grab(s.monitors[monitor])
        return Image.frombytes("RGB", crudo.size, crudo.rgb)


def mirar(motor: Motor, detener: threading.Event, cada_s: float = 5.0, monitor: int = 1,
          capturar=_capturar, max_lado: int = 1600) -> None:
    """Mira la pantalla cada `cada_s` segundos (gratis, es local).

    Sólo le pasa al motor una pantalla NUEVA y QUIETA: tiene que verse igual en dos
    capturas seguidas. Así las animaciones terminan de armarse antes de leerla y los
    mosaicos de caras/video (que nunca se quedan quietos) no gastan llamadas.
    El motor no llama a Claude al instante: critica la diapositiva junto con lo que
    se diga mientras está visible.
    """
    previa = None       # captura anterior (para saber si está quieta)
    entregada = None    # última pantalla que se le pasó al motor
    while not detener.is_set():
        try:
            imagen = capturar(monitor)
            mini = _miniatura(imagen)
            quieta = previa is not None and not cambio_de_pantalla(previa, mini)
            previa = mini
            if quieta and cambio_de_pantalla(entregada, mini):
                entregada = mini
                imagen.thumbnail((max_lado, max_lado))
                buf = io.BytesIO()
                imagen.convert("RGB").save(buf, format="JPEG", quality=85)
                motor.ver_pantalla(buf.getvalue(), "image/jpeg", miniatura=mini)
        except Exception:
            log.exception("Fallo leyendo la pantalla; sigo escuchando.")
        detener.wait(cada_s)


# --------------------------------------------------------------------------- #
# Orquestación
# --------------------------------------------------------------------------- #
def iniciar(motor: Motor, modelo_whisper: str = "small", pantalla: bool = True,
            cada_pantalla_s: float = 5.0, monitor: int = 1, microfono: bool = True,
            etiqueta_otros: str = "Contraparte") -> threading.Event:
    """Arranca oídos y ojos en segundo plano. Devuelve el evento para detenerlos."""
    detener = threading.Event()
    transcriptor = TranscriptorWhisper(modelo_whisper)
    filtro = FiltroEco()
    canales = [("sistema", etiqueta_otros)]
    if microfono:
        canales.append(("microfono", motor.sesion.propietario))
    for canal, hablante in canales:
        threading.Thread(target=escuchar, daemon=True, name=f"oido-{canal}",
                         args=(canal, hablante, motor, transcriptor, filtro, detener)).start()
    if pantalla:
        threading.Thread(target=mirar, daemon=True, name="ojos",
                         args=(motor, detener, cada_pantalla_s, monitor)).start()
    return detener
