import React from "react";
import { Loader2 } from "lucide-react";
import { API_BASE, TOKEN_KEY, apiFetch } from "../api/client";
import { MainScreen } from "./MainScreen";
import { LoginScreen } from "../features/auth/LoginScreen";
import { ChangePasswordScreen } from "../features/auth/ChangePasswordScreen";
import type { Health, SessionUser } from "../shared/types";

export function App() {
  const [token, setToken] = React.useState<string | null>(() => localStorage.getItem(TOKEN_KEY));
  const [user, setUser] = React.useState<SessionUser | null>(null);
  const [health, setHealth] = React.useState<Health | null>(null);
  // 有本地 token 但还没校验完：显示加载态，避免闪一下登录页
  const [restoring, setRestoring] = React.useState<boolean>(() => Boolean(localStorage.getItem(TOKEN_KEY)));

  React.useEffect(() => {
    fetch(`${API_BASE}/api/health`)
      .then((res) => res.json())
      .then(setHealth)
      .catch(() => setHealth(null));
  }, []);

  React.useEffect(() => {
    if (!token) {
      setUser(null);
      setRestoring(false);
      return;
    }
    let alive = true;
    apiFetch<SessionUser>("/api/auth/me", token)
      .then((session) => {
        if (alive) setUser(session);
      })
      .catch(() => {
        if (alive) logout();
      })
      .finally(() => {
        if (alive) setRestoring(false);
      });
    return () => {
      alive = false;
    };
  }, [token]);

  function handleLogin(nextToken: string, session: SessionUser) {
    localStorage.setItem(TOKEN_KEY, nextToken);
    setToken(nextToken);
    setUser(session);
    setRestoring(false);
  }

  function handlePasswordChanged(nextToken: string) {
    localStorage.setItem(TOKEN_KEY, nextToken);
    setToken(nextToken);
    setUser((prev) => (prev ? { ...prev, must_change_password: false } : prev));
  }

  function logout() {
    localStorage.removeItem(TOKEN_KEY);
    setToken(null);
    setUser(null);
  }

  const software = health?.software ?? null;

  if (token && !user && restoring) {
    return (
      <main className="boot-screen">
        <Loader2 className="spin" size={20} />
        <span>正在恢复登录状态…</span>
      </main>
    );
  }

  if (!token || !user) {
    return <LoginScreen software={software} onLogin={handleLogin} />;
  }

  // 初始密码未改：服务端只放行三个端点，这里给出改密界面（而不是让它一片 403）
  if (user.must_change_password) {
    return (
      <ChangePasswordScreen
        token={token}
        user={user}
        software={software}
        onDone={handlePasswordChanged}
        onLogout={logout}
      />
    );
  }

  return (
    <MainScreen
      token={token}
      user={user}
      health={health}
      onLogout={logout}
    />
  );
}
