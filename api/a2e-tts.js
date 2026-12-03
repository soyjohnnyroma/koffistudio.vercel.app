const MAX_TEXT = 900;
const ALLOWED_AUDIO_HOSTS = ["cloudfront.net", "a2e.ai"];

function json(res, status, body) {
  res.status(status).setHeader("Content-Type", "application/json; charset=utf-8");
  res.setHeader("Cache-Control", "no-store");
  return res.send(JSON.stringify(body));
}

function validAudioUrl(value) {
  try {
    const u = new URL(value);
    return u.protocol === "https:" && !u.username && !u.password &&
      ALLOWED_AUDIO_HOSTS.some((host) => u.hostname === host || u.hostname.endsWith("." + host));
  } catch (_) {
    return false;
  }
}

module.exports = async function handler(req, res) {
  if (req.method === "GET") {
    if (req.query && req.query.voices === "1") {
      const token = process.env.A2E_API_TOKEN;
      if (!token) return json(res, 503, { error: "Falta configurar A2E_API_TOKEN en el entorno Preview de Vercel." });
      try {
        const upstream = await fetch("https://api.a2e.ai/v1/userVoice/completedRecord", {
          headers: { Authorization: "Bearer " + token, Accept: "application/json" }
        });
        const raw = await upstream.text();
        let data;
        try { data = JSON.parse(raw); } catch (_) { data = { msg: raw.slice(0, 300) }; }
        if (!upstream.ok || data.code !== 0 || !Array.isArray(data.data)) {
          return json(res, upstream.status >= 400 ? upstream.status : 502, {
            error: data.msg || data.message || "No se pudieron consultar las voces completadas de A2E.",
            trace_id: data.trace_id || null
          });
        }
        const voices = data.data.map((voice) => ({
          id: typeof voice._id === "string" ? voice._id : "",
          name: typeof voice.name === "string" ? voice.name : "",
          speaker_id: typeof voice.speaker_id === "string" ? voice.speaker_id : "",
          language: typeof voice.language === "string" ? voice.language : (typeof voice.lang === "string" ? voice.lang : ""),
          status: typeof voice.current_status === "string" ? voice.current_status : ""
        })).filter((voice) => voice.id && voice.name);
        return json(res, 200, { voices, trace_id: data.trace_id || null });
      } catch (error) {
        return json(res, 502, { error: "No se pudo consultar la biblioteca de voces de A2E.", detail: String(error.message || error) });
      }
    }
    const audioUrl = req.query && req.query.audio;
    if (!audioUrl || !validAudioUrl(audioUrl)) return json(res, 400, { error: "URL de audio no válida." });
    try {
      const upstream = await fetch(audioUrl, { redirect: "manual" });
      if (!upstream.ok) return json(res, 502, { error: "No se pudo recuperar el audio del proveedor.", status: upstream.status });
      const type = upstream.headers.get("content-type") || "audio/mpeg";
      if (!type.toLowerCase().startsWith("audio/") && !type.toLowerCase().includes("octet-stream")) {
        return json(res, 502, { error: "El proveedor no devolvió un archivo de audio." });
      }
      const bytes = Buffer.from(await upstream.arrayBuffer());
      if (!bytes.length || bytes.length > 25 * 1024 * 1024) return json(res, 502, { error: "El audio está vacío o supera el límite de 25 MB." });
      res.status(200);
      res.setHeader("Content-Type", type);
      res.setHeader("Content-Length", String(bytes.length));
      res.setHeader("Cache-Control", "private, no-store");
      return res.send(bytes);
    } catch (error) {
      return json(res, 502, { error: "Error al descargar el audio.", detail: String(error.message || error) });
    }
  }

  if (req.method !== "POST") {
    res.setHeader("Allow", "GET, POST");
    return json(res, 405, { error: "Método no permitido." });
  }

  const token = process.env.A2E_API_TOKEN;
  if (!token) return json(res, 503, { error: "Falta configurar A2E_API_TOKEN en el entorno Preview de Vercel." });

  const body = req.body || {};
  const text = typeof body.text === "string" ? body.text.trim() : "";
  const voiceId = typeof body.user_voice_id === "string" ? body.user_voice_id.trim() : "";
  if (!text || text.length > MAX_TEXT) return json(res, 400, { error: "Cada bloque debe tener entre 1 y 900 caracteres.", maxChars: MAX_TEXT });
  if (!voiceId || voiceId.length > 128) return json(res, 400, { error: "Falta el identificador de la voz clonada." });

  const payload = {
    msg: text,
    user_voice_id: voiceId,
    country: "es",
    region: "CO",
    speechRate: Number.isFinite(body.speechRate) ? Math.min(2, Math.max(0.5, body.speechRate)) : 1
  };

  try {
    const upstream = await fetch("https://api.a2e.ai/v1/video/send_tts", {
      method: "POST",
      headers: {
        Authorization: "Bearer " + token,
        "Content-Type": "application/json",
        Accept: "application/json"
      },
      body: JSON.stringify(payload)
    });
    const raw = await upstream.text();
    let data;
    try { data = JSON.parse(raw); } catch (_) { data = { message: raw.slice(0, 500) }; }
    if (!upstream.ok || (typeof data.code === "number" && data.code !== 0)) {
      return json(res, upstream.status >= 400 ? upstream.status : 502, {
        error: data.message || data.msg || "A2E no pudo generar este bloque.",
        trace_id: data.trace_id || null
      });
    }
    const audioUrl = typeof data.data === "string" ? data.data : "";
    if (!validAudioUrl(audioUrl)) return json(res, 502, { error: "A2E respondió, pero la URL de audio no pasó la validación.", trace_id: data.trace_id || null });
    return json(res, 200, { audioUrl, trace_id: data.trace_id || null });
  } catch (error) {
    return json(res, 502, { error: "No se pudo conectar con A2E.", detail: String(error.message || error) });
  }
};
