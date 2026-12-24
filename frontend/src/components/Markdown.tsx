import { memo } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { CodeBlock } from "@/components/Code";
import { cn } from "@/lib/utils";

/** Renders agent replies, PRD sections and knowledge documents. Raw HTML in the source is never rendered. */
export const Markdown = memo(function Markdown({ children, className }: { children: string; className?: string }) {
  return (
    <div className={cn("prose-resolver", className)}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          code({ className: cls, children: code }) {
            const text = String(code ?? "");
            const lang = /language-(\w+)/.exec(cls || "")?.[1];
            if (!lang && !text.includes("\n")) return <code>{text}</code>;
            return <CodeBlock code={text} language={lang} className="my-2" maxHeight={360} />;
          },
          pre: ({ children: c }) => <>{c}</>,
          a: ({ href, children: c }) => (
            <a href={href} target="_blank" rel="noreferrer noopener">{c}</a>
          ),
        }}
      >
        {children}
      </ReactMarkdown>
    </div>
  );
});
