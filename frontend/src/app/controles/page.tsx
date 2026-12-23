'use client';

import KeyBindingsEditor from '@/components/KeyBindings';
import L3R3Picker from '@/components/L3R3Picker';
import RequireAuth from '@/components/RequireAuth';
import { Empty, ErrorBox, PageHeader, Skeleton } from '@/components/ui';
import { useFeaturesState } from '@/lib/features';
import { useTouchDevice } from '@/lib/touch-prefs';

function Controles() {
  const { data, error, reload } = useFeaturesState();
  const touchDevice = useTouchDevice();
  return (
    <>
      <PageHeader title="Controles do teclado e mouse" subtitle="Personalize as teclas e a sensibilidade do mouse para suas partidas." />
      <ErrorBox error={error} onRetry={reload} />
      {/* Fora da flag: a escolha é local do aparelho e não usa o mapeamento de teclas. */}
      {touchDevice && <section className="card stack" id="controle-na-tela" style={{ marginBottom: 14 }}>
        <h2 style={{ margin: 0 }}>Controle na tela (celular)</h2>
        <L3R3Picker />
      </section>}
      {data ? (
        data.controls_menu_enabled ? <KeyBindingsEditor /> : <Empty>A personalização de teclado e mouse está desativada.</Empty>
      ) : !error && <Skeleton h={160} />}
    </>
  );
}

export default function Page() {
  return (
    <RequireAuth>
      <Controles />
    </RequireAuth>
  );
}
