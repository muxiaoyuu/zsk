import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiClient, requestMessage } from "./api";

interface LoginProps {
  notice: string;
  onLogin: (username: string, token: string, expiresIn: number) => void;
}

export function Login({ notice, onLogin }: LoginProps) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const pending = useRef<AbortController | null>(null);

  useEffect(() => () => pending.current?.abort(), []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const account = username.trim();
    if (!account || !password || pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setError("");
    setBusy(true);
    try {
      const result = await new ApiClient().login(account, password, controller.signal);
      if (!controller.signal.aborted) {
        setPassword("");
        onLogin(account, result.access_token, result.expires_in);
      }
    } catch (failure) {
      if (!controller.signal.aborted) setError(requestMessage(failure));
    } finally {
      if (!controller.signal.aborted) setBusy(false);
      pending.current = null;
    }
  }

  return (
    <main className="login-layout">
      <div className="login-card panel">
        <h1>企业知识库</h1>
        <p className="muted">使用部门账号登录。</p>
        <form onSubmit={submit} className="login-form">
          <label>
            账号
            <input name="username" autoComplete="username" value={username}
              onChange={(event) => setUsername(event.target.value)} required maxLength={128} />
          </label>
          <label>
            密码
            <input name="password" type="password" autoComplete="current-password" value={password}
              onChange={(event) => setPassword(event.target.value)} required maxLength={128} />
          </label>
          {error ? <p className="notice error" role="alert">{error}</p>
            : notice && <p className="notice" role="status">{notice}</p>}
          <button type="submit" className="primary" disabled={busy || !username.trim() || !password}>
            {busy ? "登录中…" : "登录"}
          </button>
        </form>
      </div>
    </main>
  );
}
