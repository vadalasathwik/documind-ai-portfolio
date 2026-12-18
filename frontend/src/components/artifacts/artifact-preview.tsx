"use client";

import ReactMarkdown from "react-markdown";
import rehypeHighlight from "rehype-highlight";
import rehypeSanitize from "rehype-sanitize";
import type { Artifact } from "@/lib/artifacts/parser";

export function ArtifactPreview({ artifact }: { artifact: Artifact }) {
  const longestFence = Math.max(0, ...[...artifact.content.matchAll(/~+/g)].map(([run]) => run.length));
  const fence = "~".repeat(Math.max(3, longestFence + 1));
  const markdown = `${fence}${artifact.language}\n${artifact.content}\n${fence}`;
  return (
    <div className="artifact-preview" data-testid="artifact-preview">
      <ReactMarkdown rehypePlugins={[rehypeHighlight, rehypeSanitize]} components={{
        pre({ children }) { return <>{children}</>; },
        code({ children, className }) { return <pre className="artifact-code"><code className={className}>{children}</code></pre>; },
      }}>{markdown}</ReactMarkdown>
    </div>
  );
}
