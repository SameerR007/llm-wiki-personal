/** Shorten a path in the middle: keeps the root and as many trailing folders as fit. */
export function middlePath(path: string, max = 48): string {
  if (!path || path.length <= max) return path;
  const sep = path.includes('\\') && !path.includes('/') ? '\\' : '/';
  const parts = path.split(sep);
  const head = parts.slice(0, parts[0] === '' ? 2 : 1).join(sep); // "/Users" or "C:"
  const tail: string[] = [];
  for (let i = parts.length - 1; i >= (parts[0] === '' ? 2 : 1); i--) {
    const next = [parts[i], ...tail].join(sep);
    if (head.length + 3 + next.length > max && tail.length > 0) break;
    tail.unshift(parts[i]);
  }
  const t = tail.join(sep);
  if (head.length + 3 + t.length > max) return '…' + t.slice(-(max - 1));
  return `${head}${sep}…${sep}${t}`;
}

/** "just now", "5 min ago", "3 h ago", "2 days ago", or a date. */
export function timeAgo(iso: string | null | undefined, now = Date.now()): string | null {
  if (!iso) return null;
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return null;
  const s = Math.max(0, Math.round((now - t) / 1000));
  if (s < 45) return 'just now';
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min ago`;
  const h = Math.round(m / 60);
  if (h < 24) return `${h} h ago`;
  const d = Math.round(h / 24);
  if (d < 14) return `${d} day${d === 1 ? '' : 's'} ago`;
  return new Date(t).toLocaleDateString();
}

/** Split a file path into its folder and name, for "folder/ name" display. */
export function splitPath(p: string): { dir: string; name: string } {
  const i = p.lastIndexOf('/');
  return i < 0 ? { dir: '', name: p } : { dir: p.slice(0, i + 1), name: p.slice(i + 1) };
}
