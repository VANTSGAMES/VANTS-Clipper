import base64
import http.server
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import instant_replay as ir
import medal_client as mc
import soundcloud_client as sc
import valorant_editor as ve
import vants_clipper as vc


class FakeResp:
    def __init__(self, status_code: int, payload: object, headers: dict[str, str] | None = None, chunks: list[bytes] | None = None):
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self._payload = payload
        self.headers = headers or {"content-type": "application/json"}
        self._chunks = chunks or []
        self.content = json.dumps(payload).encode("utf-8") if payload is not None else b""
        self.text = self.content.decode("utf-8", errors="ignore")

    def json(self):
        return self._payload

    def iter_content(self, chunk_size: int = 65536):
        yield from self._chunks


class TestVantsClipper(unittest.TestCase):
    def test_version_a_tupla(self):
        self.assertGreater(vc.version_a_tupla("1.2.0"), vc.version_a_tupla("1.1.0"))
        self.assertGreater(vc.version_a_tupla("v1.10.0"), vc.version_a_tupla("v1.2.9"))
        self.assertEqual(vc.version_a_tupla("v1.1.0"), (1, 1, 0))

    def test_parse_mcp_sse_json(self):
        raw = 'event: message\ndata: {"jsonrpc":"2.0","result":{"ok":true}}\n\n'
        parsed = vc.parse_mcp_sse_json(raw)
        self.assertIsNotNone(parsed)
        self.assertTrue(parsed["result"]["ok"])

    def test_consumir_short_free_blocks_auto_upload(self):
        with patch.dict(os.environ, {"VANTS_API_TOKEN": "jwt_free"}, clear=False):
            with patch.object(vc, "requests") as mock_req:
                mock_req.post.return_value = FakeResp(
                    403,
                    {"ok": False, "error": "requiere_membresia", "detalle": "Requiere plan pago"},
                )
                ok, motivo, _ = vc.consumir_short_vants({})
                self.assertFalse(ok)
                self.assertIn("requiere_membresia", motivo)

    def test_consumir_short_pro_allows_within_daily_quota(self):
        with patch.dict(os.environ, {"VANTS_API_TOKEN": "jwt_pro"}, clear=False):
            with patch.object(vc, "requests") as mock_req:
                mock_req.post.return_value = FakeResp(
                    200,
                    {"ok": True, "quota": {"plan": "pro", "shorts": {"usados": 1, "limite": 3, "restantes": 2}}},
                )
                ok, motivo, quota = vc.consumir_short_vants({})
                self.assertTrue(ok)
                self.assertEqual(motivo, "ok")
                self.assertEqual(quota["shorts"]["restantes"], 2)

    def test_optimizar_con_vidiq_uses_vants_proxy_first(self):
        with patch.dict(os.environ, {"VANTS_API_TOKEN": "jwt_pro"}, clear=False):
            with patch.object(vc, "requests") as mock_req:
                mock_req.post.return_value = FakeResp(
                    200,
                    {
                        "ok": True,
                        "source": "vidiq_mcp",
                        "recommendedTitle": "Ace imposible en Ascent #valorant #shorts",
                        "description": "desc",
                        "tags": ["valorant", "shorts"],
                    },
                )
                seo = vc.optimizar_con_vidiq("Ace Ascent", "VALORANT", {"vidiq": {"activo": True}})
                self.assertEqual(seo["source"], "vidiq_mcp")
                self.assertIn("Ascent", seo["title"])

    def test_detectar_juego_clip_replay_y_subcarpeta(self):
        cfg = {"juego_default": "VALORANT"}
        self.assertEqual(
            vc.detectar_juego_clip(Path("/tmp/clips_instant_replay/VANTS_Replay_Counter_Strike_2_20261129_150000.mp4"), cfg),
            "Counter Strike 2",
        )
        self.assertEqual(vc.detectar_juego_clip(Path("/tmp/Medal/Clips/Fortnite/win.mp4"), cfg), "Fortnite")
        self.assertEqual(vc.detectar_juego_clip(Path("/tmp/Medal/Clips/clip.mp4"), cfg), "VALORANT")


