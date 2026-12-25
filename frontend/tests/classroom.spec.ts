import { test, expect, type Page } from "@playwright/test";
const button = (p: Page, name: string) =>
  p.getByRole("button", { name, exact: true });
async function fits(p: Page) {
  expect(
    await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
  ).toBeTruthy();
}
async function snap(p: Page, name: string) {
  await fits(p);
  if (process.env.CAPTURE)
    await p.screenshot({ path: "test-results/" + name + ".png" });
}
async function enter(p: Page) {
  await p.goto("/login");
  await button(p, "登录").click();
  await button(p, "开始新课堂").click();
  await expect(button(p, "继续讲解")).toBeEnabled();
}
test("九步课堂与失败恢复", async ({ page: p }) => {
  const select = p.getByLabel("演示选项");
  await p.goto("/");
  await expect(button(p, "登录")).toBeVisible();
  await snap(p, "login");
  await p.locator("#pwd").fill("wrong");
  await button(p, "登录").click();
  await expect(p.getByRole("alert")).toContainText("账号或密码错误");
  await p.locator("#pwd").fill("demo");
  await button(p, "登录").click();
  await expect(button(p, "开始新课堂")).toBeEnabled();
  await snap(p, "home");
  await button(p, "开始新课堂").click();
  await expect(p.locator(".stage")).toHaveText("讲解中");
  await expect(button(p, "发送")).toHaveCount(0);
  await expect(button(p, "继续讲解")).toBeEnabled();
  await snap(p, "room");
  await expect(p.locator("pre")).toContainText("print(items[1])");
  await expect(p.locator("nav")).toContainText("1/5");
  await expect(p.locator("nav button").nth(1)).toBeDisabled();
  await select.selectOption("chunk");
  await p.locator(".feed .cite").first().click();
  await button(p, "重试").click();
  await expect(p.locator(".source")).toContainText("列表索引从 0 开始");
  await button(p, "返回课堂").click();
  await p
    .getByLabel("向助教提问")
    .fill("刚才那个例子里，为什么 items[1] 取到的是第二个元素，而不是第一个？");
  await button(p, "发送").click();
  await expect(p.locator(".assistant")).toBeVisible();
  await expect(button(p, "继续讲解")).toBeEnabled();
  await select.selectOption("action");
  await button(p, "继续讲解").click();
  await button(p, "重试").click();
  await expect(p.locator("nav")).toContainText("2/5");
  await button(p, "开始测验").evaluate((el) => {
    el.click();
    el.click();
  });
  await expect(p.locator(".question")).toHaveCount(4);
  await expect(p.locator(".examiner")).toHaveCount(1);
  expect(
    await p.evaluate(() =>
      /"(answer|explanation)":/.test(localStorage["askwise-demo3:lin"]),
    ),
  ).toBeFalsy();
  await select.selectOption("draft");
  await p.locator("input[value=B]").first().check();
  await expect(button(p, "交卷")).toBeDisabled();
  await button(p, "重试保存").click();
  await expect(p.locator(".saving")).toContainText("已保存");
  for (const value of ["F", "C"]) {
    await p
      .locator("input[value=" + value + "]")
      .last()
      .check();
    await expect(p.locator(".saving")).toContainText("已保存");
  }
  await p.getByLabel("第4题填空").fill("1");
  await expect(p.locator(".saving")).toContainText("已保存");
  await p.locator(".panel").evaluate((el) => (el.scrollTop = 140));
  const offset = () => p.locator(".panel").evaluate((el) => el.scrollTop);
  const pos = await offset();
  expect(pos).toBeGreaterThan(0);
  await p.locator(".feed .cite").last().click();
  await expect(p.locator(".source")).toContainText(
    "append 把新元素放在列表末尾",
  );
  await button(p, "返回课堂").click();
  expect(await offset()).toBe(pos);
  await snap(p, "quiz");
  await p.reload();
  await expect(p.locator("input:checked")).toHaveCount(3);
  await expect(p.getByLabel("第4题填空")).toHaveValue("1");
  await button(p, "退出登录").click();
  await button(p, "登录").click();
  await button(p, "继续课堂").click();
  await expect(p.locator("input:checked")).toHaveCount(3);
  await button(p, "交卷").evaluate((el) => {
    el.click();
    el.click();
  });
  await expect(p.locator(".result")).toContainText("3/4");
  await expect(p.locator(".bad")).toContainText("正确答案 正确");
  await p.locator(".question").nth(1).getByText("回看对应讲段").click();
  await expect(p.locator("#lecture-kp2 pre")).toBeInViewport();
  await expect(p.locator(".metric")).toHaveCount(2);
  await expect(p.locator(".metric b")).toHaveText(["2/2", "1/2"]);
  await snap(p, "review");
  await button(p, "结束课堂").click();
  await p.getByText("返回课程入口").click();
  await expect(button(p, "开始新课堂")).toBeVisible();
});
test("窄屏、五讲、长代码、短卷和漏答确认", async ({ page: p }) => {
  await p.setViewportSize({ width: 390, height: 844 });
  await enter(p);
  await snap(p, "mobile");
  expect(
    await p
      .locator("nav>div")
      .evaluate(
        (el) =>
          el.scrollWidth > el.clientWidth &&
          Array.from(el.children).every(
            (b) => b.scrollWidth <= b.clientWidth + 1,
          ),
      ),
  ).toBeTruthy();
  await p.locator("pre").evaluate((el) => (el.textContent = "a".repeat(400)));
  await fits(p);
  for (let n = 2; n <= 5; n++) {
    await button(p, "继续讲解").click();
    await expect(p.locator("nav h3")).toContainText(n + "/5");
  }
  await expect(button(p, "继续讲解")).toBeDisabled();
  await expect(p.locator("nav button").last()).toBeInViewport();
  await p.getByLabel("演示选项").selectOption("short");
  await button(p, "开始测验").click();
  await expect(p.locator(".question")).toHaveCount(1);
  p.once("dialog", (d) => d.dismiss());
  await button(p, "交卷").click();
  await expect(button(p, "交卷")).toBeEnabled();
  p.once("dialog", (d) => d.accept());
  await button(p, "交卷").click();
  await expect(p.locator(".result")).toContainText("0/1");
  await fits(p);
});
test("第一讲独立出题，事件无答案且可取消订阅", async ({ page: p }) => {
  await enter(p);
  const result = await p.evaluate(async () => {
    const path = "/src/mock.ts";
    const { mock } = await import(path);
    const id = location.pathname.split("/").pop();
    const events: object[] = [];
    const stop = mock.subscribe(id, (e: object) =>
      events.push(structuredClone(e)),
    );
    await mock.action(id, "quiz");
    const before = events.length;
    stop();
    const room = await mock.detail(id);
    const payload = JSON.stringify([room, events]);
    await mock.action(id, "submit");
    return {
      hidden: !/"(answer|explanation)":/.test(payload),
      count: room.quiz.questions.length,
      kps: room.quiz.questions.map((q: { kp_id: string }) => q.kp_id),
      stopped: before > 0 && before === events.length,
    };
  });
  expect(result).toEqual({
    hidden: true,
    count: 3,
    kps: ["kp1", "kp1", "kp1"],
    stopped: true,
  });
});

