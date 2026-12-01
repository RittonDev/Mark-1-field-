// Página "Abertura do elo" (Configurações › Elo, Etapa 2): os filtros na URL, as linhas e os textos da Situação, das
// categorias, da conciliação, dos nomes repetidos e das revisões, a tabela de Técnicos (busca, chips e ordem), as duas
// planilhas, as ações da barra de selecionadas, os erros que releem a página, por que a ativação está travada e o passo
// da preparação do histórico. Puro e só com `import type` (a sonda tests/level-opening.test.mjs roda direto no Node): os
// rótulos de lib/constants.ts e as datas de lib/format.ts chegam pelos parâmetros (a tela passa os de lá; a sonda, os
// mesmos). Só a central vê pontos.

import type {
  ActivityResult,
  ActivitySource,
  ISODate,
  LevelOpening,
  LevelOpeningRecord,
  LevelOpeningRepeatedName,
  LevelOpeningReview,
  LevelOpeningTechnician,
  LevelOpeningTicketRef,
  LevelRuleKey,
  LevelTier,
  OpeningDecision,
  OpeningExceptionKind,
  OpeningRecordStatus,
  OperationalStatus,
  Ref,
  UUID,
} from "./types";

// --------------------------------------------------------------------------- rótulos e datas (de quem chama)

/** Os rótulos de lib/constants.ts que a página usa (a tela passa os de lá). */
export interface OpeningLabels {
  /** OPERATIONAL_STATUS. */
  operational: Record<OperationalStatus, string>;
  /** LEVEL_TIER[tier].label. */
  tier: Record<LevelTier, string>;
  /** OPENING_EXCEPTION. */
  exception: Record<OpeningExceptionKind, string>;
  /** OPENING_RECORD_STATUS. */
  status: Record<OpeningRecordStatus, string>;
  /** OPENING_DECISION. */
  decision: Record<OpeningDecision, string>;
  /** LEVEL_RULE_LABEL. */
  rule: Record<LevelRuleKey, string>;
}

/** As datas de lib/format.ts (a tela passa as de lá). */
export interface OpeningFormat {
  /** "27/11/2026 14:05" (formatDate + formatTime), no fuso da operação. */
  dateTime: (iso: ISODate) => string;
  /** O dia no fuso da operação: "2026-11-27" (dayKey). */
  day: (iso: ISODate) => string;
}

/** As categorias, da mais baixa à mais alta (= LEVEL_TIER_ORDER de lib/constants.ts, que a sonda confere). */
export const OPENING_TIERS: readonly LevelTier[] = ["bronze", "silver", "gold", "diamond"];

/** A ordem das exceções (as regras da abertura; = as chaves de OPENING_EXCEPTION, que a sonda confere). */
export const OPENING_KINDS: readonly OpeningExceptionKind[] = ["no_technician", "not_technician", "cancelled_ticket", "no_arrival", "duplicate"];

/** A ordem dos resultados das atividades no contexto (= as chaves de ACTIVITY_RESULT, que a sonda confere). */
export const OPENING_RESULTS: readonly ActivityResult[] = ["open", "completed", "unproductive", "rescheduled", "reassigned", "cancelled", "unfinished"];

/** A OS de outra fila (quem pede vê só a própria): sem código, sem link e sem o motivo da revisão. */
export const HIDDEN_TICKET = "OS de outra fila";

/** Registros por página na tela e por página na planilha (o máximo da API). */
export const RECORDS_PAGE_SIZE = 50;
export const RECORDS_EXPORT_PAGE_SIZE = 5000;

/** "1.234". */
const int = (n: number) => n.toLocaleString("pt-BR");

/** "1 técnico", "1.234 técnicos". */
export function countText(n: number, one: string, many: string): string {
  return `${int(n)} ${n === 1 ? one : many}`;
}

/** "A", "A e B", "A, B e C". */
export function joinWithAnd(items: readonly string[]): string {
  return items.length > 1 ? `${items.slice(0, -1).join(", ")} e ${items[items.length - 1]}` : (items[0] ?? "");
}

/** "19/11" (o dia no fuso da operação). */
function dayMonth(fmt: OpeningFormat, iso: ISODate): string {
  const match = /^\d{4}-(\d{2})-(\d{2})$/.exec(fmt.day(iso));
  return match ? `${match[2]}/${match[1]}` : fmt.day(iso);
}

