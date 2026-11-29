"""
Integración de Medal.tv para VANTS Clipper:
1. Autodetección de la carpeta local de clips de Medal (leyendo settings.json de Medal
   y rutas predeterminadas en Windows).
2. Cliente oficial de Medal.tv Developer API (`https://developers.medal.tv/v1/latest`)
   usando la variable de entorno `MEDAL_API_KEY` (sin secretos en Git).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable

try:
    import requests
except ImportError:
    requests = None

MEDAL_API_BASE = "https://developers.medal.tv"

# Claves frecuentes donde Medal guarda la ruta de clips en su settings.json local
_MEDAL_SETTINGS_KEYS = {
    "clipsfolder",
    "clipfolder",
    "savelocation",
    "recfolder",
    "capturefolder",
    "videosfolder",
    "storagepath",
}


def _buscar_rutas_en_json(obj: Any, resultados: list[str], profundidad: int = 0) -> None:
    if profundidad > 5:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).lower()
            if kl in _MEDAL_SETTINGS_KEYS and isinstance(v, str) and v.strip():
                resultados.append(v.strip())
            elif isinstance(v, (dict, list)):
                _buscar_rutas_en_json(v, resultados, profundidad + 1)
    elif isinstance(obj, list):
        for item in obj[:50]:
            _buscar_rutas_en_json(item, resultados, profundidad + 1)


def detectar_carpetas_medal(cfg: dict[str, Any]) -> list[Path]:
    """Detecta carpetas locales donde Medal.tv guarda sus clips en Windows."""
    medal_cfg = cfg.get("medal") or {}
    if medal_cfg.get("detectar_carpeta_local", True) is False:
        return []

    candidatos_raw: list[str] = []

    carpeta_cfg = str(medal_cfg.get("carpeta_local") or "").strip()
    if carpeta_cfg:
        candidatos_raw.append(carpeta_cfg)

    # 1) Leer settings.json oficial de Medal si existe en el equipo
    for env_base in ("LOCALAPPDATA", "APPDATA"):
        base = (os.environ.get(env_base) or "").strip()
        if not base:
            continue
        for rel in (
            Path("Medal") / "store" / "settings.json",
            Path("Medal") / "settings.json",
        ):
            settings_path = Path(base) / rel
            if settings_path.is_file():
                try:
                    data = json.loads(settings_path.read_text(encoding="utf-8", errors="ignore"))
                    _buscar_rutas_en_json(data, candidatos_raw)
                except Exception:
                    pass

    # 2) Rutas predeterminadas de Medal en Windows
    user_profile = (os.environ.get("USERPROFILE") or "").strip()
    if user_profile:
        candidatos_raw.extend([
            os.path.join(user_profile, "Videos", "Medal", "Clips"),
            os.path.join(user_profile, "Videos", "Medal"),
        ])
    if os.name == "nt":
        candidatos_raw.append(r"C:\Medal\Clips")

    encontradas: list[Path] = []
    vistas: set[str] = set()
    for raw in candidatos_raw:
        p = Path(os.path.expandvars(raw)).expanduser()
        if p.is_dir():
            clave = str(p.resolve()).lower()
            if clave not in vistas:
                vistas.add(clave)
                encontradas.append(p)
    return encontradas


def obtener_api_key_medal(cfg: dict[str, Any]) -> str:
    medal_cfg = cfg.get("medal") or {}
    env_name = str(medal_cfg.get("env_api_key") or "MEDAL_API_KEY").strip() or "MEDAL_API_KEY"
    return (os.environ.get(env_name) or "").strip()


def normalizar_clip_medal(item: dict[str, Any], juego_default: str = "VALORANT") -> dict[str, Any]:
    """Normaliza un `contentObject` de Medal API (`/v1/latest`) a un diccionario limpio."""
    content_id = str(item.get("contentId") or "").strip()
    titulo = str(item.get("contentTitle") or "").strip() or f"Clip Medal {content_id[:8]}"
    direct_url = str(item.get("directClipUrl") or "").strip()
    if not direct_url and content_id:
        direct_url = f"https://medal.tv/clips/{content_id}"
    duracion = int(item.get("videoLengthSeconds") or 0)
    category_id = str(item.get("categoryId") or "").strip()
    return {
        "content_id": content_id,
        "title": titulo,
        "url": direct_url,
        "embed_html": str(item.get("embedIframeCode") or ""),
        "duration_seconds": duracion,
        "created_ts": item.get("createdTimestamp"),
        "category_id": category_id,
        "views": int(item.get("contentViews") or 0),
        "likes": int(item.get("contentLikes") or 0),
        "juego": str(item.get("categoryName") or juego_default),
    }


def obtener_clips_medal(
    cfg: dict[str, Any],
    user_id: str | None = None,
    category_id: str | None = None,
    limit: int = 10,
    solo_video: bool = True,
) -> list[dict[str, Any]]:
    """Consulta `GET https://developers.medal.tv/v1/latest` con la clave `MEDAL_API_KEY`."""
    if not requests:
        raise RuntimeError("Falta el paquete 'requests'. Ejecuta: pip install -r requirements.txt")

    api_key = obtener_api_key_medal(cfg)
    if not api_key:
        return []

    medal_cfg = cfg.get("medal") or {}
    uid = str(user_id if user_id is not None else (medal_cfg.get("user_id") or "")).strip()
    cid = str(category_id if category_id is not None else (medal_cfg.get("category_id") or "")).strip()
    lim = max(1, min(100, int(limit or medal_cfg.get("limit") or 10)))

    if uid and not uid.isdigit():
        print(
            f"[Medal API] Aviso: 'user_id' ({uid}) no es numérico. "
            "La API oficial de Medal requiere el ID numérico del usuario, no el @username."
        )

    params: dict[str, Any] = {"limit": lim}
    if uid:
        params["userId"] = uid
    if cid:
        params["categoryId"] = cid

    resp = requests.get(
        f"{MEDAL_API_BASE}/v1/latest",
        headers={"Authorization": api_key, "Accept": "application/json"},
        params=params,
        timeout=15,
    )
    if resp.status_code in (401, 403):
        raise RuntimeError(f"Medal API rechazó la clave MEDAL_API_KEY (HTTP {resp.status_code}).")
    if not resp.ok:
        raise RuntimeError(f"Medal API respondió HTTP {resp.status_code}: {resp.text[:200]}")

    payload = resp.json() if resp.content else {}
    objetos = payload.get("contentObjects") or []
    juego_def = str(cfg.get("juego_default") or "VALORANT")
    clips: list[dict[str, Any]] = []
    for raw in objetos:
        if not isinstance(raw, dict):
            continue
        clip = normalizar_clip_medal(raw, juego_default=juego_def)
        if not clip["content_id"] or not clip["url"]:
            continue
        if solo_video and clip["duration_seconds"] <= 0:
            continue
        clips.append(clip)
    return clips


def obtener_categorias_medal(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Consulta las categorías/juegos disponibles en Medal Developer API (`/v1/categories`)."""
    if not requests:
        return []
    api_key = obtener_api_key_medal(cfg)
    if not api_key:
        return []
    resp = requests.get(
        f"{MEDAL_API_BASE}/v1/categories",
        headers={"Authorization": api_key, "Accept": "application/json"},
        timeout=15,
    )
    if not resp.ok:
        return []
    data = resp.json() if resp.content else []
    return data if isinstance(data, list) else []