test("第三讲填空保留前导零", async ({ page: p }) => {
  await enter(p);
  for (let i = 0; i < 2; i++) await button(p, "继续讲解").click();
  await button(p, "开始测验").click();
  const blank = p.getByLabel("第5题填空");
  await blank.fill(" 002 ");
  await expect(p.locator(".saving")).toContainText("已保存");
  await p.reload();
  await expect(blank).toHaveValue(" 002 ");
  p.once("dialog", (d) => d.accept());
  await button(p, "交卷").click();
  await expect(p.locator(".result")).toContainText("1/5");
});

test("快捷追问不重复且不覆盖手写问题", async ({ page: p }) => {
  await enter(p);
  for (let i = 0; i < 2; i++) await button(p, "继续讲解").click();
  const quick = button(p, "students 可以改名吗？");
  await expect(quick).toBeVisible();
  const third = p.locator("#lecture-kp3");
  await expect(third).toContainText("变量名");
  await expect(third).toContainText("classmates");
  await expect(third.locator(".output")).toContainText("小雨");
  await expect(third.locator("pre")).toBeInViewport();
  await snap(p, "third");
  const field = p.getByLabel("向助教提问");
  await field.fill("保留这条问题");
  await p.getByLabel("演示选项").selectOption("action");
  await quick.click();
  await button(p, "重试").click();
  await expect(field).toHaveValue("保留这条问题");
  await quick.evaluate((el) => {
    el.click();
    el.click();
  });
  await expect(field).toBeVisible();
  await expect(p.locator(".assistant")).toHaveCount(2);
  await expect(p.locator(".feed")).toContainText("classmates");
  await expect(p.locator("nav")).toContainText("3/5");
});

