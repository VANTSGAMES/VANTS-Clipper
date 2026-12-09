#!/usr/bin/env python3
"""
VANTS Clipper — Agente Windows estilo Medal para capturar clips con Instant Replay (F8)
o Medal Auto-Clipping API (localhost:12665), editarlos estilo montaje VALORANT sincronizado
al beat (RGB split, flash, zoom punch, intro kinetic y outro VANTS) con música SoundCloud,
optimizar título/tags con vidIQ MCP y subirlos a YouTube Shorts, VANTS GAMES y Discord.

Uso:
  python vants_clipper.py --chequeo
  python vants_clipper.py --instant-replay --hotkey F8
  python vants_clipper.py --medal-event 1 --event-name "Ace VALORANT" --duration 30 --delay-ms 5000
  python vants_clipper.py --edit-valorant "clip.mp4" --music "musica_clips\\beat.mp3" --formato 16:9
  python vants_clipper.py --montaje-valorant "C:\\Users\\...\\Videos\\Medal\\Clips" --music "musica_clips\\beat.mp3"
  python vants_clipper.py --sync-medal
  python vants_clipper.py --soundcloud-info "https://soundcloud.com/artista/pista"
"""

from __future__ import annotations

import argparse
import threading
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

try:
    import requests
except ImportError:
    requests = None

# Windows: ningún proceso hijo (FFmpeg, sondeos, PowerShell) abre una ventana de consola.
# Así VANTS PC puede tener el Clipper funcionando en segundo plano sin ventanas negras que asusten
# al jugador. Solo afecta a programas de consola; los de ventana (Riot Client, instaladores) no cambian.
if os.name == "nt":
    _PopenOriginal = subprocess.Popen

    class _PopenSinVentana(_PopenOriginal):  # type: ignore[misc, valid-type]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            if not kwargs.get("creationflags"):
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            super().__init__(*args, **kwargs)

    subprocess.Popen = _PopenSinVentana  # type: ignore[misc]

import instant_replay
import medal_client
import soundcloud_client
import valorant_editor
import puente_vants

APP_VERSION = "1.4.0"
GITHUB_RELEASES_API = "https://api.github.com/repos/feispla/Vants-Releases/releases"

def _dir_base() -> Path:
    """Carpeta de datos del Clipper (config.json, estado.json y clips).

    - Desarrollo: la carpeta del código.
    - Compilado (PyInstaller --onefile): %LOCALAPPDATA%\\VANTSGAMES\\VANTS-Clipper, se instale
      suelto o venga incluido dentro de VANTS PC. Nunca la carpeta temporal _MEIxxxx (se borra
      al cerrar) ni la del ejecutable dentro de VANTS PC (se reemplaza en cada actualización).
    - VANTS_CLIPPER_DATA_DIR la fuerza (pruebas o instalaciones portables).
    """
    forzada = os.environ.get("VANTS_CLIPPER_DATA_DIR")
    if forzada:
        return Path(forzada)
    if getattr(sys, "frozen", False):
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(local) / "VANTSGAMES" / "VANTS-Clipper"
    return Path(__file__).resolve().parent


def integrado_en_vants_pc(ejecutable: str | None = None) -> bool:
    """True si este .exe es el Clipper incluido dentro de VANTS PC (resources\\clipper\\)."""
    if os.environ.get("VANTS_CLIPPER_INTEGRADO") == "1":
        return True
    if not getattr(sys, "frozen", False) and ejecutable is None:
        return False
    partes = [p.lower() for p in Path(ejecutable or sys.executable).resolve().parts]
    return len(partes) >= 3 and partes[-3:-1] == ["resources", "clipper"]


def _asegurar_config_inicial(base: Path) -> None:
    """Primera ejecución integrada en VANTS PC: copia el config.json por defecto embebido en el .exe."""
    destino = base / "config.json"
    if destino.exists() or not getattr(sys, "frozen", False):
        return
    origen = Path(getattr(sys, "_MEIPASS", "")) / "config.json"
    try:
        base.mkdir(parents=True, exist_ok=True)
        if origen.is_file():
            shutil.copyfile(origen, destino)
    except OSError as e:
        print(f"[VANTS Clipper] No se pudo crear config.json inicial: {e}")


BASE_DIR = _dir_base()
_asegurar_config_inicial(BASE_DIR)
CONFIG_PATH = BASE_DIR / "config.json"
ESTADO_PATH = BASE_DIR / "estado.json"
VERTICAL_DIR = BASE_DIR / "clips_verticales"
REPLAY_DIR = BASE_DIR / "clips_instant_replay"
EDITS_DIR = BASE_DIR / "clips_editados"

VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".ts", ".m4v", ".webm"}
VIDIQ_MCP_URL = "https://mcp.vidiq.com/mcp"
VANTS_INT_URL = "https://vants.cc/int"

# Solo los 2 scopes mínimos de YouTube (evita el scope completo `youtube`).
YOUTUBE_SCOPES = [
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/youtube.upload",
]

RIOT_LAUNCH_ARGS = ["--launch-product=valorant", "--launch-patchline=live"]


