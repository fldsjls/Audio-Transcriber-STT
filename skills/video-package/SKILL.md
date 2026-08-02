---
name: video-package
description: Editar un video a partir de un "paquete de video" ya procesado (transcripcion con tiempos por palabra, puntos de corte seguros y hojas de contacto de frames), producido por Audio Transcriber STT. Usar cuando haya una carpeta con manifest.json + words.json + segments.json + cuts.json, o cuando se pida cortar, recortar, resumir, subtitular o sacar clips de un video existente sin reproducirlo. Cubre el presupuesto de imagenes, como elegir los puntos de corte y como renderizar el resultado.
---

# Paquete de video

Una carpeta con todo lo que hace falta para editar un video **sin verlo**: qué
se dice, cuándo se dice cada palabra, dónde están los silencios y qué se ve en
pantalla en cada momento.

```
manifest.json    fuente, duracion, fps, resolucion, idioma
words.json       [{i, t0, t1, w}]              cada palabra con entrada y salida
segments.json    [{i, t0, t1, text, w0, w1}]   frases; w0/w1 indexan words.json
cuts.json        [{t, gap, from, to, after_word}]  silencios entre palabras
transcript.txt   texto plano con [mm:ss]
frames/          hojas de contacto (grillas de 25 miniaturas con timecode)
```

## Orden de trabajo

1. **`manifest.json` primero.** Da duracion, fps y si hay audio. Sin eso no se
   puede razonar sobre tiempos ni renderizar.
2. **`transcript.txt` para entender el contenido.** Es texto plano, barato, y
   suele alcanzar para decidir qué se va y qué se queda.
3. **Las hojas de contacto para entender la imagen.** Una sola te da el arco
   visual completo del video.
4. **`words.json` solo cuando necesites precision de palabra** — sacar
   muletillas, subtitulos karaoke, cortar a mitad de frase. Para trabajar a
   nivel frase alcanza `segments.json`, que es mucho mas chico.
5. **`cuts.json` al momento de fijar los bordes** de cada tramo.

## Presupuesto de imagenes

**Esta es la regla que hace que esto sea usable.** Un frame suelto cuesta ~1000
tokens. Una hoja de contacto trae 25 momentos por ~1500. Extraer frames en masa
convierte un video de 10 minutos en 600.000 tokens de imagenes.

- Mira **siempre** las hojas de contacto primero.
- Pide un frame completo **solo** cuando la miniatura no alcance para decidir
  (leer texto en pantalla, ver un detalle, confirmar un encuadre).
- Nunca extraigas frames "por las dudas" ni en bucle sobre un rango.

```bash
python -m core.video_index frame <paquete> 123.4
```

Queda en `frames/t000123.400.jpg`. El comando corre desde la raiz del repo
Audio-Transcriber-STT.

## Cortar sin que suene mal

Los tiempos de Whisper tienen **±100-200 ms de error**. Cortar exactamente en
el `t0` de una palabra se come el primer fonema y se escucha.

- Para el **inicio** de un tramo: usa el `t` de la entrada de `cuts.json` mas
  cercana *antes* de la primera palabra que quieras conservar.
- Para el **final**: el `t` de la entrada mas cercana *despues* de la ultima
  palabra.
- Si no hay un silencio cerca, deja **80-120 ms de aire** a cada lado en vez de
  pegarte al borde exacto de la palabra.
- Prefiere cortar donde `gap` sea grande: son las pausas naturales del habla, y
  ahi el corte es inaudible.

Un corte a mitad de palabra siempre suena mal, por mas que los numeros cierren.

El corte se cuantiza al frame: a 60 fps son ~17 ms, a 30 fps ~33 ms, a 24 fps
~42 ms. Siempre es menos que el error de Whisper, asi que no cambia decisiones
— pero explica que la duracion final difiera en centesimas de la suma de los
tramos. No intentes compensarlo.

## Escribir la edicion

Una sola primitiva: la lista de tramos que **se conservan**. Todo lo que no
este listado se descarta.

```json
{
  "keep": [
    {"start": 0.0,  "end": 12.4},
    {"start": 15.2, "end": 30.0}
  ]
}
```

- Los tramos se aplican **en el orden dado**, asi que tambien sirven para
  reordenar el discurso.
