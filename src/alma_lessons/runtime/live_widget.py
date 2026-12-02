"""
Gemini Live Voice Widget (HTML/JS Component for Streamlit Workbench)
====================================================================
Renders a self-contained browser WebSocket + Web Audio UI for testing
Option 1 Gemini Live Interrupt sessions directly inside Tab 5 of app.py.
"""

import json
from typing import Any, Dict


def _safe_json_for_html(value: Any) -> str:
    """Serialize Python values to JSON while neutralizing closing HTML tags."""
    return json.dumps(value).replace("</", "<\\/")


def render_live_interrupt_widget_html(
    *,
    ws_url: str,
    client_setup_payload: Dict[str, Any],
    student_name: str,
    slide_title: str,
    lesson_id: str,
    session_id: str,
    student_id: str,
    segment_order: int,
    api_base_url: str = "http://127.0.0.1:8000",
) -> str:
    """Return self-contained HTML/CSS/JS that connects the browser directly to Gemini Live."""
    cfg_json = _safe_json_for_html({
        "wsUrl": ws_url,
        "setupPayload": client_setup_payload,
        "studentName": student_name,
        "slideTitle": slide_title,
        "lessonId": lesson_id,
        "sessionId": session_id,
        "studentId": student_id,
        "segmentOrder": segment_order,
        "apiBaseUrl": api_base_url.rstrip("/"),
    })

    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8" />
