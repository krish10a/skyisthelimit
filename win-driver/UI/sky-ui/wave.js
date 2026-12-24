// The voice shape: a mountain ridge that rises with the real microphone/TTS level
// and 8 log-spaced voice-formant bands, matching Sky is the Limit v0.9.3's 6-octave ridge math.
const hash = (n) => {
  const s = Math.sin(n * 127.1) * 43758.5453;
  return s - Math.floor(s);
};
const noise = (x) => {
  const i = Math.floor(x);
  const f = x - i;
  const u = f * f * (3 - 2 * f);
  return hash(i) * (1 - u) + hash(i + 1) * u;
};
function ridge(x, seed) {
  let value = 0;
  let size = 0.56;
  let rate = 1;
  for (let octave = 0; octave < 6; octave++) {
    value +=
      size * (1 - Math.abs(2 * noise(x * rate + seed + octave * 17) - 1));
    size *= 0.46;
    rate *= 2.07;
  }
  return value;
}

const ATTACK_ALPHA = 0.40;
const RELEASE_ALPHA = 0.15;
const STALE_DECAY_MS = 180;
const ACTIVE_AMBIENT_FLOOR = 0.04;

const clamp01 = (v) => {
  const n = Number(v);
  return Number.isFinite(n) ? Math.max(0, Math.min(1, n)) : 0;
};

function drawWave(canvas, level, bands, time) {
  const ratio = Math.min(2, devicePixelRatio) || 1;
  const { clientWidth: width, clientHeight: height } = canvas;
  if (!width || !height) return false;
  const targetW = Math.round(width * ratio);
  const targetH = Math.round(height * ratio);
  if (canvas.width !== targetW || canvas.height !== targetH) {
    canvas.width = targetW;
    canvas.height = targetH;
  }
  const context = canvas.getContext("2d");
  if (!context) return false;
  const style = getComputedStyle(canvas);
  const rootStyle = getComputedStyle(document.documentElement);
  const glowEnabled = rootStyle.getPropertyValue("--glass-glow").trim() !== "0";
  const glowColor = (
    style.getPropertyValue("--wave-glow").trim() ||
    style.getPropertyValue("--color-glow").trim()
  );

  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  context.clearRect(0, 0, width, height);
  const base = height - 1.5;

  const passes = [
    ["--wave-color-secondary", "--color-ice", 0.35, 1.7, 1.12, 10],
    ["--wave-color-primary", "--color-text", 0.95, 1.0, 0.85, 6],
  ];

  for (const [primaryVar, fallbackVar, alpha, pace, stretch, blurPx] of passes) {
    const color =
      style.getPropertyValue(primaryVar).trim() ||
      style.getPropertyValue(fallbackVar).trim() ||
      "#67e8f9";

    context.beginPath();
    context.moveTo(0, base);
    for (let x = 0; x <= width; x += 2) {
      const normX = x / width;
      const edge = Math.sin(Math.PI * normX);
      const u = normX * 7;
      const i0 = Math.min(7, Math.floor(u));
      const i1 = Math.min(7, i0 + 1);
      const frac = u - i0;
      const bandVal = bands[i0] * (1 - frac) + bands[i1] * frac;
      const localLevel = Math.max(0, Math.min(1.2, level * 0.45 + bandVal * 0.65));
      const peak = ridge(normX * 4.5 + time / (900 * pace), 5 + pace * 9);
      context.lineTo(
        x,
        base - edge * (2 + peak * (4 + localLevel * 19) * (height / 26)) * stretch,
      );
    }
    context.lineTo(width, base);
    context.closePath();
    context.globalAlpha = alpha;
    context.fillStyle = color;
    if (glowEnabled && glowColor) {
      context.shadowColor = glowColor;
      context.shadowBlur = blurPx;
    } else {
      context.shadowBlur = 0;
    }
    context.fill();
  }

  context.shadowBlur = 0;
  context.globalAlpha = 1;
  return true;
}

// Draws only while the canvas is on screen. Levels arrive with the audio or C# WebView2 bridge.
class Wave {
  constructor(canvas) {
    this.canvas = canvas;
    this.level = 0;
    this.target = 0;
    this.peak = 0;
    this.bands = new Float32Array(8);
    this.targetBands = new Float32Array(8);
    this.source = "idle";
    this.speaking = false;
    this.lastFrameAt = 0;
    this.frameCount = 0;
    this.frame = null;
    this.active = false;
    this.still =
      typeof matchMedia === "function"
        ? matchMedia("(prefers-reduced-motion: reduce)")
        : { matches: false };

    if (typeof window !== "undefined") {
      window.__skyisthelimitWave = this;
    }
  }

  _getBarState() {
    return document.getElementById("bar")?.dataset?.state || "idle";
  }

  _isActiveState() {
    const s = this._getBarState();
    return s === "listening" || s === "speaking";
  }

