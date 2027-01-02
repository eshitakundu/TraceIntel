import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { startMarble, type Act } from "../marble";

// The word joiner keeps a shortened address on one line.
const named = "0x1111…\u20601111";
const other = "0x0000…\u2060beef";

// Three USDC payments and TraceIntel's own answers to them, run on 2 January 2027.
const payments: {
  act: Act;
  name: string;
  signs: string;
  asked: string;
  answer: string;
}[] = [
  {
    act: "allow",
    name: "Pay the right person",
    signs: "50 USDC to 0x1111…1111",
    asked: `You said ${named}. It pays ${named}.`,
    answer: "Allow. It sends exactly what you asked for.",
  },
  {
    act: "block",
    name: "Pay a stranger",
    signs: "50 USDC to 0x0000…beef",
    asked: `You said ${named}. It pays ${other}.`,
    answer: "Block. That isn’t the address you gave.",
  },
  {
    act: "warn",
    name: "Pay “my designer”",
    signs: "50 USDC to 0x0000…beef",
    asked: `You said a name. It pays ${other}.`,
    answer: "Warn. Only you know if that address is right.",
  },
];

/** The first screen: a marble hand signs the headline, then whichever payment is picked. */
export default function SigningScene() {
  const scene = useRef<HTMLElement>(null);
  const marble = useRef<ReturnType<typeof startMarble> | null>(null);
  const picked = useRef("");
  const [act, setAct] = useState<Act>();
  // What stands on the line; the headline until a payment is written over it.
  const [signing, setSigning] = useState("");
  const [paused, setPaused] = useState(false);

  useEffect(() => {
    const el = scene.current!;
    const calm = matchMedia("(prefers-reduced-motion: reduce)");
    marble.current = startMarble(
      el.querySelector("canvas")!,
      el.querySelector(".rule")!,
      (caught, end) => {
        el.style.setProperty("--caught", caught + "px");
        el.style.setProperty("--end", end + "px");
      },
      (length) => {
        el.style.setProperty("--pen", length + "px");
        // The stylus is back at the start, so the line is empty: change the words.
        if (length < 6 || calm.matches) setSigning(picked.current);
      },
    );
    return () => marble.current?.stop();
  }, []);

  return (
    <section className="scene" aria-labelledby="hero-title" ref={scene}>
      <canvas aria-hidden="true" />
      <h1 id="hero-title" data-over={signing ? "" : undefined}>
        Nothing signed unread.
      </h1>
      {signing && (
        <p className="signing" aria-hidden="true">
          {signing}
        </p>
      )}
      <p className="scene-lead">
        Your AI agent is about to sign something. TraceIntel reads it first, and
        says stop when it isn&apos;t what you asked for.
      </p>
      <div className="rule" aria-hidden="true" />

      <div className="try" role="group" aria-label="Watch it sign a payment">
        {payments.map((item) => (
          <button
            type="button"
            className={item.act}
            aria-pressed={act === item.act}
            key={item.act}
            onClick={() => {
              setAct(item.act);
              picked.current = item.signs;
              marble.current?.play(item.act);
            }}
          >
            <strong>{item.name}</strong>
            <span className="asked">{item.asked}</span>
            {act === item.act && <span className="answer">{item.answer}</span>}
          </button>
        ))}
        <Link to="/check">Check your own payment</Link>
      </div>
      <p className="unseen" role="status">
        {payments.find((item) => item.act === act)?.answer}
      </p>

      <button
        type="button"
        className="motion-toggle"
        aria-label={paused ? "Play motion" : "Pause motion"}
        onClick={() => {
          setPaused(!paused);
          marble.current?.pause(!paused);
        }}
      >
        <svg viewBox="0 0 16 16" aria-hidden="true">
          <path d={paused ? "M3 1l12 7-12 7z" : "M2 1h4v14H2zM10 1h4v14h-4z"} />
        </svg>
      </button>
    </section>
  );
}
