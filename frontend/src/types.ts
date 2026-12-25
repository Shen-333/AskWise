export type Topic = { id: string; code: string; name: string; seq: number };
export type Course = {
  id: string;
  title: string;
  description: string;
  estimated_minutes: number;
  version_no: string;
  knowledge_points: Topic[];
};
export type Role = "lecturer" | "assistant" | "student" | "examiner";
export type Answers = Record<string, string>;
export type RefInfo = {
  number: number;
  chunk_id: string;
  heading_path: string;
};
export type PracticeRequest = {
  request_id: string;
  mode: "answer" | "hint" | "explain";
  text: string;
};
export type Turn = PracticeRequest & { feedback: string };
export type Message = {
  audio_status?: "none" | "pending" | "ready" | "failed";
  thought?: string | null;
  practice?: Turn[];
  id: string;
  role: Role;
  content: string;
  kp_id: string;
  citations: RefInfo[];
  segment?: number;
  seq: number;
  origin: string;
};
export type Question = {
  id: string;
  seq: number;
  type: string;
  stem: string;
  options: { id: string; text: string }[];
  kp_id: string;
  answer?: string;
  explanation?: string;
  chunk_id?: string;
};
export type Quiz = { id: string; origin: string; questions: Question[] };
export type Action =
  "start" | "continue" | "ask" | "quiz" | "submit" | "end" | "resume";
export type Review = {
  quiz: Quiz;
  submission: { score: number; total: number; answers: Answers };
};
export type Room = {
  history?: { quiz_id: string; score: number; total: number }[];
  records?: Record<string, Review>;
  suggestions?: string[];
  session: {
    id: string;
    course_title: string;
    version_id: string;
    version_no?: string;
    display_stage: string;
    status: "active" | "ended";
    updated_at: string;
  };
  operation: null | { id: string; action: Action; status: string };
  messages: Message[];
  progress: {
    next_segment: number;
    total_segments: number;
    taught_kps: string[];
    knowledge_points?: Topic[];
  };
  quiz: Quiz | null;
  submission: null | { score: number; total: number; answers?: Answers };
  draft_answers: Answers;
};
export type StreamEvent =
  | { event: "op_started"; data: { id: string; action: Action } }
  | {
      event: "msg_start" | "snapshot";
      data: { message_id: string; role: Role; text?: string };
    }
  | { event: "msg_delta"; data: { message_id: string; text: string } }
  | {
      event: "msg_end";
      data: {
        message_id: string;
        role: Role;
        citations: RefInfo[];
        kp_id: string;
      };
    }
  | { event: "stage"; data: { stage: string; status: string } }
  | { event: "quiz_ready"; data: Quiz }
  | { event: "notice"; data: { text: string; code: string } }
  | { event: "ping"; data: object };
export const course = "Python 列表与字典入门";
export const titles = [
  "列表的创建与索引",
  "列表的修改",
  "字典的创建与取值",
  "字典的修改",
  "列表与字典的选择",
];
export const heading = (kp: string) => titles[Number(kp.slice(2)) - 1];
