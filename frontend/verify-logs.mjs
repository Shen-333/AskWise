// 仅手动运行。使用独立的演示账号和已启动的真实预览。
import { chromium, expect } from "@playwright/test";
import { readFileSync } from "node:fs";
import { parseEnv } from "node:util";
if (process.env.ASKWISE_LOG_TEST !== "1")
  throw Error("需要明确授权真实模型调用");
const settings = parseEnv(readFileSync("../data/day4.env", "utf8"));
const browser = await chromium.launch({ channel: "msedge" });
try {
  const page = await browser.newPage({ baseURL: "http://127.0.0.1:5174" });
  page.setDefaultTimeout(150000);
  await page.addInitScript(() => {
    // 跨开课跳转保留同一时间基准。仅采集时间，不保存页面文本。
    const now = () => performance.timeOrigin + performance.now();
    let prior;
    document.addEventListener(
      "click",
      (e) => {
        if (!e.target.closest("button")) return;
        prior = document.querySelector(".feed article:last-child");
        sessionStorage.clickTime = String(now());
        sessionStorage.removeItem("firstText");
      },
      true,
    );
    function observe() {
      const article = document.querySelector(".feed article:last-child");
      const el =
        article &&
        article !== prior &&
        article.querySelector(".speaker.lecturer, .speaker.assistant")
          ? article.querySelector(
              ".speaker + :is(p, h1, h2, h3, ul, ol, blockquote, figure)",
            )
          : null;
      if (
        !sessionStorage.firstText &&
        el?.textContent.trim() &&
        el.getBoundingClientRect().height
      )
        sessionStorage.firstText = String(now());
      requestAnimationFrame(observe);
    }
    requestAnimationFrame(observe);
  });
  await page.goto("/login");
  const button = (name) => page.getByRole("button", { name, exact: true });
  await page.locator("#name").fill("student2");
  await page.locator("#pwd").fill(settings.STUDENT2_PASSWORD);
  await button("登录").click();

  const times = [];
  async function step(action, trigger, ready) {
    const response = page.waitForResponse(
      (r) =>
        r.request().method() === "POST" &&
        (action === "start"
          ? r.url().endsWith("/sessions")
          : r.url().endsWith("/actions")),
    );
    await trigger.click();
    const result = await response;
    expect(result.ok()).toBeTruthy();
    const data = action === "start" ? {} : await result.json();
    await ready.waitFor();
    if (["ask", "start", "continue"].includes(action)) await next.waitFor();
    const timing = await page.evaluate(async () => {
      await new Promise((resolve) =>
        requestAnimationFrame(() => requestAnimationFrame(resolve)),
      );
      const t = Number(sessionStorage.clickTime);
      return {
        click_ms: Math.round(t),
        first_ms: sessionStorage.firstText
          ? Math.round(Number(sessionStorage.firstText) - t)
          : null,
        done_ms: Math.round(performance.timeOrigin + performance.now() - t),
      };
    });
    times.push({ action, operation_id: data.operation_id, ...timing });
    console.log(action, timing);
  }
  const next = button("继续讲解");
  await button("开始新课堂").waitFor({ timeout: 12000 });
  await step("start", button("开始新课堂"), next);
  const sid = page.url().split("/").pop();
  console.log("session", sid);
  await page.locator(".feed .cite").first().click();
  await page.locator(".source b").first().waitFor();
  await button("返回课堂").click();
  await button("给我提示").click();
  await page.locator(".practice-turn").first().waitFor();
  await step(
    "ask",
    page.locator(".suggestions button").first(),
    page.locator(".feed .assistant").first(),
  );
  await step("continue", next, page.locator("#lecture-kp2 .practice"));
  await step("quiz", button("开始测验"), page.locator(".question").first());
  for (const card of await page.locator(".question").all()) {
    const blank = card.locator(".blank");
    if (await blank.count()) await blank.fill("002");
    else await card.locator("input[type=radio]").first().check();
    await expect(page.locator(".saving")).toContainText("已保存", {
      timeout: 15000,
    });
  }
  await step("submit", button("交卷"), page.locator(".result"));
  await button("返回课堂").click();
  await next.waitFor();
  await button("结束课堂").click();
  await page.getByText("返回课程入口").waitFor();
  const rows = readFileSync("../data/logs/events.jsonl", "utf8")
    .trim()
    .split(/\r?\n/)
    .map((line) => JSON.parse(line))
    .filter((r) => r.session_id === sid);
  const starts = rows.filter((r) => r.event === "operation_start");
  for (const start of starts) {
    const op = rows.filter((r) => r.operation_id === start.operation_id);
    expect(
      op.filter((r) => r.event === "operation_end" && r.status === "completed"),
    ).toHaveLength(1);
  }
  for (const t of times) {
    t.operation_id ??= starts.find((r) => r.action === t.action)?.operation_id;
    expect(
      starts.some(
        (r) => r.operation_id === t.operation_id && r.action === t.action,
      ),
    ).toBeTruthy();
  }
  console.table(times);
  for (const row of times.slice(0, 3)) {
    expect(row.first_ms).toBeGreaterThan(0);
    expect(row.done_ms).toBeGreaterThanOrEqual(row.first_ms);
  }
  for (const role of ["lecturer", "assistant", "examiner"])
    expect(
      rows.some(
        (r) => r.event === "model_call" && r.node === role && r.operation_id,
      ),
    ).toBeTruthy();
  for (const table of [
    "checkpoints",
    "checkpoint_writes",
    "classroom_messages",
    "message_citations",
    "quizzes",
    "questions",
    "submissions",
  ])
    expect(
      rows.some(
        (r) => r.event === "db_write" && r.table === table && r.status === "ok",
      ),
    ).toBeTruthy();
  console.log(
    "operations",
    starts.length,
    "writes",
    rows.filter((r) => r.event === "db_write").length,
  );
} finally {
  await browser.close();
}
