"use client";

import { useQueryClient } from "@tanstack/react-query";
import clsx from "clsx";
import { ChevronLeft, ChevronRight, Download, ListChecks, Loader2, RotateCcw, X } from "lucide-react";
import { useEffect, useEffectEvent, useRef, useState } from "react";
import { useConfirm } from "@/components/Confirm";
import { apiErrorText } from "@/components/technicians/ficha/SectionCard";
import { TicketLink } from "@/components/ticket/TicketLink";
import { useToast } from "@/components/Toaster";
import { Button, Card, CardHeader, EmptyState, ErrorBox, LoadingBlock, Table, Td, Th } from "@/components/ui";
import { apiErrorCode, errorMessage } from "@/lib/api";
import { downloadCsv } from "@/lib/download";
import {
  countText,
  HIDDEN_TICKET,
  HISTORY_NOT_READY,
  isHiddenTicket,
  OPENING_KINDS,
  type OpeningQuery,
  type OpeningRecordFilter,
  openingBar,
  RECORDS_CSV_HEADER,
  RECORDS_PAGE_SIZE,
  recordCsvRow,
  recordsParams,
  recordTechnicianName,
  reloadsOpening,
  reviewText,
  seenOf,
  SOURCE_LABEL,
  technicianLabel,
} from "@/lib/levelOpening";
import type { LevelOpening, LevelOpeningRecord, OpeningDecision, UUID } from "@/lib/types";
import { fetchAllRecords, LEVEL_OPENING_KEY, OPENING_FORMAT, OPENING_LABELS, useOpeningRecords } from "./data";
import { reviewDoneTitle, ReviewDialog, useReviewMutation } from "./ReviewDialog";
import { chipClass } from "./TechniciansTable";

const NO_SELECTION: ReadonlySet<UUID> = new Set();

/** A seção das Situações a revisar: clicar num técnico rola até ela. */
export const RECORDS_SECTION_ID = "situacoes";

/** "A revisar · Revisadas · Todas". */
const STATUS_CHIPS: { key: OpeningRecordFilter; label: string }[] = [
  { key: "pending", label: "A revisar" },
  { key: "reviewed", label: "Revisadas" },
  { key: "all", label: "Todas" },
];

const int = (n: number) => n.toLocaleString("pt-BR");

/** Caixa do cabeçalho: marca as linhas da página que têm caixa (meio marcada quando só parte está). */
function HeaderCheckbox({ checked, partial, disabled, onChange }: { checked: boolean; partial: boolean; disabled: boolean; onChange: () => void }) {
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (ref.current) ref.current.indeterminate = partial;
  }, [partial]);
  return (
    <input
      ref={ref}
      type="checkbox"
      checked={checked}
      disabled={disabled}
      onChange={onChange}
      className="size-4 accent-[var(--brand)]"
      aria-label="Selecionar as situações desta página"
    />
  );
}

/** Uma ação da barra: desabilitada, o motivo fica no `title` do envoltório (no botão desabilitado ele não aparece). */
function BarButton({ title, enabled, onClick, children }: { title: string | null; enabled: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <span title={enabled ? undefined : (title ?? undefined)}>
      <Button size="sm" variant="ghost" disabled={!enabled} onClick={onClick}>
        {children}
      </Button>
    </span>
  );
}

/**
 * Situações a revisar: os atendimentos recebidos do filtro (motivo, situação e técnico, na URL), com a revisão de cada
 * um. Com Editar e antes da ativação, as linhas de OS da própria fila têm caixa, e a barra das marcadas conta, não conta
 * ou volta ao padrão (cada ação só para o que vale em todas as marcadas). "Exportar" baixa o filtro inteiro.
 */
