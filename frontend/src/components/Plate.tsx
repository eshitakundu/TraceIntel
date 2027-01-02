import { useEffect, useRef, type ReactNode } from "react";
import { dotScreen, greys } from "../dots";

// Places in a picture are in its own pixels; `box` is the part that is shown.
type Art = {
  box: [left: number, top: number, right: number, bottom: number];
  /** The most of the band's width it may take; above 1 it runs off both sides. */
  span: number;
  /** Which point of the picture stands at (x, y), some seconds after it appeared. */
  act?: (x: number, y: number, seconds: number) => [number, number];
};

// The drums of the column, left edge first.
const drums = [0, 162, 387, 624, 858, 1095, 1290];
const ease = (t: number) => 1 - (1 - Math.min(1, t)) ** 4;

/** How far the gaze has gone along the line it reads: twice across, then at rest. */
function gaze(seconds: number) {
  const line = (seconds - 0.8) / 2.6;
  if (line <= 0 || line >= 2) return 0;
  const along = line % 1;
  // Out from the middle, in small steps as a reader's eyes go, and back.
  const step = (Math.floor(along * 5) + ease((along * 5) % 1)) / 5;
  return Math.sin(step * 2 * Math.PI) * 34;
}

const art = {
  // Reads along the line below it.
  eyes: {
    box: [0, 200, 1536, 800],
    span: 1,
    act(x, y, seconds) {
      const look = gaze(seconds);
      if (!look) return [x, y];
      for (const [cx, cy] of [
        [384, 560],
        [1256, 612],
      ]) {
        const away = ((x - cx) / 105) ** 2 + ((y - cy) / 50) ** 2;
        if (away < 1) return [x - look * (1 - away) ** 2, y];
      }
      return [x, y];
    },
  },
  // Turns a quarter on its shaft, from edge-on to flat.
  key: {
    box: [6, 200, 1530, 760],
    span: 0.94,
    act(x, y, seconds) {
      const turned = ease((seconds - 0.4) / 1.5);
      // The shaft and its collars are round, so they look the same all the way.
      const shaft =
        x > 428 && x < 1205 && Math.abs(y - 505) < (x < 1185 ? 130 : 62);
      if (turned >= 1 || shaft) return [x, y];
      const flat = Math.max(
        0.16,
        Math.sin((Math.max(0, turned) * Math.PI) / 2),
      );
      return [x, 505 + (y - 505) / flat];
    },
  },
  // Level at first, then it tips to the side with the stone.
  scales: {
    box: [0, 30, 1536, 1000],
    span: 0.9,
    act(x, y, seconds) {
      const t = Math.max(0, seconds - 0.35);
      const swing = Math.exp(-1.9 * t) * Math.cos(3 * t);
      const from = x - 772;
      if (Math.abs(from) < 90 || (y > 620 && Math.abs(from) < 300))
        return [x, y];
      // Each bowl hangs straight down from its end of the beam.
      const out = Math.abs(from);
      const arm =
        out > 560 || (y > 300 && out > 330) ? Math.sign(from) * 560 : from;
      return [x, y - arm * 0.13 * swing];
    },
  },
  // Whole at first, then the drums draw apart.
  column: {
    box: [-90, 240, 1630, 750],
    span: 0.96,
    act(x, y, seconds) {
      const apart = -16 + 42 * ease(Math.max(0, seconds - 0.35) / 1.7);
      for (let i = drums.length - 1; i >= 0; i--) {
        const from = x - (i - 3) * apart;
        if (from >= drums[i] && from < (drums[i + 1] ?? 1536)) return [from, y];
      }
      return [-1, y];
    },
  },
  // Shut at first, then the jaw drops and it speaks.
  mouth: {
    box: [0, 0, 1254, 1254],
    span: 0.9,
    act(x, y, seconds) {
      const side = Math.abs(x - 634) / 330;
      if (side >= 1 || y < 675) return [x, y];
      const shut = 1 - ease((seconds - 0.5) / 1.6);
      const lip = 675 + 145 * (1 - 0.85 * Math.min(1, shut) * (1 - side ** 2));
      if (y < lip) return [x, 675 + ((y - 675) * 145) / (lip - 675)];
      return y < 1180
        ? [x, 820 + ((y - lip) * (1180 - 820)) / (1180 - lip)]
        : [x, y];
    },
  },
  hourglass: { box: [0, 200, 1536, 824], span: 0.9 },
  plinth: { box: [0, 200, 1536, 824], span: 0.94 },
} satisfies Record<string, Art>;

