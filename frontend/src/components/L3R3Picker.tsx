'use client';
import { saveL3R3Input, useL3R3Input, type L3R3Input } from '@/lib/touch-prefs';

const OPTIONS: { value: L3R3Input; title: string; text: string }[] = [
  { value: 'doubletap', title: 'Dois toques no analógico', text: 'Toque duas vezes rápido no centro para travar; repita para soltar. Bom para correr.' },
  { value: 'buttons', title: 'Botões L3 e R3', text: 'Botões ao lado dos analógicos (SEG segura, ALT liga e desliga).' },
];

/** Como apertar L3/R3 no celular. As duas opções são exclusivas e valem só neste aparelho. */
export default function L3R3Picker() {
  const current = useL3R3Input();
  return (
    <fieldset className="l3r3-picker">
      <legend>Como apertar L3 / R3</legend>
      {OPTIONS.map((o) => (
        <label key={o.value} className={current === o.value ? 'on' : undefined}>
          <input type="radio" name="l3r3-input" value={o.value} checked={current === o.value} onChange={() => saveL3R3Input(o.value)} />
          <span><b>{o.title}</b><small>{o.text}</small></span>
        </label>
      ))}
      <small className="l3r3-note">Salvo neste aparelho.</small>
    </fieldset>
  );
}
