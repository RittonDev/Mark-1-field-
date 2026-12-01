// Elo por pontos, Etapa 2 (Configurações › Elo › Abertura do elo): lib/levelOpening.ts com os rótulos de lib/constants.ts
// e as datas de lib/format.ts: os filtros na URL (com "revisadas" e o técnico), as linhas e os textos da Situação, os
// nomes repetidos (sem os considerados na preparação; a frase do Contar só quando vale), por que a ativação está travada
// e o texto do diálogo, o passo da preparação do histórico, as categorias e a conciliação, as revisões (e os erros que
// releem a página), a tabela de Técnicos, as regras da barra de selecionadas e os dois cabeçalhos exatos das planilhas.
// Também os rótulos novos de lib/constants.ts (o app recebe o arquivo: sem números nem "Ex.:") e, com a pasta backend ao
// lado, iguais aos de backend/app/core/labels.py e os códigos de erro iguais aos do serviço; sem ela (contêiner só da
// web), essas pulam.
// Dados fictícios. Sem dependência nova: node:test com o type stripping do Node 22.
// Na pasta frontend: node --experimental-strip-types --test "tests/*.test.mjs"
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { describe, it } from "node:test";
import * as C from "../src/lib/constants.ts";
import { dayKey, formatDate, formatTime } from "../src/lib/format.ts";
import {
  activationLock,
  activationText,
  activeText,
  BAR_TITLES,
  contextText,
  excludedText,
  failedText,
  filterByTechnician,
  HIDDEN_TICKET,
  HISTORY_NOT_READY,
  isHiddenTicket,
  OPENING_KINDS,
  OPENING_RESULTS,
  OPENING_TEXT,
  OPENING_TIERS,
  openingBar,
  openingQueryFrom,
  openingQueryPatch,
  pendingKindsText,
  pendingTotal,
  PREPARE_RETRIES,
  prepareStep,
  preparingText,
  reasonProblem,
  reconciliationTotals,
  RECORDS_CSV_HEADER,
  recordCsvRow,
  recordsParams,
  recordTechnicianName,
  reloadsOpening,
  repeatedCountText,
  repeatedNamesText,
  reviewDialogTitle,
  reviewText,
  seenOf,
  situationKeys,
  TECHNICIANS_CSV_HEADER,
  technicianCsvRow,
  technicianFacets,
  technicianLabel,
  technicianRows,
  tierBlockText,
  tierTotals,
  usesCurrentValues,
} from "../src/lib/levelOpening.ts";

const id = (n) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const ALFA = id(1);
const ALFA_2 = id(2);
const BETA = id(3);
const GESTORA = id(9);

const LABELS = Object.freeze({
  operational: C.OPERATIONAL_STATUS,
  tier: Object.fromEntries(C.LEVEL_TIER_ORDER.map((tier) => [tier, C.LEVEL_TIER[tier].label])),
  exception: C.OPENING_EXCEPTION,
  status: C.OPENING_RECORD_STATUS,
  decision: C.OPENING_DECISION,
  rule: C.LEVEL_RULE_LABEL,
});
const FMT = Object.freeze({ dateTime: (iso) => `${formatDate(iso)} ${formatTime(iso)}`, day: dayKey });

/** Um horário de São Paulo em ISO (UTC). */
const at = (day, time) => new Date(`${day}T${time}:00-03:00`).toISOString();

const QA_RULES = Object.freeze({
  approved: true,
  missing: { define: [], approve: [] },
  count_bands: { silver: 51, gold: 101, diamond: 151 },
  points_bands: { bronze: 100, silver: 901, gold: 1401, diamond: 1850 },
  opening_bonus: 100,
});

/** A abertura simulada e pronta para ativar, com `over` por cima (um nível). */
const opening = (over = {}) => ({
  active: false,
  activated_at: null,
  activated_by: null,
  activation_enabled: true,
  can_edit: true,
  cutoff: at("2026-12-01", "10:00"),
  rules: QA_RULES,
  preparation: { pending: 0, total: 120, failed: 0, failed_tickets: [] },
  fingerprint: "0123456789abcdef",
  totals: {
    technicians: 12,
    tiers: [
      { tier: "bronze", technicians: 9, opening_points: 200 },
      { tier: "silver", technicians: 2, opening_points: 1001 },
      { tier: "gold", technicians: 1, opening_points: 1501 },
      { tier: "diamond", technicians: 0, opening_points: 1950 },
    ],
  },
  reconciliation: {
    received: 40,
    counted: { total: 30, by_default: 28, by_review: 2 },
    excluded: 4,
    pending: [
      { kind: "no_arrival", count: 4 },
      { kind: "duplicate", count: 2 },
    ],
  },
  context: { tickets: 120, tickets_with_completed: 35, activities: 60, results: { completed: 40, unproductive: 3, unfinished: 2 } },
  technicians: [],
  repeated_names: [],
  ...over,
});

