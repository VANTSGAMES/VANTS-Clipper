"""
Motor de Instant Replay estilo Medal para VANTS Clipper (100 % Anti-Cheat Safe).

Captura el escritorio/juego desde GPU mediante FFmpeg (`ddagrab` / DXGI Desktop Duplication
en Windows, con fallback a `gdigrab`) y codificación por hardware (`h264_nvenc`, `h264_amf`,
`h264_qsv` o fallback CPU `libx264`) sin inyectar DLLs ni tocar la memoria del juego
(seguro con Vanguard, VAC, FACEIT AC y EAC).

Mantiene un buffer circular de segmentos MPEG-TS y, al pulsar la tecla configurada
(por defecto `F8`), concatena los últimos N segundos con `-c copy` en milisegundos
sin recodificar.
"""

from __future__ import annotations

import ctypes
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

# Mapa de procesos de juegos competitivos reconocidos (100 % Anti-Cheat Safe: solo lee nombre de proceso)
JUEGOS_PROCESOS: dict[str, str] = {
    "valorant-win64-shipping.exe": "VALORANT",
    "valorant.exe": "VALORANT",
    "cs2.exe": "CS2",
    "csgo.exe": "CS2",
    "fortniteclient-win64-shipping.exe": "Fortnite",
    "league of legends.exe": "League of Legends",
    "cod.exe": "Warzone",
    "modernwarfare.exe": "Warzone",
    "rocketleague.exe": "Rocket League",
    "r5apex.exe": "Apex Legends",
    "r5apex_dx12.exe": "Apex Legends",
    "fc25.exe": "FC",
    "fc26.exe": "FC",
    "fc27.exe": "FC",
    "overwatch.exe": "Overwatch",
    "rainbowsix.exe": "Rainbow Six",
    "tslgame.exe": "PUBG",
    "gta5.exe": "GTA V",
    "fivem.exe": "GTA V",
    "dota2.exe": "Dota 2",
    "marvel-win64-shipping.exe": "Marvel Rivals",
}


def detectar_proceso_primer_plano() -> str | None:
    """Devuelve el nombre del ejecutable en primer plano en Windows (solo QueryLimitedInfo, anti-cheat safe)."""
    if os.name != "nt":
        return None
    try:
        from ctypes import wintypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return None
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not handle:
            return None
        try:
            buf_len = wintypes.DWORD(512)
            buf = ctypes.create_unicode_buffer(512)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
                return Path(buf.value).name.lower()
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None
    return None


def detectar_juego_en_primer_plano(procesos_extra: dict[str, str] | None = None) -> str | None:
    """Devuelve el nombre del juego si la ventana activa pertenece a un videojuego real, o None."""
    exe = detectar_proceso_primer_plano()
    if not exe:
        return None
    mapa = dict(JUEGOS_PROCESOS)
    if procesos_extra:
        for k, v in procesos_extra.items():
            mapa[str(k).strip().lower()] = str(v).strip()
    return mapa.get(exe)


def analizar_energia_segmento(segmento: Path, ffmpeg_bin: str) -> tuple[float, float] | None:
    """Mide (mean_volume_db, max_volume_db) de un segmento .ts con FFmpeg volumedetect."""
    if not ffmpeg_bin or not segmento.is_file():
        return None
    try:
        proc = subprocess.run(
            [ffmpeg_bin, "-hide_banner", "-i", str(segmento), "-af", "volumedetect", "-vn", "-sn", "-dn", "-f", "null", "-"],
            capture_output=True,
            text=True,
            timeout=6,
        )
        out = (proc.stderr or "") + "\n" + (proc.stdout or "")
        m_mean = re.search(r"mean_volume:\s*(-?[0-9]+(?:\.[0-9]+)?)\s*dB", out)
        m_max = re.search(r"max_volume:\s*(-?[0-9]+(?:\.[0-9]+)?)\s*dB", out)
        if not m_mean or not m_max:
            return None
        return float(m_mean.group(1)), float(m_max.group(1))
    except Exception:
        return None


