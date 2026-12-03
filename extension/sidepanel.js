const API_BASE = "http://127.0.0.1:8000";
const WS_URL = "ws://127.0.0.1:8000/ws/transcribe";

const elements = {
  start: document.getElementById("startBtn"),
  stop: document.getElementById("stopBtn"),
  status: document.getElementById("statusText"),
  statusDot: document.getElementById("statusDot"),
  transcript: document.getElementById("transcript"),
  wordCount: document.getElementById("wordCount"),
  copy: document.getElementById("copyBtn"),
  download: document.getElementById("downloadBtn"),
  clear: document.getElementById("clearBtn"),
  explain: document.getElementById("explainBtn"),
  question: document.getElementById("questionBtn"),
  result: document.getElementById("assistantResult"),
  assistantStatus: document.getElementById("assistantStatus")
};

let finalSegments = [];
let partialText = "";
let captureRunning = false;
let mediaStream = null;
let audioContext = null;
let sourceNode = null;
let processorNode = null;
let silentGain = null;
let socket = null;
let intentionalStop = false;

function downsample(input, inputRate, outputRate = 16000) {
  if (inputRate === outputRate) return input;
  const ratio = inputRate / outputRate;
  const outputLength = Math.floor(input.length / ratio);
  const output = new Float32Array(outputLength);
  for (let i = 0; i < outputLength; i += 1) {
    const start = Math.floor(i * ratio);
    const end = Math.max(start + 1, Math.floor((i + 1) * ratio));
    let sum = 0;
    for (let j = start; j < Math.min(end, input.length); j += 1) sum += input[j];
    output[i] = sum / Math.max(1, Math.min(end, input.length) - start);
  }
  return output;
}

function floatToPcm16(samples) {
  const pcm = new Int16Array(samples.length);
  for (let i = 0; i < samples.length; i += 1) {
    const value = Math.max(-1, Math.min(1, samples[i]));
    pcm[i] = value < 0 ? value * 0x8000 : value * 0x7fff;
  }
  return pcm;
}

function fullTranscript() {
  return [...finalSegments, partialText].filter(Boolean).join("\n").trim();
}

function setStatus(message, kind = "") {
  elements.status.textContent = message;
  elements.status.className = "status-text" + (kind ? ` ${kind}` : "");
}

function renderTranscript() {
  const text = fullTranscript();
  const words = text ? text.trim().split(/\s+/).length : 0;
  elements.wordCount.textContent = `${words} mot${words > 1 ? "s" : ""}`;
  const hasText = Boolean(text);
  elements.copy.disabled = !hasText;
  elements.download.disabled = !hasText;
  elements.explain.disabled = !hasText;
  elements.question.disabled = !hasText;

  if (!hasText) {
    elements.transcript.innerHTML = `
      <div class="empty-state">
        <div class="empty-icon">⌁</div>
        <p>Le texte du cours apparaîtra ici.</p>
        <span>Lance l'écoute lorsque ton cours est ouvert dans cet onglet.</span>
      </div>`;
    return;
  }

  elements.transcript.replaceChildren();
  const finalNode = document.createElement("span");
  finalNode.textContent = finalSegments.join("\n\n");
  elements.transcript.appendChild(finalNode);
  if (partialText) {
    const partialNode = document.createElement("span");
    partialNode.className = "partial";
    partialNode.textContent = (finalSegments.length ? "\n\n" : "") + partialText;
    elements.transcript.appendChild(partialNode);
  }
  elements.transcript.scrollTop = elements.transcript.scrollHeight;
}

function setCaptureState(running) {
  captureRunning = running;
  elements.start.disabled = running;
  elements.stop.disabled = !running;
  elements.statusDot.classList.toggle("active", running);
}

async function ensureBackend() {
  const response = await fetch(`${API_BASE}/health`, { method: "GET" });
  if (!response.ok) throw new Error("Le serveur local ne répond pas correctement.");
  return response.json();
}

async function releaseCapture(closeSocket = true) {
  if (socket) {
    const oldSocket = socket;
    socket = null;
    if (closeSocket) {
      try { oldSocket.close(); } catch {}
    }
  }
  if (processorNode) {
    processorNode.onaudioprocess = null;
    try { processorNode.disconnect(); } catch {}
    processorNode = null;
  }
  if (sourceNode) {
    try { sourceNode.disconnect(); } catch {}
    sourceNode = null;
  }
  if (silentGain) {
    try { silentGain.disconnect(); } catch {}
    silentGain = null;
  }
  if (mediaStream) {
    mediaStream.getTracks().forEach((track) => track.stop());
    mediaStream = null;
  }
  if (audioContext) {
    try { await audioContext.close(); } catch {}
    audioContext = null;
  }
}