/** Um atendimento recebido de Tecnico Alfa na OS-000123, que conta por padrão, com `over` por cima. */
const record = (over = {}) => ({
  activity_id: id(100),
  ticket: { id: id(200), code: "OS-000123" },
  seq: 1,
  technician: { id: ALFA, name: "Tecnico Alfa" },
  technician_name: null,
  credited: { id: ALFA, name: "Tecnico Alfa" },
  finished_at: at("2026-11-19", "15:00"),
  source: "native",
  kind: null,
  status: "counted",
  review: null,
  ...over,
});

const review = (over = {}) => ({
  decision: "count",
  reason: "Chegada confirmada pela loja",
  technician: null,
  by: { id: GESTORA, name: "Ana Gestora" },
  at: at("2026-11-27", "14:05"),
  stale: false,
  ...over,
});

/** "Tecnico Alfa" em dois cadastros (o mesmo nome sem acento e maiúsculas). */
const REPEATED = Object.freeze([
  {
    name: "Tecnico Alfa",
    technicians: [
      { technician: { id: ALFA, name: "Tecnico Alfa" }, counted: 12 },
      { technician: { id: ALFA_2, name: "Técnico Alfa" }, counted: 3 },
    ],
  },
]);

describe("lib/constants.ts: os rótulos da abertura (o app recebe este arquivo: nada de números)", () => {
  it("OPENING_EXCEPTION, OPENING_DECISION e OPENING_RECORD_STATUS: os rótulos exatos, na ordem", () => {
    assert.deepEqual(C.OPENING_EXCEPTION, {
      no_technician: "Sem técnico identificável",
      not_technician: "Responsável não é técnico",
      cancelled_ticket: "OS cancelada",
      no_arrival: "Concluída sem chegada",
      duplicate: "Mesmo técnico de novo na OS",
    });
    assert.deepEqual(C.OPENING_DECISION, { count: "Contar", exclude: "Não contar" });
    assert.deepEqual(C.OPENING_RECORD_STATUS, { counted: "Conta", included: "Contada na revisão", excluded: "Não conta", pending: "A revisar" });
    assert.deepEqual([...OPENING_KINDS], Object.keys(C.OPENING_EXCEPTION));
    assert.deepEqual([...OPENING_RESULTS], Object.keys(C.ACTIVITY_RESULT));
    assert.deepEqual([...OPENING_TIERS], C.LEVEL_TIER_ORDER);
  });

  it("nenhum texto novo com dígito nem \"Ex.:\"", () => {
    const texts = [C.ACTIVITY_RESULT, C.ARRIVAL_SOURCE, C.OPENING_EXCEPTION, C.OPENING_DECISION, C.OPENING_RECORD_STATUS].flatMap((map) => [
      ...Object.keys(map),
      ...Object.values(map),
    ]);
    assert.ok(texts.length > 0);
    for (const text of texts) assert.ok(!/\d|Ex\.:/.test(text), text);
  });
});

describe("filtros na URL", () => {
  it("sem nada: a revisar, sem motivo, técnico, busca nem categoria; ordem pelo nome; nada na URL", () => {
    const q = openingQueryFrom(new URLSearchParams());
    assert.deepEqual(q, { status: "pending", kind: "", technician: "", page: 1, q: "", tier: "", withPending: false, sort: "name" });
    assert.ok(Object.values(openingQueryPatch(q)).every((value) => value === null));
  });

  it("revisadas e todas, o motivo, o técnico, a página e os filtros de técnicos vão e voltam", () => {
    const params = new URLSearchParams({
      situacao: "revisadas",
      motivo: "sem-chegada",
      tecnico: ALFA,
      pagina: "3",
      q: "alfa",
      categoria: "prata",
      revisar: "sim",
      ordem: "considerados",
    });
    const q = openingQueryFrom(params);
    assert.deepEqual(q, {
      status: "reviewed",
      kind: "no_arrival",
      technician: ALFA,
      page: 3,
      q: "alfa",
      tier: "silver",
      withPending: true,
      sort: "counted",
    });
    assert.deepEqual(openingQueryPatch(q), Object.fromEntries(params));
    assert.equal(openingQueryFrom(new URLSearchParams({ situacao: "todas" })).status, "all");
    assert.equal(openingQueryPatch({ ...q, status: "all" }).situacao, "todas");
    assert.equal(openingQueryPatch({ ...q, status: "pending" }).situacao, null);
    for (const [kind, slug] of [
      ["no_technician", "sem-tecnico"],
      ["not_technician", "nao-tecnico"],
      ["cancelled_ticket", "os-cancelada"],
      ["duplicate", "repetido"],
    ]) {
      assert.equal(openingQueryFrom(new URLSearchParams({ motivo: slug })).kind, kind);
      assert.equal(openingQueryPatch({ ...q, kind }).motivo, slug);
    }
  });

  it("valor desconhecido, id que não é UUID e página estranha viram o padrão", () => {
    const q = openingQueryFrom(
      new URLSearchParams({ situacao: "reviewed", motivo: "no_arrival", tecnico: "123", pagina: "0", categoria: "silver", revisar: "1", ordem: "x" }),
    );
    assert.deepEqual(q, { status: "pending", kind: "", technician: "", page: 1, q: "", tier: "", withPending: false, sort: "name" });
    assert.equal(openingQueryFrom(new URLSearchParams({ pagina: "2.5" })).page, 1);
    assert.equal(openingQueryFrom(new URLSearchParams({ situacao: " Revisadas " })).status, "reviewed");
  });

  it("clicar num técnico: as situações dele em Todas, da página 1, sem motivo (a busca de técnicos fica)", () => {
    const q = openingQueryFrom(new URLSearchParams({ motivo: "repetido", pagina: "4", q: "alfa" }));
    const next = filterByTechnician(q, BETA);
    assert.deepEqual(next, { ...q, technician: BETA, status: "all", kind: "", page: 1 });
    assert.equal(openingQueryPatch(next).tecnico, BETA);
    assert.equal(openingQueryPatch(next).situacao, "todas");
  });

  it("o GET dos registros: situação, motivo, técnico e página (50 por página; a planilha, 5.000)", () => {
    const q = filterByTechnician(openingQueryFrom(new URLSearchParams()), BETA);
    assert.deepEqual(recordsParams(q), { status: "all", kind: undefined, technician_id: BETA, page: 1, page_size: 50 });
    assert.deepEqual(recordsParams({ ...q, kind: "duplicate" }, 2, 5000), {
      status: "all",
      kind: "duplicate",
      technician_id: BETA,
      page: 2,
      page_size: 5000,
    });
  });
});

