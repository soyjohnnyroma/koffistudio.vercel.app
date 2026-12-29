# KOFFI 05 | PANEL DE ESTADO E INICIO R2
# Diagnóstico de solo lectura. No instala paquetes, no carga el modelo,
# no genera audio y no consume GPU. Ejecutar después de activar el acelerador.

from pathlib import Path
import importlib.util
import shutil
import json

print("=" * 72)
print("KOFFI 05 | PANEL DE ESTADO E INICIO R2")
print("=" * 72)

def _koffi_module_ok(name):
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False

def _koffi_global_ok(name):
    return name in globals() and globals().get(name) is not None

def _koffi_print(label, ok, detail=""):
    state = "OK" if ok else "FALTA"
    print(f"{state:6} | {label}" + (f" | {detail}" if detail else ""))

# 1. Entorno y GPU
try:
    import torch
    _koffi_print("PyTorch", True, torch.__version__)
    _koffi_print("CUDA", bool(torch.cuda.is_available()), str(torch.version.cuda))
    if torch.cuda.is_available():
        _koffi_print("GPU", True, torch.cuda.get_device_name(0))
except Exception as error:
    torch = None
    _koffi_print("PyTorch/CUDA", False, type(error).__name__ + ": " + str(error)[:140])

# 2. Dependencias Python
modules = [
    "torchaudio", "transformers", "diffusers", "safetensors",
    "librosa", "soundfile", "numpy", "perth", "conformer",
    "s3tokenizer", "fastapi", "pydantic", "uvicorn", "requests",
    "multipart", "PIL"
]
print("\nDEPENDENCIAS PYTHON")
for module in modules:
    _koffi_print(module, _koffi_module_ok(module))

# 3. Recursos persistentes de Kaggle
MODEL_DIR = Path(
    "/kaggle/input/notebooks/johnnyroma/"
    "koffi-03-auditor-a-t-cnica-profunda-chatterbox/"
    "KOFFI_03_Chatterbox_Modelo"
)
SOURCE_ROOT = Path(
    "/kaggle/input/notebooks/johnnyroma/"
    "koffi-01-recuperaci-n-chatterbox-latam/"
    "Koffi_Chatterbox_Rescate/fuentes_space"
)
CHATTERBOX_SRC = SOURCE_ROOT / "chatterbox" / "src"
AUDIO_REF = Path(
    "/kaggle/input/datasets/johnnyroma/sec-koffi/sec_koffi.mp3"
)
required_files = [
    "ve.pt",
    "grapheme_mtl_merged_expanded_v1.json",
    "conds.pt",
    "t3_es_mx_latam.safetensors",
    "s3gen_v3.pt",
]
print("\nRECURSOS")
_koffi_print("Código fuente Chatterbox", CHATTERBOX_SRC.is_dir(), str(CHATTERBOX_SRC))
_koffi_print("Referencia SEC-KOFFI", AUDIO_REF.is_file(), str(AUDIO_REF))
for filename in required_files:
    path = MODEL_DIR / filename
    _koffi_print("Modelo: " + filename, path.is_file(),
                 f"{path.stat().st_size:,} bytes" if path.is_file() else str(path))

# 4. Objetos y funciones en memoria
print("\nOBJETOS FUNCIONALES EN MEMORIA")
for name in [
    "ChatterboxTTS",
    "modelo_koffi",
    "KoffiVoiceRequestV1",
    "adaptar_solicitud_koffi05",
    "segmentar_texto_narrativo_v3_revision6_1",
    "generar_narracion_segmentada_koffi05",
    "app_chatterbox",
]:
    exists = _koffi_global_ok(name)
    detail = ""
    if name == "modelo_koffi" and exists:
        detail = "condiciones vocales preparadas: " + str(getattr(modelo_koffi, "conds", None) is not None)
    _koffi_print(name, exists, detail)

# 5. Servidor local y rutas
print("\nAPI CHATTERBOX")
app = globals().get("app_chatterbox")
route_paths = sorted({
    getattr(route, "path", "")
    for route in getattr(app, "routes", [])
})
for route in ["/health", "/generate", "/render", "/render-v2"]:
    _koffi_print("Ruta " + route, route in route_paths)

server = globals().get("koffi_chatterbox_server")
thread = globals().get("koffi_chatterbox_thread")
_koffi_print("Uvicorn iniciado", bool(getattr(server, "started", False)))
_koffi_print("Hilo del servidor", bool(thread and thread.is_alive()))

try:
    import requests
    local_response = requests.get("http://127.0.0.1:8765/health", timeout=4)
    local_ok = local_response.status_code == 200 and local_response.json().get("status") == "ready"
    _koffi_print("Health local :8765", local_ok, f"HTTP {local_response.status_code}")
    if local_ok:
        print("Estado local:", json.dumps(local_response.json(), ensure_ascii=False))
except Exception as error:
    _koffi_print("Health local :8765", False, type(error).__name__ + ": " + str(error)[:140])

# 6. Túnel público
public_url = (
    globals().get("KOFFI_CHATTERBOX_PUBLIC_URL")
    or globals().get("NGROK_DOMAIN")
    or "https://kitten-reunion-schilling.ngrok-free.dev"
)
if not str(public_url).startswith("http"):
    public_url = "https://" + str(public_url)
try:
    tunnel_process = globals().get("koffi_ngrok_process")
    cloudflared_process = globals().get("koffi_cloudflared_process")
    tunnel_alive = bool(
        (tunnel_process and tunnel_process.poll() is None)
        or (cloudflared_process and cloudflared_process.poll() is None)
    )
    _koffi_print("Proceso de túnel", tunnel_alive)
    public_response = requests.get(
        public_url.rstrip("/") + "/health",
        headers={"ngrok-skip-browser-warning": "1"},
        timeout=8
    )
    public_ok = public_response.status_code == 200 and public_response.json().get("status") == "ready"
    _koffi_print("Health público", public_ok, f"HTTP {public_response.status_code} · {public_url}")
except Exception as error:
    _koffi_print("Health público", False, type(error).__name__ + ": " + str(error)[:140])

# 7. Herramientas de montaje
print("\nMONTAJE")
_koffi_print("FFmpeg", bool(shutil.which("ffmpeg")), shutil.which("ffmpeg") or "")
_koffi_print("FFprobe", bool(shutil.which("ffprobe")), shutil.which("ffprobe") or "")
_koffi_print("Pillow", _koffi_module_ok("PIL"))

# 8. Cierre operativo
print("\nDECISIÓN DE RECUPERACIÓN")
model_ready = (
    _koffi_global_ok("modelo_koffi")
    and getattr(globals().get("modelo_koffi"), "conds", None) is not None
)
if model_ready:
    print("MODELO Y REFERENCIA LISTOS: NO EJECUTAR LA CELDA DE CARGA.")
else:
    print("MODELO NO PREPARADO: recuperar dependencias/importaciones y cargar solo cuando falte.")
if "/render-v2" not in route_paths:
    print("RENDER R2 PENDIENTE: ejecutar KOFFI_05_RENDER_R2.py después de recuperar app_chatterbox.")
else:
    print("RENDER R2 REGISTRADO.")
print("Este panel no instaló paquetes, no cargó Chatterbox, no generó audio y no utilizó la GPU.")
print("=" * 72)
