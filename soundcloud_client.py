"""
Integración oficial de SoundCloud para VANTS Clipper:
1. oEmbed público (`https://soundcloud.com/oembed`, 0 credenciales) para obtener
   título, autor, portada y generar créditos DMCA-safe automáticos en descripciones.
2. SoundCloud REST API opcional (OAuth 2.1 oficial 2026: `secure.soundcloud.com/oauth/token`
   con HTTP Basic Auth + `Authorization: OAuth <token>` en `api.soundcloud.com`,
   caché persistente del token y renovación con `refresh_token`).
3. Biblioteca local de música de fondo (`musica_clips/`) + descarga oficial únicamente
   de pistas donde el creador activó `downloadable: true` (ej. Creative Commons / DMCA-safe),
   guardando sidecars `.meta.json` con atribución automática.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import random
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse
from urllib.request import Request as UrlRequest, urlopen

try:
    import requests
except ImportError:
    requests = None

SOUNDCLOUD_OEMBED_URL = "https://soundcloud.com/oembed"
SOUNDCLOUD_TOKEN_URL = "https://secure.soundcloud.com/oauth/token"
SOUNDCLOUD_API_BASE = "https://api.soundcloud.com"

ALLOWED_SOUNDCLOUD_HOSTS = {
    "soundcloud.com",
    "www.soundcloud.com",
    "m.soundcloud.com",
    "on.soundcloud.com",
}

ALLOWED_DOWNLOAD_HOST_SUFFIXES = (
    "soundcloud.com",
    "sndcdn.com",
)

AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}


@dataclass
class BackgroundTrack:
    path: Path | None
    meta: dict[str, Any] | None
    credit_text: str


def es_url_soundcloud(url: str) -> bool:
    """Valida que la URL pertenezca estrictamente a dominios oficiales de SoundCloud."""
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        parsed = urlparse(raw)
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    return host in ALLOWED_SOUNDCLOUD_HOSTS


def _es_url_descarga_segura(url: str) -> bool:
    try:
        parsed = urlparse(str(url or "").strip())
    except Exception:
        return False
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    return any(host == s or host.endswith(f".{s}") for s in ALLOWED_DOWNLOAD_HOST_SUFFIXES)


def _normalizar_url_https(url: str | None) -> str:
    s = str(url or "").strip()
    if s.startswith("//"):
        return "https:" + s
    return s


def obtener_oembed_soundcloud(url: str, timeout: int = 12) -> dict[str, Any] | None:
    """Consulta el endpoint público SoundCloud oEmbed (sin API key)."""
    if not es_url_soundcloud(url):
        return None
    try:
        if requests:
            resp = requests.get(
                SOUNDCLOUD_OEMBED_URL,
                params={"format": "json", "url": url.strip()},
                headers={"Accept": "application/json"},
                timeout=timeout,
            )
            if not resp.ok:
                return None
            data = resp.json()
        else:
            qs = urlencode({"format": "json", "url": url.strip()})
            req = UrlRequest(
                f"{SOUNDCLOUD_OEMBED_URL}?{qs}",
                headers={"Accept": "application/json", "User-Agent": "VANTS-Clipper/1.2"},
            )
            with urlopen(req, timeout=timeout) as resp:
                if getattr(resp, "status", 200) >= 400:
                    return None
                data = json.loads(resp.read().decode("utf-8"))
        if not isinstance(data, dict):
            return None
        return {
            "url": url.strip(),
            "title": str(data.get("title") or "").strip(),
            "author_name": str(data.get("author_name") or "").strip(),
            "author_url": _normalizar_url_https(data.get("author_url")),
            "thumbnail_url": _normalizar_url_https(data.get("thumbnail_url")),
            "html": str(data.get("html") or ""),
            "description": str(data.get("description") or "").strip(),
            "provider_name": str(data.get("provider_name") or "SoundCloud"),
        }
    except Exception as e:
        print(f"[SoundCloud] oEmbed no disponible para {url}: {e}")
        return None


def formatear_credito_soundcloud(meta: dict[str, Any] | None) -> str:
    """Genera una línea de atribución DMCA-safe para YouTube Shorts, VANTS y Discord."""
    if not meta:
        return ""
    title = str(meta.get("title") or "").strip()
    author = str(meta.get("author_name") or "").strip()
    url = str(meta.get("url") or meta.get("permalink_url") or "").strip()
    lic = str(meta.get("license") or "").strip()

    if not title and not url:
        return ""

    # SoundCloud oEmbed suele devolver "Track by Artist"; evitamos duplicar el autor
    cuerpo = title or "Pista de SoundCloud"
    if author and author.lower() not in cuerpo.lower():
        cuerpo = f"{cuerpo} — {author}"

    partes = [f"🎵 Música: {cuerpo}"]
    if url:
        partes.append(f"({url})")
    if lic and lic.lower() not in ("all-rights-reserved", "unknown"):
        partes.append(f"[{lic}]")
    return " ".join(partes)


def adjuntar_credito_descripcion(descripcion: str, credito: str) -> str:
    """Añade el crédito musical a la descripción del clip sin duplicarlo."""
    desc = str(descripcion or "").rstrip()
    cred = str(credito or "").strip()
    if not cred:
        return desc
    if cred in desc:
        return desc
    return f"{desc}\n{cred}" if desc else cred


def _token_cache_path(cfg: dict[str, Any], base_dir: Path) -> Path:
    sc_cfg = cfg.get("soundcloud") or {}
    nombre = str(sc_cfg.get("token_cache") or "soundcloud_token.json").strip() or "soundcloud_token.json"
    p = Path(nombre)
    return p if p.is_absolute() else (base_dir / p)


def _credenciales_api_soundcloud(cfg: dict[str, Any]) -> tuple[str, str, str]:
    sc_cfg = cfg.get("soundcloud") or {}
    env_id = str(sc_cfg.get("env_client_id") or "SOUNDCLOUD_CLIENT_ID").strip()
    env_secret = str(sc_cfg.get("env_client_secret") or "SOUNDCLOUD_CLIENT_SECRET").strip()
    env_token = str(sc_cfg.get("env_access_token") or "SOUNDCLOUD_ACCESS_TOKEN").strip()
    return (
        (os.environ.get(env_id) or "").strip(),
        (os.environ.get(env_secret) or "").strip(),
        (os.environ.get(env_token) or "").strip(),
    )


def tiene_credenciales_api_soundcloud(cfg: dict[str, Any]) -> bool:
    cid, csec, direct = _credenciales_api_soundcloud(cfg)
    return bool(direct or (cid and csec))


def _guardar_token_cache(path: Path, data: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass


def obtener_token_soundcloud(cfg: dict[str, Any], base_dir: Path, forzar_renovacion: bool = False) -> str | None:
    """Obtiene un token OAuth 2.1 de SoundCloud usando caché + refresh_token + HTTP Basic."""
    if not requests:
        return None
    client_id, client_secret, direct_token = _credenciales_api_soundcloud(cfg)
    if direct_token:
        return direct_token
    if not client_id or not client_secret:
        return None

    cache_path = _token_cache_path(cfg, base_dir)
    cached: dict[str, Any] = {}
    if cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            cached = {}

    ahora = time.time()
    if not forzar_renovacion and cached.get("access_token") and float(cached.get("expires_at") or 0) > ahora + 120:
        return str(cached["access_token"])

    # 1) Preferir refresh_token (de un solo uso) para respetar el límite estricto de client_credentials
    refresh_tok = str(cached.get("refresh_token") or "").strip()
    if refresh_tok:
        try:
            r = requests.post(
                SOUNDCLOUD_TOKEN_URL,
                headers={
                    "Accept": "application/json; charset=utf-8",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                data={
                    "grant_type": "refresh_token",
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "refresh_token": refresh_tok,
                },
                timeout=15,
            )
            if r.ok:
                tok = r.json()
                if tok.get("access_token"):
                    expires_in = int(tok.get("expires_in") or 3600)
                    nuevo = {
                        "access_token": tok["access_token"],
                        "refresh_token": tok.get("refresh_token") or "",
                        "expires_at": ahora + max(300, expires_in),
                    }
                    _guardar_token_cache(cache_path, nuevo)
                    return str(nuevo["access_token"])
        except Exception:
            pass

    # 2) Client Credentials OAuth 2.1 con HTTP Basic Auth obligatorio en SoundCloud
    basic = base64.b64encode(f"{client_id}:{client_secret}".encode("utf-8")).decode("ascii")
    resp = requests.post(
        SOUNDCLOUD_TOKEN_URL,
        headers={
            "Accept": "application/json; charset=utf-8",
            "Content-Type": "application/x-www-form-urlencoded",
            "Authorization": f"Basic {basic}",
        },
        data={"grant_type": "client_credentials"},
        timeout=15,
    )
    if resp.status_code == 429:
        raise RuntimeError("SoundCloud OAuth alcanzó el límite de solicitudes (HTTP 429). Reintenta más tarde.")
    if not resp.ok:
        raise RuntimeError(f"SoundCloud OAuth falló (HTTP {resp.status_code}): {resp.text[:200]}")

    tok = resp.json()
    access = str(tok.get("access_token") or "").strip()
    if not access:
        return None
    expires_in = int(tok.get("expires_in") or 3600)
    nuevo = {
        "access_token": access,
        "refresh_token": str(tok.get("refresh_token") or ""),
        "expires_at": ahora + max(300, expires_in),
    }
    _guardar_token_cache(cache_path, nuevo)
    return access


def _api_get_soundcloud(
    path_or_url: str,
    cfg: dict[str, Any],
    base_dir: Path,
    params: dict[str, Any] | None = None,
) -> Any:
    if not requests:
        raise RuntimeError("Falta el paquete 'requests'.")
    token = obtener_token_soundcloud(cfg, base_dir)
    if not token:
        raise RuntimeError(
            "Faltan credenciales de SoundCloud API (define SOUNDCLOUD_CLIENT_ID y SOUNDCLOUD_CLIENT_SECRET)."
        )
    url = path_or_url if path_or_url.startswith("https://") else f"{SOUNDCLOUD_API_BASE}{path_or_url}"

    for intento in range(2):
        resp = requests.get(
            url,
            headers={"Authorization": f"OAuth {token}", "Accept": "application/json; charset=utf-8"},
            params=params,
            timeout=15,
        )
        if resp.status_code == 401 and intento == 0:
            token = obtener_token_soundcloud(cfg, base_dir, forzar_renovacion=True)
            if not token:
                break
            continue
        if resp.status_code == 429:
            raise RuntimeError("SoundCloud API devolvió HTTP 429 (rate limit).")
        if not resp.ok:
            raise RuntimeError(f"SoundCloud API HTTP {resp.status_code}: {resp.text[:200]}")
        return resp.json()
    raise RuntimeError("No se pudo autenticar contra SoundCloud API (HTTP 401).")


def normalizar_track_api(item: dict[str, Any]) -> dict[str, Any]:
    user = item.get("user") if isinstance(item.get("user"), dict) else {}
    return {
        "id": str(item.get("id") or item.get("urn") or ""),
        "title": str(item.get("title") or "").strip(),
        "author_name": str(user.get("username") or item.get("metadata_artist") or "").strip(),
        "author_url": _normalizar_url_https(user.get("permalink_url")),
        "url": _normalizar_url_https(item.get("permalink_url")),
        "permalink_url": _normalizar_url_https(item.get("permalink_url")),
        "duration_ms": int(item.get("duration") or 0),
        "bpm": item.get("bpm"),
        "genre": str(item.get("genre") or "").strip(),
        "license": str(item.get("license") or "").strip(),
        "downloadable": bool(item.get("downloadable", False)),
        "download_url": _normalizar_url_https(item.get("download_url")),
        "access": str(item.get("access") or "playable"),
        "thumbnail_url": _normalizar_url_https(item.get("artwork_url") or user.get("avatar_url")),
    }


def buscar_tracks_soundcloud(
    query: str,
    cfg: dict[str, Any],
    base_dir: Path,
    solo_descargables: bool = True,
    licencia: str = "",
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Busca pistas públicas en `https://api.soundcloud.com/tracks` (requiere credenciales API)."""
    params: dict[str, Any] = {
        "q": str(query or "").strip(),
        "limit": max(1, min(50, int(limit or 10))),
        "linked_partitioning": "true",
    }
    if licencia:
        params["license"] = licencia.strip()

    data = _api_get_soundcloud("/tracks", cfg, base_dir, params=params)
    raw_items = data.get("collection") if isinstance(data, dict) else data
    if not isinstance(raw_items, list):
        return []

    resultados: list[dict[str, Any]] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        track = normalizar_track_api(raw)
        if track["access"] == "blocked":
            continue
        if solo_descargables and not (track["downloadable"] and track["download_url"]):
            continue
        resultados.append(track)
    return resultados