describe("Situação", () => {
  it("os textos fixos da página (tela: com ponto)", () => {
    assert.equal(
      OPENING_TEXT.description,
      "Categoria inicial de cada técnico pelo histórico de atendimentos. Os pontos só são lançados na ativação; as revisões ficam salvas.",
    );
    assert.equal(OPENING_TEXT.waiting, "A simulação aparece quando o histórico estiver montado.");
    assert.equal(OPENING_TEXT.background, "O histórico continua sendo montado em segundo plano.");
    assert.equal(OPENING_TEXT.prepareError, "Não foi possível montar o histórico.");
    assert.equal(OPENING_TEXT.currentValues, "A simulação usa os valores de agora.");
    assert.equal(OPENING_TEXT.disabled, "Ativação ainda não liberada neste servidor.");
    assert.equal(OPENING_TEXT.readOnly, "Só supervisor e administrador revisam e ativam.");
    for (const text of Object.values(OPENING_TEXT)) assert.ok(/[.:]$/.test(text) && !/Ex\.:/.test(text), text);
  });

  it("uma linha por caso, na ordem; ativo, só a da ativação; pronta para ativar, nenhuma", () => {
    assert.deepEqual(situationKeys(opening()), []);
    assert.deepEqual(
      situationKeys(
        opening({
          preparation: { pending: 10, total: 120, failed: 2, failed_tickets: [] },
          rules: { ...QA_RULES, approved: false, missing: { define: ["completion_gain"], approve: ["points_bands"] } },
          activation_enabled: false,
          can_edit: false,
        }),
      ),
      ["preparing", "failed", "define", "approve", "current_values", "disabled", "read_only"],
    );
    assert.deepEqual(situationKeys(opening({ active: true, can_edit: false, activation_enabled: false })), ["active"]);
  });

  it("\"A simulação usa os valores de agora.\" só com Abertura por atendimentos, Faixas de pontos ou Bônus de abertura pendente", () => {
    assert.equal(usesCurrentValues({ missing: { define: ["completion_gain", "late"], approve: ["confirmers"] } }), false);
    for (const key of ["count_bands", "points_bands", "opening_bonus"]) {
      assert.equal(usesCurrentValues({ missing: { define: [], approve: [key] } }), true, key);
      assert.equal(usesCurrentValues({ missing: { define: [key], approve: [] } }), true, key);
    }
  });

  it("preparando, falhas e ativado", () => {
    assert.equal(preparingText({ pending: 30, total: 1200, failed: 2 }), "1.168 de 1.200 OS com as atividades montadas.");
    assert.equal(preparingText({ pending: 0, total: 0, failed: 0 }), "0 de 0 OS com as atividades montadas.");
    assert.deepEqual(failedText(3), { strong: "3 OS não montaram as atividades.", rest: "Ficam fora da simulação, e a ativação espera." });
    assert.deepEqual(failedText(1), { strong: "1 OS não montou as atividades.", rest: "Fica fora da simulação, e a ativação espera." });
    const active = activeText({ activated_at: at("2026-12-01", "09:30"), activated_by: { id: GESTORA, name: "Ana Gestora" } }, FMT);
    assert.deepEqual(active, { strong: "Ativado em 01/12/2026 09:30", rest: " por Ana Gestora. Os números são os registrados na ativação." });
  });

  it("nomes repetidos: a frase com a quantidade e, só quando vale (guide), a do Contar", () => {
    assert.deepEqual(repeatedNamesText(2, true), {
      strong: "Nomes repetidos:",
      rest: "2 nomes aparecem em mais de um cadastro. Para contar os atendimentos no cadastro certo, filtre pelo técnico e use Contar.",
    });
    // Sem Editar, depois da ativação ou durante a preparação não há Contar: só a 1ª frase.
    assert.deepEqual(repeatedNamesText(2, false), { strong: "Nomes repetidos:", rest: "2 nomes aparecem em mais de um cadastro." });
    assert.equal(repeatedNamesText(1, true).rest.slice(0, 15), "1 nome aparece ");
    assert.equal(repeatedNamesText(1, false).rest, "1 nome aparece em mais de um cadastro.");
  });

  it("nomes repetidos: os considerados de cada cadastro, nunca o 0 da preparação (a API manda 0 sem simulação)", () => {
    assert.equal(repeatedCountText(0, true), null);
    assert.equal(repeatedCountText(12, true), null);
    assert.equal(repeatedCountText(1, false), "1 considerado");
    assert.equal(repeatedCountText(0, false), "0 considerados");
    assert.equal(repeatedCountText(1234, false), "1.234 considerados");
  });
});

