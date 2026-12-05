"use client";

import "./chat.css";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import Navbar from "../../components/Navbar";
import ChatHeader from "../../components/chat/ChatHeader";
import Composer from "../../components/chat/Composer";
import ConversationSidebar from "../../components/chat/ConversationSidebar";
import MessageList from "../../components/chat/MessageList";
import SessionSourcesPanel from "../../components/chat/SessionSourcesPanel";
import SolutionLanguagePicker from "../../components/chat/SolutionLanguagePicker";
import { useChatRun } from "../../hooks/useChatRun";
import { getToken } from "../../lib/auth";
import { restoreConversationContext } from "../../lib/chat-context";
import { updateAssistantMessage } from "../../lib/chat-run-state";
import {
  ChatSubmitGate,
  ConversationSelection,
  createDraftConversation,
  deriveConversationTitle,
  mergeMessagePage,
  parseChatLaunch,
  sortConversations,
  sortMessages,
} from "../../lib/chat-state";
import {
  emptySources,
  type ChatMessage,
  type ChatMode,
  type Citation,
  type Conversation,
  type ProblemSummary,
  type RetrievalSummary,
  type SessionFile,
  type SessionSources,
  type SolutionLanguage,
} from "../../lib/chat/types";
import { apiFetch, reportError } from "../../lib/errors";

const API = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000/api/v1";
type MessagePage = { items: ChatMessage[]; has_more: boolean; next_before: number | null };

