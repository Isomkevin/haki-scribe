// HakiScribe capture worklet: forwards raw mono samples from the audio thread.
// Resampling, live framing and the kept recording are handled by WebCaptureEngine.
class HakiCaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.size = 2048; // ~43 ms at 48 kHz
    this.buffer = new Float32Array(this.size);
    this.filled = 0;
  }

  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (channel) {
      let offset = 0;
      while (offset < channel.length) {
        const take = Math.min(channel.length - offset, this.size - this.filled);
        this.buffer.set(channel.subarray(offset, offset + take), this.filled);
        this.filled += take;
        offset += take;
        if (this.filled === this.size) {
          this.port.postMessage(this.buffer, [this.buffer.buffer]);
          this.buffer = new Float32Array(this.size);
          this.filled = 0;
        }
      }
    }
    return true;
  }
}

registerProcessor("haki-capture", HakiCaptureProcessor);