describe("preparação do histórico", () => {
  it("lote que diminui segue; o que não diminui espera e tenta de novo até 3 vezes, depois fica com a rotina", () => {
    assert.equal(PREPARE_RETRIES, 3);
    assert.deepEqual(prepareStep(500, 400, 0), { next: "continue", stalls: 0 });
    assert.deepEqual(prepareStep(400, 0, 2), { next: "done" });
    let stalls = 0;
    const steps = [];
    for (let i = 0; i < 4; i++) {
      const step = prepareStep(400, 400, stalls);
      steps.push(step.next);
      if (step.next === "wait") stalls = step.stalls;
    }
    assert.deepEqual(steps, ["wait", "wait", "wait", "background"]);
    // Diminuiu depois de esperar: zera as tentativas.
    assert.deepEqual(prepareStep(400, 399, 2), { next: "continue", stalls: 0 });
  });
});

describe("ativação", () => {
  it("travada pelo motivo, na ordem do servidor; liberada com tudo pronto", () => {
    assert.equal(activationLock(opening()), null);
    assert.equal(activationLock(opening({ active: true })), "O elo por pontos já está ativo.");
    assert.equal(activationLock(opening({ can_edit: false })), "Só supervisor e administrador ativam.");
    assert.equal(activationLock(opening({ activation_enabled: false })), "Ativação ainda não liberada neste servidor.");
    const define = { ...QA_RULES, approved: false, missing: { define: ["late"], approve: ["points_bands"] } };
    assert.equal(activationLock(opening({ activation_enabled: false, rules: define })), "Ativação ainda não liberada neste servidor.");
    assert.equal(activationLock(opening({ rules: define })), "Falta definir regras do elo.");
    assert.equal(activationLock(opening({ rules: { ...QA_RULES, approved: false, missing: { define: [], approve: ["late"] } } })), "Falta aprovar regras do elo.");
    assert.equal(activationLock(opening({ preparation: { pending: 3, total: 120, failed: 1, failed_tickets: [] } })), "O histórico ainda está sendo montado.");
    assert.equal(activationLock(opening({ preparation: { pending: 0, total: 120, failed: 1, failed_tickets: [] } })), "Há OS que não montaram as atividades.");
    assert.equal(activationLock(opening({ fingerprint: null })), "A simulação ainda não está pronta.");
    for (const over of [{ active: true }, { can_edit: false }, { activation_enabled: false }, { fingerprint: null }]) {
      assert.ok(activationLock(opening(over)).endsWith("."));
    }
  });

  it("o diálogo: quantos técnicos em cada categoria e quantas situações ficam fora (sem pendência, sem a frase)", () => {
    assert.deepEqual(activationText(opening(), LABELS), {
      title: "Ativar o elo por pontos?",
      description:
        "Abre o saldo de 12 técnicos: Bronze 9 · Prata 2 · Ouro 1 · Diamante 0. 6 situações sem revisão ficam fora da contagem. " +
        "O elo de 12 meses fica arquivado e a categoria passa a vir dos pontos. Não dá para desfazer.",
    });
    assert.equal(pendingTotal(opening()), 6);
    const one = activationText(opening({ reconciliation: { ...opening().reconciliation, pending: [{ kind: "no_arrival", count: 1 }] } }), LABELS);
    assert.match(one.description, / 1 situação sem revisão fica fora da contagem\. /);
    const none = activationText(opening({ reconciliation: { ...opening().reconciliation, pending: [] } }), LABELS);
    assert.ok(!none.description.includes("sem revisão"));
  });
});