def version_a_tupla(ver: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", str(ver or "0"))
    return tuple(int(n) for n in nums[:4]) if nums else (0,)


def comprobar_actualizacion(cfg: dict[str, Any], auto_instalar: bool = True) -> dict[str, Any]:
    """Comprueba si existe una nueva versión en GitHub Releases y la instala en Windows si procede."""
    info: dict[str, Any] = {"actual": APP_VERSION, "ultima": APP_VERSION, "hay_update": False, "instalada": False}
    if not requests or not cfg.get("auto_update", True):
        return info
    try:
        r = requests.get(GITHUB_RELEASES_API, headers={"Accept": "application/vnd.github+json"}, timeout=8)
        if not r.ok:
            return info
        payload = r.json()
        if isinstance(payload, list):
            rel = next(
                (item for item in payload if not item.get("draft") and str(item.get("tag_name") or "").startswith("clipper-v")),
                None,
            )
            if not rel:
                return info
        else:
            rel = payload
        raw_tag = str(rel.get("tag_name") or "").strip()
        tag = re.sub(r"^(?:clipper-)?v", "", raw_tag).strip()
        if not tag:
            return info
        info["ultima"] = tag
        info["url"] = rel.get("html_url") or "https://github.com/feispla/Vants-Releases/releases"
        if version_a_tupla(tag) <= version_a_tupla(APP_VERSION):
            return info

        info["hay_update"] = True
        print(f"[Update] Nueva versión disponible: v{tag} (actual: v{APP_VERSION})")
        if not auto_instalar or os.name != "nt":
            print(f"[Update] Descarga manual: {info['url']}")
            return info

        assets = rel.get("assets") or []
        exe_asset = next((a for a in assets if str(a.get("name", "")).endswith(".exe")), None)
        sha_asset = next((a for a in assets if str(a.get("name", "")) in ("CLIPPER-SHA256SUMS.txt", "SHA256SUMS.txt")), None)
        if not exe_asset or not exe_asset.get("browser_download_url"):
            return info

        tmp_dir = Path(tempfile.gettempdir()) / "vants-clipper-update"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        exe_path = tmp_dir / str(exe_asset["name"])
        print(f"[Update] Descargando {exe_asset['name']}...")
        with requests.get(exe_asset["browser_download_url"], stream=True, timeout=60) as dl:
            dl.raise_for_status()
            with exe_path.open("wb") as f:
                for chunk in dl.iter_content(chunk_size=1024 * 256):
                    if chunk:
                        f.write(chunk)

        if sha_asset and sha_asset.get("browser_download_url"):
            sha_txt = requests.get(sha_asset["browser_download_url"], timeout=15).text
            expected = None
            for line in sha_txt.splitlines():
                if exe_asset["name"] in line:
                    expected = line.strip().split()[0].upper()
                    break
            if expected:
                actual_hash = hashlib.sha256(exe_path.read_bytes()).hexdigest().upper()
                if actual_hash != expected:
                    print("[Update] Hash SHA-256 no coincide; instalación abortada por seguridad.")
                    return info

        print("[Update] Instalando nueva versión en segundo plano...")
        subprocess.Popen(
            [str(exe_path), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        info["instalada"] = True
    except Exception as e:
        print(f"[Update] Comprobación omitida ({e})")
    return info


def cargar_config() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        raise FileNotFoundError(f"No existe {CONFIG_PATH}. Crea o restaura config.json.")
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def cargar_estado() -> dict[str, Any]:
    if not ESTADO_PATH.exists():
        return {"procesados": {}}
    try:
        return json.loads(ESTADO_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"procesados": {}}


def guardar_estado(estado: dict[str, Any]) -> None:
    ESTADO_PATH.write_text(json.dumps(estado, indent=2, ensure_ascii=False), encoding="utf-8")


def detectar_carpetas_cortex(cfg: dict[str, Any]) -> list[Path]:
    """Devuelve carpetas válidas de clips: Razer Cortex, Medal.tv, Instant Replay y carpetas extra."""
    candidatos: list[Path] = []
    vistas: set[str] = set()

    def _agregar(p: Path) -> None:
        if p.is_dir():
            clave = str(p.resolve()).lower()
            if clave not in vistas:
                vistas.add(clave)
                candidatos.append(p)

    dir_cfg = str(cfg.get("cortex_clip_dir") or "").strip()
    if dir_cfg:
        _agregar(Path(os.path.expandvars(dir_cfg)).expanduser())

    for extra in cfg.get("carpetas_extra") or []:
        s = str(extra or "").strip()
        if s:
            _agregar(Path(os.path.expandvars(s)).expanduser())

    local_app = os.environ.get("LOCALAPPDATA") or ""
    if local_app:
        patron_val = os.path.join(local_app, "Razer", "Razer Cortex", "GameClips", "*", "Videos", "VALORANT")
        for match in glob.glob(patron_val):
            _agregar(Path(match))
        raiz = Path(local_app) / "Razer" / "Razer Cortex" / "GameClips"
        if raiz.is_dir() and not candidatos:
            _agregar(raiz)

    # Medal.tv es 100% opcional: VANTS Clipper funciona de forma nativa sin Medal.
    if (cfg.get("medal") or {}).get("detectar_carpeta_local", False):
        for carpeta_medal in medal_client.detectar_carpetas_medal(cfg):
            _agregar(carpeta_medal)

    # Carpeta propia de Instant Replay (F8) si ya existe o está activada
    if REPLAY_DIR.is_dir():
        _agregar(REPLAY_DIR)

    return candidatos


# Alias semántico para las nuevas fuentes (Razer Cortex + Medal + Instant Replay + OBS/ShadowPlay)
detectar_carpetas_clips = detectar_carpetas_cortex


def localizar_riot_client(cfg: dict[str, Any]) -> Path | None:
    """Busca RiotClientServices.exe en el ordenador Windows para lanzar VALORANT."""
    val_cfg = cfg.get("valorant") or {}
    explicit = str(val_cfg.get("riot_client_path") or "").strip()
    if explicit:
        p = Path(os.path.expandvars(explicit))
        if p.is_file():
            return p

    program_data = os.environ.get("PROGRAMDATA") or r"C:\ProgramData"
    installs_json = Path(program_data) / "Riot Games" / "RiotClientInstalls.json"
    if installs_json.is_file():
        try:
            data = json.loads(installs_json.read_text(encoding="utf-8"))
            for key in ("rc_live", "rc_default", "rc_beta"):
                val = data.get(key)
                if isinstance(val, str) and Path(val).is_file():
                    return Path(val)
        except Exception:
            pass

    for drive in ("C:", "D:", "E:"):
        cand = Path(f"{drive}\\Riot Games\\Riot Client\\RiotClientServices.exe")
        if cand.is_file():
            return cand
    return None


def lanzar_valorant(cfg: dict[str, Any]) -> bool:
    riot_exe = localizar_riot_client(cfg)
    if not riot_exe:
        print("[VALORANT] No encontré RiotClientServices.exe automáticamente.")
        print("           Añade 'valorant.riot_client_path' en config.json si lo instalaste en otra ruta.")
        return False
    args = (cfg.get("valorant") or {}).get("args") or RIOT_LAUNCH_ARGS
    cmd = [str(riot_exe), *[str(a) for a in args]]
    print(f"[VALORANT] Lanzando: {' '.join(cmd)}")
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except Exception as e:
        print(f"[VALORANT] Error al lanzar Riot Client: {e}")
        return False


def esperar_archivo_estable(path: Path, checks: int = 3, intervalo: float = 1.5) -> bool:
    """Espera hasta que el grabador termine de escribir el archivo de vídeo."""
    ultimo_tam = -1
    estables = 0
    for _ in range(40):
        if not path.exists():
            return False
        tam = path.stat().st_size
        if tam > 0 and tam == ultimo_tam:
            estables += 1
            if estables >= checks:
                return True
        else:
            estables = 0
            ultimo_tam = tam
        time.sleep(intervalo)
    return ultimo_tam > 0


def tiene_pista_audio(video_path: Path) -> bool:
    """Detecta si el archivo de vídeo contiene al menos una pista de audio."""
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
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
                    str(video_path),
                ],
                capture_output=True,
                text=True,
                timeout=8,
            )
            if proc.returncode == 0:
                return bool((proc.stdout or "").strip())
        except Exception:
            pass

    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        try:
            proc = subprocess.run([ffmpeg, "-i", str(video_path)], capture_output=True, text=True, timeout=8)
            return bool(re.search(r"Stream #\d+:\d+.*Audio:", proc.stderr or ""))
        except Exception:
            pass
    return True


def construir_filtro_vertical(
    con_musica: bool = False,
    clip_tiene_audio: bool = True,
    volumen_musica: float = 0.22,
    ducking: bool = True,
) -> str:
    """Construye el filter_complex de FFmpeg para 9:16 y mezcla opcional con ducking."""
    vol = max(0.02, min(1.0, float(volumen_musica)))
    video_chain = (
        "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=20:5[bg];"
        "[0:v]scale=1080:-2:force_original_aspect_ratio=decrease[fg];"
        "[bg][fg]overlay=(W-w)/2:(H-h)/2,fps=60"
    )
    if not con_musica:
        return video_chain

    video_chain += "[vout]"
    if not clip_tiene_audio:
        audio_chain = (
            f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,"
            f"volume={vol:.3f},afade=t=in:st=0:d=0.6[aout]"
        )
        return f"{video_chain};{audio_chain}"

    if ducking:
        audio_chain = (
            "[0:a]aformat=sample_rates=48000:channel_layouts=stereo,asplit=2[game_mix][game_sc];"
            f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={vol:.3f},afade=t=in:st=0:d=0.6[bgm_raw];"
            "[bgm_raw][game_sc]sidechaincompress=threshold=0.04:ratio=6:attack=25:release=300[bgm_duck];"
            "[game_mix][bgm_duck]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,alimiter=limit=0.95[aout]"
        )
    else:
        audio_chain = (
            "[0:a]aformat=sample_rates=48000:channel_layouts=stereo[game_mix];"
            f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={vol:.3f},afade=t=in:st=0:d=0.6[bgm];"
            "[game_mix][bgm]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,alimiter=limit=0.95[aout]"
        )
    return f"{video_chain};{audio_chain}"


def convertir_vertical_9_16(
    origen: Path,
    destino: Path,
    duracion_max: int = 59,
    musica_path: Path | None = None,
    volumen_musica: float = 0.22,
    ducking: bool = True,
) -> Path:
    """Convierte el clip horizontal 16:9 a vertical 1080x1920 con música de fondo y ducking opcional."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg no está instalado en PATH. Ejecuta: winget install Gyan.FFmpeg")

    usar_musica = bool(musica_path and Path(musica_path).is_file())
    dur = str(max(5, int(duracion_max)))

    def _ejecutar(con_bgm: bool) -> subprocess.CompletedProcess[str]:
        clip_audio = tiene_pista_audio(origen) if con_bgm else True
        filtro = construir_filtro_vertical(
            con_musica=con_bgm,
            clip_tiene_audio=clip_audio,
            volumen_musica=volumen_musica,
            ducking=ducking,
        )
        cmd = [ffmpeg, "-y", "-i", str(origen)]
        if con_bgm and musica_path:
            cmd.extend(["-stream_loop", "-1", "-i", str(musica_path)])
        cmd.extend(["-t", dur, "-filter_complex", filtro])
        if con_bgm:
            cmd.extend(["-map", "[vout]", "-map", "[aout]", "-shortest"])
        cmd.extend([
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", "20",
            "-c:a", "aac",
            "-b:a", "192k",
            "-movflags", "+faststart",
            str(destino),
        ])
        return subprocess.run(cmd, capture_output=True, text=True)

    proc = _ejecutar(usar_musica)
    if proc.returncode != 0 and usar_musica:
        print(f"[SoundCloud/Audio] No se pudo mezclar {Path(musica_path).name}; reintentando sin música...")
        proc = _ejecutar(False)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg falló: {proc.stderr[-500:]}")
    return destino


def parse_mcp_sse_json(raw_text: str) -> dict[str, Any] | None:
    txt = (raw_text or "").strip()
    if not txt:
        return None
    if txt.startswith("{"):
        try:
            return json.loads(txt)
        except Exception:
            return None
    for line in reversed(txt.splitlines()):
        s = line.strip()
        if s.startswith("data:"):
            payload = s[5:].strip()
            if payload and payload != "[DONE]":
                try:
                    return json.loads(payload)
                except Exception:
                    continue
    return None


def vants_int_url(cfg: dict[str, Any]) -> str:
    return str(os.environ.get("VANTS_INT_URL") or cfg.get("vants_integraciones_url") or VANTS_INT_URL).rstrip("/")


def headers_vants_auth(cfg: dict[str, Any]) -> dict[str, str]:
    token = (os.environ.get("VANTS_API_TOKEN") or "").strip()
    if token:
        return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    clipper_secret = (os.environ.get("CLIPPER_SECRET") or "").strip()
    if clipper_secret:
        return {"x-clipper-secret": clipper_secret, "Content-Type": "application/json"}
    return {}


def consultar_cuota_vants(cfg: dict[str, Any]) -> dict[str, Any] | None:
    """Consulta el plan activo y los cupos diarios (Shorts/día + vidIQ/día) en vants-integraciones."""
    headers = headers_vants_auth(cfg)
    if not headers or not requests:
        return None
    try:
        r = requests.get(f"{vants_int_url(cfg)}/clips/cuota", headers=headers, timeout=10)
        if r.ok:
            data = r.json()
            if data.get("ok"):
                return data
    except Exception as e:
        print(f"[VANTS] No se pudo consultar tu cuota diaria ({e})")
    return None


def consumir_short_vants(cfg: dict[str, Any]) -> tuple[bool, str, dict[str, Any] | None]:
    """Valida y descuenta 1 Short automático del cupo diario del miembro.

    Si el usuario solo corre en modo propietario local sin VANTS_API_TOKEN, permite continuar.
    """
    if not (os.environ.get("VANTS_API_TOKEN") or "").strip():
        return True, "modo_local_propietario", None
    headers = headers_vants_auth(cfg)
    if not requests:
        return True, "sin_requests", None
    try:
        r = requests.post(f"{vants_int_url(cfg)}/clips/cuota/consumir-short", headers=headers, timeout=10)
        data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        if r.ok and data.get("ok"):
            return True, "ok", data.get("quota")
        err = str(data.get("error") or f"http_{r.status_code}")
        detalle = str(data.get("detalle") or "No tienes cupo de subida automática disponible hoy.")
        return False, f"{err}: {detalle}", data.get("quota")
    except Exception as e:
        return False, f"error_red: {e}", None


def optimizar_con_vidiq(titulo_base: str, juego: str, cfg: dict[str, Any]) -> dict[str, Any]:
    """Optimiza título/tags vía vants-integraciones (cuota diaria del plan) o vidIQ MCP local, con fallback SEO gratis."""
    tags_default = [juego.lower(), f"{juego.lower()} shorts", f"{juego.lower()} clips", "gaming", "esports", "vants games", "shorts"]
    plantilla_titulo = str(cfg.get("titulo_template") or "{clip} · {juego} 🔥 #VANTS")
    plantilla_desc = str(
        cfg.get("descripcion")
        or "🎮 {juego} en VANTS GAMES\n🏆 Únete a torneos y rankings: https://vants.cc\n\n#shorts #valorant #gaming #vants"
    )
    fallback = {
        "source": "local",
        "title": plantilla_titulo.format(clip=titulo_base, juego=juego)[:98],
        "description": plantilla_desc.format(clip=titulo_base, juego=juego),
        "tags": tags_default,
    }

    vidiq_cfg = cfg.get("vidiq") or {}
    if not vidiq_cfg.get("activo", True) or not requests:
        return fallback

    # 1) Preferido para miembros: proxy seguro en vants-integraciones (respeta cupo diario del plan + tope global)
    vants_headers = headers_vants_auth(cfg)
    if vants_headers:
        try:
            r = requests.post(
                f"{vants_int_url(cfg)}/clips/seo",
                headers=vants_headers,
                json={"titulo": titulo_base[:160], "juego": juego[:40], "formato": "short"},
                timeout=15,
            )
            if r.ok:
                data = r.json()
                if data.get("ok") and data.get("recommendedTitle"):
                    src = str(data.get("source") or "vants_seo")
                    reason = data.get("vidiqReason")
                    if reason:
                        print(f"[SEO] {src} ({reason})")
                    else:
                        print(f"[SEO] {src}: {data['recommendedTitle']}")
                    return {
                        "source": src,
                        "title": str(data["recommendedTitle"])[:98],
                        "description": str(data.get("description") or fallback["description"]),
                        "tags": list(data.get("tags") or tags_default),
                    }
        except Exception as e:
            print(f"[SEO] Fallback local tras fallo de vants-integraciones ({e})")

    # 2) Fallback directo para el dueño si tiene VIDIQ_MCP_TOKEN en su propio PC
    env_name = str(vidiq_cfg.get("env_token") or "VIDIQ_MCP_TOKEN")
    token = (os.environ.get(env_name) or "").strip()
    if not token:
        return fallback

    try:
        r = requests.post(
            VIDIQ_MCP_URL,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
            json={
                "jsonrpc": "2.0",
                "id": int(time.time()),
                "method": "tools/call",
                "params": {
                    "name": "vidiq_generate_titles",
                    "arguments": {
                        "title": f"{titulo_base} en {juego}"[:180],
                        "description": fallback["description"][:400],
                        "numTitles": 3,
                        "type": "short",
                        "language": "es",
                    },
                },
            },
            timeout=15,
        )
        if not r.ok:
            return fallback
        rpc = parse_mcp_sse_json(r.text)
        if not rpc or not rpc.get("result"):
            return fallback
        structured = rpc["result"].get("structuredContent")
        if not structured:
            for item in rpc["result"].get("content") or []:
                if isinstance(item, dict) and item.get("type") == "text":
                    try:
                        structured = json.loads(item["text"])
                        break
                    except Exception:
                        pass
        titles = (structured or {}).get("titles") or []
        if titles and isinstance(titles[0], dict) and titles[0].get("title"):
            best = str(titles[0]["title"]).strip()[:98]
            score = titles[0].get("score")
            print(f"[vidIQ MCP] Título optimizado (score {score}): {best}")
            return {
                "source": "vidiq_mcp",
                "title": best,
                "description": fallback["description"],
                "tags": tags_default,
            }
    except Exception as e:
        print(f"[vidIQ MCP] Fallback local ({e})")
    return fallback


def subir_youtube_short(video_path: Path, seo: dict[str, Any], cfg: dict[str, Any]) -> str | None:
    """Sube el clip vertical a YouTube Shorts con scopes mínimos youtube.readonly + youtube.upload."""
    yt_cfg = (cfg.get("plataformas") or {}).get("youtube") or {}
    if not yt_cfg.get("activo", False):
        return None

    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaFileUpload
    except ImportError:
        print("[YouTube] Instala dependencias: pip install -r requirements.txt")
        return None

    secrets_file = BASE_DIR / str(yt_cfg.get("client_secrets") or "yt_client_secret.json")
    token_file = BASE_DIR / str(yt_cfg.get("token") or "yt_token.json")
    if not secrets_file.exists():
        print(f"[YouTube] Falta {secrets_file.name}. Descarga tu OAuth Client ID (Desktop App) desde Google Cloud.")
        return None

    creds = None
    if token_file.exists():
        creds = Credentials.from_authorized_user_file(str(token_file), YOUTUBE_SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(secrets_file), YOUTUBE_SCOPES)
            creds = flow.run_local_server(port=0)
        token_file.write_text(creds.to_json(), encoding="utf-8")

    youtube = build("youtube", "v3", credentials=creds)
    body = {
        "snippet": {
            "title": seo["title"][:100],
            "description": seo["description"][:4800],
            "tags": seo.get("tags") or ["valorant", "shorts", "vants"],
            "categoryId": "20",
            "defaultLanguage": "es",
        },
        "status": {
            "privacyStatus": str(yt_cfg.get("privacidad") or "unlisted"),
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(str(video_path), chunksize=4 * 1024 * 1024, resumable=True, mimetype="video/mp4")
    req = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        status, resp = req.next_chunk()
        if status:
            print(f"[YouTube] Subiendo... {int(status.progress() * 100)}%")
    vid_id = resp.get("id")
    url = f"https://www.youtube.com/shorts/{vid_id}" if vid_id else None
    if url:
        print(f"[YouTube] Publicado: {url}")
    return url


def subir_tiktok(video_path: Path, titulo: str, cfg: dict[str, Any]) -> str | None:
    """Publica un clip vertical 9:16 en TikTok vía Content Posting API v2 (cuando la app esté aprobada y con token)."""
    tk_cfg = (cfg.get("plataformas") or {}).get("tiktok") or {}
    if not tk_cfg.get("activo", False) or not requests:
        return None
    token_file = BASE_DIR / str(tk_cfg.get("token") or "tiktok_token.json")
    if not token_file.exists():
        print("[TikTok] Pendiente de autorización/aprobación de TikTok Developers (falta tiktok_token.json).")
        return None
    try:
        tk_data = json.loads(token_file.read_text(encoding="utf-8"))
        access_token = str(tk_data.get("access_token") or "").strip()
        if not access_token:
            print("[TikTok] Token sin access_token válido.")
            return None
        file_size = video_path.stat().st_size
        init_res = requests.post(
            "https://open.tiktokapis.com/v2/post/publish/video/init/",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json; charset=UTF-8",
            },
            json={
                "post_info": {
                    "title": titulo[:150],
                    "privacy_level": str(tk_cfg.get("privacidad") or "SELF_ONLY"),
                },
                "source_info": {
                    "source": "FILE_UPLOAD",
                    "video_size": file_size,
                    "chunk_size": file_size,
                    "total_chunk_count": 1,
                },
            },
            timeout=20,
        )
        j = init_res.json() if init_res.ok else {}
        upload_url = ((j.get("data") or {}).get("upload_url")) or ""
        publish_id = ((j.get("data") or {}).get("publish_id")) or ""
        if not upload_url:
            print(f"[TikTok] No se pudo iniciar subida ({init_res.status_code}).")
            return None
        with video_path.open("rb") as fh:
            put_res = requests.put(
                upload_url,
                headers={
                    "Content-Type": "video/mp4",
                    "Content-Range": f"bytes 0-{file_size - 1}/{file_size}",
                    "Content-Length": str(file_size),
                },
                data=fh,
                timeout=120,
            )
        if put_res.ok:
            print(f"[TikTok] Clip enviado a TikTok (publish_id={publish_id}).")
            return publish_id or "tiktok_ok"
    except Exception as e:
        print(f"[TikTok] Subida omitida ({e})")
    return None


def publicar_en_vants(url_youtube: str, titulo: str, juego: str, cfg: dict[str, Any] | None = None) -> bool:
    """Opcional: registra el enlace del Short en https://vants.cc/clips si VANTS_API_TOKEN está definido."""
    token = (os.environ.get("VANTS_API_TOKEN") or "").strip()
    if not token or not requests or not url_youtube:
        return False
    slug = re.sub(r"[^a-z0-9]", "", juego.lower()) or "valorant"
    base_url = vants_int_url(cfg or {})
    try:
        r = requests.post(
            f"{base_url}/clips",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"url": url_youtube, "titulo": titulo[:100], "juego": slug, "publico": True},
            timeout=12,
        )
        if r.ok:
            print("[VANTS] Clip sincronizado en https://vants.cc/clips")
            return True
    except Exception as e:
        print(f"[VANTS] No se pudo sincronizar en vants.cc: {e}")
    return False