/** A OS de outra fila (vem sem id). */
export function isHiddenTicket(ticket: LevelOpeningTicketRef): boolean {
  return ticket.hidden === true || !ticket.id;
}

// --------------------------------------------------------------------------- filtros na URL

/** "A revisar · Revisadas · Todas": a situação das Situações a revisar. */
export type OpeningRecordFilter = "pending" | "reviewed" | "all";
/** A ordem da tabela de Técnicos: nome (padrão), considerados ou categoria. */
export type OpeningTechSort = "name" | "counted" | "tier";

/** Os filtros da página como a tela guarda; na URL, as grafias em português (openingQueryFrom/openingQueryPatch). */
export interface OpeningQuery {
  /** Situações a revisar: a situação, o motivo e o técnico (o da atividade ou o creditado), e a página. */
  status: OpeningRecordFilter;
  kind: OpeningExceptionKind | "";
  technician: UUID | "";
  page: number;
  /** Técnicos: a busca, a categoria, só quem tem situações a revisar e a ordem. */
  q: string;
  tier: LevelTier | "";
  withPending: boolean;
  sort: OpeningTechSort;
}

const STATUS_PARAM: Record<Exclude<OpeningRecordFilter, "pending">, string> = { reviewed: "revisadas", all: "todas" };
const KIND_PARAM: Record<OpeningExceptionKind, string> = {
  no_technician: "sem-tecnico",
  not_technician: "nao-tecnico",
  cancelled_ticket: "os-cancelada",
  no_arrival: "sem-chegada",
  duplicate: "repetido",
};
const TIER_PARAM: Record<LevelTier, string> = { bronze: "bronze", silver: "prata", gold: "ouro", diamond: "diamante" };
const SORT_PARAM: Record<Exclude<OpeningTechSort, "name">, string> = { counted: "considerados", tier: "categoria" };

const UUID_TEXT = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** A chave cuja grafia na URL é `value` (sem diferença de maiúsculas); desconhecida: null. */
function keyOf<K extends string>(params: Record<K, string>, value: string | null): K | null {
  const text = (value ?? "").trim().toLowerCase();
  if (!text) return null;
  return (Object.keys(params) as K[]).find((key) => params[key] === text) ?? null;
}

/**
 * Os filtros da URL para o estado da tela: `situacao` (revisadas, todas; sem ele, a revisar), `motivo`, `tecnico` (id),
 * `pagina`, `q` (a busca de técnicos), `categoria`, `revisar=sim` e `ordem`. Valor desconhecido e id que não é UUID
 * viram o padrão.
 */
export function openingQueryFrom(params: Pick<URLSearchParams, "get">): OpeningQuery {
  const technician = (params.get("tecnico") ?? "").trim();
  const page = Number((params.get("pagina") ?? "").trim());
  return {
    status: keyOf(STATUS_PARAM, params.get("situacao")) ?? "pending",
    kind: keyOf(KIND_PARAM, params.get("motivo")) ?? "",
    technician: UUID_TEXT.test(technician) ? technician : "",
    page: Number.isInteger(page) && page > 1 ? page : 1,
    q: params.get("q") ?? "",
    tier: keyOf(TIER_PARAM, params.get("categoria")) ?? "",
    withPending: (params.get("revisar") ?? "").trim().toLowerCase() === "sim",
    sort: keyOf(SORT_PARAM, params.get("ordem")) ?? "name",
  };
}

/** O estado da tela para a URL (replaceSearch): todos os parâmetros da página; vazio ou padrão: null (sai da URL). */
export function openingQueryPatch(q: OpeningQuery): Record<string, string | null> {
  return {
    situacao: q.status === "pending" ? null : STATUS_PARAM[q.status],
    motivo: q.kind ? KIND_PARAM[q.kind] : null,
    tecnico: q.technician || null,
    pagina: q.page > 1 ? String(q.page) : null,
    q: q.q.trim() ? q.q : null,
    categoria: q.tier ? TIER_PARAM[q.tier] : null,
    revisar: q.withPending ? "sim" : null,
    ordem: q.sort === "name" ? null : SORT_PARAM[q.sort],
  };
}

/** Clicar num técnico (a linha da tabela ou um cadastro dos nomes repetidos): as situações dele, em Todas. */
export function filterByTechnician(q: OpeningQuery, technicianId: UUID): OpeningQuery {
  return { ...q, technician: technicianId, status: "all", kind: "", page: 1 };
}

