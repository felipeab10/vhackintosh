import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, Check, LoaderCircle, RotateCcw, SlidersHorizontal } from 'lucide-react';
import { ApiError, api } from './api/client';
import type { JobAccepted, JobView, OpenCoreQuirksMap, OpenCoreQuirksSection, VmOpenCoreQuirksState } from './api/contracts';
import { usePolling } from './api/usePolling';
import { ConfirmationDialog } from './components';
import { translate as t } from './i18n';

type QuirkValue = boolean | number;
type SectionKey = 'acpi' | 'booter' | 'kernel';

const SECTIONS: Array<{ key: SectionKey; label: string }> = [
  { key: 'acpi', label: 'ACPI' },
  { key: 'booter', label: 'Booter' },
  { key: 'kernel', label: 'Kernel' },
];

function isTerminal(state: JobView['state']) {
  return state === 'succeeded' || state === 'failed' || state === 'cancelled' || state === 'interrupted';
}

function emptyQuirks(): OpenCoreQuirksMap {
  return { acpi: {}, booter: {}, kernel: {} };
}

function copyQuirks(source: OpenCoreQuirksMap | null | undefined): OpenCoreQuirksMap {
  const out = emptyQuirks();
  for (const { key } of SECTIONS) {
    const section = source?.[key];
    if (section && typeof section === 'object') out[key] = { ...section };
  }
  return out;
}

function readValue(section: OpenCoreQuirksSection | undefined, name: string): QuirkValue | undefined {
  const value = section?.[name];
  return typeof value === 'boolean' || typeof value === 'number' ? value : undefined;
}

function valuesDiffer(a: QuirkValue | undefined, b: QuirkValue | undefined): boolean {
  return a !== b;
}

