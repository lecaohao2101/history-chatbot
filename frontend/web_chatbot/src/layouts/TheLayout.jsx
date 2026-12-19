import { useState, useEffect, useRef, lazy, Suspense } from "react";
import { useNavigate } from "react-router-dom";
import Sidebar from "../components/Sidebar";
import ChatMessages from "../components/ChatMessages";
import ChatInput from "../components/ChatInput";
import QuizModal from "../components/QuizModal";
import useIsMobile from "../common/useIsMobile";
import { isAuthenticated, getUserEmail, logoutWithAPI } from "../utils/auth";
import { getConversationHistory, getConversationDetail, submitFeedback } from "../api/chatApi";
import { streamChatNdjson } from "../api/chatTransport";
import { applyStreamEvent } from "../utils/chatStream";
import { normalizeQuiz } from "../utils/quiz";
import { COPILOT_ENABLED } from "../copilot/config";

// Loaded only when CopilotKit is enabled, so the legacy mode does not download its bundle.
const CopilotChatLayout = lazy(() => import("../copilot/CopilotChatLayout"));

function generateSessionId() {
  return `session_${Date.now()}_${Math.random().toString(36).substr(2, 9)}`;
}

// Chooses the chat transport: CopilotKit runtime when VITE_COPILOT_RUNTIME_URL is set,
// otherwise the legacy NDJSON endpoint. The UI is the same for both.
export default function TheLayout() {
  if (!COPILOT_ENABLED) return <ChatLayout transport={streamChatNdjson} />;
  return (
    <Suspense fallback={null}>
      <CopilotChatLayout render={(transport) => <ChatLayout transport={transport} />} />
    </Suspense>
  );
}

