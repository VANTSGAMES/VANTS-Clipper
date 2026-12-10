# VANTS Clipper — Agente Automático de Clips, Instant Replay y Shorts

Agente de escritorio para Windows del ecosistema **VANTS GAMES** con **Instant Replay en GPU estilo Medal (`F8`, anti-cheat safe)**, detección automática de **Medal.tv** y **Razer Cortex**, mezcla de música de fondo con **SoundCloud** (ducking automático + créditos DMCA-safe), conversión vertical **9:16**, optimización SEO vía **`https://int.vants.cc/clips/seo`** y publicación en YouTube Shorts, **`https://vants.cc/clips`** y Discord (**`https://bot.vants.cc`**).

<!-- ecosistema-vants:inicio -->
## Ecosistema VANTS

Estás en **`VANTSGAMES/VANTS-Clipper`** (en rojo en el diagrama). Todos los productos se llaman **VANTS** o **VANTS GAMES**.

```mermaid
flowchart LR
  jug(["Jugadores"])
  subgraph PC["En el PC o el móvil"]
    desktop["VANTS PC · Windows<br/>VANTS-desktop"]
    clipper["VANTS Clipper<br/>VANTS-Clipper"]
    mobile["VANTS Android<br/>VANTSmobile"]
  end
  subgraph NUBE["Cloudflare"]
    web["vants.cc + int.vants.cc<br/>VANTSGames-web"]
    core["ai.vants.cc · gateway<br/>vantscore"]
    bot["Bot Discord · bot.vants.cc<br/>VANTS-Bus"]
    cloud["clips.vants.cc<br/>VANTScloud"]
    faceit["Webhook FACEIT<br/>VANTS-faceit-webhook"]
    bus[("vants-bus<br/>bus de eventos")]
    d1[("D1 vants-db")]
  end
  subgraph APARTE["Proyectos aparte"]
    studio["servicios.vants.cc<br/>VANTSstudio"]
    track["VANTS Track<br/>VANTStrack"]
  end
  releases["Descargas<br/>Vants-Releases"]
  store["Microsoft Store"]
  discord["Discord"]
  fit["FACEIT"]

  jug --> desktop & web & mobile & discord
  clipper -.->|va dentro del instalador| desktop
  desktop -->|tag vX.Y.Z| releases
  clipper -->|tag clipper-vX.Y.Z| releases
  releases -->|descarga y auto-actualización| desktop
  desktop -.->|paquete MSIX| store
  desktop -->|login, Shield, perfiles| web
  desktop & clipper -->|subir clips| cloud
  cloud --> web
  mobile --> web
  web --> d1
  web -->|consola IA| core
  core <--> bus
  bot <--> bus
  bot <--> discord
  fit --> faceit --> bus
  faceit --> d1

  classDef actual fill:#dc2626,stroke:#fff,color:#fff,stroke-width:2px
  class clipper actual
```

