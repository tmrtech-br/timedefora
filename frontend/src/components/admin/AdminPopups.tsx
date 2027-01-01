'use client';
import Link from 'next/link';
import { X } from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';
import { useDialogOpen } from '@/components/Toaster';
import { get } from '@/lib/api';
import styles from './AdminPopups.module.css';

type Item = { id: string; kind: string; title: string; text: string; link: string; at: string };
type Feed = { now: string; sticky: boolean; items: Item[] };
type Store = { since: string; sticky: boolean; seen: string[]; queue: Item[] };

export const POPUP_POLL_MS = 30_000;
export const POPUP_AUTO_CLOSE_MS = 5_000;
const VISIBLE = 4;       // empilhados na tela
const VISIBLE_PHONE = 2; // no celular, para não cobrir a tela
const PHONE = '(max-width: 640px)';
const QUEUE_MAX = 20;    // os mais antigos saem da fila
const SEEN_MAX = 200;

const ACTIONS: Record<string, string> = { incident: 'Ver incidente', console: 'Analisar console', game: 'Analisar jogo', streamer_application: 'Ver candidatura' };

const storageKey = (userId: string) => `lp_admin_popups:${userId}`;
const EMPTY: Store = { since: '', sticky: false, seen: [], queue: [] };

// Sem armazenamento (modo privado, cota cheia) o estado vive só na memória da aba.
const memory = new Map<string, Store>();
function read(key: string): Store {
  try {
    const saved = JSON.parse(localStorage.getItem(key) || 'null');
    if (saved && Array.isArray(saved.seen) && Array.isArray(saved.queue)) return { ...EMPTY, ...saved };
  } catch { /* valor inválido ou armazenamento indisponível */ }
  return memory.get(key) ?? EMPTY;
}
function write(key: string, store: Store) {
  memory.set(key, store);
  try { localStorage.setItem(key, JSON.stringify(store)); } catch { /* segue só na memória */ }
}

function Popup({ item, sticky, covered, onClose }: { item: Item; sticky: boolean; covered: boolean; onClose: (id: string) => void }) {
  useEffect(() => {
    if (sticky || covered) return undefined;   // coberto por uma janela, o aviso não pode sumir sem ser visto
    const timer = setTimeout(() => onClose(item.id), POPUP_AUTO_CLOSE_MS);
    return () => clearTimeout(timer);
  }, [item.id, sticky, covered, onClose]);
  return (
    <div className={styles.popup} data-kind={item.kind}>
      <div className={styles.content}>
        <b>{item.title}</b>
        <span>{item.text}</span>
        <Link className={`btn sm primary ${styles.action}`} href={item.link} onClick={() => onClose(item.id)}>{ACTIONS[item.kind] ?? 'Abrir'}</Link>
      </div>
      <button type="button" className={styles.close} aria-label={`Fechar aviso: ${item.title}`} onClick={() => onClose(item.id)}>
        <X size={16} aria-hidden />
      </button>
    </div>
  );
}

/** Avisos empilhados para admin e superadmin (card 501). O servidor decide o que cada pessoa pode ver. */
export default function AdminPopups({ userId }: { userId: string }) {
  const key = storageKey(userId);
  const [store, setStore] = useState<Store>(EMPTY);
  // Em JS, e não só em CSS: o aviso que não aparece não pode começar a contar os 5 segundos.
  const [phone, setPhone] = useState(false);
  const covered = useDialogOpen();
  useEffect(() => {
    const media = window.matchMedia(PHONE);
    const sync = () => setPhone(media.matches);
    sync();
    media.addEventListener('change', sync);
    return () => media.removeEventListener('change', sync);
  }, []);

  const update = useCallback((change: (current: Store) => Store) => {
    const next = change(read(key));
    write(key, next);
    setStore(next);
  }, [key]);

  useEffect(() => {
    let alive = true;
    let busy = false;
    const poll = async () => {
      if (busy || document.visibilityState !== 'visible') return;
      busy = true;
      try {
        const { since } = read(key);
        const feed = await get<Feed>(`/admin/popup-alerts${since ? `?since=${encodeURIComponent(since)}` : ''}`);
        if (alive && feed?.now && Array.isArray(feed.items)) {
          update((current) => {
            const known = new Set(current.seen);
            const fresh = feed.items.filter((item) => !known.has(item.id));
            return {
              since: feed.now,
              sticky: feed.sticky,
              seen: [...current.seen, ...fresh.map((item) => item.id)].slice(-SEEN_MAX),
              queue: [...current.queue, ...fresh].slice(-QUEUE_MAX),
            };
          });
        }
      } catch { /* aviso é acessório: tenta de novo no próximo ciclo */ } finally {
        busy = false;
      }
    };
    setStore(read(key));
    void poll();
    const timer = setInterval(poll, POPUP_POLL_MS);
    // Fechar em uma aba fecha nas outras.
    const onStorage = (event: StorageEvent) => { if (event.key === key) setStore(read(key)); };
    document.addEventListener('visibilitychange', poll);
    window.addEventListener('storage', onStorage);
    return () => {
      alive = false;
      clearInterval(timer);
      document.removeEventListener('visibilitychange', poll);
      window.removeEventListener('storage', onStorage);
    };
  }, [key, update]);

  const close = useCallback((id: string) => update((current) => ({ ...current, queue: current.queue.filter((item) => item.id !== id) })), [update]);
  const visible = phone ? VISIBLE_PHONE : VISIBLE;
  const waiting = store.queue.length - Math.min(store.queue.length, visible);

  return (
    <div className={styles.stack} role="region" aria-label="Avisos do administrador" aria-live="polite">
      <div className={styles.list}>
        {store.queue.slice(0, visible).map((item) => <Popup key={item.id} item={item} sticky={store.sticky} covered={covered} onClose={close} />)}
      </div>
      {store.queue.length > 1 && (
        <div className={styles.footer}>
          {waiting > 0 && <span>{waiting === 1 ? 'Mais 1 aviso' : `Mais ${waiting} avisos`}</span>}
          <button type="button" className="btn sm" onClick={() => update((current) => ({ ...current, queue: [] }))}>Fechar todos</button>
        </div>
      )}
    </div>
  );
}
