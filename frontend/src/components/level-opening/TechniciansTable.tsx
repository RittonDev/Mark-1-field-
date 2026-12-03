"use client";

import clsx from "clsx";
import { ArrowDown, Download, HardHat, Search } from "lucide-react";
import { useState } from "react";
import { LevelBadge, LevelMedal } from "@/components/technicians/LevelBadge";
import { TechnicianLink } from "@/components/technicians/TechnicianLink";
import { Button, Card, CardHeader, EmptyState, Input, Pill, Table, Td, Th } from "@/components/ui";
import { LEVEL_TIER, OPERATIONAL_STATUS } from "@/lib/constants";
import { downloadCsv } from "@/lib/download";
import {
  OPENING_TIERS,
  type OpeningQuery,
  type OpeningTechSort,
  TECHNICIANS_CSV_HEADER,
  technicianCsvRow,
  technicianFacets,
  technicianRows,
} from "@/lib/levelOpening";
import { formatPoints } from "@/lib/levelRules";
import { OPERATIONAL_STATUS_COLOR } from "@/lib/technicians";
import type { LevelOpeningTechnician, UUID } from "@/lib/types";
import { OPENING_LABELS } from "./data";

/** Linhas na primeira vista e a cada "Mostrar mais" (a lista traz todos os técnicos da base). */
const PAGE = 100;

/** As categorias nos chips, da mais alta à mais baixa. */
const TIER_CHIPS = [...OPENING_TIERS].reverse();

const int = (n: number) => n.toLocaleString("pt-BR");

/** Chip de filtro (categoria, "Com situações a revisar"): o marcado fica com a borda da marca. */
export function chipClass(on: boolean) {
  return clsx(
    "inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs transition-colors focus-visible:ring-2 focus-visible:ring-brand/45 focus-visible:outline-none",
    "disabled:pointer-events-none disabled:opacity-50",
    on ? "border-brand bg-nav-active text-ink" : "border-line bg-surface text-ink-muted hover:text-ink",
  );
}

/** Cabeçalho de coluna que ordena a tabela (de novo, volta à ordem pelo nome). */
function SortHeader({ active, onClick, title, children }: { active: boolean; onClick: () => void; title: string; children: React.ReactNode }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      title={active ? "Voltar à ordem pelo nome" : title}
      className="inline-flex items-center gap-1 rounded uppercase hover:text-ink focus-visible:ring-2 focus-visible:ring-brand/45 focus-visible:outline-none"
    >
      {children}
      <ArrowDown aria-hidden className={clsx("size-3", active ? "text-ink" : "opacity-40")} />
    </button>
  );
}

/**
 * Técnicos da abertura (todos com papel técnico, de qualquer situação e acesso): os considerados, os a revisar, a
 * contagem de hoje ("Na ficha", para explicar a diferença), a categoria e a abertura. Busca, chips e ordem ficam na URL.
 * Clicar na linha mostra as situações do técnico logo abaixo. "Exportar" baixa as linhas do filtro (números crus).
 */