/** O GET /level-opening/records do filtro (status, motivo, técnico e página). */
export function recordsParams(q: OpeningQuery, page = q.page, pageSize = RECORDS_PAGE_SIZE) {
  return { status: q.status, kind: q.kind || undefined, technician_id: q.technician || undefined, page, page_size: pageSize };
}

// --------------------------------------------------------------------------- Situação

/** As linhas da Situação, na ordem (uma por caso). Ativo: só a da ativação. */
export type SituationKey = "active" | "preparing" | "failed" | "define" | "approve" | "current_values" | "disabled" | "read_only";

/** As regras que a simulação usa: com uma delas a definir ou a validar, "A simulação usa os valores de agora.". */
const SIMULATION_RULES: readonly LevelRuleKey[] = ["count_bands", "points_bands", "opening_bonus"];

export function usesCurrentValues(rules: Pick<LevelOpening["rules"], "missing">): boolean {
  const missing = [...rules.missing.define, ...rules.missing.approve];
  return SIMULATION_RULES.some((key) => missing.includes(key));
}

export function situationKeys(
  o: Pick<LevelOpening, "active" | "preparation" | "rules" | "activation_enabled" | "can_edit">,
): SituationKey[] {
  if (o.active) return ["active"];
  const keys: SituationKey[] = [];
  if (o.preparation.pending > 0) keys.push("preparing");
  if (o.preparation.failed > 0) keys.push("failed");
  if (o.rules.missing.define.length) keys.push("define");
  if (o.rules.missing.approve.length) keys.push("approve");
  if (usesCurrentValues(o.rules)) keys.push("current_values");
  if (!o.activation_enabled) keys.push("disabled");
  if (!o.can_edit) keys.push("read_only");
  return keys;
}

/** Os textos fixos da página (tela: com ponto). */
export const OPENING_TEXT = {
  description:
    "Categoria inicial de cada técnico pelo histórico de atendimentos. Os pontos só são lançados na ativação; as revisões ficam salvas.",
  preparing: "Preparando o histórico.",
  background: "O histórico continua sendo montado em segundo plano.",
  prepareError: "Não foi possível montar o histórico.",
  failedRest: "Ficam fora da simulação, e a ativação espera.",
  define: "Falta definir:",
  approve: "Falta aprovar:",
  currentValues: "A simulação usa os valores de agora.",
  disabled: "Ativação ainda não liberada neste servidor.",
  readOnly: "Só supervisor e administrador revisam e ativam.",
  activeRest: "Os números são os registrados na ativação.",
  waiting: "A simulação aparece quando o histórico estiver montado.",
} as const;

/** "{x} de {y} OS com as atividades montadas." (x: as que não esperam nem falharam). */
export function preparingText(p: Pick<LevelOpening["preparation"], "pending" | "total" | "failed">): string {
  const done = Math.max(0, p.total - p.pending - p.failed);
  return `${int(done)} de ${int(p.total)} OS com as atividades montadas.`;
}

/** "{n} OS não montaram as atividades." e "Ficam fora da simulação, e a ativação espera." */
export function failedText(n: number): { strong: string; rest: string } {
  return n === 1
    ? { strong: "1 OS não montou as atividades.", rest: "Fica fora da simulação, e a ativação espera." }
    : { strong: `${int(n)} OS não montaram as atividades.`, rest: OPENING_TEXT.failedRest };
}

/** "Ativado em {dd/mm/aaaa HH:mm}" e " por {nome}. Os números são os registrados na ativação." */
export function activeText(o: Pick<LevelOpening, "activated_at" | "activated_by">, fmt: OpeningFormat): { strong: string; rest: string } {
  return {
    strong: `Ativado em ${o.activated_at ? fmt.dateTime(o.activated_at) : "—"}`,
    rest: `${o.activated_by ? ` por ${o.activated_by.name}` : ""}. ${OPENING_TEXT.activeRest}`,
  };
}

// --------------------------------------------------------------------------- preparação do histórico

/** Quantas vezes um lote que não diminui as pendentes espera e tenta de novo antes de deixar com a rotina, e a espera. */
export const PREPARE_RETRIES = 3;
export const PREPARE_WAIT_MS = 5000;

