import { useEffect, useEffectEvent, useRef, useState } from "react";
import { LessonText, display, breakdown } from "./LessonText";
import Markdown from "react-markdown";
import {
  BookOpen,
  BookMarked,
  Check,
  ChevronRight,
  ClipboardCheck,
  GraduationCap,
  MessageCircle,
  Send,
  UserRound,
  X,
} from "lucide-react";
import { Header } from "./Header";
import { api, demo } from "./api";
import {
  heading,
  titles,
  type Action,
  type Answers,
  type Room,
  type Role,
  type StreamEvent,
} from "./types";
const roles = {
  lecturer: ["讲师", GraduationCap],
  assistant: ["助教", MessageCircle],
  student: ["我", UserRound],
  examiner: ["出题官", ClipboardCheck],
} as const;
const stages = {
  start: "讲解中",
  continue: "讲解中",
  ask: "答疑中",
  quiz: "出题中",
  submit: "判分中",
  end: "结束中",
};
function Speaker({ role }: { role: Role }) {
  const [name, Icon] = roles[role];
  return (
    <strong className={"speaker " + role}>
      <Icon />
      {name}
    </strong>
  );
}
function jump(kp: string) {
  document.getElementById("lecture-" + kp)?.scrollIntoView({ block: "start" });
}
function Source({
  id,
  kp,
  close,
}: {
  id: string;
  kp: string;
  close: () => void;
}) {
  const [data, set] = useState<{ heading_path: string; content: string }>();
  const [error, fail] = useState("");
  const [attempt, retry] = useState(0);
  useEffect(() => {
    let active = true;
    api
      .chunk(id, kp)
      .then((r) => {
        if (active) set(r);
      })
      .catch((e) => {
        if (active) fail(e.message);
      });
    return () => {
      active = false;
    };
  }, [id, kp, attempt]);
  return (
    <div className="source">
      <button className="bare" onClick={close}>
        <X />
        返回课堂
      </button>
      <h3>教材原文</h3>
      {data ? (
        <>
          <b>{data.heading_path}</b>
          <LessonText text={data.content} />
        </>
      ) : error ? (
        <div role="alert">
          {error}
          <button
            onClick={() => {
              fail("");
              retry(attempt + 1);
            }}
          >
            重试
          </button>
        </div>
      ) : (
        "加载中…"
      )}
    </div>
  );
}
export default function Classroom({ id, name }: { id: string; name: string }) {
  const [room, setRoom] = useState<Room>();
  const [busy, lock] = useState<Action>();
  const [error, fail] = useState("");
  const [notice, notify] = useState("");
  const [question, write] = useState("");
  const [source, open] = useState("");
  const [answers, choose] = useState<Answers>({});
  const [saving, save] = useState("");
  const [stream, streaming] = useState<{
    id: string;
    role: Role;
    text: string;
  }>();
  const [scenario, configure] = useState("");
  const [active, setActive] = useState("");
  const retry = useRef<() => void>(() => location.reload());
  const feed = useRef<HTMLDivElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const guard = useRef(false);
  async function refresh() {
    const r = await api.detail(id);
    setRoom(r);
    choose(r.draft_answers);
    setActive(r.progress.taught_kps.at(-1) ?? "");
    streaming(undefined);
    return r;
  }
  async function run(action: Action, text = "", quick = false) {
    if (guard.current) return;
    guard.current = true;
    lock(action);
    fail("");
    notify("");
    try {
      await api.action(id, action, text);
      if (demo || action === "end") await refresh();
      if (action === "ask" && !quick) write("");
      if (action === "submit" || action === "quiz")
        panel.current?.scrollTo(0, 0);
    } catch (e) {
      fail((e as Error).message);
      retry.current = () => run(action, text, quick);
      streaming(undefined);
    } finally {
      guard.current = false;
      lock(undefined);
      configure("");
    }
  }
  const initial = useEffectEvent(() =>
    refresh()
      .then((r) => {
        if (demo && !r.messages.length) void run("start");
      })
      .catch((e) => fail(e.message)),
  );
  const receive = useEffectEvent((e: StreamEvent) => {
    switch (e.event) {
      case "op_started":
        lock(e.data.action);
        break;
      case "snapshot":
      case "msg_start":
        streaming({
          id: e.data.message_id,
          role: e.data.role || "lecturer",
          text: e.data.text ?? "",
        });
        break;
      case "msg_delta":
        streaming((m) =>
          m?.id === e.data.message_id
            ? { ...m, text: m.text + e.data.text }
            : m,
        );
        break;
      case "msg_end":
        if (!demo) void refresh().catch((err) => fail(err.message));
        break;
      case "quiz_ready":
        setRoom((r) => (r ? { ...r, quiz: e.data } : r));
        break;
      case "stage":
        lock(undefined);
        if (!demo) void refresh().catch((err) => fail(err.message));
        break;
      case "notice":
        notify(e.data.text);
        break;
      case "ping":
        break;
    }
  });
  useEffect(() => {
    const off = api.subscribe(id, (e) => receive(e));
    let subscribed = true;
    queueMicrotask(() => {
      if (subscribed) void initial();
    });
    return () => {
      subscribed = false;
      off();
    };
    // 一个课堂只在进入时建立一次订阅。
  }, [id]);
  useEffect(() => {
    const el = feed.current;
    if (!el) return;
    const latest = el.lastElementChild;
    if (!stream && latest?.id.startsWith("lecture-")) {
      el.scrollTop +=
        latest.getBoundingClientRect().top -
        el.getBoundingClientRect().top -
        20;
    } else el.scrollTop = el.scrollHeight;
  }, [stream, room?.messages.length]);
  useEffect(() => {
    const nav = document.querySelector("nav>div");
    const current = nav?.querySelector<HTMLElement>("[aria-current=true]");
    if (nav && current && nav.scrollWidth > nav.clientWidth)
      nav.scrollLeft =
        current.offsetLeft - nav.clientWidth / 2 + current.clientWidth / 2;
  }, [active]);
  const queue = useRef<Promise<void>>(Promise.resolve());
  const revision = useRef(0);
  function draft(next: Answers) {
    choose(next);
    save("保存中…");
    const version = ++revision.current;
    queue.current = queue.current.then(async () => {
      if (version !== revision.current) return;
      try {
        await api.draft(id, next);
        if (version === revision.current) save("已保存");
      } catch {
        if (version === revision.current) save("保存失败");
      }
      configure("");
    });
  }
  if (!room)
    return (
      <p>
        {error || "加载课堂…"}{" "}
        {error && (
          <>
            <button onClick={() => location.reload()}>重试</button>
            <a href="/">返回入口</a>
          </>
        )}
      </p>
    );
  const { session, progress, messages, quiz, submission } = room;
  const n = progress.taught_kps.length;
  const ended = session.status === "ended";
  const locked = !!busy || saving === "保存中…" || saving === "保存失败";
  const missed =
    quiz?.questions.filter((q) => !answers[q.id]?.trim()).length ?? 0;
  const wrong =
    quiz?.questions.filter((q) => answers[q.id]?.trim() !== q.answer) ?? [];
  return (
    <div className="classroom">
      <Header name={name} locked={locked}>
        <a href="/" className="title">
          {session.course_title} <small>{session.version_id}</small>
        </a>
        <span className="stage" aria-live="polite">
          {busy ? stages[busy] : session.display_stage}
        </span>
        {demo && (
          <select
            aria-label="演示选项"
            disabled={!!busy}
            value={scenario}
            onChange={(e) => {
              api.scenario(e.target.value);
              configure(e.target.value);
            }}
          >
            <option value="">演示选项</option>
            <option value="action">下次操作失败</option>
            <option value="chunk">原文加载失败</option>
            <option value="draft">草稿保存失败</option>
            <option value="short">预置短卷</option>
          </select>
        )}
      </Header>
      <main className="grid">
        <nav>
          <h3>
            课程目录 <small>{n}/5</small>
          </h3>
          <progress value={n} max={5} />
          <div>
            {titles.map((t, i) => {
              const kp = "kp" + (i + 1);
              return (
                <button
                  key={kp}
                  disabled={i >= n}
                  aria-current={active === kp}
                  onClick={() => {
                    setActive(kp);
                    jump(kp);
                  }}
                >
                  <span>{i < n && active !== kp ? <Check /> : i + 1}</span>
                  {t}
                </button>
              );
            })}
          </div>
        </nav>
        <section className="middle">
          <div className="feed" ref={feed}>
            {messages.map((m) => (
              <article
                key={m.id}
                id={m.role === "lecturer" ? "lecture-" + m.kp_id : undefined}
              >
                {m.role === "lecturer" && (
                  <h2>
                    <small>第 {m.kp_id.slice(2)} 讲</small>
                    {heading(m.kp_id)}
                  </h2>
                )}
                <Speaker role={m.role} />
                {m.role === "student" ? (
                  <p>{m.content}</p>
                ) : (
                  <LessonText text={m.content} />
                )}
                {m.citations.map((c) => (
                  <button
                    className="cite"
                    key={c.number}
                    onClick={() => open(c.chunk_id)}
                  >
                    <BookOpen />[{c.number}] {c.heading_path}
                  </button>
                ))}
              </article>
            ))}
            {stream && (
              <article>
                <Speaker role={stream.role} />
                <Markdown skipHtml components={{ img: () => null }}>
                  {stream.text}
                </Markdown>
              </article>
            )}
          </div>
          <footer>
            {error && (
              <div role="alert">
                {error} <button onClick={() => retry.current()}>重试</button>
              </div>
            )}
            {notice && <p>{notice}</p>}
            {busy ? (
              <b>{stages[busy]}…</b>
            ) : ended ? (
              <a href="/">返回课程入口</a>
            ) : submission ? (
              <button disabled={locked} onClick={() => run("end")}>
                结束课堂
              </button>
            ) : quiz ? (
              <b>请在练习区完成测验</b>
            ) : (
              n > 0 && (
                <>
                  {!!room.suggestions?.length && (
                    <div className="suggestions" aria-label="快捷追问">
                      {room.suggestions.map((item) => (
                        <button
                          key={item}
                          onClick={() => run("ask", item, true)}
                        >
                          {item}
                        </button>
                      ))}
                    </div>
                  )}
                  <div className="actions">
                    <button disabled={n >= 5} onClick={() => run("continue")}>
                      继续讲解
                      <ChevronRight />
                    </button>
                    <button onClick={() => run("quiz")}>
                      <ClipboardCheck />
                      开始测验
                    </button>
                  </div>
                  <form
                    className="ask"
                    onSubmit={(e) => {
                      e.preventDefault();
                      if (question.trim()) void run("ask", question.trim());
                    }}
                  >
                    <input
                      aria-label="向助教提问"
                      placeholder="有疑问？向助教提问…"
                      value={question}
                      maxLength={200}
                      onChange={(e) => write(e.target.value)}
                    />
                    <button className="primary" disabled={!question.trim()}>
                      <Send />
                      发送
                    </button>
                  </form>
                </>
              )
            )}
          </footer>
        </section>
        <aside>
          <div className="panel" ref={panel} inert={!!source}>
            {!quiz ? (
              <>
                <h3>
                  <BookMarked />
                  课堂资料
                </h3>
                <img
                  className="mini"
                  src="/fruit.svg"
                  alt="苹果和梨的索引示例"
                />
                <h4>Python 列表与字典入门</h4>
                <p>点击讲解中的引用编号，查看对应的教材原文。</p>
                {progress.taught_kps.map((kp, i) => (
                  <button className="chapter" key={kp} onClick={() => open(kp)}>
                    <BookOpen />[{i + 1}] {heading(kp)}
                    <ChevronRight />
                  </button>
                ))}
              </>
            ) : (
              <>
                <h3>
                  {submission ? "测验回顾" : "随堂练习"}{" "}
                  <small>
                    {quiz.origin === "preset"
                      ? "预置短卷"
                      : "共 " + quiz.questions.length + " 题"}
                  </small>
                </h3>
                {submission ? (
                  <div className="result">
                    <strong>
                      答对 {submission.score}/{submission.total}
                    </strong>
                    {breakdown(quiz.questions, answers)}
                    <p>
                      {wrong.length
                        ? "建议复习" +
                          [...new Set(wrong.map((q) => heading(q.kp_id)))].join(
                            "、",
                          )
                        : "全部正确，继续保持！"}
                    </p>
                  </div>
                ) : (
                  <div className="saving" role="status">
                    已答 {quiz.questions.length - missed}/
                    {quiz.questions.length}　{saving}
                    {saving === "保存失败" && (
                      <button onClick={() => draft(answers)}>重试保存</button>
                    )}
                  </div>
                )}
                {quiz.questions.map((q) => (
                  <section className="question" key={q.id}>
                    <small>
                      第 {q.seq} 题 ·{" "}
                      {q.type === "fill_blank"
                        ? "代码填空"
                        : q.type === "true_false"
                          ? "判断题"
                          : "单选题"}
                      {" · "}
                      {heading(q.kp_id)}
                    </small>
                    {quiz.origin === "preset" && (
                      <small> · 本题来自预置题库</small>
                    )}
                    <div className="stem">
                      <LessonText text={q.stem} />
                    </div>
                    {!submission ? (
                      q.type === "fill_blank" ? (
                        <input
                          className="blank"
                          type="text"
                          maxLength={64}
                          value={answers[q.id] ?? ""}
                          disabled={!!busy}
                          placeholder="只填写空缺部分"
                          aria-label={"第" + q.seq + "题填空"}
                          onChange={(e) =>
                            draft({ ...answers, [q.id]: e.target.value })
                          }
                        />
                      ) : (
                        q.options.map((o) => (
                          <label key={o.id}>
                            <input
                              type="radio"
                              name={q.id}
                              value={o.id}
                              checked={answers[q.id] === o.id}
                              disabled={!!busy || saving === "保存中…"}
                              onChange={() =>
                                draft({ ...answers, [q.id]: o.id })
                              }
                            />
                            {q.type === "true_false" ? "" : o.id + "　"}
                            {o.text}
                          </label>
                        ))
                      )
                    ) : (
                      <>
                        <b
                          className={
                            q.answer === answers[q.id]?.trim() ? "" : "bad"
                          }
                        >
                          {answers[q.id]?.trim()
                            ? q.answer === answers[q.id].trim()
                              ? "正确"
                              : "错误"
                            : "漏答"}{" "}
                          · 你的答案 {display(q, answers[q.id]?.trim())}
                          <br />
                          正确答案 {display(q, q.answer)}
                        </b>
                        <LessonText text={q.explanation ?? ""} />
                        <button className="cite" onClick={() => open(q.kp_id)}>
                          查看原文
                        </button>
                        <button
                          className="cite"
                          onClick={() => {
                            setActive(q.kp_id);
                            jump(q.kp_id);
                          }}
                        >
                          回看对应讲段
                        </button>
                      </>
                    )}
                  </section>
                ))}
                {!submission && (
                  <button
                    className="primary wide"
                    disabled={locked}
                    onClick={() => {
                      if (
                        !missed ||
                        confirm("还有 " + missed + " 题未答，确认交卷？")
                      )
                        void run("submit");
                    }}
                  >
                    交卷
                  </button>
                )}
              </>
            )}
          </div>
          {source && (
            <Source key={source} kp={source} id={id} close={() => open("")} />
          )}
        </aside>
      </main>
    </div>
  );
}