export function OpencoreQuirksPanel({
  vmId,
  revision,
  runtimeState,
  onRevisionChange,
  onApplied,
}: {
  vmId: string;
  revision: string | null;
  runtimeState: string | null | undefined;
  onRevisionChange: (revision: string) => void;
  onApplied?: () => void | Promise<void>;
}) {
  const statePoll = usePolling<VmOpenCoreQuirksState>(`/vms/${encodeURIComponent(vmId)}/opencore/quirks/state`, 15000);
  const [draft, setDraft] = useState<OpenCoreQuirksMap>(emptyQuirks);
  const [search, setSearch] = useState('');
  const [confirmation, setConfirmation] = useState('');
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [applying, setApplying] = useState(false);
  const [job, setJob] = useState<JobView | null>(null);
  const [jobError, setJobError] = useState<string | null>(null);
  const syncedRef = useRef('');
  const draftRef = useRef(draft);
  draftRef.current = draft;

  const state = statePoll.data;

  useEffect(() => {
    if (!state) return;
    const incoming = JSON.stringify(state.desired ?? emptyQuirks());
    const draftJson = JSON.stringify(draftRef.current ?? emptyQuirks());
    if (!syncedRef.current || draftJson === syncedRef.current || draftJson === incoming) {
      setDraft(copyQuirks(state.desired));
    }
    syncedRef.current = incoming;
  }, [state]);

  useEffect(() => {
    if (!job || isTerminal(job.state)) return;
    let active = true;
    let timer = 0;
    const refresh = async () => {
      try {
        const current = await api.request<JobView>(`/jobs/${encodeURIComponent(job.id)}`);
        if (!active) return;
        setJob(current);
        if (isTerminal(current.state)) {
          if (current.state === 'succeeded') {
            try {
              const { data, headers } = await api.requestWithHeaders<{ revision?: string }>(`/vms/${encodeURIComponent(vmId)}/config`);
              const nextRevision = headers.get('ETag')?.replace(/"/g, '') ?? data.revision;
              if (nextRevision) onRevisionChange(nextRevision);
              await statePoll.refresh();
              await onApplied?.();
            } catch {
              // state poll / config refresh is best-effort after a successful job
            }
          }
          return;
        }
      } catch (error) {
        if (!active) return;
        setJobError(error instanceof Error ? t(error.message) : t('Não foi possível atualizar a tarefa.'));
      }
      timer = window.setTimeout(refresh, 1500);
    };
    timer = window.setTimeout(refresh, 1200);
    return () => { active = false; window.clearTimeout(timer); };
  }, [job?.id, job?.state, onApplied, onRevisionChange, statePoll, vmId]);

  const capabilityBlocked = state?.capability?.available === false;
  const blockedReason = !state
    ? statePoll.error ? t('Não foi possível carregar o estado dos quirks do OpenCore.') : null
    : !revision
      ? t('Não foi possível confirmar a revisão atual da VM; recarregue a página.')
      : capabilityBlocked
        ? t(state?.capability?.limitation ?? 'O OpenCore atual não expõe quirks gerenciáveis.')
        : runtimeState !== 'stopped'
          ? t('A VM precisa estar desligada para aplicar quirks do OpenCore.')
          : null;

  const canEdit = Boolean(state) && !blockedReason;

  const updateQuirk = useCallback((section: SectionKey, name: string, value: QuirkValue) => {
    setDraft((current: OpenCoreQuirksMap) => {
      const next = copyQuirks(current);
      next[section] = { ...(next[section] ?? {}), [name]: value };
      return next;
    });
    setJobError(null);
  }, []);

  const revertToGenerated = useCallback(() => {
    setDraft(emptyQuirks());
    setJobError(null);
  }, []);

  const changedBySection = useMemo(() => {
    const result: Record<SectionKey, string[]> = { acpi: [], booter: [], kernel: [] };
    for (const { key } of SECTIONS) {
      const desired = draft[key] ?? {};
      const effective = state?.effective?.[key] ?? {};
      const names = new Set<string>([...Object.keys(desired), ...Object.keys(effective)]);
      result[key] = Array.from(names).filter((name) =>
        valuesDiffer(readValue(desired, name), readValue(effective, name)),
      ).sort((a, b) => a.localeCompare(b));
    }
    return result;
  }, [draft, state]);

  const totalChanged = useMemo(() => SECTIONS.reduce((sum, { key }) => sum + changedBySection[key].length, 0), [changedBySection]);

  const keysBySection = useMemo(() => {
    const result: Record<SectionKey, string[]> = { acpi: [], booter: [], kernel: [] };
    for (const { key } of SECTIONS) {
      const names = new Set<string>([
        ...Object.keys(state?.desired?.[key] ?? {}),
        ...Object.keys(state?.effective?.[key] ?? {}),
        ...Object.keys(draft[key] ?? {}),
      ]);
      result[key] = Array.from(names).sort((a, b) => a.localeCompare(b));
    }
    return result;
  }, [draft, state]);

  const filteredSections = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return SECTIONS.map((section) => {
      const keys = keysBySection[section.key].filter((name) => !needle || name.toLowerCase().includes(needle));
      return { ...section, keys };
    }).filter((section) => section.keys.length > 0);
  }, [keysBySection, search]);

  const confirmReady = confirmation === vmId;
  const applyingJob = applying || (job ? !isTerminal(job.state) : false);

  const apply = async () => {
    if (!canEdit || !revision || !confirmReady || applyingJob) return;
    setApplying(true);
    setJobError(null);
    try {
      const body = { quirks: draft, confirmation, idempotency_key: crypto.randomUUID() };
      const response = await api.request<JobAccepted>(`/vms/${encodeURIComponent(vmId)}/opencore/quirks`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'If-Match': revision },
        body: JSON.stringify(body),
      });
      const nextJob: JobView = {
        id: response.job_id,
        kind: 'opencore_quirks',
        state: response.state ?? 'queued',
        stage: 'queued',
        progress_percent: 0,
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
        result: {},
        error: null,
        cancellable: false,
        retryable: false,
      };
      setJob(nextJob);
      setConfirmOpen(false);
      setConfirmation('');
    } catch (error) {
      setJobError(error instanceof ApiError && (error.status === 409 || error.status === 412)
        ? t('A configuração da VM mudou desde que esta página foi aberta. Recarregue antes de aplicar os quirks.')
        : error instanceof Error ? t(error.message) : t('Não foi possível aplicar os quirks do OpenCore.'));
    } finally {
      setApplying(false);
    }
  };

  const loading = statePoll.loading && !state;

  return <section className="panel vm-editor-section" aria-labelledby="vm-quirks-title">
    <div className="vm-editor-section-heading">
      <span className="vm-editor-section-icon"><SlidersHorizontal size={16}/></span>
      <div>
        <h2 id="vm-quirks-title">{t('OpenCore Quirks')}</h2>
        <p>{t('Ajustes finos da EFI OpenCore. Salvar regenera a EFI e a alteração vale no próximo boot; a VM não é reiniciada.')}</p>
      </div>
    </div>

    {state?.pending && <div className="inline-message warning-message" role="status">
      <AlertTriangle size={16}/> {t('Há quirks salvos que a EFI atual ainda não reflete. Eles serão aplicados na próxima regeneração ou boot.')}
    </div>}

    {blockedReason && <p className="vm-field-hint" role="status">{blockedReason}</p>}
    {statePoll.error && !state && <p className="inline-message error-message" role="alert"><AlertTriangle size={16}/>{t('Não foi possível carregar o estado dos quirks do OpenCore.')}</p>}
    {jobError && <p className="inline-message error-message" role="alert"><AlertTriangle size={16}/>{jobError}</p>}
    {job?.state === 'succeeded' && <div className="inline-message success-message" role="status">
      <Check size={16}/> {t('Quirks aplicados. A EFI foi regenerada e a alteração vale no próximo boot.')}
    </div>}

    {loading ? <p className="vm-field-hint" role="status">{t('Carregando quirks OpenCore…')}</p> : <>
      <div className="vm-quirks-toolbar">
        <label className="ui-field vm-field vm-quirks-search">
          <span className="ui-field-label vm-field-label">{t('Buscar quirk por nome')}</span>
          <input type="search" autoComplete="off" spellCheck={false} value={search} onChange={(event) => setSearch(event.target.value)} placeholder={t('Ex.: ProvideCustomSlide')} disabled={!state}/>
        </label>
        <div className="vm-quirks-toolbar-meta">
          <span className="vm-field-hint">{totalChanged > 0 ? t('{count} quirk(s) alterado(s) em relação à EFI efetiva.').replace('{count}', String(totalChanged)) : t('Nenhum quirk alterado em relação à EFI efetiva.')}</span>
          {totalChanged > 0 && <button type="button" className="button button-secondary vm-quirks-revert" disabled={!canEdit || applyingJob} onClick={revertToGenerated}><RotateCcw size={14}/>{t('Reverter para gerado')}</button>}
        </div>
      </div>

      {filteredSections.length === 0 ? <p className="vm-field-hint">{search.trim() ? t('Nenhum quirk corresponde à busca.') : t('Nenhum quirk disponível.')}</p> : filteredSections.map((section) => {
        const effectiveSection = state?.effective?.[section.key] ?? {};
        const desiredSection = state?.desired?.[section.key] ?? {};
        const sectionDraft = draft[section.key] ?? {};
        const changed = changedBySection[section.key];
        return <div className="vm-quirks-section" key={section.key}>
          <div className="vm-quirks-section-heading">
            <h3 className="vm-quirks-section-title">{t(section.label)}</h3>
            {changed.length > 0 && <span className="vm-quirks-badge">{changed.length} {t('alterado(s)')}</span>}
          </div>
          <div className="vm-quirks-grid" role="list">
            {section.keys.map((name) => {
              const effective = readValue(effectiveSection, name);
              const desired = readValue(desiredSection, name);
              const value = readValue(sectionDraft, name);
              const displayValue = value !== undefined ? value : effective;
              const isChanged = value !== undefined && valuesDiffer(value, effective);
              return <div key={name} className={`vm-quirks-row${isChanged ? ' is-changed' : ''}`} role="listitem">
                <div className="vm-quirks-name">
                  <code>{name}</code>
                  {isChanged && <span className="vm-quirks-badge">{t('alterado')}</span>}
                </div>
                <div className="vm-quirks-control">
                  {typeof displayValue === 'boolean' || typeof effective === 'boolean'
                    ? <label className="vm-toggle vm-quirks-toggle"><input type="checkbox" checked={Boolean(displayValue)} disabled={!canEdit || applyingJob} onChange={(event) => updateQuirk(section.key, name, event.target.checked)}/><span>{Boolean(displayValue) ? t('Ativo') : t('Inativo')}</span></label>
                    : <input className="vm-quirks-number" type="number" inputMode="numeric" step="1" value={typeof displayValue === 'number' ? displayValue : 0} disabled={!canEdit || applyingJob} onChange={(event) => updateQuirk(section.key, name, Number(event.target.value))} aria-label={name}/>}
                </div>
                <div className="vm-quirks-values">
                  <span className="vm-quirks-effective">{t('efetivo')}: <code>{String(effective ?? '—')}</code></span>
                  <span className="vm-quirks-effective">{t('desired')}: <code>{String(desired ?? '—')}</code></span>
                </div>
              </div>;
            })}
          </div>
        </div>;
      })}
    </>}

    <div className="vm-quirks-actions">
      <button type="button" className="button button-primary" disabled={!canEdit || applyingJob || totalChanged === 0} onClick={() => { setConfirmation(''); setConfirmOpen(true); }}>
        {applyingJob ? <><LoaderCircle size={16} className="spinning"/> {t('Aplicando…')}</> : t('Aplicar quirks')}
      </button>
      {job && !isTerminal(job.state) && <span className="vm-field-hint" role="status">{t('Aplicando quirks em segundo plano…')}</span>}
    </div>

    <ConfirmationDialog
      open={confirmOpen}
      title={t('Aplicar quirks do OpenCore?')}
      description={t('A EFI será regenerada. A VM deve estar desligada; ela não é reiniciada e a alteração vale no próximo boot.')}
      confirmLabel={applyingJob ? t('Aplicando…') : t('Aplicar quirks')}
      cancelLabel={t('Cancelar')}
      confirmDisabled={!confirmReady || applyingJob}
      confirmClassName="button-danger"
      onConfirm={() => void apply()}
      onClose={() => { if (!applyingJob) { setConfirmOpen(false); setConfirmation(''); } }}
    >
      <p className="vm-field-hint">{t('A EFI OpenCore de {id} será regenerada e os quirks serão gravados nela, com backup e verificação. A VM precisa estar desligada; ela não é reiniciada e a alteração vale no próximo boot.').replace('{id}', vmId)}</p>
      <label className="ui-field vm-field">
        <span className="ui-field-label vm-field-label">{t('Digite {id} para confirmar').replace('{id}', vmId)}</span>
        <input autoComplete="off" autoCapitalize="none" spellCheck={false} value={confirmation} onChange={(event) => setConfirmation(event.target.value)} aria-label={t('Digite o identificador exato da VM')}/>
      </label>
      <small className="vm-field-hint">{t('O ID diferencia letras maiúsculas e minúsculas.')}</small>
    </ConfirmationDialog>
  </section>;
}
