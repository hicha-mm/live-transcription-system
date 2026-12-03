let mediaStream = null;
let audioContext = null;
let sourceNode = null;
let processorNode = null;
let silentGain = null;
let socket = null;

function notify(type, extra = {}) {
  chrome.runtime.sendMessage({ type, ...extra }).catch(() => {
    // The side panel may be closed. Capture can continue until Stop is pressed.
  });
}

function downsample(input, inputRate, outputRate = 16000) {
  if (inputRate === outputRate) return input;
  const ratio = inputRate / outputRate;
  const outputLength = Math.floor(input.length / ratio);
  const output = new Float32Array(outputLength);

  for (let i = 0; i < outputLength; i += 1) {
    const start = Math.floor(i * ratio);
    const end = Math.max(start + 1, Math.floor((i + 1) * ratio));
    let sum = 0;
    for (let j = start; j < Math.min(end, input.length); j += 1) {
      sum += input[j];
    }
    output[i] = sum / Math.max(1, Math.min(end, input.length) - start);
  }
  return output;
}

function floatToPcm16(samples) {
  const pcm = new Int16Array(samples.length);
  for (let i = 0; i < samples.length; i += 1) {
    const sample = Math.max(-1, Math.min(1, samples[i]));
    pcm[i] = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
  }
  return pcm;
}

async function startCapture({ streamId, wsUrl }) {
  await stopCapture(false);
  notify("CAPTURE_EVENT", { event: { type: "status", message: "Accès à l'audio de l'onglet…" } });

  try {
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
      if (!socket || socket.readyState !== WebSocket.OPEN) return;
      const inputBuffer = event.inputBuffer;
      const left = inputBuffer.getChannelData(0);
      let mono = left;
      if (inputBuffer.numberOfChannels > 1) {
        const right = inputBuffer.getChannelData(1);
        mono = new Float32Array(left.length);
        for (let i = 0; i < left.length; i += 1) mono[i] = (left[i] + right[i]) / 2;
      }
      const samples16k = downsample(mono, audioContext.sampleRate, 16000);
      if (!samples16k.length) return;
      socket.send(floatToPcm16(samples16k).buffer);
    };

    sourceNode.connect(processorNode);
    processorNode.connect(silentGain);
    silentGain.connect(audioContext.destination);

    // tabCapture stops normal tab playback unless the captured stream is routed
    // back to the destination. This direct connection keeps the lesson audible.
    sourceNode.connect(audioContext.destination);

    const audioTrack = mediaStream.getAudioTracks()[0];
    if (audioTrack) {
      audioTrack.addEventListener("ended", () => {
        notify("CAPTURE_EVENT", { event: { type: "status", message: "La piste audio de l'onglet s'est arrêtée." } });
      });
    }

    socket = new WebSocket(wsUrl);
    socket.binaryType = "arraybuffer";
    socket.onopen = () => {
      notify("CAPTURE_EVENT", { event: { type: "status", message: "Audio connecté au moteur local." } });
    };
    socket.onmessage = (message) => {
      try {
        const payload = JSON.parse(message.data);
        notify("CAPTURE_EVENT", { event: payload });
      } catch {
        notify("CAPTURE_EVENT", { event: { type: "error", message: "Réponse serveur illisible." } });
      }
    };
    socket.onerror = () => {
      notify("CAPTURE_EVENT", { event: { type: "error", message: "Connexion au serveur local impossible. Vérifie que le backend tourne sur 127.0.0.1:8000." } });
    };
    socket.onclose = () => {
      notify("CAPTURE_EVENT", { event: { type: "status", message: "Connexion audio fermée." } });
    };

    notify("CAPTURE_EVENT", { event: { type: "started", message: "Capture active." } });
  } catch (error) {
    notify("CAPTURE_EVENT", {
      event: {
        type: "error",
        message: error?.message || "Impossible de capturer l'audio de cet onglet."
      }
    });
    await stopCapture(false);
  }
}

async function stopCapture(sendStopped = true) {
  if (socket) {
    const activeSocket = socket;
    try {
      if (activeSocket.readyState === WebSocket.OPEN) {
        activeSocket.send("STOP");
        // Give the backend time to flush the final spoken phrase before closing.
        await new Promise((resolve) => {
          let settled = false;
          const finish = () => {
            if (settled) return;
            settled = true;
            clearTimeout(timeoutId);
            resolve();
          };
          const timeoutId = setTimeout(finish, 2500);
          activeSocket.addEventListener("message", (event) => {
            try {
              if (JSON.parse(event.data).type === "stopped") finish();
            } catch {}
          });
          activeSocket.addEventListener("close", finish, { once: true });
        });
      }
      activeSocket.close();
    } catch {
      // Ignore a socket that is already closed.
    }
    socket = null;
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

  if (sendStopped) {
    notify("CAPTURE_EVENT", { event: { type: "stopped", message: "Capture arrêtée." } });
  }
}

chrome.runtime.onMessage.addListener((message) => {
  if (message?.target !== "offscreen") return;

  if (message.type === "START_CAPTURE") {
    void startCapture(message);
  } else if (message.type === "STOP_CAPTURE") {
    void stopCapture(true);
  }
});
