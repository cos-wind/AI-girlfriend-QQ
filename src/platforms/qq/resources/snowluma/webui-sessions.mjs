// Local SnowLuma WebUI integration. This module never starts or attaches QQ.
import { createHash, randomBytes } from 'node:crypto';
import { readFileSync, writeFileSync, renameSync, unlinkSync } from 'node:fs';
import { resolve, join } from 'node:path';

export const SESSION_TTL_MS = 30 * 24 * 60 * 60 * 1000;
const BOOTSTRAP_TTL_MS = 24 * 60 * 60 * 1000;
const RENEW_INTERVAL_MS = 60 * 60 * 1000;
const digest = value => createHash('sha256').update(value).digest('hex');
const isToken = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);

/** Only token digests cross the disk boundary; passwords remain upstream-owned. */
export class PersistentWebuiSessions {
  constructor({ configDir = resolve('config'), now = Date.now, warn = console.warn } = {}) {
    this.file = join(configDir, 'atri-webui-sessions.json');
    this.credentials = join(configDir, 'webui.json');
    this.now = now;
    this.warn = warn;
    this.sessions = new Map();
    try {
      const raw = readFileSync(this.file, 'utf8');
      if (raw.length > 1024 * 1024) throw new Error('oversized');
      const data = JSON.parse(raw);
      if (data.version !== 1 || data.credentials !== this.fingerprint() || !Array.isArray(data.sessions)) return;
      for (const [key, info] of data.sessions) {
        if (isToken(key) && info && Number.isFinite(info.expiresAt) &&
            info.expiresAt > now() && typeof info.mustChangePassword === 'boolean') {
          this.sessions.set(key, { expiresAt: info.expiresAt, mustChangePassword: info.mustChangePassword });
        }
      }
    } catch (error) {
      this.sessions.clear();
      if (error.code !== 'ENOENT') warn('SnowLuma 网页会话缓存无法读取，请重新登录管理面板。');
    }
  }

  fingerprint() {
    return digest(readFileSync(this.credentials));
  }

  // Commit before changing memory: a failed logout must never report success.
  commit(next) {
    const temporary = `${this.file}.${randomBytes(8).toString('hex')}.tmp`;
    try {
      writeFileSync(temporary, JSON.stringify({ version: 1, credentials: this.fingerprint(),
        sessions: [...next] }), { encoding: 'utf8', mode: 0o600, flag: 'wx' });
      renameSync(temporary, this.file);
    } catch {
      throw new Error('无法保存 SnowLuma 网页登录状态，请检查 config 目录权限。');
    } finally {
      try { unlinkSync(temporary); } catch {}
    }
    this.sessions = next;
  }

  set(token, info) {
    if (!isToken(token)) throw new Error('Invalid WebUI session token');
    const next = new Map(this.sessions);
    next.set(digest(token), { expiresAt: this.now() + (info.mustChangePassword ? BOOTSTRAP_TTL_MS : SESSION_TTL_MS),
      mustChangePassword: Boolean(info.mustChangePassword) });
    this.commit(next);
    return this;
  }

  get(token) {
    if (!isToken(token)) return undefined;
    const key = digest(token), info = this.sessions.get(key);
    if (!info || this.now() >= info.expiresAt) return undefined;
    if (!info.mustChangePassword && info.expiresAt < this.now() + SESSION_TTL_MS - RENEW_INTERVAL_MS) {
      const renewed = { ...info, expiresAt: this.now() + SESSION_TTL_MS };
      const next = new Map(this.sessions);
      next.set(key, renewed);
      try { this.commit(next); return renewed; }
      catch { this.warn('SnowLuma 网页会话暂时无法续期；现有会话仍可使用。'); }
    }
    return info;
  }

  delete(token) {
    if (!isToken(token)) return false;
    const next = new Map(this.sessions), removed = next.delete(digest(token));
    if (removed) this.commit(next);
    return removed;
  }

  clear() {
    const next = new Map();
    try { this.commit(next); } finally { this.sessions = next; }
  }

  retain(token) {
    const key = isToken(token) ? digest(token) : '', info = this.sessions.get(key);
    const next = info && info.expiresAt > this.now() ? new Map([[key, info]]) : new Map();
    try { this.commit(next); } finally { this.sessions = next; }
  }

  purgeExpired(now = this.now()) {
    const next = new Map([...this.sessions].filter(([, info]) => info.expiresAt > now));
    if (next.size !== this.sessions.size) this.commit(next);
  }
}
