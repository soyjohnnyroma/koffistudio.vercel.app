# KOFFI 05 | CHATTERBOX API R1
# Celda adicional para el final del notebook KOFFI 05.
# Requiere que ya estén definidos y validados:
# KoffiVoiceRequestV1, adaptar_solicitud_koffi05,
# generar_narracion_segmentada_koffi05 y modelo_koffi.
# No modifica el contrato, el segmentador R6.1 ni los WAV históricos.

from pathlib import Path
from threading import Lock, Thread
from contextlib import suppress
from uuid import uuid4
from datetime import datetime, timezone
from typing import Optional, List
import secrets
import hashlib
import subprocess
import time
import re
import os
import shutil
import tempfile
import math
import textwrap
import sys
import importlib.util

if importlib.util.find_spec('multipart') is None:
    subprocess.check_call([sys.executable, '-m', 'pip', 'install', '-q', 'python-multipart'])

import requests
import torch
import uvicorn
from fastapi import FastAPI, Header, HTTPException, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

# 1. Verificar dependencias funcionales sin volver a cargar el modelo.
for nombre in (
    "KoffiVoiceRequestV1",
    "adaptar_solicitud_koffi05",
    "generar_narracion_segmentada_koffi05",
    "modelo_koffi",
):
    if nombre not in globals():
        raise RuntimeError(
            f"Falta {nombre}. Ejecuta primero las celdas funcionales de KOFFI 05."
        )

if modelo_koffi is None or getattr(modelo_koffi, "conds", None) is None:
    raise RuntimeError(
        "Chatterbox o la referencia vocal SEC-KOFFI no están preparados."
    )

# 2. Credencial: preferir un secreto persistente de Kaggle.
# Configurar una sola vez en Kaggle > Add-ons > Secrets:
# nombre: KOFFI_CHATTERBOX_TOKEN
# valor: cadena privada aleatoria de al menos 32 caracteres.
# Si todavía no existe, se crea una credencial provisional para esta sesión.
KOFFI_CHATTERBOX_TOKEN_SOURCE = "KAGGLE_SECRET"
try:
    from kaggle_secrets import UserSecretsClient
    KOFFI_CHATTERBOX_TOKEN = UserSecretsClient().get_secret(
        "KOFFI_CHATTERBOX_TOKEN"
    )
    if not KOFFI_CHATTERBOX_TOKEN or len(KOFFI_CHATTERBOX_TOKEN) < 32:
        raise ValueError("El secreto KOFFI_CHATTERBOX_TOKEN no existe o es demasiado corto.")
except Exception:
    KOFFI_CHATTERBOX_TOKEN = secrets.token_urlsafe(36)
    KOFFI_CHATTERBOX_TOKEN_SOURCE = "TEMPORAL"
KOFFI_CHATTERBOX_OUTPUT = Path("/kaggle/working/KOFFI_05_Resultados")
KOFFI_CHATTERBOX_OUTPUT.mkdir(parents=True, exist_ok=True)
KOFFI_CHATTERBOX_LOCK = Lock()

# 3. API independiente: conserva intacta la API de diagnóstico anterior.
app_chatterbox = FastAPI(
    title="KOFFI Studio | Chatterbox LATAM",
    version="1.0.0",
    description="API privada de inferencia vocal KOFFI 05"
)

KOFFI_ALLOWED_ORIGINS = [
    "https://koffistudiovercelapp-git-dev-soyjohnnyroma.vercel.app",
    "https://koffistudio.vercel.app",
]

app_chatterbox.add_middleware(
    CORSMiddleware,
    allow_origins=KOFFI_ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
    expose_headers=[
        "Content-Disposition",
        "X-Koffi-Request-Id",
        "X-Koffi-Segments",
        "X-Koffi-Sample-Rate",
    ],
)

def _koffi_remove_after_response(path):
    with suppress(FileNotFoundError, PermissionError):
        Path(path).unlink()

@app_chatterbox.get("/health")
def chatterbox_health():
    modelo = globals().get("modelo_koffi")
    return {
        "service": "KOFFI Chatterbox LATAM",
        "status": (
            "ready"
            if modelo is not None and getattr(modelo, "conds", None) is not None
            else "unavailable"
        ),
        "model_loaded": modelo is not None,
        "voice_reference_prepared": (
            modelo is not None and getattr(modelo, "conds", None) is not None
        ),
        "gpu_available": bool(torch.cuda.is_available()),
        "sample_rate": int(getattr(modelo, "sr", 24000)) if modelo is not None else None,
        "segmentation_profile": KOFFI_SEGMENTATION_PROFILE_V1,
        "voice_profile": KOFFI_VOICE_PROFILE_V1,
    }

