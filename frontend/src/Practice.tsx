import { useRef, useState } from "react";
import { Lightbulb } from "lucide-react";
import { api } from "./api";
import { LessonText } from "./LessonText";
import type { Message, PracticeRequest, Turn } from "./types";

const labels = { answer: "讲师点评", hint: "讲师提示", explain: "讲师讲解" };

export function Practice({
  id,
  message,
  readonly,
  disabled,
  onPending,
  onSave,
}: {
  id: string;
  message: Message;
  readonly: boolean;
  disabled: boolean;
  onPending: (value: boolean) => void;
  onSave: (turns: Turn[]) => void;
}) {
  const [answer, write] = useState("");
  const [error, fail] = useState("");
  const retry = useRef<PracticeRequest | null>(null);
  const history = useRef<HTMLDivElement>(null);
  async function send(mode: PracticeRequest["mode"]) {
    const text = mode === "answer" ? answer.trim() : "";
    const previous = retry.current;
    const body =
      previous?.mode === mode && previous.text === text
        ? previous
        : { mode, text, request_id: crypto.randomUUID() };
    retry.current = body;
    onPending(true);
    fail("");
    try {
      onSave(await api.practice(id, message.id, body));
      retry.current = null;
      requestAnimationFrame(() =>
        history.current?.lastElementChild?.scrollIntoView({ block: "nearest" }),
      );
    } catch (e) {
      fail((e as Error).message);
    } finally {
      onPending(false);
    }
  }
  return (
    <div className="practice">
      <div className="practice-title">
        <Lightbulb size={19} />
        随堂思考 <small>可跳过 · 不计分</small>
      </div>
      <LessonText text={message.thought!} />
      <div ref={history} aria-live="polite">
        {message.practice?.map((turn) => (
          <div className="practice-turn" key={turn.request_id}>
            {turn.text && (
              <>
                <small>我的回答</small>
                <pre>{turn.text}</pre>
              </>
            )}
            <b>{labels[turn.mode]}</b>
            <LessonText text={turn.feedback} />
          </div>
        ))}
      </div>
      {!readonly && (
        <>
          <textarea
            aria-label="思考题回答"
            rows={3}
            maxLength={1500}
            disabled={disabled}
            placeholder="写下你的思路或 Python 代码…"
            spellCheck={false}
            value={answer}
            onChange={(e) => write(e.target.value)}
          />
          {error && <p role="alert">{error}，可再次点击重试。</p>}
          <div className="practice-buttons">
            <button
              className="primary"
              disabled={disabled || !answer.trim()}
              onClick={() => send("answer")}
            >
              提交回答
            </button>
            <button disabled={disabled} onClick={() => send("hint")}>
              给我提示
            </button>
            <button disabled={disabled} onClick={() => send("explain")}>
              查看讲解
            </button>
          </div>
        </>
      )}
    </div>
  );
}
