"""
Auto-Editor estilo VALORANT Montage para VANTS Clipper (100 % FFmpeg puro, cero deps extra).

Inspirado en los montajes competitivos de VALORANT en Medal/TikTok/YouTube Shorts:
- Detección automática de beats y beat-drop en la canción (análisis de energía en sub-graves
  sin numpy/librosa) o BPM manual.
- Detección automática del momento exacto de kill/acción en cada clip por pico de audio.
- Intro cinemática con texto kinetic gigante palabra por palabra sincronizado al ritmo.
- Impact FX sincronizados a cada beat/kill:
  * RGB Split (aberración cromática con `rgbashift`),
  * Flash de brillo exponencial (`eq` con `eval=frame`),
  * Zoom punch rítmico (`scale` dinámico + `crop` centrado),
  * Motion blur suave 60fps estilo RSMB (`tmix`),
  * Color grading vibrante VALORANT + viñeta cinematográfica.
- Watermark del creador (esquina inferior derecha) + Outro limpia `@AUTOR · CLIPPED WITH VANTS`.
- Soporta modo 1 clip (`editar_clip_valorant`) y montaje multi-clip sincronizado al beat
  (`crear_montaje_valorant`), en formato 16:9 (1920x1080) o 9:16 (1080x1920).
"""

from __future__ import annotations

import array
import math
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".ts", ".m4v", ".webm"}


def buscar_fuente_bold(fuente_custom: str = "") -> str | None:
    """Localiza una fuente bold de alto impacto en Windows o Linux para los textos kinetic."""
    candidatos: list[str] = []
    if fuente_custom and fuente_custom.strip():
        candidatos.append(os.path.expandvars(fuente_custom.strip()))

    if os.name == "nt":
        win_fonts = os.path.join(os.environ.get("WINDIR") or r"C:\Windows", "Fonts")
        candidatos.extend([
            os.path.join(win_fonts, "impact.ttf"),
            os.path.join(win_fonts, "arialbd.ttf"),
            os.path.join(win_fonts, "segoeuib.ttf"),
            os.path.join(win_fonts, "bahnschrift.ttf"),
        ])
    else:
        candidatos.extend([
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
            "/usr/share/fonts/truetype/ubuntu/Ubuntu-B.ttf",
        ])

    for ruta in candidatos:
        if ruta and Path(ruta).is_file():
            return ruta
    return None


def _escapar_drawtext(texto: str) -> str:
    """Escapa caracteres especiales para `drawtext=text='...'` de FFmpeg."""
    s = str(texto or "")
    s = s.replace("\\", "\\\\")
    s = s.replace("'", "\\'")
    s = s.replace(":", "\\:")
    s = s.replace("%", "\\%")
    return s


def _escapar_ruta_fuente(ruta: str) -> str:
    """Escapa rutas (incluyendo `C:` en Windows) para `fontfile='...'` de FFmpeg."""
    s = str(ruta).replace("\\", "/")
    s = s.replace(":", "\\:")
    s = s.replace("'", "\\'")
    return s


def obtener_duracion_media(media_path: Path) -> float:
    """Devuelve la duración en segundos de un archivo de vídeo o audio con `ffprobe`."""
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        try:
            proc = subprocess.run(
                [
                    ffprobe,
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    str(media_path),
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                val = float(proc.stdout.strip())
                if val > 0:
                    return val
        except Exception:
            pass
    return 0.0


def tiene_audio_media(media_path: Path) -> bool:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return True
    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "a",
                "-show_entries",
                "stream=index",
                "-of",
                "csv=p=0",
                str(media_path),
            ],
            capture_output=True,
            text=True,
            timeout=8,
        )
        return proc.returncode == 0 and bool((proc.stdout or "").strip())
    except Exception:
        return True


def _extraer_energia_pcm(
    media_path: Path,
    filtro_audio: str,
    duracion_max: float = 45.0,
    ventana_ms: int = 40,
    ffmpeg_bin: str | None = None,
) -> list[float]:
    """Decodifica audio filtrado a PCM mono 8kHz y calcula energía RMS por ventana."""
    ffmpeg = ffmpeg_bin or shutil.which("ffmpeg")
    if not ffmpeg:
        return []
    sample_rate = 8000
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-t",
        f"{max(1.0, float(duracion_max)):.2f}",
        "-i",
        str(media_path),
        "-vn",
        "-af",
        filtro_audio,
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "-f",
        "s16le",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=20)
        if proc.returncode != 0 or not proc.stdout:
            return []
    except Exception:
        return []

    raw = proc.stdout
    if len(raw) % 2 == 1:
        raw = raw[:-1]
    samples = array.array("h")
    samples.frombytes(raw)
    if not samples:
        return []

    paso = max(1, int(sample_rate * ventana_ms / 1000))
    energias: list[float] = []
    for i in range(0, len(samples), paso):
        bloque = samples[i : i + paso]
        if not bloque:
            break
        acc = sum(s * s for s in bloque)
        energias.append(math.sqrt(acc / len(bloque)) / 32768.0)
    return energias


