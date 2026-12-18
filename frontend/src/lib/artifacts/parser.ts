export type Artifact = { id: string; messageId: string; title: string; language: string; content: string; extension: string };

const extensions: Record<string, string> = {
  py: "py", python: "py", js: "js", javascript: "js", jsx: "jsx", ts: "ts", typescript: "ts", tsx: "tsx",
  sql: "sql", json: "json", yaml: "yaml", yml: "yml", markdown: "md", md: "md", text: "txt", txt: "txt", bash: "txt", sh: "txt",
};

export function parseArtifacts(markdown: string, messageId: string): Artifact[] {
  const lines = markdown.split(/\r?\n/);
  const artifacts: Artifact[] = [];
  for (let index = 0; index < lines.length;) {
    const opening = /^\s*(`{3,}|~{3,})([^`]*)$/.exec(lines[index]);
    if (!opening) { index += 1; continue; }
    const fence = opening[1];
    const language = (opening[2].trim().split(/[\s,]+/)[0] || "text").toLowerCase();
    const body: string[] = [];
    index += 1;
    while (index < lines.length && !new RegExp(`^\\s*${fence[0]}{${fence.length},}\\s*$`).test(lines[index])) {
      body.push(lines[index]);
      index += 1;
    }
    if (index < lines.length) index += 1;
    const content = body.join("\n");
    if (content.trim()) {
      const safeLanguage = /^[a-z0-9_+-]{1,24}$/.test(language) ? language : "text";
      artifacts.push({
        id: `${messageId}:${artifacts.length}`,
        messageId,
        title: `${safeLanguage.toUpperCase()} artifact ${artifacts.length + 1}`,
        language: safeLanguage,
        content,
        extension: extensions[safeLanguage] ?? "txt",
      });
    }
  }
  if (artifacts.length === 0 && markdown.length > 1800) {
    const trimmed = markdown.trim();
    let language = "text";
    try { JSON.parse(trimmed); language = "json"; } catch { /* plain structured text */ }
    if (language === "text" && trimmed.split("\n").every((line) => line.trim().length === 0 || /^[\w .:/-]+\s*[:=,|]/.test(line))) language = "text";
    else if (language === "text") return [];
    artifacts.push({ id: `${messageId}:structured`, messageId, title: "Structured response", language, content: trimmed, extension: extensions[language] ?? "txt" });
  }
  return artifacts;
}
