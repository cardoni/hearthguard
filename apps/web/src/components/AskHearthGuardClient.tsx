"use client";

import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { AuthenticatedPageGate } from "@/components/AuthGateCard";
import { useAuth } from "@/context/AuthContext";
import { type AskHearthGuardResponse, askHearthGuard } from "@/lib/api";

const SUGGESTED_QUESTIONS = [
  "How was last night?",
  "Was the caregiver here today?",
  "Has activity started this morning?",
  "How has their walking pace been?",
  "Any trip hazards or safety notes?",
  "Anything flagged this week?",
  "Did they eat lunch?",
];

export function AskHearthGuardClient() {
  const { activeHomeId, activeHome, accessToken } = useAuth();
  const [question, setQuestion] = useState("");
  const [history, setHistory] = useState<AskHearthGuardResponse[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const handledQueryRef = useRef<string | null>(null);

  const submitQuestion = useCallback(
    async (text: string) => {
      if (!activeHomeId || !accessToken || !text.trim()) return;
      const trimmed = text.trim();
      setLoading(true);
      setError(null);
      try {
        const res = await askHearthGuard(activeHomeId, trimmed, accessToken);
        setHistory((prev) => [...prev, res]);
        setQuestion("");
      } catch (err: unknown) {
        setError(err instanceof Error ? err.message : "Unable to answer that question right now.");
      } finally {
        setLoading(false);
      }
    },
    [activeHomeId, accessToken]
  );

  // Auto-run if user navigated from the Today quick Ask bar (?q=...)
  useEffect(() => {
    if (!activeHomeId || !accessToken || typeof window === "undefined") return;
    const q = new URLSearchParams(window.location.search).get("q");
    if (q && handledQueryRef.current !== q) {
      handledQueryRef.current = q;
      void submitQuestion(q);
    }
  }, [activeHomeId, accessToken, submitQuestion]);

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    void submitQuestion(question);
  }

  return (
    <AuthenticatedPageGate
      pageTitle="Ask HearthGuard"
      pageDescription="Ask plain-language questions about today, last night, caregiver visits, or safety alerts."
    >
      <section aria-labelledby="ask-page-heading" className="container-narrow">
        <div className="page-header">
          <div>
            <span className="page-eyebrow">Private Zero-Egress Q&amp;A</span>
            <h1 id="ask-page-heading">Ask HearthGuard</h1>
            <p className="page-subtitle">
              Asking about <strong>{activeHome?.display_name}</strong> &bull; Grounded in structured
              room activity, visits, and alerts. Honest about what cameras cannot see.
            </p>
          </div>
        </div>

        <div className="card-elevated">
          <form onSubmit={handleSubmit} className="ask-input-bar">
            <input
              id="ask-question-input"
              type="text"
              className="field-input"
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              placeholder="Ask anything — e.g. Was there any activity last night?"
              disabled={loading}
              aria-label="Your question for HearthGuard"
            />
            <button
              id="ask-submit-btn"
              type="submit"
              className="btn btn-primary btn-pill"
              disabled={loading || !question.trim()}
            >
              {loading ? "Checking..." : "Ask"}
            </button>
          </form>

          <div style={{ marginTop: "0.95rem" }}>
            <div className="small-dim" style={{ marginBottom: "0.45rem" }}>
              Suggested questions
            </div>
            <div className="prompt-chips">
              {SUGGESTED_QUESTIONS.map((q) => (
                <button
                  key={q}
                  type="button"
                  className="prompt-chip"
                  disabled={loading}
                  onClick={() => void submitQuestion(q)}
                >
                  {q}
                </button>
              ))}
            </div>
          </div>
        </div>

        {error && (
          <div className="banner banner-danger" role="alert">
            {error}
          </div>
        )}

        {history.length === 0 ? (
          <div className="card-tint">
            <h2 style={{ marginTop: 0, fontSize: "1.15rem" }}>How Ask HearthGuard works</h2>
            <ul className="clean-list" style={{ fontSize: "0.94rem" }}>
              <li>
                <strong>Instant &amp; private:</strong> Answers routine, overnight, caregiver, and
                safety questions from structured room signals without sending raw video to external
                AI.
              </li>
              <li>
                <strong>Cited moments:</strong> Shows the exact times and rooms behind every answer,
                plus a face-blurred snapshot when relevant.
              </li>
              <li>
                <strong>Honest about rooms without cameras:</strong> If a room has no camera or
                visual room checks are turned off, HearthGuard tells you clearly instead of
                guessing.
              </li>
            </ul>
          </div>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: "1.1rem" }}>
            {history.map((item, idx) => (
              <div
                key={`${item.question}-${idx}`}
                style={{ display: "flex", flexDirection: "column", gap: "0.65rem" }}
              >
                <div className="ask-bubble-user">{item.question}</div>
                <div className="ask-bubble-assistant">
                  <div className="card-header-row" style={{ marginBottom: "0.5rem" }}>
                    <span
                      className={`status-badge ${
                        item.confidence === "limited" ? "status-warn" : "status-ok"
                      }`}
                    >
                      {item.confidence === "limited"
                        ? "Limited camera visibility"
                        : "Grounded in home activity"}
                    </span>
                    <span className="small-dim">Private room signals only</span>
                  </div>

                  <p style={{ margin: "0 0 0.85rem", fontSize: "1.03rem", lineHeight: 1.6 }}>
                    {item.answer}
                  </p>

                  {item.attached_frame_b64 && (
                    <div style={{ marginBottom: "0.85rem" }}>
                      <img
                        className="frame-img"
                        src={`data:image/jpeg;base64,${item.attached_frame_b64}`}
                        alt="Face-blurred snapshot related to answer"
                        style={{ maxHeight: 280, objectFit: "cover" }}
                      />
                      <div className="small-dim" style={{ marginTop: "0.3rem" }}>
                        Face-blurred preview from connected room camera
                      </div>
                    </div>
                  )}

                  {item.cited_moments.length > 0 && (
                    <div style={{ marginBottom: "0.75rem" }}>
                      <div className="small-dim" style={{ marginBottom: "0.4rem" }}>
                        Moments behind this answer
                      </div>
                      <ul className="clean-list">
                        {item.cited_moments.map((m) => (
                          <li key={m.id} style={{ padding: "0.45rem 0", fontSize: "0.9rem" }}>
                            <strong className="tabular-nums">{m.time_label}</strong> &bull;{" "}
                            {m.room_name} &mdash; {m.title}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}

                  <div className="small-dim">{item.coverage_note}</div>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>
    </AuthenticatedPageGate>
  );
}