def generar_grilla_beats(duracion_seg: float, bpm: float = 124.0, inicio_seg: float = 0.5, cada_n_beats: int = 2) -> list[float]:
    """Genera una grilla limpia de timestamps de beats a partir de un BPM."""
    bpm_clamped = max(60.0, min(200.0, float(bpm or 124.0)))
    paso = (60.0 / bpm_clamped) * max(1, int(cada_n_beats))
    beats: list[float] = []
    t = max(0.2, float(inicio_seg))
    limite = max(1.0, float(duracion_seg)) - 0.25
    while t < limite:
        beats.append(round(t, 3))
        t += paso
    return beats


def detectar_beats_audio(
    audio_path: Path | None,
    duracion_max: float = 30.0,
    bpm_manual: float = 0.0,
    min_separacion_seg: float = 0.55,
    max_beats: int = 24,
) -> tuple[list[float], float]:
    """Detecta los beats principales (kicks) y el instante de beat-drop en la canción.

    Devuelve `(beats, drop_seg)`.
    """
    if bpm_manual and float(bpm_manual) > 0:
        beats = generar_grilla_beats(duracion_max, bpm=float(bpm_manual), inicio_seg=0.5, cada_n_beats=2)[:max_beats]
        drop = beats[min(2, len(beats) - 1)] if beats else min(3.5, duracion_max * 0.25)
        return beats, drop

    if not audio_path or not Path(audio_path).is_file():
        beats = generar_grilla_beats(duracion_max, bpm=124.0, inicio_seg=0.6, cada_n_beats=2)[:max_beats]
        drop = beats[min(2, len(beats) - 1)] if beats else min(3.5, duracion_max * 0.25)
        return beats, drop

    ventana_ms = 40
    energias = _extraer_energia_pcm(
        Path(audio_path),
        filtro_audio="lowpass=f=180",
        duracion_max=duracion_max,
        ventana_ms=ventana_ms,
    )
    if len(energias) < 12:
        beats = generar_grilla_beats(duracion_max, bpm=124.0, inicio_seg=0.6, cada_n_beats=2)[:max_beats]
        drop = beats[min(2, len(beats) - 1)] if beats else min(3.5, duracion_max * 0.25)
        return beats, drop

    media_global = sum(energias) / len(energias)
    umbral_min = max(0.03, media_global * 1.15)
    min_pasos = max(1, int((min_separacion_seg * 1000) / ventana_ms))

    # Calcular onset flux (subida brusca de energía en graves = golpe de kick)
    picos: list[tuple[float, float]] = []
    ultimo_idx = -min_pasos
    for i in range(2, len(energias) - 1):
        val = energias[i]
        if val < umbral_min:
            continue
        if val >= energias[i - 1] and val >= energias[i + 1]:
            win_ini = max(0, i - 12)
            local_avg = sum(energias[win_ini:i]) / max(1, i - win_ini)
            salto = val - local_avg
            if val > local_avg * 1.28 and (i - ultimo_idx) >= min_pasos:
                t = round(i * (ventana_ms / 1000.0), 3)
                if 0.35 <= t <= duracion_max - 0.3:
                    picos.append((t, salto + val))
                    ultimo_idx = i

    if len(picos) < 3:
        beats = generar_grilla_beats(duracion_max, bpm=124.0, inicio_seg=0.6, cada_n_beats=2)[:max_beats]
        drop = beats[min(2, len(beats) - 1)] if beats else min(3.5, duracion_max * 0.25)
        return beats, drop

    # Si detectó demasiados beats, quedarse con los más fuertes preservando orden cronológico
    if len(picos) > max_beats:
        top = sorted(picos, key=lambda x: x[1], reverse=True)[:max_beats]
        beats = sorted(t for t, _ in top)
    else:
        beats = [t for t, _ in picos]

    # Estimar el beat drop: salto sostenido de energía en los primeros 40% del clip
    bloque_1s = max(1, int(1000 / ventana_ms))
    mejor_drop = beats[0]
    mejor_salto = -1.0
    limite_drop = min(len(energias) - bloque_1s, int(len(energias) * 0.45))
    for i in range(bloque_1s, max(bloque_1s + 1, limite_drop)):
        antes = sum(energias[i - bloque_1s : i]) / bloque_1s
        despues = sum(energias[i : i + bloque_1s]) / bloque_1s
        diff = despues - antes
        if diff > mejor_salto:
            mejor_salto = diff
            mejor_drop = round(i * (ventana_ms / 1000.0), 3)

    # Alinear el drop al beat detectado más cercano
    drop_seg = min(beats, key=lambda b: abs(b - mejor_drop))
    drop_seg = max(1.2, min(drop_seg, duracion_max * 0.45))
    return beats, round(drop_seg, 3)


