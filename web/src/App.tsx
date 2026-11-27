import { lazy, Suspense, useEffect, type ReactNode } from "react";
import { Link, Navigate, Route, Routes, useLocation } from "react-router";

import { useAuth } from "./auth";
import { DemoBanner } from "./DemoMode";
import { Notice } from "./pages/Notice";
import { LoginPage } from "./pages/Login";
import { InvitePage } from "./pages/Invite";
import { HomePage } from "./pages/Home";
import { CoursePage } from "./pages/Course";
import { LabPage } from "./pages/Lab";
import { DashboardPage } from "./pages/Dashboard";
import { VerifyPage } from "./pages/Verify";
import { AccountPage } from "./pages/Account";
import { ResetPasswordPage } from "./pages/ResetPassword";

// The replay viewer loads Monaco, so it is split from the first page load.
const ReplayPage = lazy(() => import("./pages/Replay"));

function Header() {
  const { user, logout } = useAuth();
  return (
    <header className="topbar">
      <Link to="/" className="brand">
        ClassCoder
      </Link>
      <nav>
        <Link to="/verify">Verify a bundle</Link>
        {user && (
          <>
            <span className="muted">
              {user.name} ({user.role})
            </span>
            <Link to="/account">Account</Link>
            <button className="link-button" onClick={() => void logout()}>
              Log out
            </button>
          </>
        )}
      </nav>
    </header>
  );
}

function RequireUser({ children }: { children: ReactNode }) {
  const { user, loading, checked, check, checkError, retryCheck } = useAuth();
  const location = useLocation();
  // Opened after a public page (login, invite, verify): ask the server who is logged in now.
  useEffect(() => {
    if (!checked) check();
  }, [checked, check]);
  if (loading || !checked) return <p className="page">Loading...</p>;
  if (checkError && !user) {
    return (
      <div className="page">
        <h1>Cannot reach the server</h1>
        <p className="error" role="alert">
          {checkError}
        </p>
        <button onClick={retryCheck}>Try again</button>
      </div>
    );
  }
  if (!user) return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  if (!user.notice_accepted) return <Notice />;
  return <>{children}</>;
}

export function App() {
  return (
    <div className="app">
      <DemoBanner />
      <Header />
      <main>
        <Suspense fallback={<p className="page">Loading...</p>}>
          <Routes>
            <Route path="/login" element={<LoginPage />} />
            <Route path="/invite/:token" element={<InvitePage />} />
            <Route path="/reset-password/:token" element={<ResetPasswordPage />} />
            <Route path="/verify" element={<VerifyPage />} />
            <Route
              path="/account"
              element={
                <RequireUser>
                  <AccountPage />
                </RequireUser>
              }
            />
            <Route
              path="/"
              element={
                <RequireUser>
                  <HomePage />
                </RequireUser>
              }
            />
            <Route
              path="/courses/:courseId"
              element={
                <RequireUser>
                  <CoursePage />
                </RequireUser>
              }
            />
            <Route
              path="/labs/:labId"
              element={
                <RequireUser>
                  <LabPage />
                </RequireUser>
              }
            />
            <Route
              path="/labs/:labId/dashboard"
              element={
                <RequireUser>
                  <DashboardPage />
                </RequireUser>
              }
            />
            <Route
              path="/workspaces/:workspaceId/replay"
              element={
                <RequireUser>
                  <ReplayPage />
                </RequireUser>
              }
            />
            <Route path="*" element={<p className="page">Page not found.</p>} />
          </Routes>
        </Suspense>
      </main>
    </div>
  );
}