describe("categorias e conciliação", () => {
  it("as quatro categorias na ordem; a que falta na resposta abre pelas regras", () => {
    assert.deepEqual(
      tierTotals(opening()).map((t) => tierBlockText(t)),
      ["9 técnicos · abre com 200 pontos", "2 técnicos · abre com 1.001 pontos", "1 técnico · abre com 1.501 pontos", "0 técnicos · abre com 1.950 pontos"],
    );
    const partial = tierTotals(opening({ totals: { technicians: 1, tiers: [{ tier: "gold", technicians: 1, opening_points: 1501 }] } }));
    assert.deepEqual(
      partial.map((t) => [t.tier, t.technicians, t.opening_points]),
      [
        ["bronze", 0, 200],
        ["silver", 0, 1001],
        ["gold", 1, 1501],
        ["diamond", 0, 1950],
      ],
    );
  });

  it("recebidos × considerados × fora, os revisados para não contar, os a revisar por motivo e o contexto", () => {
    const r = opening().reconciliation;
    assert.deepEqual(reconciliationTotals(r), [
      { label: "Recebidos:", value: "40" },
      { label: "Considerados:", value: "30" },
      { label: "Fora:", value: "10" },
    ]);
    // Recebidos = considerados + revisados para não contar + a revisar.
    assert.equal(r.received, r.counted.total + r.excluded + pendingTotal(opening()));
    assert.equal(excludedText(r), "Revisados para não contar: 4");
    assert.equal(pendingKindsText(r, LABELS), "A revisar, fora até a revisão: Concluída sem chegada 4 · Mesmo técnico de novo na OS 2");
    assert.equal(pendingKindsText({ ...r, pending: [] }, LABELS), null);
    assert.equal(
      contextText(opening().context),
      "120 OS na base, 35 com atendimento concluído · 60 atividades: 40 concluídas, 3 improdutivas, 2 sem desfecho",
    );
    assert.equal(
      contextText({ tickets: 1, tickets_with_completed: 0, activities: 1, results: { open: 1 } }),
      "1 OS na base, 0 com atendimento concluído · 1 atividade: 1 em aberto",
    );
  });
});

describe("revisões", () => {
  it("o texto da revisão: Contar, Contar para, Não contar e a desatualizada; na OS de outra fila, sem o motivo", () => {
    assert.equal(reviewText(review(), LABELS, FMT), "Contar · Chegada confirmada pela loja · Ana Gestora · 27/11");
    assert.equal(
      reviewText(review({ technician: { id: ALFA_2, name: "Técnico Alfa" } }), LABELS, FMT),
      "Contar para Técnico Alfa · Chegada confirmada pela loja · Ana Gestora · 27/11",
    );
    assert.equal(reviewText(review({ decision: "exclude", reason: "Visita de teste" }), LABELS, FMT), "Não contar · Visita de teste · Ana Gestora · 27/11");
    assert.equal(reviewText(review({ stale: true }), LABELS, FMT), "Revisão desatualizada: Contar · Chegada confirmada pela loja · Ana Gestora · 27/11");
    assert.equal(reviewText(review({ reason: null }), LABELS, FMT), "Contar · Ana Gestora · 27/11");
  });

  it("o título do diálogo, o motivo (10 a 500) e o seen (a revisão que a tela mostrou)", () => {
    assert.equal(reviewDialogTitle("count", 3, LABELS), "Contar 3 atendimentos?");
    assert.equal(reviewDialogTitle("exclude", 1, LABELS), "Não contar 1 atendimento?");
    assert.equal(reasonProblem("curto"), "Escreva o motivo com 10 a 500 caracteres.");
    assert.equal(reasonProblem("   dez letras   "), null);
    assert.equal(reasonProblem("x".repeat(501)), "Escreva o motivo com 10 a 500 caracteres.");
    assert.deepEqual(seenOf([record(), record({ activity_id: id(101), review: review() })]), { [id(100)]: null, [id(101)]: review().at });
  });

  it("os erros que releem a página: OS por montar, o elo ativado e outra pessoa revisou; os outros ficam no diálogo", () => {
    assert.equal(HISTORY_NOT_READY, "LEVEL_HISTORY_NOT_READY");
    for (const code of ["LEVEL_HISTORY_NOT_READY", "LEVEL_OPENING_CLOSED", "LEVEL_OPENING_REVIEW_CHANGED"]) {
      assert.equal(reloadsOpening(code), true, code);
    }
    // O duplicado fica como aviso no diálogo ("Contar mesmo assim"); o resto, como erro no diálogo.
    for (const code of ["LEVEL_OPENING_DUPLICATE", "LEVEL_OPENING_TECHNICIAN", "LEVEL_REASON", "LEVEL_OPENING_CHANGED", "QUEUE_FORBIDDEN", "", null, undefined]) {
      assert.equal(reloadsOpening(code), false, String(code));
    }
  });

  it("o técnico do atendimento: o cadastro, o nome do Field Control ou \"Sem técnico\"", () => {
    assert.equal(recordTechnicianName(record()), "Tecnico Alfa");
    assert.equal(recordTechnicianName(record({ technician: null, technician_name: "Tecnico Gama" })), "Tecnico Gama");
    assert.equal(recordTechnicianName(record({ technician: null })), "Sem técnico");
    assert.equal(isHiddenTicket({ hidden: true }), true);
    assert.equal(isHiddenTicket({ id: id(200), code: "OS-000123" }), false);
  });
});