class TestInstantReplay(unittest.TestCase):
    def test_parsear_hotkey_valid_and_invalid(self):
        mods, vk, lbl = ir.parsear_hotkey("F8")
        self.assertEqual(mods, ir.MOD_NOREPEAT)
        self.assertEqual(vk, 0x77)
        self.assertEqual(lbl, "F8")

        mods2, vk2, lbl2 = ir.parsear_hotkey("Ctrl+Alt+F10")
        self.assertEqual(mods2, ir.MOD_NOREPEAT | ir.MOD_CONTROL | ir.MOD_ALT)
        self.assertEqual(vk2, 0x79)
        self.assertEqual(lbl2, "Ctrl+Alt+F10")

        with self.assertRaises(ValueError):
            ir.parsear_hotkey("Ctrl+Alt")
        with self.assertRaises(ValueError):
            ir.parsear_hotkey("F8+F9")
        with self.assertRaises(ValueError):
            ir.parsear_hotkey("TECLA_INVENTADA")

    def test_construir_comando_buffer_ddagrab_y_audio(self):
        cmd, tiene_audio = ir.construir_comando_buffer(
            "ffmpeg",
            Path("/tmp/buf"),
            {
                "fps": 60,
                "duracion_seg": 30,
                "segmento_seg": 5,
                "audio_dispositivo": "Stereo Mix",
                "mic_dispositivo": "HyperX QuadCast",
            },
            encoder="h264_nvenc",
            captura="ddagrab",
        )
        self.assertTrue(tiene_audio)
        self.assertIn("ddagrab=output_idx=0:framerate=60:draw_mouse=1", " ".join(cmd))
        self.assertIn("h264_nvenc", cmd)
        self.assertIn("amix=inputs=2:duration=longest:dropout_transition=2:normalize=0[aout]", " ".join(cmd))
        self.assertIn("-segment_wrap", cmd)

    def test_seleccionar_segmentos_recientes_respeta_orden_y_excluye_activo(self):
        with tempfile.TemporaryDirectory() as td:
            buf = Path(td)
            now = 2_000_000.0
            # Simulamos wrap-around: seg_004 es más antiguo que seg_000 y seg_001
            specs = [
                ("seg_004.ts", now - 20.0, 120_000),
                ("seg_000.ts", now - 15.0, 120_000),
                ("seg_001.ts", now - 10.0, 120_000),
                ("seg_002.ts", now - 5.0, 120_000),
                ("seg_003.ts", now - 0.1, 4_096),  # recién abierto
            ]
            for name, mt, size in specs:
                p = buf / name
                p.write_bytes(b"\x47" * size)
                os.utime(p, (mt, mt))

            elegidos = ir.seleccionar_segmentos_recientes(buf, duracion_seg=15, segmento_seg=5, ahora=now)
            self.assertEqual([p.name for p in elegidos], ["seg_000.ts", "seg_001.ts", "seg_002.ts"])

    def test_solo_en_juego_bloquea_guardado_fuera_de_juego_y_destacados_exigen_pico_real(self):
        # 1) Sin energía suficiente o sin salto sobre la base: nunca debe disparar destacado
        self.assertFalse(ir.es_momento_destacado(-30.0, -15.0, -29.8))
        self.assertFalse(ir.es_momento_destacado(-20.0, -4.0, -20.1))
        # 2) Salto genuino (>+6 dB sobre base y pico >= -3.5 dB): sí es momento destacado
        self.assertTrue(ir.es_momento_destacado(-11.0, -1.5, -22.5))

        # 3) Con solo_en_juego=True y ningún juego activo en primer plano, guardar_clip(forzar=False) se ignora
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = {"juego_default": "VALORANT", "instant_replay": {"solo_en_juego": True, "buffer_dir": str(root / "buf")}}
            rec = ir.InstantReplayRecorder(cfg, root / "clips")
            with patch.object(ir, "detectar_juego_en_primer_plano", return_value=None):
                self.assertIsNone(rec.guardar_clip(forzar=False))


