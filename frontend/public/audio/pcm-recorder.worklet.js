// AudioWorklet: mic Float32 @ context rate -> 16 kHz Int16 mono PCM, ~100 ms frames + RMS level.
class PcmRecorder extends AudioWorkletProcessor {
  constructor(options) {
    super();
    this.target = (options.processorOptions && options.processorOptions.targetRate) || 16000;
    this.ratio = sampleRate / this.target;
    this.frame = new Int16Array(this.target / 10);
    this.idx = 0;
    this.pos = 0; // fractional read position carried across render quanta
    this.carry = new Float32Array(0);
    this.lvlSum = 0; this.lvlN = 0;
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    const buf = new Float32Array(this.carry.length + ch.length);
    buf.set(this.carry); buf.set(ch, this.carry.length);
    let sumSq = 0;
    for (let i = 0; i < ch.length; i++) sumSq += ch[i] * ch[i];
    let pos = this.pos;
    while (pos + this.ratio <= buf.length) {
      // box-filter average over the source window (anti-alias) then quantize
      const start = Math.floor(pos), end = Math.min(buf.length, Math.floor(pos + this.ratio));
      let acc = 0, n = 0;
      for (let j = start; j < Math.max(end, start + 1); j++) { acc += buf[j]; n++; }
      const s = Math.max(-1, Math.min(1, acc / n));
      this.frame[this.idx++] = s < 0 ? s * 0x8000 : s * 0x7fff;
      if (this.idx === this.frame.length) {
        this.port.postMessage({ pcm: this.frame.buffer }, [this.frame.buffer]);
        this.frame = new Int16Array(this.target / 10);
        this.idx = 0;
      }
      pos += this.ratio;
    }
    const consumed = Math.floor(pos);
    this.carry = buf.slice(consumed);
    this.pos = pos - consumed;
    this.lvlSum += sumSq; this.lvlN += ch.length;
    if (this.lvlN >= sampleRate / 20) { // ~20 level updates/s
      this.port.postMessage({ level: Math.sqrt(this.lvlSum / this.lvlN) });
      this.lvlSum = 0; this.lvlN = 0;
    }
    return true;
  }
}
registerProcessor("pcm-recorder", PcmRecorder);
