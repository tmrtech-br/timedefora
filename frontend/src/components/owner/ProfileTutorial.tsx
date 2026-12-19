import { ImageOff, Lock } from 'lucide-react';
import styles from './ProfileTutorial.module.css';

/**
 * Capturas reais das telas do console (card 387). Enquanto o arquivo não existir em /public/tutoriais, o espaço fica
 * marcado e nenhuma tela é inventada. Para ativar: coloque a imagem e informe o caminho aqui.
 */
export const PROFILE_SHOTS: { consoleName: string | null; psnName: string | null } = { consoleName: null, psnName: null };

function Shot({ src, alt, pendingText }: { src: string | null; alt: string; pendingText: string }) {
  return <figure className={styles.shot}>
    {/* eslint-disable-next-line @next/next/no-img-element */}
    {src ? <img src={src} alt={alt} loading="lazy" /> : <div className={styles.pending} role="img" aria-label={pendingText}><ImageOff size={22} aria-hidden="true" /><span>{pendingText}</span></div>}
  </figure>;
}

/** Onde achar cada nome do perfil do console. */
export default function ProfileTutorial({ platform }: { platform: string }) {
  const name = platform === 'PS4' ? 'PS4' : 'PS5';
  return <ol className={styles.tutorial} aria-label="Onde encontrar os nomes do perfil">
    <li className={styles.item}>
      <h4>1. Nome na barra do console</h4>
      <p>É o nome que aparece ao lado do seu avatar, no canto superior da tela inicial do {name}. Copie exatamente igual, com maiúsculas, acentos e símbolos.</p>
      <Shot src={PROFILE_SHOTS.consoleName} alt={`Tela inicial do ${name} com o nome do perfil destacado`} pendingText={`Captura da tela inicial do ${name} em breve`} />
    </li>
    <li className={styles.item}>
      <h4>2. Nome na PSN (Online ID)</h4>
      <p>É o ID online da conta PlayStation, que pode ser diferente do nome da barra. No {name}, confira em Configurações › Usuários e contas › Conta › Perfil.</p>
      <Shot src={PROFILE_SHOTS.psnName} alt={`Tela de perfil do ${name} com o ID online destacado`} pendingText={`Captura do perfil da conta no ${name} em breve`} />
    </li>
  </ol>;
}

/** Aviso exibido no lugar do formulário enquanto o vínculo Sony/PlayStation App não está concluído. */
export function ProfileLocked({ reason }: { reason: string }) {
  return <p className={styles.locked} role="status"><Lock size={16} aria-hidden="true" /><span>{reason}</span></p>;
}
