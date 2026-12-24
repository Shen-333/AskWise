import type { Room } from "./types";
import type { mock } from "./mock";
export const demo = import.meta.env.VITE_MODE !== "live";
async function request<T>(
  path: string,
  method = "GET",
  body?: object,
): Promise<T> {
  const res = await fetch("/api/" + path, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const info = await res.json().catch(() => null);
    throw Error(info?.error?.message || "课堂服务暂不可用，请检查后端连接");
  }
  return res.status === 204 ? (undefined as T) : res.json();
}
const detail = (id: string) => request<Room>("sessions/" + id);
const courseId = async () => {
  const courses = await request<{ id: string }[]>("courses");
  if (!courses[0]) throw Error("暂无可用课程");
  return courses[0].id;
};
const live: typeof mock = {
  scenario() {},
  async me() {
    try {
      return (await request<{ username: string }>("auth/me")).username;
    } catch (e) {
      if (e instanceof Error && e.message === "请先登录") return null;
      throw e;
    }
  },
  login: (username, password) =>
    request<void>("auth/login", "POST", { username, password }),
  logout: () => request<void>("auth/logout", "POST"),
  async current() {
    const r = await request<{ id: string } | null>(
      "courses/" + (await courseId()) + "/sessions/current",
    );
    return r ? detail(r.id) : null;
  },
  async create() {
    return (
      await request<{ id: string }>(
        "courses/" + (await courseId()) + "/sessions",
        "POST",
      )
    ).id;
  },
  detail,
  chunk: (id, kp) => request("chunks/" + kp + "?session_id=" + id),
  draft: (id, answers) =>
    request("sessions/" + id + "/draft", "PUT", { answers }),
  action: (id, type, text) =>
    request("sessions/" + id + (type === "end" ? "/end" : "/actions"), "POST", {
      type,
      text,
      request_id: crypto.randomUUID(),
    }),
  subscribe(id, fn) {
    const s = new EventSource("/api/sessions/" + id + "/events");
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
      s.addEventListener(event, (e) =>
        fn({ event, data: JSON.parse((e as MessageEvent).data) }),
      );
    s.onerror = () => {
      s.close();
      fn({
        event: "notice",
        data: { code: "offline", text: "课堂连接中断，请刷新重试" },
      });
    };
    return () => s.close();
  },
};
export const api = demo ? (await import("./mock")).mock : live;