export function OpeningTechnicians({
  technicians,
  query,
  onChange,
  onPick,
}: {
  technicians: LevelOpeningTechnician[];
  query: OpeningQuery;
  onChange: (patch: Partial<OpeningQuery>) => void;
  onPick: (technicianId: UUID) => void;
}) {
  const rows = technicianRows(technicians, query);
  const facets = technicianFacets(technicians, query);
  const filtered = Boolean(query.q.trim() || query.tier || query.withPending);
  // Quantas linhas mostrar; volta ao começo quando o filtro muda.
  const listKey = JSON.stringify([query.q.trim(), query.tier, query.withPending, query.sort]);
  const [shown, setShown] = useState({ key: listKey, count: PAGE });
  const count = shown.key === listKey ? shown.count : PAGE;
  const toggleSort = (sort: Exclude<OpeningTechSort, "name">) => onChange({ sort: query.sort === sort ? "name" : sort });
  const clearFilters = () => onChange({ q: "", tier: "", withPending: false });

  const exportCsv = () =>
    downloadCsv("abertura-tecnicos.csv", [[...TECHNICIANS_CSV_HEADER], ...rows.map((t) => technicianCsvRow(t, OPENING_LABELS))]);

  return (
    <Card>
      <CardHeader
        title="Técnicos"
        actions={
          <>
            <span className="text-xs text-ink-muted tabular-nums">{`${int(rows.length)} ${rows.length === 1 ? "técnico" : "técnicos"}`}</span>
            {rows.length ? (
              <Button size="sm" variant="ghost" onClick={exportCsv}>
                <Download aria-hidden className="size-3.5" />
                Exportar
              </Button>
            ) : null}
          </>
        }
      />
      <div className="flex flex-col gap-2 border-b border-line px-4 py-3">
        <div className="relative w-full sm:max-w-sm">
          <Search aria-hidden className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-ink-muted" />
          <Input
            type="search"
            value={query.q}
            onChange={(e) => onChange({ q: e.target.value })}
            placeholder="Buscar técnico"
            aria-label="Buscar técnico"
            className="pl-9"
          />
        </div>
        <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Filtros dos técnicos">
          {TIER_CHIPS.map((tier) => {
            const on = query.tier === tier;
            const n = facets.tiers[tier];
            return (
              <button
                key={tier}
                type="button"
                aria-pressed={on}
                disabled={!n && !on}
                onClick={() => onChange({ tier: on ? "" : tier })}
                className={chipClass(on)}
              >
                <LevelMedal tier={tier} size={14} />
                {LEVEL_TIER[tier].label}
                <span className="font-semibold text-ink tabular-nums">{int(n)}</span>
              </button>
            );
          })}
          <button
            type="button"
            aria-pressed={query.withPending}
            disabled={!facets.withPending && !query.withPending}
            onClick={() => onChange({ withPending: !query.withPending })}
            className={chipClass(query.withPending)}
          >
            Com situações a revisar
            <span className="font-semibold text-ink tabular-nums">{int(facets.withPending)}</span>
          </button>
          {filtered ? (
            <Button size="sm" variant="ghost" onClick={clearFilters}>
              Limpar filtros
            </Button>
          ) : null}
        </div>
      </div>
      {rows.length === 0 ? (
        <EmptyState
          size="sm"
          icon={<HardHat />}
          title={filtered ? "Nenhum técnico com estes filtros" : "Nenhum técnico na base"}
          action={filtered ? <Button onClick={clearFilters}>Limpar filtros</Button> : undefined}
        />
      ) : (
        <>
          <Table label="Técnicos da abertura">
            <thead>
              <tr>
                <Th>Técnico</Th>
                <Th className="hidden sm:table-cell">Situação</Th>
                <Th numeric>
                  <SortHeader active={query.sort === "counted"} onClick={() => toggleSort("counted")} title="Ordenar pelos considerados">
                    Considerados
                  </SortHeader>
                </Th>
                <Th numeric>A revisar</Th>
                <Th numeric className="hidden md:table-cell">
                  Na ficha
                </Th>
                <Th>
                  <SortHeader active={query.sort === "tier"} onClick={() => toggleSort("tier")} title="Ordenar pela categoria">
                    Categoria
                  </SortHeader>
                </Th>
                <Th numeric className="hidden sm:table-cell">
                  Abertura
                </Th>
              </tr>
            </thead>
            <tbody>
              {rows.slice(0, count).map((t) => {
                const status = t.operational_status;
                return (
                  <tr
                    key={t.technician.id}
                    tabIndex={0}
                    title={`Ver as situações de ${t.technician.name}`}
                    className="cursor-pointer transition-colors hover:bg-[var(--row-hover)] focus-visible:bg-[var(--row-hover)] focus-visible:outline-none"
                    onClick={(e) => {
                      if (!e.currentTarget.contains(e.target as Node) || window.getSelection()?.toString()) return;
                      onPick(t.technician.id);
                    }}
                    onKeyDown={(e) => {
                      if (e.target !== e.currentTarget || (e.key !== "Enter" && e.key !== " ")) return;
                      e.preventDefault();
                      onPick(t.technician.id);
                    }}
                  >
                    <Td>
                      <TechnicianLink
                        id={t.technician.id}
                        section="elo"
                        className="rounded font-semibold text-ink underline-offset-2 hover:text-brand hover:underline focus-visible:ring-2 focus-visible:ring-brand/45 focus-visible:outline-none"
                      >
                        {t.technician.name}
                      </TechnicianLink>
                      <span className="block truncate text-xs text-ink-muted">{t.email}</span>
                    </Td>
                    <Td className="hidden sm:table-cell">
                      {status === "active" ? (
                        <span className="text-xs text-ink-muted">{OPERATIONAL_STATUS[status]}</span>
                      ) : (
                        <Pill color={OPERATIONAL_STATUS_COLOR[status]}>{OPERATIONAL_STATUS[status] ?? status}</Pill>
                      )}
                    </Td>
                    <Td numeric>{int(t.counted)}</Td>
                    <Td numeric>{t.pending ? int(t.pending) : <span className="text-ink-muted">0</span>}</Td>
                    <Td numeric className="hidden text-ink-muted md:table-cell">
                      {int(t.file_count)}
                    </Td>
                    <Td>
                      <LevelBadge tier={t.tier} />
                    </Td>
                    <Td numeric className="hidden sm:table-cell">
                      {formatPoints(t.opening_points)}
                    </Td>
                  </tr>
                );
              })}
            </tbody>
          </Table>
          {rows.length > count ? (
            <div className="flex items-center justify-between gap-3 px-4 py-3 text-xs text-ink-muted">
              <span className="tabular-nums">
                Mostrando {int(count)} de {int(rows.length)}
              </span>
              <Button size="sm" onClick={() => setShown({ key: listKey, count: count + PAGE })}>
                Mostrar mais
              </Button>
            </div>
          ) : null}
        </>
      )}
    </Card>
  );
}
