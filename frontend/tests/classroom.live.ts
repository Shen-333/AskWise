import { test, expect, type Page } from "@playwright/test";
import { spawn, type ChildProcess } from "node:child_process";
import { once } from "node:events";
import { readFileSync, writeFileSync } from "node:fs";
import { parseEnv } from "node:util";
import { resolve } from "node:path";
const settings = parseEnv(readFileSync("../data/day4.env", "utf8"));
const webPort = Number(process.env.ASKWISE_WEB_PORT || 5174);
const origin = "http://127.0.0.1:" + webPort;
const port = Number(process.env.ASKWISE_API_PORT || 8000);
const schema = process.env.ASKWISE_LIVE_SCHEMA;
if (![webPort, port].every((n) => Number.isInteger(n) && n > 0 && n <= 65535))
  throw Error("无效的验收端口");
if (schema && !/^aw_day52_[a-f0-9]{12}$/.test(schema))
  throw Error("无效的验收 schema");
const btn = (p: Page, name: string) =>
  p.getByRole("button", { name, exact: true });
let child: ChildProcess | undefined;
let stopPath: string;
async function start() {
  const python = resolve(
    "../.venv",
    process.platform === "win32" ? "Scripts/python.exe" : "bin/python",
  );
  stopPath = resolve("test-results/live", "stop-" + crypto.randomUUID());
  child = spawn(
    python,
    [
      "-B",
      "-c",
      `
import threading,sys,uvicorn,logging,time,os
if os.environ.get("ASKWISE_LIVE_SCHEMA"):
    from app.config import settings
    import psycopg
    with psycopg.connect(settings.checkpoint_db_url) as db:
        if db.execute("select current_schema()").fetchone()[0]!=os.environ["ASKWISE_LIVE_SCHEMA"]:
            raise RuntimeError("验收数据库隔离失败")
class Metrics(logging.Handler):
    def emit(self,record):
        if getattr(record,"event","") in ("model_call","retrieval","fallback"):
            print(record.event,getattr(record,"status",""),getattr(record,"duration_ms",0),getattr(record,"error_code",""),file=sys.stderr)
logging.getLogger("app").addHandler(Metrics())
logging.getLogger("app").setLevel(logging.INFO)
server=uvicorn.Server(uvicorn.Config("app.main:create_app",factory=True,host="127.0.0.1",port=${port},loop="asyncio:SelectorEventLoop",access_log=False))
def watch():
    while not os.path.exists(os.environ["ASKWISE_STOP_FILE"]):
        time.sleep(.1)
    server.should_exit=True
threading.Thread(target=watch,daemon=True).start()
server.run()
`,
    ],
    {
      cwd: resolve("../backend"),
      windowsHide: true,
      stdio: ["ignore", "ignore", "inherit"],
      env: {
        ...process.env,
        PYTHONUTF8: "1",
        ...(schema ? { PGOPTIONS: "-csearch_path=" + schema } : {}),
        ASKWISE_STOP_FILE: stopPath,
        SITE_ORIGIN: origin,
        DATABASE_URL: settings.DATABASE_URL,
        TEST_DATABASE_URL: settings.TEST_DATABASE_URL,
      },
    },
  );
  await expect
    .poll(
      async () => {
        if (child?.exitCode !== null)
          throw Error("测试服务启动失败，请检查 验收端口");
        try {
          return (await fetch(`http://127.0.0.1:${port}/api/auth/me`)).status;
        } catch {
          return 0;
        }
      },
      { timeout: 30000 },
    )
    .toBe(401);
}
async function stop() {
  if (child && child.exitCode === null) {
    const done = once(child, "exit");
    writeFileSync(stopPath, "stop");
    await done;
  }
  child = undefined;
}
async function login(p: Page, n: number) {
  await p.goto("/login");
  await expect(p.locator("#name")).toHaveValue("");
  await p.locator("#name").fill("student" + n);
  await p.locator("#pwd").fill(settings["STUDENT" + n + "_PASSWORD"]);
  await btn(p, "登录").click();
}
test.beforeAll(async () => {
  if (process.env.ASKWISE_LIVE_TEST !== "1")
    throw Error("仅限已确认的真实调用验收");
  const existing = await fetch(`http://127.0.0.1:${port}/api/auth/me`).catch(
    () => null,
  );
  if (existing) throw Error("请先释放验收端口，本测试会自行启动及重启后端");
  await start();
});
test.afterAll(stop);
test("真实课堂与断线、权限、重启恢复", async ({ page: p, browser }) => {
  const next = btn(p, "继续讲解");
  const errors: string[] = [];
  let restores = 0;
  p.on("request", (r) => {
    if (r.method() === "GET" && /\/api\/sessions\/[^/]+$/.test(r.url()))
      restores++;
  });
  const events: string[] = [];
  const cdp = await p.context().newCDPSession(p);
  await cdp.send("Network.enable");
  cdp.on("Network.eventSourceMessageReceived", (e) => {
    events.push(e.eventName);
    if (e.eventName !== "msg_delta") console.log("SSE", e.eventName);
    if (/"(answer|explanation)"\s*:/.test(e.data)) errors.push(e.eventName);
  });
  await login(p, 1);
  await expect(p.locator(".home article").first()).toBeVisible();
  const card = p
    .locator(".home article")
    .filter({ hasText: "Python 列表与字典入门" });
  const startTime = Date.now();
  await card.locator("button.primary").click();
  await expect(
    p.getByText(/正在加载…|正在进入课堂…|加载课堂…|^讲解中$/).first(),
  ).toBeVisible({ timeout: 1000 });
  console.log("进入反馈 ms", Date.now() - startTime);
  await p.waitForURL("**/sessions/*");
  const route = new URL(p.url()).pathname;
  const detail = async () => (await p.request.get("/api" + route)).json();
  console.log("课堂", route);
  await expect(p.locator(".stage")).toBeVisible();
  if (await btn(p, "重试首讲").isVisible()) await btn(p, "重试首讲").click();
  await expect(p.locator(".stage")).toHaveText(/等待学生动作|答题中|回顾中/);
  const state = await detail();
  const n = state.progress.taught_kps.length;
  const other = await browser.newContext({ baseURL: origin });
  try {
    const o = await other.newPage();
    await o.route("**/api/courses", (route) =>
      route.fulfill({ status: 503, body: "unavailable" }),
    );
    await login(o, 2);
    await expect(o.getByRole("alert")).toContainText("暂不可用");
    await o.goto(route);
    await expect(o.getByRole("alert")).toContainText("无权访问");
    await other.clearCookies();
    await o.reload();
    await o.waitForURL("**/login");
    await login(o, 2);
    await expect(o).toHaveURL(origin + route);
    await expect(o.getByRole("alert")).toContainText("无权访问");
  } finally {
    await other.close();
  }
  const fit = async () => {
    expect(
      await p.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBeTruthy();
    for (const part of ["nav", ".middle", "aside"])
      await expect(p.locator(part)).toBeInViewport();
  };
  await fit();
  async function restart() {
    const before = await detail();
    await p.reload();
    await expect(p.locator(".stage")).toHaveText(before.session.display_stage);
    await stop();
    await start();
    await p.reload();
    await expect(p.locator(".stage")).toHaveText(before.session.display_stage);
    expect(await detail()).toEqual(before);
  }
  if (!state.quiz) {
    await expect(next).toBeEnabled();
    await restart();
    await p.locator(".feed .cite").first().click();
    await expect(p.locator(".source b").first()).toBeVisible();
    await p
      .locator(".source")
      .getByRole("button", { name: "返回课堂" })
      .click();
    if (!state.messages.some((m: { role: string }) => m.role === "assistant")) {
      await p
        .locator(".suggestions button")
        .first()
        .evaluate((el) => {
          el.click();
          el.click();
        });
      await expect(p.locator(".stage")).toHaveText("答疑中", { timeout: 1000 });
      await expect(next).toBeEnabled();
      await expect(p.locator(".feed .assistant")).toHaveCount(1);
    }
    for (let i = n; i < 3; i++) {
      const previous = events.filter((e) => e === "msg_delta").length;
      await next.click();
      await expect(p.locator(".stage")).toHaveText("讲解中", { timeout: 1000 });
      if (i === 1) {
        await expect
          .poll(() => events.filter((e) => e === "msg_delta").length)
          .toBeGreaterThan(previous);
        const before = restores;
        await p.context().setOffline(true);
        try {
          await expect(p.getByText("连接中断，正在恢复课堂…")).toBeVisible({
            timeout: 2500,
          });
        } finally {
          await p.context().setOffline(false);
        }
        await expect(p.getByText("连接中断，正在恢复课堂…")).toHaveCount(0);
        expect(restores).toBeGreaterThan(before);
      }
      await expect(next).toBeEnabled();
      await expect(p.locator(".feed .lecturer")).toHaveCount(i + 1);
    }
    await fit();
    const third = p
      .locator(".feed article")
      .filter({ hasText: "字典的创建与取值" })
      .last();
    await expect(third).toContainText("students");
    await p.context().grantPermissions(["clipboard-read", "clipboard-write"]);
    await third.getByRole("button", { name: "复制代码" }).first().click();
    await expect(third).toContainText("已复制");
    if (schema) {
      if ((await p.locator(".feed .assistant").count()) === 1) {
        const rename = btn(p, "students 可以改名吗？");
        await rename.evaluate((el) => {
          el.click();
          el.click();
        });
        await expect(next).toBeEnabled();
      }
      await expect(p.locator(".feed .assistant")).toHaveCount(2);
      await expect(
        p.locator(".feed article:has(.assistant)").last(),
      ).toContainText(/students|classmates/);
      await expect(p.locator("nav")).toContainText("3/5");
    }
    await p.screenshot({ path: "test-results/live/third.png" });
    await btn(p, "开始测验").click();
    await expect(p.locator(".stage")).toHaveText("出题中", { timeout: 1000 });
  }
  await expect(p.locator(".question").first()).toBeVisible();
  const paper = await detail();
  if (!paper.submission) {
    expect(JSON.stringify(paper)).not.toMatch(/"(answer|explanation)"\s*:/);
    await expect(p.locator(".panel")).not.toContainText("正确答案");
    expect(errors).toEqual([]);
    for (const card of await p.locator(".question").all()) {
      const blank = card.locator(".blank");
      if (await blank.count()) await blank.fill("002");
      else await card.locator("input[type=radio]").first().check();
      await expect(p.locator(".saving")).toContainText("已保存");
    }
    await restart();
    if (await p.locator(".blank").count())
      await expect(p.locator(".blank")).toHaveValue("002");
    await p.screenshot({ path: "test-results/live/quiz.png" });
    await btn(p, "交卷").evaluate((el) => {
      el.click();
      el.click();
    });
  }
  await expect(p.locator(".result")).toBeVisible();
  await expect(p.locator(".metric").first()).toBeVisible();
  await fit();
  const result = await detail();
  expect(result.submission.total).toBe(result.quiz.questions.length);
  expect(result.messages.length).toBe(await p.locator(".feed article").count());
  console.log(
    "来源",
    result.messages.map((m: { origin: string }) => m.origin),
    result.quiz.origin,
    "题量",
    result.submission.total,
    "事件",
    Object.fromEntries(
      [...new Set(events)].map((e) => [
        e,
        events.filter((x) => x === e).length,
      ]),
    ),
  );
  await p.screenshot({ path: "test-results/live/review.png" });
  const wrong = p.locator(".question").filter({ has: p.locator(".bad") });
  const review = (
    (await wrong.count()) ? wrong : p.locator(".question")
  ).first();
  await review.getByText("查看原文").click();
  await expect(p.locator(".source b").first()).toBeVisible();
  await p.locator(".source").getByRole("button", { name: "返回课堂" }).click();
  await review.getByText("回看对应讲段").click();
  await expect(
    p
      .locator(".feed h2")
      .filter({
        hasText: (await p.locator("nav [aria-current=true]").innerText())
          .replace(/^\d+\s*/, "")
          .trim(),
      })
      .first(),
  ).toBeInViewport();
  await btn(p, "结束课堂").click();
  await expect(p.getByText("返回课程入口")).toBeVisible();
});