def notificar_vantsbot(url_youtube: str, titulo: str, juego: str, seo_source: str, cfg: dict[str, Any]) -> bool:
    """Publica el evento clip.published a través del motor Cloudflare vantsbot -> VANTS-BUS -> Discord."""
    if not requests or not url_youtube:
        return False
    bot_url = str(os.environ.get("VANTSBOT_URL") or cfg.get("vantsbot_url") or "https://bot.vants.cc").rstrip("/")
    secret = (os.environ.get("VANTS_BOT_SECRET") or os.environ.get("CLIPPER_SECRET") or str(cfg.get("clipper_secret") or "")).strip()
    if not secret:
        return False
    headers = {"Content-Type": "application/json"}
    if os.environ.get("VANTS_BOT_SECRET"):
        headers["x-vants-bot"] = secret
    else:
        headers["x-clipper-secret"] = secret
    try:
        r = requests.post(
            f"{bot_url}/banter/clipper",
            headers=headers,
            json={"title": titulo[:140], "url": url_youtube, "juego": juego, "seoSource": seo_source},
            timeout=10,
        )
        if r.ok:
            print("[vantsbot] Clip anunciado al VANTS-BUS (Discord)")
            return True
    except Exception as e:
        print(f"[vantsbot] Aviso omitido ({e})")
    return False