export function OpeningRecords({
  opening,
  query,
  onChange,
}: {
  opening: LevelOpening;
  query: OpeningQuery;
  onChange: (patch: Partial<OpeningQuery>) => void;
}) {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const confirm = useConfirm();
  const records = useOpeningRecords(query, true);
  const data = records.data;
  const items = data?.items ?? [];
  const editable = opening.can_edit && !opening.active;
  const [exporting, setExporting] = useState(false);
  const [dialog, setDialog] = useState<OpeningDecision | null>(null);
  const clear = useReviewMutation();

  // Seleção: as marcadas nesta página. Outra página ou outro filtro começam sem nada marcado.
  const listKey = JSON.stringify(recordsParams(query));
  const [selection, setSelection] = useState<{ key: string; ids: ReadonlySet<UUID> }>({ key: listKey, ids: NO_SELECTION });
  const marked = selection.key === listKey ? selection.ids : NO_SELECTION;
  const selectable = editable ? items.filter((r) => !isHiddenTicket(r.ticket)) : [];
  const selected = selectable.filter((r) => marked.has(r.activity_id));
  const bar = openingBar(selected, opening.repeated_names);
  const allMarked = selectable.length > 0 && selectable.every((r) => marked.has(r.activity_id));
  const toggle = (id: UUID) =>
    setSelection((prev) => {
      const next = new Set(prev.key === listKey ? prev.ids : NO_SELECTION);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return { key: listKey, ids: next };
    });
  const togglePage = () => setSelection({ key: listKey, ids: allMarked ? NO_SELECTION : new Set(selectable.map((r) => r.activity_id)) });
  const clearSelection = () => setSelection({ key: listKey, ids: NO_SELECTION });

  // A lista encolheu (revisões, OS corrigidas) e a página ficou vazia: vai para a última com linhas.
  const pages = data ? Math.max(1, Math.ceil(data.total / RECORDS_PAGE_SIZE)) : 1;
  const goToPage = useEffectEvent((page: number) => onChange({ page }));
  useEffect(() => {
    if (!data || records.isPlaceholderData || data.items.length > 0 || data.total === 0 || query.page === 1) return;
    goToPage(Math.ceil(data.total / RECORDS_PAGE_SIZE));
  }, [data, records.isPlaceholderData, query.page]);

  // 422 LEVEL_HISTORY_NOT_READY nos registros: OS novas por montar depois que a simulação apareceu. O toast e a página
  // relida (exata: os registros não são buscados de novo por aqui, sem laço); com OS por montar ela volta a "Preparando"
  // e a preparação recomeça. Só o erro novo: o que já estava no cache quando a seção montou (ela volta depois da
  // montagem) ou o de uma busca em curso não relê nada.
  const historyNotReady = apiErrorCode(records.error) === HISTORY_NOT_READY;
  const errorAt = records.errorUpdatedAt;
  const handledErrorAt = useRef(errorAt);
  const reloadOpening = () => void queryClient.invalidateQueries({ queryKey: LEVEL_OPENING_KEY, exact: true });
  const onHistoryNotReady = useEffectEvent(() => {
    toast({ title: errorMessage(records.error), tone: "error" });
    reloadOpening();
  });
  useEffect(() => {
    if (!historyNotReady || records.isFetching || errorAt === handledErrorAt.current) return;
    handledErrorAt.current = errorAt;
    onHistoryNotReady();
  }, [historyNotReady, records.isFetching, errorAt]);

  const filtered = query.status !== "pending" || Boolean(query.kind) || Boolean(query.technician);
  const technicianName = query.technician ? technicianLabel(query.technician, opening.technicians, items) : null;
  const kinds = OPENING_KINDS.flatMap((kind) => {
    const count = data?.kinds.find((k) => k.kind === kind)?.count ?? 0;
    return count > 0 || query.kind === kind ? [{ kind, count }] : [];
  });

  const exportCsv = async () => {
    if (exporting) return;
    setExporting(true);
    try {
      const rows = await fetchAllRecords(query);
      downloadCsv("abertura-atendimentos.csv", [[...RECORDS_CSV_HEADER], ...rows.map((r) => recordCsvRow(r, OPENING_LABELS, OPENING_FORMAT))]);
    } catch (error) {
      toast({ title: "Não foi possível exportar", description: errorMessage(error), tone: "error" });
    } finally {
      setExporting(false);
    }
  };

  const backToDefault = async () => {
    const list = selected;
    const ok = await confirm({
      title: "Voltar ao padrão?",
      description: `A revisão de ${countText(list.length, "atendimento", "atendimentos")} é apagada, com o motivo, e vale a situação de agora.`,
      confirmLabel: "Voltar ao padrão",
    });
    if (!ok) return;
    clear.mutate(
      { activity_ids: list.map((r) => r.activity_id), decision: "clear", seen: seenOf(list) },
      {
        onSuccess: (result) => {
          toast({ title: reviewDoneTitle("clear", result?.updated ?? list.length), tone: "success" });
          clearSelection();
          void queryClient.invalidateQueries({ queryKey: LEVEL_OPENING_KEY });
        },
        onError: (error) => {
          toast({ title: errorMessage(error), tone: "error" });
          // OS novas por montar (só a página: a lista daria o mesmo 422), o elo ativado ou outra pessoa revisou (a
          // página e a lista): o que vale agora.
          const code = apiErrorCode(error);
          if (reloadsOpening(code)) void queryClient.invalidateQueries({ queryKey: LEVEL_OPENING_KEY, exact: code === HISTORY_NOT_READY });
        },
      },
    );
  };

  const first = data && data.total ? (query.page - 1) * RECORDS_PAGE_SIZE + 1 : 0;
  const last = data && data.total ? first + items.length - 1 : 0;

  return (
    <section id={RECORDS_SECTION_ID} tabIndex={-1} aria-label="Situações a revisar" className="scroll-mt-24 outline-none">
      <Card className={clsx("transition-opacity", records.isPlaceholderData && "opacity-70")}>
        <CardHeader
          title="Situações a revisar"
          actions={
            <>
              {records.isFetching && data ? <Loader2 aria-label="Atualizando" className="size-3.5 animate-spin text-ink-muted" /> : null}
              {data && data.total ? (
                <Button size="sm" variant="ghost" onClick={() => void exportCsv()} loading={exporting}>
                  {exporting ? null : <Download aria-hidden className="size-3.5" />}
                  Exportar
                </Button>
              ) : null}
            </>
          }
        />
        <div className="flex flex-col gap-2 border-b border-line px-4 py-3">
          <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Situação">
            {STATUS_CHIPS.map((chip) => (
              <button
                key={chip.key}
                type="button"
                aria-pressed={query.status === chip.key}
                onClick={() => onChange({ status: chip.key, page: 1 })}
                className={chipClass(query.status === chip.key)}
              >
                {chip.label}
              </button>
            ))}
            {technicianName && query.technician ? (
              <button
                type="button"
                onClick={() => onChange({ technician: "", page: 1 })}
                className={chipClass(true)}
                aria-label={`Tirar o filtro do técnico ${technicianName}`}
              >
                {technicianName}
                <X aria-hidden className="size-3.5" />
              </button>
            ) : null}
          </div>
          {kinds.length ? (
            <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Motivo">
              {kinds.map(({ kind, count }) => (
                <button
                  key={kind}
                  type="button"
                  aria-pressed={query.kind === kind}
                  onClick={() => onChange({ kind: query.kind === kind ? "" : kind, page: 1 })}
                  className={chipClass(query.kind === kind)}
                >
                  {OPENING_LABELS.exception[kind]}
                  <span className="font-semibold text-ink tabular-nums">{int(count)}</span>
                </button>
              ))}
            </div>
          ) : null}
        </div>
        {editable && selected.length ? (
          <div
            role="region"
            aria-label="Ações para as situações selecionadas"
            className="flex flex-wrap items-center gap-x-1 gap-y-1.5 border-b border-line bg-[color-mix(in_srgb,var(--brand)_5%,var(--surface))] px-3 py-1.5"
          >
            <p className="mr-2 pl-1 text-sm font-semibold text-ink tabular-nums" aria-live="polite">
              {selected.length === 1 ? "1 selecionada" : `${int(selected.length)} selecionadas`}
            </p>
            <BarButton enabled={bar.count.enabled} title={bar.count.title} onClick={() => setDialog("count")}>
              {OPENING_LABELS.decision.count}
            </BarButton>
            <BarButton enabled={bar.exclude.enabled} title={bar.exclude.title} onClick={() => setDialog("exclude")}>
              {OPENING_LABELS.decision.exclude}
            </BarButton>
            <BarButton enabled={bar.clear.enabled && !clear.isPending} title={bar.clear.title} onClick={() => void backToDefault()}>
              <RotateCcw aria-hidden className="size-3.5" />
              Voltar ao padrão
            </BarButton>
            <Button size="sm" variant="ghost" onClick={clearSelection} className="ml-auto">
              <X aria-hidden className="size-3.5" />
              Limpar seleção
            </Button>
          </div>
        ) : null}
        {records.isLoading ? (
          <LoadingBlock rows={4} />
        ) : records.error && !data ? (
          <div className="p-4">
            <ErrorBox
              message={apiErrorText(records.error)}
              onRetry={() => {
                // Com OS por montar, relê também a página (exata), que volta a "Preparando" enquanto houver.
                if (historyNotReady) reloadOpening();
                void records.refetch();
              }}
            />
          </div>
        ) : !items.length ? (
          <EmptyState
            size="sm"
            icon={<ListChecks />}
            title={filtered ? "Nenhuma situação com estes filtros" : "Nenhuma situação a revisar"}
            action={
              filtered ? <Button onClick={() => onChange({ status: "pending", kind: "", technician: "", page: 1 })}>Limpar filtros</Button> : undefined
            }
          />
        ) : (
          <>
            <Table label="Situações a revisar">
              <thead>
                <tr>
                  {editable ? (
                    <Th className="w-10">
                      <HeaderCheckbox
                        checked={allMarked}
                        partial={!allMarked && selected.length > 0}
                        disabled={!selectable.length}
                        onChange={togglePage}
                      />
                    </Th>
                  ) : null}
                  <Th>OS</Th>
                  <Th numeric>Atividade</Th>
                  <Th>Técnico</Th>
                  <Th className="hidden md:table-cell">Concluída em</Th>
                  <Th>Situação</Th>
                  <Th className="hidden sm:table-cell">Revisão</Th>
                </tr>
              </thead>
              <tbody>
                {items.map((r) => (
                  <RecordRow
                    key={r.activity_id}
                    record={r}
                    editable={editable}
                    checked={marked.has(r.activity_id)}
                    onToggle={() => toggle(r.activity_id)}
                  />
                ))}
              </tbody>
            </Table>
            {data && data.total > RECORDS_PAGE_SIZE ? (
              <div className="flex flex-wrap items-center justify-end gap-3 px-4 py-2.5">
                <span className="text-xs whitespace-nowrap text-ink-muted tabular-nums">
                  {int(first)} - {int(last)} de {int(data.total)}
                </span>
                <nav aria-label="Páginas das situações" className="flex items-center gap-1">
                  <Button
                    size="sm"
                    variant="secondary"
                    className="size-8 px-0"
                    aria-label="Página anterior"
                    title="Página anterior"
                    disabled={query.page <= 1}
                    onClick={() => onChange({ page: query.page - 1 })}
                  >
                    <ChevronLeft aria-hidden className="size-4" />
                  </Button>
                  <Button
                    size="sm"
                    variant="secondary"
                    className="size-8 px-0"
                    aria-label="Próxima página"
                    title="Próxima página"
                    disabled={query.page >= pages}
                    onClick={() => onChange({ page: query.page + 1 })}
                  >
                    <ChevronRight aria-hidden className="size-4" />
                  </Button>
                </nav>
              </div>
            ) : null}
          </>
        )}
        {dialog && editable ? (
          <ReviewDialog
            decision={dialog}
            records={selected}
            field={dialog === "count" ? bar.count.field : null}
            technicians={opening.technicians}
            onClose={() => setDialog(null)}
            onDone={() => {
              setDialog(null);
              clearSelection();
            }}
          />
        ) : null}
      </Card>
    </section>
  );
}