test("复制代码不包含输出，拒绝权限时可手动选择", async ({ page: p }) => {
  await enter(p);
  await expect(p.locator(".output")).toContainText("梨");
  await p.evaluate(() => {
    let data = "";
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: {
        writeText: async (v: string) => {
          data = v;
        },
        readText: async () => data,
      },
    });
  });
  await button(p, "复制代码").click();
  await expect(button(p, "已复制")).toBeVisible();
  expect(await p.evaluate(() => navigator.clipboard.readText())).toBe(
    await p.locator(".python code").textContent(),
  );
  await p.evaluate(() =>
    Object.defineProperty(navigator, "clipboard", { value: undefined }),
  );
  await button(p, "已复制").click();
  await expect(button(p, "复制失败，请手动选择")).toBeVisible();
});

const correct: Record<string, string> = {
  q0: "B",
  q1: "T",
  q2: "C",
  q3: "F",
  q5: "1",
  q6: "C",
  q7: "F",
  q8: "002",
  q9: "F",
  q10: "A",
};
for (const n of [1, 2, 3, 4, 5]) {
  test("独立开测 · 第" + n + "讲", async ({ page: p }) => {
    await enter(p);
    for (let i = 1; i < n; i++) await button(p, "继续讲解").click();
    await expect(p.locator(".suggestions button").first()).toBeVisible();
    await expect(p.locator(".suggestions button")).toHaveCount(n === 3 ? 3 : 2);
    await button(p, "开始测验").click();
    const cards = p.locator(".question");
    const size = Math.min(5, n + 2);
    await expect(cards).toHaveCount(size);
    await expect(p.locator(".suggestions")).toHaveCount(0);
    await expect(cards.filter({ hasText: "判断题" })).toHaveCount(
      n >= 3 ? 2 : 1,
    );
    await expect(cards.filter({ hasText: "代码填空" })).toHaveCount(1);
    const title = await p
      .locator("#lecture-kp" + n + " h2")
      .evaluate((el) => el.lastChild?.textContent);
    const newest = cards.filter({ hasText: title! }).first();
    await expect(newest).toBeVisible();
    for (const card of await cards.all()) {
      const radio = card.locator("input[type=radio]");
      if (await radio.count()) {
        const id = (await radio.first().getAttribute("name"))!;

        const value = correct[id];
        await card.locator('input[value="' + value + '"]').check();
      } else {
        await card.locator(".blank").fill(n <= 2 ? "1" : "002");
      }
      await expect(p.locator(".saving")).toContainText("已保存");
    }
    await button(p, "交卷").click();
    await expect(p.locator(".result")).toContainText(
      "答对 " + size + "/" + size,
    );
    await expect(p.locator(".metric")).toHaveCount(n);
    await expect(p.locator(".bad")).toHaveCount(0);
    await newest.getByText("回看对应讲段").click();
    await expect(p.locator("#lecture-kp" + n + " pre")).toBeInViewport();
    await fits(p);
  });
}

test("原课堂多轮测验、草稿隔离和最后一讲返回", async ({ page: p }) => {
  p.on("dialog", (d) => d.accept());
  await enter(p);
  const original = p.url();
  const click = (label: string) => button(p, label).click();
  await click("开始测验");
  await click("交卷");
  await expect(p.locator(".result")).toContainText("0/3");
  await snap(p, "return-review");
  await click("返回课堂");
  await expect(button(p, "继续讲解")).toBeEnabled();
  await p.reload();
  await p.locator(".suggestions button").first().click();
  await expect(p.locator(".assistant")).toHaveCount(1);
  for (let i = 2; i <= 5; i++) await click("继续讲解");
  await click("开始测验");
  await p.locator(".blank").fill("002");
  await expect(p.locator(".saving")).toContainText("已保存");
  const history = p.getByLabel("测验记录");
  await history.selectOption({ index: 1 });
  await expect(p.locator(".result")).toContainText("0/3");
  await click("关闭记录");
  await expect(p.locator(".blank")).toHaveValue("002");
  await click("交卷");
  await expect(history.locator("option")).toHaveCount(3);
  await click("返回课堂");
  await expect(button(p, "继续讲解")).toBeDisabled();
  await expect(button(p, "开始测验")).toBeEnabled();
  await expect(p).toHaveURL(original);
  await snap(p, "return-lessons");
  await click("结束课堂");
  await expect(p.getByText("返回课程入口")).toBeVisible();
});

