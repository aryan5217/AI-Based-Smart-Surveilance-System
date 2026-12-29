import { useEffect, useRef, useState } from 'react';
import { Link, NavLink, Outlet, useLocation } from 'react-router-dom';
import {
  Activity,
  BarChart3,
  BellRing,
  Camera,
  Film,
  LayoutDashboard,
  LogOut,
  Menu,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Settings,
  Shield,
  Sun,
  Video,
  X,
} from 'lucide-react';
import { useAuth } from '../context/AuthContext';
import { useEvents } from '../context/EventsContext';
import { useTheme } from '../context/ThemeContext';
import { NotificationCenter } from './NotificationCenter';
import { StatusChip } from './StatusChip';

interface NavEntry {
  to: string;
  label: string;
  icon: typeof LayoutDashboard;
  end?: boolean;
  showBadge?: boolean;
}

const OPERATIONS_NAV: NavEntry[] = [
  { to: '/', label: 'Overview', icon: LayoutDashboard, end: true },
  { to: '/live', label: 'Live monitoring', icon: Video },
  { to: '/cameras', label: 'Cameras', icon: Camera },
  { to: '/alerts', label: 'Alerts', icon: BellRing, showBadge: true },
  { to: '/recordings', label: 'Recordings', icon: Film },
];

const SYSTEM_NAV: NavEntry[] = [
  { to: '/analytics', label: 'Analytics', icon: BarChart3 },
  { to: '/health', label: 'System health', icon: Activity },
  { to: '/settings', label: 'Settings', icon: Settings },
];

const ROUTE_TITLES: Record<string, string> = {
  '/': 'Overview',
  '/live': 'Live monitoring',
  '/cameras': 'Cameras',
  '/alerts': 'Alerts and incidents',
  '/recordings': 'Recording library',
  '/analytics': 'Analytics and reporting',
  '/health': 'System health',
  '/settings': 'Settings and governance',
};

