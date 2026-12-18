"use client";

import { createContext, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type Dispatch, type ReactNode, type SetStateAction } from "react";
import type { Artifact } from "@/lib/artifacts/parser";
import type { ConversationTree, ActiveGeneration } from "@/lib/chat/types";
import { createConversation } from "@/lib/chat/conversation-tree";
import type { AnswerMode, RagEvidence, RagSearch } from "@/lib/documents-api";
import type { ConversationScrollSnapshot } from "@/components/chat/use-conversation-auto-follow";
import { readPersistedConversations } from "@/lib/persistent-conversations";
import { conversationsApi, type StoredConversation } from "@/lib/conversations-api";
import { useAuth, useOptionalAuth } from "@/lib/auth-context";

type ConversationScrollMemory = Map<string, ConversationScrollSnapshot>;

type SessionState = {
  persistence: {
    ready: boolean;
    migrationAvailable: boolean;
    migrationMessage: string;
    importBrowserHistory: () => Promise<void>;
    persistNow: (assistant: "general" | "document", tree: ConversationTree, options?: { selected?: string[]; draft?: string; status?: StoredConversation["status"]; preferences?: Record<string, unknown>; idempotency_key?: string }) => Promise<void>;
    deleteConversation: (assistant: "general" | "document", id: string) => Promise<void>;
  };
  general: {
    conversations: ConversationTree[];
    setConversations: Dispatch<SetStateAction<ConversationTree[]>>;
    activeId: string | null;
    setActiveId: Dispatch<SetStateAction<string | null>>;
    draft: string;
    setDraft: Dispatch<SetStateAction<string>>;
    generating: boolean;
    setGenerating: Dispatch<SetStateAction<boolean>>;
    editing: { nodeId: string; value: string } | null;
    setEditing: Dispatch<SetStateAction<{ nodeId: string; value: string } | null>>;
    artifact: Artifact | null;
    setArtifact: Dispatch<SetStateAction<Artifact | null>>;
    scrollMemory: ConversationScrollMemory;
    beginGeneration: (value: ActiveGeneration) => boolean;
    finishGeneration: (nodeId: string) => void;
    stopGeneration: () => void;
  };
  document: {
    mode: AnswerMode;
    setMode: Dispatch<SetStateAction<AnswerMode>>;
    scrollMemory: ConversationScrollMemory;
    selected: string[];
    setSelected: Dispatch<SetStateAction<string[]>>;
    strategy: "hybrid" | "semantic" | "keyword";
    setStrategy: Dispatch<SetStateAction<"hybrid" | "semantic" | "keyword">>;
    topK: number;
    setTopK: Dispatch<SetStateAction<number>>;
    sourceFilter: string;
    setSourceFilter: Dispatch<SetStateAction<string>>;
    draft: string;
    setDraft: Dispatch<SetStateAction<string>>;
    tree: ConversationTree | null;
    setTree: Dispatch<SetStateAction<ConversationTree | null>>;
    conversations: ConversationTree[];
    newConversation: () => void;
    selectConversation: (id: string) => void;
    editing: { nodeId: string; value: string } | null;
    setEditing: Dispatch<SetStateAction<{ nodeId: string; value: string } | null>>;
    search: RagSearch | null;
    setSearch: Dispatch<SetStateAction<RagSearch | null>>;
    busy: boolean;
    setBusy: Dispatch<SetStateAction<boolean>>;
    message: string;
    setMessage: Dispatch<SetStateAction<string>>;
    drawer: boolean;
    setDrawer: Dispatch<SetStateAction<boolean>>;
    focusEvidence: RagEvidence | null;
    setFocusEvidence: Dispatch<SetStateAction<RagEvidence | null>>;
    pendingAutoSelect: string[];
    setPendingAutoSelect: Dispatch<SetStateAction<string[]>>;
    beginRequest: (controller: AbortController) => boolean;
    finishRequest: (controller: AbortController) => void;
    stopRequest: () => void;
  };
};

const SessionContext = createContext<SessionState | null>(null);
const IMPORT_STATE_KEY = "documind-conversations-import-state-v1";

