import type { Question, Answers } from "./types";
export function breakdown(
  questions: Question[],
  answers: Answers,
  heading: (code: string) => string,
) {
  const groups = new Map<string, { right: number; total: number }>();
  for (const q of questions) {
    const item = groups.get(q.kp_id) ?? { right: 0, total: 0 };
    item.total++;
    if (answers[q.id]?.trim() === q.answer) item.right++;
    groups.set(q.kp_id, item);
  }
  return [...groups].map(([kp, g]) => (
    <div className="metric" key={kp}>
      <span>{heading(kp)}</span>
      <b>
        {g.right}/{g.total}
      </b>
    </div>
  ));
}
export function display(q: Question, value?: string) {
  if (!value?.trim()) return "漏答";
  return q.type === "true_false"
    ? (q.options.find((o) => o.id === value)?.text ?? value)
    : value;
}