/** Uma situação: a caixa (sem ela na OS de outra fila), a OS (abre no painel), a atividade, quem, quando, a situação e a revisão. */
function RecordRow({
  record: r,
  editable,
  checked,
  onToggle,
}: {
  record: LevelOpeningRecord;
  editable: boolean;
  checked: boolean;
  onToggle: () => void;
}) {
  const hidden = isHiddenTicket(r.ticket);
  const technician = recordTechnicianName(r);
  const creditedElsewhere = r.credited && r.credited.id !== r.technician?.id ? r.credited : null;
  return (
    <tr className={clsx(checked && "bg-[color-mix(in_srgb,var(--brand)_4%,var(--surface))]")}>
      {editable ? (
        <Td className="w-10">
          {hidden ? null : (
            <input
              type="checkbox"
              checked={checked}
              onChange={onToggle}
              className="size-4 accent-[var(--brand)]"
              aria-label={`Selecionar ${r.ticket.code ?? ""} · atividade ${r.seq}`}
            />
          )}
        </Td>
      ) : null}
      <Td className="whitespace-nowrap">
        {hidden || !r.ticket.id ? (
          <span className="text-ink-muted">{HIDDEN_TICKET}</span>
        ) : (
          <TicketLink
            ticketId={r.ticket.id}
            className="rounded font-mono text-xs font-semibold text-ink underline-offset-2 hover:text-brand hover:underline focus-visible:ring-2 focus-visible:ring-brand/45 focus-visible:outline-none"
          >
            {r.ticket.code}
          </TicketLink>
        )}
      </Td>
      <Td numeric>
        {r.seq}
        {r.source === "fieldcontrol" ? <span className="block text-[11px] text-ink-subtle">{SOURCE_LABEL.fieldcontrol}</span> : null}
      </Td>
      <Td>
        <span className={r.technician ? "font-medium" : "text-ink-muted"}>{technician}</span>
        {creditedElsewhere ? <span className="block text-xs text-ink-muted">Conta para {creditedElsewhere.name}</span> : null}
      </Td>
      <Td className="hidden text-xs whitespace-nowrap text-ink-muted tabular-nums md:table-cell">{OPENING_FORMAT.dateTime(r.finished_at)}</Td>
      <Td>
        <span className="block text-sm">{OPENING_LABELS.status[r.status] ?? r.status}</span>
        {r.kind ? <span className="block text-xs text-ink-muted">{OPENING_LABELS.exception[r.kind]}</span> : null}
      </Td>
      <Td className="hidden min-w-48 text-xs text-ink-muted sm:table-cell">
        {r.review ? <span className="break-words">{reviewText(r.review, OPENING_LABELS, OPENING_FORMAT)}</span> : "—"}
      </Td>
    </tr>
  );
}