/** The dark band that opens a page: one sculpture, and the title on a line under it. */
export default function Plate({
  show,
  children,
}: {
  show: keyof typeof art;
  children: ReactNode;
}) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const canvas = ref.current!;
    const { box, span, act }: Art = art[show];
    const [left, top, right, bottom] = box;
    const calm = matchMedia("(prefers-reduced-motion: reduce)");
    const screen = dotScreen(canvas);
    let picture: Awaited<ReturnType<typeof greys>> | undefined;
    let raf = 0;
    let began = 0;
    let last = 0;
    let visible = true;
    let stopped = false;
    let toPicture = 1;
    let x0 = 0;
    let y0 = 0;
    let height = 0;
    let shadow = 20;

    function layout() {
      const width = canvas.clientWidth;
      height = canvas.clientHeight;
      if (!width || !height) return;
      const phone = width < 761;
      const clear = phone ? 78 : 70; // below the menu
      // The eyes fill the band, so they sink into shadow behind the menu instead.
      shadow = show === "eyes" ? clear - 16 : 20;
      screen.fit(width, height, phone);
      const wide = Math.min(
        width * span,
        // The foot of the picture may sink into the shadow behind the title.
        ((height - clear - 10) * (right - left)) / (bottom - top),
      );
      const shown = span === 1 ? width : wide;
      toPicture = (right - left) / shown;
      x0 = (width - shown) / 2;
      const tall = (bottom - top) / toPicture;
      y0 =
        show === "eyes"
          ? height * 0.54 - (560 - top) / toPicture // the eyes stay in view
          : Math.max(clear, (height - tall) / 2 - 14);
    }
    function tick(now: number) {
      raf = 0;
      if (stopped || !picture || !height) return;
      if (now - last < 30) return wake();
      last = now;
      const { grey, width: w, height: h } = picture;
      const time = (now - began) / 1000;
      const seconds = calm.matches ? 99 : time;
      screen.print(
        (sx, sy) => {
          let x = (sx - x0) * toPicture + left;
          let y = (sy - y0) * toPicture + top;
          if (act) [x, y] = act(x, y, seconds);
          if (x < 0 || x >= w || y < 0 || y >= h) return 0;
          const shade = Math.min(1, (sy - shadow) / 70, (height - sy) / 90);
          return shade > 0 ? grey[(y | 0) * w + (x | 0)] * shade : 0;
        },
        time,
        calm.matches,
      );
      if (visible && !calm.matches) wake();
    }
    const wake = () => {
      if (!stopped) raf ||= requestAnimationFrame(tick);
    };
    const size = new ResizeObserver(() => {
      layout();
      last = 0;
      wake();
    });
    const seen = new IntersectionObserver(([entry]) => {
      visible = entry.isIntersecting;
      if (visible) wake();
    });
    void import(`../assets/marble/${show}.webp`)
      .then((file: { default: string }) => greys(file.default))
      .then((loaded) => {
        if (stopped) return;
        picture = loaded;
        began = performance.now();
        size.observe(canvas);
        seen.observe(canvas);
      })
      // The title reads without its picture.
      .catch(() => undefined);
    calm.addEventListener("change", wake);
    return () => {
      stopped = true;
      cancelAnimationFrame(raf);
      size.disconnect();
      seen.disconnect();
      calm.removeEventListener("change", wake);
    };
  }, [show]);

  return (
    <header className={"plate " + show}>
      <canvas ref={ref} aria-hidden="true" />
      {children}
    </header>
  );
}
