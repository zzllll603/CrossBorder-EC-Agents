"use client";

import { FormEvent, ReactNode, useEffect, useState } from "react";
import { authFetch, BASE_URL, clearSession, getSessionToken, SESSION_ENDED, startSession } from "@/lib/api";

export default function AccountGate({ children }: {
  children: (login: string, signOut: () => Promise<void>) => ReactNode;
}) {
  const [account, setAccount] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [mode, setMode] = useState<"login" | "register">("login");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    const onEnd = () => setAccount(null);
    window.addEventListener(SESSION_ENDED, onEnd);
    if (!getSessionToken()) {
      setLoading(false);
    } else {
      authFetch(`${BASE_URL}/auth/me`, { signal: controller.signal })
        .then(async (response) => {
          if (response.ok) setAccount((await response.json()).login);
          else if (response.status !== 401) setError(`运营服务返回 ${response.status}`);
        })
        .catch(() => { if (!controller.signal.aborted) setError("无法连接运营服务"); })
        .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    }
    return () => {
      controller.abort();
      window.removeEventListener(SESSION_ENDED, onEnd);
    };
  }, []);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setError("");
    setBusy(true);
    const data = new FormData(event.currentTarget);
    try {
      setAccount(await startSession(mode, String(data.get("login")), String(data.get("password"))));
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "登录失败");
    } finally {
      setBusy(false);
    }
  };

  const signOut = async () => {
    try {
      await authFetch(`${BASE_URL}/auth/session`, { method: "DELETE" });
    } finally {
      clearSession();
    }
  };

  if (account) return children(account, signOut);
  if (loading) return <main className="grid min-h-screen place-items-center text-sm text-gray-600">正在检查登录状态…</main>;

  return (
    <main className="grid min-h-screen place-items-center bg-gray-50 px-5 py-10">
      <section className="w-full max-w-md rounded-xl border border-gray-200 bg-white p-7">
        <h1 className="text-xl font-semibold text-gray-900">跨境电商智能运营</h1>
        <form onSubmit={submit} className="mt-5 space-y-4">
          <label className="block space-y-1 text-sm">
            <span>登录名</span>
            <input name="login" required minLength={3} maxLength={40} autoComplete="username"
              className="w-full rounded-md border border-gray-300 px-3 py-2" />
          </label>
          <label className="block space-y-1 text-sm">
            <span>密码</span>
            <input name="password" type="password" required minLength={12} maxLength={128}
              autoComplete={mode === "login" ? "current-password" : "new-password"}
              className="w-full rounded-md border border-gray-300 px-3 py-2" />
          </label>
          {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
          <div className="flex items-center gap-4">
            <button type="submit" disabled={busy} className="rounded-md bg-blue-700 px-4 py-2 text-sm text-white disabled:opacity-50">
              {mode === "login" ? "登录" : "注册账号"}
            </button>
            <button type="button" disabled={busy} className="text-sm text-blue-700" onClick={() => {
              setMode(mode === "login" ? "register" : "login");
              setError("");
            }}>
              {mode === "login" ? "创建账号" : "已有账号"}
            </button>
          </div>
        </form>
      </section>
    </main>
  );
}