def resolver_track_soundcloud(url: str, cfg: dict[str, Any], base_dir: Path) -> dict[str, Any] | None:
    """Resuelve una URL pública de SoundCloud en la API para conocer licencia y si es descargable."""
    if not es_url_soundcloud(url):
        return None
    data = _api_get_soundcloud("/resolve", cfg, base_dir, params={"url": url.strip()})
    if not isinstance(data, dict):
        return None
    if data.get("kind") == "track" or data.get("permalink_url"):
        return normalizar_track_api(data)
    return None


def _meta_sidecar_path(audio_path: Path) -> Path:
    return audio_path.with_suffix(".meta.json")


def leer_meta_pista(audio_path: Path) -> dict[str, Any] | None:
    """Lee el archivo `.meta.json` adjunto a una pista local si existe."""
    sidecar = _meta_sidecar_path(audio_path)
    if not sidecar.is_file():
        return None
    try:
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def descargar_track_descargable_soundcloud(
    track: dict[str, Any],
    destino_dir: Path,
    cfg: dict[str, Any],
    base_dir: Path,
) -> Path | None:
    """Descarga una pista ÚNICAMENTE si el creador habilitó `downloadable: true` en SoundCloud."""
    if not requests:
        return None
    if not track.get("downloadable") or not track.get("download_url"):
        return None
    dl_url = str(track["download_url"])
    if not _es_url_descarga_segura(dl_url):
        return None

    token = obtener_token_soundcloud(cfg, base_dir)
    if not token:
        return None

    destino_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", str(track.get("title") or "track")).strip("_")[:48] or "track"
    tid = re.sub(r"[^a-zA-Z0-9]+", "", str(track.get("id") or ""))[:16] or hashlib.sha1(dl_url.encode()).hexdigest()[:10]

    # Si ya existe en caché local con cualquier extensión de audio soportada, reutilízala
    for ext in AUDIO_EXTS:
        existente = destino_dir / f"{slug}_{tid}{ext}"
        if existente.is_file() and existente.stat().st_size > 0:
            return existente

    resp = requests.get(
        dl_url,
        headers={"Authorization": f"OAuth {token}"},
        stream=True,
        timeout=30,
        allow_redirects=True,
    )
    if not resp.ok:
        return None

    ctype = (resp.headers.get("content-type") or "").lower()
    ext = ".mp3"
    if "wav" in ctype:
        ext = ".wav"
    elif "ogg" in ctype:
        ext = ".ogg"
    elif "flac" in ctype:
        ext = ".flac"
    elif "mp4" in ctype or "m4a" in ctype or "aac" in ctype:
        ext = ".m4a"

    out_path = destino_dir / f"{slug}_{tid}{ext}"
    tmp_path = out_path.with_suffix(ext + ".part")
    try:
        with tmp_path.open("wb") as f:
            for chunk in resp.iter_content(chunk_size=65536):
                if chunk:
                    f.write(chunk)
        if tmp_path.stat().st_size == 0:
            tmp_path.unlink(missing_ok=True)
            return None
        tmp_path.replace(out_path)
        _meta_sidecar_path(out_path).write_text(
            json.dumps(track, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        return out_path
    finally:
        tmp_path.unlink(missing_ok=True)


def carpeta_musica_local(cfg: dict[str, Any], base_dir: Path) -> Path:
    sc_cfg = cfg.get("soundcloud") or {}
    raw = str(sc_cfg.get("carpeta_musica") or "musica_clips").strip() or "musica_clips"
    p = Path(os.path.expandvars(raw)).expanduser()
    return p if p.is_absolute() else (base_dir / p)


def listar_pistas_locales(cfg: dict[str, Any], base_dir: Path) -> list[Path]:
    carpeta = carpeta_musica_local(cfg, base_dir)
    if not carpeta.is_dir():
        return []
    return sorted(
        p for p in carpeta.rglob("*") if p.is_file() and p.suffix.lower() in AUDIO_EXTS and not p.name.startswith(".")
    )


def seleccionar_musica_fondo(
    cfg: dict[str, Any],
    base_dir: Path,
    estado: dict[str, Any] | None = None,
) -> BackgroundTrack:
    """Selecciona la pista de música de fondo + metadatos/créditos de SoundCloud para un clip 9:16."""
    sc_cfg = cfg.get("soundcloud") or {}
    if not sc_cfg.get("activo", False):
        return BackgroundTrack(path=None, meta=None, credit_text="")

    track_url = str(sc_cfg.get("track_url") or "").strip()
    meta_oembed: dict[str, Any] | None = None
    if track_url and es_url_soundcloud(track_url):
        meta_oembed = obtener_oembed_soundcloud(track_url)

    # 1) Archivo local explícito
    archivo_local = str(sc_cfg.get("archivo_local") or "").strip()
    if archivo_local:
        p = Path(os.path.expandvars(archivo_local)).expanduser()
        if not p.is_absolute():
            p = base_dir / p
        if p.is_file():
            meta = leer_meta_pista(p) or meta_oembed
            return BackgroundTrack(path=p, meta=meta, credit_text=formatear_credito_soundcloud(meta))

    # 2) Si hay track_url y credenciales API de SoundCloud, intentar descarga oficial si es descargable
    if track_url and es_url_soundcloud(track_url) and tiene_credenciales_api_soundcloud(cfg):
        try:
            resuelto = resolver_track_soundcloud(track_url, cfg, base_dir)
            if resuelto and resuelto.get("downloadable"):
                sc_cache = carpeta_musica_local(cfg, base_dir) / "soundcloud"
                descargado = descargar_track_descargable_soundcloud(resuelto, sc_cache, cfg, base_dir)
                if descargado:
                    return BackgroundTrack(
                        path=descargado,
                        meta=resuelto,
                        credit_text=formatear_credito_soundcloud(resuelto),
                    )
            elif resuelto:
                meta_oembed = {**(meta_oembed or {}), **resuelto}
        except Exception as e:
            print(f"[SoundCloud] API opcional omitida ({e}); usando oEmbed/biblioteca local.")

    # 3) Biblioteca local `musica_clips/` (aleatorio o rotativo)
    pistas = listar_pistas_locales(cfg, base_dir)
    if pistas:
        modo = str(sc_cfg.get("modo") or "rotativo").strip().lower()
        if modo == "aleatorio":
            elegida = random.choice(pistas)
        else:
            idx = int((estado or {}).get("musica_idx") or 0) % len(pistas)
            elegida = pistas[idx]
            if estado is not None:
                estado["musica_idx"] = (idx + 1) % len(pistas)

        meta = leer_meta_pista(elegida) or meta_oembed
        credito = formatear_credito_soundcloud(meta)
        return BackgroundTrack(path=elegida, meta=meta, credit_text=credito)

    # 4) Sin archivo de audio local, pero devolvemos los créditos oEmbed si hay `track_url`
    return BackgroundTrack(
        path=None,
        meta=meta_oembed,
        credit_text=formatear_credito_soundcloud(meta_oembed),
    )
