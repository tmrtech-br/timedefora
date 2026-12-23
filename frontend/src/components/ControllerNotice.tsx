'use client';
import Link from 'next/link';
import { useEffect, useState } from 'react';
import { ArrowRight, CheckCircle2, Gamepad2, Keyboard } from 'lucide-react';
import { ModalShell, Switch } from '@/components/ui';
import styles from './ControllerNotice.module.css';

/** Preferência só deste navegador; o sufixo muda se o aviso mudar a ponto de precisar reaparecer. */
export const CONTROLLER_NOTICE_KEY = 'lp_controller_notice_v1';
const TITLE = 'Para a melhor experiência, use um controle';

/** O navegador só informa o controle depois do primeiro botão apertado nesta aba. */
function useGamepadConnected() {
  const [connected, setConnected] = useState(false);
  useEffect(() => {
    const check = () => setConnected(Array.from(navigator.getGamepads?.() ?? []).some(Boolean));
    check();
    window.addEventListener('gamepadconnected', check);
    window.addEventListener('gamepaddisconnected', check);
    const timer = window.setInterval(check, 1000);
    return () => {
      window.removeEventListener('gamepadconnected', check);
      window.removeEventListener('gamepaddisconnected', check);
      window.clearInterval(timer);
    };
  }, []);
  return connected;
}

function Notice({ controlsLink, onBack, onAccept }: { controlsLink: boolean; onBack: () => void; onAccept: (hide: boolean) => void }) {
  const [hide, setHide] = useState(false);
  const pad = useGamepadConnected();
  const title = pad ? 'Controle detectado' : TITLE;
  return (
    <ModalShell title={title} hideTitle className={styles.dialog} onClose={onBack} allowEscape showCloseButton={false}>
      <div className={styles.layout}>
        <div className={styles.art} aria-hidden="true">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src="/aviso-controle.webp" alt="" width={640} height={640} />
        </div>
        <div className={styles.body}>
          <span className={`${styles.badge}${pad ? ` ${styles.connected}` : ''}`}>
            {pad ? <CheckCircle2 size={14} aria-hidden /> : <Gamepad2 size={14} aria-hidden />}{pad ? 'CONTROLE CONECTADO' : 'RECOMENDADO'}
          </span>
          {/* O foco vai para o título: em tela baixa, focar o botão abriria o aviso já rolado. */}
          <h2 className={styles.title} tabIndex={-1} data-autofocus>{title}</h2>
          {pad ? <p className={styles.ready} role="status">Controle detectado. Tudo certo para jogar.</p> : <>
            <p className={styles.text}>Teclado e mouse funcionam, mas alguns jogos mudam os comandos conforme a situação (por exemplo, a pé e no carro), e o teclado não acompanha essa troca.</p>
            <div className={styles.tip}>
              <span className={styles.tipIcon}><Gamepad2 size={20} aria-hidden /></span>
              <span>Conecte um controle ao seu computador ou celular antes de entrar.</span>
              <em className={styles.plug}>Plug &amp; Play</em>
            </div>
            {controlsLink && <Link className={styles.tip} href="/controles" target="_blank" rel="noopener noreferrer">
              <span className={styles.tipIcon}><Keyboard size={20} aria-hidden /></span>
              <span>Sem controle? Confira as teclas em &quot;Teclado e mouse&quot; no menu.</span>
              <ArrowRight className={styles.arrow} size={18} aria-hidden />
            </Link>}
          </>}
          <Switch className={styles.check} checked={hide} onChange={setHide} label="Não mostrar este aviso de novo" />
          <div className={styles.actions}>
            <button type="button" className="btn" onClick={onBack}>Voltar</button>
            <button type="button" className="btn primary" onClick={() => onAccept(hide)}><Gamepad2 size={17} aria-hidden />Entendi</button>
          </div>
        </div>
      </div>
    </ModalShell>
  );
}

/**
 * Card 510: aviso "use um controle" na sala de espera. `open` só é verdadeiro enquanto o tempo contratado
 * ainda não conta, para a leitura nunca gastar minutos pagos.
 */
export default function ControllerNotice({ open, controlsLink }: { open: boolean; controlsLink: boolean }) {
  const [wanted, setWanted] = useState(false);
  useEffect(() => {
    try { setWanted(localStorage.getItem(CONTROLLER_NOTICE_KEY) !== 'hidden'); } catch { setWanted(true); }
  }, []);
  if (!open || !wanted) return null;
  return <Notice controlsLink={controlsLink} onBack={() => setWanted(false)} onAccept={(hide) => {
    if (hide) { try { localStorage.setItem(CONTROLLER_NOTICE_KEY, 'hidden'); } catch { /* armazenamento indisponível */ } }
    setWanted(false);
  }} />;
}
