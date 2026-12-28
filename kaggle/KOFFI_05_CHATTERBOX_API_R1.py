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
from typing import Optional
import secrets
import subprocess
import time
import re
import os

import requests
import torch
import uvicorn
from fastapi import FastAPI, Header, HTTPException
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
