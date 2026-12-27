import { useCallback, useEffect, useMemo, useState } from "react";
import { createRoot } from "react-dom/client";
import { ApiClient, requestMessage, type Library } from "./api";
import { AccessManagement } from "./AccessManagement";
import { Chat } from "./Chat";
import { Documents } from "./Documents";
import { Evaluation } from "./Evaluation";
import { GraphSettings } from "./GraphSettings";
import { KnowledgeBaseSettings } from "./KnowledgeBaseSettings";
import { KnowledgeLibraries } from "./KnowledgeLibraries";
import { Login } from "./Login";
import { Observability } from "./Observability";
import { RetrievalDebug } from "./RetrievalDebug";
import "./styles.css";

type Page = "login" | "chat" | "documents" | "admin/retrieval" | "admin/kb" | "admin/models" | "admin/libraries" |
  "admin/evaluation" | "admin/access" | "admin/observability";
type Session = { username: string; token: string; expiresAt: number };
const sessionKey = "kb-app.m1.session";

function fromHash(): Page {
  if (window.location.hash === "#/documents") return "documents";
  if (window.location.hash === "#/admin/retrieval") return "admin/retrieval";
  if (window.location.hash === "#/admin/kb") return "admin/kb";
  if (window.location.hash === "#/admin/models") return "admin/models";
  if (window.location.hash === "#/admin/libraries") return "admin/libraries";
  if (window.location.hash === "#/admin/evaluation") return "admin/evaluation";
  if (window.location.hash === "#/admin/access") return "admin/access";
  if (window.location.hash === "#/admin/observability") return "admin/observability";
  if (window.location.hash === "#/login") return "login";
  return "chat";
}

function restoreSession(): Session | null {
  try {
    const value: unknown = JSON.parse(sessionStorage.getItem(sessionKey) ?? "null");
    if (!value || typeof value !== "object") return null;
    const item = value as Partial<Session>;
    if (typeof item.username === "string" && typeof item.token === "string"
      && typeof item.expiresAt === "number" && item.expiresAt > Date.now()) {
      return { username: item.username, token: item.token, expiresAt: item.expiresAt };
    }
  } catch {
    // Session storage may be unavailable in a restricted browser.
  }
  return null;
}

