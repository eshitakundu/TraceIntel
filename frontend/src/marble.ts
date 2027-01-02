/* Two marble hands, printed in dots. The dots keep their places, like a printing screen;
   the sculpture moves behind them and each dot swells or shrinks with the light it covers.
   One hand signs. The other lets it, hovers over it, or takes it by the wrist. */
import { dotScreen, greys } from "./dots";
import armSrc from "./assets/marble/arm.webp";
import gripSrc from "./assets/marble/grip.webp";

export type Act = "allow" | "warn" | "block";

// The stylus tip in the picture of the signing arm, as shares of its width and height.
const TIP = [0.857, 0.847];
// grip.webp: eight poses from open to closed, brightness on the left, cut-out on the right.
const POSES = 8;

const sine = (v: number) => 0.5 - Math.cos(Math.PI * v) / 2;
const settle = (v: number) => 1 - (1 - v) ** 4;
const clamp = (v: number) => Math.min(1, Math.max(0, v));

/** pen: 0 start of the line, 1 where it gets caught, 2 the end. reach: 1 is at the wrist.
 * close: 1 is a closed fist. lift: 1 is the stylus off the line. */
type Pose = { pen: number; reach: number; close: number; lift: number };
type Move = [
  part: keyof Pose,
  to: number,
  start: number,
  lasts: number,
  ease: (v: number) => number,
];

// The grip opens and withdraws while the hand slides back to sign the next thing.
const back: Move[] = [
  ["lift", 1, 0, 0.3, sine],
  ["close", 0, 0, 0.4, sine],
  ["reach", 0, 0.1, 1, sine],
  ["pen", 0, 0.25, 0.9, sine],
  ["lift", 0, 1.05, 0.25, sine],
];
const scripts: Record<"open" | Act, Move[]> = {
  // The hand writes the headline and is caught just before the end.
  open: [
    ["pen", 1, 0.2, 2.7, sine],
    ["reach", 1, 1.5, 1.25, settle],
    ["close", 1, 2.35, 0.45, sine],
  ],
  // Nobody steps in, so it signs to the end of the line.
  allow: [...back, ["pen", 2, 1.3, 2.1, sine]],
  // The other hand waits open above the wrist and the stylus leaves the line.
  warn: [
    ...back,
    ["pen", 1, 1.3, 1.8, sine],
    ["reach", 0.86, 2.1, 1.2, settle],
    ["close", 0.12, 2.1, 0.6, sine],
    ["lift", 1, 2.95, 0.5, sine],
  ],
  block: [
    ...back,
    ["pen", 1, 1.3, 1.8, sine],
    ["reach", 1, 1.9, 1.15, settle],
    ["close", 1, 2.65, 0.45, sine],
  ],
};
const finished: Record<Act, Pose> = {
  allow: { pen: 2, reach: 0, close: 0, lift: 0 },
  warn: { pen: 1, reach: 0.86, close: 0.12, lift: 1 },
  block: { pen: 1, reach: 1, close: 1, lift: 0 },
};

/** Draws on `canvas` with the stylus on `line`. Calls `onPen` with the line's length, in
 * pixels from its start, and `onLayout` with where the line is caught and where it ends. */
