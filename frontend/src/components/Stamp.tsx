import type { ReactNode } from "react";

export default function Stamp({
  verdict,
  children,
}: {
  verdict: "allow" | "warn" | "block";
  children: ReactNode;
}) {
  return <span className={"stamp " + verdict}>{children}</span>;
}