def es_momento_destacado(
    mean_db: float,
    max_db: float,
    baseline_db: float,
    salto_db: float = 6.0,
    pico_min_db: float = -3.5,
) -> bool:
    """True solo cuando hay un pico real de acción/reacción muy por encima del ruido base (nunca silencio/escritorio)."""
    if mean_db <= -42.0:
        return False
    return max_db >= pico_min_db and (mean_db - baseline_db) >= salto_db


# Prioridad de encoders hardware H.264
HW_ENCODER_PRIORITY = ("h264_nvenc", "h264_amf", "h264_qsv", "libx264")

_ENCODER_CACHE: dict[str, str] = {}

# Modificadores de RegisterHotKey en Win32
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312

# Mapa de teclas Virtual-Key Win32 más usadas
VK_MAP: dict[str, int] = {
    **{f"F{i}": 0x70 + (i - 1) for i in range(1, 13)},
    **{chr(c): c for c in range(ord("A"), ord("Z") + 1)},
    **{str(d): 0x30 + d for d in range(0, 10)},
    "INSERT": 0x2D,
    "HOME": 0x24,
    "END": 0x23,
    "PAGEUP": 0x21,
    "PAGEDOWN": 0x22,
    "PAUSE": 0x13,
    "PRINTSCREEN": 0x2C,
    "NUMPAD0": 0x60,
    "NUMPAD1": 0x61,
    "NUMPAD2": 0x62,
    "NUMPAD3": 0x63,
    "NUMPAD4": 0x64,
    "NUMPAD5": 0x65,
    "NUMPAD6": 0x66,
    "NUMPAD7": 0x67,
    "NUMPAD8": 0x68,
    "NUMPAD9": 0x69,
}

MOD_NAME_MAP: dict[str, int] = {
    "ALT": MOD_ALT,
    "CTRL": MOD_CONTROL,
    "CONTROL": MOD_CONTROL,
    "SHIFT": MOD_SHIFT,
    "WIN": MOD_WIN,
    "SUPER": MOD_WIN,
}


def parsear_hotkey(hotkey_str: str) -> tuple[int, int, str]:
    """Convierte una cadena tipo 'F8' o 'Alt+F8' o 'Ctrl+Shift+R' en (mods, vk, etiqueta)."""
    raw = str(hotkey_str or "F8").strip()
    if not raw:
        raw = "F8"
    partes = [p.strip().upper() for p in raw.split("+") if p.strip()]
    if not partes:
        raise ValueError(f"Hotkey vacía o inválida: {hotkey_str!r}")

    mods = MOD_NOREPEAT
    vk: int | None = None
    etiquetas: list[str] = []

    for parte in partes:
        if parte in MOD_NAME_MAP:
            mods |= MOD_NAME_MAP[parte]
            etiquetas.append(parte.title())
        elif parte in VK_MAP:
            if vk is not None:
                raise ValueError(f"La hotkey {hotkey_str!r} tiene más de una tecla principal.")
            vk = VK_MAP[parte]
            etiquetas.append(parte)
        else:
            raise ValueError(f"Tecla no soportada en hotkey {hotkey_str!r}: {parte!r}")

    if vk is None:
        raise ValueError(f"Falta la tecla principal (ej. F8) en hotkey {hotkey_str!r}")

    return mods, vk, "+".join(etiquetas)


def _ffmpeg_soporta_en_salida(ffmpeg_bin: str, args: list[str], patron: str) -> bool:
    try:
        proc = subprocess.run(
            [ffmpeg_bin, "-hide_banner", *args],
            capture_output=True,
            text=True,
            timeout=6,
        )
        texto = (proc.stdout or "") + "\n" + (proc.stderr or "")
        return bool(re.search(patron, texto, re.MULTILINE))
    except Exception:
        return False


