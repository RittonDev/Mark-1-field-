"use client";

// Abertura do elo: as chaves e as buscas da página, e os rótulos e as datas que lib/levelOpening.ts recebe. A chave
// fica fora de ["technicians"] e de ["tickets"] (que quase todo evento de OS relê): a simulação é pesada. Fechar ou
// trocar a OS do painel relê a página (LIST_KEYS do TicketPanel).

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { LEVEL_RULE_LABEL, LEVEL_TIER, OPENING_DECISION, OPENING_EXCEPTION, OPENING_RECORD_STATUS, OPERATIONAL_STATUS } from "@/lib/constants";
import { dayKey, formatDate, formatTime } from "@/lib/format";
import { type OpeningFormat, type OpeningLabels, type OpeningQuery, RECORDS_EXPORT_PAGE_SIZE, recordsParams } from "@/lib/levelOpening";
import type { LevelOpening, LevelOpeningRecord, LevelOpeningRecordsPage, LevelTier } from "@/lib/types";

export const LEVEL_OPENING_KEY = ["level-opening"] as const;

/** A simulação (e o registro, depois da ativação) é uma consulta pesada: espera mais que o padrão. */
const SLOW_MS = 120_000;

/** Com o histórico ainda sendo montado (pela rotina ou por outra tela), a página relê o progresso a cada 30 s. */
const PREPARING_POLL_MS = 30_000;

/** GET /level-opening: a simulação da abertura ou, ativo, o registro da ativação. */
export function useLevelOpening(enabled: boolean) {
  return useQuery({
    queryKey: LEVEL_OPENING_KEY,
    queryFn: ({ signal }) => api.get<LevelOpening>("/level-opening", undefined, { signal, timeoutMs: SLOW_MS }),
    enabled,
    // Voltar para a aba não refaz a simulação.
    refetchOnWindowFocus: false,
    // Sem a simulação ainda (durante a montagem a resposta é leve): o progresso e, no fim, os números aparecem sozinhos.
    refetchInterval: (query) => {
      const data = query.state.data;
      return data && !data.active && data.preparation.pending > 0 ? PREPARING_POLL_MS : false;
    },
  });
}

/** Uma página das Situações a revisar, com o filtro da tela. */
export function useOpeningRecords(query: OpeningQuery, enabled: boolean) {
  const params = recordsParams(query);
  return useQuery({
    queryKey: [...LEVEL_OPENING_KEY, "records", params],
    queryFn: ({ signal }) => api.get<LevelOpeningRecordsPage>("/level-opening/records", params, { signal, timeoutMs: SLOW_MS }),
    enabled,
    placeholderData: keepPreviousData,
    refetchOnWindowFocus: false,
  });
}

/** Todas as páginas do filtro (a planilha): de 5.000 em 5.000 até o total. Erro em qualquer página: nada. */
export async function fetchAllRecords(query: OpeningQuery): Promise<LevelOpeningRecord[]> {
  const rows: LevelOpeningRecord[] = [];
  for (let page = 1; ; page++) {
    const result = await api.get<LevelOpeningRecordsPage>("/level-opening/records", recordsParams(query, page, RECORDS_EXPORT_PAGE_SIZE), {
      timeoutMs: SLOW_MS,
    });
    rows.push(...result.items);
    if (!result.items.length || rows.length >= result.total || page * RECORDS_EXPORT_PAGE_SIZE >= result.total) return rows;
  }
}

/** Os rótulos de lib/constants.ts para lib/levelOpening.ts. */
export const OPENING_LABELS: OpeningLabels = {
  operational: OPERATIONAL_STATUS,
  tier: Object.fromEntries(Object.entries(LEVEL_TIER).map(([tier, info]) => [tier, info.label])) as Record<LevelTier, string>,
  exception: OPENING_EXCEPTION,
  status: OPENING_RECORD_STATUS,
  decision: OPENING_DECISION,
  rule: LEVEL_RULE_LABEL,
};

/** As datas de lib/format.ts: "27/11/2026 14:05" e o dia no fuso da operação. */
export const OPENING_FORMAT: OpeningFormat = {
  dateTime: (iso) => `${formatDate(iso)} ${formatTime(iso)}`,
  day: dayKey,
};
