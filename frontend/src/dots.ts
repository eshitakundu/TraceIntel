/* A printing screen: dots on a fixed grid that swell with the brightness behind them. */
const clamp = (v: number) => Math.min(1, Math.max(0, v));

const SIZES = 20;
const STEPS = 4; // quarter-pixel places, so slow drift never jumps

/** Anti-aliased discs for every dot size and quarter-pixel place. */
function discs(maxRadius: number) {
  return Array.from({ length: SIZES * STEPS * STEPS }, (_, i) => {
    const r = (maxRadius * (Math.floor(i / STEPS / STEPS) + 1)) / SIZES;
    const fx = (i % STEPS) / STEPS;
    const fy = (Math.floor(i / STEPS) % STEPS) / STEPS;
    const half = Math.ceil(r + 0.5);
    const side = half * 2 + 1;
    const alpha = new Uint8Array(side * side);
    for (let y = 0; y < side; y++)
      for (let x = 0; x < side; x++) {
        const gap = clamp(r + 0.5 - Math.hypot(x - half - fx, y - half - fy));
        alpha[y * side + x] = 255 * Math.min(1, r * 1.8) * gap;
      }
    return { half, side, alpha };
  });
}

export async function greys(src: string) {
  const image = new Image();
  image.src = src;
  await image.decode();
  const canvas = document.createElement("canvas");
  const width = (canvas.width = image.naturalWidth);
  const height = (canvas.height = image.naturalHeight);
  const pen = canvas.getContext("2d", { willReadFrequently: true })!;
  pen.drawImage(image, 0, 0);
  const rgba = pen.getImageData(0, 0, width, height).data;
  const grey = new Uint8Array(width * height);
  for (let i = 0; i < grey.length; i++) grey[i] = rgba[i * 4];
  return { grey, width, height };
}

/** A dot screen on `canvas`, in the canvas's text colour. Call `fit` whenever it is resized. */
export function dotScreen(canvas: HTMLCanvasElement) {
  const context = canvas.getContext("2d")!;
  const [r, g, b] = getComputedStyle(canvas).color.match(/\d+/g)!.map(Number);
  const ink = (b << 16) | (g << 8) | r;
  const phases = Float32Array.from({ length: 4096 }, Math.random);
  let scale = 1;
  let pitch = 4;
  let frame: ImageData;
  let pixels: Uint32Array;
  let stamps: ReturnType<typeof discs> = [];

  return {
    fit(width: number, height: number, fine: boolean) {
      scale = Math.min(fine ? 2 : 1.5, devicePixelRatio || 1);
      pitch = fine ? 2.9 : Math.max(3.3, width / 420);
      canvas.width = width * scale;
      canvas.height = height * scale;
      frame = context.createImageData(canvas.width, canvas.height);
      pixels = new Uint32Array(frame.data.buffer);
      stamps = discs(pitch * 0.6 * scale);
    },
    /** `toneAt` gives the brightness, 0 to 255, at a place in CSS pixels. */
    print(
      toneAt: (x: number, y: number) => number,
      time: number,
      still: boolean,
    ) {
      const W = canvas.width;
      const H = canvas.height;
      const sway = still ? 0 : pitch * 0.12;
      pixels.fill(0);
      for (let row = 0, y = pitch / 2; y * scale < H; y += pitch * 0.866, row++)
        for (
          let x = row % 2 ? pitch : pitch / 2, n = row * 89;
          x * scale < W;
          x += pitch, n++
        ) {
          const tone = toneAt(x, y);
          if (tone < 8) continue;
          const own = phases[n & 4095];
          const level = Math.min(
            SIZES - 1,
            (Math.pow(tone / 255, 0.72) * SIZES) | 0,
          );
          const px =
            (x + Math.sin(time * (0.7 + own) + own * 40) * sway) * scale;
          const py =
            (y + Math.cos(time * (0.6 + own) + own * 70) * sway) * scale;
          const fx = ((px % 1) * STEPS) | 0;
          const fy = ((py % 1) * STEPS) | 0;
          const { half, side, alpha } =
            stamps[(level * STEPS + fy) * STEPS + fx];
          const ix = (px | 0) - half;
          const iy = (py | 0) - half;
          if (ix < 0 || iy < 0 || ix + side > W || iy + side > H) continue;
          for (
            let sy = 0, s = 0, to = iy * W + ix;
            sy < side;
            sy++, to += W - side
          )
            for (let sx = 0; sx < side; sx++, to++, s++) {
              const a = alpha[s];
              if (a > pixels[to] >>> 24) pixels[to] = (a << 24) | ink;
            }
        }
      context.putImageData(frame, 0, 0);
    },
  };
}