def _probar_encoder_real(ffmpeg_bin: str, encoder: str) -> bool:
    """Verifica con un frame sintético que el encoder hardware realmente inicializa en esta GPU."""
    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=256x256:d=0.05:r=30",
        "-frames:v",
        "1",
        "-pix_fmt",
        "yuv420p",
        "-c:v",
        encoder,
        "-f",
        "null",
        "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=6)
        return proc.returncode == 0
    except Exception:
        return False


def detectar_encoder_gpu(ffmpeg_bin: str | None = None, preferido: str = "auto", verificar_hw: bool = True) -> str:
    """Detecta el mejor encoder H.264 disponible (NVENC > AMF > QSV > libx264)."""
    ffmpeg = ffmpeg_bin or shutil.which("ffmpeg")
    if not ffmpeg:
        return "libx264"

    pref = str(preferido or "auto").strip().lower()
    if pref and pref != "auto":
        return pref

    cache_key = f"{ffmpeg}|{verificar_hw}"
    if cache_key in _ENCODER_CACHE:
        return _ENCODER_CACHE[cache_key]

    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=6,
        )
        listado = proc.stdout or ""
    except Exception:
        return "libx264"

    for enc in HW_ENCODER_PRIORITY:
        if not re.search(rf"\b{re.escape(enc)}\b", listado):
            continue
        if enc == "libx264" or not verificar_hw:
            _ENCODER_CACHE[cache_key] = enc
            return enc
        if _probar_encoder_real(ffmpeg, enc):
            _ENCODER_CACHE[cache_key] = enc
            return enc

    _ENCODER_CACHE[cache_key] = "libx264"
    return "libx264"


def detectar_captura_pantalla(ffmpeg_bin: str | None = None, preferido: str = "auto") -> str:
    """Elige el método anti-cheat safe de captura en Windows (`ddagrab` DXGI > `gdigrab`)."""
    pref = str(preferido or "auto").strip().lower()
    if pref and pref != "auto":
        return pref
    if os.name != "nt":
        return "lavfi_test"
    ffmpeg = ffmpeg_bin or shutil.which("ffmpeg")
    if ffmpeg and _ffmpeg_soporta_en_salida(ffmpeg, ["-filters"], r"\bddagrab\b"):
        return "ddagrab"
    return "gdigrab"


def listar_dispositivos_audio_dshow(ffmpeg_bin: str | None = None) -> list[str]:
    """Lista los dispositivos de audio DirectShow disponibles en Windows."""
    if os.name != "nt":
        return []
    ffmpeg = ffmpeg_bin or shutil.which("ffmpeg")
    if not ffmpeg:
        return []
    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
            capture_output=True,
            text=True,
            timeout=6,
        )
        salida = (proc.stderr or "") + "\n" + (proc.stdout or "")
    except Exception:
        return []

    dispositivos: list[str] = []
    for linea in salida.splitlines():
        if "(audio)" in linea.lower():
            m = re.search(r'"([^"]+)"', linea)
            if m and m.group(1) not in dispositivos:
                dispositivos.append(m.group(1))
    return dispositivos


def construir_flags_encoder(encoder: str, bitrate_kbps: int = 12000, fps: int = 60) -> list[str]:
    """Devuelve flags óptimos de baja latencia/alto rendimiento por encoder H.264."""
    gop = max(30, int(fps) * 2)
    br = f"{max(2500, int(bitrate_kbps))}k"
    maxrate = f"{int(max(2500, int(bitrate_kbps)) * 1.25)}k"
    bufsize = f"{int(max(2500, int(bitrate_kbps)) * 2)}k"

    if encoder == "h264_nvenc":
        return [
            "-c:v", "h264_nvenc",
            "-preset", "p4",
            "-tune", "hq",
            "-rc", "vbr",
            "-b:v", br,
            "-maxrate", maxrate,
            "-bufsize", bufsize,
            "-g", str(gop),
        ]
    if encoder == "h264_amf":
        return [
            "-c:v", "h264_amf",
            "-quality", "balanced",
            "-rc", "vbr_latency",
            "-b:v", br,
            "-maxrate", maxrate,
            "-bufsize", bufsize,
            "-g", str(gop),
        ]
    if encoder == "h264_qsv":
        return [
            "-c:v", "h264_qsv",
            "-preset", "veryfast",
            "-b:v", br,
            "-maxrate", maxrate,
            "-bufsize", bufsize,
            "-g", str(gop),
        ]
    return [
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-tune", "zerolatency",
        "-crf", "22",
        "-maxrate", maxrate,
        "-bufsize", bufsize,
        "-g", str(gop),
    ]


