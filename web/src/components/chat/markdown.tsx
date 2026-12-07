"use client";

import ReactMarkdown, { type Components } from "react-markdown";

// The model emits Markdown (headings, bold, bullet lists, horizontal rules); plain text renders the
// `**`/`#`/`-` literally. react-markdown parses CommonMark and renders no raw HTML by default, so
// model output can't inject markup. No remark-gfm on purpose: the model uses a bare `|` as a visual
// separator inside list items, which GFM would try to read as a table. Only assistant turns pass
// through here — user turns are plain text.
const COMPONENTS: Components = {
  p: ({ children }) => <p className="whitespace-pre-wrap leading-relaxed">{children}</p>,
  strong: ({ children }) => <strong className="font-semibold">{children}</strong>,
  h1: ({ children }) => <h1 className="text-base font-semibold">{children}</h1>,
  h2: ({ children }) => <h2 className="text-base font-semibold">{children}</h2>,
  h3: ({ children }) => <h3 className="text-sm font-semibold">{children}</h3>,
  ul: ({ children }) => <ul className="list-disc space-y-0.5 pl-5">{children}</ul>,
  ol: ({ children }) => <ol className="list-decimal space-y-0.5 pl-5">{children}</ol>,
  hr: () => <hr className="my-1 border-border" />,
  a: ({ children, href }) => (
    <a href={href} target="_blank" rel="noreferrer" className="underline underline-offset-2">
      {children}
    </a>
  ),
  code: ({ children }) => <code className="rounded bg-black/5 px-1 py-0.5 font-mono text-[0.85em]">{children}</code>,
  blockquote: ({ children }) => <blockquote className="border-l-2 border-border pl-3 text-ink-2">{children}</blockquote>,
};

/** Renders an assistant turn's Markdown content with the chat bubble's styling. */
export function Markdown({ children }: { children: string }) {
  return (
    <div className="space-y-2">
      <ReactMarkdown components={COMPONENTS}>{children}</ReactMarkdown>
    </div>
  );
}
