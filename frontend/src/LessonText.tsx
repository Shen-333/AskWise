import { useState } from "react";
import Markdown from "react-markdown";
import { Copy, Check } from "lucide-react";

function Python({ text }: { text: string }) {
  const [status, set] = useState("复制代码");
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      set("已复制");
    } catch {
      set("复制失败，请手动选择");
    }
  }
  return (
    <figure className="python">
      <figcaption>
        Python
        <button onClick={copy} aria-live="polite">
          {status === "已复制" ? <Check /> : <Copy />}
          {status}
        </button>
      </figcaption>
      <pre>
        <code>
          {text.split("\n").map((line, i, lines) => (
            <span
              key={i}
              className={/^\s*print\(/.test(line) ? "highlight" : ""}
            >
              {line
                .split(
                  /("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|#.*|\b(?:print|len|if|else|del|append|insert|get|True|False|None)\b|\b\d+\b)/g,
                )
                .map((word, j) =>
                  j % 2 ? (
                    <span
                      key={j}
                      className={
                        /^["']/.test(word)
                          ? "str"
                          : /^#/.test(word)
                            ? "comment"
                            : /^\d/.test(word)
                              ? "num"
                              : "kw"
                      }
                    >
                      {word}
                    </span>
                  ) : (
                    word
                  ),
                )}
              {i < lines.length - 1 ? "\n" : ""}
            </span>
          ))}
        </code>
      </pre>
    </figure>
  );
}

export function LessonText({ text }: { text: string }) {
  return (
    <Markdown
      skipHtml
      components={{
        img: () => null,
        pre: ({ children }) => <>{children}</>,
        code: ({ children, className }) =>
          className?.startsWith("language-") ? (
            <Python text={String(children).replace(/\n$/, "")} />
          ) : (
            <code>{children}</code>
          ),
        p: ({ children }) =>
          typeof children === "string" && children.startsWith("预期输出：") ? (
            <div className="output">
              <b>预期输出</b>
              <samp>{children.slice(5)}</samp>
            </div>
          ) : (
            <p>{children}</p>
          ),
      }}
    >
      {text}
    </Markdown>
  );
}