def huella_archivo(path: Path) -> str:
    st = path.stat()
    raw = f"{path.name}|{st.st_size}|{int(st.st_mtime)}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


_CARPETAS_GENERICAS_JUEGO = {
    "videos",
    "gameclips",
    "clips",
    "medal",
    "clips_instant_replay",
    "captures",
    "grabaciones",
}


def detectar_juego_clip(origen: Path, cfg: dict[str, Any]) -> str:
    """Infiere el juego a partir del nombre del archivo de Instant Replay o la subcarpeta."""
    m = re.match(r"^VANTS_Replay_([A-Za-z0-9]+(?:_[A-Za-z0-9]+)*)_\d{8}_\d{6}$", origen.stem)
    if m:
        return m.group(1).replace("_", " ").strip()
    parent_name = origen.parent.name.strip()
    if parent_name and parent_name.lower() not in _CARPETAS_GENERICAS_JUEGO:
        return parent_name
    return str(cfg.get("juego_default") or "VALORANT")


def marcar_clips_existentes(carpetas: list[Path], estado: dict[str, Any]) -> int:
    """Primera vez que se vigila una carpeta: sus clips ya existentes se marcan como vistos.

    Sin esto, al instalar o actualizar el Clipper se convertían a 9:16 (y se podían subir) todos
    los clips antiguos de Medal/Cortex de golpe, uno tras otro. Solo se procesan los clips nuevos.
    """
    base = estado.setdefault("carpetas_base", [])
    procesados = estado.setdefault("procesados", {})
    marcados = 0
    for carpeta in carpetas:
        clave = str(carpeta.resolve()).lower()
        if clave in base:
            continue
        for p in carpeta.rglob("*"):
            try:
                if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in VIDEO_EXTS:
                    fid = huella_archivo(p)
                    if fid not in procesados:
                        procesados[fid] = {"archivo": str(p), "omitido": "anterior_a_la_vigilancia",
                                           "fecha": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                        marcados += 1
            except OSError:
                continue
        base.append(clave)
    if marcados or len(base) != len(set(base)):
        guardar_estado(estado)
    return marcados


def _ruta_temporal(salida: Path) -> Path:
    """Nombre oculto mientras FFmpeg escribe: VANTS PC no lista ni abre un vídeo a medias."""
    return salida.with_name(f".tmp_{salida.name}")


def procesar_clip(origen: Path, cfg: dict[str, Any], estado: dict[str, Any]) -> None:
    if not esperar_archivo_estable(origen):
        return
    fid = huella_archivo(origen)
    if fid in estado.setdefault("procesados", {}):
        return

    juego = detectar_juego_clip(origen, cfg)
    titulo_limpio = re.sub(r"[_\-]+", " ", origen.stem).strip() or f"Jugada {juego}"
    print(f"\n[Clipper] Nuevo clip detectado: {origen.name} ({juego})")

    sc_cfg = cfg.get("soundcloud") or {}
    pista = soundcloud_client.seleccionar_musica_fondo(cfg, BASE_DIR, estado)
    if pista.path:
        print(f"[SoundCloud/Música] Mezclando pista de fondo: {pista.path.name} (ducking={sc_cfg.get('ducking', True)})")
    elif pista.credit_text:
        print(f"[SoundCloud] Créditos oEmbed listos: {pista.credit_text}")

    dur_max = min(59, int(cfg.get("duracion_max") or 59))
    edit_cfg = cfg.get("editor_valorant") or {}
    if edit_cfg.get("activo", False):
        fmt = str(edit_cfg.get("formato") or "9:16")
        suf = "edit_16x9" if fmt == "16:9" else "edit_9x16"
        salida = EDITS_DIR / f"{origen.stem}_{suf}.mp4"
        res_edit = valorant_editor.editar_clip_valorant(
            origen,
            _ruta_temporal(salida),
            musica_path=pista.path,
            formato=fmt,
            titulo=str(edit_cfg.get("intro_texto") or titulo_limpio),
            duracion_max=dur_max,
            cfg_edit=edit_cfg,
        )
        os.replace(_ruta_temporal(salida), salida)
        print(
            f"[Editor VALORANT] Editado ({res_edit['resolucion']}@{res_edit['fps']}fps · "
            f"{res_edit['beats_detectados']} beats FX) -> {salida.name}"
        )
    else:
        salida = VERTICAL_DIR / f"{origen.stem}_9x16.mp4"
        convertir_vertical_9_16(
            origen,
            _ruta_temporal(salida),
            duracion_max=dur_max,
            musica_path=pista.path,
            volumen_musica=float(sc_cfg.get("volumen_musica") or 0.22),
            ducking=bool(sc_cfg.get("ducking", True)),
        )
        os.replace(_ruta_temporal(salida), salida)
        print(f"[FFmpeg] Convertido a 9:16 -> {salida.name}")

    permitido, motivo_cuota, cuota_info = consumir_short_vants(cfg)
    seo = optimizar_con_vidiq(titulo_limpio, juego, cfg)
    if pista.credit_text:
        seo["description"] = soundcloud_client.adjuntar_credito_descripcion(
            seo.get("description", ""),
            pista.credit_text,
        )

    yt_url = None
    tk_id = None
    if permitido:
        yt_url = subir_youtube_short(salida, seo, cfg)
        tk_id = subir_tiktok(salida, seo["title"], cfg)
        if yt_url:
            publicar_en_vants(yt_url, seo["title"], juego, cfg)
            if not cuota_info or cuota_info.get("autoDiscord", True):
                notificar_vantsbot(yt_url, seo["title"], juego, seo["source"], cfg)
    else:
        print(f"[Cuota VANTS] Subida automática omitida ({motivo_cuota}).")
        print(f"[Cuota VANTS] Tu clip editado quedó guardado gratis en: {salida}")
        print("[Cuota VANTS] Activa o mejora tu plan en https://vants.cc/membresias")

    estado["procesados"][fid] = {
        "archivo": str(origen),
        "vertical": str(salida),
        "titulo": seo["title"],
        "seo_source": seo["source"],
        "youtube_url": yt_url,
        "tiktok_publish_id": tk_id,
        "cuota_estado": motivo_cuota,
        "musica": str(pista.path) if pista.path else None,
        "soundcloud_credito": pista.credit_text or None,
        "estilo_valorant": bool(edit_cfg.get("activo", False)),
        "fecha": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    guardar_estado(estado)


def ejecutar_chequeo(cfg: dict[str, Any]) -> int:
    print(f"=== VANTS Clipper v{APP_VERSION} · Chequeo de entorno ===")
    print(f"Python:          {sys.version.split()[0]}")
    ffmpeg_bin = shutil.which("ffmpeg")
    print(f"ffmpeg:          {ffmpeg_bin or 'NO ENCONTRADO (winget install Gyan.FFmpeg)'}")
    print(f"streamlink:      {shutil.which('streamlink') or 'opcional (pip install streamlink)'}")

    ir_cfg = cfg.get("instant_replay") or {}
    enc = instant_replay.detectar_encoder_gpu(ffmpeg_bin, str(ir_cfg.get("encoder") or "auto")) if ffmpeg_bin else "N/A"
    cap = instant_replay.detectar_captura_pantalla(ffmpeg_bin, str(ir_cfg.get("captura") or "auto")) if ffmpeg_bin else "N/A"
    hotkey_lbl = str(ir_cfg.get("hotkey") or "F8")
    dur_buf = int(ir_cfg.get("duracion_seg") or 30)
    print(f"Instant Replay:  {'ACTIVO' if ir_cfg.get('activo') else 'Listo (--instant-replay)'} · Hotkey [{hotkey_lbl}] · Buffer {dur_buf}s · Captura {cap} · Encoder {enc}")

    carpetas = detectar_carpetas_cortex(cfg)
    if carpetas:
        for c in carpetas:
            clips = [p for p in c.rglob("*") if p.is_file() and p.suffix.lower() in VIDEO_EXTS]
            print(f"Carpeta clips:   OK -> {c} ({len(clips)} clips encontrados)")
    else:
        print(f"Carpeta clips:   NO ENCONTRADA (configurado: {cfg.get('cortex_clip_dir')})")

    carpetas_medal = medal_client.detectar_carpetas_medal(cfg)
    medal_local = medal_client.verificar_medal_local()
    medal_pub = bool(medal_client.obtener_public_key_medal(cfg))
    medal_key = bool(medal_client.obtener_api_key_medal(cfg))
    print(f"Medal.tv local:  {', '.join(str(p) for p in carpetas_medal) if carpetas_medal else 'No detectada (opcional)'}")
    print(
        f"Medal AutoClip:  {'ACTIVO en localhost:12665' if medal_local['activo'] else 'No detectado en localhost:12665'} · "
        f"MEDAL_PUBLIC_KEY {'OK' if medal_pub else 'opcional (--medal-event)'}"
    )
    print(f"Medal Dev API:   {'OK (MEDAL_API_KEY activa)' if medal_key else 'Opcional (define MEDAL_API_KEY + medal.user_id)'}")

    edit_cfg = cfg.get("editor_valorant") or {}
    fuente_ed = valorant_editor.buscar_fuente_bold(str(edit_cfg.get("fuente") or ""))
    print(
        f"Editor VALORANT: {'ACTIVO automático' if edit_cfg.get('activo') else 'Listo (--edit-valorant / --montaje-valorant)'} · "
        f"Formato {edit_cfg.get('formato', '16:9')} · Fuente {Path(fuente_ed).name if fuente_ed else 'default'}"
    )

    sc_cfg = cfg.get("soundcloud") or {}
    pistas = soundcloud_client.listar_pistas_locales(cfg, BASE_DIR)
    sc_api = soundcloud_client.tiene_credenciales_api_soundcloud(cfg)
    print(
        f"SoundCloud:      {'ACTIVO' if sc_cfg.get('activo') else 'Listo (activa soundcloud.activo en config.json)'} · "
        f"oEmbed 0-key OK · {len(pistas)} pistas locales en {soundcloud_client.carpeta_musica_local(cfg, BASE_DIR).name}/ · "
        f"API OAuth 2.1 {'OK' if sc_api else 'opcional'}"
    )

    riot = localizar_riot_client(cfg)
    print(f"VALORANT (Riot): {riot or 'No detectado automáticamente'} ({' '.join(RIOT_LAUNCH_ARGS)})")
    yt_sec = BASE_DIR / str(((cfg.get("plataformas") or {}).get("youtube") or {}).get("client_secrets") or "yt_client_secret.json")
    print(f"YouTube OAuth:   {'OK (' + yt_sec.name + ')' if yt_sec.exists() else 'Falta ' + yt_sec.name}")
    print("Motor VANTS IA:  Proxy diario por membresía VANTS (con fallback SEO VANTS básico)")
    cuota = consultar_cuota_vants(cfg)
    if cuota:
        s = cuota.get("shorts") or {}
        v = cuota.get("creditosVants") or cuota.get("vidiq") or {}
        print(f"Plan VANTS hoy:  {cuota.get('label')} · Shorts {s.get('usados', 0)}/{s.get('limite', 0)} · Créditos VANTS {v.get('usados', 0)}/{v.get('limite', 0)}")
    else:
        print("Plan VANTS hoy:  Sin VANTS_API_TOKEN (define VANTS_API_TOKEN para activar tus Créditos VANTS diarios)")
    upd = comprobar_actualizacion(cfg, auto_instalar=False)
    print(f"Auto-update:     v{upd['actual']} (última en GitHub: v{upd['ultima']})")
    return 0


def vigilar_cortex(
    cfg: dict[str, Any],
    activar_replay: bool = False,
    hotkey_override: str = "",
    sincronizar_medal: bool = False,
    medal_hotkey: str = "",
) -> None:
    estado = cargar_estado()
    recorder: instant_replay.InstantReplayRecorder | None = None
    medal_hk_listener: instant_replay.WindowsHotkeyListener | None = None

    ir_cfg = dict(cfg.get("instant_replay") or {})
    if hotkey_override:
        ir_cfg["hotkey"] = hotkey_override
    # Puente con VANTS PC: estado, clips guardados y órdenes (guardar replay / detener).
    puente = puente_vants.PuenteVants(
        APP_VERSION, {"replay": REPLAY_DIR, "verticales": VERTICAL_DIR, "editados": EDITS_DIR}
    ).iniciar()
    if activar_replay or ir_cfg.get("activo", False):
        cfg_con_replay = {**cfg, "instant_replay": ir_cfg}
        REPLAY_DIR.mkdir(parents=True, exist_ok=True)
        recorder = instant_replay.InstantReplayRecorder(cfg_con_replay, REPLAY_DIR, on_clip_saved=puente.clip_guardado)
        if recorder.iniciar(registrar_hotkey=True):
            puente.replay_iniciado(recorder.hotkey, recorder.duracion_seg)

            def _guardar_desde_pc() -> None:
                clip = recorder.guardar_clip(forzar=True)
                if not clip:
                    raise RuntimeError("enfriamiento_o_buffer_vacio")
                print(f"[Instant Replay] Clip guardado desde VANTS PC -> {clip.name}")
                puente.clip_guardado(clip)

            puente.al_ordenar("guardar_replay", _guardar_desde_pc)

    detener_por_pc = threading.Event()
    puente.al_ordenar("detener", detener_por_pc.set)

    medal_cfg = cfg.get("medal") or {}
    hk_medal = str(medal_hotkey or medal_cfg.get("auto_clip_hotkey") or "").strip()
    if hk_medal and os.name == "nt":
        def _disparar_medal() -> None:
            res = medal_client.invocar_evento_medal(cfg)
            estado_txt = "OK" if res.get("ok") else res.get("errorCode")
            print(f"[Medal AutoClip {hk_medal}] {estado_txt}: {res.get('mensaje')}")

        medal_hk_listener = instant_replay.WindowsHotkeyListener(hk_medal, _disparar_medal)
        if medal_hk_listener.iniciar():
            print(f"[Medal AutoClip] Hotkey [{medal_hk_listener.etiqueta}] activa -> POST localhost:12665/api/v1/event/invoke")
        else:
            print(f"[Medal AutoClip] Aviso: {medal_hk_listener.error}")

    medal_sync_on = bool(sincronizar_medal or medal_cfg.get("sync_api_activo", False))
    medal_intervalo = max(30, int(medal_cfg.get("intervalo_sync_seg") or 180))
    ultimo_sync_medal = 0.0

    carpetas = detectar_carpetas_cortex(cfg)
    previos = marcar_clips_existentes(carpetas, estado)
    if previos:
        print(f"[VANTS Clipper] {previos} clips antiguos marcados como vistos: solo se procesarán los nuevos.")
    if not carpetas:
        print("[VANTS Clipper] No se encontró ninguna carpeta de clips todavía. Revisaré cada 5s...")
    else:
        for c in carpetas:
            print(f"[VANTS Clipper] Vigilando carpeta: {c}")

    print(f"[VANTS Clipper v{APP_VERSION}] Agente activo. Presiona Ctrl+C para detener.")
    try:
        while not detener_por_pc.is_set():
            carpetas = detectar_carpetas_cortex(cfg)
            marcar_clips_existentes(carpetas, estado)
            for carpeta in carpetas:
                for p in sorted(carpeta.rglob("*"), key=lambda x: x.stat().st_mtime if x.exists() else 0):
                    if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in VIDEO_EXTS:
                        if huella_archivo(p) not in estado.get("procesados", {}):
                            try:
                                procesar_clip(p, cfg, estado)
                            except Exception as e:
                                print(f"[Error] Procesando {p.name}: {e}")

            if medal_sync_on and (time.time() - ultimo_sync_medal) >= medal_intervalo:
                ultimo_sync_medal = time.time()
                try:
                    medal_client.sincronizar_clips_medal(
                        cfg,
                        estado,
                        publicar_vants_fn=publicar_en_vants,
                        notificar_bot_fn=notificar_vantsbot,
                        guardar_estado_fn=guardar_estado,
                    )
                except Exception as e:
                    print(f"[Medal API] Sincronización omitida ({e})")

            detener_por_pc.wait(5)
        if detener_por_pc.is_set():
            print("[VANTS Clipper] Detenido desde VANTS PC.")
    except KeyboardInterrupt:
        print("\n[VANTS Clipper] Detenido por el usuario.")
    finally:
        puente.detener()
        if medal_hk_listener:
            medal_hk_listener.detener()
        if recorder:
            recorder.detener()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="VANTS Clipper · Instant Replay (F8) + Medal Auto-Clipping + Editor VALORANT Beat-Sync + SoundCloud"
    )
    parser.add_argument("--chequeo", action="store_true", help="Verifica ffmpeg, GPU, Instant Replay, Medal local/API, Editor VALORANT y SoundCloud")
    parser.add_argument("--check-update", action="store_true", help="Comprueba e instala si hay nueva versión en GitHub Releases")
    parser.add_argument("--no-auto-update", action="store_true", help="Desactiva la comprobación automática de actualizaciones al iniciar")
    parser.add_argument("--launch-valorant", action="store_true", help="Lanza VALORANT (--launch-product=valorant --launch-patchline=live) y vigila clips")
    parser.add_argument("--instant-replay", action="store_true", help="Activa el buffer circular GPU estilo Medal con hotkey global (por defecto F8)")
    parser.add_argument("--hotkey", type=str, default="", help="Tecla para guardar Instant Replay (ej. F8, F9, Alt+F8)")
    parser.add_argument("--listar-audio", action="store_true", help="Lista dispositivos de audio DirectShow disponibles en Windows para Instant Replay")
    parser.add_argument("--medal-event", type=str, default="", help="Dispara un evento en Medal Desktop local (localhost:12665/api/v1/event/invoke) usando MEDAL_PUBLIC_KEY")
    parser.add_argument("--event-name", type=str, default="", help="Título del clip para --medal-event (máx 40 caracteres)")
    parser.add_argument("--duration", type=int, default=0, help="Duración en segundos (5-120) para --medal-event o montaje VALORANT")
    parser.add_argument("--delay-ms", type=int, default=0, help="captureDelayMs en milisegundos para --medal-event (ej. 5000 = 5s después del evento)")
    parser.add_argument("--screenshot", action="store_true", help="Con --medal-event, solicita SaveScreenshot en lugar de SaveClip")
    parser.add_argument("--medal-hotkey", type=str, default="", help="Tecla global Windows para disparar Medal Auto-Clipping local (ej. F8)")
    parser.add_argument("--sync-medal", action="store_true", help="Sincroniza ahora los últimos clips públicos desde Medal Developer API (MEDAL_API_KEY)")
    parser.add_argument("--edit-valorant", type=str, default="", help="Edita 1 clip al estilo VALORANT montage (RGB split, flash, zoom punch, intro kinetic, outro)")
    parser.add_argument("--montaje-valorant", nargs="+", default=[], help="Crea un montaje multi-clip sincronizado al beat desde uno o varios archivos/carpetas (ej. carpeta de Medal)")
    parser.add_argument("--formato", type=str, choices=["16:9", "9:16"], default="", help="Formato de salida para --edit-valorant / --montaje-valorant (16:9 o 9:16)")
    parser.add_argument("--intro-texto", type=str, default="", help="Texto kinetic palabra por palabra para la intro del edit VALORANT")
    parser.add_argument("--autor", type=str, default="", help="Handle del creador para watermark y outro (ej. @FEISS)")
    parser.add_argument("--bpm", type=float, default=0.0, help="BPM manual opcional para sincronizar beats (0 = detección automática)")
    parser.add_argument("--salida", type=str, default="", help="Ruta de archivo MP4 de salida opcional para --edit-valorant / --montaje-valorant")
    parser.add_argument("--soundcloud-info", type=str, default="", help="Consulta metadatos y crédito DMCA-safe vía SoundCloud oEmbed (sin API key)")
    parser.add_argument("--soundcloud-search", type=str, default="", help="Busca pistas descargables en SoundCloud API (requiere SOUNDCLOUD_CLIENT_ID/SECRET)")
    parser.add_argument("--test-convert", type=str, default="", help="Convierte un vídeo de prueba a 9:16 sin subirlo")
    parser.add_argument("--music", type=str, default="", help="Pista de audio local opcional para --test-convert, --edit-valorant o --montaje-valorant")
    args = parser.parse_args()

    cfg = cargar_config()
    if args.check_update:
        upd = comprobar_actualizacion(cfg, auto_instalar=True)
        print(json.dumps(upd, ensure_ascii=False))
        return 0

    if args.listar_audio:
        devs = instant_replay.listar_dispositivos_audio_dshow()
        if not devs:
            print("No se detectaron dispositivos DirectShow (solo Windows con ffmpeg instalado).")
        else:
            print("Dispositivos de audio detectados para instant_replay.audio_dispositivo / mic_dispositivo:")
            for d in devs:
                print(f"  - {d}")
        return 0

    if args.medal_event:
        res = medal_client.invocar_evento_medal(
            cfg,
            event_id=args.medal_event,
            event_name=args.event_name or None,
            duration=args.duration or None,
            capture_delay_ms=args.delay_ms if args.delay_ms else None,
            trigger_actions=["SaveScreenshot"] if args.screenshot else ["SaveClip"],
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    if args.soundcloud_info:
        meta = soundcloud_client.obtener_oembed_soundcloud(args.soundcloud_info)
        if not meta:
            print("No se pudo obtener oEmbed. Verifica que sea una URL pública válida de soundcloud.com.")
            return 1
        meta["credito"] = soundcloud_client.formatear_credito_soundcloud(meta)
        print(json.dumps(meta, indent=2, ensure_ascii=False))
        return 0

    if args.soundcloud_search:
        tracks = soundcloud_client.buscar_tracks_soundcloud(
            args.soundcloud_search,
            cfg,
            BASE_DIR,
            solo_descargables=True,
            limit=10,
        )
        print(json.dumps(tracks, indent=2, ensure_ascii=False))
        return 0

    if args.sync_medal:
        estado = cargar_estado()
        res = medal_client.sincronizar_clips_medal(
            cfg,
            estado,
            publicar_vants_fn=publicar_en_vants,
            notificar_bot_fn=notificar_vantsbot,
            guardar_estado_fn=guardar_estado,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    if args.edit_valorant:
        src = Path(args.edit_valorant).expanduser().resolve()
        if not src.is_file():
            print(f"No existe el clip: {src}")
            return 1
        edit_cfg = dict(cfg.get("editor_valorant") or {})
        if args.formato:
            edit_cfg["formato"] = args.formato
        if args.autor:
            edit_cfg["autor"] = args.autor
            edit_cfg["watermark"] = args.autor.lstrip("@")
        if args.bpm > 0:
            edit_cfg["bpm"] = args.bpm
        music_arg = Path(args.music).expanduser().resolve() if args.music else None
        if music_arg and not music_arg.is_file():
            print(f"No existe la pista de audio: {music_arg}")
            return 1
        if not music_arg:
            pista = soundcloud_client.seleccionar_musica_fondo(cfg, BASE_DIR)
            music_arg = pista.path
        fmt = str(edit_cfg.get("formato") or "16:9")
        dst = Path(args.salida).expanduser().resolve() if args.salida else (EDITS_DIR / f"{src.stem}_valorant_{fmt.replace(':', 'x')}.mp4")
        res = valorant_editor.editar_clip_valorant(
            src,
            dst,
            musica_path=music_arg,
            formato=fmt,
            titulo=args.intro_texto or str(edit_cfg.get("intro_texto") or src.stem),
            duracion_max=args.duration or int(cfg.get("duracion_max") or 35),
            cfg_edit=edit_cfg,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.montaje_valorant:
        edit_cfg = dict(cfg.get("editor_valorant") or {})
        if args.formato:
            edit_cfg["formato"] = args.formato
        if args.autor:
            edit_cfg["autor"] = args.autor
            edit_cfg["watermark"] = args.autor.lstrip("@")
        if args.bpm > 0:
            edit_cfg["bpm"] = args.bpm
        music_arg = Path(args.music).expanduser().resolve() if args.music else None
        if music_arg and not music_arg.is_file():
            print(f"No existe la pista de audio: {music_arg}")
            return 1
        if not music_arg:
            pista = soundcloud_client.seleccionar_musica_fondo(cfg, BASE_DIR)
            music_arg = pista.path
        fmt = str(edit_cfg.get("formato") or "16:9")
        ts = time.strftime("%Y%m%d_%H%M%S")
        dst = Path(args.salida).expanduser().resolve() if args.salida else (EDITS_DIR / f"VANTS_Montaje_{ts}_{fmt.replace(':', 'x')}.mp4")
        res = valorant_editor.crear_montaje_valorant(
            [Path(x) for x in args.montaje_valorant],
            dst,
            musica_path=music_arg,
            formato=fmt,
            titulo=args.intro_texto or str(edit_cfg.get("intro_texto") or "VANTS CLUTCH MODE ON"),
            duracion_objetivo=float(args.duration or edit_cfg.get("duracion_montaje_seg") or 24.0),
            cfg_edit=edit_cfg,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.chequeo:
        return ejecutar_chequeo(cfg)

    # Integrado en VANTS PC: lo actualiza el Launcher (un único instalador para los dos).
    if not args.no_auto_update and not integrado_en_vants_pc():
        upd = comprobar_actualizacion(cfg, auto_instalar=True)
        if upd.get("instalada"):
            print("[Update] Cerrando para aplicar la nueva versión...")
            return 0

    if args.test_convert:
        src = Path(args.test_convert).expanduser().resolve()
        if not src.is_file():
            print(f"No existe el archivo: {src}")
            return 1
        sc_cfg = cfg.get("soundcloud") or {}
        music_arg = Path(args.music).expanduser().resolve() if args.music else None
        if music_arg and not music_arg.is_file():
            print(f"No existe la pista de audio: {music_arg}")
            return 1
        dst = VERTICAL_DIR / f"test_{src.stem}_9x16.mp4"
        convertir_vertical_9_16(
            src,
            dst,
            duracion_max=min(59, int(cfg.get("duracion_max") or 59)),
            musica_path=music_arg,
            volumen_musica=float(sc_cfg.get("volumen_musica") or 0.22),
            ducking=bool(sc_cfg.get("ducking", True)),
        )
        print(f"OK -> {dst}")
        return 0

    if args.launch_valorant or (cfg.get("valorant") or {}).get("lanzar_con_clipper"):
        lanzar_valorant(cfg)

    vigilar_cortex(
        cfg,
        activar_replay=args.instant_replay,
        hotkey_override=args.hotkey,
        sincronizar_medal=False,
        medal_hotkey=args.medal_hotkey,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
