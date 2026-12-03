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

async function startCapture() {
  elements.start.disabled = true;
  setStatus("Vérification du serveur local…");
  try {
    await ensureBackend();
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab?.id) throw new Error("Impossible de trouver l'onglet actif.");

    const streamId = await chrome.tabCapture.getMediaStreamId({ targetTabId: tab.id });
    const offscreenUrl = chrome.runtime.getURL("offscreen.html");
    const contexts = await chrome.runtime.getContexts({
      contextTypes: ["OFFSCREEN_DOCUMENT"],
      documentUrls: [offscreenUrl]
    });
    if (!contexts.length) {
      await chrome.offscreen.createDocument({
        url: "offscreen.html",
        reasons: ["USER_MEDIA"],
        justification: "Capturer l'audio de l'onglet courant et le transmettre au moteur Whisper local."
      });
    }

    await chrome.runtime.sendMessage({
      target: "offscreen",
      type: "START_CAPTURE",
      streamId,
      wsUrl: WS_URL
    });
    setCaptureState(true);
    setStatus("Capture demandée. Chargement de Whisper…");
  } catch (error) {
    setCaptureState(false);
    setStatus(error?.message || "Impossible de démarrer la capture.", "error");
    elements.start.disabled = false;
  }
}

async function stopCapture() {
  try {
    await chrome.runtime.sendMessage({ target: "offscreen", type: "STOP_CAPTURE" });
  } catch {
    // Offscreen document may already be closed.
  }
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

chrome.runtime.onMessage.addListener((message) => {
  if (message?.type === "CAPTURE_EVENT") handleCaptureEvent(message.event);
});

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