function containsConversations(state: ReturnType<typeof readPersistedConversations>): boolean {
  if (!state) return false;
  const hasMessages = [...state.general.items, ...state.document.items].some((conversation) => Object.keys(conversation.nodes).length > 0);
  const hasSelectedSources = Object.values(state.document.selectedByConversation).some((ids) => ids.length > 0);
  return hasMessages || hasSelectedSources || Boolean(state.general.draft.trim() || state.document.draft.trim());
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const user = useOptionalAuth()?.user ?? null;
  const [conversations, setConversations] = useState<ConversationTree[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [generalDraft, setGeneralDraft] = useState("");
  const [generating, setGenerating] = useState(false);
  const [generalEditing, setGeneralEditing] = useState<{ nodeId: string; value: string } | null>(null);
  const [artifact, setArtifact] = useState<Artifact | null>(null);
  const generation = useRef<ActiveGeneration | null>(null);
  const [generalScrollMemory] = useState<ConversationScrollMemory>(() => new Map());

  const [documentMode, setDocumentMode] = useState<AnswerMode>("auto");
  const [strategy, setStrategy] = useState<"hybrid" | "semantic" | "keyword">("hybrid");
  const [topK, setTopK] = useState(4);
  const [sourceFilter, setSourceFilter] = useState("");
  const [documentDraft, setDocumentDraft] = useState("");
  const [documentConversationState, setDocumentConversationState] = useState(() => {
    const first = createConversation();
    return { activeId: first.id, items: [first] };
  });
  const tree = documentConversationState.items.find((conversation) => conversation.id === documentConversationState.activeId) ?? null;
  const boundDocumentConversationId = documentConversationState.activeId;
  const setTree: Dispatch<SetStateAction<ConversationTree | null>> = (action) => {
    setDocumentConversationState((current) => {
      const previous = current.items.find((conversation) => conversation.id === boundDocumentConversationId) ?? null;
      const next = typeof action === "function" ? action(previous) : action;
      if (!next) return current;
      const items = previous
        ? current.items.map((conversation) => conversation.id === boundDocumentConversationId ? next : conversation)
        : [next, ...current.items];
      return { activeId: current.activeId === boundDocumentConversationId || !previous ? next.id : current.activeId, items };
    });
  };
  const createDocumentConversation = () => {
    const conversation = createConversation();
    setDocumentConversationState((current) => ({ activeId: conversation.id, items: [conversation, ...current.items] }));
  };
  const selectDocumentConversation = (id: string) => {
    setDocumentConversationState((current) => current.items.some((conversation) => conversation.id === id) ? { ...current, activeId: id } : current);
  };
  const [selectedByConversation, setSelectedByConversation] = useState<Record<string, string[]>>({});
  const [documentEditing, setDocumentEditing] = useState<{ nodeId: string; value: string } | null>(null);
  const [search, setSearch] = useState<RagSearch | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [drawer, setDrawer] = useState(false);
  const [focusEvidence, setFocusEvidence] = useState<RagEvidence | null>(null);
  const abort = useRef<AbortController | null>(null);
  useEffect(() => () => {
    generation.current?.controller.abort();
    abort.current?.abort();
  }, []);
  const [documentScrollMemory] = useState<ConversationScrollMemory>(() => new Map());
  const [pendingAutoSelectByConversation, setPendingAutoSelectByConversation] = useState<Record<string, string[]>>({});
  const [backendReady, setBackendReady] = useState(false);
  const [migrationAvailable, setMigrationAvailable] = useState(false);
  const [migrationMessage, setMigrationMessage] = useState("");
  const legacyState = useRef<ReturnType<typeof readPersistedConversations>>(null);
  const persistedState = useMemo(() => ({
    general: { items: conversations, activeId, draft: generalDraft },
    document: {
      items: documentConversationState.items,
      activeId: documentConversationState.activeId,
      draft: documentDraft,
      selectedByConversation,
      pendingAutoSelectByConversation,
      mode: documentMode,
      strategy,
      topK,
    },
  }), [conversations, activeId, generalDraft, documentConversationState, documentDraft, selectedByConversation, pendingAutoSelectByConversation, documentMode, strategy, topK]);
  const persistedStateRef = useRef(persistedState);
  useLayoutEffect(() => { persistedStateRef.current = persistedState; }, [persistedState]);

  useEffect(() => {
    let cancelled = false;
    const timer = window.setTimeout(() => {
      let storage: Storage | undefined;
      try { storage = window.localStorage; } catch { storage = undefined; }
      const restored = readPersistedConversations(storage);
      legacyState.current = restored;
      const hasBrowserHistory = containsConversations(restored);
      let browserCopyManaged = false;
      try { browserCopyManaged = storage?.getItem(`${IMPORT_STATE_KEY}:${user?.id ?? "unknown"}`) === "managed"; } catch { /* Preserve import-first behavior if storage is unavailable. */ }
      void Promise.all([conversationsApi.list("general"), conversationsApi.list("document")]).then(([general, document]) => {
        if (cancelled) return;
        const hasLegacy = hasBrowserHistory && !browserCopyManaged;
        const docs = document.items;
        const activeDoc = docs.find((item) => item.id === restored?.document.activeId) ?? docs[0];
        setConversations(general.items.map((item) => item.conversation));
        const activeGeneral = general.items.find((item) => item.id === restored?.general.activeId) ?? general.items[0];
        setActiveId(activeGeneral?.id ?? null);
        setGeneralDraft(activeGeneral?.draft ?? "");
        if (docs.length) setDocumentConversationState({ items: docs.map((item) => item.conversation), activeId: activeDoc?.id ?? null });
        setSelectedByConversation(Object.fromEntries(docs.map((item) => [item.id, item.selected_document_ids])));
        if (activeDoc) {
          setDocumentMode(activeDoc.preferences.mode === "agentic" || activeDoc.preferences.mode === "standard" ? activeDoc.preferences.mode : "auto");
          setStrategy(activeDoc.preferences.strategy === "semantic" || activeDoc.preferences.strategy === "keyword" ? activeDoc.preferences.strategy : "hybrid");
          setTopK(typeof activeDoc.preferences.topK === "number" ? activeDoc.preferences.topK : 4);
          setDocumentDraft(activeDoc.draft);
        }
        setMigrationAvailable(hasLegacy);
        if (hasLegacy) {
          setMigrationMessage("A browser backup exists on this device. Review and explicitly import it only if it belongs to this account; continuing keeps it unassigned.");
          setBackendReady(false);
        } else {
          setMigrationMessage("Conversations are loaded from this account's private local workspace.");
          setBackendReady(true);
        }
      }).catch(() => {
        if (cancelled) return;
        setMigrationAvailable(hasBrowserHistory && !browserCopyManaged);
        setMigrationMessage("The local conversation API is unavailable. Browser history remains preserved; reconnect the backend and refresh before importing or sending.");
      });
    }, 0);
    return () => { cancelled = true; window.clearTimeout(timer); };
  }, [user?.id]);

  const persistNow = async (assistant: "general" | "document", conversation: ConversationTree, options: { selected?: string[]; draft?: string; status?: StoredConversation["status"]; preferences?: Record<string, unknown>; idempotency_key?: string } = {}) => {
    if (!backendReady || migrationAvailable) {
      throw new Error("Conversation storage is not ready. Review or import browser history before saving.");
    }
    await conversationsApi.save(assistant, conversation, { selected_document_ids: options.selected, draft: options.draft, status: options.status, preferences: options.preferences, idempotency_key: options.idempotency_key });
  };
  const deleteConversation = async (assistant: "general" | "document", id: string) => {
    await conversationsApi.remove(assistant, id);
    if (assistant === "general") {
      setConversations((items) => items.filter((item) => item.id !== id));
      setActiveId((current) => current === id ? null : current);
    } else {
      setDocumentConversationState((current) => {
        const items = current.items.filter((item) => item.id !== id);
        return { items, activeId: current.activeId === id ? items[0]?.id ?? null : current.activeId };
      });
      setSelectedByConversation((current) => { const next = { ...current }; delete next[id]; return next; });
    }
  };

  const importBrowserHistory = async () => {
    const legacy = legacyState.current;
    if (!legacy) return;
    try {
      const raw = window.localStorage.getItem("documind-conversations-v1") ?? "";
      let savedAt = "legacy";
      try { savedAt = String((JSON.parse(raw) as { savedAt?: string }).savedAt ?? "legacy"); } catch { /* validation happens in the existing parser */ }
      const result = await conversationsApi.import({ import_key: `browser-${savedAt.replace(/[^a-zA-Z0-9-]/g, "").slice(0, 100) || "legacy"}`, general: legacy.general.items, document: legacy.document.items,
        general_draft: legacy.general.draft, general_active_id: legacy.general.activeId, document_draft: legacy.document.draft,
        document_state: { activeId: legacy.document.activeId, selectedByConversation: legacy.document.selectedByConversation, mode: legacy.document.mode, strategy: legacy.document.strategy, topK: legacy.document.topK } });
      const [general, document] = await Promise.all([conversationsApi.list("general"), conversationsApi.list("document")]);
      setConversations(general.items.map((item) => item.conversation));
      const activeGeneral = general.items.some((item) => item.id === legacy.general.activeId) ? general.items.find((item) => item.id === legacy.general.activeId) : general.items[0];
      setActiveId(activeGeneral?.id ?? null);
      setGeneralDraft(activeGeneral?.draft ?? legacy.general.draft);
      if (document.items.length) setDocumentConversationState({ items: document.items.map((item) => item.conversation), activeId: (document.items.some((item) => item.id === legacy.document.activeId) ? legacy.document.activeId : document.items[0].id) ?? document.items[0].id });
      setSelectedByConversation(Object.fromEntries(document.items.map((item) => [item.id, item.selected_document_ids])));
      try { window.localStorage.setItem(`${IMPORT_STATE_KEY}:${user?.id ?? "unknown"}`, "managed"); } catch { /* The import is committed; the original copy remains available. */ }
      setMigrationMessage(result.already_imported
        ? "Browser history is available in backend storage. The original browser copy is still preserved."
        : `Imported ${result.imported} conversations. The original browser copy is still preserved.`);
      setMigrationAvailable(false);
      setBackendReady(true);
    } catch {
      setMigrationMessage("Import did not complete. Browser history remains unchanged; retry when local storage is available.");
    }
  };

  const backendSnapshotRef = useRef("");
  const backendSaveInFlight = useRef(false);
  const saveLatestBackendSnapshot = useRef<() => void>(() => {});
  useEffect(() => {
    saveLatestBackendSnapshot.current = () => {
      if (!backendReady || migrationAvailable || backendSaveInFlight.current) return;
      const state = persistedStateRef.current;
      const signature = JSON.stringify(state);
      if (signature === backendSnapshotRef.current) return;
      backendSaveInFlight.current = true;
      let saved = false;
      void Promise.all([
        ...state.general.items.map((conversation) => conversationsApi.save("general", conversation, { draft: conversation.id === state.general.activeId ? state.general.draft : "", status: Object.values(conversation.nodes).some((node) => node.state === "streaming") ? "streaming" : "completed" })),
        ...state.document.items.map((conversation) => conversationsApi.save("document", conversation, { selected_document_ids: state.document.selectedByConversation[conversation.id] ?? [], draft: state.document.activeId === conversation.id ? state.document.draft : "", preferences: { mode: state.document.mode, strategy: state.document.strategy, topK: state.document.topK }, status: Object.values(conversation.nodes).some((node) => node.state === "streaming") ? "streaming" : "completed" })),
      ]).then(() => {
        backendSnapshotRef.current = signature;
        saved = true;
      }).catch(() => {
        /* The local recovery snapshot remains available; retry on the next edit/checkpoint. */
      }).finally(() => {
        backendSaveInFlight.current = false;
        if (saved && signature !== JSON.stringify(persistedStateRef.current)) {
          window.setTimeout(() => saveLatestBackendSnapshot.current(), 50);
        }
      });
    };
  }, [backendReady, migrationAvailable]);

  useEffect(() => {
    if (!backendReady || migrationAvailable) return;
    const hasStreamingNode = [...persistedState.general.items, ...persistedState.document.items].some((conversation) =>
      Object.values(conversation.nodes).some((node) => node.state === "streaming"));
    if (hasStreamingNode) return;
    const timer = window.setTimeout(() => saveLatestBackendSnapshot.current(), 160);
    return () => window.clearTimeout(timer);
  }, [backendReady, migrationAvailable, persistedState]);

  useEffect(() => {
    if (!backendReady || migrationAvailable) return;
    const timer = window.setInterval(() => saveLatestBackendSnapshot.current(), 2000);
    return () => window.clearInterval(timer);
  }, [backendReady, migrationAvailable]);
  const documentConversationId = tree?.id;
  const documentSelected = documentConversationId ? selectedByConversation[documentConversationId] ?? [] : [];
  const setDocumentSelected: Dispatch<SetStateAction<string[]>> = (action) => {
    if (!documentConversationId) return;
    setSelectedByConversation((current) => {
      const previous = current[documentConversationId] ?? [];
      const next = typeof action === "function" ? action(previous) : action;
      return next === previous ? current : { ...current, [documentConversationId]: next };
    });
  };
  const pendingAutoSelect = documentConversationId ? pendingAutoSelectByConversation[documentConversationId] ?? [] : [];
  const setPendingAutoSelect: Dispatch<SetStateAction<string[]>> = (action) => {
    if (!documentConversationId) return;
    setPendingAutoSelectByConversation((current) => {
      const previous = current[documentConversationId] ?? [];
      const next = typeof action === "function" ? action(previous) : action;
      return next === previous ? current : { ...current, [documentConversationId]: next };
    });
  };
  const beginGeneration = (value: ActiveGeneration) => {
    if (generation.current) return false;
    generation.current = value;
    return true;
  };
  const finishGeneration = (nodeId: string) => {
    if (generation.current?.nodeId === nodeId) generation.current = null;
  };
  const stopGeneration = () => generation.current?.controller.abort();
  const beginRequest = (controller: AbortController) => {
    if (abort.current) return false;
    abort.current = controller;
    return true;
  };
  const finishRequest = (controller: AbortController) => {
    if (abort.current === controller) abort.current = null;
  };
  const stopRequest = () => abort.current?.abort();

  useEffect(() => {
    const stopOnPageExit = () => {
      generation.current?.controller.abort();
      abort.current?.abort();
    };
    window.addEventListener("beforeunload", stopOnPageExit);
    return () => {
      window.removeEventListener("beforeunload", stopOnPageExit);
      stopOnPageExit();
    };
  }, []);

  return <SessionContext.Provider value={{
    persistence: { ready: backendReady && !migrationAvailable, migrationAvailable, migrationMessage, importBrowserHistory, persistNow, deleteConversation },
    general: {
      conversations, setConversations, activeId, setActiveId, draft: generalDraft, setDraft: setGeneralDraft,
      generating, setGenerating, editing: generalEditing, setEditing: setGeneralEditing, artifact, setArtifact,
      scrollMemory: generalScrollMemory,
      beginGeneration, finishGeneration, stopGeneration,
    },
    document: {
      mode: documentMode, setMode: setDocumentMode,
      scrollMemory: documentScrollMemory,
      selected: documentSelected, setSelected: setDocumentSelected, strategy, setStrategy, topK, setTopK, sourceFilter, setSourceFilter,
      draft: documentDraft, setDraft: setDocumentDraft, tree, setTree, conversations: documentConversationState.items,
      newConversation: createDocumentConversation, selectConversation: selectDocumentConversation,
      editing: documentEditing, setEditing: setDocumentEditing,
      search, setSearch, busy, setBusy, message, setMessage, drawer, setDrawer, focusEvidence, setFocusEvidence,
      pendingAutoSelect, setPendingAutoSelect, beginRequest, finishRequest, stopRequest,
    },
  }}>{children}</SessionContext.Provider>;
}

/** Remount account state atomically when another tab changes the shared cookie identity. */
export function AccountSessionProvider({ children }: { children: ReactNode }) {
  const { user } = useAuth();
  return <SessionProvider key={user?.id ?? "anonymous"}>{children}</SessionProvider>;
}

export function useSessionState(): SessionState {
  const state = useContext(SessionContext);
  if (!state) throw new Error("SessionProvider must wrap the application routes.");
  return state;
}
