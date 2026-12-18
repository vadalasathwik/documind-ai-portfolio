import { describe, expect, it } from "vitest";
import { parseArtifacts } from "./parser";

describe("artifact parser", () => {
  it("extracts fenced code and treats unsupported languages as plain text files", () => {
    const artifacts = parseArtifacts("Example:\n```python\nprint('ok')\n```\n```custom-lang\nplain\n```", "answer-1");
    expect(artifacts.map(({ language, extension, messageId }) => ({ language, extension, messageId }))).toEqual([
      { language: "python", extension: "py", messageId: "answer-1" },
      { language: "custom-lang", extension: "txt", messageId: "answer-1" },
    ]);
  });

  it("does not treat generated HTML or script markup as an executable artifact", () => {
    expect(parseArtifacts("<script>globalThis.pwned = true</script>", "answer-2")).toEqual([]);
    expect(parseArtifacts("```html\n<script>globalThis.pwned = true</script>\n```", "answer-3")[0]).toMatchObject({ extension: "txt" });
  });

  it("recognizes long valid JSON as a structured preview", () => {
    const artifact = parseArtifacts(JSON.stringify({ values: Array(300).fill("structured data") }), "answer-4");
    expect(artifact[0]).toMatchObject({ language: "json", extension: "json", messageId: "answer-4" });
  });
});
