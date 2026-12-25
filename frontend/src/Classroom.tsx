import { useEffect, useEffectEvent, useRef, useState } from "react";
import { LectureAudio } from "./LectureAudio";
import { Practice } from "./Practice";
import { LessonText } from "./LessonText";
import { display, breakdown } from "./review";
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
import { api, demo, ApiError } from "./api";
import {
  titles,
  type Action,
  type Answers,
  type Review,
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
  resume: "正在返回课堂",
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
  const currentAudio = useRef<HTMLAudioElement | null>(null);
  const [room, setRoom] = useState<Room>();
  const [practicing, setPracticing] = useState(false);
  const [busy, lock] = useState<Action>();
  const [error, fail] = useState("");
  const [retrying, setRetrying] = useState(false);
  const [notice, notify] = useState("");
  const [question, write] = useState("");
  const [source, open] = useState("");
  const [currentAnswers, choose] = useState<Answers>({});
  const [past, view] = useState<Review>();
  const [loadingRecord, loading] = useState(false);
  const [recordError, recordFail] = useState("");
  async function loadRecord(q: string) {
    recordFail("");
    if (!q) {
      view(undefined);
      return;
    }
    loading(true);
    try {
      view(await api.review(id, q));
    } catch (e) {
      recordFail((e as Error).message);
    } finally {
      loading(false);
    }
  }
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
  const generation = useRef(0);
  const detach = useRef<() => void>(() => {});
  const [recovering, recover] = useState(false);
  function show(r: Room) {
    setRoom(r);
    view(undefined);
    save("");
    recordFail("");
    choose(r.submission?.answers ?? r.draft_answers);
    setActive(r.progress.taught_kps.at(-1) ?? "");
    streaming(undefined);
  }
  function unlock() {
    setRetrying(false);
    guard.current = false;
    lock(undefined);
    configure("");
  }
  function receive(e: StreamEvent) {
    switch (e.event) {
      case "snapshot":
      case "msg_start":
        streaming({
          id: e.data.message_id,
          role: e.data.role,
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
      case "notice":
        setRetrying(e.data.code === "timeout_retry");
        if (e.data.code !== "timeout_retry") notify(e.data.text);
        break;
    }
  }
  // 每次读取或订阅持有独立序号，失效的连接不能覆盖新课堂状态。
  function watch() {
    const seq = ++generation.current;
    detach.current();
    detach.current = api.subscribe(id, (e) => {
      if (seq !== generation.current) return;
      if (e.event === "stage") {
        void sync(false, e.data.status === "failed");
      } else if (e.event === "notice" && e.data.code === "offline") {
        void sync(true);
      } else receive(e);
    });
  }
  async function sync(reconnect = false, failed = false) {
    const seq = ++generation.current;
    detach.current();
    if (reconnect) recover(true);
    for (let attempt = 0; seq === generation.current; attempt++) {
      if (reconnect || attempt)
        await new Promise((resolve) =>
          setTimeout(resolve, Math.min(400 * (attempt + 1), 2500)),
        );
      if (seq !== generation.current) return;
      try {
        const r = await api.detail(id);
        if (seq !== generation.current) return;
        show(r);
        recover(false);
        if (r.operation) {
          guard.current = true;
          lock(r.operation.action);
          watch();
        } else {
          unlock();
          if (failed) fail("操作未完成，请重试");
        }
        return;
      } catch (e) {
        if (seq !== generation.current) return;
        if (
          (guard.current || reconnect) &&
          e instanceof ApiError &&
          ["network", "http_503", "http_502", "http_500"].includes(e.code)
        ) {
          recover(true);
          continue;
        }
        recover(false);
        fail((e as Error).message);
        retry.current = () => location.reload();
        return;
      }
    }
  }
  async function run(
    action: Action,
    text = "",
    quick = false,
    requestId = crypto.randomUUID(),
    sent = currentAnswers,
  ) {
    if (guard.current) return;
    guard.current = true;
    lock(action);
    fail("");
    notify("");
    retry.current = () => run(action, text, quick, crypto.randomUUID(), sent);
    try {
      const current = generation.current;
      await api.action(id, action, text, sent, requestId, room?.quiz?.id);
      if (current !== generation.current) return;
      if (action === "ask" && !quick) write("");
      if (action === "submit" || action === "quiz")
        panel.current?.scrollTo(0, 0);
      if (demo || action === "end" || action === "resume") {
        show(await api.detail(id));
        unlock();
      } else watch();
    } catch (e) {
      fail((e as Error).message);
      retry.current = () => run(action, text, quick, requestId, sent);
      streaming(undefined);
      unlock();
    }
  }
  const initial = useEffectEvent(async () => {
    if (!demo) return sync();
    try {
      const r = await api.detail(id);
      show(r);
      if (!r.messages.length) void run("start");
    } catch (e) {
      fail((e as Error).message);
    }
  });
  const onMock = useEffectEvent(receive);
  const stopWatching = useEffectEvent(() => {
    generation.current++;
    detach.current();
  });
  useEffect(() => {
    let active = true;
    if (demo) detach.current = api.subscribe(id, (e) => onMock(e));
    queueMicrotask(() => {
      if (active) void initial();
    });
    return () => {
      active = false;
      stopWatching();
    };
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
  // On phones the quiz sits below the lesson. Move only on a new paper
  // or a change to review mode, never while the student edits a draft.
  const paperId = (past ?? room)?.quiz?.id;
  const reviewing = !!(past ?? room)?.submission;
  useEffect(() => {
    if (!paperId) return;
    panel.current?.scrollTo(0, 0);
    if (window.matchMedia("(max-width: 820px)").matches)
      panel.current?.scrollIntoView({ block: "start" });
  }, [paperId, reviewing]);
  const queue = useRef<Promise<void>>(Promise.resolve());
  const revision = useRef(0);
  function draft(next: Answers) {
    choose(next);
    save("保存中…");
    const version = ++revision.current;
    queue.current = queue.current.then(async () => {
      if (version !== revision.current) return;
      try {
        await api.draft(id, next, room?.quiz?.id);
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
        <span role={error ? "alert" : "status"}>{error || "加载课堂…"}</span>{" "}
        {error && (
          <>
            <button onClick={() => location.reload()}>重试</button>
            <a href="/">返回入口</a>
          </>
        )}
      </p>
    );
  const { session, progress, messages } = room;
  const { quiz, submission } = past ?? room;
  const answers = past?.submission.answers ?? currentAnswers;
  const n = progress.taught_kps.length;
  const topics =
    progress.knowledge_points ??
    (demo
      ? titles.map((name, i) => ({ name, code: "kp" + (i + 1), seq: i + 1 }))
      : []);
  const topic = (kp: string) => topics.find((t) => t.code === kp);
  const heading = (kp: string) => topic(kp)?.name ?? kp;
  const total = progress.total_segments;
  const ended = session.status === "ended";
  const locked =
    practicing ||
    loadingRecord ||
    !!busy ||
    saving === "保存中…" ||
    saving === "保存失败";
  const missed =
    quiz?.questions.filter((q) => !answers[q.id]?.trim()).length ?? 0;
  const wrong =
    quiz?.questions.filter((q) => answers[q.id]?.trim() !== q.answer) ?? [];
  return (
    <div className="classroom">
      <Header name={name} locked={locked}>
        <a href="/" className="title">
          {session.course_title}{" "}
          <small>{session.version_no ?? session.version_id}</small>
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
            <option value="timeout">下一讲超时后使用预置讲义</option>
            <option value="short">预置短卷</option>
          </select>
        )}
      </Header>
      <main className="grid">
        <nav>
          <h3>
            课程目录{" "}
            <small>
              {n}/{total}
            </small>
          </h3>
          <progress value={n} max={total} />
          <div>
            {topics.map(({ name: t, code: kp, seq }) => {
              const taught = progress.taught_kps.includes(kp);
              return (
                <button
                  key={kp}
                  disabled={!taught}
                  aria-current={active === kp}
                  onClick={() => {
                    setActive(kp);
                    jump(kp);
                  }}
                >
                  <span>{taught && active !== kp ? <Check /> : seq}</span>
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
                    <small>第 {m.segment ?? topic(m.kp_id)?.seq} 讲</small>
                    {heading(m.kp_id)}
                  </h2>
                )}
                {m.role === "lecturer" && !demo ? (
                  <div className="lecture-tools">
                    <Speaker role={m.role} />
                    <LectureAudio session={id} message={m} currentRef={currentAudio} />
                  </div>
                ) : (
                  <Speaker role={m.role} />
                )}
                {m.role === "lecturer" && m.origin === "preset" && (
                  <p role="note">以下内容来自预置讲义。</p>
                )}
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
                {m.thought && (
                  <Practice
                    id={id}
                    message={m}
                    readonly={ended || !!quiz || !!room.quiz}
                    disabled={locked || recovering || !!error}
                    onPending={setPracticing}
                    onSave={(practice) =>
                      setRoom(
                        (current) =>
                          current && {
                            ...current,
                            messages: current.messages.map((item) =>
                              item.id === m.id ? { ...item, practice } : item,
                            ),
                          },
                      )
                    }
                  />
                )}
              </article>
            ))}
            {stream && !messages.some((m) => m.id === stream.id) && (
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
            {recovering ? (
              <p role="status">连接中断，正在恢复课堂…</p>
            ) : (
              notice && <p>{notice}</p>
            )}
            {practicing ? (
              <b role="status">讲师正在回复…</b>
            ) : loadingRecord ? (
              <b>正在读取测验记录…</b>
            ) : busy ? (
              <b role="status">
                {retrying ? "模型响应超时，正在自动重试…" : stages[busy] + "…"}
              </b>
            ) : ended ? (
              <a href="/">返回课程入口</a>
            ) : past ? (
              <button onClick={() => view(undefined)}>关闭记录</button>
            ) : submission ? (
              <div className="actions">
                <button
                  className="primary"
                  disabled={locked}
                  onClick={() => run("resume")}
                >
                  返回课堂
                  <ChevronRight />
                </button>
                <button disabled={locked} onClick={() => run("end")}>
                  结束课堂
                </button>
              </div>
            ) : quiz ? (
              <b>请在练习区完成测验</b>
            ) : n === 0 && !demo ? (
              <button onClick={() => run("start")}>重试首讲</button>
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
                    <button
                      disabled={n >= total}
                      onClick={() => run("continue")}
                    >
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
            {!!room.history?.length && (
              <div className="history">
                <label>
                  测验记录
                  <select
                    aria-label="测验记录"
                    disabled={locked}
                    value={past?.quiz.id ?? ""}
                    onChange={(e) => void loadRecord(e.target.value)}
                  >
                    <option value="">
                      {loadingRecord
                        ? "正在读取…"
                        : room.quiz
                          ? "当前测验"
                          : "课堂资料"}
                    </option>
                    {room.history.map((h, i) => (
                      <option key={h.quiz_id} value={h.quiz_id}>
                        第 {i + 1} 次 · {h.score}/{h.total}
                      </option>
                    ))}
                  </select>
                </label>
                {!past && !ended && !room.quiz && (
                  <button disabled={locked} onClick={() => run("end")}>
                    结束课堂
                  </button>
                )}
              </div>
            )}
            {recordError && <p role="alert">{recordError}</p>}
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
                <h4>{session.course_title}</h4>
                <p>点击讲解中的引用编号，查看对应的教材原文。</p>
                {progress.taught_kps.map((kp, i) => {
                  const sourceId = demo
                    ? kp
                    : messages.find(
                        (m) => m.role === "lecturer" && m.kp_id === kp,
                      )?.citations[0]?.chunk_id;
                  return (
                    <button
                      className="chapter"
                      key={kp}
                      disabled={!sourceId}
                      onClick={() => sourceId && open(sourceId)}
                    >
                      <BookOpen />[{i + 1}] {heading(kp)}
                      <ChevronRight />
                    </button>
                  );
                })}
              </>
            ) : (
              <>
                <h3>
                  {past ? "历史测验" : submission ? "测验回顾" : "随堂练习"}{" "}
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
                    {breakdown(quiz.questions, answers, heading)}
                    <p>
                      {wrong.length
                        ? "建议复习" +
                          [...new Set(wrong.map((q) => heading(q.kp_id)))].join(
                            "、",
                          )
                        : "全部正确，继续保持！"}
                    </p>
                    {wrong.length > 0 && (
                      <div className="review-links">
                        {wrong.map((q) => (
                          <button
                            key={q.id}
                            onClick={() => {
                              const target = document.getElementById("review-" + q.seq);
                              target?.focus({ preventScroll: true });
                              target?.scrollIntoView({ block: "start" });
                            }}
                          >
                            第 {q.seq} 题 · {answers[q.id]?.trim() ? "答错" : "漏答"}
                          </button>
                        ))}
                      </div>
                    )}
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
                  <section
                    className="question"
                    key={q.id}
                    id={"review-" + q.seq}
                    tabIndex={submission ? -1 : undefined}
                  >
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
                        <button
                          className="cite"
                          onClick={() => open(demo ? q.kp_id : q.chunk_id!)}
                        >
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
