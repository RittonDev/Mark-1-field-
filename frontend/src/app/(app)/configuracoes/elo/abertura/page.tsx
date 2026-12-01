"use client";

import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { ActivateButton } from "@/components/level-opening/Activate";
import { useLevelOpening } from "@/components/level-opening/data";
import { OpeningRecords, RECORDS_SECTION_ID } from "@/components/level-opening/RecordsTable";
import { OpeningRepeatedNames } from "@/components/level-opening/RepeatedNames";
import { OpeningSituation } from "@/components/level-opening/Situation";
import { OpeningCategories, OpeningReconciliation } from "@/components/level-opening/Summary";
import { OpeningTechnicians } from "@/components/level-opening/TechniciansTable";
import { usePreparation } from "@/components/level-opening/usePreparation";
import { NoAccess } from "@/components/NoAccess";
import { replaceSearch, revealSection, useSearchChange } from "@/components/operacao/hooks";
import { apiErrorText } from "@/components/technicians/ficha/SectionCard";
import { ErrorBox, LoadingBlock, PageHeader } from "@/components/ui";
import {
  filterByTechnician,
  OPENING_TEXT,
  type OpeningQuery,
  openingQueryFrom,
  openingQueryPatch,
} from "@/lib/levelOpening";
import { forbiddenItem, useCan } from "@/lib/permissions";
import type { LevelOpening, UUID } from "@/lib/types";

const sameQuery = (a: OpeningQuery, b: OpeningQuery) => JSON.stringify(openingQueryPatch(a)) === JSON.stringify(openingQueryPatch(b));

export default function LevelOpeningPage() {
  // Os filtros chegam pela URL (?tecnico=, ?situacao=...): recarregar e mandar o link mantêm a visão.
  return (
    <Suspense fallback={<LoadingBlock />}>
      <LevelOpeningView />
    </Suspense>
  );
}

/**
 * Configurações › Elo › Abertura do elo: a categoria inicial de cada técnico pelo histórico de atendimentos, a revisão das
 * exceções (uma a uma e em lote, com motivo) e a ativação. Herda a guarda de Configurações e pede também Técnicos (o
 * desempenho de cada um); quem revisa e ativa vem da API (`can_edit`). Nada é lançado antes da ativação.
 */
function LevelOpeningView() {
  const canSettings = useCan("setup.settings");
  const canTechnicians = useCan("base.technicians");
  const opening = useLevelOpening(canSettings && canTechnicians);
  const searchParams = useSearchParams();

  // Os filtros ficam na URL, sem entrada no histórico (o ?os= do painel fica). A URL que muda por fora (Voltar, o
  // link do menu) volta para a tela.
  const [query, setQuery] = useState(() => openingQueryFrom(searchParams));
  const urlChange = useSearchChange();
  if (urlChange) {
    const next = openingQueryFrom(urlChange);
    if (!sameQuery(next, query)) setQuery(next);
  }
  const update = (patch: Partial<OpeningQuery>) => {
    const next = { ...query, ...patch };
    setQuery(next);
    replaceSearch(openingQueryPatch(next));
  };
  // Um técnico (a linha da tabela, um cadastro dos nomes repetidos): as situações dele, em Todas, logo abaixo.
  const pickTechnician = (id: UUID) => {
    const next = filterByTechnician(query, id);
    setQuery(next);
    replaceSearch(openingQueryPatch(next));
    const section = document.getElementById(RECORDS_SECTION_ID);
    if (section) revealSection(section);
  };

  if (!canSettings) return <NoAccess kind="module" item="setup.settings" />;
  if (!canTechnicians) return <NoAccess kind="module" item="base.technicians" />;
  const denied = forbiddenItem(opening.error);
  if (denied) return <NoAccess kind="module" item={denied} />;

  const back = (
    <Link href="/configuracoes#elo" className="mb-3 inline-flex items-center gap-1 text-sm text-ink-muted hover:text-ink">
      <ArrowLeft aria-hidden className="size-4" />
      Configurações › Elo
    </Link>
  );
  const data = opening.data;
  return (
    <div className="mx-auto max-w-6xl">
      {back}
      <PageHeader
        title="Abertura do elo"
        documentTitle="Abertura do elo"
        description={OPENING_TEXT.description}
        actions={data ? <ActivateButton opening={data} /> : null}
      />
      {data ? (
        <OpeningBody opening={data} query={query} onChange={update} onPick={pickTechnician} />
      ) : opening.error ? (
        <ErrorBox message={apiErrorText(opening.error)} onRetry={() => void opening.refetch()} />
      ) : (
        <LoadingBlock rows={5} label="Montando a simulação..." />
      )}
    </div>
  );
}

/**
 * As seções: a Situação; com o histórico montado, Categorias, Conciliação, Técnicos e Situações a revisar; e os Nomes
 * repetidos. Durante a montagem, só a Situação, o aviso e os Nomes repetidos. Ativo: o registro da ativação, só leitura.
 */
function OpeningBody({
  opening,
  query,
  onChange,
  onPick,
}: {
  opening: LevelOpening;
  query: OpeningQuery;
  onChange: (patch: Partial<OpeningQuery>) => void;
  onPick: (technicianId: UUID) => void;
}) {
  const prep = usePreparation(opening);
  const preparing = !opening.active && opening.preparation.pending > 0;
  return (
    <div className="flex flex-col gap-4">
      <OpeningSituation opening={opening} prep={prep} />
      {preparing ? (
        <p className="rounded-xl border border-line bg-surface px-4 py-3 text-sm text-ink-muted shadow-elev-1">{OPENING_TEXT.waiting}</p>
      ) : (
        <>
          <OpeningCategories opening={opening} />
          <OpeningReconciliation opening={opening} />
          <OpeningTechnicians technicians={opening.technicians} query={query} onChange={onChange} onPick={onPick} />
          <OpeningRecords opening={opening} query={query} onChange={onChange} />
        </>
      )}
      {/* Durante a montagem não há situações nem considerados para mostrar: os cadastros ficam só com o link da ficha. A
          frase de usar o Contar só vale com Editar, antes da ativação e fora da montagem. */}
      <OpeningRepeatedNames
        groups={opening.repeated_names}
        technicians={opening.technicians}
        preparing={preparing}
        guide={opening.can_edit && !opening.active && !preparing}
        onPick={preparing ? undefined : onPick}
      />
    </div>
  );
}
