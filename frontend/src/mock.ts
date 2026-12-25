import demoQuiz from "../../courses/python-list-dict-v2/mock-quiz.json";
import type {
  Action,
  Answers,
  Message,
  PracticeRequest,
  Question,
  Role,
  Room,
  StreamEvent,
} from "./types";
import { course, heading, titles } from "./types";
import prompts from "../../courses/python-list-dict-v2/suggestions.json";
import revised from "../../courses/python-list-dict-v2/materials.md?raw";
import material from "../../courses/python-list-dict/materials.md?raw";

const sections = material.split(/^## .+\r?$/m).slice(1);
const revisedSections = revised
  .replaceAll("\r", "")
  .split(/^## .+$/m)
  .slice(1);
const suggestions: Record<string, string[]> = prompts;
const examples = [
  [
    "列表从 0 开始编号，苹果对应 items[0]，梨对应 items[1]。",
    "空列表没有第一个元素，直接读取 items[0] 会触发 IndexError。可以先判断 if items。",
  ],
  [
    "append 把桃放到末尾。用 items.insert(1, '桃') 才能插到第二个位置。",
    "会。删除第一个元素后，后面的元素依次向前移动一位。",
  ],
  [
    '可以。把 students 改成 classmates，赋值和读取两处要一起改。\n\n```python\nclassmates = {"001": "小林", "002": "小雨"}\nprint(classmates["001"])\n```\n\n预期输出：小林',
    "引号让学号保持为字符串。整数 2 和字符串 「002」 是不同的键。",
    "用 students.get('003', '尚未登记')。键不存在时返回默认值，不增加记录。",
  ],
  [
    "给已有学号重新赋值只更新姓名，同一个键只保留一条记录。",
    "会。del students['001'] 会同时删除该学号和对应姓名。",
  ],
  [
    "先取 queue[1] 得到第二位同学的学号，再把学号交给 students 查姓名。",
    "不需要。直接用字符串学号查字典，例如 students['002']。",
  ],
];
const code = (body: string) => "\n\n```python\n" + body + "\n```\n\n";
const items = 'items = ["苹果", "梨"]\n';
const lessons = [
  "先猜一猜，下面的代码会依次打印哪两种水果？" +
    code(items + "print(items[1])\nprint(items[0])") +
    "第一行输出 **梨**，第二行输出 **苹果**。列表的索引从 `0` 开始，因而 `items[1]` 取出第二个元素。\n\n试着把下标换成 `0`，看看它对应清单里的哪个位置。",
  "给清单加一个桃，苹果和梨的位置会变吗？" +
    code(items + 'items.append("桃")\nprint(items)') +
    "输出为 `['苹果', '梨', '桃']`。**append** 把桃放在末尾。要插到第二个位置，可以用 `items.insert(1, \"桃\")`。",
  "把学号和姓名配成一对，就能按学号查找同学。" +
    code('students = {"001": "小林", "002": "小雨"}\nprint(students["002"])') +
    "输出 **小雨**。字符串键保留了学号开头的零。",
  "用新学号增加一条记录。" +
    code(
      'students = {"001": "小林"}\nstudents["003"] = "小安"\nprint(len(students))',
    ) +
    "现在有两条记录。给已有的键赋值会更新姓名。",
  "按位置用列表，按学号用字典。两者也可以组合。" +
    code(
      'order = ["002", "001"]\nstudents = {"001": "小林", "002": "小雨"}\nprint(students[order[0]])',
    ) +
    "先取第一位的学号，再查姓名，结果是 **小雨**。",
];
const outputs = [
  "梨\n苹果",
  "['苹果', '梨', '桃']",
  "小雨",
  "3\n小宇 3\n2",
  "小林\n小雨",
];
const revisedLessons = revisedSections.map((section, i) => {
  const [intro, source, rest] = section.trim().split("```");
  const snippet = source.replace(/^python\n/, "").trimEnd();
  const note = rest.trim().split("\n\n")[0];
  const explanation =
    i === 2
      ? [
          '第一行，`students` 是给这份字典取的**变量名**。`=` 把右侧的字典赋给它。花括号 `{}` 创建字典，冒号连接键和值，例如学号 `"002"` 对应姓名「小雨」。',
          '第二行，先找到 `students`，再用方括号里的字符串键 `"002"` 查询姓名，最后由 `print` 打印结果。引号保留开头的零，整数 `2` 在这份字典里查不到。',
          '变量名可以改成 `classmates`。赋值和读取两处都要改，查找时写 `classmates["002"]`。',
        ].join("\n\n")
      : note;
  const thought = [
    "把下标换成 0，会取到什么？",
    "如果用 insert 把桃放到第二位，梨会移到哪里？",
    "把字典改名为 classmates 后，怎样打印小林？",
    "再修改一次已有学号的姓名，记录数会增加吗？",
    "只知道到场位置，你会先查哪份数据？",
  ][i];
  return (
    intro.trim() +
    code(snippet) +
    "预期输出：" +
    outputs[i] +
    "\n\n" +
    explanation +
    "\n\n**想一想**　" +
    thought
  );
});
const bank: Record<
  string,
  (typeof demoQuiz.questions)[keyof typeof demoQuiz.questions]
> = demoQuiz.questions;
function paper(count: number, short: boolean, legacy: boolean): Question[] {
  const ids = short
    ? ["q0"]
    : legacy
      ? count === 1
        ? ["q0", "q3", "q4"]
        : ["q0", "q1", "q2"]
      : demoQuiz.plans[count - 1];
  return ids.map((id, index) => {
    const { kp_id, stem, type, options } = bank[id];
    return { id, seq: index + 1, kp_id, stem, type, options };
  });
}
const wait = (ms = 240) => new Promise((resolve) => setTimeout(resolve, ms));
const uid = () => crypto.randomUUID();
const listeners = new Map<string, Set<(e: StreamEvent) => void>>();
function emit(id: string, e: StreamEvent) {
  listeners.get(id)?.forEach((fn) => fn(e));
}
const key = () => "askwise-demo3:" + sessionStorage.getItem("demoUser");
const current = (): Room | null =>
  JSON.parse(localStorage.getItem(key()) || "null");
function read(id: string) {
  const r = current();
  if (!r || r.session.id !== id || !sessionStorage.demoUser)
    throw Error("无权访问该课堂");
  return r;
}
function remember(r: Room) {
  if (!r.quiz || !r.submission) return;
  const { score, total } = r.submission;
  r.records ??= {};
  if (r.records[r.quiz.id]) return;
  r.records[r.quiz.id] = {
    quiz: r.quiz,
    submission: {
      score,
      total,
      answers: r.submission.answers ?? r.draft_answers,
    },
  };
  (r.history ??= []).push({ quiz_id: r.quiz.id, score, total });
}
function persist(r: Room) {
  r.session.updated_at = new Date().toISOString();
  localStorage.setItem(key(), JSON.stringify(r));
}
let next = "";
function fault(kind: string) {
  if (next !== kind) return false;
  next = "";
  return true;
}
const running = new Set<string>();

const hints = [
  "对照列表左端，想想编号从几开始。",
  "画出插入前的位置，看看原来第二位的水果会往哪边移。",
  "先找出变量名出现的两处，再核对小林的学号和键的类型。",
  "看看赋值用的学号是否已经在字典中。",
  "哪份数据保留了先后顺序？",
];
const solutions = [
  "下标从 0 开始，所以 items[0] 取到第一个水果苹果。",
  "梨会移到第三位。新元素占据第二位，后续元素依次右移一位。",
  examples[2][0],
  examples[3][0],
  examples[4][0],
];
function demoFeedback(i: number, body: PracticeRequest) {
  if (body.mode === "explain") return solutions[i];
  if (body.mode === "hint") return hints[i];
  const matches = [
    /^(?:苹果|第一个水果|print\(items\[0\]\))$/,
    /^(?:第三位|第三个|索引2)$/,
    /^classmates\s*=\s*\{[^}]*["']001["']\s*:\s*["']小林["'][^}]*\}\s*print\(classmates\[["']001["']\]\)$/,
    /^(?:不会|不会增加|不变)$/,
    /^(?:列表|queue|先查列表)$/,
  ];
  return matches[i].test(body.text.replace(/[。！]$/, ""))
    ? "回答正确。可以继续下一讲，也可以查看讲解核对思路。"
    : "再检查一下你的思路。" + hints[i];
}
export const mock = {
  async practice(id: string, mid: string, body: PracticeRequest) {
    await wait();
    const room = read(id);
    const m = room.messages.find((msg) => msg.id === mid);
    if (
      !m?.thought ||
      room.quiz ||
      running.has(id) ||
      room.operation ||
      room.session.status !== "active"
    )
      throw Error("当前阶段不允许此操作");
    const turns = (m.practice ??= []);
    if (!turns.some((t) => t.request_id === body.request_id)) {
      turns.push({
        ...body,
        feedback: demoFeedback(Number(m.kp_id.slice(2)) - 1, body),
      });
      persist(room);
    }
    return turns;
  },
  async courses() {
    return [
      {
        id: "demo",
        title: course,
        description: "从水果清单到班级签到簿，练习按位置和按键存取数据。",
        estimated_minutes: 15,
        version_no: "v2",
        knowledge_points: titles.map((name, i) => ({
          name,
          code: "kp" + (i + 1),
          id: "kp" + (i + 1),
          seq: i + 1,
        })),
      },
    ];
  },
  scenario(value: string) {
    next = value;
  },
  async me() {
    return sessionStorage.getItem("demoUser");
  },
  async login(username: string, password: string) {
    await wait();
    if (!["lin", "yu"].includes(username) || password !== "demo")
      throw Error("账号或密码错误，请重新输入");
    sessionStorage.demoUser = username;
  },
  async logout() {
    next = "";
    sessionStorage.removeItem("demoUser");
  },
  async current() {
    const r = current();
    return r?.session.status === "active" ? r : null;
  },
  async create() {
    const prev = current();
    if (prev?.session.status === "active") return prev.session.id;
    const id = uid();
    persist({
      session: {
        id,
        course_title: course,
        version_id: "v2",
        display_stage: "待开讲",
        status: "active",
        updated_at: "",
      },
      operation: null,
      messages: [],
      progress: { next_segment: 1, total_segments: 5, taught_kps: [] },
      quiz: null,
      submission: null,
      draft_answers: {},
    });
    return id;
  },
  async detail(id: string) {
    return read(id);
  },
  subscribe(id: string, fn: (e: StreamEvent) => void) {
    const set = listeners.get(id) ?? new Set();
    listeners.set(id, set);
    set.add(fn);
    return () => {
      set.delete(fn);
      if (!set.size) listeners.delete(id);
    };
  },
  async chunk(id: string, kp: string) {
    await wait();
    if (fault("chunk")) throw Error("原文加载失败");
    if (!read(id).progress.taught_kps.includes(kp)) throw Error("该讲尚未开放");
    return {
      heading_path: heading(kp),
      content: (read(id).session.version_id === "v2"
        ? revisedSections
        : sections)[Number(kp.slice(2)) - 1].trim(),
    };
  },
  async review(id: string, q: string) {
    const r = read(id);
    remember(r);
    const record = r.records?.[q];
    if (!record) throw Error("无权访问该测验");
    return record;
  },
  async draft(id: string, answers: Answers, quizId?: string) {
    await wait();
    if (fault("draft")) throw Error("草稿保存失败");
    const r = read(id);
    if (!r.quiz || r.submission || (quizId && quizId !== r.quiz.id))
      throw Error("当前无法保存");
    for (const [qid, value] of Object.entries(answers)) {
      const q = r.quiz.questions.find((item) => item.id === qid);
      if (
        !q ||
        (q.type === "fill_blank"
          ? value.length > 64 || /[\r\n]/.test(value)
          : !q.options.some((o) => o.id === value))
      )
        throw Error("作答格式无效");
    }
    r.draft_answers = answers;
    persist(r);
  },
  async action(
    id: string,
    action: Action,
    text = "",
    _answers?: Answers,
    _key?: string,
    quizId?: string,
  ) {
    const r = read(id);
    if (running.has(id) || r.session.status === "ended")
      throw Error("当前不能操作");
    running.add(id);
    try {
      const send = (e: StreamEvent) => emit(id, e);
      send({ event: "op_started", data: { id: uid(), action } });
      await wait();
      if (fault("action")) throw Error("操作失败，请重试");
      const taught = r.progress.taught_kps;
      const n = taught.length;
      const message = async (
        role: Role,
        content: string,
        kp_id: string,
        origin = "mock",
      ) => {
        const mid = uid();
        const citations = ["lecturer", "assistant"].includes(role)
          ? [
              {
                number: Number(kp_id.slice(2)),
                chunk_id: kp_id,
                heading_path: heading(kp_id),
              },
            ]
          : [];
        const msg: Message = {
          id: mid,
          content,
          kp_id,
          citations,
          role,
          seq: r.messages.length + 1,
          origin,
        };
        if (role === "lecturer") {
          const [lesson, thought] = content.split("\n\n**想一想**　");
          msg.content = lesson;
          msg.thought = thought ?? revisedLessons[n].split("**想一想**　")[1];
        }
        r.messages.push(msg);
        send({ event: "msg_start", data: { message_id: mid, role } });
        for (let i = 0; i < content.length; i += 12) {
          send({
            event: "msg_delta",
            data: { message_id: mid, text: content.slice(i, i + 12) },
          });
          await wait(45);
        }
        send({
          event: "msg_end",
          data: { message_id: mid, role, citations, kp_id },
        });
      };
      if (
        action === "resume" &&
        r.quiz &&
        r.submission &&
        r.quiz.id === quizId
      ) {
        remember(r);
        r.quiz = null;
        r.submission = null;
        r.draft_answers = {};
        r.session.display_stage = "等待学生动作";
      } else if (action === "start" || action === "continue") {
        if (n >= 5 || r.quiz || (action === "start" && n))
          throw Error("不能继续讲解");
        const kp = "kp" + (n + 1);
        const preset = fault("timeout");
        if (preset) {
          send({
            event: "notice",
            data: {
              code: "timeout_retry",
              text: "模型响应超时，正在自动重试…",
            },
          });
          await wait(800);
        }
        const lesson =
          r.session.version_id === "v2" ? revisedLessons[n] : lessons[n];
        await message(
          "lecturer",
          preset
            ? revisedSections[n].split("```")[2].trim().split("\n\n")[0]
            : lesson,
          kp,
          preset ? "preset" : "mock",
        );
        if (r.session.version_id === "v2") r.suggestions = suggestions[kp];
        taught.push(kp);
        r.progress.next_segment = n + 2;
        r.session.display_stage = "等待学生动作";
      } else if (
        action === "ask" &&
        !r.quiz &&
        text.trim() &&
        text.length <= 200
      ) {
        await message("student", text, taught[n - 1]);
        const topic = /空列表|items\[1\]/.test(text) ? 1 : n;
        const kp = "kp" + topic;
        const index = suggestions[kp].indexOf(text);
        const reply =
          examples[topic - 1][index] ??
          (/空列表/.test(text)
            ? examples[0][1]
            : /改名|变量名/.test(text) && topic === 3
              ? examples[2][0]
              : examples[topic - 1][0]);
        await message("assistant", reply, kp);
      } else if (action === "quiz" && !r.quiz && n) {
        const short = fault("short");
        r.quiz = {
          id: uid(),
          origin: short ? "preset" : "mock",
          questions: paper(n, short, r.session.version_id === "v1"),
        };
        await message(
          "examiner",
          "测验已准备好，共 " +
            r.quiz.questions.length +
            " 题。请在练习区作答。",
          taught[n - 1],
        );
        send({ event: "quiz_ready", data: r.quiz });
        r.session.display_stage = "答题中";
      } else if (action === "submit" && r.quiz && !r.submission) {
        let score = 0;
        for (const q of r.quiz.questions) {
          const item = bank[q.id];
          q.answer = item.answer;
          q.explanation = item.explanation;
          if (q.answer === r.draft_answers[q.id]?.trim()) score++;
        }
        r.submission = {
          score,
          total: r.quiz.questions.length,
          answers: r.draft_answers,
        };
        remember(r);
        r.session.display_stage = "回顾中";
      } else if (
        action === "end" &&
        (r.submission || (!r.quiz && r.history?.length))
      ) {
        r.session.status = "ended";
        r.session.display_stage = "已结束";
      } else throw Error("当前阶段不能执行此操作");
      read(id);
      persist(r);
      send({
        event: "stage",
        data: { stage: r.session.display_stage, status: "completed" },
      });
    } finally {
      running.delete(id);
    }
  },
};