  set(level) {
    const clamped = clamp01(level);
    this.setFrame({
      level: clamped,
      peak: clamped,
      bands: [clamped, clamped, clamped, clamped, clamped, clamped, clamped, clamped],
      speaking: clamped > 0.02,
      source: this.source || "mic",
    });
  }

  setFrame(frame) {
    if (!frame || typeof frame !== "object") return;
    const level = clamp01(frame.level);
    const peak = frame.peak !== undefined ? clamp01(frame.peak) : level;
    const bands = Array.isArray(frame.bands) ? frame.bands : null;

    this.target = level;
    this.peak = peak;
    this.source = typeof frame.source === "string" && frame.source ? frame.source : "mic";
    this.speaking = typeof frame.speaking === "boolean" ? frame.speaking : level > 0.02;
    this.lastFrameAt = performance.now();

    for (let i = 0; i < 8; i++) {
      this.targetBands[i] = bands && i < bands.length ? clamp01(bands[i]) : level;
    }

    if (this.canvas && !this.canvas.hidden && !this.frame) {
      if (this._isActiveState() || level > 0.005) {
        this.start();
      }
    }
  }

  start() {
    if (typeof window !== "undefined") {
      window.__skyisthelimitWave = this;
    }
    if (!this.canvas || this.canvas.hidden) return;
    if (this.frame) return;
    this.active = true;

    const step = (time) => {
      if (!this.canvas || this.canvas.hidden) {
        this.stop();
        return;
      }

      const now = performance.now();
      const activeState = this._isActiveState();
      const ambientFloor = activeState ? ACTIVE_AMBIENT_FLOOR : 0;

      // Stale-frame decay: after > 180 ms without a new frame, decay smoothly toward ambient floor.
      if (this.lastFrameAt === 0 || now - this.lastFrameAt > STALE_DECAY_MS) {
        this.speaking = false;
        this.target += (ambientFloor - this.target) * RELEASE_ALPHA;
        if (Math.abs(this.target - ambientFloor) < 0.002) {
          this.target = ambientFloor;
        }
        this.peak += (ambientFloor - this.peak) * RELEASE_ALPHA;
        if (Math.abs(this.peak - ambientFloor) < 0.002) {
          this.peak = ambientFloor;
        }
        for (let i = 0; i < 8; i++) {
          this.targetBands[i] += (ambientFloor - this.targetBands[i]) * RELEASE_ALPHA;
          if (Math.abs(this.targetBands[i] - ambientFloor) < 0.002) {
            this.targetBands[i] = ambientFloor;
          }
        }
      }

      // Asymmetric exponential attack (0.40) and release (0.15)
      const kLevel = this.target > this.level ? ATTACK_ALPHA : RELEASE_ALPHA;
      this.level += (this.target - this.level) * kLevel;
      for (let i = 0; i < 8; i++) {
        const kBand = this.targetBands[i] > this.bands[i] ? ATTACK_ALPHA : RELEASE_ALPHA;
        this.bands[i] += (this.targetBands[i] - this.bands[i]) * kBand;
      }

      // Idle / standby throttling: stop rAF at ~0% CPU once settled at zero
      if (!activeState && this.target <= 0.002 && this.level < 0.003) {
        this.level = 0;
        this.peak = 0;
        this.bands.fill(0);
        this.targetBands.fill(0);
        drawWave(this.canvas, 0, this.bands, 0);
        this.frame = null;
        this.active = false;
        return;
      }

      if (drawWave(this.canvas, this.level, this.bands, this.still.matches ? 0 : time)) {
        this.frameCount++;
      }
      this.frame = requestAnimationFrame(step);
    };

    this.frame = requestAnimationFrame(step);
  }

  stop() {
    if (this.frame) {
      cancelAnimationFrame(this.frame);
    }
    this.frame = null;
    this.active = false;
    this.level = 0;
    this.target = 0;
    this.peak = 0;
    this.speaking = false;
    this.lastFrameAt = 0;
    this.bands.fill(0);
    this.targetBands.fill(0);
    if (this.canvas && this.canvas.width > 0 && this.canvas.height > 0) {
      const ctx = this.canvas.getContext("2d");
      ctx?.clearRect(0, 0, this.canvas.width, this.canvas.height);
    }
  }
}

// Speech sits between about -50 and -15 dB. Map that range to the ridge.
function loudness(bytes) {
  const samples = new Int16Array(bytes.buffer ?? bytes);
  if (!samples.length) return 0;
  let power = 0;
  for (const sample of samples) power += sample * sample;
  const db = 10 * Math.log10(power / samples.length / 2 ** 30 + 1e-9);
  return Math.max(0, Math.min(1, (db + 52) / 36));
}

if (typeof module !== "undefined") module.exports = { loudness, ridge, Wave };