/**
 * Depois de um lote (POST /level-opening/prepare): acabou ("done"), segue ("continue"), espera e tenta de novo ("wait",
 * com as tentativas contadas) ou passa para a rotina ("background": o lote não diminui as pendentes depois de 3 tentativas).
 */
export type PrepareStep = { next: "done" } | { next: "continue"; stalls: 0 } | { next: "wait"; stalls: number } | { next: "background" };

export function prepareStep(before: number, after: number, stalls: number): PrepareStep {
  if (after <= 0) return { next: "done" };
  if (after < before) return { next: "continue", stalls: 0 };
  return stalls >= PREPARE_RETRIES ? { next: "background" } : { next: "wait", stalls: stalls + 1 };
}

// --------------------------------------------------------------------------- ativação

/** Por que "Ativar o elo por pontos" está travado (o `title` do botão), na ordem do servidor; null: liberado. */
export function activationLock(
  o: Pick<LevelOpening, "active" | "can_edit" | "activation_enabled" | "rules" | "preparation" | "fingerprint" | "totals">,
): string | null {
  if (o.active) return "O elo por pontos já está ativo.";
  if (!o.can_edit) return "Só supervisor e administrador ativam.";
  if (!o.activation_enabled) return OPENING_TEXT.disabled;
  if (o.rules.missing.define.length) return "Falta definir regras do elo.";
  if (o.rules.missing.approve.length || !o.rules.approved) return "Falta aprovar regras do elo.";
  if (o.preparation.pending > 0) return "O histórico ainda está sendo montado.";
  if (o.preparation.failed > 0) return "Há OS que não montaram as atividades.";
  if (!o.fingerprint || !o.totals) return "A simulação ainda não está pronta.";
  return null;
}

/** Quantas exceções esperam revisão (ficam fora da contagem). */
export function pendingTotal(o: Pick<LevelOpening, "reconciliation">): number {
  return (o.reconciliation?.pending ?? []).reduce((sum, item) => sum + item.count, 0);
}

/** Cada categoria com os técnicos e a abertura, na ordem (a que falta na resposta: 0 técnicos, a abertura pelas regras). */
export function tierTotals(o: Pick<LevelOpening, "totals" | "rules">): { tier: LevelTier; technicians: number; opening_points: number }[] {
  return OPENING_TIERS.map(
    (tier) =>
      o.totals?.tiers.find((t) => t.tier === tier) ?? {
        tier,
        technicians: 0,
        opening_points: o.rules.points_bands[tier] + o.rules.opening_bonus,
      },
  );
}

/**
 * O diálogo da ativação: "Ativar o elo por pontos?" / "Abre o saldo de {n} técnicos: Bronze {a} · Prata {b} · Ouro {c}
 * · Diamante {d}. {p} situações sem revisão ficam fora da contagem. O elo de 12 meses fica arquivado e a categoria passa
 * a vir dos pontos. Não dá para desfazer." (sem pendência, sem a frase das situações).
 */
export function activationText(o: Pick<LevelOpening, "totals" | "rules" | "reconciliation">, labels: Pick<OpeningLabels, "tier">) {
  const tiers = tierTotals(o)
    .map((t) => `${labels.tier[t.tier]} ${int(t.technicians)}`)
    .join(" · ");
  const technicians = o.totals?.technicians ?? 0;
  const pending = pendingTotal(o);
  const outside =
    pending > 0 ? ` ${countText(pending, "situação sem revisão fica", "situações sem revisão ficam")} fora da contagem.` : "";
  return {
    title: "Ativar o elo por pontos?",
    description: `Abre o saldo de ${countText(technicians, "técnico", "técnicos")}: ${tiers}.${outside} O elo de 12 meses fica arquivado e a categoria passa a vir dos pontos. Não dá para desfazer.`,
  };
}

// --------------------------------------------------------------------------- categorias e conciliação

/** "{n} técnicos · abre com {pontos} pontos". */
export function tierBlockText(t: { technicians: number; opening_points: number }): string {
  return `${countText(t.technicians, "técnico", "técnicos")} · abre com ${int(t.opening_points)} ${t.opening_points === 1 ? "ponto" : "pontos"}`;
}

/** "Recebidos: {n} · Considerados: {n} · Fora: {n}" (o rótulo em negrito na tela). */
export function reconciliationTotals(r: NonNullable<LevelOpening["reconciliation"]>): { label: string; value: string }[] {
  return [
    { label: "Recebidos:", value: int(r.received) },
    { label: "Considerados:", value: int(r.counted.total) },
    { label: "Fora:", value: int(Math.max(0, r.received - r.counted.total)) },
  ];
}