describe("barra de selecionadas", () => {
  const pending = (kind, over = {}) => record({ kind, status: "pending", credited: null, ...over });

  it("Contar (a): todas das regras 1 e 2 pedem \"Técnico que fez o atendimento\" (qualquer técnico, obrigatório)", () => {
    const bar = openingBar(
      [pending("no_technician", { technician: null }), pending("not_technician", { technician: { id: GESTORA, name: "Ana Gestora" } })],
      REPEATED,
    );
    assert.deepEqual(bar.count, { enabled: true, title: null, field: { kind: "performer" } });
    // Já contada na revisão para alguém: continua podendo escolher outro técnico.
    assert.equal(openingBar([pending("no_technician", { technician: null, status: "included" })], REPEATED).count.field.kind, "performer");
  });

  it("Contar (b): o mesmo grupo de nomes repetidos pede \"Contar para\" com os outros cadastros", () => {
    const optional = openingBar([pending("no_arrival"), pending("duplicate", { status: "excluded" })], REPEATED);
    assert.deepEqual(optional.count, {
      enabled: true,
      title: null,
      field: { kind: "registration", required: false, options: [{ id: ALFA_2, name: "Técnico Alfa" }] },
    });
    // Uma que conta por padrão no meio: o cadastro passa a ser obrigatório.
    const required = openingBar([pending("no_arrival"), record()], REPEATED);
    assert.deepEqual(required.count.field, { kind: "registration", required: true, options: [{ id: ALFA_2, name: "Técnico Alfa" }] });
    // As marcadas cobrem todos os cadastros do grupo: não sobra outro para escolher.
    const both = [record(), record({ activity_id: id(101), technician: { id: ALFA_2, name: "Técnico Alfa" } })];
    assert.deepEqual(openingBar(both, REPEATED).count, { enabled: false, title: BAR_TITLES.sameGroup, field: null });
    // Exceções que ainda não contam, cobrindo todo o grupo: contam para o próprio técnico, sem campo.
    const ownOnly = [pending("no_arrival"), pending("no_arrival", { technician: { id: ALFA_2, name: "Técnico Alfa" } })];
    assert.deepEqual(openingBar(ownOnly, REPEATED).count, { enabled: true, title: null, field: null });
  });

  it("Contar (c): exceções das regras 3 a 5 que ainda não contam, sem campo", () => {
    const solo = { technician: { id: BETA, name: "Tecnico Beta" } };
    const bar = openingBar(
      [pending("cancelled_ticket", solo), pending("no_arrival", solo), pending("duplicate", { ...solo, status: "excluded", review: review({ decision: "exclude" }) })],
      REPEATED,
    );
    assert.deepEqual(bar.count, { enabled: true, title: null, field: null });
  });

  it("Contar travado: grupos misturados ou o que já conta, com o motivo", () => {
    const solo = { technician: { id: BETA, name: "Tecnico Beta" } };
    assert.deepEqual(openingBar([pending("no_technician", { technician: null }), pending("no_arrival", solo)], REPEATED).count, {
      enabled: false,
      title: "Marque só situações do mesmo grupo.",
      field: null,
    });
    assert.deepEqual(openingBar([record(solo)], REPEATED).count, { enabled: false, title: "Só exceções que ainda não contam.", field: null });
    assert.equal(openingBar([pending("no_arrival", { ...solo, status: "included" })], REPEATED).count.title, "Só exceções que ainda não contam.");
    // Dois grupos de nomes repetidos diferentes.
    const other = [...REPEATED, { name: "Tecnico Beta", technicians: [{ technician: { id: BETA, name: "Tecnico Beta" }, counted: 1 }, { technician: { id: id(4), name: "Técnico Beta" }, counted: 0 }] }];
    assert.equal(openingBar([record(), record({ activity_id: id(101), ...solo })], other).count.title, "Só exceções que ainda não contam.");
  });

  it("Não contar: qualquer marcada; Voltar ao padrão: só com todas revisadas", () => {
    const reviewed = record({ status: "excluded", review: review({ decision: "exclude" }) });
    assert.deepEqual(openingBar([record(), reviewed], REPEATED).exclude, { enabled: true, title: null });
    assert.deepEqual(openingBar([record(), reviewed], REPEATED).clear, { enabled: false, title: "Só atendimentos revisados." });
    assert.deepEqual(openingBar([reviewed, record({ review: review({ stale: true }) })], REPEATED).clear, { enabled: true, title: null });
    assert.equal(openingBar([], REPEATED).exclude.enabled, false);
  });
});

