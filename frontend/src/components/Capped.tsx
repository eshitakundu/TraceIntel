import { useEffect, useRef, useState, type ReactNode } from "react";
import { flushSync } from "react-dom";

/**
 * A long list that shows its first `limit` items and a "Show all" button. Every item stays
 * in the page (hidden, not removed), so an evidence link can find its target and open the
 * list around it: see `revealEvidence`.
 */
export default function Capped({
  total,
  limit,
  noun,
  children,
}: {
  total: number;
  limit: number;
  noun: string;
  children: (hidden: (index: number) => boolean) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  // Hiding one or two items saves nothing and costs a click.
  const cappable = total > limit + 2;
  const capped = cappable && !open;
  useEffect(() => {
    const element = box.current;
    if (!element) return;
    const reveal = () => flushSync(() => setOpen(true));
    element.addEventListener("reveal", reveal);
    return () => element.removeEventListener("reveal", reveal);
  }, []);
  return (
    <div className="capped" ref={box}>
      {children((index) => capped && index >= limit)}
      {cappable && (
        <button
          type="button"
          className="show-more"
          aria-expanded={open}
          onClick={() => setOpen((value) => !value)}
        >
          {open ? "Show fewer" : "Show all " + total + " " + noun}
        </button>
      )}
    </div>
  );
}