test("随堂思考可跳过、重试、查看讲解并跨测验保留", async ({ page: p }) => {
  p.on("dialog", (d) => d.accept());
  await enter(p);
  const first = p.locator("#lecture-kp1 .practice");
  const answer = first.getByLabel("思考题回答");
  const submit = first.getByText("提交回答");
  await expect(submit).toBeDisabled();
  await answer.fill("梨");
  await first.getByText("给我提示").click();
  await expect(first).toContainText("讲师提示");
  await expect(answer).toHaveValue("梨");
  await submit.click();
  await expect(first).toContainText("再检查");
  await answer.fill("print(items[0])");
  await submit.click();
  await expect(first).toContainText("回答正确");
  await expect(first).not.toContainText("讲师讲解");
  await p.reload();
  await expect(first.locator(".practice-turn")).toHaveCount(3);
  await button(p, "继续讲解").click();
  await button(p, "继续讲解").click();
  const third = p.locator("#lecture-kp3 .practice");
  await expect(third).toContainText("classmates");
  await expect(third.locator(".practice-turn")).toHaveCount(0);
  await p.setViewportSize({ width: 375, height: 812 });
  await third.getByText("提交回答").scrollIntoViewIfNeeded();
  await snap(p, "practice-form");
  await third.getByText("查看讲解").click();
  await expect(third).toContainText('print(classmates["001"])');
  await fits(p);
  expect(
    await third
      .locator("pre")
      .evaluate((el) => el.scrollWidth <= el.clientWidth),
  ).toBeTruthy();
  await snap(p, "practice");
  await button(p, "开始测验").click();
  await expect(button(p, "交卷")).toBeEnabled();
  await expect(answer).toHaveCount(0);
  await button(p, "交卷").click();
  await button(p, "返回课堂").click();
  await expect(answer).toBeEnabled();
  await expect(first.locator(".practice-turn")).toHaveCount(3);
  await expect(third).toContainText("讲师讲解");
});

test("超时重试、预置讲义来源和刷新续讲", async ({ page: p }) => {
  await enter(p);
  await p.getByLabel("演示选项").selectOption("timeout");
  await button(p, "继续讲解").click();
  await expect(p.getByText("模型响应超时，正在自动重试…")).toBeVisible();
  const note = p.locator("#lecture-kp2").getByRole("note");
  await expect(note).toContainText("预置讲义");
  await p.reload();
  await expect(note).toContainText("预置讲义");
  await button(p, "继续讲解").click();
  await expect(p.locator("#lecture-kp3 .practice")).toBeVisible();
  await expect(p.getByRole("note")).toHaveCount(1);
});

test("窄屏开测和回顾自动定位，答错与漏答可逐题跳转", async ({ page: p }) => {
  await p.setViewportSize({ width: 390, height: 844 });
  await enter(p);
  await button(p, "继续讲解").click();
  await button(p, "开始测验").click();
  await expect(p.locator(".question").first()).toBeInViewport();
  await p.locator(".question").first().locator("input").first().check();
  await expect(p.locator(".saving")).toContainText("已保存");
  p.once("dialog", (d) => d.accept());
  await button(p, "交卷").click();
  await expect(p.locator(".result")).toBeInViewport();
  await button(p, "第 4 题 · 漏答").click();
  await expect(p.locator("#review-4")).toBeFocused();
  await expect(p.locator("#review-4 .bad")).toBeInViewport();
  await button(p, "第 1 题 · 答错").click();
  await expect(p.locator("#review-1 .bad")).toBeInViewport();
  await fits(p);
});
