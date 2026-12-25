import { expect, test } from "@playwright/test";

// Live UI, stubbed API. No account, cloud access or real audio needed.
test("AC-12 朗读失败可重试，暂停、倍速和切换讲段不影响正文", async ({
  page,
}) => {
  const lecture = (i: number) => ({
    id: "m" + i,
    role: "lecturer",
    content: "列表下标从零开始。",
    origin: "model",
    segment: i,
    seq: i,
    kp_id: "kp" + i,
    citations: [],
    audio_status: "none",
  });
  const room = {
    session: {
      id: "demo",
      course_title: "演示课堂",
      status: "active",
      display_stage: "等待学生动作",
    },
    progress: {
      next_segment: 3,
      total_segments: 5,
      taught_kps: ["kp1", "kp2"],
      knowledge_points: [1, 2].map((i) => ({
        code: "kp" + i,
        seq: i,
        name: "列表" + i,
      })),
    },
    messages: [
      lecture(1),
      { ...lecture(1), id: "a", role: "assistant" },
      lecture(2),
    ],
    operation: null,
    draft_answers: {},
    quiz: null,
    submission: null,
  };
  const wav = Buffer.alloc(44 + 8000 * 15, 128);
  wav.write("RIFF");
  wav.writeUInt32LE(wav.length - 8, 4);
  wav.write("WAVEfmt ", 8);
  wav.writeUInt32LE(16, 16);
  wav.writeUInt16LE(1, 20);
  wav.writeUInt16LE(1, 22);
  wav.writeUInt32LE(8000, 24);
  wav.writeUInt32LE(8000, 28);
  wav.writeUInt16LE(1, 32);
  wav.writeUInt16LE(8, 34);
  wav.write("data", 36);
  wav.writeUInt32LE(wav.length - 44, 40);
  let posts = 0,
    reads = 0;
  await page.route("**/api/**", async (route) => {
    const req = route.request();
    if (req.url().endsWith("/auth/me"))
      return route.fulfill({ json: { username: "demo" } });
    if (req.url().endsWith("/sessions/demo"))
      return route.fulfill({ json: room });
    if (!req.url().endsWith("/audio")) return route.abort();
    if (req.method() === "POST") {
      posts++;
      if (posts === 1) return route.fulfill({ status: 503, json: {} });
      return route.fulfill({ json: { audio_status: "ready" } });
    }
    if (++reads === 1) return route.fulfill({ status: 404 });
    return route.fulfill({ contentType: "audio/wav", body: wav });
  });
  await page.goto("http://127.0.0.1:5194/sessions/demo");
  const first = page.locator("#lecture-kp1");
  const second = page.locator("#lecture-kp2");
  const button = (name: string) =>
    first.getByRole("button", { name, exact: true });
  await expect(page.locator(".lecture-audio")).toHaveCount(2);
  expect(posts).toBe(0);
  await button("播放讲解").click();
  await expect(first.getByRole("status")).toHaveText("语音暂不可用");
  await expect(first).toContainText("列表下标从零开始。");
  await button("重试").click();
  await expect(first.getByRole("status")).toHaveText("播放失败");
  await page.setViewportSize({ width: 390, height: 844 });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await button("重试").click();
  await button("暂停").click();
  await first.getByLabel("朗读倍速").selectOption("1.5");
  await button("继续播放").click();
  await expect(first.locator("audio")).toHaveJSProperty("playbackRate", 1.5);
  await expect(button("暂停")).toBeVisible();
  expect(posts).toBe(3);
  await second.getByRole("button", { name: "播放讲解" }).click();
  await expect(second.getByRole("button", { name: "暂停" })).toBeVisible();
  await expect(button("继续播放")).toBeVisible();
  await page.reload();
  await expect(button("播放讲解")).toBeVisible();
  expect(posts).toBe(4);
});