@app_chatterbox.post("/generate")
def chatterbox_generate(
    solicitud: KoffiVoiceRequestV1,
    authorization: Optional[str] = Header(default=None),
):
    esperado = "Bearer " + KOFFI_CHATTERBOX_TOKEN
    if not authorization or not secrets.compare_digest(authorization, esperado):
        raise HTTPException(status_code=401, detail="Credencial de KOFFI no válida.")

    modelo = globals().get("modelo_koffi")
    if modelo is None or getattr(modelo, "conds", None) is None:
        raise HTTPException(
            status_code=503,
            detail="Chatterbox o la referencia vocal no están preparados.",
        )

    # Evita dos inferencias simultáneas sobre el mismo modelo/GPU.
    if not KOFFI_CHATTERBOX_LOCK.acquire(blocking=False):
        raise HTTPException(
            status_code=409,
            detail="El motor está ocupado con otra generación. Inténtalo de nuevo.",
        )

    destino = KOFFI_CHATTERBOX_OUTPUT / (
        "KOFFI_05_API_" + uuid4().hex + ".wav"
    )

    try:
        preparado = adaptar_solicitud_koffi05(solicitud)
        if not preparado.get("reconstruccion_integra"):
            raise RuntimeError("La segmentación no superó la validación de integridad.")

        resultado = generar_narracion_segmentada_koffi05(
            segments=preparado["fragmentos"],
            output_path=destino,
        )

        if not destino.is_file() or destino.stat().st_size <= 44:
            raise RuntimeError("El generador no produjo un WAV válido.")

        return FileResponse(
            path=str(destino),
            media_type="audio/wav",
            filename="KOFFI_Chatterbox_" + solicitud.requestId[:48] + ".wav",
            headers={
                "X-Koffi-Request-Id": solicitud.requestId,
                "X-Koffi-Segments": str(resultado["fragmentos"]),
                "X-Koffi-Sample-Rate": str(resultado["sample_rate"]),
                "Cache-Control": "no-store",
            },
            background=BackgroundTask(_koffi_remove_after_response, str(destino)),
        )

    except HTTPException:
        raise
    except Exception as error:
        _koffi_remove_after_response(str(destino))
        raise HTTPException(
            status_code=500,
            detail="Falló la generación Chatterbox: " + str(error)[:400],
        )
    finally:
        KOFFI_CHATTERBOX_LOCK.release()