- Sacar muletillas, sacar silencios, armar un short o quedarse con las mejores
  partes son todos casos de lo mismo: elegir qué tramos sobreviven.
- **Agrupa tramos contiguos.** Si sacas 200 muletillas sueltas vas a generar
  ~200 tramos; fusiona los que queden pegados (separados por menos de ~50 ms)
  antes de renderizar. El renderizador corta en 400 tramos por diseño.

```bash
python -m core.video_render <paquete> edits.json salida.mp4
```

Reencodifica a H.264 CRF 18 con fundidos de 15 ms en cada empalme. No copia
streams a proposito: copiando, ffmpeg solo puede cortar en keyframes (cada 2-10
segundos) y una edicion por palabra necesita precision de frame.

## Que valida el renderizador (y que no)

Antes de invocar ffmpeg contrasta los tramos contra la duracion real:

- Un tramo que **empieza despues del final** del video es un error y aborta. No
  se descarta en silencio: si lo hiciera, la salida seria mas corta de lo
  pedido y parecerian dos cosas iguales una edicion correcta y una rota.
- Un tramo que **se pasa del final** se recorta y lo avisa.
- Un tramo de **menos de 40 ms** (~1 frame) se descarta y lo avisa.
- Si el video original **ya no esta en su ruta**, lo dice con la ruta que
  esperaba, en vez de dejar salir el volcado de ffmpeg.

Lo que NO valida: que los tramos tengan sentido narrativo, que no cortes a
mitad de palabra, ni que el orden sea el que querias. Eso es tuyo.

## Verificar antes de entregar

- [ ] La suma de los tramos conservados da la duracion que esperabas
- [ ] Ningun tramo empieza o termina a mitad de palabra (contrastar con `words.json`)
- [ ] Los tramos estan ordenados y no se solapan, salvo que reordenar sea intencional
- [ ] Ningun `end` supera `duration` del manifest
- [ ] Si borraste una frase, borraste **toda** la frase: cortar la mitad deja
      una oracion sin terminar, que se nota mas que el corte

## Video vertical

`manifest.json` trae `width`/`height` **como se ve** y `rotation` con el giro
que declara el contenedor. Los videos de celular se graban en horizontal y se
marcan como verticales, asi que un vertical de iPhone aparece como
`stored_width: 3840, stored_height: 2160` pero `width: 2160, height: 3840`.

Los frames del paquete y el video renderizado ya salen derechos: usa `width` y
`height` para razonar sobre encuadre, y olvidate de `stored_*`.

## Lotes de varios clips

Si la carpeta tiene `lote.json` en vez de `manifest.json`, es un lote: varios
clips, cada uno con su paquete completo adentro, mas un indice comun.

`lote.json` trae dos agrupamientos ya calculados:

- **`sessions`** — clips grabados con el mismo aparato, en el mismo lugar y
  cerca en el tiempo. Clips de sesiones distintas casi seguro no van en el
  mismo video; si vas a mezclarlos, que sea a proposito.
- **`retakes`** — dentro de una sesion, clips que dicen casi lo mismo. Son
  intentos de la misma linea: eligi uno y descarta el resto. El campo
  `similitud` dice que tan parecidos son.

Un tramo puede decir de que clip sale. Sin `clip`, se usa el primero:

```json
{"keep": [
  {"clip": "toma1-paquete", "start": 0.0, "end": 3.0},
  {"clip": "toma3-paquete", "start": 0.2, "end": 3.5}
]}
```

El render normaliza al formato del PRIMER tramo: escala sin deformar (agrega
barras si el aspecto no coincide), endereza los verticales y unifica fps y
sample rate. Si vas a mezclar vertical con horizontal, pone primero el tramo
cuyo formato quieras para todo el video.

## Limites que conviene decir en voz alta

- La transcripcion tiene errores del modelo. Si una decision depende de una
  palabra puntual (un nombre propio, una cifra), verificala mirando el frame de
  ese instante antes de cortar sobre esa base.
- Los tiempos por palabra son una estimacion alineada, no una marca exacta.
- El paquete no sabe nada de musica, efectos ni de lo que pasa en pantalla
  entre los momentos muestreados por las hojas de contacto.
