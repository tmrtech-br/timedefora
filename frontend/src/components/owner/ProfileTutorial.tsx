import { Lock } from 'lucide-react';
import Ps5ProfileIllustration from './Ps5ProfileIllustration';
import styles from './ProfileTutorial.module.css';

const PS5_PATH = ['Menu inicial do PS5', 'navegue até a foto do seu perfil', 'selecione a foto do perfil', 'Perfil'];

/** Selo numerado que liga cada passo do tutorial ao campo do formulário (mesmo número, cor e estilo de traço). */
export function ProfileMark({ n }: { n: 1 | 2 }) {
  return <span className={`${styles.mark} ${n === 1 ? styles.markRed : styles.markAmber}`} aria-hidden="true">{n}</span>;
}

/** Onde achar cada nome do perfil do console (card 387). Expansor nativo: teclado e leitor de tela sem JavaScript extra. */
export default function ProfileTutorial({ platform }: { platform: string }) {
  const ps5 = platform !== 'PS4';
  const name = ps5 ? 'PS5' : 'PS4';
  return <details className={styles.expander} open>
    <summary>Onde encontrar os dois nomes no {name}</summary>
    <div className={styles.body}>
      {ps5 && <figure className={styles.figure}>
        <Ps5ProfileIllustration className={`${styles.illustration} ${styles.wide}`} />
        <Ps5ProfileIllustration className={`${styles.illustration} ${styles.narrow}`} compact />
        <figcaption>Exemplo ilustrativo com nomes fictícios: a marca 1 (vermelha) é o nome na barra do console e a marca 2 (amarela, tracejada) é o Online ID da PSN.</figcaption>
      </figure>}
      <ol className={styles.tutorial} aria-label="Onde encontrar os nomes do perfil">
        <li className={`${styles.item} ${styles.itemRed}`}>
          <h4><ProfileMark n={1} />Nome na barra do console</h4>
          <p>É o nome que aparece ao lado do seu avatar, no canto superior da tela inicial do {name}. Copie exatamente igual, com maiúsculas, acentos e símbolos.</p>
        </li>
        <li className={`${styles.item} ${styles.itemAmber}`}>
          <h4><ProfileMark n={2} />Nome na PSN (Online ID)</h4>
          {ps5
            ? <>
              <p className={styles.path}>{PS5_PATH.map((step, i) => <span key={step}>{i > 0 && <span className={styles.sep}> {'>'} </span>}{step}</span>)}.</p>
              <p>Insira o nome exatamente igual ao que aparece no perfil.</p>
            </>
            : <p>É o ID online da conta PlayStation, que pode ser diferente do nome da barra. No PS4, confira em Configurações › Gerenciamento de conta › Informações da conta › Perfis › ID online.</p>}
        </li>
      </ol>
    </div>
  </details>;
}

/** Aviso exibido no lugar do formulário enquanto o vínculo Sony/PlayStation App não está concluído. */
export function ProfileLocked({ reason }: { reason: string }) {
  return <p className={styles.locked} role="status"><Lock size={16} aria-hidden="true" /><span>{reason}</span></p>;
}