/** "Revisados para não contar: {n}". */
export function excludedText(r: NonNullable<LevelOpening["reconciliation"]>): string {
  return `Revisados para não contar: ${int(r.excluded)}`;
}

/** "A revisar, fora até a revisão: {motivo} {n} · …" (null sem nenhuma). */
export function pendingKindsText(r: NonNullable<LevelOpening["reconciliation"]>, labels: Pick<OpeningLabels, "exception">): string | null {
  const parts = OPENING_KINDS.flatMap((kind) => {
    const count = r.pending.filter((p) => p.kind === kind).reduce((sum, p) => sum + p.count, 0);
    return count > 0 ? [`${labels.exception[kind]} ${int(count)}`] : [];
  });
  return parts.length ? `A revisar, fora até a revisão: ${parts.join(" · ")}` : null;
}

/** O plural de cada resultado na frase do contexto ("12 concluídas, 3 improdutivas"). */
const RESULT_COUNT: Record<ActivityResult, [string, string]> = {
  open: ["em aberto", "em aberto"],
  completed: ["concluída", "concluídas"],
  unproductive: ["improdutiva", "improdutivas"],
  rescheduled: ["remarcada", "remarcadas"],
  reassigned: ["com técnico trocado", "com técnico trocado"],
  cancelled: ["cancelada", "canceladas"],
  unfinished: ["sem desfecho", "sem desfecho"],
};

/** "{n} OS na base, {m} com atendimento concluído · {k} atividades: {n} concluídas, {n} improdutivas…". */
export function contextText(c: NonNullable<LevelOpening["context"]>): string {
  const results = OPENING_RESULTS.flatMap((result) => {
    const n = c.results[result] ?? 0;
    return n > 0 ? [countText(n, RESULT_COUNT[result][0], RESULT_COUNT[result][1])] : [];
  });
  const base = `${int(c.tickets)} OS na base, ${int(c.tickets_with_completed)} com atendimento concluído`;
  const activities = countText(c.activities, "atividade", "atividades");
  return `${base} · ${activities}${results.length ? `: ${results.join(", ")}` : ""}`;
}

/**
 * "Nomes repetidos: {n} nomes aparecem em mais de um cadastro." e, com `guide`, a orientação "Para contar os atendimentos
 * no cadastro certo, filtre pelo técnico e use Contar." (a tela passa `guide` só com Editar, antes da ativação e fora da
 * preparação: sem isso não há Contar).
 */
export function repeatedNamesText(n: number, guide: boolean): { strong: string; rest: string } {
  const names = `${countText(n, "nome aparece", "nomes aparecem")} em mais de um cadastro.`;
  return {
    strong: "Nomes repetidos:",
    rest: guide ? `${names} Para contar os atendimentos no cadastro certo, filtre pelo técnico e use Contar.` : names,
  };
}

/**
 * Os considerados de um cadastro dos nomes repetidos ("1 considerado", "12 considerados"); durante a preparação, null (a
 * API manda 0: a simulação ainda não existe, e o 0 seria falso).
 */
export function repeatedCountText(counted: number, preparing: boolean): string | null {
  return preparing ? null : countText(counted, "considerado", "considerados");
}

// --------------------------------------------------------------------------- revisões

/** O responsável do atendimento: o cadastro, o nome que veio do Field Control ou "Sem técnico". */
export function recordTechnicianName(r: Pick<LevelOpeningRecord, "technician" | "technician_name">): string {
  return r.technician?.name ?? (r.technician_name?.trim() || "Sem técnico");
}

/**
 * A revisão na tabela: "Contar · {motivo} · {quem} · {dd/mm}", "Contar para {técnico} · …", "Não contar · …"; a que não
 * vale mais: "Revisão desatualizada: {o mesmo texto}". Na OS de outra fila, sem o motivo.
 */
export function reviewText(review: LevelOpeningReview, labels: Pick<OpeningLabels, "decision">, fmt: OpeningFormat): string {
  const decision =
    review.decision === "count" && review.technician ? `${labels.decision.count} para ${review.technician.name}` : labels.decision[review.decision];
  const parts = [decision, review.reason?.trim() || null, review.by?.name ?? null, dayMonth(fmt, review.at)].filter(Boolean);
  const text = parts.join(" · ");
  return review.stale ? `Revisão desatualizada: ${text}` : text;
}