def construir_comando_buffer(
    ffmpeg_bin: str,
    buffer_dir: Path,
    cfg_replay: dict[str, Any],
    encoder: str | None = None,
    captura: str | None = None,
) -> tuple[list[str], bool]:
    """Construye el comando FFmpeg que graba el buffer circular en segmentos MPEG-TS.

    Devuelve `(cmd, tiene_audio)`.
    """
    fps = max(15, min(120, int(cfg_replay.get("fps") or 60)))
    duracion_seg = max(10, min(120, int(cfg_replay.get("duracion_seg") or 30)))
    segmento_seg = max(2, min(10, int(cfg_replay.get("segmento_seg") or 5)))
    bitrate_kbps = max(2500, min(50000, int(cfg_replay.get("bitrate_kbps") or 12000)))
    monitor_idx = max(0, int(cfg_replay.get("monitor_idx") or 0))
    dibujar_cursor = 1 if cfg_replay.get("dibujar_cursor", True) else 0
    wrap_count = max(4, math.ceil(duracion_seg / segmento_seg) + 3)

    enc = encoder or detectar_encoder_gpu(ffmpeg_bin, str(cfg_replay.get("encoder") or "auto"))
    cap = captura or detectar_captura_pantalla(ffmpeg_bin, str(cfg_replay.get("captura") or "auto"))

    audio_dev = str(cfg_replay.get("audio_dispositivo") or "").strip()
    mic_dev = str(cfg_replay.get("mic_dispositivo") or "").strip()
    audio_devs = [d for d in (audio_dev, mic_dev) if d]

    cmd: list[str] = [ffmpeg_bin, "-hide_banner", "-loglevel", "warning", "-y"]
    filter_parts: list[str] = []
    video_map = "0:v"
    audio_offset = 1

    if cap == "ddagrab":
        cmd.extend(["-init_hw_device", "d3d11va"])
        cmd.extend([
            "-f", "lavfi",
            "-i", f"ddagrab=output_idx={monitor_idx}:framerate={fps}:draw_mouse={dibujar_cursor}",
        ])
        filter_parts.append("[0:v]hwdownload,format=bgra,format=yuv420p[vout]")
        video_map = "[vout]"
    elif cap == "gdigrab":
        cmd.extend([
            "-f", "gdigrab",
            "-framerate", str(fps),
            "-draw_mouse", str(dibujar_cursor),
            "-i", "desktop",
        ])
        filter_parts.append("[0:v]format=yuv420p[vout]")
        video_map = "[vout]"
    elif cap == "lavfi_test":
        resolucion = str(cfg_replay.get("resolucion_prueba") or "1280x720")
        cmd.extend(["-f", "lavfi", "-i", f"testsrc2=size={resolucion}:rate={fps}"])
        if cfg_replay.get("audio_prueba"):
            cmd.extend(["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000"])
            audio_devs = ["__lavfi_sine__"]
            audio_offset = 1
        filter_parts.append("[0:v]format=yuv420p[vout]")
        video_map = "[vout]"
    else:
        raise ValueError(f"Método de captura no soportado: {cap!r}")

    # Entradas de audio opcionales (DirectShow en Windows)
    if cap != "lavfi_test":
        for dev in audio_devs:
            cmd.extend(["-f", "dshow", "-thread_queue_size", "512", "-i", f"audio={dev}"])

    tiene_audio = len(audio_devs) > 0
    audio_map: str | None = None
    if len(audio_devs) == 1:
        audio_map = f"{audio_offset}:a"
    elif len(audio_devs) >= 2:
        entradas = "".join(f"[{audio_offset + i}:a]" for i in range(len(audio_devs)))
        filter_parts.append(
            f"{entradas}amix=inputs={len(audio_devs)}:duration=longest:dropout_transition=2:normalize=0[aout]"
        )
        audio_map = "[aout]"

    if filter_parts:
        cmd.extend(["-filter_complex", ";".join(filter_parts)])

    cmd.extend(["-map", video_map])
    if audio_map:
        cmd.extend(["-map", audio_map])

    cmd.extend(construir_flags_encoder(enc, bitrate_kbps=bitrate_kbps, fps=fps))
    cmd.extend(["-force_key_frames", f"expr:gte(t,n_forced*{min(2, segmento_seg)})"])

    if tiene_audio:
        cmd.extend(["-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2"])
    else:
        cmd.append("-an")

    patron_seg = str(buffer_dir / "seg_%03d.ts")
    cmd.extend([
        "-f", "segment",
        "-segment_time", str(segmento_seg),
        "-segment_wrap", str(wrap_count),
        "-segment_format", "mpegts",
        "-reset_timestamps", "1",
        patron_seg,
    ])
    return cmd, tiene_audio