class TestMedalClient(unittest.TestCase):
    def test_detectar_carpetas_medal_lee_settings_json(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            clips_dir = root / "MiDisco" / "MedalClips"
            clips_dir.mkdir(parents=True)
            settings = root / "LocalApp" / "Medal" / "store" / "settings.json"
            settings.parent.mkdir(parents=True)
            settings.write_text(json.dumps({"recorder": {"clipFolder": str(clips_dir)}}), encoding="utf-8")

            with patch.dict(
                os.environ,
                {"LOCALAPPDATA": str(root / "LocalApp"), "APPDATA": "", "USERPROFILE": str(root / "NoUser")},
                clear=False,
            ):
                carpetas = mc.detectar_carpetas_medal({"medal": {"detectar_carpeta_local": True}})
                self.assertIn(clips_dir.resolve(), [p.resolve() for p in carpetas])

    def test_obtener_y_sincronizar_clips_medal_api(self):
        payload = {
            "contentObjects": [
                {
                    "contentId": "cid_video_1",
                    "contentTitle": "Clutch 1v4 en Haven",
                    "directClipUrl": "https://medal.tv/games/valorant/clips/abc123",
                    "embedIframeCode": "<iframe src='https://medal.tv/clip/abc123'></iframe>",
                    "videoLengthSeconds": 28,
                    "categoryId": "10",
                    "categoryName": "VALORANT",
                },
                {
                    "contentId": "cid_screenshot",
                    "contentTitle": "Captura pantalla",
                    "directClipUrl": "https://medal.tv/clips/shot",
                    "videoLengthSeconds": 0,
                },
            ]
        }
        with patch.dict(os.environ, {"MEDAL_API_KEY": "pub_test_key"}, clear=False):
            with patch.object(mc, "requests") as mock_req:
                mock_req.get.return_value = FakeResp(200, payload)
                estado: dict = {}
                vants_calls: list = []
                bot_calls: list = []

                res1 = mc.sincronizar_clips_medal(
                    {"medal": {"user_id": "123456", "limit": 5}},
                    estado,
                    publicar_vants_fn=lambda url, title, juego, cfg: (vants_calls.append((url, title, juego)) or True),
                    notificar_bot_fn=lambda url, title, juego, src, cfg: (bot_calls.append((url, src)) or True),
                )
                self.assertTrue(res1["ok"])
                self.assertEqual(res1["nuevos"], 1)
                self.assertEqual(len(vants_calls), 1)
                self.assertEqual(bot_calls[0][1], "medal_api")

                # Verificar header Authorization oficial
                _, kwargs = mock_req.get.call_args
                self.assertEqual(kwargs["headers"]["Authorization"], "pub_test_key")
                self.assertEqual(kwargs["params"]["userId"], "123456")

                # Segunda sincronización no debe duplicar clips ya procesados
                res2 = mc.sincronizar_clips_medal(
                    {"medal": {"user_id": "123456"}},
                    estado,
                    publicar_vants_fn=lambda *a: (vants_calls.append(a) or True),
                )
                self.assertEqual(res2["nuevos"], 0)
                self.assertEqual(len(vants_calls), 1)


class TestSoundCloudClient(unittest.TestCase):
    def test_validacion_url_soundcloud(self):
        self.assertTrue(sc.es_url_soundcloud("https://soundcloud.com/forss/flickermood"))
        self.assertTrue(sc.es_url_soundcloud("https://on.soundcloud.com/abc123"))
        self.assertFalse(sc.es_url_soundcloud("https://evil.com/soundcloud.com/x"))
        self.assertFalse(sc.es_url_soundcloud("file:///etc/passwd"))
        self.assertFalse(sc.es_url_soundcloud("javascript:alert(1)"))

    def test_oembed_y_creditos_sin_duplicar(self):
        with patch.object(sc, "requests") as mock_req:
            mock_req.get.return_value = FakeResp(
                200,
                {
                    "title": "Flickermood by Forss",
                    "author_name": "Forss",
                    "author_url": "https://soundcloud.com/forss",
                    "thumbnail_url": "//i1.sndcdn.com/artworks-123.jpg",
                    "html": "<iframe></iframe>",
                },
            )
            meta = sc.obtener_oembed_soundcloud("https://soundcloud.com/forss/flickermood")
            self.assertIsNotNone(meta)
            self.assertEqual(meta["thumbnail_url"], "https://i1.sndcdn.com/artworks-123.jpg")
            cred = sc.formatear_credito_soundcloud(meta)
            self.assertIn("Flickermood by Forss", cred)
            self.assertIn("https://soundcloud.com/forss/flickermood", cred)
            # No duplica "— Forss" cuando ya está en el título
            self.assertNotIn("— Forss", cred)

            desc1 = sc.adjuntar_credito_descripcion("Clip VALORANT", cred)
            desc2 = sc.adjuntar_credito_descripcion(desc1, cred)
            self.assertEqual(desc1, desc2)

    def test_oauth_2_1_client_credentials_basic_auth_cache_y_refresh(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cfg = {"soundcloud": {"token_cache": "sc_tok.json"}}
            with patch.dict(
                os.environ,
                {"SOUNDCLOUD_CLIENT_ID": "cid_demo", "SOUNDCLOUD_CLIENT_SECRET": "csec_demo", "SOUNDCLOUD_ACCESS_TOKEN": ""},
                clear=False,
            ):
                with patch.object(sc, "requests") as mock_req:
                    mock_req.post.return_value = FakeResp(
                        200,
                        {"access_token": "tok_1", "refresh_token": "ref_1", "expires_in": 3600},
                    )
                    tok1 = sc.obtener_token_soundcloud(cfg, base)
                    self.assertEqual(tok1, "tok_1")

                    # Confirmar HTTP Basic Auth obligatorio en OAuth 2.1 de SoundCloud
                    _, kwargs = mock_req.post.call_args
                    expected_basic = base64.b64encode(b"cid_demo:csec_demo").decode("ascii")
                    self.assertEqual(kwargs["headers"]["Authorization"], f"Basic {expected_basic}")
                    self.assertEqual(kwargs["data"]["grant_type"], "client_credentials")

                    # Segunda llamada debe leer de caché sin hacer otro POST
                    tok2 = sc.obtener_token_soundcloud(cfg, base)
                    self.assertEqual(tok2, "tok_1")
                    self.assertEqual(mock_req.post.call_count, 1)

                    # Al forzar renovación debe usar grant_type=refresh_token
                    mock_req.post.return_value = FakeResp(
                        200,
                        {"access_token": "tok_2", "refresh_token": "ref_2", "expires_in": 3600},
                    )
                    tok3 = sc.obtener_token_soundcloud(cfg, base, forzar_renovacion=True)
                    self.assertEqual(tok3, "tok_2")
                    _, kwargs_ref = mock_req.post.call_args
                    self.assertEqual(kwargs_ref["data"]["grant_type"], "refresh_token")
                    self.assertEqual(kwargs_ref["data"]["refresh_token"], "ref_1")

    def test_buscar_y_descargar_solo_pistas_descargables(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cfg = {"soundcloud": {"token_cache": "sc_tok.json"}}
            with patch.dict(os.environ, {"SOUNDCLOUD_ACCESS_TOKEN": "tok_direct"}, clear=False):
                with patch.object(sc, "requests") as mock_req:
                    mock_req.get.return_value = FakeResp(
                        200,
                        {
                            "collection": [
                                {
                                    "id": 999,
                                    "title": "Phonk VANTS",
                                    "user": {"username": "BeatMaker", "permalink_url": "https://soundcloud.com/beatmaker"},
                                    "permalink_url": "https://soundcloud.com/beatmaker/phonk-vants",
                                    "license": "cc-by",
                                    "downloadable": True,
                                    "download_url": "https://api.soundcloud.com/tracks/999/download",
                                    "access": "playable",
                                },
                                {
                                    "id": 888,
                                    "title": "Solo Stream",
                                    "user": {"username": "Other"},
                                    "permalink_url": "https://soundcloud.com/other/stream",
                                    "downloadable": False,
                                    "access": "playable",
                                },
                            ]
                        },
                    )
                    tracks = sc.buscar_tracks_soundcloud("phonk", cfg, base, solo_descargables=True)
                    self.assertEqual(len(tracks), 1)
                    self.assertEqual(tracks[0]["id"], "999")
                    _, kwargs = mock_req.get.call_args
                    self.assertEqual(kwargs["headers"]["Authorization"], "OAuth tok_direct")

                    # Rechaza descarga si downloadable=False
                    self.assertIsNone(
                        sc.descargar_track_descargable_soundcloud(
                            {"id": "888", "downloadable": False, "download_url": "https://api.soundcloud.com/x"},
                            base / "musica_clips",
                            cfg,
                            base,
                        )
                    )

                    # Acepta descarga oficial y crea .meta.json
                    mock_req.get.return_value = FakeResp(
                        200,
                        None,
                        headers={"content-type": "audio/mpeg"},
                        chunks=[b"ID3fake_mp3_data"],
                    )
                    out = sc.descargar_track_descargable_soundcloud(tracks[0], base / "musica_clips" / "soundcloud", cfg, base)
                    self.assertIsNotNone(out)
                    self.assertTrue(out.is_file())
                    meta = sc.leer_meta_pista(out)
                    self.assertIsNotNone(meta)
                    self.assertEqual(meta["license"], "cc-by")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "Requiere ffmpeg y ffprobe instalados")
class TestRealFFmpegPipelines(unittest.TestCase):
    def _probe_streams(self, media_path: Path) -> dict:
        proc = subprocess.run(
            [
                "ffprobe",
                "-v", "error",
                "-show_entries", "stream=codec_type,codec_name,width,height,channels:format=duration",
                "-of", "json",
                str(media_path),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(proc.stdout)

    def test_real_vertical_9_16_con_ducking_sin_ducking_y_video_mudo(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            clip_con_audio = root / "game.mp4"
            clip_mudo = root / "silent.mp4"
            bgm = root / "beat.mp3"

            # Generar clip 16:9 de 2s con audio de juego (tono 440Hz)
            subprocess.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=2",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                    str(clip_con_audio),
                ],
                check=True,
            )
            # Generar clip mudo de 2s
            subprocess.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=2",
                    "-c:v", "libx264", "-preset", "ultrafast", "-an",
                    str(clip_mudo),
                ],
                check=True,
            )
            # Generar pista musical de fondo (tono 220Hz, 1.5s para probar -stream_loop -1)
            subprocess.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=44100:duration=1.5",
                    "-c:a", "libmp3lame", "-b:a", "128k",
                    str(bgm),
                ],
                check=True,
            )

            self.assertTrue(vc.tiene_pista_audio(clip_con_audio))
            self.assertFalse(vc.tiene_pista_audio(clip_mudo))

            # 1) Con música + ducking (sidechaincompress)
            out_duck = root / "out_duck.mp4"
            vc.convertir_vertical_9_16(clip_con_audio, out_duck, duracion_max=5, musica_path=bgm, volumen_musica=0.25, ducking=True)
            info_duck = self._probe_streams(out_duck)
            v_streams = [s for s in info_duck["streams"] if s["codec_type"] == "video"]
            a_streams = [s for s in info_duck["streams"] if s["codec_type"] == "audio"]
            self.assertEqual((v_streams[0]["width"], v_streams[0]["height"]), (1080, 1920))
            self.assertEqual(len(a_streams), 1)
            self.assertEqual(a_streams[0]["codec_name"], "aac")

            # 2) Con música sin ducking
            out_noduck = root / "out_noduck.mp4"
            vc.convertir_vertical_9_16(clip_con_audio, out_noduck, duracion_max=5, musica_path=bgm, volumen_musica=0.2, ducking=False)
            self.assertTrue(out_noduck.is_file() and out_noduck.stat().st_size > 10_000)

            # 3) Vídeo mudo + música de fondo
            out_mudo = root / "out_mudo.mp4"
            vc.convertir_vertical_9_16(clip_mudo, out_mudo, duracion_max=5, musica_path=bgm, volumen_musica=0.3, ducking=True)
            info_mudo = self._probe_streams(out_mudo)
            self.assertTrue(any(s["codec_type"] == "audio" for s in info_mudo["streams"]))

    def test_real_instant_replay_buffer_circular_y_volcado(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            buf_dir = root / "buf"
            out_dir = root / "clips"
            cfg = {
                "juego_default": "VALORANT",
                "instant_replay": {
                    "duracion_seg": 10,
                    "segmento_seg": 2,
                    "fps": 24,
                    "encoder": "libx264",
                    "captura": "lavfi_test",
                    "resolucion_prueba": "320x180",
                    "audio_prueba": True,
                    "buffer_dir": str(buf_dir),
                    "cooldown_seg": 1,
                },
            }
            recorder = ir.InstantReplayRecorder(cfg, out_dir)
            try:
                ok = recorder.iniciar(registrar_hotkey=False)
                self.assertTrue(ok)
                # Esperar a que se generen al menos 2 segmentos TS (~4.5s)
                deadline = time.time() + 10.0
                while time.time() < deadline:
                    segs = [p for p in buf_dir.glob("seg_*.ts") if p.stat().st_size > 10_000]
                    if len(segs) >= 2:
                        break
                    time.sleep(0.3)

                clip = recorder.guardar_clip(excluir_en_escritura=True, forzar=True)
                self.assertIsNotNone(clip)
                self.assertTrue(clip.is_file())
                info = self._probe_streams(clip)
                types = {s["codec_type"] for s in info["streams"]}
                self.assertEqual(types, {"video", "audio"})
                self.assertGreater(float(info["format"]["duration"]), 1.0)
            finally:
                recorder.detener()

    def test_real_valorant_edit_y_montaje_beat_sync(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            clip1 = root / "ace_ascent.mp4"
            clip2 = root / "clutch_haven.mp4"
            bgm = root / "drop_beat.mp3"

            for idx, target in enumerate((clip1, clip2)):
                freq = 600 if idx == 0 else 900
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=4",
                        "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration=4",
                        "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                        str(target),
                    ],
                    check=True,
                )

            # Pista con pulsos de sub-graves claros cada ~0.8s
            subprocess.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi",
                    "-i", "aevalsrc='0.7*sin(2*PI*90*t)*gt(mod(t,0.8),0.65)':s=44100:d=8",
                    "-c:a", "libmp3lame", "-b:a", "128k",
                    str(bgm),
                ],
                check=True,
            )

            beats, drop = ve.detectar_beats_audio(bgm, duracion_max=8.0)
            self.assertGreaterEqual(len(beats), 3)
            self.assertGreater(drop, 0.5)

            # 1) Edit individual 16:9 (720p rápido para test) con intro kinetic + FX + outro
            out_single = root / "single_16x9.mp4"
            res_single = ve.editar_clip_valorant(
                clip1,
                out_single,
                musica_path=bgm,
                formato="16:9",
                titulo="FEISS ACE ASCENT",
                duracion_max=5,
                cfg_edit={
                    "resolucion_16_9": "1280x720",
                    "fps": 30,
                    "watermark": "FEISS",
                    "autor": "@FEISS",
                    "outro": True,
                },
            )
            self.assertTrue(res_single["ok"])
            self.assertTrue(out_single.is_file())
            info_s = self._probe_streams(out_single)
            v_s = [s for s in info_s["streams"] if s["codec_type"] == "video"][0]
            self.assertEqual((v_s["width"], v_s["height"]), (1280, 720))
            self.assertGreater(float(info_s["format"]["duration"]), 5.0)  # cuerpo + outro 2.2s

            # 2) Montaje multi-clip 9:16 sincronizado al beat
            out_montage = root / "montage_9x16.mp4"
            res_m = ve.crear_montaje_valorant(
                [clip1, clip2],
                out_montage,
                musica_path=bgm,
                formato="9:16",
                titulo="VANTS CLUTCH MODE ON",
                duracion_objetivo=8.0,
                cfg_edit={
                    "fps": 30,
                    "watermark": "FEISS",
                    "autor": "@FEISS",
                    "outro": True,
                },
            )
            self.assertTrue(res_m["ok"])
            self.assertEqual(res_m["clips_usados"], 2)
            self.assertGreaterEqual(res_m["cortes_beat"], 1)
            info_m = self._probe_streams(out_montage)
            v_m = [s for s in info_m["streams"] if s["codec_type"] == "video"][0]
            self.assertEqual((v_m["width"], v_m["height"]), (1080, 1920))
            self.assertTrue(any(s["codec_type"] == "audio" for s in info_m["streams"]))