/** O motivo da revisão escrito (de 10 a 500 caracteres, como o servidor). */
export const REVIEW_REASON = { min: 10, max: 500 };

export function reasonProblem(reason: string): string | null {
  const n = reason.trim().length;
  return n < REVIEW_REASON.min || n > REVIEW_REASON.max ? "Escreva o motivo com 10 a 500 caracteres." : null;
}

/** O `seen` do pedido: a revisão que a tela mostrou de cada marcada (`decided_at` ou null). */
export function seenOf(records: readonly Pick<LevelOpeningRecord, "activity_id" | "review">[]): Record<UUID, ISODate | null> {
  return Object.fromEntries(records.map((r) => [r.activity_id, r.review?.at ?? null]));
}

/**
 * 422 dos registros e das revisões com OS por montar (uma marca nova depois que a simulação apareceu, como a da
 * reimportação do Field Control): relê só a página (exata), que volta a "Preparando"; a lista daria o mesmo 422.
 */
export const HISTORY_NOT_READY = "LEVEL_HISTORY_NOT_READY";

/** Os erros em que o que a tela mostra ficou velho: OS novas por montar, o elo ativado ou outra pessoa revisou. */
const RELOADS_OPENING: ReadonlySet<string> = new Set([HISTORY_NOT_READY, "LEVEL_OPENING_CLOSED", "LEVEL_OPENING_REVIEW_CHANGED"]);

/**
 * O erro de uma revisão (o diálogo e o "Voltar ao padrão") que relê a página: o toast com a mensagem, a página relida e o
 * diálogo fechado. 422 `LEVEL_HISTORY_NOT_READY` (a página volta a "Preparando"), 422 `LEVEL_OPENING_CLOSED` (ativado em
 * outra tela) e 409 `LEVEL_OPENING_REVIEW_CHANGED` (outra pessoa revisou: a lista relida mostra o que vale).
 */
export function reloadsOpening(code: string | null | undefined): boolean {
  return code ? RELOADS_OPENING.has(code) : false;
}

// --------------------------------------------------------------------------- barra de selecionadas

/** Regras 1 e 2 (sem técnico identificável, responsável não é técnico) e regras 3 a 5. */
const RULES_1_2: ReadonlySet<OpeningExceptionKind> = new Set(["no_technician", "not_technician"]);
const RULES_3_5: ReadonlySet<OpeningExceptionKind> = new Set(["cancelled_ticket", "no_arrival", "duplicate"]);

/** Ainda não conta: a revisar ou revisado para não contar (a revisão desatualizada já devolve a situação de agora). */
const notCounting = (r: Pick<LevelOpeningRecord, "status">) => r.status === "pending" || r.status === "excluded";
const isRule12 = (r: Pick<LevelOpeningRecord, "kind">) => r.kind !== null && RULES_1_2.has(r.kind);
const isRule35Open = (r: Pick<LevelOpeningRecord, "kind" | "status">) => r.kind !== null && RULES_3_5.has(r.kind) && notCounting(r);

export const BAR_TITLES = {
  sameGroup: "Marque só situações do mesmo grupo.",
  notCounting: "Só exceções que ainda não contam.",
  reviewed: "Só atendimentos revisados.",
} as const;

/**
 * O campo do técnico no "Contar": "Técnico que fez o atendimento" (qualquer técnico, obrigatório) ou "Contar para" (os
 * outros cadastros do mesmo nome; opcional ou obrigatório); null: sem campo.
 */
export type CountField = { kind: "performer" } | { kind: "registration"; required: boolean; options: Ref[] } | null;

export interface BarAction {
  enabled: boolean;
  /** Por que está desabilitada (o `title`). */
  title: string | null;
}

export interface OpeningBar {
  count: BarAction & { field: CountField };
  exclude: BarAction;
  clear: BarAction;
}

/** O grupo de nomes repetidos do técnico de cada marcada, quando é o mesmo para todas (null fora disso). */
function sharedGroup(
  selected: readonly Pick<LevelOpeningRecord, "technician" | "kind">[],
  repeated: readonly LevelOpeningRepeatedName[],
): LevelOpeningRepeatedName | null {
  let group: LevelOpeningRepeatedName | null = null;
  for (const r of selected) {
    const id = r.technician?.id;
    if (!id || isRule12(r)) return null;
    const found = repeated.find((g) => g.technicians.some((t) => t.technician.id === id)) ?? null;
    if (!found || (group && found !== group)) return null;
    group = found;
  }
  return group;
}