def seleccionar_segmentos_recientes(
    buffer_dir: Path,
    duracion_seg: int = 30,
    segmento_seg: int = 5,
    ahora: float | None = None,
    excluir_en_escritura: bool = True,
) -> list[Path]:
    """Devuelve los segmentos `.ts` más recientes en orden cronológico para cubrir `duracion_seg`."""
    if not buffer_dir.is_dir():
        return []
    now = time.time() if ahora is None else ahora
    candidatos: list[tuple[float, int, Path]] = []
    for p in buffer_dir.glob("seg_*.ts"):
        try:
            st = p.stat()
        except OSError:
            continue
        if st.st_size <= 0:
            continue
        candidatos.append((st.st_mtime, st.st_size, p))

    candidatos.sort(key=lambda item: item[0])
    if not candidatos:
        return []

    # Si el último segmento se está abriendo/escribiendo justo en este instante y hay más
    # segmentos completos disponibles, lo omitimos para evitar un paquete TS truncado.
    if excluir_en_escritura and len(candidatos) > 1:
        ultimo_mtime, ultimo_size, _ = candidatos[-1]
        if (now - ultimo_mtime) < 0.6 or ultimo_size < 16_384:
            candidatos.pop()

    necesarios = max(1, math.ceil(max(5, int(duracion_seg)) / max(1, int(segmento_seg))))
    seleccionados = candidatos[-necesarios:]
    return [p for _, _, p in seleccionados]


def volcar_buffer_replay(
    buffer_dir: Path,
    destino_dir: Path,
    duracion_seg: int = 30,
    segmento_seg: int = 5,
    juego: str = "VALORANT",
    ffmpeg_bin: str | None = None,
    tiene_audio: bool = False,
    excluir_en_escritura: bool = True,
) -> Path:
    """Concatena instantáneamente los últimos segmentos del buffer en un `.mp4` con `-c copy`."""
    ffmpeg = ffmpeg_bin or shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg no está instalado en PATH.")

    segmentos = seleccionar_segmentos_recientes(
        buffer_dir,
        duracion_seg=duracion_seg,
        segmento_seg=segmento_seg,
        excluir_en_escritura=excluir_en_escritura,
    )
    if not segmentos:
        raise RuntimeError("El buffer de Instant Replay aún no tiene segmentos grabados. Espera unos segundos.")

    destino_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^A-Za-z0-9]+", "_", str(juego or "Clip")).strip("_") or "Clip"
    ts = time.strftime("%Y%m%d_%H%M%S")
    final_path = destino_dir / f"VANTS_Replay_{slug}_{ts}.mp4"
    part_path = destino_dir / f".tmp_{slug}_{ts}.mp4"

    # Copiamos lista a un archivo temporal de concat (con rutas absolutas escapadas)
    with tempfile.NamedTemporaryFile("w", suffix=".txt", encoding="utf-8", delete=False) as tf:
        lista_path = Path(tf.name)
        for seg in segmentos:
            ruta = str(seg.resolve()).replace("\\", "/").replace("'", "'\\''")
            tf.write(f"file '{ruta}'\n")

    try:
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(lista_path),
            "-c",
            "copy",
        ]
        if tiene_audio:
            cmd.extend(["-bsf:a", "aac_adtstoasc"])
        cmd.extend(["-movflags", "+faststart", str(part_path)])

        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if proc.returncode != 0 or not part_path.is_file() or part_path.stat().st_size == 0:
            raise RuntimeError(f"Error al volcar Instant Replay: {(proc.stderr or '')[-400:]}")

        part_path.replace(final_path)
        return final_path
    finally:
        lista_path.unlink(missing_ok=True)
        part_path.unlink(missing_ok=True)


