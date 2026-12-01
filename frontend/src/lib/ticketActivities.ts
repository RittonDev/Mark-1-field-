// Aba "Atividades" da OS (elo por pontos, Etapa 2): cada atividade (a visita) em texto, do jeito que a aba mostra, e o
// vazio da aba. Puro e só com `import type` (a sonda tests/ticket-activities.test.mjs roda direto no Node): as horas saem
// pelos formatadores de lib/format.ts que a tela passa, os rótulos dos resultados vêm de ACTIVITY_RESULT (lib/constants.ts)
// e o limite de "longe da loja" é a cópia do de components/ticket/geo.ts, que a sonda confere.

import type { ActivityResult, ISODate, TicketActivity, TicketStatus, UUID } from "./types";

/** Acima disso a chegada fica "longe da loja" (= FAR_FROM_STORE_M de components/ticket/geo.ts). */
export const ACTIVITY_FAR_M = 1000;

/** O responsável sem cadastro e sem o nome do Field Control. */
export const NO_TECHNICIAN = "Sem técnico";

/** Os formatadores de lib/format.ts (a tela passa os de lá; a sonda, os mesmos). */
export interface ActivityFormat {
  /** O dia e a hora: "19/11, 14:05" (formatShort). */
  short: (iso: ISODate) => string;
  /** Só a hora: "14:05" (formatTime). */
  time: (iso: ISODate) => string;
  /** O dia no fuso da operação: "2026-11-19" (dayKey). */
  day: (iso: ISODate) => string;
}

/** Um pedaço da linha (as partes se separam por " · "). `danger`: problema (vermelho); `title`: o detalhe. */
export interface ActivityPart {
  text: string;
  danger?: boolean;
  title?: string;
}

/**
 * O responsável da atividade: com cadastro (`id`), só o nome do Field Control (sem `id`) ou "Sem técnico". `linkable`: o
 * cadastro é de técnico (só ele tem ficha); o da gestão fica só com o nome.
 */
export interface ActivityTechnician {
  id: UUID | null;
  name: string;
  linkable: boolean;
}

/** A atividade como a aba mostra. */
export interface ActivityView {
  /** "Atividade 2". */
  title: string;
  /** O responsável (o link da ficha só com `linkable`). */
  technician: ActivityTechnician;
  /** "e mais 2" (os auxiliares durante a atividade) e os nomes deles; vazio sem auxiliar. */
  helpers: { text: string; names: string[] };
  /** "Concluída", "Improdutiva". */
  result: string;
  /** O motivo da improdutiva. */
  reason: string | null;
  /** As horas: Combinado (ou Aberta), Saída, Chegada (com a marca, a fonte e a distância) e Fim. */
  times: ActivityPart[];
  /** "Técnico corrigido em 20/11 por Ana Gestora (era Tecnico Beta)", "Horários corrigidos em 20/11", "Field Control". */
  notes: string[];
}

/** "19/11" (o dia no fuso da operação). */
function dayMonth(fmt: ActivityFormat, iso: ISODate): string {
  const day = fmt.day(iso);
  const match = /^\d{4}-(\d{2})-(\d{2})$/.exec(day);
  return match ? `${match[2]}/${match[1]}` : day;
}

/** "a 80 m da loja", "a 1.000 m da loja" (até o limite, sempre em metros). */
const metersAway = (meters: number) => `a ${Math.round(meters).toLocaleString("pt-BR")} m da loja`;

/** "a 3,4 km da loja": a distância de quem chegou longe (no `title`). */
const kmAway = (meters: number) => `a ${(meters / 1000).toLocaleString("pt-BR", { maximumFractionDigits: 1 })} km da loja`;

/**
 * O responsável: o cadastro, o nome que veio do Field Control (sem cadastro achado) ou "Sem técnico". Link da ficha só
 * para o técnico: o responsável da gestão (o analista que assumiu a OS, o e-mail do escritório no Field Control) não tem
 * ficha, e o link daria "Técnico não encontrado".
 */
export function activityTechnician(a: Pick<TicketActivity, "technician" | "technician_name" | "technician_role">): ActivityTechnician {
  if (a.technician) return { id: a.technician.id, name: a.technician.name, linkable: a.technician_role === "technician" };
  const name = (a.technician_name ?? "").trim();
  return { id: null, name: name || NO_TECHNICIAN, linkable: false };
}

/** As situações em que a OS acabou (resolvida, fechada, cancelada): a atividade não começa mais sozinha. */
const ENDED: ReadonlySet<TicketStatus> = new Set(["resolved", "closed", "cancelled"]);