<style>
  * {{ box-sizing: border-box; font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; }}
  body {{ margin: 0; padding: 0; background: transparent; color: #e2e8f0; }}
  .card {{
    background: linear-gradient(145deg, rgba(17, 24, 39, 0.96), rgba(30, 27, 75, 0.92));
    border: 1px solid #8b5cf6;
    border-radius: 12px;
    padding: 14px 16px;
  }}
  .top {{ display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; }}
  .title {{ font-size: 14px; font-weight: 700; color: #c4b5fd; }}
  .sub {{ font-size: 12px; color: #94a3b8; margin-top: 2px; }}
  .badge {{
    font-size: 12px; font-weight: 600; padding: 4px 10px; border-radius: 999px;
    background: rgba(139, 92, 246, 0.18); border: 1px solid rgba(139, 92, 246, 0.5); color: #ddd6fe;
  }}
  .badge.live {{ background: rgba(16, 185, 129, 0.2); border-color: #10b981; color: #6ee7b7; }}
  .badge.err {{ background: rgba(239, 68, 68, 0.2); border-color: #ef4444; color: #fca5a5; }}
  .controls {{ display: flex; gap: 8px; margin-top: 12px; flex-wrap: wrap; }}
  button {{
    border: none; border-radius: 8px; padding: 8px 13px; font-size: 13px; font-weight: 600;
    cursor: pointer; transition: opacity 0.15s;
  }}
  button:disabled {{ opacity: 0.45; cursor: not-allowed; }}
  .btn-start {{ background: #7c3aed; color: #fff; }}
  .btn-mute {{ background: #334155; color: #e2e8f0; }}
  .btn-end {{ background: #059669; color: #fff; }}
  .btn-send {{ background: #4f46e5; color: #fff; }}
  .transcript {{
    margin-top: 12px; height: 185px; overflow-y: auto; padding: 10px;
    background: rgba(15, 23, 42, 0.8); border: 1px solid #334155; border-radius: 8px;
    font-size: 13px; line-height: 1.5;
  }}
  .msg-stu {{ color: #93c5fd; margin-bottom: 6px; }}
  .msg-alma {{ color: #a7f3d0; margin-bottom: 8px; }}
  .msg-sys {{ color: #94a3b8; font-style: italic; margin-bottom: 6px; }}
  .text-row {{ display: flex; gap: 8px; margin-top: 10px; }}
  input[type="text"] {{
    flex: 1; padding: 8px 10px; border-radius: 8px; border: 1px solid #475569;
    background: #0f172a; color: #f8fafc; font-size: 13px; outline: none;
  }}
</style>
</head>
<body>
<div class="card">
  <div class="top">
    <div>
      <div class="title" id="hdrTitle">ALMA Live Voice Tutor</div>
      <div class="sub" id="hdrSub">Connecting directly to Gemini Live...</div>
    </div>
    <span class="badge" id="statusBadge">Ready</span>
  </div>

  <div class="controls">
    <button class="btn-start" id="btnConnect">🎙️ Connect &amp; Speak</button>
    <button class="btn-mute" id="btnMute" disabled>🔇 Mute Mic</button>
    <button class="btn-end" id="btnEnd" disabled>💾 End &amp; Save Memory</button>
  </div>

  <div class="transcript" id="transcriptBox">
    <div class="msg-sys">Click <b>Connect &amp; Speak</b> (or type below after connecting) to interrupt and ask ALMA a question live.</div>
  </div>

  <div class="text-row">
    <input type="text" id="textInput" placeholder="Optional: type a message to Gemini Live (works without mic)..." disabled />
    <button class="btn-send" id="btnSendText" disabled>Send</button>
  </div>
</div>

<script>
(() => {{
  const CFG = {cfg_json};
  const hdrTitle = document.getElementById("hdrTitle");
  const hdrSub = document.getElementById("hdrSub");
  const statusBadge = document.getElementById("statusBadge");
  const btnConnect = document.getElementById("btnConnect");
  const btnMute = document.getElementById("btnMute");
  const btnEnd = document.getElementById("btnEnd");
  const textInput = document.getElementById("textInput");
  const btnSendText = document.getElementById("btnSendText");
  const transcriptBox = document.getElementById("transcriptBox");

  hdrTitle.textContent = `🎙️ Live Interrupt for ${{CFG.studentName}}`;
  hdrSub.textContent = `Slide ${{CFG.segmentOrder}}: ${{CFG.slideTitle}} (Shared memory loaded)`;

  let ws = null;
  let micStream = null;
  let micCtx = null;
  let processor = null;
  let playCtx = null;
  let nextPlayTime = 0;
  let activeSources = [];
  let isMuted = false;
  let setupReady = false;

  const turns = [];
  let curStu = "";
  let curAlma = "";
  let liveStuEl = null;
  let liveAlmaEl = null;

  function setStatus(text, cls = "") {{
    statusBadge.textContent = text;
    statusBadge.className = "badge" + (cls ? " " + cls : "");
  }}

  function appendSystem(text) {{
    const div = document.createElement("div");
    div.className = "msg-sys";
    div.textContent = text;
    transcriptBox.appendChild(div);
    transcriptBox.scrollTop = transcriptBox.scrollHeight;
  }}

  function updateLiveLine(role, fullText) {{
    if (role === "stu") {{
      if (!liveStuEl) {{
        liveStuEl = document.createElement("div");
        liveStuEl.className = "msg-stu";
        transcriptBox.appendChild(liveStuEl);
      }}
      liveStuEl.textContent = `${{CFG.studentName}}: ${{fullText}}`;
    }} else {{
      if (!liveAlmaEl) {{
        liveAlmaEl = document.createElement("div");
        liveAlmaEl.className = "msg-alma";
        transcriptBox.appendChild(liveAlmaEl);
      }}
      liveAlmaEl.textContent = `ALMA: ${{fullText}}`;
    }}
    transcriptBox.scrollTop = transcriptBox.scrollHeight;
  }}

  function flushTurn() {{
    const s = curStu.trim();
    const a = curAlma.trim();
    if (s || a) {{
      turns.push({{ student_text: s, alma_text: a }});
    }}
    curStu = "";
    curAlma = "";
    liveStuEl = null;
    liveAlmaEl = null;
  }}

  function stopAllPlayback() {{
    for (const src of activeSources) {{
      try {{ src.stop(); }} catch (_) {{}}
    }}
    activeSources = [];
    if (playCtx) nextPlayTime = playCtx.currentTime;
  }}

  function playPcm24kBase64(b64) {{
    if (!playCtx) {{
      playCtx = new (window.AudioContext || window.webkitAudioContext)({{ sampleRate: 24000 }});
    }}
    if (playCtx.state === "suspended") playCtx.resume();
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const pcm16 = new Int16Array(bytes.buffer);
    const float32 = new Float32Array(pcm16.length);
    for (let i = 0; i < pcm16.length; i++) float32[i] = pcm16[i] / 32768.0;

    const buf = playCtx.createBuffer(1, float32.length, 24000);
    buf.getChannelData(0).set(float32);
    const src = playCtx.createBufferSource();
    src.buffer = buf;
    src.connect(playCtx.destination);

    const startAt = Math.max(playCtx.currentTime, nextPlayTime);
    src.start(startAt);
    nextPlayTime = startAt + buf.duration;
    activeSources.push(src);
    src.onended = () => {{
      activeSources = activeSources.filter((s) => s !== src);
    }};
  }}

  function downsampleTo16kBase64(inputFloat32, inRate) {{
    const outRate = 16000;
    const ratio = inRate / outRate;
    const outLen = Math.floor(inputFloat32.length / ratio);
    const pcm16 = new Int16Array(outLen);
    for (let i = 0; i < outLen; i++) {{
      const idx = Math.min(Math.floor(i * ratio), inputFloat32.length - 1);
      const sample = Math.max(-1, Math.min(1, inputFloat32[idx]));
      pcm16[i] = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
    }}
    const bytes = new Uint8Array(pcm16.buffer);
    let binary = "";
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) {{
      binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
    }}
    return btoa(binary);
  }}

  async function startMic() {{
    try {{
      micStream = await navigator.mediaDevices.getUserMedia({{ audio: true }});
      micCtx = new (window.AudioContext || window.webkitAudioContext)();
      const source = micCtx.createMediaStreamSource(micStream);
      processor = micCtx.createScriptProcessor(4096, 1, 1);
      processor.onaudioprocess = (ev) => {{
        if (!ws || ws.readyState !== WebSocket.OPEN || !setupReady || isMuted) return;
        const floatData = ev.inputBuffer.getChannelData(0);
        const b64 = downsampleTo16kBase64(floatData, micCtx.sampleRate);
        ws.send(JSON.stringify({{
          realtimeInput: {{
            audio: {{ mimeType: "audio/pcm;rate=16000", data: b64 }}
          }}
        }}));
      }};
      source.connect(processor);
      processor.connect(micCtx.destination);
      btnMute.disabled = false;
      appendSystem("Microphone active — speak anytime. Interrupt ALMA mid-sentence freely.");
    }} catch (err) {{
      appendSystem("Microphone unavailable (" + err.message + "). You can still type questions below.");
    }}
  }}

  function cleanupAudioAndSocket() {{
    setupReady = false;
    stopAllPlayback();
    if (processor) {{ try {{ processor.disconnect(); }} catch (_) {{}} processor = null; }}
    if (micStream) {{ micStream.getTracks().forEach((t) => t.stop()); micStream = null; }}
    if (micCtx) {{ try {{ micCtx.close(); }} catch (_) {{}} micCtx = null; }}
    if (ws && ws.readyState === WebSocket.OPEN) {{ try {{ ws.close(); }} catch (_) {{}} }}
  }}

  btnConnect.addEventListener("click", async () => {{
    btnConnect.disabled = true;
    setStatus("Connecting...");
    if (!playCtx) {{
      playCtx = new (window.AudioContext || window.webkitAudioContext)({{ sampleRate: 24000 }});
    }}
    if (playCtx.state === "suspended") await playCtx.resume();

    ws = new WebSocket(CFG.wsUrl);
    ws.onopen = () => {{
      ws.send(JSON.stringify(CFG.setupPayload));
    }};
    ws.onmessage = async (event) => {{
      const raw = event.data instanceof Blob ? await event.data.text() : event.data;
      let msg;
      try {{ msg = JSON.parse(raw); }} catch (_) {{ return; }}

      if (msg.setupComplete) {{
        setupReady = true;
        setStatus("Live Voice Active", "live");
        btnEnd.disabled = false;
        textInput.disabled = false;
        btnSendText.disabled = false;
        await startMic();
        return;
      }}

      const sc = msg.serverContent;
      if (!sc) return;

      if (sc.interrupted) {{
        stopAllPlayback();
      }}
      if (sc.inputTranscription && sc.inputTranscription.text) {{
        curStu += sc.inputTranscription.text;
        updateLiveLine("stu", curStu);
      }}
      if (sc.outputTranscription && sc.outputTranscription.text) {{
        curAlma += sc.outputTranscription.text;
        updateLiveLine("alma", curAlma);
      }}
      if (sc.modelTurn && Array.isArray(sc.modelTurn.parts)) {{
        for (const p of sc.modelTurn.parts) {{
          if (p.inlineData && p.inlineData.data) {{
            playPcm24kBase64(p.inlineData.data);
          }}
        }}
      }}
      if (sc.turnComplete) {{
        flushTurn();
      }}
    }};
    ws.onerror = () => {{
      setStatus("WebSocket Error", "err");
      appendSystem("Connection error with Gemini Live. Check GEMINI_API_KEY or network.");
    }};
    ws.onclose = (ev) => {{
      setupReady = false;
      btnMute.disabled = true;
      textInput.disabled = true;
      btnSendText.disabled = true;
      if (statusBadge.textContent !== "Saved & Closed") {{
        setStatus("Closed (" + ev.code + ")");
      }}
    }};
  }});

  btnMute.addEventListener("click", () => {{
    isMuted = !isMuted;
    btnMute.textContent = isMuted ? "🎙️ Unmute Mic" : "🔇 Mute Mic";
  }});

  function sendTypedText() {{
    const txt = textInput.value.trim();
    if (!txt || !ws || ws.readyState !== WebSocket.OPEN || !setupReady) return;
    curStu += txt;
    updateLiveLine("stu", curStu);
    ws.send(JSON.stringify({{
      clientContent: {{
        turns: [{{ role: "user", parts: [{{ text: txt }}] }}],
        turnComplete: true
      }}
    }}));
    textInput.value = "";
  }}
  btnSendText.addEventListener("click", sendTypedText);
  textInput.addEventListener("keydown", (e) => {{ if (e.key === "Enter") sendTypedText(); }});

  btnEnd.addEventListener("click", async () => {{
    btnEnd.disabled = true;
    flushTurn();
    cleanupAudioAndSocket();
    setStatus("Saving...");
    try {{
      const resp = await fetch(
        `${{CFG.apiBaseUrl}}/api/v1/runtime/lessons/${{encodeURIComponent(CFG.lessonId)}}/live-interrupt/end`,
        {{
          method: "POST",
          headers: {{ "Content-Type": "application/json" }},
          body: JSON.stringify({{
            session_id: CFG.sessionId,
            student_id: CFG.studentId,
            current_segment_order: CFG.segmentOrder,
            turns: turns
          }})
        }}
      );
      if (resp.ok) {{
        const data = await resp.json();
        setStatus("Saved & Closed", "live");
        appendSystem(`Saved ${{data.turns_saved}} turn(s) to shared memory. Click 'Close Live Interrupt & Resume Slide' above.`);
      }} else {{
        setStatus("Saved Locally", "err");
        appendSystem("Session closed, but backend returned HTTP " + resp.status + " while saving transcript.");
      }}
    }} catch (err) {{
      setStatus("Close Error", "err");
      appendSystem("Session closed (could not reach backend /end: " + err.message + ").");
    }}
  }});
}})();
</script>
</body>
</html>
"""