class TestMedalAutoClippingLocal(unittest.TestCase):
    def test_invocar_evento_medal_contra_servidor_local_y_errores(self):
        recibido: dict = {}
        siguiente_resp = {"status": 200, "body": {"success": True, "actionsCompleted": ["SaveClip"]}}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                recibido["path"] = self.path
                recibido["publicKey"] = self.headers.get("publicKey")
                recibido["body"] = json.loads(self.rfile.read(length).decode("utf-8"))
                payload = json.dumps(siguiente_resp["body"]).encode("utf-8")
                self.send_response(siguiente_resp["status"])
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        endpoint = f"http://127.0.0.1:{port}/api/v1/event/invoke"
        try:
            self.assertTrue(mc.verificar_medal_local("127.0.0.1", port)["activo"])

            with patch.dict(os.environ, {"MEDAL_PUBLIC_KEY": "pub_demo_vants"}, clear=False):
                # 1) Éxito real con actionsCompleted
                res = mc.invocar_evento_medal(
                    {},
                    event_id="1",
                    event_name="Ace VALORANT",
                    duration=30,
                    capture_delay_ms=15000,
                    endpoint=endpoint,
                )
                self.assertTrue(res["ok"])
                self.assertEqual(recibido["path"], "/api/v1/event/invoke")
                self.assertEqual(recibido["publicKey"], "pub_demo_vants")
                self.assertEqual(recibido["body"]["eventId"], "1")
                self.assertEqual(recibido["body"]["clipOptions"], {"duration": 30, "captureDelayMs": 15000})

                # 2) HTTP 200 con errorCode INACTIVE_GAME (según docs oficiales)
                siguiente_resp["status"] = 200
                siguiente_resp["body"] = {"success": False, "errorCode": "INACTIVE_GAME"}
                res_inact = mc.invocar_evento_medal({}, event_id="1", endpoint=endpoint)
                self.assertFalse(res_inact["ok"])
                self.assertEqual(res_inact["errorCode"], "INACTIVE_GAME")

                # 3) HTTP 200 con actionsCompleted vacío (evento desactivado en Medal)
                siguiente_resp["body"] = {"success": True, "actionsCompleted": []}
                res_off = mc.invocar_evento_medal({}, event_id="1", endpoint=endpoint)
                self.assertFalse(res_off["ok"])
                self.assertEqual(res_off["errorCode"], "EVENT_DISABLED_IN_MEDAL")

                # 4) HTTP 400 MISSING_GAME_ID
                siguiente_resp["status"] = 400
                siguiente_resp["body"] = {"errorCode": "MISSING_GAME_ID"}
                res_400 = mc.invocar_evento_medal({}, event_id="1", endpoint=endpoint)
                self.assertFalse(res_400["ok"])
                self.assertEqual(res_400["errorCode"], "MISSING_GAME_ID")
        finally:
            server.shutdown()
            server.server_close()

        # Sin clave pública
        with patch.dict(os.environ, {"MEDAL_PUBLIC_KEY": ""}, clear=False):
            res_no_key = mc.invocar_evento_medal({}, event_id="1", endpoint=endpoint)
            self.assertFalse(res_no_key["ok"])
            self.assertEqual(res_no_key["errorCode"], "MISSING_PUBLIC_KEY")