def detectar_pico_accion(clip_path: Path, margen_seg: float = 0.6) -> float:
    """Encuentra el segundo con mayor acción/kill (disparo o kill chime de VALORANT)."""
    dur = obtener_duracion_media(clip_path)
    if dur <= 0:
        return 0.0
    if dur <= 2.2:
        return round(dur / 2.0, 3)

    ventana_ms = 50
    energias = _extraer_energia_pcm(
        clip_path,
        filtro_audio="highpass=f=450,lowpass=f=4500",
        duracion_max=min(dur, 60.0),
        ventana_ms=ventana_ms,
    )
    if not energias:
        return round(dur * 0.55, 3)

    idx_min = max(0, int((margen_seg * 1000) / ventana_ms))
    idx_max = max(idx_min + 1, len(energias) - max(1, int((margen_seg * 1000) / ventana_ms)))
    sub = energias[idx_min:idx_max]
    if not sub:
        return round(dur * 0.55, 3)
    mejor_rel = max(range(len(sub)), key=lambda i: sub[i])
    return round((idx_min + mejor_rel) * (ventana_ms / 1000.0), 3)


def _construir_expresion_pulsos(beats: list[float], ventana: float = 0.20, decay: float = 15.0) -> str:
    """Construye una expresión FFmpeg suma de pulsos exponenciales en cada beat."""
    if not beats:
        return "0"
    terminos = [
        f"exp(-{decay:.1f}*(t-{b:.3f}))*between(t,{b:.3f},{b + ventana:.3f})"
        for b in beats[:18]
    ]
    return "(" + "+".join(terminos) + ")"


def _construir_enable_beats(beats: list[float], duracion_fx: float = 0.14) -> str:
    if not beats:
        return "0"
    return "+".join(f"between(t,{b:.3f},{b + duracion_fx:.3f})" for b in beats[:18])


def _palabras_intro(texto: str, max_palabras: int = 8) -> list[str]:
    limpio = re.sub(r"[_\-|/]+", " ", str(texto or "")).strip()
    limpio = re.sub(r"#[A-Za-z0-9_]+", "", limpio).strip()
    palabras = [p.upper() for p in limpio.split() if len(p) >= 2]
    if not palabras:
        return ["VANTS", "CLUTCH", "MODE", "ON"]
    return palabras[:max_palabras]


def _construir_filtros_intro_texto(
    palabras: list[str],
    inicio_seg: float,
    fin_seg: float,
    ancho: int,
    alto: int,
    fuente: str | None = None,
) -> list[str]:
    """Crea filtros `drawtext` palabra por palabra al estilo de la intro VALORANT de referencia."""
    if not palabras or fin_seg <= inicio_seg + 0.3:
        return []
    paso = (fin_seg - inicio_seg) / len(palabras)
    tam_fuente = int(min(ancho, alto) * 0.145)
    font_opt = f"fontfile='{_escapar_ruta_fuente(fuente)}':" if fuente else ""
    filtros: list[str] = []

    for idx, palabra in enumerate(palabras):
        t0 = inicio_seg + idx * paso
        t1 = max(t0 + 0.15, inicio_seg + (idx + 1) * paso - 0.03)
        txt = _escapar_drawtext(palabra)
        filtros.append(
            f"drawtext={font_opt}text='{txt}':"
            f"fontsize={tam_fuente}:fontcolor=#F4EEFF:"
            f"borderw=7:bordercolor=#140826:"
            f"shadowcolor=#A855F7@0.85:shadowx=0:shadowy=6:"
            f"x=(w-text_w)/2:y=(h-text_h)/2:"
            f"enable='between(t,{t0:.3f},{t1:.3f})'"
        )
    return filtros


def _construir_filtro_watermark(
    watermark: str,
    subtexto: str,
    ancho: int,
    alto: int,
    fuente: str | None = None,
) -> list[str]:
    wm = str(watermark or "").strip()
    if not wm:
        return []
    font_opt = f"fontfile='{_escapar_ruta_fuente(fuente)}':" if fuente else ""
    size_main = max(24, int(min(ancho, alto) * 0.038))
    size_sub = max(16, int(size_main * 0.58))
    margen_x = max(24, int(ancho * 0.03))
    margen_y = max(24, int(alto * 0.045))

    filtros = [
        f"drawtext={font_opt}text='{_escapar_drawtext(wm.upper())}':"
        f"fontsize={size_main}:fontcolor=#FFF3E0@0.92:"
        f"borderw=3:bordercolor=#0A0A0B@0.85:"
        f"shadowcolor=#000000@0.7:shadowx=2:shadowy=3:"
        f"x=w-text_w-{margen_x}:y=h-text_h-{margen_y}"
    ]
    sub = str(subtexto or "").strip()
    if sub:
        filtros.append(
            f"drawtext={font_opt}text='{_escapar_drawtext(sub)}':"
            f"fontsize={size_sub}:fontcolor=#E5E7EB@0.82:"
            f"borderw=2:bordercolor=#0A0A0B@0.8:"
            f"x=w-text_w-{margen_x}:y=h-text_h-{margen_y + size_main + 6}"
        )
    return filtros