function ChatLayout({ transport }) {
  const navigate = useNavigate();
  const isMobile = useIsMobile();

  const [collapsed, setCollapsed] = useState(() => {
    if (typeof window !== "undefined") {
      const saved = localStorage.getItem("sidebar_collapsed");
      return saved === "true" ? true : false;
    }
    return false;
  });

  const [messages, setMessages] = useState([]);
  const [showQuiz, setShowQuiz] = useState(false);
  const [quiz, setQuiz] = useState([]);
  const [quizVersion, setQuizVersion] = useState(0);
  const [loading, setLoading] = useState(false);
  // The in-flight answer: its AbortController and a run id. Bumping the id makes late events
  // of an older run (after Stop, a new chat or a conversation switch) be ignored.
  const runRef = useRef({ id: 0, controller: null });

  const [currentSessionId, setCurrentSessionId] = useState(() =>
    generateSessionId()
  );
  const [conversations, setConversations] = useState([]);
  const [activeConversationId, setActiveConversationId] = useState(null);
  const [loadingHistory, setLoadingHistory] = useState(false);
  const [loadingConversationDetail, setLoadingConversationDetail] =
    useState(false);
  const isUser = isAuthenticated();

  useEffect(() => {
    if (!isMobile) {
      localStorage.setItem("sidebar_collapsed", collapsed.toString());
    }
  }, [collapsed, isMobile]);

  // Toggle sidebar function
  const toggleSidebar = () => {
    setCollapsed(!collapsed);
  };

  useEffect(() => {
    if (isUser) {
      loadConversationHistory();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isUser]);

  const loadConversationHistory = async () => {
    if (!isUser) return;

    setLoadingHistory(true);
    try {
      const history = await getConversationHistory();
      const formattedHistory = history.map((item) => ({
        id: item.session_id,
        session_id: item.session_id,
        title: item.title || item.message || "New Conversation",
      }));
      setConversations(formattedHistory);
    } catch (error) {
      console.error("Error loading conversation history:", error);
    } finally {
      setLoadingHistory(false);
    }
  };

  // Stop the in-flight answer and ignore anything it still sends.
  const cancelRun = () => {
    runRef.current.controller?.abort();
    runRef.current = { id: runRef.current.id + 1, controller: null };
    setLoading(false);
  };

  const handleSelectConversation = async (sessionId) => {
    if (!isUser || !sessionId) return;
    cancelRun();

    // Update the UI immediately to avoid delay
    setActiveConversationId(sessionId);
    setCurrentSessionId(sessionId);
    setMessages([]);
    setLoadingConversationDetail(true);

    if (isMobile) {
      setCollapsed(true);
    }

    try {
      const messages = await getConversationDetail(sessionId);
      setMessages(messages);
    } catch (error) {
      console.error("Error loading conversation detail:", error);
      setMessages([]);
    } finally {
      setLoadingConversationDetail(false);
    }
  };

  const handleNewChat = () => {
    cancelRun();
    const newSessionId = generateSessionId();
    setCurrentSessionId(newSessionId);
    setActiveConversationId(null);
    setMessages([]);
    if (isMobile) {
      setCollapsed(true);
    }
  };

  const handleLogout = async () => {
    cancelRun();
    try {
      await logoutWithAPI();

      setMessages([]);
      setConversations([]);
      setActiveConversationId(null);
      setCurrentSessionId(generateSessionId());
      setShowQuiz(false);
      setQuiz([]);

      navigate("/login");
    } catch (error) {
      console.error("Error during logout:", error);
      navigate("/login");
    }
  };

  const openQuiz = (questions) => {
    if (!questions || questions.length === 0) return;
    setQuiz(questions);
    setQuizVersion((v) => v + 1); // fresh QuizModal state: answers of the previous quiz must not be scored against this one
    setShowQuiz(true);
  };

  // Apply stream events to the last bot message (immutable update).
  const applyEvents = (events) => {
    if (events.length === 0) return;
    for (const event of events) {
      if (event.type === "quiz") openQuiz(normalizeQuiz(event.questions));
    }
    setMessages((prev) => {
      const index = prev.findLastIndex((m) => m.role === "bot");
      if (index === -1) return prev;
      const clone = [...prev];
      clone[index] = events.reduce(applyStreamEvent, clone[index]);
      return clone;
    });
  };

  const callAPI = async (text) => {
    setLoading(true);
    const controller = new AbortController();
    const runId = runRef.current.id + 1;
    runRef.current = { id: runId, controller };
    const onEvents = (events) => {
      if (runRef.current.id !== runId) return;
      // Stamp the arrival time: step durations are measured on the client from these.
      const ts = Date.now();
      applyEvents(events.map((e) => ({ ts, ...e })));
    };

    const isFirstMessage = messages.length === 0;
    const isNewConversation = activeConversationId === null;

    // Add the user message + 1 bot placeholder. `started: false` shows the text as a status
    // line until the first real content arrives (routing alone takes a few seconds).
    setMessages((prev) => [
      ...prev,
      { role: "user", text },
      { role: "bot", text: "💭 Thầy đang suy nghĩ...", started: false },
    ]);

    try {
      await transport({ text, sessionId: currentSessionId, onEvents, signal: controller.signal });
    } catch (err) {
      if (!controller.signal.aborted) {
        console.error(err);
        onEvents([{ type: "error", message: "Lỗi kết nối server" }]);
      }
    } finally {
      if (controller.signal.aborted) onEvents([{ type: "stopped" }]);
      if (runRef.current.id === runId) {
        runRef.current = { id: runId, controller: null };
        setLoading(false);
      }

      if (isUser && isFirstMessage && isNewConversation) {
        // Debounce to avoid reloading too often and to wait for the backend to finish saving
        setTimeout(() => {
          loadConversationHistory();
        }, 1000);
      }
    }
  };

  // Stop button: keep the partial answer (the run id stays, so the "stopped" event applies).
  const handleStop = () => runRef.current.controller?.abort();

  const handleSend = (inputText) => {
    if (!inputText.trim()) return;
    callAPI(inputText);
  };

  const handleFeedback = async (messageIndex, traceId, value) => {
    setMessages((prev) =>
      prev.map((msg, idx) => (idx === messageIndex ? { ...msg, feedback: value } : msg))
    );
    if (!traceId) return;
    try {
      await submitFeedback({ traceId, value, sessionId: currentSessionId });
    } catch (error) {
      console.error("Error submitting feedback:", error);
    }
  };

  const status_display = isMobile ? !collapsed : collapsed;
  const userEmail = getUserEmail();

  return (
    <div className="bg-[#FDEDEA] h-screen overflow-hidden">
      <div className="flex h-full">
        <Sidebar
          collapsed={status_display}
          onToggle={toggleSidebar}
          onNewChat={handleNewChat}
          activeConversationId={activeConversationId}
          conversations={conversations}
          onSelectConversation={handleSelectConversation}
          isUser={isUser}
          loadingHistory={loadingHistory}
          userEmail={userEmail}
          onLogout={handleLogout}
        />

        {isMobile && !status_display && (
          <div
            className="fixed inset-0 bg-black bg-opacity-40 z-40 transition-opacity"
            onClick={() => setCollapsed(true)}
          />
        )}

        {/* Main Chat Area */}
        <main className="flex-1 flex flex-col overflow-hidden relative transition-all duration-300">
          {showQuiz && (
            <QuizModal key={quizVersion} onClose={() => setShowQuiz(false)} questions={quiz} />
          )}
          <ChatMessages
            messages={messages}
            onSuggestionSelect={(question) => {
              handleSend(question);
            }}
            statusLoading={loading}
            onOpenQuiz={openQuiz}
            onFeedback={handleFeedback}
            loadingConversationDetail={loadingConversationDetail}
          />
          <ChatInput onSend={handleSend} disabled={loading} onStop={handleStop} />
        </main>
      </div>
    </div>
  );
}
