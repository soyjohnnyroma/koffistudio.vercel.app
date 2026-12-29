# KOFFI 05 | RENDERIZADOR FFmpeg R2
# Ruta adicional /render-v2. No reemplaza /generate, el contrato V1,
# el segmentador R6.1 ni el modelo Chatterbox cargado.
# Ejecutar esta celda DESPUÉS de que app_chatterbox esté activa.

import json
import math
import re
import shutil
import subprocess
import tempfile
import hashlib
import secrets
import textwrap
import unicodedata
from pathlib import Path
from typing import List, Optional

from fastapi import UploadFile, File, Form, Header, HTTPException
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

if "app_chatterbox" not in globals():
    raise RuntimeError("No existe app_chatterbox. No se ha registrado el renderizador R2.")
if "KOFFI_CHATTERBOX_TOKEN" not in globals() or not KOFFI_CHATTERBOX_TOKEN:
    raise RuntimeError("No está disponible el token privado de KOFFI. No se ha registrado el renderizador R2.")

def _koffi_caption_chunks_r2(
    script: str, max_words: int = 4, max_chars: int = 30
) -> list[str]:
    # Fragmentos breves: cada subtítulo cabe en una sola línea.
    units = [
        unit.strip()
        for unit in re.split(r"(?<=[.!?…])\s+|(?<=[,;:])\s+", script.strip())
        if unit.strip()
    ]
    chunks = []
    for unit in units:
        current = []
        for word in unit.split():
            candidate = " ".join(current + [word])
            if current and (len(current) >= max_words or len(candidate) > max_chars):
                chunks.append(" ".join(current).strip().lower())
                current = [word]
            else:
                current.append(word)
        if current:
            chunks.append(" ".join(current).strip().lower())
    return chunks

