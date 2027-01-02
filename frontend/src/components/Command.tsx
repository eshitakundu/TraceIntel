import { useState } from "react";

export default function Command({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className={text.includes("\n") ? "command block" : "command"}>
      <code>{text}</code>
      <button
        type="button"
        onClick={() =>
          void navigator.clipboard.writeText(text).then(() => {
            setCopied(true);
            setTimeout(() => setCopied(false), 1600);
          })
        }
      >
        {copied ? "Copied" : "Copy"}
      </button>
    </div>
  );
}
