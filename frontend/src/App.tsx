import { useEffect, useState } from "react";
import {
  ArrowRight,
  Clock3,
  Eye,
  EyeOff,
  Layers,
  LockKeyhole,
  UserRound,
} from "lucide-react";
import { api, demo } from "./api";
import { course, titles, type Room } from "./types";
import Classroom from "./Classroom";

import { Brand, Header } from "./Header";
function Login() {
  const [name, setName] = useState(demo ? "lin" : "");
  const [pwd, setPwd] = useState(demo ? "demo" : "");
  const [show, toggle] = useState(false);
  const [busy, lock] = useState(false);
  const [error, fail] = useState("");
  return (
    <main className="login">
      <section className="cover">
        <Brand />
        <div>
          <h1>
            Python 列表
            <br />
            与字典入门
          </h1>
          <p>从一份水果清单，学会用 Python 组织数据。</p>
          <img src="/fruit.svg" alt="苹果的下标为 0，梨的下标为 1" />
        </div>
        <small>第一讲　 /　 列表的创建与索引</small>
      </section>
      <section className="formSide">
        <form
          onSubmit={async (e) => {
            e.preventDefault();
            if (busy) return;
            lock(true);
            fail("");
            try {
              await api.login(name.trim(), pwd);
              location.replace("/");
            } catch (err) {
              fail((err as Error).message);
              lock(false);
            }
          }}
        >
          <h2>登录课堂</h2>
          <p>使用学生账号，开始今天的学习。</p>
          <label htmlFor="name">学生账号</label>
          <div className="field">
            <UserRound />
            <input
              id="name"
              required
              autoComplete="username"
              placeholder="请输入账号"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </div>
          <label htmlFor="pwd">密码</label>
          <div className="field">
            <LockKeyhole />
            <input
              id="pwd"
              required
              autoComplete="current-password"
              type={show ? "text" : "password"}
              placeholder="请输入密码"
              value={pwd}
              onChange={(e) => setPwd(e.target.value)}
            />
            <button
              type="button"
              className="bare"
              aria-label={show ? "隐藏密码" : "显示密码"}
              onClick={() => toggle(!show)}
            >
              {show ? <EyeOff /> : <Eye />}
            </button>
          </div>
          {error && <p role="alert">{error}</p>}
          <button className="primary wide" disabled={busy}>
            {busy ? "登录中…" : "登录"}
            <ArrowRight />
          </button>
          {demo && <small>模拟课堂　账号 lin 或 yu　密码 demo</small>}
        </form>
      </section>
    </main>
  );
}
function Home({ name }: { name: string }) {
  const [room, setRoom] = useState<Room | null>(null);
  const [busy, lock] = useState(true);
  const [error, fail] = useState("");
  useEffect(() => {
    api
      .current()
      .then(setRoom)
      .catch((e) => fail(e.message))
      .finally(() => lock(false));
  }, []);
  return (
    <>
      <Header name={name} />
      <main className="home">
        <h1>我的课程</h1>
        {error ? (
          <p role="alert">
            {error} <button onClick={() => location.reload()}>重试</button>
          </p>
        ) : (
          <article>
            <div className="poster">
              <img src="/fruit.svg" alt="水果清单" />
            </div>
            <div className="intro">
              <small>
                <Layers />5 讲 <Clock3 />
                15 分钟　 {room?.session.version_id ?? "v2"}
              </small>
              <h2>{course}</h2>
              <p>从水果清单到班级签到簿，练习按位置和按键存取数据。</p>
              {room && (
                <div className="resume">
                  {room.session.display_stage}　已讲{" "}
                  {room.progress.taught_kps.length}/5{" "}
                  <small>
                    上次学习　
                    {new Date(room.session.updated_at).toLocaleString()}
                  </small>
                </div>
              )}
              <button
                disabled={busy}
                className="primary"
                onClick={async () => {
                  lock(true);
                  try {
                    location.assign(
                      "/sessions/" + (room?.session.id ?? (await api.create())),
                    );
                  } catch (e) {
                    fail((e as Error).message);
                    lock(false);
                  }
                }}
              >
                {busy ? "正在加载…" : room ? "继续课堂" : "开始新课堂"}
                <ArrowRight />
              </button>
            </div>
          </article>
        )}
        <h3>课程目录</h3>
        {titles.map((t, i) => (
          <div className="row" key={t}>
            <b>0{i + 1}</b>
            {t}
          </div>
        ))}
      </main>
    </>
  );
}
export default function App() {
  const [user, setUser] = useState("");
  const [err, setErr] = useState("");
  const login = location.pathname === "/login";
  useEffect(() => {
    if (!login)
      api
        .me()
        .then((u) => (u ? setUser(u) : location.replace("/login")))
        .catch((e) => setErr(e.message));
  }, [login]);
  if (login) return <Login />;
  if (err)
    return (
      <p role="alert">
        {err}
        <button onClick={() => location.reload()}>重试</button>
      </p>
    );
  if (!user) return <p>正在进入课堂…</p>;
  const id = location.pathname.match(/^\/sessions\/([^/]+)$/)?.[1];
  return id ? <Classroom name={user} id={id} /> : <Home name={user} />;
}