def _sonido_clip_guardado() -> None:
    if os.name != "nt":
        return
    try:
        import winsound

        winsound.Beep(880, 90)
        winsound.Beep(1320, 120)
    except Exception:
        pass


class WindowsHotkeyListener:
    """Escucha una hotkey global de Windows usando Win32 RegisterHotKey (cero dependencias extra)."""

    def __init__(self, hotkey: str, callback: Callable[[], None]) -> None:
        self.mods, self.vk, self.etiqueta = parsear_hotkey(hotkey)
        self.callback = callback
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.registrada = False
        self.error: str | None = None

    def iniciar(self) -> bool:
        if os.name != "nt":
            self.error = "Hotkey global Win32 solo disponible en Windows."
            return False
        ready = threading.Event()

        def _loop() -> None:
            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
            from ctypes import wintypes

            hotkey_id = 0x5641  # 'VA'
            if not user32.RegisterHotKey(None, hotkey_id, self.mods, self.vk):
                self.error = f"No se pudo registrar la hotkey global {self.etiqueta} (¿ya en uso por otra app?)."
                ready.set()
                return

            self.registrada = True
            ready.set()
            msg = wintypes.MSG()
            PM_REMOVE = 0x0001
            try:
                while not self._stop.is_set():
                    while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                        if msg.message == WM_HOTKEY and msg.wParam == hotkey_id:
                            try:
                                self.callback()
                            except Exception as e:
                                print(f"[Instant Replay] Error en callback de hotkey: {e}")
                    time.sleep(0.08)
            finally:
                user32.UnregisterHotKey(None, hotkey_id)
                self.registrada = False

        self._thread = threading.Thread(target=_loop, name="vants-hotkey", daemon=True)
        self._thread.start()
        ready.wait(timeout=2.0)
        return self.registrada

    def detener(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)