describe("técnicos", () => {
  const tech = (n, name, over = {}) => ({
    technician: { id: id(n), name },
    email: `${name.toLowerCase().replace(/\s+/g, ".")}@exemplo.com`,
    operational_status: "active",
    counted: 0,
    pending: 0,
    helper: 0,
    file_count: 0,
    tier: "bronze",
    opening_points: 200,
    ...over,
  });
  const LIST = Object.freeze([
    tech(11, "Tecnico Beta", { counted: 60, tier: "silver", opening_points: 1001 }),
    tech(12, "Técnico Alfa", { counted: 5, pending: 2 }),
    tech(13, "Tecnico Gama", { counted: 120, tier: "gold", opening_points: 1501, operational_status: "inactive" }),
    tech(14, "Tecnico Delta", { counted: 60, tier: "silver", opening_points: 1001, pending: 1 }),
  ]);
  const base = { q: "", tier: "", withPending: false, sort: "name" };
  const names = (rows) => rows.map((t) => t.technician.name);

  it("busca sem acento (nome ou e-mail), categoria e \"Com situações a revisar\"; as ordens", () => {
    assert.deepEqual(names(technicianRows(LIST, base)), ["Técnico Alfa", "Tecnico Beta", "Tecnico Delta", "Tecnico Gama"]);
    assert.deepEqual(names(technicianRows(LIST, { ...base, q: "tecnico alfa" })), ["Técnico Alfa"]);
    assert.deepEqual(names(technicianRows(LIST, { ...base, q: "gama@exemplo" })), ["Tecnico Gama"]);
    assert.deepEqual(names(technicianRows(LIST, { ...base, tier: "silver" })), ["Tecnico Beta", "Tecnico Delta"]);
    assert.deepEqual(names(technicianRows(LIST, { ...base, withPending: true })), ["Técnico Alfa", "Tecnico Delta"]);
    assert.deepEqual(names(technicianRows(LIST, { ...base, sort: "counted" })), ["Tecnico Gama", "Tecnico Beta", "Tecnico Delta", "Técnico Alfa"]);
    assert.deepEqual(names(technicianRows(LIST, { ...base, sort: "tier" })), ["Tecnico Gama", "Tecnico Beta", "Tecnico Delta", "Técnico Alfa"]);
  });

  it("a contagem dos chips: cada uma com os outros filtros", () => {
    assert.deepEqual(technicianFacets(LIST, base), { tiers: { bronze: 1, silver: 2, gold: 1, diamond: 0 }, withPending: 2 });
    assert.deepEqual(technicianFacets(LIST, { ...base, withPending: true }), { tiers: { bronze: 1, silver: 1, gold: 0, diamond: 0 }, withPending: 2 });
    assert.deepEqual(technicianFacets(LIST, { ...base, tier: "silver" }), { tiers: { bronze: 1, silver: 2, gold: 1, diamond: 0 }, withPending: 1 });
  });

  it("o nome do técnico do filtro: da tabela, de um atendimento ou \"Técnico escolhido\"", () => {
    assert.equal(technicianLabel(id(11), LIST), "Tecnico Beta");
    assert.equal(technicianLabel(GESTORA, LIST, [record({ technician: { id: GESTORA, name: "Ana Gestora" } })]), "Ana Gestora");
    assert.equal(technicianLabel(id(77), LIST, [record({ credited: { id: id(77), name: "Tecnico Eta" } })]), "Tecnico Eta");
    assert.equal(technicianLabel(id(78), LIST), "Técnico escolhido");
  });
});

