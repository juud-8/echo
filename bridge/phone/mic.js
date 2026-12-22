// Microphone -> 40 ms frames of PCM16 mono 24 kHz, whatever rate the phone records at.
class Mic extends AudioWorkletProcessor {
  constructor() {
    super();
    this.step = sampleRate / 24000;
    this.sum = 0; this.count = 0; this.pos = 0;
    this.out = new Int16Array(960); this.n = 0;
  }
  process(inputs) {
    const ch = inputs[0][0];
    if (!ch) return true;
    for (const s of ch) {
      this.sum += s; this.count++; this.pos++;
      while (this.pos >= this.step) {
        this.pos -= this.step;
        const v = Math.max(-1, Math.min(1, this.count ? this.sum / this.count : s));
        this.sum = 0; this.count = 0;
        this.out[this.n++] = v * 32767;
        if (this.n === 960) {
          this.port.postMessage(this.out.buffer, [this.out.buffer]);
          this.out = new Int16Array(960); this.n = 0;
        }
      }
    }
    return true;
  }
}
registerProcessor("mic", Mic);