export default function ChatPage() {
  const [token, setToken] = useState("");
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [conversationsLoaded, setConversationsLoaded] = useState(false);
  const [active, setActive] = useState<Conversation | null>(null);
  const [draft, setDraft] = useState(createDraftConversation());
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<ChatMode>("normal");
  const [solutionLanguage, setSolutionLanguage] = useState<SolutionLanguage | null>(null);
  const [languageOpen, setLanguageOpen] = useState(false);
  const [selectedProblem, setSelectedProblem] = useState<ProblemSummary | null>(null);
  const [activeChatName, setActiveChatName] = useState("");
  const [activeChatToolCapability, setActiveChatToolCapability] = useState("unknown");
  const [chatConfigLoaded, setChatConfigLoaded] = useState(false);
  const [sources, setSources] = useState<SessionSources>(emptySources());
  const [sourcesLoading, setSourcesLoading] = useState(false);
  const [citations, setCitations] = useState<Citation[]>([]);
  const [citationLoading, setCitationLoading] = useState(false);
  const [retrieval, setRetrieval] = useState<RetrievalSummary | null>(null);
  const [uploading, setUploading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [hasMore, setHasMore] = useState(false);
  const [nextBefore, setNextBefore] = useState<number | null>(null);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [sourcesOpen, setSourcesOpen] = useState(false);
  const selectionRef = useRef(new ConversationSelection());
  const submitGateRef = useRef(new ChatSubmitGate());
  const pendingSendRef = useRef(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  const auth = useCallback(() => ({ Authorization: `Bearer ${token}` }), [token]);

  const loadChatConfig = useCallback(async () => {
    const access = getToken();
    if (!access) return;
    try {
      const response = await apiFetch(`${API}/model-configs?kind=chat`, { headers: { Authorization: `Bearer ${access}` }, cache: "no-store" });
      const rows = await response.json();
      const enabled = Array.isArray(rows) ? rows.find((item: { enabled?: boolean }) => item.enabled) : null;
      setActiveChatName(enabled?.name || "");
      setActiveChatToolCapability(enabled?.tool_capability || "unknown");
      setChatConfigLoaded(true);
    } catch {
      // A failed refresh keeps the previous banner state; sending re-checks on the server.
    }
  }, []);

  useEffect(() => {
    const refresh = () => { if (document.visibilityState === "visible" && getToken()) loadChatConfig(); };
    document.addEventListener("visibilitychange", refresh);
    window.addEventListener("focus", refresh);
    return () => { document.removeEventListener("visibilitychange", refresh); window.removeEventListener("focus", refresh); };
  }, [loadChatConfig]);

  const loadMessagePage = useCallback(async (conversationId: string, before?: number): Promise<MessagePage> => {
    const suffix = before ? `&before=${encodeURIComponent(before)}` : "";
    const response = await apiFetch(`${API}/conversations/${conversationId}/messages?limit=30${suffix}`, { headers: auth() });
    return response.json();
  }, [auth]);

  const loadSources = useCallback(async (conversationId: string) => {
    setSourcesLoading(true);
    try {
      const response = await apiFetch(`${API}/conversations/${conversationId}/sources`, { headers: auth() });
      const data = await response.json();
      if (selectionRef.current.currentId === conversationId) {
        setSources({ documents: Array.isArray(data.documents) ? data.documents : [], temporary_files: Array.isArray(data.temporary_files) ? data.temporary_files : [] });
      }
    } catch {
      // Source loading is non-blocking; the conversation still works.
    } finally {
      setSourcesLoading(false);
    }
  }, [auth]);

  const loadCitations = useCallback(async (conversationId: string, messageId?: string) => {
    if (!messageId) { setCitations([]); return; }
    setCitationLoading(true);
    try {
      const response = await apiFetch(`${API}/conversations/${conversationId}/messages/${messageId}/citations`, { headers: auth() });
      const data = await response.json();
      if (selectionRef.current.currentId === conversationId) setCitations(Array.isArray(data) ? data : data.items || []);
    } catch {
      // Citations are non-blocking.
    } finally {
      setCitationLoading(false);
    }
  }, [auth]);

  const chatRun = useChatRun({
    auth,
    isCurrent: conversationId => selectionRef.current.currentId === conversationId,
    onFrame: (conversationId, view, event) => {
      setMessages(items => updateAssistantMessage(items, view));
      if (event === "retrieval.completed") {
        setRetrieval(view.retrieval);
      }
      if (event === "citations.validated") setCitations(view.citations);
    },
    onFinished: (conversationId, messageId) => {
      void loadSources(conversationId);
      void loadCitations(conversationId, messageId);
    },
  });
  const { cancelReader, resetView, startPending, failPending, consumeReader, reconnect, stop: stopChatRun, resume: resumeChatRun } = chatRun;
  const activeRun = active ? chatRun.views[active.id] : undefined;
  const activeConversationId = active?.id;
  const waiting = activeRun?.status === "waiting_context";
  const running = Boolean(activeRun && ["generating", "queued", "running"].includes(activeRun.status));

  useEffect(() => {
    const currentToken = getToken();
    setToken(currentToken);
    if (!currentToken) return;
    let cancelled = false;
    apiFetch(`${API}/conversations`, { headers: { Authorization: `Bearer ${currentToken}` } })
      .then(async response => {
        const list = await response.json();
        if (cancelled) return;
        const items: Conversation[] = Array.isArray(list) ? list : [];
        setConversations(sortConversations(items));
        const conversationId = parseChatLaunch(window.location.search).conversationId;
        if (conversationId) setActive(items.find(item => item.id === conversationId) || null);
        setConversationsLoaded(true);
      })
      .catch(error => { if (!cancelled) reportError(error, "会话列表加载失败，请稍后重试"); });
    void loadChatConfig();
    return () => { cancelled = true; };
  }, [loadChatConfig]);

  useEffect(() => {
    if (!conversationsLoaded) return;
    const url = new URL(window.location.href);
    if (activeConversationId) url.searchParams.set("conversation_id", activeConversationId);
    else url.searchParams.delete("conversation_id");
    url.searchParams.delete("problem_id");
    url.searchParams.delete("mode");
    const next = `${url.pathname}${url.search}${url.hash}`;
    if (next !== `${window.location.pathname}${window.location.search}${window.location.hash}`) {
      window.history.replaceState(window.history.state, "", next);
    }
  }, [activeConversationId, conversationsLoaded]);

  useEffect(() => {
    if (!token) return;
    const launch = parseChatLaunch(window.location.search);
    if (!launch.problemId) return;
    apiFetch(`${API}/problems/${encodeURIComponent(launch.problemId)}`, { headers: auth() })
      .then(response => response.json())
      .then((problem: ProblemSummary) => {
        setSelectedProblem(problem);
        setMode(launch.mode);
        if (launch.mode === "acm_solution") setLanguageOpen(true);
      })
      .catch(error => reportError(error, "题目加载失败"));
  }, [token, auth]);

  useEffect(() => {
    if (!sidebarOpen && !sourcesOpen) return;
    const close = (event: KeyboardEvent) => { if (event.key === "Escape") { setSidebarOpen(false); setSourcesOpen(false); } };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [sidebarOpen, sourcesOpen]);

  useEffect(() => {
    // select() returns true when the selection changed; loading only makes sense then.
    if (!selectionRef.current.select(active?.id || null)) return;
    cancelReader();
    setMessages([]); setHasMore(false); setNextBefore(null); setCitations([]);
    setRetrieval(null); setSelectedProblem(null);
    setSources(emptySources()); setSolutionLanguage(null);
    if (!active || !token) return;
    const conversationId = active.id;
    resetView(conversationId);
    loadMessagePage(conversationId).then(data => {
      if (selectionRef.current.currentId !== conversationId) return;
      const items = sortMessages<ChatMessage>(data.items || []);
      setMessages(items);
      setHasMore(Boolean(data.has_more)); setNextBefore(data.next_before);
      const context = restoreConversationContext(items);
      setMode(context.mode); setSolutionLanguage(context.solutionLanguage);
      const latest = [...items].reverse().find(item => item.role === "assistant");
      void loadCitations(conversationId, latest?.id);
      void reconnect(conversationId);
    }).catch(error => { if (selectionRef.current.currentId === conversationId) reportError(error, "历史消息加载失败，请稍后重试"); });
    void loadSources(conversationId);
  }, [active, token, auth, loadMessagePage, loadSources, loadCitations, reconnect, cancelReader, resetView]);

  useEffect(() => {
    const node = scrollRef.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, [messages, activeRun?.answer, active?.id]);

  async function loadOlder() {
    if (!active || !nextBefore || loadingOlder) return;
    const conversationId = active.id;
    setLoadingOlder(true);
    try {
      const page = await loadMessagePage(conversationId, nextBefore);
      if (selectionRef.current.currentId !== conversationId) return;
      setMessages(current => mergeMessagePage(current, page.items || []));
      setHasMore(Boolean(page.has_more)); setNextBefore(page.next_before);
    } catch (error) {
      reportError(error, "较早消息加载失败");
    } finally {
      setLoadingOlder(false);
    }
  }

  function createDraft() {
    setSidebarOpen(false);
    setActive(null);
    setDraft(createDraftConversation());
    setMessages([]); setMode("normal"); setSolutionLanguage(null); setSelectedProblem(null);
    setCitations([]); setRetrieval(null); setSources(emptySources());
  }

  function selectConversation(conversation: Conversation) {
    setActive(conversation);
    setSidebarOpen(false);
  }

  async function ensureConversation(text: string, conversationMode: ChatMode = mode): Promise<Conversation> {
    if (active) return active;
    const response = await apiFetch(`${API}/conversations`, {
      method: "POST",
      headers: { ...auth(), "Content-Type": "application/json" },
      body: JSON.stringify({ title: deriveConversationTitle(text), mode: conversationMode }),
    });
    const conversation = await response.json() as Conversation;
    selectionRef.current.created(conversation.id);
    setConversations(items => sortConversations([conversation, ...items]));
    setActive(conversation);
    return conversation;
  }

  async function submit(languageOverride?: SolutionLanguage) {
    const text = query.trim();
    const language = languageOverride ?? solutionLanguage;
    if (!text || running || waiting || submitting) return;
    if (chatConfigLoaded && !activeChatName) {
      reportError(new Error("尚未启用聊天模型，请先到模型配置启用一张聊天卡片"));
      return;
    }
    if (mode === "acm_solution" && !language) {
      pendingSendRef.current = true;
      setLanguageOpen(true);
      return;
    }
    setSubmitting(true);
    await submitGateRef.current.submit(text, ensureConversation, (conversation, value) => run(conversation, value, false, { language }), {
      onStart: () => setQuery(""),
      onCreateFailure: (draftText, error) => {
        setQuery(current => current || draftText);
        reportError(error, "创建会话失败，请稍后重试");
      },
    });
    setSubmitting(false);
  }

  async function run(conversation: Conversation, text: string, reuseLastUser = false, retryContext?: { mode?: ChatMode; solution_language?: SolutionLanguage | null; problem_id?: string | null; language?: SolutionLanguage | null }) {
    const runMode = retryContext?.mode || mode;
    // Only ACM solution accepts a language; a stale chip must not leak into other modes.
    const runLanguage = runMode !== "acm_solution"
      ? null
      : retryContext?.language ?? (retryContext?.solution_language === undefined ? solutionLanguage : retryContext.solution_language);
    const runProblemId = retryContext?.problem_id === undefined ? selectedProblem?.id || null : retryContext.problem_id;
    setRetrieval({ status: "pending" });
    startPending(conversation.id);
    setCitations([]);
    const payload = { content: text, mode: runMode, solution_language: runLanguage, problem_id: runProblemId, reuse_last_user: reuseLastUser };
    setMessages(items => [...items, ...(reuseLastUser ? [] : [{ role: "user" as const, content: text, status: "completed", mode: runMode }]), { role: "assistant" as const, content: "", status: "generating", mode: runMode }]);
    try {
      const response = await apiFetch(`${API}/conversations/${conversation.id}/messages/stream`, { method: "POST", headers: { ...auth(), "Content-Type": "application/json" }, body: JSON.stringify(payload) });
      const reader = response.body?.getReader();
      if (reader) await consumeReader(conversation.id, reader);
    } catch (error) {
      setMessages(items => {
        const next = [...items];
        const index = next.map(item => item.role).lastIndexOf("assistant");
        if (index >= 0 && next[index].status === "generating") next[index] = { ...next[index], status: "failed", content: "发送失败，请稍后重试" };
        return next;
      });
      failPending(conversation.id);
      setQuery(text);
      reportError(error, "发送失败，请稍后重试");
    }
  }

  async function retryMessage(message: ChatMessage, editedContent?: string) {
    if (!active || !message.id || running || waiting) return;
    const conversationId = active.id;
    try {
      const response = await apiFetch(`${API}/conversations/${conversationId}/messages/${message.id}/retry`, {
        method: "POST", headers: { ...auth(), "Content-Type": "application/json" },
        body: JSON.stringify(editedContent ? { content: editedContent } : {}),
      });
      const context = await response.json();
      const page = await loadMessagePage(conversationId);
      if (selectionRef.current.currentId !== conversationId) return;
      setMessages(sortMessages(page.items || [])); setHasMore(Boolean(page.has_more)); setNextBefore(page.next_before);
      setMode(context.mode || "normal"); setSolutionLanguage(context.solution_language || null);
      setSelectedProblem(null);
      await run(active, context.content, true, context);
    } catch (error) {
      reportError(error, "重试消息失败，请稍后再试");
    }
  }

  async function stop() {
    if (!active || !activeRun || !["queued", "running", "waiting_context"].includes(activeRun.status)) return;
    await stopChatRun(active.id).catch(error => reportError(error, "停止生成失败，请稍后重试"));
  }

  async function resume() {
    if (!active || !waiting) return;
    try {
      await resumeChatRun(active.id);
    } catch (error) {
      reportError(error, "恢复失败，请先重新上传临时文件");
    }
  }

  async function resolveToolAction(actionId: string, confirm: boolean) {
    try {
      const response = await apiFetch(`${API}/tool-actions/${encodeURIComponent(actionId)}/${confirm ? "confirm" : "cancel"}`, {
        method: "POST", headers: auth(),
      });
      const data = await response.json() as { status?: string; message?: string };
      setMessages(items => items.map(item => {
        if (!item.tool_summary) return item;
        return {
          ...item,
          tool_summary: {
            items: item.tool_summary.items.map(entry => entry.action_id === actionId
              ? { ...entry, status: data.status || entry.status, message: data.message || entry.message }
              : entry),
          },
        };
      }));
    } catch (error) {
      reportError(error, "确认操作失败，请稍后重试");
    }
  }

  async function uploadTemporaryFile(file: File) {
    setUploading(true);
    try {
      const conversation = await ensureConversation("临时文件");
      await apiFetch(`${API}/conversations/${conversation.id}/temporary-files`, {
        method: "POST",
        headers: { ...auth(), "X-File-Name": encodeURIComponent(file.name), "Content-Type": "application/octet-stream" },
        body: file,
      });
      await loadSources(conversation.id);
    } catch (error) {
      reportError(error, "临时文件上传失败");
    } finally {
      setUploading(false);
    }
  }

  async function removeTemporaryFile(fileId: string) {
    if (!active) return;
    try {
      await apiFetch(`${API}/conversations/${active.id}/temporary-files/${fileId}`, { method: "DELETE", headers: auth() });
      await loadSources(active.id);
    } catch (error) {
      reportError(error, "移除临时文件失败");
    }
  }

  async function patchConversation(conversation: Conversation, values: Record<string, unknown>) {
    try {
      const response = await apiFetch(`${API}/conversations/${conversation.id}`, { method: "PATCH", headers: { ...auth(), "Content-Type": "application/json" }, body: JSON.stringify(values) });
      const next = await response.json() as Conversation;
      setConversations(items => sortConversations(items.map(item => item.id === conversation.id ? next : item)));
      if (active?.id === conversation.id) setActive(next);
    } catch (error) {
      reportError(error, "会话更新失败，请稍后重试");
    }
  }

  async function removeConversation(conversation: Conversation) {
    if (!window.confirm(`删除会话“${conversation.title}”？此操作不可恢复。`)) return;
    try {
      await apiFetch(`${API}/conversations/${conversation.id}`, { method: "DELETE", headers: auth() });
      setConversations(items => items.filter(item => item.id !== conversation.id));
      if (active?.id === conversation.id) createDraft();
    } catch (error) {
      reportError(error, "删除会话失败，请稍后重试");
    }
  }

  function changeMode(next: ChatMode) {
    setMode(next);
    if (next === "acm_solution" && !solutionLanguage) setLanguageOpen(true);
  }

  function pickLanguage(language: SolutionLanguage) {
    setSolutionLanguage(language);
    setLanguageOpen(false);
    if (pendingSendRef.current) {
      pendingSendRef.current = false;
      window.setTimeout(() => { void submit(language); }, 0);
    }
  }

  if (!token) return <><Navbar /><main className="workspace"><h1 className="page-title">请先登录</h1><p className="sub">登录后才能创建和管理你的私人会话。</p></main></>;
  const title = active?.title || draft.title;
  const temporaryFiles: SessionFile[] = sources.temporary_files;

  return <>
    <Navbar />
    <main className="chat-shell">
      {sidebarOpen && <button className="chat-scrim" type="button" aria-label="关闭会话列表" onClick={() => setSidebarOpen(false)} />}
      {sourcesOpen && <button className="chat-scrim" type="button" aria-label="关闭文件面板" onClick={() => setSourcesOpen(false)} />}
      <div className="chat-sidebar-slot" data-open={sidebarOpen ? "true" : "false"}>
        <ConversationSidebar
          conversations={conversations}
          activeId={active?.id || null}
          onCreate={createDraft}
          onSelect={selectConversation}
          onRename={(conversation, nextTitle) => patchConversation(conversation, { title: nextTitle })}
          onTogglePin={conversation => patchConversation(conversation, { pinned: !conversation.pinned })}
          onDelete={removeConversation}
        />
      </div>
      <section className="chat-main">
        <ChatHeader
          title={title}
          mode={mode}
          modelName={activeChatName}
          toolLabel={activeChatToolCapability === "verified" ? "支持工具"
            : activeChatToolCapability === "unsupported" ? "仅聊天"
            : activeChatToolCapability === "failed" ? "工具调用异常" : ""}
          running={running}
          sourcesOpen={sourcesOpen}
          onRename={nextTitle => { if (active) patchConversation(active, { title: nextTitle }); }}
          onToggleSessions={() => setSidebarOpen(value => !value)}
          onToggleSources={() => setSourcesOpen(value => !value)}
        />
        <div className="chat-scroll" ref={scrollRef}>
          {hasMore && <div className="older-messages"><button type="button" className="chat-icon-button" disabled={loadingOlder} onClick={loadOlder}>{loadingOlder ? "加载中…" : "加载更早消息"}</button></div>}
          <MessageList
            messages={messages}
            running={running}
            steps={activeRun?.steps || []}
            onRetry={retryMessage}
            onRegenerate={message => retryMessage(message)}
            onQuickStart={prompt => setQuery(prompt)}
            onToolAction={resolveToolAction}
          />
        </div>
        {active && activeRun?.disconnected && <div className="chat-warning" role="status">连接已断开，后台运行继续。<button type="button" onClick={() => reconnect(active.id)}>重新连接</button></div>}
        {chatConfigLoaded && !activeChatName && <div className="chat-warning model" role="status">尚未启用聊天模型，暂时无法发送消息。<Link href="/settings/models">去模型配置</Link></div>}
        {waiting && <div className="chat-warning" role="status">临时文件缓存已失效，请重新上传后恢复运行。</div>}
        <Composer
          value={query}
          onChange={setQuery}
          onSubmit={() => void submit()}
          running={running}
          waiting={waiting}
          sending={submitting}
          mode={mode}
          onModeChange={changeMode}
          language={solutionLanguage}
          onPickLanguage={() => setLanguageOpen(true)}
          problem={selectedProblem}
          onProblemSelect={setSelectedProblem}
          onClearProblem={() => setSelectedProblem(null)}
          files={temporaryFiles}
          uploading={uploading}
          onUpload={file => void uploadTemporaryFile(file)}
          onRemoveFile={id => void removeTemporaryFile(id)}
          onStop={() => void stop()}
          onResume={() => void resume()}
          token={token}
        />
      </section>
      <SessionSourcesPanel
        sources={sources}
        citations={citations}
        retrieval={retrieval}
        loading={sourcesLoading || citationLoading}
        open={sourcesOpen}
        onClose={() => setSourcesOpen(false)}
      />
    </main>
    {languageOpen && <SolutionLanguagePicker current={solutionLanguage} onSelect={pickLanguage} onClose={() => { setLanguageOpen(false); pendingSendRef.current = false; }} />}
  </>;
}