class TestSinBacklogNiVentanas(unittest.TestCase):
    """v1.3.5: los clips antiguos no se procesan de golpe y no hay vídeos a medias visibles."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._estado = patch.object(vc, "ESTADO_PATH", self.tmp / "estado.json")
        self._estado.start()
        self.addCleanup(self._estado.stop)

    def test_marca_existentes_una_vez_y_deja_pasar_los_nuevos(self) -> None:
        carpeta = self.tmp / "Medal"
        (carpeta / "sub").mkdir(parents=True)
        viejos = [carpeta / "3Kill 20261031005004.mp4", carpeta / "sub" / "ace.mkv"]
        for v in viejos:
            v.write_bytes(b"x" * 10)
        (carpeta / ".tmp_parcial.mp4").write_bytes(b"x")
        (carpeta / "nota.txt").write_text("x")
        estado: dict = {}
        self.assertEqual(vc.marcar_clips_existentes([carpeta], estado), 2)
        for v in viejos:
            self.assertIn(vc.huella_archivo(v), estado["procesados"])
        self.assertTrue((self.tmp / "estado.json").exists())
        # Un clip nuevo después de la línea base no se marca: se procesará.
        nuevo = carpeta / "nuevo.mp4"
        nuevo.write_bytes(b"y" * 5)
        self.assertEqual(vc.marcar_clips_existentes([carpeta], estado), 0)
        self.assertNotIn(vc.huella_archivo(nuevo), estado["procesados"])
        self.assertEqual(len(estado["carpetas_base"]), 1)

    def test_ruta_temporal_oculta(self) -> None:
        salida = self.tmp / "clips_verticales" / "ace_9x16.mp4"
        tmp = vc._ruta_temporal(salida)
        self.assertEqual(tmp.parent, salida.parent)
        self.assertTrue(tmp.name.startswith("."))
        self.assertEqual(tmp.suffix, ".mp4")

    @unittest.skipUnless(os.name == "nt", "solo Windows")
    def test_popen_sin_ventana_en_windows(self) -> None:
        self.assertTrue(issubclass(subprocess.Popen, object))
        self.assertEqual(subprocess.Popen.__name__, "_PopenSinVentana")


if __name__ == "__main__":
    unittest.main()