export function Layout() {
  const { config, logout } = useAuth();
  const { connectionState, unreadCount } = useEvents();
  const { mode, toggleMode } = useTheme();
  const location = useLocation();
  const [collapsed, setCollapsed] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [isMobile, setIsMobile] = useState(() =>
    typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia('(max-width: 60rem)').matches
      : false,
  );
  const menuBtnRef = useRef<HTMLButtonElement>(null);
  const closeDrawerBtnRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return;
    const mq = window.matchMedia('(max-width: 60rem)');
    const onChange = (event: MediaQueryListEvent) => setIsMobile(event.matches);
    setIsMobile(mq.matches);
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);

  const pageTitle = ROUTE_TITLES[location.pathname] ?? 'Sentinel AI';

  useEffect(() => {
    document.title = `${pageTitle} — ${config?.app_name || 'Sentinel AI'}`;
  }, [pageTitle, config?.app_name]);

  useEffect(() => {
    if (!mobileOpen) return;
    closeDrawerBtnRef.current?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setMobileOpen(false);
        menuBtnRef.current?.focus();
      }
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [mobileOpen]);
  const sseTone =
    connectionState === 'live'
      ? 'success'
      : connectionState === 'reconnecting' || connectionState === 'connecting'
        ? 'warning'
        : 'neutral';
  const sseLabel =
    connectionState === 'live'
      ? 'Live events'
      : connectionState === 'reconnecting'
        ? 'Reconnecting'
        : connectionState === 'connecting'
          ? 'Connecting'
          : 'Offline';

  return (
    <div className={collapsed ? 'app-shell app-shell--collapsed' : 'app-shell'}>
      <a href="#main-content" className="skip-link">
        Skip to main content
      </a>

      {mobileOpen ? (
        <div
          className="sidebar-scrim"
          role="presentation"
          onClick={() => setMobileOpen(false)}
        />
      ) : null}

      <aside
        id="primary-sidebar"
        className={`sidebar${collapsed ? ' sidebar--collapsed' : ''}${
          mobileOpen ? ' sidebar--mobile-open' : ''
        }`}
        aria-label="Primary navigation"
        inert={isMobile && !mobileOpen}
      >
        <div className="sidebar__brand">
          <Link to="/" className="brand-mark" onClick={() => setMobileOpen(false)}>
            <Shield className="brand-mark__icon" size={22} strokeWidth={1.6} aria-hidden="true" />
            <span className="brand-mark__text">{config?.app_name || 'Sentinel AI'}</span>
          </Link>

          <button
            type="button"
            className="btn btn--ghost btn--icon desktop-collapse-btn"
            onClick={() => setCollapsed((prev) => !prev)}
            aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
            aria-controls="primary-sidebar"
            aria-expanded={!collapsed}
          >
            {collapsed ? (
              <PanelLeftOpen size={18} strokeWidth={1.6} aria-hidden="true" />
            ) : (
              <PanelLeftClose size={18} strokeWidth={1.6} aria-hidden="true" />
            )}
          </button>

          {mobileOpen ? (
            <button
              ref={closeDrawerBtnRef}
              type="button"
              className="btn btn--ghost btn--icon mobile-menu-btn"
              onClick={() => {
                setMobileOpen(false);
                menuBtnRef.current?.focus();
              }}
              aria-label="Close navigation menu"
            >
              <X size={18} strokeWidth={1.6} aria-hidden="true" />
            </button>
          ) : null}
        </div>

        <nav className="sidebar__nav" aria-label="Console sections">
          <div className="sidebar__group">
            <span className="sidebar__group-label">Operations</span>
            {OPERATIONS_NAV.map((item) => {
              const Icon = item.icon;
              return (
                <NavLink
                  key={item.to}
                  to={item.to}
                  end={item.end}
                  className="nav-link"
                  title={collapsed ? item.label : undefined}
                  onClick={() => setMobileOpen(false)}
                >
                  <Icon className="nav-link__icon" size={18} strokeWidth={1.6} aria-hidden="true" />
                  <span className="nav-link__label">{item.label}</span>
                  {item.showBadge && unreadCount > 0 ? (
                    <span className="nav-link__badge" aria-label={`${unreadCount} unread`}>
                      {unreadCount}
                    </span>
                  ) : null}
                </NavLink>
              );
            })}
          </div>

          <div className="sidebar__group">
            <span className="sidebar__group-label">Diagnostics</span>
            {SYSTEM_NAV.map((item) => {
              const Icon = item.icon;
              return (
                <NavLink
                  key={item.to}
                  to={item.to}
                  className="nav-link"
                  title={collapsed ? item.label : undefined}
                  onClick={() => setMobileOpen(false)}
                >
                  <Icon className="nav-link__icon" size={18} strokeWidth={1.6} aria-hidden="true" />
                  <span className="nav-link__label">{item.label}</span>
                </NavLink>
              );
            })}
          </div>
        </nav>

        <div className="sidebar__footer">
          <button
            type="button"
            className="nav-link"
            onClick={() => void logout()}
            title={collapsed ? 'Sign out' : undefined}
          >
            <LogOut className="nav-link__icon" size={18} strokeWidth={1.6} aria-hidden="true" />
            <span className="nav-link__label">Sign out</span>
          </button>
        </div>
      </aside>

      <div className="app-main-col">
        <header className="topbar">
          <div className="topbar__left">
            <button
              ref={menuBtnRef}
              type="button"
              className="btn btn--ghost btn--icon mobile-menu-btn"
              onClick={() => setMobileOpen(true)}
              aria-label="Open navigation menu"
              aria-controls="primary-sidebar"
              aria-expanded={mobileOpen}
            >
              <Menu size={18} strokeWidth={1.6} aria-hidden="true" />
            </button>
            <span className="topbar__title">{pageTitle}</span>
          </div>

          <div className="topbar__right">
            <span role="status" aria-live="polite">
              <StatusChip tone={sseTone} label={sseLabel} liveDot={connectionState === 'live'} />
            </span>

            <NotificationCenter />

            <button
              type="button"
              className="btn btn--ghost btn--icon"
              onClick={toggleMode}
              aria-label={mode === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
            >
              {mode === 'dark' ? (
                <Sun size={18} strokeWidth={1.6} aria-hidden="true" />
              ) : (
                <Moon size={18} strokeWidth={1.6} aria-hidden="true" />
              )}
            </button>
          </div>
        </header>

        <main id="main-content" className="main-content" tabIndex={-1}>
          <Outlet />
        </main>
      </div>
    </div>
  );
}