describe("planilhas", () => {
  it("os dois cabeçalhos exatos", () => {
    assert.equal(TECHNICIANS_CSV_HEADER.join(";"), "tecnico;email;situacao;considerados;a_revisar;como_auxiliar;na_ficha;categoria;abertura");
    assert.equal(
      RECORDS_CSV_HEADER.join(";"),
      "os;atividade;tecnico;creditado;concluida_em;origem;motivo;situacao;revisao;revisao_motivo;revisado_por;revisado_em",
    );
  });

  it("técnicos: rótulos e números crus", () => {
    const row = technicianCsvRow(
      {
        technician: { id: ALFA, name: "Tecnico Alfa" },
        email: "tecnico.alfa@exemplo.com",
        operational_status: "blocked",
        counted: 1234,
        pending: 2,
        helper: 1,
        file_count: 1300,
        tier: "diamond",
        opening_points: 1950,
      },
      LABELS,
    );
    assert.deepEqual(row, ["Tecnico Alfa", "tecnico.alfa@exemplo.com", "Bloqueado", 1234, 2, 1, 1300, "Diamante", 1950]);
    assert.equal(row.length, TECHNICIANS_CSV_HEADER.length);
  });

  it("atendimentos: datas dd/mm/aaaa HH:mm, rótulos; OS de outra fila sem código e sem o motivo da revisão", () => {
    const included = record({
      seq: 2,
      source: "fieldcontrol",
      kind: "no_arrival",
      status: "included",
      credited: { id: ALFA_2, name: "Técnico Alfa" },
      review: review({ technician: { id: ALFA_2, name: "Técnico Alfa" } }),
    });
    const row = recordCsvRow(included, LABELS, FMT);
    assert.deepEqual(row, [
      "OS-000123",
      2,
      "Tecnico Alfa",
      "Técnico Alfa",
      "19/11/2026 15:00",
      "Field Control",
      "Concluída sem chegada",
      "Contada na revisão",
      "Contar para Técnico Alfa",
      "Chegada confirmada pela loja",
      "Ana Gestora",
      "27/11/2026 14:05",
    ]);
    assert.equal(row.length, RECORDS_CSV_HEADER.length);
    const hidden = recordCsvRow({ ...included, ticket: { hidden: true }, review: review({ reason: null, stale: true }) }, LABELS, FMT);
    assert.equal(hidden[0], HIDDEN_TICKET);
    assert.equal(hidden[8], "Revisão desatualizada: Contar");
    assert.equal(hidden[9], "");
    assert.deepEqual(recordCsvRow(record(), LABELS, FMT).slice(5), ["Maxx Field", "", "Conta", "", "", "", ""]);
  });
});

/** O texto de um arquivo com as quebras de linha do Linux (o checkout no Windows vem com CRLF). */
const readText = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");

/** O bloco de uma atribuição Python de `name` (dict), do abre ao fecha correspondente (sem contar o que está entre aspas). */
function pythonBlock(text, name) {
  const start = new RegExp(`^${name}\\b[^=\\n]*=\\s*([({\\[])`, "m").exec(text);
  if (!start) return undefined;
  const open = start.index + start[0].length - 1;
  let depth = 0;
  let quote = null;
  for (let i = open; i < text.length; i++) {
    const ch = text[i];
    if (quote) {
      if (ch === "\\") i += 1;
      else if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") quote = ch;
    else if ("({[".includes(ch)) depth += 1;
    else if (")}]".includes(ch)) depth -= 1;
    if (depth === 0) return text.slice(open + 1, i);
  }
  return undefined;
}

/** Os pares `Enum.MEMBRO: "Rótulo"` de um dict Python, com o valor do membro lido da classe do enum em `enums`. */
function pythonLabels(block, enums) {
  const out = {};
  for (const m of block.matchAll(/(?:"([^"]+)"|(\w+)\.(\w+))\s*:\s*"([^"]*)"/g)) {
    let key = m[1];
    if (!key) {
      const klass = new RegExp(`^class ${m[2]}\\b[^\\n]*:\\n((?:[ \\t]+[^\\n]*\\n|\\n)*)`, "m").exec(enums);
      const member = klass ? new RegExp(`^\\s+${m[3]}\\s*=\\s*"([^"]+)"`, "m").exec(klass[1]) : null;
      key = member ? member[1] : m[3].toLowerCase();
    }
    out[key] = m[4];
  }
  return out;
}

describe("iguais ao servidor (com a pasta backend ao lado)", () => {
  const labelsPy = new URL("../../backend/app/core/labels.py", import.meta.url);
  const enumsPy = new URL("../../backend/app/core/enums.py", import.meta.url);
  const skip = !existsSync(labelsPy) && "backend/app/core/labels.py ausente";
  for (const [name, labels] of [
    ["OPENING_EXCEPTION", "OPENING_EXCEPTION_LABELS"],
    ["OPENING_DECISION", "OPENING_DECISION_LABELS"],
    ["OPENING_RECORD_STATUS", "OPENING_RECORD_STATUS_LABELS"],
  ]) {
    it(`${labels} = ${name}`, { skip }, () => {
      const block = pythonBlock(readText(labelsPy), labels);
      assert.ok(block, `${labels} não encontrado em backend/app/core/labels.py`);
      const enums = existsSync(enumsPy) ? readText(enumsPy) : "";
      assert.deepEqual(pythonLabels(block, enums), C[name]);
    });
  }

  const servicePy = new URL("../../backend/app/services/level_opening.py", import.meta.url);
  const noService = !existsSync(servicePy) && "backend/app/services/level_opening.py ausente";
  it("os códigos que releem a página saem do serviço da abertura, com o HTTP que a tela trata", { skip: noService }, () => {
    const text = readText(servicePy);
    for (const [code, status] of [
      ["LEVEL_HISTORY_NOT_READY", 422],
      ["LEVEL_OPENING_CLOSED", 422],
      ["LEVEL_OPENING_REVIEW_CHANGED", 409],
    ]) {
      assert.match(text, new RegExp(`"${code}",\\s*${status}\\b`), code);
      assert.equal(reloadsOpening(code), true, code);
    }
  });
});
