import type {
  PracticeRequest,
  Turn,
  Room,
  Course,
  Action,
  Answers,
  StreamEvent,
} from "./types";
export const demo = import.meta.env.VITE_MODE !== "live";

export class ApiError extends Error {
  code: string;
  constructor(code: string, message: string) {
    super(message);
    this.code = code;
  }
}
export function signIn() {
  if (location.pathname !== "/login") {
    sessionStorage.setItem("returnPath", location.pathname);
    location.replace("/login");
  }
}
async function request<T>(
  path: string,
  method = "GET",
  body?: object,
  timeout = 15000,
): Promise<T> {
  let res: Response;
  try {
    res = await fetch("/api/" + path, {
      method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(timeout),
    });
  } catch {
    throw new ApiError("network", "课堂连接中断，请检查网络后重试");
  }
  if (!res.ok) {
    const info = await res.json().catch(() => null);
    if (res.status === 401 && path !== "auth/login") signIn();
    throw new ApiError(
      info?.error?.code ?? "http_" + res.status,
      info?.error?.message || "课堂服务暂不可用，请检查后端连接",
    );
  }
  return res.status === 204 ? (undefined as T) : res.json();
}
export async function prepareAudio(session: string, message: string) {
  const path = "sessions/" + session + "/lectures/" + message + "/audio";
  await request(path, "POST", undefined, 50000);
  return "/api/" + path;
}

const detail = (id: string) => request<Room>("sessions/" + id);
const current = async (courseId: string) => {
  const ref = await request<{ session_id: string } | null>(
    "courses/" + courseId + "/sessions/current",
  );
  return ref ? detail(ref.session_id) : null;
};
const live = {
  scenario(_value: string) {},
  async me() {
    return (await request<{ username: string }>("auth/me")).username;
  },
  login: (username: string, password: string) =>
    request<void>("auth/login", "POST", { username, password }),
  logout: () => request<void>("auth/logout", "POST"),
  courses: () => request<Course[]>("courses"),
  current,
  async create(courseId: string) {
    try {
      return (
        await request<{ session_id: string }>(
          "courses/" + courseId + "/sessions",
          "POST",
        )
      ).session_id;
    } catch (e) {
      if (e instanceof ApiError && e.code === "active_session_exists") {
        const existing = await current(courseId);
        if (existing) return existing.session.id;
      }
      throw e;
    }
  },
  detail,
  practice: (id: string, mid: string, body: PracticeRequest) =>
    request<Turn[]>(
      "sessions/" + id + "/lectures/" + mid + "/practice",
      "POST",
      body,
      75000,
    ),
  chunk: (id: string, chunk: string) =>
    request<{ heading_path: string; content: string }>(
      "chunks/" + chunk + "?session_id=" + id,
    ),
  review: (id: string, q: string) =>
    request<import("./types").Review>("sessions/" + id + "/quizzes/" + q),
  draft: (id: string, answers: Answers, quiz_id?: string) =>
    request<void>("sessions/" + id + "/draft", "PUT", { answers, quiz_id }),
  action: (
    id: string,
    action: Action,
    text: string,
    answers: Answers,
    request_id: string,
    quiz_id?: string,
  ) =>
    action === "resume"
      ? request<void>(
          "sessions/" + id + "/quizzes/" + quiz_id + "/return",
          "POST",
        )
      : action === "end"
        ? request<void>("sessions/" + id + "/end", "POST")
        : request<{ operation_id: string }>(
            "sessions/" + id + "/actions",
            "POST",
            {
              action,
              request_id,
              ...(action === "ask"
                ? { text }
                : action === "submit"
                  ? { answers, quiz_id }
                  : {}),
            },
          ),
  subscribe(id: string, fn: (e: StreamEvent) => void) {
    const s = new EventSource("/api/sessions/" + id + "/events");
    let closed = false;
    const close = () => {
      closed = true;
      s.close();
      window.removeEventListener("offline", disconnect);
    };
    for (const event of [
      "snapshot",
      "op_started",
      "msg_start",
      "msg_delta",
      "msg_end",
      "stage",
      "notice",
      "ping",
      "quiz_ready",
    ] as const)
      s.addEventListener(event, (e) => {
        if (closed) return;
        if (event === "stage") close();
        fn({ event, data: JSON.parse((e as MessageEvent).data) });
      });
    function disconnect() {
      if (closed) return;
      close();
      fn({
        event: "notice",
        data: { code: "offline", text: "连接中断，正在恢复课堂…" },
      });
    }
    s.onerror = disconnect;
    window.addEventListener("offline", disconnect);
    return close;
  },
};
export const api = demo ? (await import("./mock")).mock : live;