def _koffi_srt_stamp_r2(seconds: float):
    millis = max(0, int(round(seconds * 1000)))
    hours, remainder = divmod(millis, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, ms = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"

async def _koffi_render_video_r2(
    images: List[UploadFile] = File(...),
    audio: UploadFile = File(...),
    script: str = Form(...),
    projectId: str = Form("koffi-personal-production"),
    aspectRatio: str = Form("9:16"),
    sceneWeights: str = Form("[]"),
    brandText: str = Form("ser estoico canal"),
    scriptRevision: str = Form(...),
    audioScriptRevision: str = Form(""),
    scriptTextSha256: str = Form(...),
    audioScriptTextSha256: str = Form(""),
    audioSource: str = Form(...),
    audioCorrespondenceStatus: str = Form(""),
    audioUserConfirmationAt: str = Form(""),
    audioSha256: str = Form(""),
    audioConfirmationAudioSha256: str = Form(""),
    authorization: Optional[str] = Header(default=None),
):
    expected = "Bearer " + KOFFI_CHATTERBOX_TOKEN
    if not authorization or not secrets.compare_digest(authorization, expected):
        raise HTTPException(status_code=401, detail="Credencial de KOFFI no válida.")

    if aspectRatio != "9:16":
        raise HTTPException(status_code=400, detail="R2 admite únicamente formato vertical 9:16.")
    if brandText.strip().lower() != "ser estoico canal":
        raise HTTPException(status_code=400, detail="La marca debe ser exactamente «ser estoico canal».")
    if audioSource != "chatterbox-generation":
        raise HTTPException(status_code=409, detail="El audio no fue generado desde KOFFI Studio.")
    # Misma canonicalización que sha256Text() en index.html: LF + Unicode NFC.
    canonical_script = script.replace("\r\n", "\n").replace("\r", "\n")
    canonical_script = unicodedata.normalize("NFC", canonical_script)
    expected_hash = hashlib.sha256(canonical_script.encode("utf-8")).hexdigest()
    # Compatibilidad con clientes anteriores que calculaban SHA-256 sobre el texto
    # UTF-8 original, sin canonicalizar saltos de línea/Unicode. Ambos hashes
    # siguen verificando exactamente el texto recibido en esta misma petición.
    raw_hash = hashlib.sha256(script.encode("utf-8")).hexdigest()
    if not re.fullmatch(r"[0-9a-f]{64}", scriptTextSha256 or ""):
        raise HTTPException(status_code=400, detail="La huella del guion no tiene un formato válido.")
    if not (secrets.compare_digest(expected_hash, scriptTextSha256)
            or secrets.compare_digest(raw_hash, scriptTextSha256)):
        raise HTTPException(status_code=409, detail="La huella del texto recibido no coincide con el guion enviado.")

    # Contrato compartido con index.html: aceptar verificación técnica automática
    # o confirmación explícita ya registrada por KOFFI para este WAV concreto.
    if audioCorrespondenceStatus == "technically-verified":
        if (not scriptRevision or scriptRevision != audioScriptRevision
                or not audioScriptTextSha256
                or not secrets.compare_digest(scriptTextSha256, audioScriptTextSha256)):
            raise HTTPException(status_code=409, detail="La verificación técnica de la locución no es válida.")
    elif audioCorrespondenceStatus == "user-confirmed-not-technically-verified":
        if (not audioUserConfirmationAt
                or not re.fullmatch(r"[0-9a-f]{64}", audioSha256 or "")
                or not secrets.compare_digest(audioSha256, audioConfirmationAudioSha256 or "")):
            raise HTTPException(status_code=409, detail="La confirmación registrada no corresponde al WAV enviado.")
    else:
        raise HTTPException(status_code=409, detail="Falta una correspondencia válida entre el guion y la locución.")

    if not 1 <= len(images) <= 18:
        raise HTTPException(status_code=400, detail="Selecciona entre 1 y 18 imágenes.")
    if not script.strip() or len(script) > 50_000:
        raise HTTPException(status_code=400, detail="El guion está vacío o supera el límite de 50.000 caracteres.")

    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise HTTPException(status_code=503, detail="FFmpeg/FFprobe no están disponibles en este runtime de Kaggle.")

    try:
        raw_weights = json.loads(sceneWeights)
        if not isinstance(raw_weights, list) or len(raw_weights) != len(images):
            raise ValueError("La cantidad de pesos no coincide con las imágenes.")
        weights = [float(value) for value in raw_weights]
        if any(not math.isfinite(value) or value <= 0 for value in weights):
            raise ValueError("Los pesos deben ser números positivos.")
    except Exception as error:
        raise HTTPException(status_code=400, detail="Pesos de escenas no válidos: " + str(error)[:180])

    work = Path(tempfile.mkdtemp(prefix="koffi_render_r2_"))
    try:
        audio_path = work / "voice.wav"
        audio_bytes = await audio.read()
        if len(audio_bytes) < 44 or len(audio_bytes) > 120 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="El WAV está vacío o supera 120 MB.")
        audio_path.write_bytes(audio_bytes)

        probe = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(audio_path)],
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
                raise HTTPException(status_code=400, detail=f"Imagen {index + 1} vacía o superior a 30 MB.")
            content_type = (upload.content_type or "").lower()
            suffix = ".jpg" if "jpeg" in content_type or "jpg" in content_type else (".webp" if "webp" in content_type else ".png")
            path = work / f"image_{index:02d}{suffix}"
            path.write_bytes(data)
            image_paths.append(path)

        weight_total = sum(weights)
        scene_durations = [total_duration * value / weight_total for value in weights]
        scene_durations[-1] = max(0.1, total_duration - sum(scene_durations[:-1]))
        segments = []

        for index, (image_path, duration) in enumerate(zip(image_paths, scene_durations)):
            segment = work / f"segment_{index:02d}.mp4"
            # Movimiento Ken Burns discreto: alejamiento lento con deriva mínima.
            vf = (
                "scale=1080:1920:force_original_aspect_ratio=increase,"
                "crop=1080:1920,"
                "zoompan=z='max(1.0,1.06-on*0.00022)':"
                "x='iw/2-(iw/zoom/2)+sin(on/180)*4':"
                "y='ih/2-(ih/zoom/2)+cos(on/220)*4':"
                f"d=1:s=1080x1920:fps=30,trim=duration={duration:.4f},"
                "setpts=PTS-STARTPTS,format=yuv420p"
            )
            command = [
                ffmpeg, "-y", "-loop", "1", "-framerate", "30", "-i", str(image_path),
                "-t", f"{duration:.4f}", "-vf", vf, "-an", "-c:v", "libx264",
                "-preset", "veryfast", "-crf", "24", "-r", "30", str(segment)
            ]
            result = subprocess.run(
                command, capture_output=True, text=True,
                timeout=max(180, int(duration * 30) + 60)
            )
            if result.returncode != 0 or not segment.is_file():
                raise RuntimeError(f"FFmpeg no pudo procesar la escena {index + 1}: " + result.stderr[-700:])
            segments.append(segment)

        concat_file = work / "concat.txt"
        concat_file.write_text(
            "".join("file '" + str(path).replace("'", "'\\''") + "'\n" for path in segments),
            encoding="utf-8"
        )
        silent_video = work / "joined.mp4"
        join = subprocess.run(
            [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(concat_file),
             "-c", "copy", str(silent_video)],
            capture_output=True, text=True, timeout=180
        )
        if join.returncode != 0:
            raise RuntimeError("No se pudieron unir las escenas: " + join.stderr[-700:])

        chunks = _koffi_caption_chunks_r2(script, max_words=4, max_chars=30)
        if not chunks:
            raise HTTPException(status_code=400, detail="No se pudieron preparar subtítulos a partir del guion.")
        caption_weights = []
        for chunk in chunks:
            syllables = sum(
                max(1, len(re.findall(r"[aeiouáéíóúü]+", word.lower())))
                for word in re.findall(r"[\wáéíóúüñ]+", chunk.lower())
            )
            caption_weights.append(max(1.0, float(syllables) + 0.7))
        total_caption_weight = sum(caption_weights)
        cursor = 0.0
        srt_lines = []
        for index, (chunk, weight) in enumerate(zip(chunks, caption_weights), 1):
            start_time = cursor
            end_time = total_duration if index == len(chunks) else cursor + total_duration * weight / total_caption_weight
            srt_lines.extend([
                str(index),
                f"{_koffi_srt_stamp_r2(start_time)} --> {_koffi_srt_stamp_r2(end_time)}",
                "{\\an5\\pos(540,960)}" + chunk,
                ""
            ])
            cursor = end_time
        srt_path = work / "subtitles.srt"
        srt_path.write_text("\n".join(srt_lines), encoding="utf-8")

        # Marca tipográfica discreta en la esquina superior derecha, sin caja ni sombra.
        try:
            from PIL import Image, ImageDraw, ImageFont
        except Exception as error:
            raise HTTPException(status_code=503, detail="Pillow no está disponible para componer la marca: " + str(error)[:160])
        brand_path = work / "brand_overlay.png"
        brand = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0))
        draw = ImageDraw.Draw(brand)
        font = None
        for font_path in (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ):
            if Path(font_path).is_file():
                font = ImageFont.truetype(font_path, 25)
                break
        if font is None:
            font = ImageFont.load_default()
        brand_label = "ser estoico canal"
        bbox = draw.textbbox((0, 0), brand_label, font=font, stroke_width=1)
        text_width = bbox[2] - bbox[0]
        x = 1080 - 52 - text_width
        y = 48
        draw.text(
            (x, y), brand_label, font=font,
            fill=(255, 255, 255, 205),
            stroke_width=1, stroke_fill=(0, 0, 0, 115)
        )
        brand.save(brand_path, "PNG")

        # Textura analógica muy ligera: polvo blanco disperso y transparente.
        dust_path = work / "dust_overlay.png"
        dust = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0))
        dust_draw = ImageDraw.Draw(dust)
        for _ in range(115):
            px = secrets.randbelow(1080)
            py = secrets.randbelow(1920)
            radius = 1 if secrets.randbelow(5) else 2
            alpha = 18 + secrets.randbelow(38)
            dust_draw.ellipse(
                (px, py, px + radius, py + radius),
                fill=(255, 255, 255, alpha)
            )
        for _ in range(3):
            px = secrets.randbelow(1080)
            py = secrets.randbelow(1920)
            dust_draw.line(
                (px, py, px + 1, min(1919, py + 18 + secrets.randbelow(24))),
                fill=(255, 255, 255, 16), width=1
            )
        dust.save(dust_path, "PNG")

        filters = subprocess.run(
            [ffmpeg, "-hide_banner", "-filters"],
            capture_output=True, text=True, timeout=20
        )
        if not re.search(r"\bsubtitles\b", filters.stdout + filters.stderr):
            raise HTTPException(status_code=503, detail="FFmpeg no incluye el filtro subtitles/libass; se detiene para no entregar un MP4 sin subtítulos.")

        force_style = (
            "FontName=DejaVu Sans,FontSize=12,"
            "PrimaryColour=&H00FFFFFF,OutlineColour=&H90000000,"
            "BorderStyle=1,Outline=1,Shadow=0,Alignment=5,MarginV=0"
        )
        subtitle_filter = f"subtitles='{srt_path}':force_style='{force_style}'"
        filter_complex = (
            f"[0:v]noise=alls=2:allf=t+u,{subtitle_filter}[captioned];"
            "[captioned][3:v]overlay=x=0:y='mod(t*2,40)-20':eval=frame:format=auto:eof_action=repeat[dusted];"
            "[dusted][2:v]overlay=0:0:format=auto:eof_action=repeat[v]"
        )
        output_path = work / "KOFFI_VIDEO_9x16_R2.mp4"
        final = subprocess.run(
            [
                ffmpeg, "-y", "-i", str(silent_video), "-i", str(audio_path),
                "-loop", "1", "-framerate", "30", "-i", str(brand_path),
                "-loop", "1", "-framerate", "30", "-i", str(dust_path),
                "-filter_complex", filter_complex,
                "-map", "[v]", "-map", "1:a:0",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                "-c:a", "aac", "-b:a", "192k", "-t", f"{total_duration:.3f}",
                "-movflags", "+faststart", str(output_path)
            ],
            capture_output=True, text=True,
            timeout=max(300, int(total_duration * 40))
        )
        if final.returncode != 0 or not output_path.is_file() or output_path.stat().st_size < 2048:
            raise RuntimeError("Falló la exportación MP4 R2: " + final.stderr[-1200:])

        return FileResponse(
            path=str(output_path),
            media_type="video/mp4",
            filename="KOFFI_" + re.sub(r"[^a-zA-Z0-9_-]", "_", projectId)[:40] + "_VIDEO_9x16_R2.mp4",
            headers={
                "X-Koffi-Render-Version": "R2",
                "X-Koffi-Render-Scenes": str(len(images)),
                "X-Koffi-Render-Duration": f"{total_duration:.2f}",
                "X-Koffi-Subtitles": "single-line-centered-estimated",
                "X-Koffi-Brand": "ser-estoico-canal",
                "X-Koffi-Script-Revision": scriptRevision,
            },
            background=BackgroundTask(shutil.rmtree, str(work), True),
        )
    except HTTPException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    except Exception as error:
        shutil.rmtree(work, ignore_errors=True)
        raise HTTPException(status_code=500, detail="Falló el renderizado R2: " + str(error)[:1200])