| Repositorio | Qué es | Dónde corre | Cómo se publica |
| --- | --- | --- | --- |
| [`VANTSGAMES/VANTSGames-web`](https://github.com/VANTSGAMES/VANTSGames-web) | Web oficial y API: torneos, perfiles, clips, VANTS Control | vants.cc · int.vants.cc (Workers `vants` y `vants-integraciones`) | Push a `main` → despliega vants.cc |
| [`VANTSGAMES/VANTS-desktop`](https://github.com/VANTSGAMES/VANTS-desktop) | VANTS PC: app de escritorio para Windows (Electron), incluye VANTS Clipper y VANTS Shield | PC del jugador (`VANTS.exe`) | Tag `vX.Y.Z` → instalador en Vants-Releases · MSIX a mano en Partner Center |
| **[`VANTSGAMES/VANTS-Clipper`](https://github.com/VANTSGAMES/VANTS-Clipper)** | VANTS Clipper: Instant Replay F8, clips y Shorts (Python) | PC del jugador, dentro de VANTS PC | Tag `vX.Y.Z` → `clipper-vX.Y.Z` en Vants-Releases |
| [`feispla/Vants-Releases`](https://github.com/feispla/Vants-Releases) | Descargas públicas: instaladores, `latest.yml` y checksums | GitHub Releases | Lo rellenan los workflows de VANTS-desktop y VANTS-Clipper |
| [`feispla/vantscore`](https://github.com/feispla/vantscore) | VANTS AI: consola multiagente y AI Gateway | ai.vants.cc · gateway.vants.cc | Push a `main` → despliega ai.vants.cc |
| [`VANTSGAMES/VANTS-Bus`](https://github.com/VANTSGAMES/VANTS-Bus) | Bot de Discord `vantsbot` conectado al bus de eventos | bot.vants.cc | Push a `main` → Cloudflare Workers Builds |
| [`feispla/VANTScloud`](https://github.com/feispla/VANTScloud) | Almacén de clips de VANTS PC y Clipper | clips.vants.cc (`vants-clipper-cloud`) | Push a `main` que toque `src/` → despliega |
| [`VANTSGAMES/VANTS-faceit-webhook`](https://github.com/VANTSGAMES/VANTS-faceit-webhook) | Recibe los webhooks de FACEIT y los pasa al bus | vants.cc/api/webhooks/faceit | Push a `main` → despliega |
| [`feispla/VANTSmobile`](https://github.com/feispla/VANTSmobile) | VANTS Android nativa (Kotlin + Compose) | Móvil Android (`com.vants.app`) | CI de GitHub genera el APK |
| [`feispla/VANTSstudio`](https://github.com/feispla/VANTSstudio) | Web de servicios (creación web, soporte, asistente 24/7) | servicios.vants.cc (`vants-servicios`) | `npm run deploy` a mano |
| [`feispla/VANTStrack`](https://github.com/feispla/VANTStrack) | VANTS Track: prototipo de tracker y perfil del jugador | Local (`node server.js`) | Sin despliegue automático |

**Nombres antiguos.** GitHub redirige los nombres viejos, pero usa siempre el actual:

| Antes | Ahora |
| --- | --- |
| `VANTSGAMES/banter`, «Banter» | `VANTSGAMES/VANTS-desktop` · **VANTS PC** |
| `VANTSGAMES/VANTSbot-cf`, `VANTSGAMES/vants-bus` | `VANTSGAMES/VANTS-Bus` (Worker `vantsbot`) |
| `feispla/App-Android` | `feispla/VANTSmobile` |
| `feispla/Clipper-Releases` | `feispla/VANTScloud` (los instaladores de Clipper están en `feispla/Vants-Releases`) |
| `feispla/VANTS-servicios` | `feispla/VANTSstudio` |
| WinGet `VANTSGAMES.Banter` | WinGet `VANTSGAMES.VANTS` |
<!-- ecosistema-vants:fin -->

---

## Características

- **Instant Replay estilo Medal (`F8`, 100 % Anti-Cheat Safe):**
  - Captura por GPU con **`ddagrab` (DXGI Desktop Duplication)** y fallback `gdigrab` sin inyectar DLLs ni leer memoria del juego (seguro con **Vanguard**, **VAC**, **FACEIT AC** y **EAC**).
  - Autodetección de encoder por hardware (**NVENC**, **AMF**, **Quick Sync**) o fallback `libx264`.
  - Buffer circular de segmentos MPEG-TS de los últimos 15–120 s; al pulsar **`F8`** (configurable) vuelca el clip en milisegundos con `-c copy` sin recodificar y lo pasa al flujo 9:16.
- **Integración Medal.tv (Auto-Clipping Local API + Carpeta local + Developer API):**
  - **Auto-Clipping Local API (`POST http://localhost:12665/api/v1/event/invoke`):** dispara eventos `SaveClip` / `SaveScreenshot` directamente en tu Medal Desktop instalado usando `MEDAL_PUBLIC_KEY` (`--medal-event 1 --duration 30 --delay-ms 5000` o con hotkey global `--medal-hotkey F8`).
  - Detecta automáticamente tu carpeta local de clips de Medal (`%LOCALAPPDATA%\Medal\store\settings.json` y `%USERPROFILE%\Videos\Medal\Clips`).
  - Cliente oficial de **Medal Developer API** (`https://developers.medal.tv/v1/latest`) vía `MEDAL_API_KEY` para sincronizar clips públicos hacia `vants.cc/clips` y Discord (`--sync-medal`).
- **Auto-Editor estilo Montaje VALORANT (16:9 y 9:16, 100 % FFmpeg):**
  - Detecta beats/beat-drop de la canción y picos de acción/kill en tus clips para cortar al ritmo.
  - Aplica intro con texto **kinetic** palabra por palabra, **RGB Split** (aberración cromática), **impact flash**, **zoom punch**, motion blur suave 60fps (`tmix`), color grading vibrante, watermark del creador y outro `@AUTOR · CLIPPED WITH VANTS`.
  - Funciona en modo 1 clip (`--edit-valorant`) o montaje multi-clip automático desde tu carpeta de Medal (`--montaje-valorant`).
- **Integración SoundCloud (oEmbed sin API key + música 9:16 con ducking + API OAuth 2.1 opcional):**
  - Mezcla pistas de tu carpeta local `musica_clips/` o pistas oficialmente descargables (`downloadable: true` / Creative Commons) en el clip 9:16 con **ducking automático (`sidechaincompress`)** para que la música baje cuando hablas o disparas en el juego.
  - Consulta **SoundCloud oEmbed** (0 credenciales) para añadir automáticamente los créditos del artista y el enlace oficial en la descripción del Short/clip.
  - Soporte opcional para **SoundCloud REST API (OAuth 2.1)** con caché de token y renovación por `refresh_token` (`--soundcloud-search`).
- **Detección automática Razer Cortex / OBS / ShadowPlay:** monitorea tus carpetas de clips (VALORANT, CS2, Fortnite, etc.).
- **Optimización SEO VANTS + Publicación:** consulta `https://int.vants.cc/clips/seo`, respeta cuotas diarias (`PASE S4`, `VANTS PRO`, `VANTS CREATOR`, `SOCIO VANTS`), sube a YouTube Shorts (scopes mínimos `youtube.readonly` y `youtube.upload`) y avisa en Discord vía `https://bot.vants.cc`.

---

## Instalación

### Instalador rápido Windows (PowerShell, repo público de releases)
```powershell
irm https://raw.githubusercontent.com/feispla/Vants-Releases/main/install.ps1 | iex
```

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
| `MEDAL_PUBLIC_KEY` | Opcional: `publicKey` de Medal Auto-Clipping Portal para disparar clips en `localhost:12665` |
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
# 1. Diagnóstico completo (FFmpeg, GPU, Instant Replay, Medal localhost:12665, Editor VALORANT, SoundCloud)
python vants_clipper.py --chequeo

# 2. Disparar un evento de prueba a tu Medal Desktop instalado (requiere MEDAL_PUBLIC_KEY y Medal grabando)
python vants_clipper.py --medal-event 1 --event-name "Clutch VALORANT" --duration 30 --delay-ms 5000

# 3. Editar 1 clip estilo VALORANT (RGB split + flash + zoom punch + intro kinetic + outro VANTS)
python vants_clipper.py --edit-valorant "clip.mp4" --music "musica_clips/beat.mp3" --formato 16:9 --autor "@FEISS"

# 4. Crear un montaje VALORANT multi-clip sincronizado al beat desde tu carpeta de Medal
python vants_clipper.py --montaje-valorant "C:\Users\TU_USUARIO\Videos\Medal\Clips" --music "musica_clips/beat.mp3" --formato 16:9 --intro-texto "VANTS CLUTCH MODE ON" --autor "@FEISS"

# 5. Modo completo con Instant Replay estilo Medal (pulsa F8 para guardar los últimos 30s)
python vants_clipper.py --instant-replay --hotkey F8

# 6. Ver dispositivos de audio de Windows para configurar audio_dispositivo / mic_dispositivo
python vants_clipper.py --listar-audio

# 7. Sincronizar clips públicos desde Medal Developer API (requiere MEDAL_API_KEY + medal.user_id)
python vants_clipper.py --sync-medal

# 8. Obtener metadatos y crédito DMCA-safe de un track en SoundCloud (sin API key)
python vants_clipper.py --soundcloud-info "https://soundcloud.com/artista/pista"

# 9. Buscar pistas descargables en SoundCloud API (requiere SOUNDCLOUD_CLIENT_ID y SECRET)
python vants_clipper.py --soundcloud-search "phonk gaming"
```

## Pruebas locales

```bash
python3 -m py_compile vants_clipper.py instant_replay.py medal_client.py soundcloud_client.py valorant_editor.py
python3 -m unittest test_vants_clipper.py -v
```

---

## Enlaces oficiales (`vants.cc`)

- **Web oficial:** https://vants.cc
- **Integraciones API:** https://int.vants.cc
- **Bot Discord:** https://bot.vants.cc
- **App PC (`VANTS.exe`):** https://github.com/VANTSGAMES/VANTS-desktop
