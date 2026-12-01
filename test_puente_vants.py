import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import puente_vants as pv
import vants_clipper as vc


class TestPuenteVants(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "puente"
        self.ahora = [1_000.0]
        self.p = pv.PuenteVants("9.9.9", {"replay": Path(self.tmp.name) / "replay"}, base=self.dir, reloj=lambda: self.ahora[0])

    def tearDown(self):
        self.tmp.cleanup()

    def leer_estado(self):
        return json.loads((self.dir / "clipper.json").read_text(encoding="utf-8"))

    def eventos(self):
        return [json.loads(l) for l in (self.dir / "eventos.jsonl").read_text(encoding="utf-8").splitlines()]

    def test_publica_estado_con_contrato_v1(self):
        self.p.publicar()
        e = self.leer_estado()
        self.assertEqual(e["version_puente"], 1)
        self.assertEqual(e["version"], "9.9.9")
        self.assertTrue(e["activo"])
        self.assertEqual(e["latido"], 1000.0)
        self.assertIn("replay", e["carpetas"])
        self.assertFalse((self.dir / "clipper.json.tmp").exists(), "escritura atómica sin restos")

    def test_clip_guardado_actualiza_estado_y_eventos(self):
        clip = Path(self.tmp.name) / "replay" / "valorant_1.mp4"
        clip.parent.mkdir(parents=True)
        clip.write_bytes(b"1234")
        self.p.replay_iniciado("F8", 30)
        self.p.clip_guardado(clip)
        e = self.leer_estado()
        self.assertEqual(e["ultimo_clip"]["nombre"], "valorant_1.mp4")
        self.assertEqual(e["instant_replay"], {"activo": True, "hotkey": "F8", "duracion_seg": 30})
        ev = self.eventos()[-1]
        self.assertEqual((ev["tipo"], ev["bytes"], ev["origen"]), ("clip_guardado", 4, "instant_replay"))

    def test_eventos_se_limitan(self):
        for i in range(pv.MAX_EVENTOS + 30):
            self.p.evento("x", i=i)
        ev = self.eventos()
        self.assertEqual(len(ev), pv.MAX_EVENTOS)
        self.assertEqual(ev[-1]["i"], pv.MAX_EVENTOS + 29)

    def orden(self, nombre, fecha=None, archivo="o1.json"):
        d = self.dir / "ordenes"
        d.mkdir(parents=True, exist_ok=True)
        (d / archivo).write_text(json.dumps({"orden": nombre, "fecha": self.ahora[0] if fecha is None else fecha}), encoding="utf-8")

    def test_ordenes_se_ejecutan_una_vez_y_se_borran(self):
        llamadas = []
        self.p.al_ordenar("guardar_replay", lambda: llamadas.append(1))
        self.orden("guardar_replay")
        self.assertEqual(self.p.procesar_ordenes(), ["guardar_replay"])
        self.assertEqual(self.p.procesar_ordenes(), [])
        self.assertEqual(llamadas, [1])
        self.assertEqual(list((self.dir / "ordenes").glob("*.json")), [])

    def test_ordenes_caducadas_desconocidas_o_rotas_se_descartan(self):
        llamadas = []
        self.p.al_ordenar("detener", lambda: llamadas.append(1))
        self.orden("detener", fecha=self.ahora[0] - 120, archivo="vieja.json")
        self.orden("formatear_disco", archivo="mala.json")
        (self.dir / "ordenes" / "rota.json").write_text("{no json", encoding="utf-8")
        self.assertEqual(self.p.procesar_ordenes(), [])
        self.assertEqual(llamadas, [])
        with self.assertRaises(ValueError):
            self.p.al_ordenar("rm_rf", lambda: None)

    def test_orden_fallida_se_informa(self):
        def falla():
            raise RuntimeError("buffer_vacio")
        self.p.al_ordenar("guardar_replay", falla)
        self.orden("guardar_replay")
        self.assertEqual(self.p.procesar_ordenes(), [])
        self.assertEqual(self.eventos()[-1]["tipo"], "orden_fallida")

    def test_ciclo_de_vida_marca_inactivo_al_cerrar(self):
        self.p.iniciar()
        self.assertTrue(self.leer_estado()["activo"])
        self.p.detener()
        e = self.leer_estado()
        self.assertFalse(e["activo"])
        self.assertEqual([x["tipo"] for x in self.eventos()][-1], "cierre")

    def test_carpeta_por_defecto_en_localappdata(self):
        with patch.dict("os.environ", {"LOCALAPPDATA": "C:/Users/x/AppData/Local", "VANTS_PUENTE_DIR": ""}):
            self.assertEqual(pv.carpeta_puente().as_posix(), "C:/Users/x/AppData/Local/VANTSGAMES/puente")


class TestDirBaseInstalado(unittest.TestCase):
    def test_exe_usa_localappdata_y_no_la_carpeta_temporal(self):
        with patch.object(sys, "frozen", True, create=True), \
             patch.object(sys, "executable", "/opt/VANTS/resources/clipper/VANTS-Clipper.exe"), \
             patch.dict("os.environ", {"LOCALAPPDATA": "/home/x/AppData/Local", "VANTS_CLIPPER_DATA_DIR": ""}):
            self.assertEqual(vc._dir_base().as_posix(), "/home/x/AppData/Local/VANTSGAMES/VANTS-Clipper")

    def test_en_desarrollo_usa_la_carpeta_del_codigo(self):
        with patch.dict("os.environ", {"VANTS_CLIPPER_DATA_DIR": ""}):
            self.assertEqual(vc._dir_base(), Path(vc.__file__).resolve().parent)

    def test_carpeta_forzada(self):
        with patch.dict("os.environ", {"VANTS_CLIPPER_DATA_DIR": "/tmp/clipper-datos"}):
            self.assertEqual(vc._dir_base().as_posix(), "/tmp/clipper-datos")

    def test_detecta_si_viene_incluido_en_vants_pc(self):
        self.assertTrue(vc.integrado_en_vants_pc("/Users/x/AppData/Local/Programs/vants/resources/clipper/VANTS-Clipper.exe"))
        self.assertFalse(vc.integrado_en_vants_pc("/Users/x/AppData/Local/VANTSGAMES/VANTS-Clipper/VANTS-Clipper.exe"))

    def test_primera_ejecucion_copia_config_embebido(self):
        with tempfile.TemporaryDirectory() as t:
            meipass = Path(t) / "_MEI"; meipass.mkdir()
            (meipass / "config.json").write_text('{"hola": 1}', encoding="utf-8")
            datos = Path(t) / "datos"
            with patch.object(sys, "frozen", True, create=True), patch.object(sys, "_MEIPASS", str(meipass), create=True):
                vc._asegurar_config_inicial(datos)
                (datos / "config.json").write_text('{"propio": 2}', encoding="utf-8")
                vc._asegurar_config_inicial(datos)  # no pisa la configuración del usuario
            self.assertEqual(json.loads((datos / "config.json").read_text(encoding="utf-8")), {"propio": 2})


if __name__ == "__main__":
    unittest.main()
