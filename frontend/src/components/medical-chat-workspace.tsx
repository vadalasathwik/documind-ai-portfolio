"use client";

import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ArrowUp, FileText, MessageSquarePlus, RefreshCw, Square } from "lucide-react";
import { runtimeFetch } from "@/lib/runtime-api";
import { cancelMedicalExecution, MedicalChatStreamError, streamMedicalChat, type MedicalStreamEvent } from "@/lib/medical-chat-api";
import { MEDICAL_QUESTION_MAX_CODEPOINTS, medicalQuestionCodePointLength, normalizeMedicalQuestion } from "@/lib/medical-question";
import type { MedicalDocumentSource } from "@/components/medical-document-viewer";

type RecordItem = { record_id: string; created_at?: string; document_count: number; report_count: number; conversation_count?: number };
type Citation = { citation_id: string; chunk_id: string; document_id: string; filename: string; page_number: number | null; section_heading: string | null; source_label: string };
type Message = { message_id: string; role: "user" | "assistant"; content: string; citations: Citation[] };
type DocumentItem = { document_id: string; record_id: string; original_filename: string; processing_status: string; index_status: string | null; index_progress: number | null; index_error_code: string | null; file_type: string; deletion_state?: string | null };
type Conversation = { conversation_id: string; title: string; updated_at: string };
type QuestionRequestIdentity = {
  requestId: number;
  viewGeneration: number;
  chatInstance: number;
  recordId: string;
  conversationId: string | null;
};
type ActiveExecution = {
  identity: QuestionRequestIdentity;
  executionId: string | null;
  serverConversationId: string | null;
  stage: "preparing" | "running" | "stopping" | "stop_unconfirmed" | "uncertain";
};
type UncertainExecution = { identity: QuestionRequestIdentity; conversationId: string | null; draftAtSubmit: string; question: string };
export type MedicalReadiness = "checking" | "ready" | "backend_unavailable" | "authentication_required"
  | "embedding_model_unavailable" | "vector_database_unavailable" | "feature_disabled";

async function getJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await runtimeFetch(path, init);
  const body = await response.json().catch(() => null) as (T & { detail?: string; error?: { code?: string; message?: string } }) | null;
  if (!response.ok || body === null) {
    const code = body?.error?.code;
    const chatMessages: Record<string, string> = {
      invalid_request: "Enter a Medical question of 1 to 512 characters.",
      invalid_query: "Enter a Medical question of 1 to 512 characters.",
      authentication_required: "Your sign-in session expired. Sign in again to continue.",
      session_expired: "Your sign-in session expired. Sign in again to continue.",
      medical_collection_not_found: "The selected Medical collection is unavailable.",
      medical_document_not_found: "A source document in this collection is unavailable.",
      medical_conversation_not_found: "This conversation is unavailable in the selected collection.",
      empty_collection: "Upload and index a document in this collection before asking a question.",
      collection_selection_required: "Choose one collection. Documents from separate collections are never combined.",
      indexing_not_ready: "Finish indexing every document in this collection before asking.",
      vector_database_unavailable: "Local vector search is unavailable. Check the isolated PostgreSQL service.",
      embedding_model_unavailable: "The local Nomic embedding model is unavailable. Verify Ollama and retry indexing.",
      embedding_provider_unavailable: "The local embedding service is unavailable. Check Ollama, then retry when ready.",
      embedding_timeout: "The local embedding service timed out. Your question is preserved; try again later.",
      embedding_request_failed: "The local embedding service could not process this request. Your question is preserved.",
      invalid_embedding_response: "The local embedding service returned an invalid response. Your question is preserved.",
      embedding_input_too_large: "The selected evidence exceeds the embedding service input limit.",
      invalid_embedding_batch: "The selected evidence exceeds the embedding service batch limit.",
      provider_unavailable: "The local answer model is unavailable. Check Ollama and the configured model.",
      model_unavailable: "The configured local answer model is unavailable. Check Ollama and try again when ready.",
      provider_timeout: "The local answer model timed out. Your question is preserved; you can try again later.",
      execution_timeout: "The Medical answer exceeded its time limit. Your question is preserved.",
      inference_busy: "The local model is busy. Your question is preserved; try again shortly.",
      queue_capacity_exceeded: "Local assistant capacity is full. Your question is preserved; try again shortly.",
      queue_timeout: "Local assistant capacity did not become available in time. Your question is preserved.",
      user_limit_reached: "Your local assistant request limit has been reached.",
      execution_budget_exceeded: "The Medical workflow reached its configured resource limit.",
      execution_conflict: "The Medical conversation changed. Refresh its history before trying again.",
      tool_budget_exceeded: "The Medical workflow reached its configured operation limit.",
      tool_timeout: "A Medical workflow operation timed out. Your question is preserved.",
      tool_cancelled: "A Medical workflow operation was cancelled. No incomplete turn was saved.",
      tool_execution_failed: "A Medical workflow operation could not complete safely.",
      tool_not_allowed: "The requested Medical workflow operation is unavailable.",
      execution_cancelled: "Medical answering was cancelled. No incomplete turn was saved.",
      context_too_large: "The question and document evidence exceed the configured context limit.",
      invalid_provider_response: "The local model returned an invalid or incomplete answer.",
      inference_failed: "The Medical answer could not be completed safely. Your question is preserved.",
      internal_error: "The Medical answer could not be completed safely. Your question is preserved.",
      workflow_incomplete: "The Medical answer could not be completed safely. Your question is preserved.",
    };
    const message = path === "/api/medical/chat" && code
      ? chatMessages[code] ?? "The Medical answer could not be completed safely. Your question is preserved."
      : body?.error?.message ?? (typeof body?.detail === "string" ? body.detail.slice(0, 240) : null)
        ?? "The Medical workspace could not complete this request.";
    throw new Error(message);
  }
  return body;
}