def sincronizar_clips_medal(
    cfg: dict[str, Any],
    estado: dict[str, Any],
    publicar_vants_fn: Callable[[str, str, str, dict[str, Any]], bool] | None = None,
    notificar_bot_fn: Callable[[str, str, str, str, dict[str, Any]], bool] | None = None,
    guardar_estado_fn: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Sincroniza clips públicos nuevos de Medal API hacia VANTS (`vants.cc/clips`) y Discord."""
    api_key = obtener_api_key_medal(cfg)
    if not api_key:
        return {"ok": False, "motivo": "sin_api_key", "nuevos": 0, "clips": []}

    clips = obtener_clips_medal(cfg)
    procesados = estado.setdefault("medal_procesados", {})
    nuevos: list[dict[str, Any]] = []

    for clip in clips:
        cid = clip["content_id"]
        if cid in procesados:
            continue

        publicado_vants = False
        avisado_discord = False
        if publicar_vants_fn:
            publicado_vants = bool(publicar_vants_fn(clip["url"], clip["title"], clip["juego"], cfg))
        if notificar_bot_fn:
            avisado_discord = bool(
                notificar_bot_fn(clip["url"], clip["title"], clip["juego"], "medal_api", cfg)
            )

        procesados[cid] = {
            "title": clip["title"],
            "url": clip["url"],
            "juego": clip["juego"],
            "duration_seconds": clip["duration_seconds"],
            "publicado_vants": publicado_vants,
            "avisado_discord": avisado_discord,
        }
        nuevos.append(clip)
        print(f"[Medal API] Sincronizado: {clip['title']} -> {clip['url']}")

    if nuevos and guardar_estado_fn:
        guardar_estado_fn(estado)

    return {"ok": True, "motivo": "ok", "total": len(clips), "nuevos": len(nuevos), "clips": nuevos}
