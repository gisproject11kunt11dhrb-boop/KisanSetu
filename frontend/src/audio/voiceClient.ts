/**
 * Kisan-Setu voice engine.
 *  - Uplink: getUserMedia -> AudioWorklet (pcm-recorder) -> 16 kHz Int16 mono frames -> binary WS frames.
 *  - Downlink: base64 24 kHz Int16 PCM `audio` events -> gapless scheduled AudioBufferSources (jitter buffer).
 *  - Barge-in: an `interrupted` event stops every scheduled source synchronously and resets the play clock.
 */
import type { ServerEvent } from "../types";

export type ConnState = "idle" | "connecting" | "open" | "reconnecting" | "closed";
export type VoiceActivity = "idle" | "listening" | "speaking" | "interrupted";

export interface VoiceCallbacks {
  onEvent?: (e: ServerEvent) => void;
  onConn?: (s: ConnState) => void;
  onActivity?: (a: VoiceActivity) => void;
  onMicLevel?: (rms: number) => void;
  onMic?: (on: boolean) => void;
}

const OUT_RATE = 24000;
const IN_RATE = 16000;
const JITTER_LEAD_S = 0.08; // initial buffer before first chunk of a turn plays
const MAX_RECONNECTS = 3;

export const newSessionId = () =>
  "ks_" + Array.from(crypto.getRandomValues(new Uint8Array(9)), (b) => b.toString(16).padStart(2, "0")).join("");

function b64ToInt16(b64: string): Int16Array {
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return new Int16Array(bytes.buffer, 0, bytes.length >> 1);
}

export class VoiceClient {
  sessionId: string;
  private ws: WebSocket | null = null;
  private cb: VoiceCallbacks;
  private reconnects = 0;
  private terminal = false;
  private ended = false;
  private pingTimer: number | undefined;

  // playback
  private outCtx: AudioContext | null = null;
  private outGain: GainNode | null = null;
  private sources = new Set<AudioBufferSourceNode>();
  private playHead = 0;

  // capture
  private inCtx: AudioContext | null = null;
  private stream: MediaStream | null = null;
  private worklet: AudioWorkletNode | null = null;
  private ambient: { nodes: AudioNode[]; srcs: AudioScheduledSourceNode[] } | null = null;
  private ambientWanted = false;

  private activity: VoiceActivity = "idle";
  private interruptTimer: number | undefined;

  constructor(cb: VoiceCallbacks, sessionId = newSessionId()) {
    this.cb = cb;
    this.sessionId = sessionId;
  }

  get connected() {
    return this.ws?.readyState === WebSocket.OPEN;
  }
  get micOn() {
    return !!this.worklet;
  }