function collectionLabel(item: RecordItem): string {
  const count = item.document_count;
  const date = item.created_at ? new Date(item.created_at).toLocaleDateString() : "date unavailable";
  return count === 1 ? `Collection with 1 document · created ${date}`
    : count > 1 ? `Collection with ${count} documents · created ${date}`
      : item.conversation_count ? `Conversation history · ${item.conversation_count} saved · created ${date}`
        : `Empty collection · created ${date}`;
}

export function MedicalChatWorkspace({ enabled, readiness, onViewSource }: {
  enabled: boolean | null;
  readiness: MedicalReadiness;
  onViewSource: (document: MedicalDocumentSource) => void;
}) {
  const [records, setRecords] = useState<RecordItem[]>([]);
  const [recordId, setRecordId] = useState("");
  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState(false);
  const [viewGeneration, setViewGeneration] = useState(0);
  const [activeQuestionView, setActiveQuestionView] = useState<QuestionRequestIdentity | null>(null);
  const [activeExecution, setActiveExecution] = useState<ActiveExecution | null>(null);
  const [uncertainExecution, setUncertainExecution] = useState<UncertainExecution | null>(null);
  const [executionNotice, setExecutionNotice] = useState("");
  const [indexing, setIndexing] = useState(false);
  const [documentsLoading, setDocumentsLoading] = useState(false);
  const [conversationsLoading, setConversationsLoading] = useState(false);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [error, setError] = useState("");
  const mountedRef = useRef(false);
  const viewGenerationRef = useRef(0);
  const chatInstanceRef = useRef(0);
  const recordIdRef = useRef("");
  const conversationIdRef = useRef<string | null>(null);
  const requestSequenceRef = useRef(0);
  const activeSubmissionRef = useRef<number | null>(null);
  const activeExecutionRef = useRef<ActiveExecution | null>(null);
  const executionControllerRef = useRef<AbortController | null>(null);
  const uncertainExecutionRef = useRef<UncertainExecution | null>(null);
  const recordsRequestRef = useRef(0);
  const documentsRequestRef = useRef(0);
  const conversationsRequestRef = useRef(0);
  const historyRequestRef = useRef(0);
  const indexingRequestRef = useRef<number | null>(null);
  const questionDraftRef = useRef(question);
  const normalizedQuestion = normalizeMedicalQuestion(question);
  const questionLength = medicalQuestionCodePointLength(question);
  const questionTooLong = questionLength > MEDICAL_QUESTION_MAX_CODEPOINTS;
  const questionIsBlank = question.length > 0 && normalizedQuestion.length === 0;
  const questionInvalid = questionTooLong || questionIsBlank;
  const needsIndex = useMemo(() => documents.filter((item) => item.processing_status === "ready"
    && !["ready", "queued", "indexing"].includes(item.index_status ?? "")), [documents]);
  const indexInProgress = documents.some((item) => ["queued", "indexing"].includes(item.index_status ?? ""));
  const allReady = readiness === "ready" && documents.length > 0
    && documents.every((item) => item.processing_status === "ready" && item.index_status === "ready");

  const updateQuestion = (value: string) => {
    questionDraftRef.current = value;
    setQuestion(value);
  };

  const isCurrentQuestionView = (identity: QuestionRequestIdentity) => mountedRef.current
    && viewGenerationRef.current === identity.viewGeneration
    && chatInstanceRef.current === identity.chatInstance
    && recordIdRef.current === identity.recordId
    && conversationIdRef.current === identity.conversationId;

  const selectRecord = (selected: string) => {
    viewGenerationRef.current += 1;
    setViewGeneration(viewGenerationRef.current);
    chatInstanceRef.current += 1;
    recordIdRef.current = selected;
    conversationIdRef.current = null;
    historyRequestRef.current += 1;
    setRecordId(selected);
    setConversationId(null);
    setDocuments([]);
    setConversations([]);
    setMessages([]);
    setError("");
    setHistoryLoading(false);
    setDocumentsLoading(Boolean(selected));
    setConversationsLoading(Boolean(selected));
  };

  const startNewChat = () => {
    viewGenerationRef.current += 1;
    setViewGeneration(viewGenerationRef.current);
    chatInstanceRef.current += 1;
    conversationIdRef.current = null;
    historyRequestRef.current += 1;
    setConversationId(null);
    setMessages([]);
    setError("");
    setHistoryLoading(false);
  };

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      const execution = activeExecutionRef.current;
      if (execution?.executionId) void cancelMedicalExecution(execution.executionId).catch(() => undefined);
      executionControllerRef.current?.abort();
      executionControllerRef.current = null;
      viewGenerationRef.current += 1;
      chatInstanceRef.current += 1;
      recordsRequestRef.current += 1;
      documentsRequestRef.current += 1;
      conversationsRequestRef.current += 1;
      historyRequestRef.current += 1;
      indexingRequestRef.current = null;
    };
  }, []);

  const refreshDocuments = useCallback(async (selected: string) => {
    if (!mountedRef.current || !selected || selected !== recordIdRef.current) return;
    const requestId = ++documentsRequestRef.current;
    setDocumentsLoading(true);
    try {
      const result = await getJson<{ documents: DocumentItem[] }>(`/api/medical/documents/workspace?record_id=${encodeURIComponent(selected)}`, { cache: "no-store" });
      if (mountedRef.current && documentsRequestRef.current === requestId && recordIdRef.current === selected) {
        setDocuments(result.documents);
      }
    } catch (cause) {
      if (mountedRef.current && documentsRequestRef.current === requestId && recordIdRef.current === selected) {
        setError(cause instanceof Error ? cause.message : "Document status could not be loaded.");
      }
    } finally {
      if (mountedRef.current && documentsRequestRef.current === requestId && recordIdRef.current === selected) {
        setDocumentsLoading(false);
      }
    }
  }, []);

  const refreshConversations = useCallback(async (selected: string) => {
    if (!mountedRef.current || !selected || selected !== recordIdRef.current) return;
    const requestId = ++conversationsRequestRef.current;
    setConversationsLoading(true);
    try {
      const result = await getJson<{ conversations: Conversation[] }>(`/api/medical/chat/conversations?record_id=${encodeURIComponent(selected)}`, { cache: "no-store" });
      if (mountedRef.current && conversationsRequestRef.current === requestId && recordIdRef.current === selected) {
        setConversations(result.conversations);
      }
    } catch (cause) {
      if (mountedRef.current && conversationsRequestRef.current === requestId && recordIdRef.current === selected) {
        setError(cause instanceof Error ? cause.message : "Conversation history could not be loaded.");
      }
    } finally {
      if (mountedRef.current && conversationsRequestRef.current === requestId && recordIdRef.current === selected) {
        setConversationsLoading(false);
      }
    }
  }, []);

  const loadConversationHistory = useCallback(async (selectedRecord: string, selectedConversation: string, generation: number) => {
    const requestId = ++historyRequestRef.current;
    setHistoryLoading(true);
    try {
      const result = await getJson<{ messages: Message[] }>(`/api/medical/chat/conversations/${encodeURIComponent(selectedConversation)}?record_id=${encodeURIComponent(selectedRecord)}`, { cache: "no-store" });
      if (mountedRef.current && historyRequestRef.current === requestId && viewGenerationRef.current === generation
        && recordIdRef.current === selectedRecord && conversationIdRef.current === selectedConversation) {
        setMessages(result.messages);
        setError("");
      }
    } catch (cause) {
      if (mountedRef.current && historyRequestRef.current === requestId && viewGenerationRef.current === generation
        && recordIdRef.current === selectedRecord && conversationIdRef.current === selectedConversation) {
        setError(cause instanceof Error ? cause.message : "This conversation could not be opened.");
      }
    } finally {
      if (mountedRef.current && historyRequestRef.current === requestId && viewGenerationRef.current === generation
        && recordIdRef.current === selectedRecord && conversationIdRef.current === selectedConversation) {
        setHistoryLoading(false);
      }
    }
  }, []);

  const refresh = useCallback(async () => {
    if (!mountedRef.current) return;
    const requestId = ++recordsRequestRef.current;
    try {
      const result = await getJson<{ records: RecordItem[] }>("/api/medical/laboratory/records", { cache: "no-store" });
      if (!mountedRef.current || recordsRequestRef.current !== requestId) return;
      setRecords(result.records);
      const availableForChat = result.records.filter((item) => item.document_count > 0 || (item.conversation_count ?? 0) > 0);
      const current = recordIdRef.current;
      const selected = current && result.records.some((item) => item.record_id === current)
        ? current : availableForChat.length === 1 ? availableForChat[0].record_id : "";
      if (selected !== current) selectRecord(selected);
    } catch (cause) {
      if (mountedRef.current && recordsRequestRef.current === requestId) {
        setError(cause instanceof Error ? cause.message : "The document collections could not be loaded.");
      }
    }
  }, []);

  useEffect(() => {
    if (!enabled) return;
    const timer = window.setTimeout(() => void refresh(), 0);
    return () => window.clearTimeout(timer);
  }, [enabled, refresh]);
  useEffect(() => {
    if (!recordId || recordId !== recordIdRef.current) return;
    const timer = window.setTimeout(() => {
      void refreshDocuments(recordId);
      void refreshConversations(recordId);
    }, 0);
    return () => window.clearTimeout(timer);
  }, [recordId, refreshDocuments, refreshConversations]);
  useEffect(() => {
    if (!recordId || !documents.some((item) => ["queued", "processing"].includes(item.processing_status)
      || ["queued", "indexing"].includes(item.index_status ?? ""))) return;
    const timer = window.setInterval(() => void refreshDocuments(recordId), 1200);
    return () => window.clearInterval(timer);
  }, [recordId, documents, refreshDocuments]);
  useEffect(() => {
    const changed = () => {
      if (recordId) void refreshDocuments(recordId);
    };
    window.addEventListener("documind:medical-documents-changed", changed);
    return () => window.removeEventListener("documind:medical-documents-changed", changed);
  }, [recordId, refreshDocuments]);

  const openConversation = (id: string) => {
    if (!recordId) return;
    viewGenerationRef.current += 1;
    setViewGeneration(viewGenerationRef.current);
    chatInstanceRef.current += 1;
    conversationIdRef.current = id;
    setConversationId(id);
    setMessages([]);
    setError("");
    void loadConversationHistory(recordId, id, viewGenerationRef.current);
  };

  const prepareDocuments = async () => {
    if (!recordId || indexingRequestRef.current !== null) return;
    const requestId = ++requestSequenceRef.current;
    const selectedRecord = recordId;
    const generation = viewGenerationRef.current;
    indexingRequestRef.current = requestId;
    setIndexing(true); setError("");
    try {
      for (const document of needsIndex) {
        await getJson(`/api/medical/documents/${encodeURIComponent(document.document_id)}/index`, { method: "POST" });
      }
      if (mountedRef.current && recordIdRef.current === selectedRecord) await refreshDocuments(selectedRecord);
    } catch (cause) {
      if (mountedRef.current && viewGenerationRef.current === generation && recordIdRef.current === selectedRecord) {
        setError(cause instanceof Error ? cause.message : "Document preparation could not be started.");
      }
    } finally {
      if (mountedRef.current && indexingRequestRef.current === requestId) {
        indexingRequestRef.current = null;
        setIndexing(false);
      }
    }
  };

  const updateExecution = (value: ActiveExecution | null) => {
    activeExecutionRef.current = value;
    if (mountedRef.current) setActiveExecution(value);
  };

  const reconcileUncertain = async (pending: UncertainExecution): Promise<void> => {
    const result = await getJson<{ conversations: Conversation[] }>(
      `/api/medical/chat/conversations?record_id=${encodeURIComponent(pending.identity.recordId)}`, { cache: "no-store" },
    );
    if (mountedRef.current && viewGenerationRef.current === pending.identity.viewGeneration
      && recordIdRef.current === pending.identity.recordId) setConversations(result.conversations);
    // A conversation can predate this request, so its existence cannot prove that this turn persisted.
    if (!pending.conversationId || !result.conversations.some((item) => item.conversation_id === pending.conversationId)) return;
    const history = await getJson<{ messages: Message[] }>(
      `/api/medical/chat/conversations/${encodeURIComponent(pending.conversationId)}?record_id=${encodeURIComponent(pending.identity.recordId)}`,
      { cache: "no-store" },
    );
    // Only refresh the same already-open conversation. Never infer a new-chat destination,
    // clear the draft, or treat question text/history contents as execution identity.
    if (pending.identity.conversationId === pending.conversationId && isCurrentQuestionView(pending.identity)) {
      setMessages(history.messages);
    }
  };

  const retryHistoryReconciliation = async () => {
    const pending = uncertainExecutionRef.current;
    if (!pending) return;
    setExecutionNotice("Refreshing authorized history. History cannot confirm whether this specific answer was saved.");
    try {
      await reconcileUncertain(pending);
      setExecutionNotice("Authorized history was refreshed, but it cannot identify this request's persistence. The outcome remains uncertain; your question is preserved. Retrying may duplicate an answer that already completed.");
    } catch {
      setExecutionNotice("History could not be refreshed. The outcome remains uncertain and your question is preserved. Retry history check before making an explicit retry decision.");
    }
  };

  const allowUncertainRetry = () => {
    const pending = uncertainExecutionRef.current;
    if (!pending) return;
    if (recordIdRef.current !== pending.identity.recordId || conversationIdRef.current !== pending.identity.conversationId) {
      setExecutionNotice("Return to the original collection and conversation before enabling a retry. No request was sent.");
      return;
    }
    uncertainExecutionRef.current = null;
    setUncertainExecution(null);
    activeSubmissionRef.current = null;
    setActiveQuestionView(null);
    updateExecution(null);
    setBusy(false);
    setExecutionNotice("Retry enabled by your choice. No request was sent; review the preserved question and press Send. A retry may duplicate an answer that already completed.");
  };

  const stopMedicalExecution = async () => {
    const active = activeExecutionRef.current;
    if (!active?.executionId || active.stage === "stopping") return;
    updateExecution({ ...active, stage: "stopping" });
    setExecutionNotice("Stop request sent. Waiting for the Medical execution to confirm whether it stopped or completed.");
    try {
      await cancelMedicalExecution(active.executionId);
      if (activeSubmissionRef.current === active.identity.requestId) {
        const latest = activeExecutionRef.current;
        if (latest?.identity.requestId === active.identity.requestId) updateExecution({ ...latest, stage: "stopping" });
      }
    } catch (cause) {
      const latest = activeExecutionRef.current;
      if (latest?.identity.requestId === active.identity.requestId) updateExecution({ ...latest, stage: "stop_unconfirmed" });
      setExecutionNotice(cause instanceof Error
        ? `${cause.message} The answer stream is still being checked.`
        : "The stop request could not be confirmed. The answer stream is still being checked.");
    }
  };

  const ask = async (event: FormEvent) => {
    event.preventDefault();
    const text = normalizedQuestion;
    if (!text || questionTooLong || !recordId || !allReady || activeSubmissionRef.current !== null || uncertainExecutionRef.current !== null) return;
    const identity: QuestionRequestIdentity = {
      requestId: ++requestSequenceRef.current,
      viewGeneration: viewGenerationRef.current,
      chatInstance: chatInstanceRef.current,
      recordId,
      conversationId: conversationIdRef.current,
    };
    const draftAtSubmit = questionDraftRef.current;
    activeSubmissionRef.current = identity.requestId;
    setActiveQuestionView(identity);
    setBusy(true); setError(""); setExecutionNotice("");
    const initialExecution: ActiveExecution = { identity, executionId: null, serverConversationId: identity.conversationId, stage: "preparing" };
    updateExecution(initialExecution);
    const controller = new AbortController();
    executionControllerRef.current = controller;
    let releaseSubmission = true;
    try {
      const result = await streamMedicalChat({ question: text, record_id: identity.recordId, conversation_id: identity.conversationId }, controller.signal, (streamEvent: MedicalStreamEvent) => {
        if (streamEvent.type !== "started" || activeSubmissionRef.current !== identity.requestId) return;
        const latest = activeExecutionRef.current;
        if (!latest || latest.identity.requestId !== identity.requestId) return;
        updateExecution({ ...latest, executionId: streamEvent.request_id,
          serverConversationId: streamEvent.conversation_id, stage: "running" });
      });
      if (result.type === "cancelled" && activeExecutionRef.current?.executionId === result.request_id) {
        if (isCurrentQuestionView(identity)) setExecutionNotice("Stopped. No incomplete Medical conversation turn was saved; your question remains in the composer.");
        else setExecutionNotice("The question for the earlier collection was stopped. No incomplete turn was saved.");
      } else if (result.type === "completed" && activeExecutionRef.current?.executionId === result.request_id
        && result.record_id === identity.recordId
        && result.conversation_id === activeExecutionRef.current.serverConversationId
        && (identity.conversationId === null || result.conversation_id === identity.conversationId)) {
        if (["stopping", "stop_unconfirmed"].includes(activeExecutionRef.current.stage)) {
          setExecutionNotice("The answer completed before the stop request took effect. The saved answer is shown below.");
        }
        if (isCurrentQuestionView(identity)) {
          conversationIdRef.current = result.conversation_id;
          setConversationId(result.conversation_id);
          setMessages((current) => [...current,
            { message_id: `user-${identity.requestId}`, role: "user", content: text, citations: [] },
            { message_id: `assistant-${identity.requestId}`, role: "assistant", content: result.answer.answer, citations: result.answer.citations ?? [] },
          ]);
          if (questionDraftRef.current === draftAtSubmit) updateQuestion("");
        }
        if (mountedRef.current && recordIdRef.current === identity.recordId) {
          void refreshConversations(identity.recordId);
          if (!isCurrentQuestionView(identity) && identity.conversationId
            && conversationIdRef.current === identity.conversationId) {
            void loadConversationHistory(identity.recordId, identity.conversationId, viewGenerationRef.current);
          }
        }
      } else {
        throw new MedicalChatStreamError("The answer stream ended without a matching execution confirmation. Checking saved conversation history…", true, "execution_mismatch");
      }
    } catch (cause) {
      const isUncertain = cause instanceof MedicalChatStreamError && cause.uncertain;
      if (isUncertain) {
        const pending: UncertainExecution = {
          identity,
          conversationId: activeExecutionRef.current?.serverConversationId ?? identity.conversationId,
          draftAtSubmit,
          question: text,
        };
        try {
          await reconcileUncertain(pending);
        } catch {
          // A failed history refresh does not make the execution outcome more certain.
        }
        releaseSubmission = false;
        uncertainExecutionRef.current = pending;
        setUncertainExecution(pending);
        updateExecution({ ...(activeExecutionRef.current ?? initialExecution), stage: "uncertain" });
        setExecutionNotice("The answer outcome remains uncertain. Your question is preserved; history cannot prove whether this request saved. Check history, then explicitly enable a retry if you accept possible duplication.");
      } else if (isCurrentQuestionView(identity)) {
        setError(cause instanceof Error ? cause.message : "The answer could not be completed.");
      }
      if (mountedRef.current && recordIdRef.current === identity.recordId) void refreshConversations(identity.recordId);
    } finally {
      if (executionControllerRef.current === controller) executionControllerRef.current = null;
      if (releaseSubmission && activeSubmissionRef.current === identity.requestId) {
        activeSubmissionRef.current = null;
        setActiveQuestionView(null);
        updateExecution(null);
        if (mountedRef.current) setBusy(false);
      }
    }
  };

  const indexed = documents.filter((item) => item.index_status === "ready").length;
  const chatRecords = records.filter((item) => item.document_count > 0 || (item.conversation_count ?? 0) > 0);
  const questionIsForOtherView = busy && activeQuestionView !== null
    && activeQuestionView.viewGeneration !== viewGeneration;
  const readinessMessages: Record<MedicalReadiness, string> = {
    checking: "Checking local search and document-answering readiness…",
    ready: "Local document search is available.",
    backend_unavailable: "The DocuMind backend is not responding. Check that the local backend is running, then refresh this page.",
    authentication_required: "Your sign-in session has expired. Sign in again to access your document collection.",
    embedding_model_unavailable: "The local Nomic embedding model is unavailable. Start Ollama and verify nomic-embed-text is installed before retrying indexing.",
    vector_database_unavailable: "The local vector database is unavailable. Check the isolated PostgreSQL service before retrying indexing.",
    feature_disabled: "Document questions are available only in the isolated synthetic development runtime.",
  };
  if (enabled !== true) return <section className="medical-chat-panel"><h2>Ask AI</h2><p role="status">{enabled === false
    ? readinessMessages.feature_disabled
    : readinessMessages[readiness]}</p></section>;
  return <section className="medical-chat-panel" aria-labelledby="medical-chat-heading">
    <header className="medical-chat-heading"><div><span>DOCUMENT-GROUNDED QUESTIONS</span><h2 id="medical-chat-heading">Ask about your reports</h2><p>Answers use one separate document collection at a time and link back to the original source.</p></div>
      {recordId && <button type="button" onClick={startNewChat}><MessageSquarePlus size={15} /> New chat</button>}
    </header>
    {readiness !== "ready" && <p className="medical-chat-readiness" role="status">{readinessMessages[readiness]}</p>}
    {records.length > 0 && <div className="medical-chat-records" aria-label="Choose a document collection">
      {chatRecords.length > 1 && <p>Choose one collection. Documents from separate collections are never mixed.</p>}
      {chatRecords.length > 1 && chatRecords.map((item) => <button type="button" key={item.record_id} aria-current={recordId === item.record_id ? "true" : undefined} className={recordId === item.record_id ? "selected" : ""} onClick={() => selectRecord(item.record_id)}>{collectionLabel(item)}</button>)}
    </div>}
    {records.length > 0 && records.every((item) => item.document_count === 0) && <div className="medical-chat-empty"><FileText size={18} /><strong>Upload a document to begin</strong><p>Once its text is extracted and indexed, you can ask a question and open the cited source.</p>{records.some((item) => (item.conversation_count ?? 0) > 0) && <p>Saved conversations remain available. Deleted sources are excluded from new answers and their citations are unavailable.</p>}</div>}
    {!!documents.length && <div className="medical-chat-index-status" role="status">
      {allReady ? `${documents.length} ${documents.length === 1 ? "document is" : "documents are"} ready for questions.`
        : indexInProgress ? `${indexed} of ${documents.length} documents ready. Indexing is in progress.`
          : needsIndex.length ? `${indexed} of ${documents.length} documents ready. Some documents are awaiting indexing.`
            : `${indexed} of ${documents.length} documents ready for questions.`}
      {needsIndex.length > 0 && readiness === "ready" && <button type="button" disabled={indexing || busy} onClick={() => void prepareDocuments()}>
        {indexing ? <><RefreshCw size={14} className="spin" /> Preparing…</> : documents.some((item) => item.index_status === "failed") ? "Retry indexing" : "Prepare documents for questions"}</button>}
      {indexInProgress && <span>Preparing document text and local search vectors…</span>}
      {documents.some((item) => item.index_status === "failed") && <span>Indexing failed for one or more documents. Retry when local search is available.</span>}
      {documents.some((item) => item.processing_status === "failed") && <span>Extraction failed for one or more documents. Recheck the original text-layer file before indexing.</span>}
    </div>}
    {documentsLoading && <p className="medical-chat-readiness" role="status">Loading collection documents…</p>}
    {conversationsLoading && <p className="medical-chat-readiness" role="status">Loading conversation history…</p>}
    {!!conversations.length && <nav className="medical-chat-history" aria-label="Conversation history"><strong>Previous conversations</strong>{conversations.map((item) => <button type="button" key={item.conversation_id} aria-current={conversationId === item.conversation_id} onClick={() => void openConversation(item.conversation_id)}>{item.title}</button>)}</nav>}
    {historyLoading && <p className="medical-chat-readiness" role="status">Loading conversation…</p>}
    {busy && activeExecution && <div className="medical-chat-readiness" role="status">
      <span>{activeExecution.stage === "preparing" ? "Preparing the selected Medical collection…"
        : activeExecution.stage === "stopping" ? "Stop requested; waiting for a confirmed stopped or completed outcome…"
          : activeExecution.stage === "stop_unconfirmed" ? "Stop is not confirmed. The original answer stream is still being monitored…"
            : activeExecution.stage === "uncertain" ? "The answer outcome is uncertain. Check conversation history before retrying."
              : questionIsForOtherView ? "A question is still processing for its original collection. Switching views does not cancel it or move its answer here."
                : "Generating an answer from the selected collection…"}</span>
      {activeExecution.executionId && activeExecution.stage !== "uncertain" && <small>Execution is associated with the original selected collection.</small>}
      {activeExecution.executionId && ["running", "stop_unconfirmed"].includes(activeExecution.stage)
        && <button type="button" onClick={() => void stopMedicalExecution()}><Square size={13} /> Stop</button>}
    </div>}
    {uncertainExecution && <div className="medical-chat-uncertain-actions">
      <button type="button" onClick={() => void retryHistoryReconciliation()}>Refresh conversation history</button>
      <button type="button" onClick={allowUncertainRetry}
        disabled={recordId !== uncertainExecution.identity.recordId || conversationId !== uncertainExecution.identity.conversationId}>
        Enable retry (may duplicate an answer)
      </button>
    </div>}
    {executionNotice && <p className="medical-chat-readiness" role="status">{executionNotice}</p>}
    <div className="medical-chat-thread" aria-live="polite">
      {!messages.length && <div className="medical-chat-empty"><MessageSquarePlus size={18} /><strong>Ask a question in everyday language</strong>
        <div className="medical-chat-suggestions" aria-label="Suggested questions">
          {["Summarize the main findings in my reports.", "What does my blood test say about sodium?", "What information is missing from these documents?"].map((suggestion) =>
            <button type="button" key={suggestion} disabled={!allReady || busy} onClick={() => updateQuestion(suggestion)}>{suggestion}</button>)}
        </div>
      </div>}
      {messages.map((message) => <article className={`medical-chat-message ${message.role}`} key={message.message_id}>
        <span>{message.role === "user" ? "You" : "DocuMind · based on your documents"}</span><p>{message.content}</p>
        {!!message.citations.length && <div className="medical-chat-citations" aria-label={`${message.citations.length} sources used`}>{message.citations.map((citation) => {
          const source = documents.find((item) => item.document_id === citation.document_id && item.record_id === recordId && item.deletion_state !== "pending");
          return source ? <button type="button" key={`${message.message_id}-${citation.citation_id}`} onClick={() => onViewSource({ document_id: citation.document_id, original_filename: citation.filename, file_type: source.file_type, page_number: citation.page_number })}><FileText size={13} />{citation.citation_id} · {citation.filename}{citation.page_number ? ` · page ${citation.page_number}` : ""}</button>
            : <span key={`${message.message_id}-${citation.citation_id}`} className="medical-chat-citation-unavailable"><FileText size={13} />{citation.citation_id} · {citation.filename} · source no longer available</span>;
        })}</div>}
      </article>)}
    </div>
    {error && <p className="medical-feedback" role="alert">{error}</p>}
    <form className="medical-chat-composer" onSubmit={(event) => void ask(event)}>
      <label className="sr-only" htmlFor="medical-question">Ask about your medical documents</label>
      <textarea id="medical-question" value={question} onChange={(event) => updateQuestion(event.target.value)} placeholder={allReady ? "Ask a question about your documents…" : "Prepare your documents before asking…"} rows={2} disabled={!allReady} aria-invalid={questionInvalid} aria-describedby="medical-question-count medical-question-validation" onKeyDown={(event) => { if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); event.currentTarget.form?.requestSubmit(); } }} />
      <button type="submit" aria-label="Send question" disabled={!allReady || busy || !normalizedQuestion || questionTooLong}>{busy ? "Thinking…" : <ArrowUp size={17} />}</button>
      <small id="medical-question-count" aria-live="polite">{questionLength} / {MEDICAL_QUESTION_MAX_CODEPOINTS} characters</small>
      <small id="medical-question-validation" role={questionInvalid ? "status" : undefined}>{questionTooLong
        ? `Shorten your question to ${MEDICAL_QUESTION_MAX_CODEPOINTS} characters or fewer. It has not been truncated.`
        : questionIsBlank ? "Enter a question containing at least one non-whitespace character." : ""}</small>
      <small>Informational only · not a diagnosis or treatment recommendation. Citations show source location, not clinical validation.</small>
    </form>
  </section>;
}
