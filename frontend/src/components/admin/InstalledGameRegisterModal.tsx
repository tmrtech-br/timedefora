'use client';

import { useEffect, useRef, useState } from 'react';
import { AlertTriangle, ExternalLink, Loader2, RotateCcw, ShieldCheck, Sparkles } from 'lucide-react';
import { Alert, Field, Modal } from '@/components/ui';
import { api, post } from '@/lib/api';
import {
  AUTOFILL_FIELD_LABELS,
  clearAutofilledFields,
  descriptionTranslationNotice,
  formatMetadataError,
  type AutofillFieldKey,
  type TitleMetadataResponse,
} from '@/lib/gameMetadataAutofill';
import {
  applyCodeMetadataToForm,
  buildAdminRegisterPayload,
  initialInstalledGameForm,
  metadataSourceLabel,
  validateInstalledGameForm,
} from '@/lib/installedGameRegistration';
import { useAction } from './common';
import { BusyButton } from '@/components/busy/Busy';
import { GameRegistrationFields } from './Games';
import styles from './Games.module.css';

type MetaState =
  | { status: 'idle' }
  | { status: 'loading'; label: string }
  | {
    status: 'found';
    meta: TitleMetadataResponse;
    applied: AutofillFieldKey[];
    skipped: AutofillFieldKey[];
    titleApplied: boolean;
  }
  | { status: 'not_found'; label: string; byCode: boolean }
  | { status: 'error'; label: string; kind: 'rate_limited' | 'unconfigured' | 'unavailable'; message: string };

