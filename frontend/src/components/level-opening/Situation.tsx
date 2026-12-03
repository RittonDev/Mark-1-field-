"use client";

import Link from "next/link";
import { Fragment } from "react";
import { TicketLink } from "@/components/ticket/TicketLink";
import { Button, Card, CardHeader, ErrorBox } from "@/components/ui";
import { LEVEL_RULE_LABEL } from "@/lib/constants";
import {
  activeText,
  failedText,
  HIDDEN_TICKET,
  isHiddenTicket,
  OPENING_TEXT,
  preparingText,
  situationKeys,
} from "@/lib/levelOpening";
import type { LevelOpening, LevelRuleKey } from "@/lib/types";
import { OPENING_FORMAT } from "./data";
import type { usePreparation } from "./usePreparation";

const LINK = "font-medium text-brand-ink underline-offset-2 hover:underline";

/** "Abertura por atendimentos, Faixas de pontos e Bônus de abertura", cada uma levando à regra em Configurações › Elo. */
function RuleLinks({ keys }: { keys: LevelRuleKey[] }) {
  return (
    <>
      {keys.map((key, i) => (
        <Fragment key={key}>
          {i === 0 ? null : i === keys.length - 1 ? " e " : ", "}
          <Link href={`/configuracoes#elo-${key}`} className={LINK}>
            {LEVEL_RULE_LABEL[key] ?? key}
          </Link>
        </Fragment>
      ))}
    </>
  );
}

/** A barra do progresso da montagem (OS montadas de todas as OS da base). */
function ProgressBar({ done, total }: { done: number; total: number }) {
  const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;
  return (
    <div
      role="progressbar"
      aria-label="OS com as atividades montadas"
      aria-valuemin={0}
      aria-valuemax={total}
      aria-valuenow={done}
      className="mt-1.5 h-1.5 w-full max-w-md overflow-hidden rounded-full bg-surface-3"
    >
      <div className="h-full rounded-full bg-brand transition-[width] duration-300" style={{ width: `${pct}%` }} />
    </div>
  );
}

/**
 * Situação da abertura (neutra; uma linha por caso): a ativação feita, a montagem do histórico (com a barra), as OS que
 * falharam, as regras que faltam, a chave do servidor e quem revisa e ativa. Sem nenhum caso, não aparece.
 */
export function OpeningSituation({ opening, prep }: { opening: LevelOpening; prep: ReturnType<typeof usePreparation> }) {
  const keys = situationKeys(opening);
  const showError = prep.phase === "error" && !keys.includes("preparing");
  if (!keys.length && !showError) return null;
  const failedList = opening.preparation.failed_tickets;
  const failed = failedText(opening.preparation.failed);
  const progress = prep.progress;
  const done = Math.max(0, progress.total - progress.pending - progress.failed);
  const errorBox = <ErrorBox message={OPENING_TEXT.prepareError} onRetry={prep.retry} />;
  return (
    <Card>
      <CardHeader title="Situação" />
      <div className="flex flex-col gap-2.5 px-5 py-4 text-sm text-ink-muted">
        {showError ? errorBox : null}
        {keys.map((key) => {
          switch (key) {
            case "active": {
              const text = activeText(opening, OPENING_FORMAT);
              return (
                <p key={key}>
                  <strong className="font-semibold text-ink">{text.strong}</strong>
                  {text.rest}
                </p>
              );
            }
            case "preparing":
              if (prep.phase === "error") return <div key={key}>{errorBox}</div>;
              if (prep.phase === "background") return <p key={key}>{OPENING_TEXT.background}</p>;
              return (
                <div key={key} role="status">
                  <p>
                    <strong className="font-semibold text-ink">{OPENING_TEXT.preparing}</strong> {preparingText(progress)}
                  </p>
                  <ProgressBar done={done} total={progress.total} />
                </div>
              );
            case "failed":
              return (
                <div key={key} className="flex flex-col gap-1.5">
                  <p>
                    <strong className="font-semibold text-ink">{failed.strong}</strong> {failed.rest}
                  </p>
                  {failedList.length ? (
                    <ul className="flex flex-wrap gap-x-3 gap-y-1 text-xs">
                      {failedList.map(({ ticket }, i) => (
                        <li key={ticket.id ?? `oculta-${i}`}>
                          {isHiddenTicket(ticket) || !ticket.id ? (
                            <span>{HIDDEN_TICKET}</span>
                          ) : (
                            <TicketLink ticketId={ticket.id} className={`font-mono ${LINK}`}>
                              {ticket.code}
                            </TicketLink>
                          )}
                        </li>
                      ))}
                      {opening.preparation.failed > failedList.length ? (
                        <li className="tabular-nums">e mais {(opening.preparation.failed - failedList.length).toLocaleString("pt-BR")}</li>
                      ) : null}
                    </ul>
                  ) : null}
                  {opening.can_edit ? (
                    <Button size="sm" className="self-start" loading={prep.retrying} onClick={prep.retryFailed}>
                      Tentar de novo
                    </Button>
                  ) : null}
                </div>
              );
            case "define":
            case "approve": {
              const list = key === "define" ? opening.rules.missing.define : opening.rules.missing.approve;
              return (
                <p key={key}>
                  <strong className="font-semibold text-ink">{key === "define" ? OPENING_TEXT.define : OPENING_TEXT.approve}</strong>{" "}
                  <RuleLinks keys={list} />.
                </p>
              );
            }
            case "current_values":
              return <p key={key}>{OPENING_TEXT.currentValues}</p>;
            case "disabled":
              return <p key={key}>{OPENING_TEXT.disabled}</p>;
            case "read_only":
              return <p key={key}>{OPENING_TEXT.readOnly}</p>;
            default:
              return null;
          }
        })}
      </div>
    </Card>
  );
}