function App() {
  const [session, setSession] = useState(restoreSession);
  const [page, setPage] = useState(fromHash);
  const [notice, setNotice] = useState("");
  const [account, setAccount] = useState<{ token: string; admin: boolean; error?: string }>();
  const [libraryState, setLibraryState] = useState<{ token: string; rows: Library[]; error?: string }>();
  const [selected, setSelected] = useState("");
  const [libraryRevision, setLibraryRevision] = useState(0);
  const expire = useCallback((token: string) => {
    setSession((current) => current?.token === token ? null : current);
    setNotice("登录已过期，请重新登录。");
  }, []);
  const baseClient = useMemo(() => new ApiClient(session?.token, session ? () => expire(session.token) : undefined),
    [session, expire]);
  const client = useMemo(() => new ApiClient(session?.token, session ? () => expire(session.token) : undefined, selected || undefined),
    [session, expire, selected]);

  useEffect(() => {
    const navigate = () => setPage(fromHash());
    window.addEventListener("hashchange", navigate);
    return () => window.removeEventListener("hashchange", navigate);
  }, []);

  useEffect(() => {
    try {
      if (session) sessionStorage.setItem(sessionKey, JSON.stringify(session));
      else sessionStorage.removeItem(sessionKey);
    } catch {
      // Login remains usable in this tab without session storage.
    }
    const target = !session ? "login" : page === "login" ? "chat" : page;
    if (window.location.hash !== `#/${target}`) window.location.replace(`#/${target}`);
  }, [page, session]);

  useEffect(() => {
    if (!session) return;
    const timer = window.setTimeout(() => expire(session.token), Math.max(0, session.expiresAt - Date.now()));
    return () => window.clearTimeout(timer);
  }, [session, expire]);

  const token = session?.token;
  useEffect(() => {
    if (!token) return;
    const controller = new AbortController();
    baseClient.account(controller.signal).then(
      (value) => { if (!controller.signal.aborted) setAccount({ token, admin: value.is_admin }); },
      (error: unknown) => {
        if (!controller.signal.aborted) setAccount({ token, admin: false, error: requestMessage(error) });
      },
    );
    return () => controller.abort();
  }, [baseClient, token]);

  useEffect(() => {
    if (!token) return;
    const controller = new AbortController();
    baseClient.libraries(controller.signal).then(
      (rows) => {
        if (controller.signal.aborted) return;
        setLibraryState({ token, rows });
        setSelected((value) => rows.some((row) => row.id === value) ? value : rows[0]?.id ?? "");
      },
      (failure: unknown) => {
        if (!controller.signal.aborted) setLibraryState({ token, rows: [], error: requestMessage(failure) });
      },
    );
    return () => controller.abort();
  }, [baseClient, libraryRevision, token]);

  if (!session) {
    return <Login notice={notice} onLogin={(username, token, expiresIn) => {
      setPage("chat");
      setNotice("");
      setSelected("");
      setSession({ username, token, expiresAt: Date.now() + expiresIn * 1000 });
    }} />;
  }

  const currentAccount = account?.token === session.token ? account : undefined;
  const libraries = libraryState?.token === session.token ? libraryState.rows : [];
  const showDocs = page === "documents";
  const showAdmin = page.startsWith("admin/");
  const showChat = !showDocs && !showAdmin;
  return (
    <>
      <header className="topbar">
        <span className="brand">企业知识库</span>
        <nav aria-label="主导航">
          <a href="#/chat" aria-current={showChat ? "page" : undefined}>问答</a>
          <a href="#/documents" aria-current={showDocs ? "page" : undefined}>文档</a>
          {currentAccount?.admin && <a href="#/admin/retrieval" aria-current={showAdmin ? "page" : undefined}>管理区</a>}
        </nav>
        <div className="account">
          <label className="library-switch">
            <span>知识库</span>
            <select value={selected} onChange={(event) => setSelected(event.target.value)} disabled={!libraries.length}>
              {!libraries.length && <option value="">读取中</option>}
              {libraries.map((library) => <option value={library.id} key={library.id}>{library.name}</option>)}
            </select>
          </label>
          <span className="username" title={session.username}>{session.username}</span>
          <button className="secondary" type="button" onClick={() => {
            setNotice("");
            setSession(null);
          }}>退出</button>
        </div>
      </header>
      <main className="workspace" key={session.token + selected}>
        {libraryState?.token === session.token && libraryState.error && <p className="notice error" role="alert">{libraryState.error}</p>}
        {!!selected && <>
        <div hidden={!showChat}><Chat client={client} active={showChat} /></div>
        <div hidden={!showDocs}><Documents client={client} active={showDocs} isAdmin={currentAccount?.admin ?? false}
          libraryName={libraries.find((item) => item.id === selected)?.name} /></div>
        {showAdmin && (currentAccount?.admin
          ? <>
            <nav className="admin-nav" aria-label="管理区">
              <a href="#/admin/retrieval" aria-current={page === "admin/retrieval" ? "page" : undefined}>检索调试</a>
              <a href="#/admin/kb" aria-current={page === "admin/kb" ? "page" : undefined}>切块配置</a>
              <a href="#/admin/models" aria-current={page === "admin/models" ? "page" : undefined}>模型连接</a>
              <a href="#/admin/libraries" aria-current={page === "admin/libraries" ? "page" : undefined}>知识库管理</a>
              <a href="#/admin/evaluation" aria-current={page === "admin/evaluation" ? "page" : undefined}>评测统计</a>
              <a href="#/admin/access" aria-current={page === "admin/access" ? "page" : undefined}>权限与审计</a>
              <a href="#/admin/observability" aria-current={page === "admin/observability" ? "page" : undefined}>审计与用量</a>
            </nav>
            {page === "admin/retrieval" ? <RetrievalDebug client={client} /> :
              page === "admin/evaluation" ? <Evaluation client={client} /> :
              page === "admin/access" ? <AccessManagement client={client} /> :
              page === "admin/observability" ? <Observability client={client} /> :
              page === "admin/libraries" ? <KnowledgeLibraries client={baseClient} libraries={libraries} selected={selected}
                onOpen={(id) => {
                  setSelected(id);
                  window.location.hash = "#/documents";
                }}
                onChange={(preferred) => {
                  if (preferred) setSelected(preferred);
                  setLibraryRevision((revision) => revision + 1);
                }} /> :
              <div className="settings-stack">
                <KnowledgeBaseSettings client={client} page={page === "admin/models" ? "models" : "chunks"} />
                {page === "admin/kb" && <GraphSettings client={client} />}
              </div>}
          </>
          : <p className="notice" role="status">{!currentAccount ? "正在核验管理员权限…" :
            currentAccount.error ?? "此功能仅向管理员开放。"}</p>)}
        </>}
      </main>
    </>
  );
}

const root = document.getElementById("root");
if (!root) throw new Error("Application root is missing.");
createRoot(root).render(<App />);