class InstantReplayRecorder:
    """Gestiona el proceso FFmpeg de buffer circular + hotkey global F8 estilo Medal."""

    def __init__(
        self,
        cfg: dict[str, Any],
        destino_dir: Path,
        on_clip_saved: Callable[[Path], None] | None = None,
        ffmpeg_bin: str | None = None,
    ) -> None:
        self.cfg = cfg
        self.cfg_replay: dict[str, Any] = dict(cfg.get("instant_replay") or {})
        self.destino_dir = destino_dir
        self.on_clip_saved = on_clip_saved
        self.ffmpeg_bin = ffmpeg_bin or shutil.which("ffmpeg") or ""
        self.duracion_seg = max(10, min(120, int(self.cfg_replay.get("duracion_seg") or 30)))
        self.segmento_seg = max(2, min(10, int(self.cfg_replay.get("segmento_seg") or 5)))
        self.cooldown_seg = max(1.0, float(self.cfg_replay.get("cooldown_seg") or 10.0))
        self.solo_en_juego = bool(self.cfg_replay.get("solo_en_juego", True))
        self.auto_destacados = bool(self.cfg_replay.get("auto_destacados", False))
        self.cooldown_destacado_seg = max(30.0, float(self.cfg_replay.get("cooldown_destacado_seg") or 45.0))
        self.hotkey = str(self.cfg_replay.get("hotkey") or "F8").strip() or "F8"
        self.juego = str(cfg.get("juego_default") or "VALORANT")

        buf_cfg = str(self.cfg_replay.get("buffer_dir") or "").strip()
        if buf_cfg:
            self.buffer_dir = Path(os.path.expandvars(buf_cfg)).expanduser()
        else:
            self.buffer_dir = Path(tempfile.gettempdir()) / "vants-instant-replay"

        self.encoder = "libx264"
        self.captura = "auto"
        self.tiene_audio = False
        self._proc: subprocess.Popen[bytes] | None = None
        self._hotkey_listener: WindowsHotkeyListener | None = None
        self._destacados_stop = threading.Event()
        self._destacados_thread: threading.Thread | None = None
        self._ultimo_destacado = 0.0
        self._lock = threading.Lock()
        self._ultimo_volcado = 0.0

    def _limpiar_buffer(self) -> None:
        self.buffer_dir.mkdir(parents=True, exist_ok=True)
        for seg in self.buffer_dir.glob("seg_*.ts"):
            seg.unlink(missing_ok=True)

    def iniciar(self, registrar_hotkey: bool = True) -> bool:
        if not self.ffmpeg_bin:
            print("[Instant Replay] No se encontró ffmpeg en PATH. Instala con: winget install Gyan.FFmpeg")
            return False

        self._limpiar_buffer()
        self.encoder = detectar_encoder_gpu(self.ffmpeg_bin, str(self.cfg_replay.get("encoder") or "auto"))
        self.captura = detectar_captura_pantalla(self.ffmpeg_bin, str(self.cfg_replay.get("captura") or "auto"))
        cmd, self.tiene_audio = construir_comando_buffer(
            self.ffmpeg_bin,
            self.buffer_dir,
            self.cfg_replay,
            encoder=self.encoder,
            captura=self.captura,
        )

        print(
            f"[Instant Replay] Iniciando buffer circular estilo Medal: "
            f"{self.duracion_seg}s · captura={self.captura} (anti-cheat safe) · encoder={self.encoder}"
        )
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=creationflags,
        )

        # Pequeña espera para confirmar que FFmpeg no abortó al instante
        time.sleep(0.4)
        if self._proc.poll() is not None:
            err = ""
            if self._proc.stderr:
                try:
                    err = self._proc.stderr.read().decode("utf-8", errors="ignore")[-400:]
                except Exception:
                    pass
            print(f"[Instant Replay] FFmpeg no pudo iniciar la captura ({self.captura}/{self.encoder}): {err}")
            self._proc = None
            return False

        if registrar_hotkey and os.name == "nt":
            self._hotkey_listener = WindowsHotkeyListener(self.hotkey, self._al_pulsar_hotkey)
            if self._hotkey_listener.iniciar():
                print(
                    f"[Instant Replay] Hotkey global activa: pulsa [{self._hotkey_listener.etiqueta}] "
                    f"para guardar los últimos {self.duracion_seg}s (solo_en_juego={self.solo_en_juego})."
                )
            else:
                print(f"[Instant Replay] Aviso: {self._hotkey_listener.error}")

        if self.auto_destacados and self.tiene_audio:
            self._iniciar_detector_destacados()
        return True

    def _iniciar_detector_destacados(self) -> None:
        self._destacados_stop.clear()

        def _loop() -> None:
            vistos: set[tuple[str, int]] = set()
            baseline_db: float | None = None
            while not self._destacados_stop.is_set():
                self._destacados_stop.wait(max(3.0, float(self.segmento_seg)))
                if self._destacados_stop.is_set():
                    break
                juego_activo = detectar_juego_en_primer_plano()
                if not juego_activo:
                    # Fuera del juego jamás dispara clips automáticos
                    continue
                segs = seleccionar_segmentos_recientes(
                    self.buffer_dir,
                    duracion_seg=self.segmento_seg * 2,
                    segmento_seg=self.segmento_seg,
                    excluir_en_escritura=True,
                )
                if not segs:
                    continue
                ultimo = segs[-1]
                try:
                    clave = (ultimo.name, int(ultimo.stat().st_mtime))
                except OSError:
                    continue
                if clave in vistos:
                    continue
                vistos.add(clave)
                if len(vistos) > 40:
                    vistos.clear()
                energia = analizar_energia_segmento(ultimo, self.ffmpeg_bin)
                if not energia:
                    continue
                mean_db, max_db = energia
                if baseline_db is None:
                    baseline_db = mean_db
                    continue
                ahora = time.time()
                if (
                    (ahora - self._ultimo_destacado) >= self.cooldown_destacado_seg
                    and es_momento_destacado(mean_db, max_db, baseline_db)
                ):
                    self._ultimo_destacado = ahora
                    try:
                        clip = self.guardar_clip(forzar=False)
                        if clip:
                            print(f"[Destacado {juego_activo}] Momento épico detectado -> {clip.name}")
                            if self.cfg_replay.get("sonido_confirmacion", True):
                                _sonido_clip_guardado()
                            if self.on_clip_saved:
                                self.on_clip_saved(clip)
                    except Exception as e:
                        print(f"[Destacado] Omitido: {e}")
                # Actualiza línea base suavizada (EMA)
                baseline_db = baseline_db * 0.85 + mean_db * 0.15

        self._destacados_thread = threading.Thread(target=_loop, name="vants-destacados", daemon=True)
        self._destacados_thread.start()

    def _al_pulsar_hotkey(self) -> None:
        try:
            clip = self.guardar_clip(forzar=False)
            if clip:
                print(f"[Instant Replay] Clip guardado al instante -> {clip.name}")
                if self.cfg_replay.get("sonido_confirmacion", True):
                    _sonido_clip_guardado()
                if self.on_clip_saved:
                    self.on_clip_saved(clip)
        except Exception as e:
            print(f"[Instant Replay] No se pudo guardar el clip: {e}")

    def guardar_clip(self, excluir_en_escritura: bool = True, forzar: bool = True) -> Path | None:
        with self._lock:
            juego_detectado = detectar_juego_en_primer_plano()
            if self.solo_en_juego and not forzar and os.name == "nt" and not juego_detectado:
                print("[Instant Replay] Ignorado: no hay ningún juego activo en primer plano (solo_en_juego=true).")
                return None
            ahora = time.time()
            if (ahora - self._ultimo_volcado) < self.cooldown_seg:
                return None
            self._ultimo_volcado = ahora
            return volcar_buffer_replay(
                self.buffer_dir,
                self.destino_dir,
                duracion_seg=self.duracion_seg,
                segmento_seg=self.segmento_seg,
                juego=juego_detectado or self.juego,
                ffmpeg_bin=self.ffmpeg_bin,
                tiene_audio=self.tiene_audio,
                excluir_en_escritura=excluir_en_escritura,
            )

    def activo(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def detener(self) -> None:
        self._destacados_stop.set()
        if self._destacados_thread and self._destacados_thread.is_alive():
            self._destacados_thread.join(timeout=1.5)
        self._destacados_thread = None
        if self._hotkey_listener:
            self._hotkey_listener.detener()
            self._hotkey_listener = None
        if self._proc:
            try:
                if self._proc.poll() is None:
                    if self._proc.stdin:
                        try:
                            self._proc.stdin.write(b"q\n")
                            self._proc.stdin.flush()
                        except Exception:
                            pass
                    try:
                        self._proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        self._proc.terminate()
                        try:
                            self._proc.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            self._proc.kill()
            finally:
                for pipe in (self._proc.stdin, self._proc.stderr):
                    if pipe:
                        try:
                            pipe.close()
                        except Exception:
                            pass
                self._proc = None
        self._limpiar_buffer()
