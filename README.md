# VANTS Clipper — Agente Automático de Clips, Instant Replay y Shorts

Agente de escritorio para Windows del ecosistema **VANTS GAMES** con **Instant Replay en GPU estilo Medal (`F8`, anti-cheat safe)**, detección automática de **Medal.tv** y **Razer Cortex**, mezcla de música de fondo con **SoundCloud** (ducking automático + créditos DMCA-safe), conversión vertical **9:16**, optimización SEO vía **`https://int.vants.cc/clips/seo`** y publicación en YouTube Shorts, **`https://vants.cc/clips`** y Discord (**`https://bot.vants.cc`**).

---

## Características

- **Instant Replay estilo Medal (`F8`, 100 % Anti-Cheat Safe):**
  - Captura por GPU con **`ddagrab` (DXGI Desktop Duplication)** y fallback `gdigrab` sin inyectar DLLs ni leer memoria del juego (seguro con **Vanguard**, **VAC**, **FACEIT AC** y **EAC**).
  - Autodetección de encoder por hardware (**NVENC**, **AMF**, **Quick Sync**) o fallback `libx264`.
  - Buffer circular de segmentos MPEG-TS de los últimos 15–120 s; al pulsar **`F8`** (configurable) vuelca el clip en milisegundos con `-c copy` sin recodificar y lo pasa al flujo 9:16.
- **Integración Medal.tv (Carpeta local + Developer API):**
  - Detecta automáticamente tu carpeta local de clips de Medal (leyendo `%LOCALAPPDATA%\Medal\store\settings.json` y `%USERPROFILE%\Videos\Medal\Clips`).
  - Cliente oficial de **Medal Developer API** (`https://developers.medal.tv/v1/latest`) vía `MEDAL_API_KEY` para sincronizar clips públicos hacia `vants.cc/clips` y Discord (`--sync-medal`).
- **Integración SoundCloud (oEmbed sin API key + música 9:16 con ducking + API OAuth 2.1 opcional):**
  - Mezcla pistas de tu carpeta local `musica_clips/` o pistas oficialmente descargables (`downloadable: true` / Creative Commons) en el clip 9:16 con **ducking automático (`sidechaincompress`)** para que la música baje cuando hablas o disparas en el juego.
  - Consulta **SoundCloud oEmbed** (0 credenciales) para añadir automáticamente los créditos del artista y el enlace oficial en la descripción del Short/clip.
  - Soporte opcional para **SoundCloud REST API (OAuth 2.1)** con caché de token y renovación por `refresh_token` (`--soundcloud-search`).
- **Detección automática Razer Cortex / OBS / ShadowPlay:** monitorea tus carpetas de clips (VALORANT, CS2, Fortnite, etc.).
- **Optimización SEO VANTS + Publicación:** consulta `https://int.vants.cc/clips/seo`, respeta cuotas diarias (`PASE S4`, `VANTS PRO`, `VANTS CREATOR`, `SOCIO VANTS`), sube a YouTube Shorts (scopes mínimos `youtube.readonly` y `youtube.upload`) y avisa en Discord vía `https://bot.vants.cc`.

---

## Instalación

### Vía WinGet (Windows)
```powershell
winget install VANTSGAMES.VANTSClipper
```

### Desde código fuente
```bash
git clone https://github.com/VANTSGAMES/VANTS-Clipper.git
cd VANTS-Clipper
pip install -r requirements.txt
winget install Gyan.FFmpeg
```

---

## Configuración segura (sin secretos en Git)

> **Importante:** nunca guardes claves privadas ni tokens en commits de `config.json`. Usa variables de entorno o archivos locales ignorados por Git:

| Variable de entorno | Uso |
| --- | --- |
| `CLIPPER_SECRET` | Autenticación contra `https://int.vants.cc` y `https://bot.vants.cc` |
| `VANTS_BOT_SECRET` | Alternativa directa para notificar a `https://bot.vants.cc` |
| `VANTSBOT_URL` | Por defecto `https://bot.vants.cc` |
| `VANTS_API_TOKEN` | Opcional: sincroniza clips en `https://vants.cc/clips` y usa cuotas de tu plan |
| `MEDAL_API_KEY` | Opcional: clave oficial de Medal Developer API (`docs.medal.tv`) para `--sync-medal` |
| `SOUNDCLOUD_CLIENT_ID` | Opcional: Client ID OAuth 2.1 de SoundCloud para búsqueda y pistas descargables |
| `SOUNDCLOUD_CLIENT_SECRET` | Opcional: Client Secret OAuth 2.1 de SoundCloud (se intercambia por HTTP Basic Auth) |
| `SOUNDCLOUD_ACCESS_TOKEN` | Opcional: token OAuth directo de SoundCloud |

URLs oficiales preconfiguradas en `config.json`:
- `worker_url`: `https://vants.cc/kick`
- `vants_integraciones_url`: `https://int.vants.cc`

---

## Comandos rápidos

```bash
# 1. Diagnóstico completo (FFmpeg, GPU encoder, Instant Replay, Medal, SoundCloud, VALORANT)
python vants_clipper.py --chequeo

# 2. Modo completo con Instant Replay estilo Medal (pulsa F8 para guardar los últimos 30s)
python vants_clipper.py --instant-replay --hotkey F8

# 3. Ver dispositivos de audio de Windows para configurar audio_dispositivo / mic_dispositivo
python vants_clipper.py --listar-audio

# 4. Sincronizar clips públicos desde Medal Developer API (requiere MEDAL_API_KEY + medal.user_id)
python vants_clipper.py --sync-medal

# 5. Obtener metadatos y crédito DMCA-safe de un track en SoundCloud (sin API key)
python vants_clipper.py --soundcloud-info "https://soundcloud.com/artista/pista"

# 6. Buscar pistas descargables en SoundCloud API (requiere SOUNDCLOUD_CLIENT_ID y SECRET)
python vants_clipper.py --soundcloud-search "phonk gaming"

# 7. Probar conversión 9:16 con música de fondo y ducking automático sin subir
python vants_clipper.py --test-convert "clip.mp4" --music "musica_clips/beat.mp3"
```

## Pruebas locales

```bash
python3 -m py_compile vants_clipper.py instant_replay.py medal_client.py soundcloud_client.py
python3 -m unittest test_vants_clipper.py -v
```

---

## Ecosistema VANTS (`vants.cc`)

- **Web oficial:** https://vants.cc
- **Integraciones API:** https://int.vants.cc
- **Bot Discord:** https://bot.vants.cc
- **App PC (`VANTS.exe`):** https://github.com/VANTSGAMES/banter