/**
 * As ações da barra para as marcadas (só as de OS da própria fila têm caixa). Cada uma só fica habilitada quando vale para
 * todas; desabilitada, com o motivo.
 * - Contar: (a) todas das regras 1 e 2: "Técnico que fez o atendimento", obrigatório; (b) todas com o técnico no mesmo
 *   grupo de nomes repetidos: "Contar para" com os outros cadastros do grupo, opcional se todas forem exceções das regras
 *   3 a 5 que ainda não contam, obrigatório nos outros casos; (c) todas exceções das regras 3 a 5 que ainda não contam:
 *   sem campo. Fora disso, "Marque só situações do mesmo grupo." ou "Só exceções que ainda não contam.".
 * - Não contar: qualquer marcada.
 * - Voltar ao padrão: só com todas revisadas.
 */
export function openingBar(
  selected: readonly Pick<LevelOpeningRecord, "technician" | "kind" | "status" | "review">[],
  repeated: readonly LevelOpeningRepeatedName[],
): OpeningBar {
  const any = selected.length > 0;
  return {
    count: countAction(selected, repeated),
    exclude: { enabled: any, title: null },
    clear: any && selected.every((r) => r.review) ? { enabled: true, title: null } : { enabled: false, title: BAR_TITLES.reviewed },
  };
}

function countAction(
  selected: readonly Pick<LevelOpeningRecord, "technician" | "kind" | "status">[],
  repeated: readonly LevelOpeningRepeatedName[],
): OpeningBar["count"] {
  const off = (title: string) => ({ enabled: false, title, field: null });
  if (!selected.length) return off(BAR_TITLES.notCounting);
  if (selected.every(isRule12)) return { enabled: true, title: null, field: { kind: "performer" } };
  const group = sharedGroup(selected, repeated);
  if (group) {
    const own = new Set(selected.map((r) => r.technician?.id));
    const options = group.technicians.map((t) => t.technician).filter((t) => !own.has(t.id));
    const optional = selected.every(isRule35Open);
    if (optional) return { enabled: true, title: null, field: options.length ? { kind: "registration", required: false, options } : null };
    if (options.length) return { enabled: true, title: null, field: { kind: "registration", required: true, options } };
    return off(BAR_TITLES.sameGroup);
  }
  if (selected.every(isRule35Open)) return { enabled: true, title: null, field: null };
  const counting = selected.some((r) => r.kind === null || (RULES_3_5.has(r.kind) && !notCounting(r)));
  return off(counting ? BAR_TITLES.notCounting : BAR_TITLES.sameGroup);
}

/** O título do diálogo do motivo: "Contar {n} atendimentos?" / "Não contar {n} atendimentos?". */
export function reviewDialogTitle(decision: OpeningDecision, n: number, labels: Pick<OpeningLabels, "decision">): string {
  return `${labels.decision[decision]} ${countText(n, "atendimento", "atendimentos")}?`;
}

// --------------------------------------------------------------------------- técnicos

