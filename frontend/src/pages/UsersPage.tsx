import { useCallback, useEffect, useState } from 'react';
import { Edit3, RefreshCw, Trash2, UserPlus } from 'lucide-react';
import { api } from '../api/client';
import { Modal } from '../components/Modal';
import { StatusChip } from '../components/StatusChip';
import { useAuth } from '../context/AuthContext';
import type { CameraItem, UserAccount, UserRole } from '../types/api';

const ROLES: { value: UserRole; label: string; description: string }[] = [
  {
    value: 'admin',
    label: 'Administrator',
    description: 'Full system configuration, cameras, zones, notifications, and user management',
  },
  {
    value: 'operator',
    label: 'Security Operator',
    description: 'Live monitoring, camera activation, alert acknowledgement, resolution notes, and exports',
  },
  {
    value: 'viewer',
    label: 'Viewer (Read-only)',
    description: 'Read-only access strictly limited to explicitly permitted cameras, recordings, and reports',
  },
];

function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === 'AbortError';
}

export function UsersPage() {
  const { user: currentUser } = useAuth();
  const [users, setUsers] = useState<UserAccount[]>([]);
  const [primaryAdmin, setPrimaryAdmin] = useState('Admin');
  const [cameras, setCameras] = useState<CameraItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [modalError, setModalError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [modalOpen, setModalOpen] = useState(false);
  const [editingUser, setEditingUser] = useState<UserAccount | null>(null);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [role, setRole] = useState<UserRole>('viewer');
  const [isActive, setIsActive] = useState(true);
  const [allowedCameras, setAllowedCameras] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<UserAccount | null>(null);

  const loadData = useCallback(async (signal?: AbortSignal) => {
    setError(null);
    try {
      const [usersRes, camsRes] = await Promise.all([
        api.getUsers(signal),
        api.getCameras(signal),
      ]);
      setUsers(usersRes.users);
      setPrimaryAdmin(usersRes.primary_admin);
      setCameras(camsRes.cameras);
    } catch (err) {
      if (isAbortError(err)) return;
      setError(err instanceof Error ? err.message : 'Unable to load user accounts');
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void loadData(controller.signal);
    return () => controller.abort();
  }, [loadData]);

  const openCreateModal = () => {
    setEditingUser(null);
    setUsername('');
    setPassword('');
    setRole('viewer');
    setIsActive(true);
    setAllowedCameras(cameras[0] ? [cameras[0].name] : []);
    setModalError(null);
    setModalOpen(true);
  };

  const openEditModal = (account: UserAccount) => {
    setEditingUser(account);
    setUsername(account.username);
    setPassword('');
    setRole(account.role);
    setIsActive(account.is_active);
    setAllowedCameras(account.allowed_cameras);
    setModalError(null);
    setModalOpen(true);
  };

  const toggleAllowedCamera = (camName: string) => {
    setAllowedCameras((prev) =>
      prev.includes(camName) ? prev.filter((c) => c !== camName) : [...prev, camName],
    );
  };

  const handleSave = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setSaving(true);
    setModalError(null);
    setNotice(null);
    try {
      if (editingUser) {
        const res = await api.updateUser(editingUser.id, {
          role,
          is_active: isActive,
          allowed_cameras: role === 'viewer' ? allowedCameras : [],
          password: password.trim() ? password : undefined,
        });
        setNotice(
          res.sessions_revoked
            ? `Updated "${res.user.username}" and revoked active sessions.`
            : `Updated "${res.user.username}".`,
        );
      } else {
        const res = await api.createUser({
          username: username.trim(),
          password,
          role,
          is_active: isActive,
          allowed_cameras: role === 'viewer' ? allowedCameras : [],
        });
        setNotice(`Created ${res.user.role} account "${res.user.username}".`);
      }
      setModalOpen(false);
      await loadData();
    } catch (err) {
      setModalError(err instanceof Error ? err.message : 'Unable to save user');
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async () => {
    if (!deleteTarget) return;
    setDeleting(true);
    setModalError(null);
    try {
      await api.deleteUser(deleteTarget.id);
      setNotice(`Deleted user "${deleteTarget.username}" and revoked active sessions.`);
      setDeleteTarget(null);
      await loadData();
    } catch (err) {
      setModalError(err instanceof Error ? err.message : 'Unable to delete user');
    } finally {
      setDeleting(false);
    }
  };

  const editingSelf = editingUser !== null && currentUser?.id === editingUser.id;

  return (
    <>
      <div className="page-header">
        <div>
          <h1 className="page-header__title">Users and access control</h1>
          <p className="page-header__subtitle">
            Role-based access control across Administrator, Security Operator, and scoped Viewer accounts
          </p>
        </div>
        <div className="page-header__actions">
          <button type="button" className="btn" onClick={() => void loadData()}>
            <RefreshCw size={15} strokeWidth={1.6} aria-hidden="true" />
            Refresh
          </button>
          <button type="button" className="btn btn--primary" onClick={openCreateModal}>
            <UserPlus size={15} strokeWidth={1.6} aria-hidden="true" />
            Add user
          </button>
        </div>
      </div>

      {error ? (
        <div className="notice-banner notice-banner--danger" role="alert">
          <span>{error}</span>
        </div>
      ) : null}

      {notice ? (
        <div className="notice-banner" role="status">
          <span>{notice}</span>
        </div>
      ) : null}

      <section className="panel" aria-labelledby="rbac-roles-heading">
        <div className="panel__header">
          <h2 id="rbac-roles-heading" className="panel__title">
            Primary administrator &amp; role matrix
          </h2>
          <span className="panel__meta mono">Env admin: {primaryAdmin}</span>
        </div>
        <div className="panel__body">
          <dl className="kv-list">
            {ROLES.map((item) => (
              <div key={item.value} className="kv-item">
                <dt>{item.label}</dt>
                <dd>{item.description}</dd>
              </div>
            ))}
          </dl>
        </div>
      </section>

      <section className="panel" aria-labelledby="managed-users-heading">
        <div className="panel__header">
          <h2 id="managed-users-heading" className="panel__title">
            Managed user accounts
          </h2>
          <span className="panel__meta mono">{users.length} accounts</span>
        </div>

        {loading ? (
          <div className="skeleton-stack" role="status" aria-busy="true">
            <span className="visually-hidden">Loading user accounts</span>
            <div className="skeleton" />
            <div className="skeleton" />
          </div>
        ) : users.length === 0 ? (
          <div className="state-box">
            <p className="state-box__title">No managed accounts yet</p>
            <p className="state-box__desc">
              Create Security Operator or scoped Viewer accounts. Passwords are stored using scrypt hashes and session tokens are automatically revoked on permission changes.
            </p>
          </div>
        ) : (
          <div className="table-wrap">
            <table className="data-table" aria-labelledby="managed-users-heading">
              <thead>
                <tr>
                  <th scope="col">Username</th>
                  <th scope="col">Role</th>
                  <th scope="col">Status</th>
                  <th scope="col">Camera scope</th>
                  <th scope="col">Updated</th>
                  <th scope="col" className="align-right">Actions</th>
                </tr>
              </thead>
              <tbody>
                {users.map((account) => {
                  const isSelf = currentUser?.id === account.id;
                  return (
                    <tr key={account.id}>
                      <td className="mono">{account.username}</td>
                      <td>
                        <StatusChip
                          tone={
                            account.role === 'admin'
                              ? 'info'
                              : account.role === 'operator'
                                ? 'warning'
                                : 'neutral'
                          }
                          label={account.role}
                        />
                      </td>
                      <td>
                        <StatusChip
                          tone={account.is_active ? 'success' : 'danger'}
                          label={account.is_active ? 'Active' : 'Deactivated'}
                        />
                      </td>
                      <td className="panel__meta">
                        {account.role === 'viewer'
                          ? account.allowed_cameras.length > 0
                            ? account.allowed_cameras.join(', ')
                            : 'No cameras permitted'
                          : 'All configured cameras'}
                      </td>
                      <td className="mono">{account.updated_at || '-'}</td>
                      <td>
                        <div className="table-actions">
                          <button
                            type="button"
                            className="btn btn--sm"
                            aria-label={`Edit ${account.username}`}
                            onClick={() => openEditModal(account)}
                          >
                            <Edit3 size={14} strokeWidth={1.6} aria-hidden="true" />
                            Edit
                          </button>
                          <button
                            type="button"
                            className="btn btn--sm btn--danger"
                            disabled={isSelf}
                            aria-label={`Delete ${account.username}`}
                            onClick={() => {
                              setModalError(null);
                              setDeleteTarget(account);
                            }}
                          >
                            <Trash2 size={14} strokeWidth={1.6} aria-hidden="true" />
                            Delete
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <Modal
        isOpen={modalOpen}
        title={editingUser ? `Edit user: ${editingUser.username}` : 'Create user account'}
        size="md"
        onClose={() => setModalOpen(false)}
      >
        <form className="meter-list" onSubmit={(e) => void handleSave(e)}>
          {modalError ? (
            <div className="notice-banner notice-banner--danger" role="alert">
              <span>{modalError}</span>
            </div>
          ) : null}

          <div className="form-grid form-grid--2">
            <div className="field">
              <label htmlFor="user-username" className="field__label">
                Username
              </label>
              <input
                id="user-username"
                type="text"
                className="input"
                required
                minLength={3}
                maxLength={40}
                value={username}
                disabled={Boolean(editingUser)}
                onChange={(e) => setUsername(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="user-role" className="field__label">
                Role
              </label>
              <select
                id="user-role"
                className="select"
                value={role}
                disabled={editingSelf}
                onChange={(e) => setRole(e.target.value as UserRole)}
              >
                <option value="admin">Administrator</option>
                <option value="operator">Security Operator</option>
                <option value="viewer">Viewer (Read-only)</option>
              </select>
            </div>
          </div>

          <div className="field">
            <label htmlFor="user-password" className="field__label">
              {editingUser ? 'New password (leave blank to keep current)' : 'Password (min 8 characters)'}
            </label>
            <input
              id="user-password"
              type="password"
              className="input"
              required={!editingUser}
              minLength={!editingUser || password.length > 0 ? 8 : undefined}
              maxLength={128}
              autoComplete="new-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </div>

          <label className="checkbox-row">
            <input
              type="checkbox"
              checked={isActive}
              disabled={editingSelf}
              onChange={(e) => setIsActive(e.target.checked)}
            />
            <span>Account active (uncheck to deactivate and immediately revoke active sessions)</span>
          </label>

          {role === 'viewer' ? (
            <fieldset className="fieldset-clean">
              <legend className="field__label">Permitted cameras for Viewer</legend>
              {cameras.length === 0 ? (
                <p className="panel__meta">No cameras configured yet.</p>
              ) : (
                <div className="checkbox-grid">
                  {cameras.map((cam) => (
                    <label key={cam.name} className="checkbox-row">
                      <input
                        type="checkbox"
                        checked={allowedCameras.includes(cam.name)}
                        onChange={() => toggleAllowedCamera(cam.name)}
                      />
                      <span>{cam.name}</span>
                    </label>
                  ))}
                </div>
              )}
            </fieldset>
          ) : null}

          <p className="panel__meta">
            Changing a user&apos;s role, permitted cameras, active state, or password revokes all active sessions for that account immediately.
          </p>

          <div className="table-actions">
            <button type="button" className="btn" onClick={() => setModalOpen(false)}>
              Cancel
            </button>
            <button type="submit" className="btn btn--primary" disabled={saving}>
              {saving ? 'Saving' : editingUser ? 'Save changes' : 'Create account'}
            </button>
          </div>
        </form>
      </Modal>

      <Modal
        isOpen={Boolean(deleteTarget)}
        title="Delete user account"
        size="sm"
        onClose={() => setDeleteTarget(null)}
        footer={
          <>
            <button type="button" className="btn" onClick={() => setDeleteTarget(null)}>
              Cancel
            </button>
            <button
              type="button"
              className="btn btn--danger"
              disabled={deleting}
              onClick={() => void handleDelete()}
            >
              {deleting ? 'Deleting' : 'Delete user'}
            </button>
          </>
        }
      >
        <div className="meter-list">
          {modalError ? (
            <div className="notice-banner notice-banner--danger" role="alert">
              <span>{modalError}</span>
            </div>
          ) : null}
          <p>
            Permanently remove user <strong>{deleteTarget?.username}</strong> and revoke any active sessions?
          </p>
        </div>
      </Modal>
    </>
  );
}
