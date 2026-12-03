"use client";

import { LevelBadge } from "@/components/technicians/LevelBadge";
import { Card, CardHeader } from "@/components/ui";
import {
  contextText,
  excludedText,
  pendingKindsText,
  reconciliationTotals,
  tierBlockText,
  tierTotals,
} from "@/lib/levelOpening";
import type { LevelOpening } from "@/lib/types";
import { OPENING_LABELS } from "./data";

/** Categorias: quantos técnicos abrem em cada uma e com quantos pontos. */
export function OpeningCategories({ opening }: { opening: LevelOpening }) {
  return (
    <Card>
      <CardHeader title="Categorias" />
      <ul className="grid gap-3 p-5 sm:grid-cols-2 lg:grid-cols-4">
        {tierTotals(opening).map((t) => (
          <li key={t.tier} className="flex flex-col items-start gap-1.5 rounded-lg border border-line p-3">
            <LevelBadge tier={t.tier} size="md" />
            <span className="text-sm text-ink tabular-nums">{tierBlockText(t)}</span>
          </li>
        ))}
      </ul>
    </Card>
  );
}

/**
 * Conciliação: recebidos (os concluídos até o corte) × considerados × fora, com o motivo de quem está fora (revisados para
 * não contar e as exceções que esperam revisão) e o contexto das atividades da base.
 */
export function OpeningReconciliation({ opening }: { opening: LevelOpening }) {
  const r = opening.reconciliation;
  if (!r) return null;
  const pending = pendingKindsText(r, OPENING_LABELS);
  return (
    <Card>
      <CardHeader title="Conciliação" />
      <div className="flex flex-col gap-1.5 px-5 py-4 text-sm text-ink-muted">
        <p className="tabular-nums">
          {reconciliationTotals(r).map((item, i) => (
            <span key={item.label}>
              {i > 0 ? " · " : null}
              <strong className="font-semibold text-ink">{item.label}</strong>{" "}
              <span
                className="text-ink"
                title={
                  item.label === "Considerados:"
                    ? `${r.counted.by_default.toLocaleString("pt-BR")} pela regra · ${r.counted.by_review.toLocaleString("pt-BR")} na revisão`
                    : undefined
                }
              >
                {item.value}
              </span>
            </span>
          ))}
        </p>
        <p className="tabular-nums">{excludedText(r)}</p>
        {pending ? <p className="tabular-nums">{pending}</p> : null}
        {opening.context ? <p className="text-xs text-ink-subtle tabular-nums">{contextText(opening.context)}</p> : null}
      </div>
    </Card>
  );
}
