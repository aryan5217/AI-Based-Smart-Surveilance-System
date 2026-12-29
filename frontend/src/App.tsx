import { Component, useEffect } from 'react';
import type { ErrorInfo, ReactNode } from 'react';
import { BrowserRouter, Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom';
import { Layout } from './components/Layout';
import { AuthProvider, useAuth } from './context/AuthContext';
import { EventsProvider } from './context/EventsContext';
import { ThemeProvider } from './context/ThemeContext';
import { AlertsPage } from './pages/AlertsPage';
import { AnalyticsPage } from './pages/AnalyticsPage';
import { CamerasPage } from './pages/CamerasPage';
import { DashboardPage } from './pages/DashboardPage';
import { DemoModePage } from './pages/DemoModePage';
import { LiveMonitoringPage } from './pages/LiveMonitoringPage';
import { LoginPage } from './pages/LoginPage';
import { RecordingsPage } from './pages/RecordingsPage';
import { SettingsPage } from './pages/SettingsPage';
import { SystemHealthPage } from './pages/SystemHealthPage';
import { UsersPage } from './pages/UsersPage';
import { ZonesPage } from './pages/ZonesPage';

function AdminOnlyRoute({ children }: { children: React.ReactNode }) {
  const { isAdmin } = useAuth();
  if (!isAdmin) {
    return (
      <section className="panel" aria-label="Access restricted">
        <div className="state-box">
          <p className="state-box__title">Administrator access required</p>
          <p className="state-box__desc">
            Your current account role does not permit viewing or managing system user accounts.
          </p>
        </div>
      </section>
    );
  }
  return <>{children}</>;
}

function AppRoutes() {
  const { status } = useAuth();
  const location = useLocation();
  const navigate = useNavigate();

  useEffect(() => {
    if (status === 'unauthenticated' && location.pathname !== '/') {
      navigate('/', { replace: true });
    }
  }, [status, location.pathname, navigate]);

  if (status === 'loading') {
    return (
      <main className="login-shell" aria-label="Loading Sentinel AI">
        <div className="login-panel">
          <div className="skeleton" />
          <div className="skeleton" />
        </div>
      </main>
    );
  }

  if (status === 'unauthenticated') {
    return <LoginPage />;
  }

  return (
    <Routes>
      <Route element={<Layout />}>
        <Route path="/" element={<DashboardPage />} />
        <Route path="/live" element={<LiveMonitoringPage />} />
        <Route path="/cameras" element={<CamerasPage />} />
        <Route path="/zones" element={<ZonesPage />} />
        <Route path="/alerts" element={<AlertsPage />} />
        <Route path="/recordings" element={<RecordingsPage />} />
        <Route path="/analytics" element={<AnalyticsPage />} />
        <Route path="/health" element={<SystemHealthPage />} />
        <Route
          path="/users"
          element={
            <AdminOnlyRoute>
              <UsersPage />
            </AdminOnlyRoute>
          }
        />
        <Route path="/demo" element={<DemoModePage />} />
        <Route path="/settings" element={<SettingsPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}

interface ErrorBoundaryState {
  hasError: boolean;
  message: string;
}

class AppErrorBoundary extends Component<{ children: ReactNode }, ErrorBoundaryState> {
  state: ErrorBoundaryState = { hasError: false, message: '' };

  static getDerivedStateFromError(error: unknown): ErrorBoundaryState {
    return {
      hasError: true,
      message: error instanceof Error ? error.message : 'Unexpected interface error.',
    };
  }

  componentDidCatch(_error: unknown, _info: ErrorInfo) {
    // Error captured by boundary fallback UI
  }

  render() {
    if (this.state.hasError) {
      return (
        <main className="login-shell" aria-label="Application recovery">
          <div className="login-panel">
            <div className="notice-banner notice-banner--danger" role="alert">
              <span>Sentinel AI encountered an unexpected rendering error.</span>
            </div>
            <p className="panel__meta">{this.state.message}</p>
            <button
              type="button"
              className="btn btn--primary"
              onClick={() => window.location.reload()}
            >
              Reload console
            </button>
          </div>
        </main>
      );
    }
    return this.props.children;
  }
}

export function App() {
  return (
    <ThemeProvider>
      <AuthProvider>
        <EventsProvider>
          <BrowserRouter>
            <AppErrorBoundary>
              <AppRoutes />
            </AppErrorBoundary>
          </BrowserRouter>
        </EventsProvider>
      </AuthProvider>
    </ThemeProvider>
  );
}

export default App;