export default function InstalledGameRegisterModal({
  accountId,
  consoleId,
  consolePlatform = 'PS5',
  code,
  name,
  coverUrl,
  existing,
  onClose,
  onDone,
}: {
  accountId: string;
  consoleId: string;
  consolePlatform?: string;
  code: string;
  name?: string;
  coverUrl?: string | null;
  existing: { id: string; title: string }[];
  onClose: () => void;
  onDone: () => Promise<void> | void;
}) {
  const { busy, msg, run } = useAction();
  const [existingGameId, setExistingGameId] = useState('');
  const [form, setForm] = useState<Record<string, unknown>>(() => initialInstalledGameForm(consolePlatform));
  const [metaState, setMetaState] = useState<MetaState>({ status: 'idle' });
  const [coverPreviewBroken, setCoverPreviewBroken] = useState(false);
  const [submitAttempted, setSubmitAttempted] = useState(false);
  const formRef = useRef<Record<string, unknown>>(form);
  const manualFieldsRef = useRef<Set<string>>(new Set());
  const autofilledFieldsRef = useRef<Set<string>>(new Set());
  const seqRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);

  function commitForm(next: Record<string, unknown>) {
    formRef.current = next;
    setForm(next);
  }

  function cancelLookup() {
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
    }
    seqRef.current += 1;
  }

  function setField(key: string, value: unknown) {
    manualFieldsRef.current.add(key);
    if (key === 'cover_url') setCoverPreviewBroken(false);
    commitForm({ ...formRef.current, [key]: value });
  }

  async function runMetadataLookup(params: { byCode: boolean; queryTitle?: string }) {
    cancelLookup();
    const seq = ++seqRef.current;
    const label = params.byCode ? code : (params.queryTitle || '').trim();
    if (!label) return;

    const emptyBase = initialInstalledGameForm(consolePlatform);
    const cleared = clearAutofilledFields(formRef.current, autofilledFieldsRef.current, manualFieldsRef.current, emptyBase);
    autofilledFieldsRef.current = cleared.nextAutofilledKeys;
    if (!params.byCode && !manualFieldsRef.current.has('title')) {
      cleared.nextForm.title = label;
    }
    commitForm(cleared.nextForm);
    setCoverPreviewBroken(false);
    setMetaState({ status: 'loading', label });

    const controller = new AbortController();
    abortRef.current = controller;
    const timeoutId = window.setTimeout(() => controller.abort(), 10_000);
    try {
      const qs = new URLSearchParams({ source: 'igdb', platform: consolePlatform || 'PS5' });
      if (params.byCode) {
        qs.set('code', code);
        if (name?.trim()) qs.set('title', name.trim());
      } else {
        qs.set('title', label);
      }
      const meta = await api<TitleMetadataResponse>(`/admin/games/title-metadata?${qs.toString()}`, {
        signal: controller.signal,
      });
      if (seq !== seqRef.current || controller.signal.aborted) return;

      if (!meta.found) {
        // O formulário já abriu vazio; preserve o que foi digitado durante a consulta.
        if (params.byCode && name?.trim() && !manualFieldsRef.current.has('title')) {
          const fallbackMeta: TitleMetadataResponse = {
            found: true,
            code,
            source: 'console_detection',
            title: name.trim(),
            cover_url: coverUrl || null,
            platform_codes: [consolePlatform || 'PS5'],
          };
          const appliedFallback = applyCodeMetadataToForm(
            formRef.current,
            fallbackMeta,
            manualFieldsRef.current,
            autofilledFieldsRef.current,
            consolePlatform,
          );
          autofilledFieldsRef.current = appliedFallback.nextAutofilledKeys;
          manualFieldsRef.current = appliedFallback.nextManualKeys;
          commitForm(appliedFallback.nextForm);
          setMetaState({
            status: 'found',
            meta: fallbackMeta,
            applied: appliedFallback.appliedFields,
            skipped: appliedFallback.skippedManualFields,
            titleApplied: appliedFallback.titleApplied,
          });
          return;
        }
        setMetaState({ status: 'not_found', label, byCode: params.byCode });
        return;
      }

      const enrichedMeta: TitleMetadataResponse = {
        ...meta,
        cover_url: meta.cover_url || (params.byCode ? coverUrl || null : null),
      };
      const result = applyCodeMetadataToForm(
        formRef.current,
        enrichedMeta,
        manualFieldsRef.current,
        autofilledFieldsRef.current,
        consolePlatform,
      );
      autofilledFieldsRef.current = result.nextAutofilledKeys;
      manualFieldsRef.current = result.nextManualKeys;
      commitForm(result.nextForm);
      setMetaState({
        status: 'found',
        meta: enrichedMeta,
        applied: result.appliedFields,
        skipped: result.skippedManualFields,
        titleApplied: result.titleApplied,
      });
    } catch (error) {
      if (seq !== seqRef.current) return;
      const formatted = formatMetadataError(error);
      setMetaState({ status: 'error', label, ...formatted });
    } finally {
      window.clearTimeout(timeoutId);
      if (abortRef.current === controller) abortRef.current = null;
    }
  }

  useEffect(() => {
    void runMetadataLookup({ byCode: true });
    return () => cancelLookup();
  }, [code, consolePlatform]);

  function applySkippedManualFields() {
    if (metaState.status !== 'found') return;
    const result = applyCodeMetadataToForm(
      formRef.current,
      metaState.meta,
      manualFieldsRef.current,
      autofilledFieldsRef.current,
      consolePlatform,
      { forceOverwriteManual: true },
    );
    autofilledFieldsRef.current = result.nextAutofilledKeys;
    manualFieldsRef.current = result.nextManualKeys;
    commitForm(result.nextForm);
    setMetaState({ ...metaState, applied: result.appliedFields, skipped: [], titleApplied: result.titleApplied });
  }

  function clearAutofillNow() {
    cancelLookup();
    const emptyBase = initialInstalledGameForm(consolePlatform);
    const cleared = clearAutofilledFields(formRef.current, autofilledFieldsRef.current, manualFieldsRef.current, emptyBase);
    if (!manualFieldsRef.current.has('title')) {
      cleared.nextForm.title = '';
    }
    autofilledFieldsRef.current = cleared.nextAutofilledKeys;
    commitForm(cleared.nextForm);
    setMetaState({ status: 'idle' });
    setCoverPreviewBroken(false);
  }

  const validation = validateInstalledGameForm(form, consolePlatform);
  const canSubmit = existingGameId !== '' || validation.valid;
  const currentTitle = String(form.title ?? '').trim();

  const metadataPanel = (() => {
    if (metaState.status === 'loading') {
      return (
        <div className={styles.metaPanel} data-tone="loading" role="status" aria-live="polite">
          <div className={styles.metaRow}>
            <div className={styles.metaMain}>
              <Loader2 className="spin" size={18} aria-hidden />
              <div className={styles.metaCopy}>
                <div className={styles.metaTitleLine}>Identificando “{metaState.label}” no catálogo (PlayStation Store / IGDB)…</div>
                <p className={styles.metaSub}>Os dados reconhecidos serão pré-preenchidos para você conferir antes de salvar.</p>
              </div>
            </div>
          </div>
        </div>
      );
    }
    if (metaState.status === 'found') {
      const { meta, applied, skipped, titleApplied } = metaState;
      const previewUrl = typeof form.cover_url === 'string' && form.cover_url.trim() ? form.cover_url.trim() : '';
      const translationNotice = descriptionTranslationNotice(meta);
      const appliedLabels = [
        ...(titleApplied ? ['Título'] : []),
        ...applied.map((k) => AUTOFILL_FIELD_LABELS[k]),
      ];
      return (
        <div className={styles.metaPanel} data-tone="found" role="status" aria-live="polite">
          <div className={styles.metaRow}>
            <div className={styles.metaMain}>
              {previewUrl && !coverPreviewBroken && (
                <img
                  src={previewUrl}
                  alt={`Capa sugerida para ${meta.title || meta.igdb_name || code}`}
                  className={styles.metaCover}
                  referrerPolicy="no-referrer"
                  onError={() => setCoverPreviewBroken(true)}
                />
              )}
              <div className={styles.metaCopy}>
                <div className={styles.metaTitleLine}>
                  <Sparkles size={15} aria-hidden />
                  <span>Dados preenchidos automaticamente</span>
                  <span className="pill purple">{metadataSourceLabel(meta)}</span>
                  {meta.source_url && (
                    <a className={styles.metaLink} href={meta.source_url} target="_blank" rel="noopener noreferrer">
                      Ver fonte <ExternalLink size={12} aria-hidden />
                    </a>
                  )}
                </div>
                <p className={styles.metaSub}>
                  {appliedLabels.length
                    ? `Campos preenchidos: ${appliedLabels.join(', ')}. Confira e complete o que faltar antes de salvar.`
                    : 'Campos manuais foram preservados.'}
                </p>
                <div className={styles.metaRights}>
                  <ShieldCheck size={14} aria-hidden />
                  <span>{meta.rights_notice || 'Confira todos os campos e direitos de imagem antes de publicar. Duração e opções comerciais permanecem sob sua revisão.'}</span>
                </div>
              </div>
            </div>
            <div className={styles.metaActions}>
              <button type="button" className="btn sm" onClick={clearAutofillNow}>
                <RotateCcw size={13} aria-hidden /> Limpar preenchimento
              </button>
            </div>
          </div>
          {skipped.length > 0 && (
            <div className={styles.metaSkipped}>
              <span>Campos editados manualmente foram preservados: {skipped.map((k) => AUTOFILL_FIELD_LABELS[k]).join(', ')}.</span>
              <button type="button" className="btn sm" onClick={applySkippedManualFields}>
                Aplicar também nestes campos
              </button>
            </div>
          )}
          {translationNotice && <Alert inline kind="warn">{translationNotice}</Alert>}
        </div>
      );
    }
    if (metaState.status === 'not_found') {
      return (
        <div className={styles.metaPanel} data-tone="warn" role="status" aria-live="polite">
          <div className={styles.metaRow}>
            <div className={styles.metaMain}>
              <AlertTriangle size={16} aria-hidden />
              <div className={styles.metaCopy}>
                <div className={styles.metaTitleLine}>
                  {metaState.byCode
                    ? `Código ${code} não reconhecido automaticamente`
                    : `Nenhum resultado encontrado no IGDB para “${metaState.label}”`}
                </div>
                <p className={styles.metaSub}>
                  {metaState.byCode
                    ? 'O formulário foi aberto em branco. Pesquise o título abaixo para preencher via IGDB ou preencha o cadastro completo manualmente.'
                    : 'Preencha os campos do cadastro completo manualmente antes de salvar.'}
                </p>
              </div>
            </div>
            {currentTitle.length >= 2 && (
              <button type="button" className="btn sm" onClick={() => void runMetadataLookup({ byCode: false, queryTitle: currentTitle })}>
                Buscar no IGDB
              </button>
            )}
          </div>
        </div>
      );
    }
    if (metaState.status === 'error') {
      return (
        <div className={styles.metaPanel} data-tone="warn" role="alert">
          <div className={styles.metaRow}>
            <div className={styles.metaMain}>
              <AlertTriangle size={16} aria-hidden />
              <div className={styles.metaCopy}>
                <div className={styles.metaTitleLine}>Consulta automática indisponível</div>
                <p className={styles.metaSub}>{metaState.message}</p>
              </div>
            </div>
            <button
              type="button"
              className="btn sm"
              onClick={() => void runMetadataLookup(currentTitle.length >= 2 ? { byCode: false, queryTitle: currentTitle } : { byCode: true })}
            >
              Tentar novamente
            </button>
          </div>
        </div>
      );
    }
    return (
      <div className={styles.metaPanel}>
        <div className={styles.metaRow}>
          <div className={styles.metaMain}>
            <Sparkles size={15} aria-hidden />
            <div className={styles.metaCopy}>
              <div className={styles.metaTitleLine}>Preenchimento automático do cadastro</div>
              <p className={styles.metaSub}>Selecione um título na lista para buscar metadados no IGDB ou preencha os campos abaixo.</p>
            </div>
          </div>
          {currentTitle.length >= 2 && (
            <button type="button" className="btn sm" onClick={() => void runMetadataLookup({ byCode: false, queryTitle: currentTitle })}>
              Buscar no IGDB
            </button>
          )}
        </div>
      </div>
    );
  })();

  return (
    <Modal title="Cadastrar jogo instalado" onClose={onClose} allowEscape>
      <form
        className="stack"
        onSubmit={(e) => {
          e.preventDefault();
          setSubmitAttempted(true);
          if (!canSubmit || busy) return;
          const payload = buildAdminRegisterPayload(code, form, existingGameId, consolePlatform);
          void run(async () => {
            await post(`/admin/psn-accounts/${accountId}/games/register?console_id=${consoleId}`, payload);
            await onDone();
            onClose();
          }, existingGameId
            ? 'Código vinculado ao jogo existente. Agora vincule na agenda e detecte no console.'
            : 'Jogo cadastrado como rascunho e código vinculado. Agora vincule na agenda, detecte e publique.');
        }}
      >
        {msg}
        <div className="spread" style={{ gap: 8, flexWrap: 'wrap' }}>
          <p className="small muted" style={{ margin: 0 }}>
            Código instalado no console: <code>{code}</code> · <span className="pill">{consolePlatform}</span>
          </p>
          <span className="small muted">O jogo entra como rascunho; depois do vínculo, detecte e publique.</span>
        </div>

        {existing.length > 0 && (
          <Field label="Usar jogo já cadastrado (opcional)" hint="Se o jogo já existir no catálogo, associe este código sem duplicar o cadastro.">
            <select value={existingGameId} onChange={(e) => setExistingGameId(e.target.value)}>
              <option value="">Cadastrar um jogo novo completo</option>
              {existing.map((g) => <option key={g.id} value={g.id}>{g.title}</option>)}
            </select>
          </Field>
        )}

        {existingGameId === '' && (
          <>
            <GameRegistrationFields
              f={form}
              set={setField}
              onTitleSelect={(sel) => void runMetadataLookup({ byCode: false, queryTitle: sel.title })}
              metadataPanel={metadataPanel}
            />
            {!validation.valid && (
              <Alert inline kind={submitAttempted ? 'error' : 'info'}>
                <span>
                  <strong>Cadastro completo obrigatório:</strong>{' '}
                  {`preencha ${validation.missingLabels.join(', ')} antes de salvar (o sistema não grava cadastros quase vazios).`}
                </span>
              </Alert>
            )}
          </>
        )}

        <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
          <BusyButton busy={busy} busyLabel={existingGameId ? 'Vinculando…' : 'Cadastrando…'} type="submit" className="btn primary" disabled={busy || !canSubmit}>
            {existingGameId ? 'Vincular código ao jogo' : 'Cadastrar jogo'}
          </BusyButton>
          <button type="button" className="btn" disabled={busy} onClick={onClose}>
            Cancelar
          </button>
        </div>
      </form>
    </Modal>
  );
}