def construir_cadena_video_valorant(
    ancho: int,
    alto: int,
    fps: int,
    beats: list[float],
    formato: str = "16:9",
    intro_palabras: list[str] | None = None,
    intro_fin_seg: float = 0.0,
    watermark: str = "VANTS",
    watermark_sub: str = "VANTS · CLIPPER",
    motion_blur: bool = True,
    rgb_split: bool = True,
    zoom_punch: bool = True,
    impact_flash: bool = True,
    fuente: str | None = None,
) -> str:
    """Construye la cadena `filter_complex` de vídeo estilo VALORANT Montage (16:9 o 9:16)."""
    etapas: list[str] = []

    # 1) Encuadre base 16:9 (1920x1080) o 9:16 (1080x1920 con fondo difuminado)
    if formato == "9:16":
        etapas.append(
            f"[0:v]scale={ancho}:{alto}:force_original_aspect_ratio=increase,crop={ancho}:{alto},boxblur=20:5[bg];"
            f"[0:v]scale={ancho}:-2:force_original_aspect_ratio=decrease[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2,fps={fps}[base]"
        )
        entrada = "[base]"
    else:
        etapas.append(
            f"[0:v]scale={ancho}:{alto}:force_original_aspect_ratio=increase,crop={ancho}:{alto},fps={fps}[base]"
        )
        entrada = "[base]"

    fx: list[str] = []

    # 2) RGB Split / aberración cromática sincronizada a los beats
    if rgb_split and beats:
        enable_rgb = _construir_enable_beats(beats, duracion_fx=0.14)
        fx.append(f"format=gbrp,rgbashift=rh=8:bh=-8:rv=1:bv=-1:edge=smear:enable='{enable_rgb}',format=yuv420p")

    # 3) Color grading VALORANT vibrante + impact flash exponencial en cada beat
    if impact_flash and beats:
        pulsos_flash = _construir_expresion_pulsos(beats, ventana=0.22, decay=15.0)
        fx.append(f"eq=contrast=1.10:saturation=1.28:brightness='0.02+0.25*{pulsos_flash}':eval=frame")
    else:
        fx.append("eq=contrast=1.10:saturation=1.28:brightness=0.02")

    # 4) Nitidez y Motion Blur suave tipo RSMB (buttery 60fps)
    fx.append("unsharp=5:5:0.5:5:5:0.0")
    if motion_blur:
        fx.append("tmix=frames=2:weights='3 1'")

    # 5) Zoom punch dinámico en los beats
    if zoom_punch and beats:
        pulsos_zoom = _construir_expresion_pulsos(beats, ventana=0.24, decay=13.0)
        fx.append(
            f"scale=w='trunc(iw*(1+0.09*{pulsos_zoom})/2)*2':"
            f"h='trunc(ih*(1+0.09*{pulsos_zoom})/2)*2':eval=frame,"
            f"crop={ancho}:{alto}:(iw-{ancho})/2:(ih-{alto})/2"
        )

    # 6) Viñeta cinematográfica sutil
    fx.append("vignette=PI/6")

    # 7) Texto kinetic de intro palabra por palabra
    if intro_palabras and intro_fin_seg > 0.6:
        fx.extend(_construir_filtros_intro_texto(intro_palabras, 0.35, intro_fin_seg, ancho, alto, fuente=fuente))

    # 8) Watermark del creador en esquina inferior derecha
    fx.extend(_construir_filtro_watermark(watermark, watermark_sub, ancho, alto, fuente=fuente))

    etapas.append(f"{entrada}{','.join(fx)}[vout]")
    return ";".join(etapas)


def _construir_cadena_audio_edit(
    clip_tiene_audio: bool,
    con_musica: bool,
    volumen_musica: float = 0.55,
    volumen_juego: float = 0.85,
    ducking: bool = True,
) -> tuple[str, str]:
    """Devuelve `(audio_filter, map_label)` equilibrando música protagonista + kills audibles."""
    vol_m = max(0.05, min(1.2, float(volumen_musica)))
    vol_g = max(0.1, min(1.5, float(volumen_juego)))

    if not con_musica:
        if clip_tiene_audio:
            return "[0:a]aformat=sample_rates=48000:channel_layouts=stereo,alimiter=limit=0.95[aout]", "[aout]"
        return "", ""

    if not clip_tiene_audio:
        return (
            f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,"
            f"volume={vol_m:.3f},afade=t=in:st=0:d=0.45[aout]",
            "[aout]",
        )

    if ducking:
        return (
            f"[0:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={vol_g:.3f},asplit=2[game_mix][game_sc];"
            f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={vol_m:.3f},afade=t=in:st=0:d=0.45[bgm_raw];"
            "[bgm_raw][game_sc]sidechaincompress=threshold=0.06:ratio=3.5:attack=20:release=240[bgm_duck];"
            "[game_mix][bgm_duck]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,alimiter=limit=0.95[aout]",
            "[aout]",
        )

    return (
        f"[0:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={vol_g:.3f}[game_mix];"
        f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={vol_m:.3f},afade=t=in:st=0:d=0.45[bgm];"
        "[game_mix][bgm]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,alimiter=limit=0.95[aout]",
        "[aout]",
    )


