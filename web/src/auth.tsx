import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";

import { api, ApiError, setUnauthorizedHandler, type User } from "./api";

interface AuthState {
  user: User | null;
  /** True while GET /api/auth/me is in flight. */
  loading: boolean;
  /** True once we know whether someone is logged in (me answered, or a login set the user). */
  checked: boolean;
  /** Asks the server who is logged in, once. Pages that need a user call it. */
  check: () => void;
  /**
   * Set when /api/auth/me failed for a reason other than 401 (server down, 5xx): nobody knows yet
   * whether the user is logged in, so pages show a retry instead of the login page.
   */
  checkError: string | null;
  /** Asks /api/auth/me again after checkError. */
  retryCheck: () => void;
  setUser: (user: User | null) => void;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthState | null>(null);

/**
 * Pages that work without a login. On a fresh load of one of them the app does not ask
 * /api/auth/me straight away, so a logged-out visitor's browser console shows no 401.
 * The check runs as soon as a page that needs a user is opened.
 */
const PUBLIC_PATHS = /^\/(login|verify|invite\/|reset-password\/)/;

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUserState] = useState<User | null>(null);
  const [loading, setLoading] = useState(false);
  const [checked, setChecked] = useState(false);
  const [checkError, setCheckError] = useState<string | null>(null);
  const started = useRef(false);

  const check = useCallback(() => {
    if (started.current) return;
    started.current = true;
    setLoading(true);
    setCheckError(null);
    api
      .me()
      .then((me) => setUserState(me))
      .catch((error) => {
        if (error instanceof ApiError && error.status === 401) return;
        console.warn(error);
        setCheckError(
          error instanceof ApiError && error.status === 0
            ? "ClassCoder cannot reach the server right now."
            : "The server did not answer properly. It may be restarting.",
        );
      })
      .finally(() => {
        setLoading(false);
        setChecked(true);
      });
  }, []);

  const retryCheck = useCallback(() => {
    started.current = false;
    check();
  }, [check]);

  const setUser = useCallback((next: User | null) => {
    started.current = true;
    setCheckError(null);
    setUserState(next);
    setChecked(true);
  }, []);

  useEffect(() => {
    if (!PUBLIC_PATHS.test(window.location.pathname)) check();
    setUnauthorizedHandler(() => setUserState(null));
    return () => setUnauthorizedHandler(null);
  }, [check]);

  const logout = useCallback(async () => {
    try {
      await api.logout();
    } finally {
      setUserState(null);
    }
  }, []);

  return (
    <AuthContext.Provider value={{ user, loading, checked, check, checkError, retryCheck, setUser, logout }}>{children}</AuthContext.Provider>
  );
}

export function useAuth(): AuthState {
  const state = useContext(AuthContext);
  if (!state) throw new Error("useAuth outside AuthProvider");
  return state;
}
