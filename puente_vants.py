"""Puente local entre VANTS Clipper y VANTS PC (Launcher).

Los dos programas son procesos distintos (Python y Electron). Se comunican por
archivos en una carpeta compartida del usuario, sin red ni puertos abiertos:

    %LOCALAPPDATA%\\VANTSGAMES\\puente\\
        clipper.json    estado del Clipper (lo escribe el Clipper; latido cada pocos segundos)
        eventos.jsonl   eventos del Clipper (clip guardado, inicio, cierre); últimos 200
        ordenes\\*.json  órdenes de VANTS PC al Clipper (guardar_replay, detener)

Contrato de clipper.json (versión 1):
    {"version_puente": 1, "app": "VANTS Clipper", "version": "1.3.2", "pid": 1234,
     "activo": true, "latido": 1733000000.0,
     "instant_replay": {"activo": true, "hotkey": "F8", "duracion_seg": 30},
     "carpetas": {"replay": "...", "verticales": "...", "editados": "..."},
     "ultimo_clip": {"ruta": "...", "nombre": "...", "fecha": 1733000000.0} | null}

VANTS PC considera al Clipper vivo si `activo` es true y el latido tiene menos de 20 s.
Las órdenes se procesan una vez y se borran; las que tienen más de 60 s se descartan.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

VERSION_PUENTE = 1
LATIDO_SEG = 5.0
ORDEN_CADUCA_SEG = 60.0
# Las órdenes se revisan cada 100 ms: "saca clip" por voz desde VANTS PC se cumple en < 1 s.
SONDEO_ORDENES_SEG = 0.1
MAX_EVENTOS = 200
ORDENES_VALIDAS = {"guardar_replay", "detener"}


def carpeta_puente(base: str | os.PathLike[str] | None = None) -> Path:
    """Carpeta compartida del puente (se puede forzar con VANTS_PUENTE_DIR para pruebas)."""
    if base:
        return Path(base)
    forzada = os.environ.get("VANTS_PUENTE_DIR")
    if forzada:
        return Path(forzada)
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local) / "VANTSGAMES" / "puente"


def _escribir_atomico(ruta: Path, datos: dict[str, Any]) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    tmp = ruta.with_suffix(ruta.suffix + ".tmp")
    tmp.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, ruta)  # atómico: VANTS PC nunca lee un JSON a medias


class PuenteVants:
    """Publica el estado del Clipper y atiende órdenes de VANTS PC."""

    def __init__(
        self,
        version_app: str,
        carpetas: dict[str, Path],
        base: str | os.PathLike[str] | None = None,
        reloj: Callable[[], float] = time.time,
    ) -> None:
        self.dir = carpeta_puente(base)
        self.version_app = version_app
        self.carpetas = {k: str(v) for k, v in carpetas.items()}
        self.reloj = reloj
        self.replay: dict[str, Any] = {"activo": False, "hotkey": None, "duracion_seg": None}
        self.ultimo_clip: dict[str, Any] | None = None
        self.manejadores: dict[str, Callable[[], Any]] = {}
        self._lock = threading.Lock()
        self._parar = threading.Event()
        self._hilo: threading.Thread | None = None

    # ------------------------------------------------------------ estado
    @property
    def ruta_estado(self) -> Path:
        return self.dir / "clipper.json"

    @property
    def ruta_eventos(self) -> Path:
        return self.dir / "eventos.jsonl"

    @property
    def dir_ordenes(self) -> Path:
        return self.dir / "ordenes"

    def estado(self, activo: bool = True) -> dict[str, Any]:
        return {
            "version_puente": VERSION_PUENTE,
            "app": "VANTS Clipper",
            "version": self.version_app,
            "pid": os.getpid(),
            "activo": activo,
            "latido": self.reloj(),
            "instant_replay": dict(self.replay),
            "carpetas": dict(self.carpetas),
            "ultimo_clip": self.ultimo_clip,
            "ordenes": sorted(ORDENES_VALIDAS),
        }

    def publicar(self, activo: bool = True) -> None:
        with self._lock:
            try:
                _escribir_atomico(self.ruta_estado, self.estado(activo))
            except OSError as e:  # el puente nunca debe tumbar el Clipper
                print(f"[Puente VANTS PC] No se pudo escribir el estado: {e}")

    def evento(self, tipo: str, **datos: Any) -> None:
        linea = json.dumps({"tipo": tipo, "fecha": self.reloj(), **datos}, ensure_ascii=False)
        with self._lock:
            try:
                self.dir.mkdir(parents=True, exist_ok=True)
                lineas: list[str] = []
                if self.ruta_eventos.exists():
                    lineas = self.ruta_eventos.read_text(encoding="utf-8").splitlines()[-(MAX_EVENTOS - 1):]
                lineas.append(linea)
                tmp = self.ruta_eventos.with_suffix(".jsonl.tmp")
                tmp.write_text("\n".join(lineas) + "\n", encoding="utf-8")
                os.replace(tmp, self.ruta_eventos)
            except OSError as e:
                print(f"[Puente VANTS PC] No se pudo registrar el evento: {e}")

    # ------------------------------------------------------------ integración
    def replay_iniciado(self, hotkey: str, duracion_seg: int | float | None) -> None:
        self.replay = {"activo": True, "hotkey": hotkey, "duracion_seg": duracion_seg}
        self.publicar()

    def clip_guardado(self, ruta: Path) -> None:
        """Callback para InstantReplayRecorder.on_clip_saved."""
        ruta = Path(ruta)
        self.ultimo_clip = {"ruta": str(ruta), "nombre": ruta.name, "fecha": self.reloj()}
        tam = ruta.stat().st_size if ruta.exists() else None
        self.evento("clip_guardado", ruta=str(ruta), nombre=ruta.name, bytes=tam, origen="instant_replay")
        self.publicar()

    def al_ordenar(self, orden: str, fn: Callable[[], Any]) -> None:
        if orden not in ORDENES_VALIDAS:
            raise ValueError(f"Orden no soportada: {orden}")
        self.manejadores[orden] = fn

    def procesar_ordenes(self) -> list[str]:
        """Lee y borra las órdenes pendientes. Devuelve las ejecutadas (para pruebas y registro)."""
        hechas: list[str] = []
        if not self.dir_ordenes.is_dir():
            return hechas
        for archivo in sorted(self.dir_ordenes.glob("*.json")):
            try:
                datos = json.loads(archivo.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                datos = {}
            finally:
                try:
                    archivo.unlink()
                except OSError:
                    pass
            orden = str(datos.get("orden") or "")
            fecha = float(datos.get("fecha") or 0)
            if orden not in ORDENES_VALIDAS or (self.reloj() - fecha) > ORDEN_CADUCA_SEG:
                continue
            fn = self.manejadores.get(orden)
            if not fn:
                self.evento("orden_ignorada", orden=orden, motivo="sin_manejador")
                continue
            try:
                fn()
                hechas.append(orden)
                self.evento("orden_ejecutada", orden=orden)
            except Exception as e:  # noqa: BLE001 - se informa a VANTS PC
                self.evento("orden_fallida", orden=orden, error=str(e)[:200])
        return hechas

    # ------------------------------------------------------------ ciclo de vida
    def iniciar(self) -> "PuenteVants":
        self.dir_ordenes.mkdir(parents=True, exist_ok=True)
        self.publicar()
        self.evento("inicio", version=self.version_app, pid=os.getpid())

        def _bucle() -> None:
            ultimo = 0.0
            while not self._parar.is_set():
                self.procesar_ordenes()
                if self.reloj() - ultimo >= LATIDO_SEG:
                    ultimo = self.reloj()
                    self.publicar()
                self._parar.wait(SONDEO_ORDENES_SEG)

        self._hilo = threading.Thread(target=_bucle, name="vants-puente", daemon=True)
        self._hilo.start()
        return self

    def detener(self) -> None:
        self._parar.set()
        if self._hilo:
            self._hilo.join(timeout=2)
        self.replay = {**self.replay, "activo": False}
        self.publicar(activo=False)
        self.evento("cierre")