def _generar_outro_clip(
    destino: Path,
    ancho: int,
    alto: int,
    fps: int,
    autor: str,
    marca_outro: str = "CLIPPED WITH VANTS",
    duracion_seg: float = 2.2,
    fuente: str | None = None,
    ffmpeg_bin: str | None = None,
) -> Path:
    """Genera una outro limpia de ~2.2s estilo Medal (`@AUTOR` + `CLIPPED WITH VANTS`)."""
    ffmpeg = ffmpeg_bin or shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg no está instalado en PATH.")

    font_opt = f"fontfile='{_escapar_ruta_fuente(fuente)}':" if fuente else ""
    handle = autor.strip() or "@VANTS"
    if not handle.startswith("@"):
        handle = f"@{handle}"
    size_handle = max(34, int(min(ancho, alto) * 0.062))
    size_brand = max(20, int(size_handle * 0.48))

    vf = (
        f"drawtext={font_opt}text='{_escapar_drawtext(handle)}':"
        f"fontsize={size_handle}:fontcolor=#FFFFFF:x=(w-text_w)/2:y=(h/2)-{int(size_handle * 0.9)},"
        f"drawtext={font_opt}text='{_escapar_drawtext(marca_outro.upper())}':"
        f"fontsize={size_brand}:fontcolor=#FF0D2E:x=(w-text_w)/2:y=(h/2)+{int(size_brand * 0.8)},"
        f"fade=t=in:st=0:d=0.35,fade=t=out:st={max(0.5, duracion_seg - 0.45):.2f}:d=0.45"
    )
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"color=c=#0D0E12:s={ancho}x{alto}:r={fps}:d={duracion_seg:.2f}",
        "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={duracion_seg:.2f}",
        "-vf", vf,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-shortest",
        str(destino),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        raise RuntimeError(f"Error generando outro VANTS: {proc.stderr[-300:]}")
    return destino