  // ------------------------------------------------------------------ socket
  connect(): Promise<void> {
    if (this.ws && this.ws.readyState <= WebSocket.OPEN) return Promise.resolve();
    if (this.ended) this.sessionId = newSessionId(); // fresh 180 s budget for a fresh conversation
    this.ended = false;
    this.terminal = false;
    this.ensureOutput();
    this.cb.onConn?.(this.reconnects ? "reconnecting" : "connecting");
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws/voice/${this.sessionId}`);
    this.ws = ws;
    return new Promise((resolve, reject) => {
      ws.onopen = () => {
        this.reconnects = 0;
        this.cb.onConn?.("open");
        this.pingTimer = window.setInterval(() => this.sendJson({ type: "ping" }), 15000);
        resolve();
      };
      ws.onerror = () => reject(new Error("WebSocket error"));
      ws.onmessage = (m) => {
        if (typeof m.data !== "string") return;
        let evt: ServerEvent;
        try {
          evt = JSON.parse(m.data) as ServerEvent;
        } catch {
          return;
        }
        this.handle(evt);
      };
      ws.onclose = (ev) => {
        window.clearInterval(this.pingTimer);
        if (this.ws === ws) this.ws = null;
        const retry = !this.terminal && ev.code !== 1000 && ev.code !== 1008 && this.reconnects < MAX_RECONNECTS;
        if (retry) {
          this.reconnects++;
          this.cb.onConn?.("reconnecting");
          window.setTimeout(() => this.connect().catch(() => undefined), 600 * 2 ** this.reconnects);
        } else {
          this.teardownMic();
          this.flushPlayback();
          this.setActivity("idle");
          this.ended = true;
          this.cb.onConn?.("closed");
        }
      };
    });
  }

  private handle(evt: ServerEvent) {
    switch (evt.type) {
      case "audio":
        this.enqueuePcm(b64ToInt16(evt.data), evt.sample_rate || OUT_RATE);
        break;
      case "interrupted":
        // CRITICAL barge-in path: flush BEFORE notifying the UI so the agent goes silent immediately.
        this.flushPlayback();
        this.setActivity("interrupted");
        window.clearTimeout(this.interruptTimer);
        this.interruptTimer = window.setTimeout(() => this.setActivity(this.micOn ? "listening" : "idle"), 900);
        break;
      case "session_timeout":
        this.terminal = true;
        break;
      case "session_end": // server ended deliberately (budget, idle, error, client end): never auto-reconnect
        this.terminal = true;
        break;
    }
    this.cb.onEvent?.(evt);
  }

  private sendJson(o: unknown) {
    if (this.connected) this.ws!.send(JSON.stringify(o));
  }

  /** Typed fallback; routed through server-side Model Armor screening before reaching Gemini. */
  async sendText(text: string) {
    const t = text.trim();
    if (!t) return;
    await this.connect();
    this.sendJson({ type: "text", text: t });
  }

  // ------------------------------------------------------------------ playback (24 kHz)
  private ensureOutput() {
    if (!this.outCtx) {
      this.outCtx = new AudioContext({ sampleRate: OUT_RATE, latencyHint: "interactive" });
      this.outGain = this.outCtx.createGain();
      this.outGain.connect(this.outCtx.destination);
    }
    if (this.outCtx.state === "suspended") void this.outCtx.resume();
  }

  private enqueuePcm(pcm: Int16Array, rate: number) {
    if (!pcm.length) return;
    this.ensureOutput();
    const ctx = this.outCtx!;
    const buf = ctx.createBuffer(1, pcm.length, rate);
    const ch = buf.getChannelData(0);
    for (let i = 0; i < pcm.length; i++) ch[i] = pcm[i] / 0x8000;
    const src = ctx.createBufferSource();
    src.buffer = buf;
    src.connect(this.outGain!);
    const now = ctx.currentTime;
    if (this.playHead < now) this.playHead = now + JITTER_LEAD_S; // underrun / new turn: rebuild lead
    src.start(this.playHead);
    this.playHead += buf.duration;
    this.sources.add(src);
    src.onended = () => {
      this.sources.delete(src);
      if (!this.sources.size && this.activity === "speaking") this.setActivity(this.micOn ? "listening" : "idle");
    };
    if (this.activity !== "interrupted") this.setActivity("speaking");
  }

  /** Stop all scheduled/playing agent audio synchronously and reset the jitter-buffer clock. */
  flushPlayback() {
    for (const s of this.sources) {
      s.onended = null;
      try {
        s.stop();
      } catch {
        /* not started yet */
      }
      s.disconnect();
    }
    this.sources.clear();
    this.playHead = 0;
  }

  // ------------------------------------------------------------------ capture (16 kHz)
  async startMic() {
    await this.connect();
    if (this.worklet) return;
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    const ctx = new AudioContext({ latencyHint: "interactive" });
    this.inCtx = ctx;
    await ctx.audioWorklet.addModule("/audio/pcm-recorder.worklet.js");
    const node = new AudioWorkletNode(ctx, "pcm-recorder", { processorOptions: { targetRate: IN_RATE } });
    node.port.onmessage = (m: MessageEvent<{ pcm?: ArrayBuffer; level?: number }>) => {
      if (m.data.pcm && this.connected) this.ws!.send(m.data.pcm);
      if (m.data.level !== undefined) this.cb.onMicLevel?.(m.data.level);
    };
    ctx.createMediaStreamSource(this.stream).connect(node);
    const sink = ctx.createGain();
    sink.gain.value = 0; // keep the worklet pulled by the graph without echoing the mic
    node.connect(sink).connect(ctx.destination);
    this.worklet = node;
    if (this.ambientWanted) this.startAmbient();
    this.cb.onMic?.(true);
    this.setActivity("listening");
  }

  stopMic() {
    this.sendJson({ type: "audio_stream_end" });
    this.teardownMic();
    this.setActivity(this.sources.size ? "speaking" : "idle");
  }

  private teardownMic() {
    this.stopAmbient();
    this.worklet?.port.close();
    this.worklet?.disconnect();
    this.worklet = null;
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
    void this.inCtx?.close().catch(() => undefined);
    this.inCtx = null;
    this.cb.onMicLevel?.(0);
    this.cb.onMic?.(false);
  }

  // ------------------------------------------------------------------ mandi ambient noise (local test aid)
  setAmbient(on: boolean) {
    this.ambientWanted = on;
    if (on && this.inCtx) this.startAmbient();
    if (!on) this.stopAmbient();
  }

  /** Synthesised crowd murmur (band-passed noise, slow AM) + 50 Hz mains hum, mixed into the uplink & speakers. */
  private startAmbient() {
    if (this.ambient || !this.inCtx || !this.worklet) return;
    const ctx = this.inCtx;
    const len = ctx.sampleRate * 3;
    const buf = ctx.createBuffer(1, len, ctx.sampleRate);
    const d = buf.getChannelData(0);
    let b0 = 0, b1 = 0, b2 = 0;
    for (let i = 0; i < len; i++) {
      const w = Math.random() * 2 - 1; // pink-ish noise (Paul Kellet economy filter)
      b0 = 0.99765 * b0 + w * 0.099046;
      b1 = 0.963 * b1 + w * 0.2965164;
      b2 = 0.57 * b2 + w * 1.0526913;
      d[i] = (b0 + b1 + b2 + w * 0.1848) * 0.12;
    }
    const noise = ctx.createBufferSource();
    noise.buffer = buf;
    noise.loop = true;
    const band = ctx.createBiquadFilter();
    band.type = "bandpass";
    band.frequency.value = 700;
    band.Q.value = 0.6;
    const murmur = ctx.createGain();
    murmur.gain.value = 0.25;
    const lfo = ctx.createOscillator();
    lfo.frequency.value = 0.35;
    const lfoDepth = ctx.createGain();
    lfoDepth.gain.value = 0.12;
    lfo.connect(lfoDepth).connect(murmur.gain);
    const hum = ctx.createOscillator();
    hum.frequency.value = 50;
    const humGain = ctx.createGain();
    humGain.gain.value = 0.015;
    const mix = ctx.createGain();
    mix.gain.value = 0.6;
    noise.connect(band).connect(murmur).connect(mix);
    hum.connect(humGain).connect(mix);
    const monitor = ctx.createGain();
    monitor.gain.value = 0.35;
    mix.connect(this.worklet);
    mix.connect(monitor).connect(ctx.destination);
    [noise, lfo, hum].forEach((s) => s.start());
    this.ambient = { nodes: [band, murmur, lfoDepth, humGain, mix, monitor], srcs: [noise, lfo, hum] };
  }

  private stopAmbient() {
    if (!this.ambient) return;
    this.ambient.srcs.forEach((s) => {
      try {
        s.stop();
      } catch {
        /* already stopped */
      }
      s.disconnect();
    });
    this.ambient.nodes.forEach((n) => n.disconnect());
    this.ambient = null;
  }

  // ------------------------------------------------------------------ lifecycle
  private setActivity(a: VoiceActivity) {
    if (a === this.activity) return;
    this.activity = a;
    this.cb.onActivity?.(a);
  }

  /** User-initiated end: tells the server to close (its `finally:` closes the LiveRequestQueue). */
  disconnect() {
    this.terminal = true;
    this.sendJson({ type: "end" });
    this.teardownMic();
    this.flushPlayback();
    const ws = this.ws;
    window.setTimeout(() => ws?.readyState === WebSocket.OPEN && ws.close(1000), 400);
    this.setActivity("idle");
  }

  dispose() {
    this.disconnect();
    window.clearTimeout(this.interruptTimer);
    void this.outCtx?.close().catch(() => undefined);
    this.outCtx = null;
  }
}
