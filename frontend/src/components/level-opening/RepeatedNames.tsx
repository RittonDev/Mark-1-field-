"use client";

import clsx from "clsx";
import { TechnicianLink } from "@/components/technicians/TechnicianLink";
import { Card, CardHeader } from "@/components/ui";
import { countText, repeatedNamesText } from "@/lib/levelOpening";
import type { LevelOpeningRepeatedName, LevelOpeningTechnician, UUID } from "@/lib/types";

/**
 * Nomes repetidos: os técnicos com o mesmo nome (sem acento nem maiúsculas) em mais de um cadastro, com os considerados de
 * cada um. O nome leva à ficha; clicar no cadastro mostra as situações dele (como a linha da tabela de Técnicos). Sem
 * `onPick` (o histórico ainda sendo montado), só o link. Sem nenhum nome repetido, não aparece.
 */
export function OpeningRepeatedNames({
  groups,
  technicians,
  onPick,
}: {
  groups: LevelOpeningRepeatedName[];
  technicians: LevelOpeningTechnician[];
  onPick?: (technicianId: UUID) => void;
}) {
  if (!groups.length) return null;
  const text = repeatedNamesText(groups.length);
  const emailOf = new Map(technicians.map((t) => [t.technician.id, t.email]));
  return (
    <Card>
      <CardHeader title="Nomes repetidos" />
      <div className="flex flex-col gap-3 px-5 py-4 text-sm">
        <p className="text-ink-muted">
          <strong className="font-semibold text-ink">{text.strong}</strong> {text.rest}
        </p>
        <ul className="grid gap-3 md:grid-cols-2">
          {groups.map((group, index) => (
            <li key={`${group.name}-${index}`} className="rounded-lg border border-line">
              <p className="border-b border-line px-3 py-2 font-semibold text-ink">{group.name}</p>
              <ul className="divide-y divide-line">
                {group.technicians.map(({ technician, counted }) => (
                  <li
                    key={technician.id}
                    tabIndex={onPick ? 0 : undefined}
                    title={onPick ? `Ver as situações de ${technician.name}` : undefined}
                    className={clsx(
                      "flex items-center justify-between gap-3 px-3 py-2",
                      onPick && "cursor-pointer transition-colors hover:bg-[var(--row-hover)] focus-visible:bg-[var(--row-hover)] focus-visible:outline-none",
                    )}
                    onClick={(e) => {
                      if (!onPick || !e.currentTarget.contains(e.target as Node) || window.getSelection()?.toString()) return;
                      onPick(technician.id);
                    }}
                    onKeyDown={(e) => {
                      if (!onPick || e.target !== e.currentTarget || (e.key !== "Enter" && e.key !== " ")) return;
                      e.preventDefault();
                      onPick(technician.id);
                    }}
                  >
                    <span className="min-w-0">
                      <TechnicianLink
                        id={technician.id}
                        section="elo"
                        className="rounded font-medium text-ink underline-offset-2 hover:text-brand hover:underline focus-visible:ring-2 focus-visible:ring-brand/45 focus-visible:outline-none"
                      >
                        {technician.name}
                      </TechnicianLink>
                      {emailOf.get(technician.id) ? (
                        <span className="block truncate text-xs text-ink-muted">{emailOf.get(technician.id)}</span>
                      ) : null}
                    </span>
                    <span className="shrink-0 text-xs text-ink-muted tabular-nums">{countText(counted, "considerado", "considerados")}</span>
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ul>
      </div>
    </Card>
  );
}