def _unir_con_outro(
    main_video: Path,
    destino: Path,
    ancho: int,
    alto: int,
    fps: int,
    autor: str,
    marca_outro: str,
    fuente: str | None,
    ffmpeg_bin: str,
) -> Path:
    with tempfile.TemporaryDirectory() as td:
        tmp_dir = Path(td)
        outro_path = tmp_dir / "outro.mp4"
        _generar_outro_clip(
            outro_path,
            ancho=ancho,
            alto=alto,
            fps=fps,
            autor=autor,
            marca_outro=marca_outro,
            fuente=fuente,
            ffmpeg_bin=ffmpeg_bin,
        )
        lista = tmp_dir / "concat.txt"
        p1 = str(main_video.resolve()).replace("\\", "/").replace("'", "'\\''")
        p2 = str(outro_path.resolve()).replace("\\", "/").replace("'", "'\\''")
        lista.write_text(f"file '{p1}'\nfile '{p2}'\n", encoding="utf-8")

        cmd = [
            ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", str(lista),
            "-c", "copy", "-movflags", "+faststart",
            str(destino),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            # Fallback recodificando si el stream original no tenía pista de audio
            cmd_re = [
                ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(main_video), "-i", str(outro_path),
                "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
                "-map", "[v]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
                "-movflags", "+faststart", str(destino),
            ]
            proc2 = subprocess.run(cmd_re, capture_output=True, text=True, timeout=60)
            if proc2.returncode != 0:
                raise RuntimeError(f"Error uniendo outro: {proc2.stderr[-300:]}")
    return destino


def _dimensiones_formato(formato: str, resolucion_16_9: str = "1920x1080") -> tuple[int, int, str]:
    fmt = str(formato or "16:9").strip()
    if fmt == "9:16":
        return 1080, 1920, "9:16"
    m = re.match(r"^(\d{3,4})x(\d{3,4})$", str(resolucion_16_9 or "1920x1080").strip())
    if m:
        w = int(m.group(1)) // 2 * 2
        h = int(m.group(2)) // 2 * 2
        return w, h, "16:9"
    return 1920, 1080, "16:9"


def editar_clip_valorant(
    origen: Path,
    destino: Path,
    musica_path: Path | None = None,
    formato: str = "16:9",
    titulo: str = "",
    duracion_max: int = 35,
    cfg_edit: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Edita un clip individual al estilo VALORANT montage (beat FX, kinetic intro, watermark y outro)."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg no está instalado en PATH. Ejecuta: winget install Gyan.FFmpeg")
    if not origen.is_file():
        raise FileNotFoundError(f"No existe el clip: {origen}")

    ecfg = dict(cfg_edit or {})
    ancho, alto, fmt = _dimensiones_formato(formato or str(ecfg.get("formato") or "16:9"), str(ecfg.get("resolucion_16_9") or "1920x1080"))
    fps = max(30, min(60, int(ecfg.get("fps") or 60)))
    dur_clip = obtener_duracion_media(origen) or float(duracion_max)
    dur_final = min(float(max(5, duracion_max)), dur_clip)

    usar_musica = bool(musica_path and Path(musica_path).is_file())
    bpm_manual = float(ecfg.get("bpm") or 0)
    beats, drop_seg = detectar_beats_audio(musica_path if usar_musica else None, duracion_max=dur_final, bpm_manual=bpm_manual)
    beats_drop = [b for b in beats if b >= max(1.0, drop_seg - 0.1)] or beats

    intro_raw = str(titulo or ecfg.get("intro_texto") or origen.stem).strip()
    palabras = _palabras_intro(intro_raw) if ecfg.get("intro_kinetic", True) else []
    fuente = buscar_fuente_bold(str(ecfg.get("fuente") or ""))

    video_filter = construir_cadena_video_valorant(
        ancho=ancho,
        alto=alto,
        fps=fps,
        beats=beats_drop,
        formato=fmt,
        intro_palabras=palabras,
        intro_fin_seg=min(drop_seg, dur_final * 0.4),
        watermark=str(ecfg.get("watermark") or "VANTS"),
        watermark_sub=str(ecfg.get("watermark_sub") or "VANTS · CLIPPER"),
        motion_blur=bool(ecfg.get("motion_blur", True)),
        rgb_split=bool(ecfg.get("rgb_split", True)),
        zoom_punch=bool(ecfg.get("zoom_punch", True)),
        impact_flash=bool(ecfg.get("impact_flash", True)),
        fuente=fuente,
    )

    clip_audio = tiene_audio_media(origen)
    audio_filter, audio_map = _construir_cadena_audio_edit(
        clip_tiene_audio=clip_audio,
        con_musica=usar_musica,
        volumen_musica=float(ecfg.get("volumen_musica") or 0.55),
        volumen_juego=float(ecfg.get("volumen_juego") or 0.85),
        ducking=bool(ecfg.get("ducking", True)),
    )
    full_filter = f"{video_filter};{audio_filter}" if audio_filter else video_filter

    destino.parent.mkdir(parents=True, exist_ok=True)
    incluir_outro = bool(ecfg.get("outro", True))

    with tempfile.TemporaryDirectory() as td:
        cuerpo_path = Path(td) / "body.mp4" if incluir_outro else destino
        cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(origen)]
        if usar_musica and musica_path:
            cmd.extend(["-stream_loop", "-1", "-i", str(musica_path)])
        cmd.extend(["-t", f"{dur_final:.3f}", "-filter_complex", full_filter, "-map", "[vout]"])
        if audio_map:
            cmd.extend(["-map", audio_map])
            if usar_musica:
                cmd.append("-shortest")
        else:
            # Añadir pista silenciosa para que la concatenación con la outro sea exacta (-c copy)
            cmd.extend(["-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={dur_final:.2f}", "-map", "1:a", "-shortest"])

        cmd.extend([
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-movflags", "+faststart",
            str(cuerpo_path),
        ])
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if proc.returncode != 0:
            raise RuntimeError(f"FFmpeg falló editando clip VALORANT: {proc.stderr[-500:]}")

        if incluir_outro:
            _unir_con_outro(
                cuerpo_path,
                destino,
                ancho=ancho,
                alto=alto,
                fps=fps,
                autor=str(ecfg.get("autor") or ecfg.get("watermark") or "@VANTS"),
                marca_outro=str(ecfg.get("marca_outro") or "CLIPPED WITH VANTS"),
                fuente=fuente,
                ffmpeg_bin=ffmpeg,
            )

    return {
        "ok": True,
        "salida": str(destino),
        "formato": fmt,
        "resolucion": f"{ancho}x{alto}",
        "fps": fps,
        "beats_detectados": len(beats_drop),
        "drop_seg": drop_seg,
        "outro": incluir_outro,
    }