/** Texto para a busca: sem acento e em minúsculas (como `fold` de components/settings/shared.tsx). */
export function foldText(text: string | null | undefined): string {
  return (text ?? "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
}

const collator = new Intl.Collator("pt-BR", { sensitivity: "base" });
const tierRank = (tier: LevelTier) => OPENING_TIERS.indexOf(tier);

function matchesSearch(t: LevelOpeningTechnician, words: string[]): boolean {
  if (!words.length) return true;
  const haystack = `${foldText(t.technician.name)} ${foldText(t.email)}`;
  return words.every((w) => haystack.includes(w));
}

const searchWords = (q: string) => foldText(q).split(/\s+/).filter(Boolean);

/** As linhas da tabela de Técnicos: a busca (nome ou e-mail), a categoria e "Com situações a revisar", na ordem pedida. */
export function technicianRows(list: readonly LevelOpeningTechnician[], q: Pick<OpeningQuery, "q" | "tier" | "withPending" | "sort">) {
  const words = searchWords(q.q);
  const rows = list.filter((t) => matchesSearch(t, words) && (!q.tier || t.tier === q.tier) && (!q.withPending || t.pending > 0));
  const byName = (a: LevelOpeningTechnician, b: LevelOpeningTechnician) =>
    collator.compare(a.technician.name, b.technician.name) || a.technician.id.localeCompare(b.technician.id);
  if (q.sort === "counted") return rows.sort((a, b) => b.counted - a.counted || byName(a, b));
  if (q.sort === "tier") return rows.sort((a, b) => tierRank(b.tier) - tierRank(a.tier) || b.counted - a.counted || byName(a, b));
  return rows.sort(byName);
}

/** A contagem de cada chip: as categorias (com a busca e "a revisar") e "Com situações a revisar" (com a busca e a categoria). */
export function technicianFacets(list: readonly LevelOpeningTechnician[], q: Pick<OpeningQuery, "q" | "tier" | "withPending">) {
  const words = searchWords(q.q);
  const found = list.filter((t) => matchesSearch(t, words));
  const tiers = Object.fromEntries(OPENING_TIERS.map((tier) => [tier, 0])) as Record<LevelTier, number>;
  for (const t of found) if (!q.withPending || t.pending > 0) tiers[t.tier] += 1;
  const withPending = found.filter((t) => (!q.tier || t.tier === q.tier) && t.pending > 0).length;
  return { tiers, withPending };
}

/** O nome do técnico do filtro: o da tabela, o de um atendimento da página ou, sem nenhum, "Técnico escolhido". */
export function technicianLabel(id: UUID, list: readonly LevelOpeningTechnician[], records: readonly LevelOpeningRecord[] = []): string {
  const known = list.find((t) => t.technician.id === id)?.technician.name;
  if (known) return known;
  for (const r of records) {
    if (r.technician?.id === id) return r.technician.name;
    if (r.credited?.id === id) return r.credited.name;
  }
  return "Técnico escolhido";
}

// --------------------------------------------------------------------------- planilhas

/** A planilha dos técnicos (números crus). */
export const TECHNICIANS_CSV_HEADER: readonly string[] = [
  "tecnico",
  "email",
  "situacao",
  "considerados",
  "a_revisar",
  "como_auxiliar",
  "na_ficha",
  "categoria",
  "abertura",
];

export function technicianCsvRow(t: LevelOpeningTechnician, labels: Pick<OpeningLabels, "operational" | "tier">): (string | number)[] {
  return [
    t.technician.name,
    t.email,
    labels.operational[t.operational_status] ?? t.operational_status,
    t.counted,
    t.pending,
    t.helper,
    t.file_count,
    labels.tier[t.tier] ?? t.tier,
    t.opening_points,
  ];
}

/** A planilha dos atendimentos do filtro (rótulos; datas dd/mm/aaaa HH:mm; OS de outra fila sem código e sem o motivo da revisão). */
export const RECORDS_CSV_HEADER: readonly string[] = [
  "os",
  "atividade",
  "tecnico",
  "creditado",
  "concluida_em",
  "origem",
  "motivo",
  "situacao",
  "revisao",
  "revisao_motivo",
  "revisado_por",
  "revisado_em",
];

/** A origem do atendimento na planilha. */
export const SOURCE_LABEL: Record<ActivitySource, string> = { native: "Maxx Field", fieldcontrol: "Field Control" };

export function recordCsvRow(
  r: LevelOpeningRecord,
  labels: Pick<OpeningLabels, "exception" | "status" | "decision">,
  fmt: OpeningFormat,
): (string | number)[] {
  const hidden = isHiddenTicket(r.ticket);
  const review = r.review;
  const decision = review
    ? `${review.stale ? "Revisão desatualizada: " : ""}${
        review.decision === "count" && review.technician ? `${labels.decision.count} para ${review.technician.name}` : labels.decision[review.decision]
      }`
    : "";
  return [
    hidden ? HIDDEN_TICKET : (r.ticket.code ?? ""),
    r.seq,
    r.technician?.name ?? r.technician_name ?? "",
    r.credited?.name ?? "",
    fmt.dateTime(r.finished_at),
    SOURCE_LABEL[r.source] ?? r.source,
    r.kind ? labels.exception[r.kind] : "",
    labels.status[r.status] ?? r.status,
    decision,
    hidden ? "" : (review?.reason ?? ""),
    review?.by?.name ?? "",
    review ? fmt.dateTime(review.at) : "",
  ];
}