async function startCapture() {
  elements.start.disabled = true;
  intentionalStop = false;
  setStatus("Vérification du serveur local…");
  try {
    await ensureBackend();
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab?.id) throw new Error("Impossible de trouver l'onglet actif.");

    // getMediaStreamId is called and consumed in this extension page, avoiding
    // cross-renderer stream-ID restrictions with an offscreen document.
    const streamId = await chrome.tabCapture.getMediaStreamId({ targetTabId: tab.id });
    mediaStream = await navigator.mediaDevices.getUserMedia({
      audio: {
        mandatory: {
          chromeMediaSource: "tab",
          chromeMediaSourceId: streamId
        }
      },
      video: false
    });

    audioContext = new AudioContext();
    await audioContext.resume();
    sourceNode = audioContext.createMediaStreamSource(mediaStream);
    processorNode = audioContext.createScriptProcessor(4096, 1, 1);
    silentGain = audioContext.createGain();
    silentGain.gain.value = 0;

    processorNode.onaudioprocess = (event) => {
      if (!socket || socket.readyState !== WebSocket.OPEN || !audioContext) return;
      const inputBuffer = event.inputBuffer;
      const left = inputBuffer.getChannelData(0);
      let mono = left;
      if (inputBuffer.numberOfChannels > 1) {
        const right = inputBuffer.getChannelData(1);
        mono = new Float32Array(left.length);
        for (let i = 0; i < left.length; i += 1) mono[i] = (left[i] + right[i]) / 2;
      }
      const samples16k = downsample(mono, audioContext.sampleRate, 16000);
      if (samples16k.length) socket.send(floatToPcm16(samples16k).buffer);
    };

    sourceNode.connect(processorNode);
    processorNode.connect(silentGain);
    silentGain.connect(audioContext.destination);
    // Keep the tab audible while its captured audio is also sent to Whisper.
    sourceNode.connect(audioContext.destination);

    socket = new WebSocket(WS_URL);
    socket.binaryType = "arraybuffer";
    socket.onopen = () => {
      setCaptureState(true);
      setStatus("Audio connecté au moteur local.", "ready");
    };
    socket.onmessage = (message) => {
      try {
        handleCaptureEvent(JSON.parse(message.data));
      } catch {
        setStatus("Réponse du serveur local illisible.", "error");
      }
    };
    socket.onerror = () => {
      setStatus("Connexion au serveur local impossible.", "error");
    };
    socket.onclose = () => {
      if (!intentionalStop) {
        setCaptureState(false);
        setStatus("Connexion au serveur local fermée.", "error");
        void releaseCapture(false);
      }
    };

    setCaptureState(true);
    setStatus("Capture demandée. Initialisation de Whisper…");
  } catch (error) {
    await releaseCapture(true);
    setCaptureState(false);
    setStatus(error?.message || "Impossible de démarrer la capture.", "error");
    elements.start.disabled = false;
  }
}

async function stopCapture() {
  intentionalStop = true;
  const activeSocket = socket;
  if (activeSocket && activeSocket.readyState === WebSocket.OPEN) {
    setStatus("Finalisation de la dernière phrase…");
    await new Promise((resolve) => {
      let settled = false;
      const finish = () => {
        if (settled) return;
        settled = true;
        clearTimeout(timeoutId);
        activeSocket.removeEventListener("message", onMessage);
        resolve();
      };
      const onMessage = (event) => {
        try {
          if (JSON.parse(event.data).type === "stopped") finish();
        } catch {}
      };
      const timeoutId = setTimeout(finish, 2500);
      activeSocket.addEventListener("message", onMessage);
      activeSocket.addEventListener("close", finish, { once: true });
      activeSocket.send("STOP");
    });
  }
  await releaseCapture(true);
  setCaptureState(false);
  setStatus("Capture arrêtée.", "ready");
}

function handleCaptureEvent(event) {
  if (!event) return;
  if (event.type === "status") {
    setStatus(event.message || "Capture en cours.", "ready");
  } else if (event.type === "started") {
    setCaptureState(true);
    setStatus("Capture audio active.", "ready");
  } else if (event.type === "partial") {
    partialText = event.text || "";
    renderTranscript();
  } else if (event.type === "final") {
    const text = (event.text || "").trim();
    if (text) finalSegments.push(text);
    partialText = "";
    renderTranscript();
  } else if (event.type === "stopped") {
    setCaptureState(false);
    setStatus(event.message || "Capture arrêtée.");
  } else if (event.type === "error") {
    setStatus(event.message || "Une erreur est survenue.", "error");
  }
}

async function askAssistant(action) {
  const transcript = fullTranscript();
  if (!transcript) return;
  elements.explain.disabled = true;
  elements.question.disabled = true;
  elements.result.classList.remove("hidden");
  elements.result.textContent = "Le modèle local réfléchit…";
  elements.assistantStatus.textContent = "Requête envoyée à Ollama sur cette machine.";

  try {
    const selectedExcerpt = partialText || finalSegments[finalSegments.length - 1] || transcript;
    const response = await fetch(`${API_BASE}/api/assist`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action, transcript, selected_excerpt: selectedExcerpt })
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.detail || "Erreur pendant l'analyse.");
    elements.result.textContent = payload.answer;
    elements.assistantStatus.textContent = `Réponse produite par ${payload.model} en local.`;
  } catch (error) {
    elements.result.textContent = error?.message || "Impossible de contacter le modèle local.";
    elements.assistantStatus.textContent = "Vérifie qu'Ollama est démarré et que le modèle est installé.";
  } finally {
    const enabled = Boolean(fullTranscript());
    elements.explain.disabled = !enabled;
    elements.question.disabled = !enabled;
  }
}

elements.start.addEventListener("click", startCapture);
elements.stop.addEventListener("click", stopCapture);
elements.explain.addEventListener("click", () => askAssistant("explain"));
elements.question.addEventListener("click", () => askAssistant("question"));

elements.copy.addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(fullTranscript());
    elements.assistantStatus.textContent = "Transcription copiée. Tu peux la coller dans Google Docs.";
  } catch {
    elements.assistantStatus.textContent = "Copie impossible dans ce contexte.";
  }
});

elements.download.addEventListener("click", () => {
  const blob = new Blob([fullTranscript()], { type: "text/plain;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `transcription-cours-${new Date().toISOString().slice(0, 10)}.txt`;
  link.click();
  URL.revokeObjectURL(url);
});

elements.clear.addEventListener("click", () => {
  finalSegments = [];
  partialText = "";
  renderTranscript();
  elements.result.classList.add("hidden");
  elements.assistantStatus.textContent = "Transcription effacée de ce panneau.";
});

renderTranscript();