def recolectar_clips_para_montaje(rutas: list[Path], max_clips: int = 8) -> list[Path]:
    """Expande archivos y carpetas en una lista ordenada de clips válidos para montaje."""
    encontrados: list[Path] = []
    vistas: set[str] = set()
    for r in rutas:
        p = Path(r).expanduser()
        if p.is_file() and p.suffix.lower() in VIDEO_EXTS:
            key = str(p.resolve()).lower()
            if key not in vistas:
                vistas.add(key)
                encontrados.append(p)
        elif p.is_dir():
            candidatos = sorted(
                (c for c in p.rglob("*") if c.is_file() and not c.name.startswith(".") and c.suffix.lower() in VIDEO_EXTS),
                key=lambda x: x.stat().st_mtime,
                reverse=True,
            )
            for c in candidatos:
                key = str(c.resolve()).lower()
                if key not in vistas:
                    vistas.add(key)
                    encontrados.append(c)
    return encontrados[: max(1, int(max_clips))]


def crear_montaje_valorant(
    clips: list[Path],
    destino: Path,
    musica_path: Path | None = None,
    formato: str = "16:9",
    titulo: str = "VANTS CLUTCH MONTAGE",
    duracion_objetivo: float = 24.0,
    cfg_edit: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Crea un montaje multi-clip sincronizado al beat (estilo 'Talking Body' en Medal).

    - Toma el primer clip como intro hasta el beat-drop (con texto kinetic palabra por palabra).
    - Recorta cada clip alrededor de su pico de kill/acción (`detectar_pico_accion`) y los
      encadena exactamente sobre los beats de la canción.
    - Aplica RGB split, impact flash, zoom punch, RSMB motion blur, color grading, watermark
      y outro `@AUTOR · CLIPPED WITH VANTS`.
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg no está instalado en PATH. Ejecuta: winget install Gyan.FFmpeg")

    lista_clips = recolectar_clips_para_montaje(clips, max_clips=int((cfg_edit or {}).get("max_clips") or 10))
    if not lista_clips:
        raise ValueError("No se encontraron clips válidos para armar el montaje.")

    ecfg = dict(cfg_edit or {})
    ancho, alto, fmt = _dimensiones_formato(formato or str(ecfg.get("formato") or "16:9"), str(ecfg.get("resolucion_16_9") or "1920x1080"))
    fps = max(30, min(60, int(ecfg.get("fps") or 60)))
    dur_total = max(8.0, min(55.0, float(duracion_objetivo or 24.0)))
    usar_musica = bool(musica_path and Path(musica_path).is_file())
    bpm_manual = float(ecfg.get("bpm") or 0)

    beats, drop_seg = detectar_beats_audio(
        musica_path if usar_musica else None,
        duracion_max=dur_total,
        bpm_manual=bpm_manual,
        min_separacion_seg=0.85,
        max_beats=16,
    )

    # Construir los cortes del montaje: [0 -> drop] (intro) + cortes de kills sobre cada beat
    cortes_beats = [b for b in beats if b > drop_seg + 0.5]
    if not cortes_beats:
        cortes_beats = generar_grilla_beats(dur_total, bpm=124.0, inicio_seg=drop_seg + 1.0, cada_n_beats=2)

    tiempos_corte: list[tuple[float, float, Path, bool]] = []
    # Segmento 0: Intro cinemática hasta el beat drop
    tiempos_corte.append((0.0, drop_seg, lista_clips[0], True))

    # Segmentos de kills: desde drop_seg avanzando de beat en beat
    puntos = [drop_seg, *cortes_beats]
    if dur_total - puntos[-1] >= 0.7:
        puntos.append(dur_total)

    for idx in range(len(puntos) - 1):
        t_ini = puntos[idx]
        t_fin = puntos[idx + 1]
        if t_fin - t_ini < 0.45:
            continue
        clip_src = lista_clips[(idx + 1) % len(lista_clips)]
        tiempos_corte.append((t_ini, t_fin, clip_src, False))

    with tempfile.TemporaryDirectory() as td:
        tmp_dir = Path(td)
        segmentos_norm: list[Path] = []
        beats_reales: list[float] = []
        acumulado = 0.0

        for idx, (t_ini, t_fin, clip_src, es_intro) in enumerate(tiempos_corte):
            seg_dur = max(0.5, t_fin - t_ini)
            src_dur = obtener_duracion_media(clip_src) or (seg_dur + 2.0)

            if es_intro:
                start_ss = max(0.0, min(1.0, src_dur - seg_dur))
            else:
                pico = detectar_pico_accion(clip_src)
                # Colocar el kill ~25% después del corte para que el impacto coincida con el beat
                start_ss = max(0.0, min(pico - seg_dur * 0.25, max(0.0, src_dur - seg_dur)))
                beats_reales.append(round(acumulado, 3))

            seg_out = tmp_dir / f"seg_{idx:02d}.mp4"
            clip_tiene_audio = tiene_audio_media(clip_src)
            seg_w, seg_h = (ancho, alto) if fmt == "16:9" else (1280, 720)
            scale_vf = f"scale={seg_w}:{seg_h}:force_original_aspect_ratio=increase,crop={seg_w}:{seg_h},fps={fps},format=yuv420p"
            cmd_seg = [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-ss", f"{start_ss:.3f}", "-t", f"{seg_dur:.3f}", "-i", str(clip_src),
            ]
            if not clip_tiene_audio:
                cmd_seg.extend(["-f", "lavfi", "-t", f"{seg_dur:.3f}", "-i", "anullsrc=r=48000:cl=stereo"])
            cmd_seg.extend([
                "-vf", scale_vf,
                "-map", "0:v", "-map", "0:a" if clip_tiene_audio else "1:a",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "16",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-shortest",
                str(seg_out),
            ])
            proc = subprocess.run(cmd_seg, capture_output=True, text=True, timeout=60)
            if proc.returncode != 0:
                raise RuntimeError(f"Error recortando segmento {clip_src.name}: {proc.stderr[-300:]}")
            segmentos_norm.append(seg_out)
            acumulado += seg_dur

        # Concatenar base cruda del montaje
        concat_txt = tmp_dir / "montage_list.txt"
        concat_txt.write_text(
            "\n".join(
                f"file '{str(s.resolve()).replace(chr(92), '/').replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'"
                for s in segmentos_norm
            )
            + "\n",
            encoding="utf-8",
        )
        raw_montage = tmp_dir / "raw_montage.mp4"
        proc_cat = subprocess.run(
            [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "concat", "-safe", "0", "-i", str(concat_txt),
                "-c", "copy", str(raw_montage),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if proc_cat.returncode != 0:
            raise RuntimeError(f"Error uniendo montaje: {proc_cat.stderr[-300:]}")

        # Aplicar FX estilo VALORANT sincronizados a cada corte de beat + intro kinetic + outro
        fuente = buscar_fuente_bold(str(ecfg.get("fuente") or ""))
        palabras = _palabras_intro(titulo or str(ecfg.get("intro_texto") or "VANTS CLUTCH MODE ON")) if ecfg.get("intro_kinetic", True) else []
        video_filter = construir_cadena_video_valorant(
            ancho=ancho,
            alto=alto,
            fps=fps,
            beats=beats_reales,
            formato=fmt,
            intro_palabras=palabras,
            intro_fin_seg=drop_seg,
            watermark=str(ecfg.get("watermark") or "VANTS"),
            watermark_sub=str(ecfg.get("watermark_sub") or "VANTS · CLIPPER"),
            motion_blur=bool(ecfg.get("motion_blur", True)),
            rgb_split=bool(ecfg.get("rgb_split", True)),
            zoom_punch=bool(ecfg.get("zoom_punch", True)),
            impact_flash=bool(ecfg.get("impact_flash", True)),
            fuente=fuente,
        )
        audio_filter, audio_map = _construir_cadena_audio_edit(
            clip_tiene_audio=True,
            con_musica=usar_musica,
            volumen_musica=float(ecfg.get("volumen_musica") or 0.62),
            volumen_juego=float(ecfg.get("volumen_juego") or 0.80),
            ducking=bool(ecfg.get("ducking", True)),
        )
        full_filter = f"{video_filter};{audio_filter}" if audio_filter else video_filter

        destino.parent.mkdir(parents=True, exist_ok=True)
        incluir_outro = bool(ecfg.get("outro", True))
        cuerpo_path = tmp_dir / "montage_body.mp4" if incluir_outro else destino

        raw_dur = obtener_duracion_media(raw_montage) or acumulado
        cmd_final = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(raw_montage)]
        if usar_musica and musica_path:
            cmd_final.extend(["-stream_loop", "-1", "-i", str(musica_path)])
        cmd_final.extend([
            "-t", f"{raw_dur:.3f}",
            "-filter_complex", full_filter,
            "-map", "[vout]", "-map", audio_map,
            "-shortest",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-movflags", "+faststart",
            str(cuerpo_path),
        ])
        proc_fin = subprocess.run(cmd_final, capture_output=True, text=True, timeout=240)
        if proc_fin.returncode != 0:
            raise RuntimeError(f"Error renderizando montaje VALORANT: {proc_fin.stderr[-500:]}")

        if incluir_outro:
            _unir_con_outro(
                cuerpo_path,
                destino,
                ancho=ancho,
                alto=alto,
                fps=fps,
                autor=str(ecfg.get("autor") or ecfg.get("watermark") or "@VANTS"),
                marca_outro=str(ecfg.get("marca_outro") or "CLIPPED WITH VANTS"),
                fuente=fuente,
                ffmpeg_bin=ffmpeg,
            )

    return {
        "ok": True,
        "salida": str(destino),
        "clips_usados": len(lista_clips),
        "cortes_beat": len(beats_reales),
        "drop_seg": drop_seg,
        "formato": fmt,
        "resolucion": f"{ancho}x{alto}",
        "fps": fps,
        "outro": incluir_outro,
    }
