import { revealEvidence } from "./revealEvidence";

/** Footnote-style links to the evidence behind a sentence: quiet until hovered. */
export default function EvidenceLinks({ ids }: { ids: string[] }) {
  if (!ids.length) return null;
  return (
    <sup className="evidence-links">
      {ids.map((id, index) => (
        <a
          key={id}
          href={"#evidence-" + encodeURIComponent(id)}
          aria-label={index + 1 + ": View evidence " + id}
          title={id}
          onClick={() => revealEvidence(id)}
        >
          {index + 1}
        </a>
      ))}
    </sup>
  );
}