@app_chatterbox.post("/render")
@app_chatterbox.post("/render-v2")
async def chatterbox_render_video(
    images: List[UploadFile] = File(...),
    audio: UploadFile = File(...),
    script: str = Form(...),
    projectId: str = Form("koffi-personal-production"),
    aspectRatio: str = Form("9:16"),
    scriptRevision: str = Form(""),
    audioScriptRevision: str = Form(""),
    scriptTextSha256: str = Form(""),
    audioScriptTextSha256: str = Form(""),
    audioSource: str = Form(""),
    audioCorrespondenceStatus: str = Form(""),
    audioUserConfirmationAt: str = Form(""),
    audioSha256: str = Form(""),
    audioConfirmationAudioSha256: str = Form(""),
    sceneWeights: str = Form("[]"),
    brandText: str = Form("ser estoico canal"),
    authorization: Optional[str] = Header(default=None),
):
    """Render automático vertical: imágenes elegidas + WAV + subtítulos estimados."""
    esperado = "Bearer " + KOFFI_CHATTERBOX_TOKEN
    if not authorization or not secrets.compare_digest(authorization, esperado):
        raise HTTPException(status_code=401, detail="Credencial de KOFFI no válida.")
    if aspectRatio != "9:16":
        raise HTTPException(status_code=400, detail="R2 admite únicamente formato vertical 9:16.")
    # Canonicalización idéntica a la del frontend antes de validar SHA-256.
    import unicodedata
    script = unicodedata.normalize("NFC", script.replace("\r\n", "\n").replace("\r", "\n")).strip()
    script_hash = hashlib.sha256(script.encode("utf-8")).hexdigest()
    if not scriptTextSha256 or not secrets.compare_digest(script_hash, scriptTextSha256):
        raise HTTPException(status_code=409, detail="La huella SHA-256 del guion no coincide con el texto recibido.")
    if audioSource != "chatterbox-generation":
        raise HTTPException(status_code=409, detail="La locución no está identificada como generación Chatterbox.")
    if audioCorrespondenceStatus == "technically-verified":
        if not audioScriptRevision or audioScriptRevision != scriptRevision or not audioScriptTextSha256 or not secrets.compare_digest(audioScriptTextSha256, script_hash):
            raise HTTPException(status_code=409, detail="La verificación técnica de la locución no es válida.")
    elif audioCorrespondenceStatus == "user-confirmed-not-technically-verified":
        if not audioUserConfirmationAt or len(audioSha256) != 64 or not secrets.compare_digest(audioSha256, audioConfirmationAudioSha256):
            raise HTTPException(status_code=409, detail="La confirmación del usuario no corresponde al WAV enviado.")
        try:
            datetime.fromisoformat(audioUserConfirmationAt.replace("Z", "+00:00"))
        except Exception:
            raise HTTPException(status_code=400, detail="La fecha de confirmación de la locución no es válida.")
    else:
        raise HTTPException(status_code=409, detail="Falta una correspondencia válida entre el guion y la locución.")
    if not 1 <= len(images) <= 18:
        raise HTTPException(status_code=400, detail="Selecciona entre 1 y 18 imágenes.")
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise HTTPException(status_code=503, detail="FFmpeg/FFprobe no están disponibles en este runtime de Kaggle.")
    work = Path(tempfile.mkdtemp(prefix="koffi_render_"))
    try:
        audio_path = work / "voice.wav"
        audio_bytes = await audio.read()
        if len(audio_bytes) < 44 or len(audio_bytes) > 120 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="El WAV está vacío o supera 120 MB.")
        audio_path.write_bytes(audio_bytes)
        probe = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(audio_path)],
            capture_output=True, text=True, timeout=30
        )
        if probe.returncode != 0:
            raise HTTPException(status_code=400, detail="No se pudo leer la duración del WAV.")
        total_duration = float(probe.stdout.strip())
        if not math.isfinite(total_duration) or total_duration <= 0 or total_duration > 3600:
            raise HTTPException(status_code=400, detail="Duración de audio no válida (máximo 60 minutos).")
        image_paths = []
        for index, upload in enumerate(images):
            data = await upload.read()
            if not data or len(data) > 30 * 1024 * 1024:
                raise HTTPException(status_code=400, detail=f"Imagen {index+1} vacía o superior a 30 MB.")
            suffix = ".jpg" if (upload.content_type or "").lower() in ("image/jpeg","image/jpg") else ".png"
            path = work / f"image_{index:02d}{suffix}"
            path.write_bytes(data)
            image_paths.append(path)
        segment_duration = total_duration / len(image_paths)
        segments = []
        for index, image_path in enumerate(image_paths):
            segment = work / f"segment_{index:02d}.mp4"
            duration = segment_duration if index < len(image_paths)-1 else total_duration - segment_duration*(len(image_paths)-1)
            frames = max(1, int(math.ceil(duration * 30)))
            vf = (
                "scale=1080:1920:force_original_aspect_ratio=increase,"
                "crop=1080:1920,"
                "zoompan=z='max(1.0,1.07-on*0.00045)':"
                "x='iw/2-(iw/zoom/2)+sin(on/90)*4':y='ih/2-(ih/zoom/2)+cos(on/120)*3':"
                f"d=1:s=1080x1920:fps=30,trim=duration={duration:.4f},setpts=PTS-STARTPTS,format=yuv420p"
            )
            command = [
                ffmpeg, "-y", "-loop", "1", "-framerate", "30", "-i", str(image_path),
                "-t", f"{duration:.4f}", "-vf", vf, "-an", "-c:v", "libx264",
                "-preset", "veryfast", "-crf", "24", "-r", "30", str(segment)
            ]
            result = subprocess.run(command, capture_output=True, text=True, timeout=max(180, int(duration*30)))
            if result.returncode != 0 or not segment.is_file():
                raise RuntimeError("FFmpeg no pudo procesar la escena " + str(index+1) + ": " + result.stderr[-700:])
            segments.append(segment)
        concat_file = work / "concat.txt"
        concat_file.write_text("".join("file '" + str(path).replace("'","'\\''") + "'\n" for path in segments), encoding="utf-8")
        silent_video = work / "joined.mp4"
        join = subprocess.run(
            [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(concat_file), "-c", "copy", str(silent_video)],
            capture_output=True, text=True, timeout=180
        )
        if join.returncode != 0:
            raise RuntimeError("No se pudieron unir las escenas: " + join.stderr[-700:])
        # Subtítulos automáticos de primera versión: fragmentos del guion distribuidos
        # proporcionalmente sobre la duración medida del audio. No equivalen a ASR Whisper.
        sentences = [x.strip() for x in re.split(r"(?<=[.!?])\s+", script.strip()) if x.strip()]
        chunks = []
        for sentence in sentences:
            words = sentence.split()
            for start in range(0, len(words), 5):
                chunks.append(" ".join(words[start:start+5]).lower())
        if not chunks:
            chunks = ["ser estoico canal"]
        weights = [max(1, len(x.split())) for x in chunks]
        weight_total = sum(weights)
        def stamp(value):
            millis = max(0, int(round(value*1000)))
            h, rem = divmod(millis, 3600000); m, rem = divmod(rem, 60000); sec, ms = divmod(rem, 1000)
            return f"{h:02d}:{m:02d}:{sec:02d},{ms:03d}"
        cursor = 0.0
        srt_lines = []
        for idx, (chunk, weight) in enumerate(zip(chunks, weights), 1):
            start_time = cursor
            end_time = total_duration if idx == len(chunks) else cursor + total_duration * weight / weight_total
            srt_lines.extend([str(idx), f"{stamp(start_time)} --> {stamp(end_time)}", textwrap.fill(chunk, 34), ""])
            cursor = end_time
        srt_path = work / "subtitles.srt"
        srt_path.write_text("\n".join(srt_lines), encoding="utf-8")
        output_path = work / "KOFFI_VIDEO_9x16.mp4"
        filters = subprocess.run([ffmpeg, "-hide_banner", "-filters"], capture_output=True, text=True, timeout=20)
        has_subtitles = " subtitles " in filters.stdout or " subtitles " in filters.stderr
        if has_subtitles:
            subtitle_filter = "subtitles=" + str(srt_path).replace("\\", "/").replace(":", "\\:")
            subtitle_filter += ":force_style='FontName=Arial,FontSize=22,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BorderStyle=1,Outline=1,Shadow=0,Alignment=5,MarginV=0'"
            final_cmd = [ffmpeg, "-y", "-i", str(silent_video), "-i", str(audio_path), "-vf", subtitle_filter + ",noise=alls=3:allf=t+u,drawbox=x='mod(t*21+130,1080)':y='mod(t*33+500,1920)':w=2:h=2:color=white@0.30:t=fill,drawbox=x='mod(t*13+720,1080)':y='mod(t*19+180,1920)':w=2:h=2:color=white@0.22:t=fill,drawbox=x='mod(t*9+360,1080)':y='mod(t*27+980,1920)':w=3:h=3:color=white@0.18:t=fill,drawtext=text='ser estoico canal':fontcolor=white@0.72:fontsize=22:x=w-tw-42:y=48", "-map", "0:v:0", "-map", "1:a:0", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-c:a", "aac", "-b:a", "192k", "-t", f"{total_duration:.3f}", "-movflags", "+faststart", str(output_path)]
        else:
            final_cmd = [ffmpeg, "-y", "-i", str(silent_video), "-i", str(audio_path), "-vf", "noise=alls=3:allf=t+u,drawbox=x='mod(t*21+130,1080)':y='mod(t*33+500,1920)':w=2:h=2:color=white@0.30:t=fill,drawbox=x='mod(t*13+720,1080)':y='mod(t*19+180,1920)':w=2:h=2:color=white@0.22:t=fill,drawbox=x='mod(t*9+360,1080)':y='mod(t*27+980,1920)':w=3:h=3:color=white@0.18:t=fill,drawtext=text='ser estoico canal':fontcolor=white@0.72:fontsize=22:x=w-tw-42:y=48", "-map", "0:v:0", "-map", "1:a:0", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-c:a", "aac", "-b:a", "192k", "-t", f"{total_duration:.3f}", "-movflags", "+faststart", str(output_path)]
        final = subprocess.run(final_cmd, capture_output=True, text=True, timeout=max(300, int(total_duration*40)))
        if final.returncode != 0 or not output_path.is_file() or output_path.stat().st_size < 2048:
            raise RuntimeError("Falló la exportación MP4: " + final.stderr[-1000:])
        return FileResponse(
            path=str(output_path), media_type="video/mp4",
            filename="KOFFI_" + re.sub(r"[^a-zA-Z0-9_-]", "_", projectId)[:40] + "_VIDEO_9x16.mp4",
            headers={"X-Koffi-Render-Scenes": str(len(images)), "X-Koffi-Render-Duration": f"{total_duration:.2f}", "X-Koffi-Subtitles": "estimated" if has_subtitles else "not-burned"},
            background=BackgroundTask(shutil.rmtree, str(work), True),
        )
    except HTTPException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    except Exception as error:
        shutil.rmtree(work, ignore_errors=True)
        raise HTTPException(status_code=500, detail="Falló el renderizado: " + str(error)[:1200])


# 4. Iniciar el servidor local de Kaggle.
with suppress(Exception):
    if globals().get("koffi_chatterbox_server") is not None:
        koffi_chatterbox_server.should_exit = True
    if globals().get("koffi_cloudflared_process") is not None:
        koffi_cloudflared_process.terminate()

koffi_chatterbox_config = uvicorn.Config(
    app_chatterbox,
    host="127.0.0.1",
    port=8765,
    log_level="warning",
)
koffi_chatterbox_server = uvicorn.Server(koffi_chatterbox_config)
koffi_chatterbox_thread = Thread(
    target=koffi_chatterbox_server.run,
    daemon=True,
)
koffi_chatterbox_thread.start()

# 5. Crear un túnel HTTPS temporal gratuito de Cloudflare.
# Kaggle debe tener Internet activado para descargar cloudflared y abrir el túnel.
cloudflared_bin = Path("/kaggle/working/cloudflared")
if not cloudflared_bin.is_file():
    descarga = requests.get(
        "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64",
        timeout=120,
    )
    descarga.raise_for_status()
    cloudflared_bin.write_bytes(descarga.content)
    cloudflared_bin.chmod(0o755)

koffi_tunnel_log = Path("/kaggle/working/KOFFI_05_cloudflared.log")
with koffi_tunnel_log.open("w", encoding="utf-8") as log_file:
    koffi_cloudflared_process = subprocess.Popen(
        [
            str(cloudflared_bin),
            "tunnel",
            "--url",
            "http://127.0.0.1:8765",
            "--no-autoupdate",
        ],
        stdout=log_file,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )

KOFFI_CHATTERBOX_PUBLIC_URL = None
for _ in range(60):
    time.sleep(1)
    contenido_log = (
        koffi_tunnel_log.read_text(encoding="utf-8", errors="ignore")
        if koffi_tunnel_log.exists()
        else ""
    )
    coincidencia = re.search(
        r"https://[a-z0-9-]+\.trycloudflare\.com",
        contenido_log,
    )
    if coincidencia:
        KOFFI_CHATTERBOX_PUBLIC_URL = coincidencia.group(0)
        break
    if koffi_cloudflared_process.poll() is not None:
        break

if not KOFFI_CHATTERBOX_PUBLIC_URL:
    raise RuntimeError(
        "No se pudo abrir el túnel HTTPS. Comprueba que Internet esté activado "
        "en Kaggle y revisa /kaggle/working/KOFFI_05_cloudflared.log."
    )

# 6. Comprobación local de disponibilidad.
respuesta_local = requests.get(
    "http://127.0.0.1:8765/health",
    timeout=20,
)
respuesta_local.raise_for_status()
estado_local = respuesta_local.json()

print("=" * 68)
print("KOFFI STUDIO | CHATTERBOX LATAM API R1")
print("=" * 68)
print("API:", KOFFI_CHATTERBOX_PUBLIC_URL)
print("Estado:", estado_local["status"])
print("Modelo:", estado_local["model_loaded"])
print("Referencia SEC-KOFFI:", estado_local["voice_reference_prepared"])
print("GPU:", estado_local["gpu_available"])
print("Frecuencia:", estado_local["sample_rate"], "Hz")
print("Segmentación:", estado_local["segmentation_profile"])
print("Servidor: ACTIVO")
print("Ruta de generación: /generate")
print("")
print("URL PARA KOFFI STUDIO:")
print(KOFFI_CHATTERBOX_PUBLIC_URL)
print("")
print("Credencial:", KOFFI_CHATTERBOX_TOKEN_SOURCE)
if KOFFI_CHATTERBOX_TOKEN_SOURCE == "TEMPORAL":
    print("TOKEN PROVISIONAL (solo esta sesión):")
    print(KOFFI_CHATTERBOX_TOKEN)
    print("Para estabilizarlo, guárdalo una sola vez en Kaggle > Add-ons > Secrets")
    print("con el nombre KOFFI_CHATTERBOX_TOKEN y vuelve a ejecutar esta celda.")
else:
    print("Token persistente cargado desde Kaggle Secrets; no se imprime por seguridad.")
print("")
print("IMPORTANTE: el Quick Tunnel trycloudflare.com cambia al reiniciar.")
print("Mantén este notebook activo mientras generas la locución.")
print("=" * 68)