export function startMarble(
  canvas: HTMLCanvasElement,
  line: HTMLElement,
  onLayout: (caught: number, end: number) => void,
  onPen: (length: number) => void,
) {
  const screen = dotScreen(canvas);
  const calm = matchMedia("(prefers-reduced-motion: reduce)");
  let arm: Awaited<ReturnType<typeof greys>>;
  let grip: Awaited<ReturnType<typeof greys>>;
  let stopped = false;
  let paused = false;
  let visible = true;
  let raf = 0;
  let last = 0;
  let clock = 0;

  let act: Act = "block";
  let pose: Pose = { pen: 0, reach: 0, close: 0, lift: 0 };
  let from = pose;
  let script = scripts.open;
  let began = 0;

  let width = 0;
  let height = 0;
  let pictureWidth = 0;
  let lineY = 0;
  let lineX = 0;
  let caught = 0;
  let end = 0;

  function layout() {
    width = canvas.clientWidth;
    height = canvas.clientHeight;
    if (!width || !height) return;
    const tall = width < 761 || width < innerHeight || innerHeight < 481;
    screen.fit(width, height, tall);

    const box = canvas.getBoundingClientRect();
    const rule = line.getBoundingClientRect();
    lineX = rule.left - box.left;
    lineY = rule.top - box.top;
    // As large as it can be with the gripping hand still on screen.
    pictureWidth = Math.min(
      width * (tall ? 1.3 : 1),
      ((lineY + height * 0.07) / TIP[1]) * 1.5,
    );
    const most = pictureWidth * TIP[0];
    end = Math.min(most + (tall ? 0 : width * 0.05), width - lineX * 1.5);
    caught = end - pictureWidth * 0.115;
    onLayout(caught - lineX, end - lineX);

    onPen(penX() - lineX);
  }

  const penX = () =>
    pose.pen < 1
      ? lineX + (caught - lineX) * pose.pen
      : caught + (end - caught) * (pose.pen - 1);

  function advance(seconds: number) {
    const next = { ...from };
    for (const [part, to, start, lasts, ease] of script) {
      const t = clamp((seconds - start) / lasts);
      next[part] += (to - next[part]) * ease(t);
    }
    pose = next;
  }

  function draw(time: number, since: number) {
    const { grey: A, width: aw, height: ah } = arm;
    const { grey: G, width: gw } = grip;
    const half = gw / 2;
    const gh = grip.height / POSES;
    const w = pictureWidth;
    const h = (w * 2) / 3;
    // Both hands jolt as the grip closes, then breathe.
    const closing = script.find(([part, to]) => part === "close" && to === 1);
    const hit = closing ? since - closing[2] - closing[3] * 0.7 : -1;
    const jolt =
      hit > 0 ? Math.exp(-hit * 6) * Math.sin(hit * 26) * w * 0.006 : 0;
    const still = calm.matches;
    const breath = still ? 0 : Math.sin(time * 0.8) * 1.2;
    const armX = penX() - w * TIP[0] - jolt;
    const armY = lineY - h * TIP[1] - pose.lift * h * 0.035 + breath * 0.3;
    const away = 1 - pose.reach;
    const hover = pose.lift * (still ? 0 : Math.sin(time * 1.7)) * h * 0.008;
    const gripX = armX + away * w * 0.95 + breath * 0.5;
    const gripY = armY - away * h * 0.62 + hover;
    const at = Math.round(pose.close * (POSES - 1)) * gh;
    const toArm = aw / w;
    const toGrip = half / w;

    screen.print(
      (x, y) => {
        let tone = 0;
        // Past the left edge of the picture the forearm simply carries on.
        const ax = Math.max(1, ((x - armX) * toArm) | 0);
        const ay = ((y - armY) * toArm) | 0;
        if (ax < aw && ay >= 0 && ay < ah) tone = A[ay * aw + ax];
        if (pose.reach > 0.01) {
          let gx = (x - gripX) * toGrip;
          let gy = (y - gripY) * toGrip;
          // Past the right edge the other arm carries on along its own slope.
          if (gx > half - 3) {
            gy += (gx - half + 3) * 0.42;
            gx = half - 3;
          }
          if (gx >= 0 && gy < gh - 1) {
            if (gy < 0) gy = 0;
            const i = ((at + gy) | 0) * gw + (gx | 0);
            const cut = G[i + half];
            tone = (tone * (255 - cut)) / 255 + G[i];
          }
        }
        // The stone sinks into shadow behind the menu.
        return tone * clamp((y - 34) / 80);
      },
      time,
      still,
    );
  }

  function tick(now: number) {
    raf = 0;
    if (stopped || !arm || !width) return;
    const since = (now - began) / 1000;
    const moving = since < 6;
    // At rest the dots need no more than 30 frames a second.
    if (!moving && now - last < 30) return wake();
    if (!paused) clock += Math.min(0.1, (now - last) / 1000);
    last = now;
    if (calm.matches) pose = finished[act];
    else if (moving) advance(since);
    onPen(penX() - lineX);
    draw(clock, since);
    if (!calm.matches && visible && (moving || !paused)) wake();
  }
  const wake = () => {
    if (!stopped) raf ||= requestAnimationFrame(tick);
  };

  const seen = new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    if (visible) wake();
  });
  const size = new ResizeObserver(() => {
    layout();
    wake();
  });
  void Promise.all([greys(armSrc), greys(gripSrc), document.fonts.ready])
    .then(([a, b]) => {
      if (stopped) return;
      arm = a;
      grip = b;
      began = last = performance.now();
      size.observe(canvas);
      seen.observe(canvas);
    })
    // Without the pictures the headline and the check still have to read.
    .catch(() => onPen(Infinity));
  calm.addEventListener("change", wake);

  return {
    play(next: Act) {
      act = next;
      from = pose;
      script = scripts[next];
      began = performance.now();
      wake();
    },
    pause(value: boolean) {
      paused = value;
      wake();
    },
    stop() {
      stopped = true;
      cancelAnimationFrame(raf);
      size.disconnect();
      seen.disconnect();
      calm.removeEventListener("change", wake);
    },
  };
}
