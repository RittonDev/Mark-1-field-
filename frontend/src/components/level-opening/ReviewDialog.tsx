"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";
import { useId, useState } from "react";
import { type ComboItem, Combobox, searchText } from "@/components/new-ticket/Combobox";
import { useToast } from "@/components/Toaster";
import { Button, Dialog, ErrorBox, Field, Select, Textarea } from "@/components/ui";
import { api, apiErrorCode, errorMessage } from "@/lib/api";
import { OPERATIONAL_STATUS } from "@/lib/constants";
import {
  type CountField,
  countText,
  HISTORY_NOT_READY,
  reasonProblem,
  reloadsOpening,
  REVIEW_REASON,
  reviewDialogTitle,
  seenOf,
} from "@/lib/levelOpening";
import type { LevelOpeningRecord, LevelOpeningReviewIn, LevelOpeningTechnician, OpeningDecision, UUID } from "@/lib/types";
import { LEVEL_OPENING_KEY, OPENING_LABELS } from "./data";

/** A resposta de POST /level-opening/reviews. */
interface ReviewResult {
  updated: number;
}

/** O toast depois de gravar ("3 atendimentos contados"). */
export function reviewDoneTitle(decision: OpeningDecision | "clear", n: number): string {
  if (decision === "count") return countText(n, "atendimento contado", "atendimentos contados");
  if (decision === "exclude") return countText(n, "atendimento fora da contagem", "atendimentos fora da contagem");
  return countText(n, "atendimento voltou ao padrão", "atendimentos voltaram ao padrão");
}

/** Grava a revisão das marcadas (tudo ou nada). */
export function useReviewMutation() {
  return useMutation({
    mutationFn: (body: LevelOpeningReviewIn) => api.post<ReviewResult>("/level-opening/reviews", body, { timeoutMs: 120_000 }),
  });
}

/**
 * "Contar" ou "Não contar" as marcadas, com o motivo (10 a 500 caracteres) e, no "Contar", o técnico quando há campo:
 * "Técnico que fez o atendimento" (qualquer técnico) ou "Contar para" (os outros cadastros com o mesmo nome). O pedido leva
 * a revisão que a tela mostrou de cada uma (`seen`). Técnico que já tem atendimento contado na OS: o aviso aparece aqui e
 * "Contar mesmo assim" confirma. Outra pessoa revisou antes, o elo ativado ou OS novas por montar: o toast, a página
 * relida e o diálogo fechado.
 */
