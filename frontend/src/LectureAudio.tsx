import { useEffect, useRef, useState, type RefObject } from "react";
import { Headphones, Pause, Play, RotateCcw } from "lucide-react";
import { prepareAudio } from "./api";
import type { Message } from "./types";

type State = "idle" | "loading" | "ready" | "playing" | "paused" | "failed";

export function LectureAudio({
  session,
  message,
  currentRef,
}: {
  session: string;
  message: Message;
  currentRef: RefObject<HTMLAudioElement | null>;
}) {
  const audio = useRef<HTMLAudioElement>(null);
  const [rate, setRate] = useState(1);
  const [state, setState] = useState<State>(
    message.audio_status === "failed" ? "failed" : "idle",
  );
  const [error, setError] = useState("");
  const loading = state === "loading";
  const playing = state === "playing";
  const label = {
    idle: "播放讲解",
    loading: "准备中…",
    ready: "点击播放",
    playing: "暂停",
    paused: "继续播放",
    failed: "重试",
  }[state];

  useEffect(() => {
    const player = audio.current!;
    return () => {
      if (currentRef.current === player) currentRef.current = null;
      player.pause();
    };
  }, [currentRef]);

  async function toggle() {
    const player = audio.current!;
    if (playing) {
      player.pause();
      return;
    }
    if (loading) return;
    if (currentRef.current !== player) currentRef.current?.pause();
    currentRef.current = player;
    setError("");
    setState("loading");
    try {
      if (!player.src || state === "failed") {
        const url = await prepareAudio(session, message.id);
        if (currentRef.current !== player) {
          setState("idle");
          return;
        }
        player.src = url;
      }
      player.playbackRate = rate;
      await player.play();
    } catch (e) {
      if (currentRef.current !== player) {
        setState("idle");
      } else if (e instanceof DOMException && e.name === "NotAllowedError") {
        // Some browsers require a second user gesture once synthesis finishes.
        setState("ready");
      } else {
        setError(player.error ? "播放失败" : "语音暂不可用");
        setState("failed");
      }
    }
  }

  return (
    <div className="lecture-audio">
      <audio
        ref={audio}
        preload="none"
        onPlaying={() => setState("playing")}
        onPause={() => setState((s) => (s === "playing" ? "paused" : s))}
        onEnded={() => setState("idle")}
        onError={() => {
          setError("播放失败");
          setState("failed");
        }}
      />
      {error && <span role="status">{error}</span>}
      <button
        disabled={loading}
        onClick={toggle}
        title="只朗读讲师正文，首次播放使用云端语音合成"
      >
        {playing ? (
          <Pause />
        ) : state === "failed" ? (
          <RotateCcw />
        ) : state === "idle" ? (
          <Headphones />
        ) : (
          <Play />
        )}
        {label}
      </button>
      <select
        aria-label="朗读倍速"
        value={rate}
        disabled={loading}
        onChange={(event) => {
          const speed = Number(event.target.value);
          setRate(speed);
          audio.current!.playbackRate = speed;
        }}
      >
        {[0.75, 1, 1.25, 1.5, 2].map((speed) => (
          <option key={speed} value={speed}>
            {speed}×
          </option>
        ))}
      </select>
    </div>
  );
}