# Sustituir la ruta completa, no solo route.endpoint.
# FastAPI conserva un objeto dependant interno; cambiar únicamente endpoint
# puede dejar activa la función anterior aunque el panel anuncie R2.
removed = []
for route in list(app_chatterbox.routes):
    if (
        getattr(route, "path", None) == "/render-v2"
        and "POST" in (getattr(route, "methods", set()) or set())
    ):
        app_chatterbox.routes.remove(route)
        removed.append(route)
app_chatterbox.add_api_route(
    "/render-v2", _koffi_render_video_r2, methods=["POST"],
    name="koffi_render_video_r2"
)
existing = bool(removed)
active_route = next(
    (
        route for route in app_chatterbox.routes
        if getattr(route, "path", None) == "/render-v2"
        and "POST" in (getattr(route, "methods", set()) or set())
    ),
    None
)
if (
    active_route is None
    or getattr(active_route, "endpoint", None) is not _koffi_render_video_r2
    or getattr(getattr(active_route, "dependant", None), "call", None) is not _koffi_render_video_r2
):
    raise RuntimeError("La ruta /render-v2 no quedó vinculada al renderizador R2 actualizado.")

print("KOFFI 05 | RENDERIZADOR FFmpeg R2")
print("Ruta POST /render-v2: ACTUALIZADA Y VERIFICADA")
print("Subtítulos: una sola línea, máximo 4 palabras y 30 caracteres")
print("Estilo: minúsculas, blanco, tamaño reducido, centro exacto, contorno sutil, sin sombra/caja")
print("Marca: ser estoico canal · arriba a la derecha")
print("Movimiento: alejamiento lento + deriva mínima por escena")
print("Textura: grano fino + polvo blanco disperso y animado")
print("Duración de escenas: ponderada por fragmentos")
print("Validación: revisión del guion + huella SHA-256 del texto")
print("Modelo Chatterbox: no recargado")
print("GPU: no utilizada por el renderizador")
