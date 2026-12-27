'use client';
import Link from 'next/link';
import { useEffect, useRef, useState } from 'react';
import { ArrowRight, CheckCircle2, Gamepad2, Keyboard, Maximize } from 'lucide-react';
import InputTester from '@/components/InputTester';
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

const STEPS = 3;
/** Celular ou tablet: toque é a entrada principal. */
function useTouchDevice() {
  const [touch, setTouch] = useState(false);
  useEffect(() => { setTouch(Boolean(window.matchMedia?.('(hover: none) and (pointer: coarse)').matches)); }, []);
  return touch;
}

function Notice({ controlsLink, onBack, onAccept }: { controlsLink: boolean; onBack: () => void; onAccept: (hide: boolean) => void }) {
  const [step, setStep] = useState(1);
  const [hide, setHide] = useState(false);
  const pad = useGamepadConnected();
  const touch = useTouchDevice();
  const heading = useRef<HTMLHeadingElement>(null);
  const moved = useRef(false);
  const title = step === 2 ? 'Teste os botões' : step === 3 ? 'Jogue em tela cheia' : pad ? 'Controle detectado' : TITLE;
  // Troca de passo: o foco volta ao título para teclado e leitor de tela acompanharem.
  useEffect(() => { if (moved.current) heading.current?.focus(); }, [step]);
  const go = (next: number) => { moved.current = true; setStep(next); };

  // O foco vai para o título: em tela baixa, focar o botão abriria o aviso já rolado.
  const head = <>
    <span id="controller-guide-step" className={styles.step}>Passo {step} de {STEPS}</span>
    <h2 ref={heading} className={styles.title} tabIndex={-1} data-autofocus aria-describedby="controller-guide-step">{title}</h2>
  </>;
  const footer = <>
    <Switch className={styles.check} checked={hide} onChange={setHide} label="Não mostrar este aviso de novo" />
    <div className={`${styles.actions}${step === STEPS ? ` ${styles.last}` : ''}${step === 2 ? ` ${styles.pinned}` : ''}`}>
      <button type="button" className="btn" onClick={() => (step === 1 ? onBack() : go(step - 1))}>Voltar</button>
      {step < STEPS ? <>
        <button type="button" className="btn" onClick={() => onAccept(hide)}>Pular</button>
        <button type="button" className="btn primary" onClick={() => go(step + 1)}>Próximo<ArrowRight size={17} aria-hidden /></button>
      </> : <button type="button" className="btn primary" onClick={() => onAccept(hide)}><Gamepad2 size={17} aria-hidden />Entendi</button>}
    </div>
  </>;

  return (
    <ModalShell title={title} hideTitle className={styles.dialog} onClose={onBack} allowEscape showCloseButton={false}>
      {step === 1 ? <div className={styles.layout}>
        <div className={styles.art} aria-hidden="true">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src="/aviso-controle.webp" alt="" width={640} height={640} />
        </div>
        <div className={styles.body}>
          <span className={`${styles.badge}${pad ? ` ${styles.connected}` : ''}`}>
            {pad ? <CheckCircle2 size={14} aria-hidden /> : <Gamepad2 size={14} aria-hidden />}{pad ? 'CONTROLE CONECTADO' : 'RECOMENDADO'}
          </span>
          {head}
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
          {footer}
        </div>
      </div> : <div className={styles.body}>
        {head}
        {step === 2 ? <>
          <p className={styles.text}>Aperte cada botão e veja se ele acende aqui. Nada é enviado ao console neste teste.</p>
          <div className={styles.tester}><InputTester mode="gamepad" /></div>
          {!pad && controlsLink && <Link className={styles.tip} href="/controles" target="_blank" rel="noopener noreferrer">
            <span className={styles.tipIcon}><Keyboard size={20} aria-hidden /></span>
            <span>Vai jogar no teclado? Confira as teclas.</span>
            <ArrowRight className={styles.arrow} size={18} aria-hidden />
          </Link>}
        </> : <>
          <p className={styles.text}>{touch
            ? 'Na tela do jogo, vire o aparelho na horizontal e toque em "Tela cheia".'
            : 'Na tela do jogo, clique em "Tela cheia" ou use Alt + F9. Para sair, aperte Esc.'}</p>
          <div className={styles.tip}>
            <span className={styles.tipIcon}><Maximize size={20} aria-hidden /></span>
            <span>Com o jogo em tela cheia, a imagem fica maior.</span>
          </div>
        </>}
        {footer}
      </div>}
    </ModalShell>
  );
}

/**
 * Card 510/565: guia antes da primeira partida (controle, teste dos botões, tela cheia) na sala de espera.
 * `open` só é verdadeiro enquanto o tempo contratado ainda não conta, para a leitura nunca gastar minutos pagos.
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