export function ReviewDialog({
  decision,
  records,
  field,
  technicians,
  onClose,
  onDone,
}: {
  decision: OpeningDecision;
  records: LevelOpeningRecord[];
  field: CountField;
  technicians: LevelOpeningTechnician[];
  onClose: () => void;
  onDone: () => void;
}) {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const formId = useId();
  const fieldId = useId();
  const [reason, setReason] = useState("");
  const [technicianId, setTechnicianId] = useState<UUID | "">("");
  const [tried, setTried] = useState(false);
  // O 422 LEVEL_OPENING_DUPLICATE: a mensagem do servidor, até trocar o técnico.
  const [duplicate, setDuplicate] = useState<string | null>(null);
  const review = useReviewMutation();
  const counting = decision === "count";
  const technicianField = counting ? field : null;
  const required = technicianField?.kind === "performer" || (technicianField?.kind === "registration" && technicianField.required);
  const reasonError = reasonProblem(reason);
  const technicianError = required && !technicianId ? (technicianField?.kind === "performer" ? "Escolha o técnico." : "Escolha o cadastro.") : null;
  const emailOf = new Map(technicians.map((t) => [t.technician.id, t.email]));

  const items: ComboItem<LevelOpeningTechnician>[] =
    technicianField?.kind === "performer"
      ? [...technicians]
          .sort((a, b) => a.technician.name.localeCompare(b.technician.name, "pt-BR"))
          .map((t) => ({
            key: t.technician.id,
            item: t,
            label: t.technician.name,
            haystack: searchText(`${t.technician.name} ${t.email}`),
          }))
      : [];

  const send = (confirmDuplicate: boolean) => {
    if (review.isPending) return;
    setTried(true);
    if (reasonError || technicianError) return;
    const body: LevelOpeningReviewIn = {
      activity_ids: records.map((r) => r.activity_id),
      decision,
      reason: reason.trim(),
      seen: seenOf(records),
    };
    if (technicianId) body.technician_id = technicianId;
    if (confirmDuplicate) body.duplicate = true;
    review.mutate(body, {
      onSuccess: (result) => {
        toast({ title: reviewDoneTitle(decision, result?.updated ?? records.length), tone: "success" });
        void queryClient.invalidateQueries({ queryKey: LEVEL_OPENING_KEY });
        onDone();
      },
      onError: (error) => {
        const code = apiErrorCode(error);
        if (code === "LEVEL_OPENING_DUPLICATE") {
          setDuplicate(errorMessage(error));
          return;
        }
        if (reloadsOpening(code)) {
          // Outra pessoa revisou (ou ativou) nesse meio-tempo: a página e a lista relidas mostram o que vale agora. OS
          // novas por montar: só a página (a lista daria o mesmo 422), que volta a "Preparando".
          toast({ title: errorMessage(error), tone: "error" });
          void queryClient.invalidateQueries({ queryKey: LEVEL_OPENING_KEY, exact: code === HISTORY_NOT_READY });
          onClose();
        }
      },
    });
  };

  const single = records.length === 1 ? records[0] : null;
  const pickTechnician = (id: UUID | "") => {
    setTechnicianId(id);
    setDuplicate(null);
    review.reset();
  };
  const otherError = review.error && !duplicate && apiErrorCode(review.error) !== "LEVEL_OPENING_DUPLICATE" ? errorMessage(review.error) : null;

  return (
    <Dialog
      open
      onClose={onClose}
      size="md"
      dirty={reason.trim() !== "" || technicianId !== ""}
      busy={review.isPending}
      title={reviewDialogTitle(decision, records.length, OPENING_LABELS)}
      description={
        single && single.ticket.code
          ? `${single.ticket.code} · Atividade ${single.seq}${single.kind ? ` · ${OPENING_LABELS.exception[single.kind]}` : ""}`
          : undefined
      }
      footer={
        <>
          <Button onClick={onClose} disabled={review.isPending}>
            Voltar
          </Button>
          <Button type="submit" form={formId} variant="primary" loading={review.isPending}>
            {duplicate ? "Contar mesmo assim" : OPENING_LABELS.decision[decision]}
          </Button>
        </>
      }
    >
      <form
        id={formId}
        noValidate
        className="flex flex-col gap-4"
        onSubmit={(e) => {
          e.preventDefault();
          send(Boolean(duplicate));
        }}
      >
        {technicianField?.kind === "performer" ? (
          <div className="flex flex-col gap-1.5">
            <span id={fieldId} className="text-xs font-semibold text-ink/80">
              Técnico que fez o atendimento<span className="text-red-600 dark:text-red-400"> *</span>
            </span>
            <Combobox
              items={items}
              value={technicianId}
              onChange={(t) => pickTechnician(t?.technician.id ?? "")}
              labelledBy={fieldId}
              placeholder="Buscar técnico por nome ou e-mail"
              emptyText="Nenhum técnico com esse nome ou e-mail"
              clearLabel="Tirar o técnico"
              required
              invalid={tried && Boolean(technicianError)}
              renderItem={(t) => (
                <span className="flex flex-col">
                  <span className="font-medium">
                    {t.technician.name}
                    {t.operational_status !== "active" ? (
                      <span className="ml-1.5 text-[11px] font-medium text-ink-muted">({OPERATIONAL_STATUS[t.operational_status]})</span>
                    ) : null}
                  </span>
                  <span className="text-xs text-ink-muted">{t.email}</span>
                </span>
              )}
            />
            {tried && technicianError ? (
              <span role="alert" className="text-xs font-medium text-red-600 dark:text-red-400">
                {technicianError}
              </span>
            ) : null}
          </div>
        ) : null}
        {technicianField?.kind === "registration" ? (
          <Field label="Contar para" required={technicianField.required} error={tried ? technicianError : null}>
            <Select
              value={technicianId}
              onChange={(e) => pickTechnician(e.target.value)}
              aria-invalid={tried && technicianError ? true : undefined}
            >
              <option value="">{technicianField.required ? "Escolha o cadastro" : "Mesmo cadastro"}</option>
              {technicianField.options.map((t) => (
                <option key={t.id} value={t.id}>
                  {emailOf.get(t.id) ? `${t.name} · ${emailOf.get(t.id)}` : t.name}
                </option>
              ))}
            </Select>
          </Field>
        ) : null}
        <Field label="Motivo" required error={tried ? reasonError : null}>
          <Textarea
            autoFocus={technicianField?.kind !== "performer"}
            rows={3}
            maxLength={REVIEW_REASON.max}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            aria-invalid={tried && reasonError ? true : undefined}
          />
        </Field>
        {duplicate ? (
          <p
            role="alert"
            className="flex items-start gap-1.5 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900 dark:border-amber-900/60 dark:bg-amber-950/40 dark:text-amber-200"
          >
            <AlertTriangle aria-hidden className="mt-px size-3.5 shrink-0" />
            <span>{duplicate}</span>
          </p>
        ) : null}
        {otherError ? <ErrorBox message={otherError} /> : null}
      </form>
    </Dialog>
  );
}
