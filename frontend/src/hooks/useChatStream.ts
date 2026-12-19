import { useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { authFetch } from "../lib/apiClient";
import { readSSEStream } from "../lib/sse";
import { Citation } from "../types/api";

export type StreamState = "idle" | "rewriting" | "retrieving" | "reranking" | "generating" | "error";

export interface StreamSource {
  n: number;
  document_id: string;
  filename: string;
  page: number;
  chunk_id: string;
  snippet: string;
  score: number;
}

export function useChatStream(conversationId: string | undefined) {
  const queryClient = useQueryClient();
  const [state, setState] = useState<StreamState>("idle");
  const [draft, setDraft] = useState<string>("");
  const [sources, setSources] = useState<StreamSource[]>([]);
  const [citations, setCitations] = useState<Citation[]>([]);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  // Conversation the current/last stream belongs to, so the UI never shows a stream
  // from one conversation inside another.
  const [streamConversationId, setStreamConversationId] = useState<string | null>(null);
  // The question being answered; it is persisted server-side but not refetched until "done"
  const [pendingQuestion, setPendingQuestion] = useState<string | null>(null);

  const abortControllerRef = useRef<AbortController | null>(null);

  const stop = () => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
      abortControllerRef.current = null;
    }
    setState("idle");
  };

  const send = async (
    content: string,
    opts: { mode?: string; docIds?: string[]; conversationId?: string } = {}
  ) => {
    const targetConvId = opts.conversationId || conversationId;
    if (!targetConvId) return;

    // Reset previous stream state
    stop();
    setStreamConversationId(targetConvId);
    setPendingQuestion(content);
    setState("retrieving");
    setDraft("");
    setSources([]);
    setCitations([]);
    setErrorMessage(null);

    const controller = new AbortController();
    abortControllerRef.current = controller;

    const refreshMessages = async () => {
      queryClient.invalidateQueries({ queryKey: ["conversations"] });
      await queryClient.invalidateQueries({ queryKey: ["messages", targetConvId] }).catch(() => undefined);
    };

    let receivedDone = false;
    let receivedError = false;

    try {
      const response = await authFetch(`/conversations/${targetConvId}/messages`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          content,
          mode: opts.mode || "hybrid_rerank",
          doc_ids: opts.docIds && opts.docIds.length > 0 ? opts.docIds : null,
        }),
        signal: controller.signal,
      });

      if (!response.ok) {
        const errorData = await response.json().catch(() => ({}));
        throw new Error(errorData.detail || "Failed to start chat generation");
      }

      let accumulated = "";

      await readSSEStream(
        response,
        (event) => {
          if (controller.signal.aborted) return;
          switch (event.event) {
            case "status":
              if (event.data?.stage) {
                setState(event.data.stage);
              }
              break;
            case "sources":
              if (event.data?.items) {
                setSources(event.data.items);
              }
              break;
            case "token":
              if (event.data?.text) {
                accumulated += event.data.text;
                setDraft(accumulated);
              }
              break;
            case "citations":
              if (event.data?.items) {
                setCitations(event.data.items);
              }
              break;
            case "done":
              receivedDone = true;
              break;
            case "error":
              receivedError = true;
              setState("error");
              setErrorMessage(event.data?.message || "An error occurred during generation");
              break;
          }
        },
        controller.signal
      );

      if (receivedDone) {
        // Swap the streaming bubble for the persisted messages only once they are loaded
        await refreshMessages();
        if (!receivedError && !controller.signal.aborted) setState("idle");
      } else if (!controller.signal.aborted) {
        // Connection closed without a terminal event: don't spin forever
        setState("error");
        setErrorMessage("The connection was interrupted before the answer completed.");
        await refreshMessages();
      }
    } catch (err: any) {
      if (err?.name !== "AbortError") {
        setState("error");
        setErrorMessage(err?.message || "Network error");
      }
      // The question may already be persisted server-side; show what exists
      await refreshMessages();
    } finally {
      if (abortControllerRef.current === controller || abortControllerRef.current === null) {
        setPendingQuestion(null);
      }
      // Only clear the ref if a newer send() hasn't replaced it
      if (abortControllerRef.current === controller) {
        abortControllerRef.current = null;
      }
    }
  };

  return {
    send,
    stop,
    state,
    draft,
    sources,
    citations,
    errorMessage,
    streamConversationId,
    pendingQuestion,
    isStreaming: state !== "idle" && state !== "error",
  };
}