/**
 * O vazio da aba: "Nenhuma atividade ainda." e, só com a OS aberta, "A atividade começa quando a OS ganha um técnico.".
 * Na OS resolvida, fechada ou cancelada a 2ª linha não vale (corrigir quem atendeu sem visita concluída não abre
 * atividade, e a OS cuja montagem pelo histórico falhou também chega vazia): fica só o título.
 */
export function activitiesEmpty(status: TicketStatus): { title: string; description: string | null } {
  return {
    title: "Nenhuma atividade ainda.",
    description: ENDED.has(status) ? null : "A atividade começa quando a OS ganha um técnico.",
  };
}

/**
 * As horas da atividade: "Combinado {…}" (sem combinado, "Aberta {…}"), "Saída {…}", "Chegada {…}" e "Fim {…}"; campo
 * vazio some. O 1º campo sai sempre com o dia; os seguintes, com o dia só quando ele muda em relação ao campo anterior.
 * Saída, chegada e fim levam "(corrigida)" quando a central corrigiu o horário e, senão, "(marcou {…} sem internet)" com
 * a hora do aparelho. A chegada leva também "pela central" e a distância até a loja ("longe da loja" acima de 1 km).
 */
export function activityTimes(a: TicketActivity, fmt: ActivityFormat): ActivityPart[] {
  const parts: ActivityPart[] = [];
  let lastDay: string | null = null;
  const stamp = (iso: ISODate) => {
    const day = fmt.day(iso);
    const text = lastDay === null || day !== lastDay ? fmt.short(iso) : fmt.time(iso);
    lastDay = day;
    return text;
  };
  // A hora do aparelho com o dia só quando é outro que o do próprio campo.
  const beside = (declared: ISODate, at: ISODate) => (fmt.day(declared) === fmt.day(at) ? fmt.time(declared) : fmt.short(declared));
  const corrected = a.times_corrected ?? {};
  const mark = (field: "en_route" | "arrival" | "finished", at: ISODate, declared: ISODate | null) =>
    corrected[field] ? " (corrigida)" : declared ? ` (marcou ${beside(declared, at)} sem internet)` : "";

  if (a.scheduled_start) {
    const start = stamp(a.scheduled_start);
    parts.push({ text: `Combinado ${start}${a.scheduled_end ? `–${stamp(a.scheduled_end)}` : ""}` });
  } else {
    parts.push({ text: `Aberta ${stamp(a.opened_at)}` });
  }
  if (a.en_route_at) parts.push({ text: `Saída ${stamp(a.en_route_at)}${mark("en_route", a.en_route_at, a.en_route_declared_at)}` });
  if (a.arrived_at) {
    parts.push({ text: `Chegada ${stamp(a.arrived_at)}${mark("arrival", a.arrived_at, a.arrived_declared_at)}` });
    if (a.arrival_source === "central") parts.push({ text: "pela central" });
    const meters = a.arrival_distance_m;
    if (typeof meters === "number") {
      parts.push(meters > ACTIVITY_FAR_M ? { text: "longe da loja", danger: true, title: kmAway(meters) } : { text: metersAway(meters) });
    }
  }
  if (a.finished_at) parts.push({ text: `Fim ${stamp(a.finished_at)}${mark("finished", a.finished_at, a.finished_declared_at)}` });
  return parts;
}

/** "Técnico corrigido em {dd/mm} por {nome} (era {nome})", "Horários corrigidos em {dd/mm}" e "Field Control". */
export function activityNotes(a: TicketActivity, fmt: ActivityFormat): string[] {
  const notes: string[] = [];
  if (a.corrected_at) {
    const by = a.corrected_by ? ` por ${a.corrected_by.name}` : "";
    const was = a.corrected_from ? ` (era ${a.corrected_from.name})` : "";
    notes.push(`Técnico corrigido em ${dayMonth(fmt, a.corrected_at)}${by}${was}`);
  }
  if (a.times_corrected_at) notes.push(`Horários corrigidos em ${dayMonth(fmt, a.times_corrected_at)}`);
  if (a.source === "fieldcontrol") notes.push("Field Control");
  return notes;
}

/** A atividade inteira como a aba mostra. `results`: ACTIVITY_RESULT de lib/constants.ts. */
export function activityView(a: TicketActivity, fmt: ActivityFormat, results: Record<ActivityResult, string>): ActivityView {
  const helpers = a.helpers ?? [];
  return {
    title: `Atividade ${a.seq}`,
    technician: activityTechnician(a),
    helpers: { text: helpers.length ? `e mais ${helpers.length}` : "", names: helpers.map((h) => h.name) },
    result: results[a.result] ?? a.result,
    reason: a.reason?.trim() || null,
    times: activityTimes(a, fmt),
    notes: activityNotes(a, fmt),
  };
}
