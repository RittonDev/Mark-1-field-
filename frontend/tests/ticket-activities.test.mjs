// Elo por pontos, Etapa 2 (aba "Atividades" da OS): a linha de cada atividade (lib/ticketActivities.ts) com os
// formatadores de verdade de lib/format.ts: a atividade do Field Control sem agenda (começa por "Aberta"), a chegada em
// outro dia (o dia volta a aparecer), os três casos do técnico (com cadastro, só o nome do Field Control, sem nenhum) e o
// link da ficha só para o técnico (o responsável da gestão fica só com o nome), "(corrigida)" no lugar de "(marcou … sem
// internet)", a fonte e a distância da chegada, as notas e o vazio da aba pela situação da OS. Também os rótulos
// ACTIVITY_RESULT e ARRIVAL_SOURCE de lib/constants.ts (o app recebe o arquivo: sem números) e, com a pasta backend ao lado,
// iguais aos de backend/app/core/labels.py; sem ela (contêiner só da web), essa pula.
// Dados fictícios. Sem dependência nova: node:test com o type stripping do Node 22.
// Na pasta frontend: node --experimental-strip-types --test "tests/*.test.mjs"
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { describe, it } from "node:test";
import { FAR_FROM_STORE_M } from "../src/components/ticket/geo.ts";
import * as C from "../src/lib/constants.ts";
import { dayKey, formatShort, formatTime } from "../src/lib/format.ts";
import {
  activitiesEmpty,
  ACTIVITY_FAR_M,
  activityNotes,
  activityTechnician,
  activityTimes,
  activityView,
  NO_TECHNICIAN,
} from "../src/lib/ticketActivities.ts";

const ALFA = "00000000-0000-4000-8000-0000000000a1";
const BETA = "00000000-0000-4000-8000-0000000000b2";
const GESTORA = "00000000-0000-4000-8000-0000000000c3";
const ANALISTA = "00000000-0000-4000-8000-0000000000e5";

/** O ano de hoje no fuso da operação: o formatShort mostra o ano só quando é outro. */
const YEAR = Number(dayKey(new Date()).slice(0, 4));

/** Um horário de São Paulo ("11-19", "09:00") no ano de hoje, em ISO (UTC). */
const at = (monthDay, time, year = YEAR) => new Date(`${year}-${monthDay}T${time}:00-03:00`).toISOString();

const FORMAT = { short: formatShort, time: formatTime, day: dayKey };

/** Uma atividade nativa de Tecnico Alfa, aberta em 19/11 às 08:00 e ainda sem nada. */
const BASE = Object.freeze({
  id: "00000000-0000-4000-8000-000000000001",
  seq: 1,
  source: "native",
  external_ref: null,
  technician: { id: ALFA, name: "Tecnico Alfa" },
  technician_name: null,
  helpers: [],
  scheduled_start: null,
  scheduled_end: null,
  en_route_at: null,
  en_route_declared_at: null,
  arrived_at: null,
  arrived_declared_at: null,
  arrival_source: null,
  arrival_distance_m: null,
  finished_at: null,
  finished_declared_at: null,
  result: "open",
  reason: null,
  opened_at: at("11-19", "08:00"),
  corrected_from: null,
  corrected_at: null,
  corrected_by: null,
  times_corrected: null,
  times_corrected_at: null,
  technician_role: "technician",
});

const activity = (over = {}) => ({ ...BASE, ...over });
const times = (a) => activityTimes(a, FORMAT).map((part) => part.text);

describe("lib/format.ts como a aba usa", () => {
  it("o dia e a hora no fuso da operação: 19/11 e 09:00", () => {
    assert.match(formatShort(at("11-19", "09:00")), /^19\/11\D+09:00$/);
    assert.equal(formatTime(at("11-19", "09:00")), "09:00");
    assert.equal(dayKey(at("11-19", "23:30")), `${YEAR}-11-19`);
  });
});

describe("a linha das horas", () => {
  it("nativa com combinado: o 1º campo com o dia; os seguintes, só a hora no mesmo dia", () => {
    const a = activity({
      scheduled_start: at("11-19", "09:00"),
      scheduled_end: at("11-19", "10:00"),
      en_route_at: at("11-19", "09:30"),
      arrived_at: at("11-19", "10:12"),
      arrival_source: "app",
      finished_at: at("11-19", "11:40"),
      result: "completed",
    });
    assert.deepEqual(times(a), [
      `Combinado ${formatShort(at("11-19", "09:00"))}–10:00`,
      "Saída 09:30",
      "Chegada 10:12",
      "Fim 11:40",
    ]);
  });

  it("Field Control sem agenda: começa por \"Aberta\" (a hora da task) e a nota \"Field Control\"", () => {
    const a = activity({
      source: "fieldcontrol",
      external_ref: "task-0001",
      opened_at: at("11-19", "09:00"),
      arrived_at: at("11-19", "10:00"),
      arrival_source: "fieldcontrol",
      finished_at: at("11-19", "15:00"),
      result: "completed",
    });
    assert.deepEqual(times(a), [`Aberta ${formatShort(at("11-19", "09:00"))}`, "Chegada 10:00", "Fim 15:00"]);
    assert.deepEqual(activityNotes(a, FORMAT), ["Field Control"]);
    // Sem a fonte "pela central" e sem distância: só o que existe aparece.
    assert.ok(!times(a).some((text) => /central|loja/.test(text)));
  });

  it("chegada em outro dia: o dia volta a aparecer, e o campo seguinte no mesmo dia sai só com a hora", () => {
    const a = activity({
      scheduled_start: at("11-19", "09:00"),
      scheduled_end: at("11-19", "10:00"),
      arrived_at: at("11-20", "08:10"),
      finished_at: at("11-20", "09:00"),
      result: "completed",
    });
    assert.deepEqual(times(a), [
      `Combinado ${formatShort(at("11-19", "09:00"))}–10:00`,
      `Chegada ${formatShort(at("11-20", "08:10"))}`,
      "Fim 09:00",
    ]);
  });

  it("combinado que passa da meia-noite: o fim com o dia; o campo seguinte compara com ele", () => {
    const a = activity({
      scheduled_start: at("11-19", "22:00"),
      scheduled_end: at("11-20", "02:00"),
      en_route_at: at("11-20", "01:00"),
    });
    assert.deepEqual(times(a), [
      `Combinado ${formatShort(at("11-19", "22:00"))}–${formatShort(at("11-20", "02:00"))}`,
      "Saída 01:00",
    ]);
  });

  it("de outro ano, o dia sai com o ano (o formatShort)", () => {
    const a = activity({ source: "fieldcontrol", opened_at: at("03-10", "09:00", YEAR - 1) });
    const [first] = times(a);
    assert.equal(first, `Aberta ${formatShort(at("03-10", "09:00", YEAR - 1))}`);
    assert.match(first, new RegExp(`10/03/${String(YEAR - 1).slice(2)}`));
  });

  it("(marcou … sem internet): a hora do aparelho, com o dia só quando é outro que o do campo", () => {
    const a = activity({
      en_route_at: at("11-19", "09:40"),
      en_route_declared_at: at("11-19", "09:30"),
      arrived_at: at("11-20", "00:10"),
      arrived_declared_at: at("11-19", "23:50"),
      arrival_source: "app_offline",
      finished_at: at("11-20", "01:00"),
      finished_declared_at: at("11-20", "00:55"),
      result: "completed",
    });
    assert.deepEqual(times(a), [
      `Aberta ${formatShort(at("11-19", "08:00"))}`,
      "Saída 09:40 (marcou 09:30 sem internet)",
      `Chegada ${formatShort(at("11-20", "00:10"))} (marcou ${formatShort(at("11-19", "23:50"))} sem internet)`,
      "Fim 01:00 (marcou 00:55 sem internet)",
    ]);
  });

  it("(corrigida) no lugar de (marcou … sem internet) quando a central corrigiu o campo", () => {
    const a = activity({
      en_route_at: at("11-19", "09:20"),
      en_route_declared_at: at("11-19", "09:10"),
      arrived_at: at("11-19", "10:30"),
      arrived_declared_at: at("11-19", "09:15"),
      arrival_source: "app_offline",
      finished_at: at("11-19", "11:40"),
      result: "completed",
      times_corrected: { arrival: [at("11-19", "10:40"), at("11-19", "10:30")], finished: [at("11-19", "12:00"), at("11-19", "11:40")] },
      times_corrected_at: at("11-21", "14:00"),
    });
    assert.deepEqual(times(a), [
      `Aberta ${formatShort(at("11-19", "08:00"))}`,
      "Saída 09:20 (marcou 09:10 sem internet)",
      "Chegada 10:30 (corrigida)",
      "Fim 11:40 (corrigida)",
    ]);
    assert.deepEqual(activityNotes(a, FORMAT), ["Horários corrigidos em 21/11"]);
  });

  it("chegada pela central e a distância até a loja (longe acima de 1 km, em vermelho, com a distância no title)", () => {
    const base = { arrived_at: at("11-19", "10:00"), arrival_source: "central" };
    assert.deepEqual(times(activity({ ...base, arrival_distance_m: 80 })).slice(1), ["Chegada 10:00", "pela central", "a 80 m da loja"]);
    assert.deepEqual(times(activity({ ...base, arrival_distance_m: 1000 })).slice(-1), ["a 1.000 m da loja"]);
    const far = activityTimes(activity({ ...base, arrival_source: "app", arrival_distance_m: 3420 }), FORMAT);
    assert.deepEqual(far.slice(1), [{ text: "Chegada 10:00" }, { text: "longe da loja", danger: true, title: "a 3,4 km da loja" }]);
    assert.equal(ACTIVITY_FAR_M, FAR_FROM_STORE_M);
  });
});

describe("o técnico, o resultado e as notas", () => {
  it("os três casos do técnico: com cadastro (link), só o nome do Field Control (sem link), sem nenhum", () => {
    assert.deepEqual(activityTechnician(activity()), { id: ALFA, name: "Tecnico Alfa", linkable: true });
    assert.deepEqual(activityTechnician(activity({ technician: null, technician_name: " Tecnico Gama ", technician_role: null })), {
      id: null,
      name: "Tecnico Gama",
      linkable: false,
    });
    assert.deepEqual(activityTechnician(activity({ technician: null, technician_name: null, technician_role: null })), {
      id: null,
      name: NO_TECHNICIAN,
      linkable: false,
    });
    assert.deepEqual(activityTechnician(activity({ technician: null, technician_name: "  ", technician_role: null })), {
      id: null,
      name: "Sem técnico",
      linkable: false,
    });
  });

  it("link da ficha só para o técnico: o responsável da gestão (analista que assumiu a OS) fica só com o nome", () => {
    const analyst = activity({ technician: { id: ANALISTA, name: "Analista Exemplo" }, technician_role: "analyst" });
    assert.deepEqual(activityTechnician(analyst), { id: ANALISTA, name: "Analista Exemplo", linkable: false });
    for (const role of ["admin", "supervisor", "requester"]) {
      assert.equal(activityTechnician(activity({ technician_role: role })).linkable, false, role);
    }
    // A API sem o papel (o cadastro sumiu entre a leitura e agora): sem link, como a gestão.
    assert.equal(activityTechnician(activity({ technician_role: null })).linkable, false);
    // O técnico, de qualquer situação: o link.
    assert.equal(activityTechnician(activity({ technician: { id: BETA, name: "Tecnico Beta" }, technician_role: "technician" })).linkable, true);
    // Só o nome do Field Control: sem id (sem link), mesmo com um papel na resposta.
    assert.deepEqual(activityTechnician(activity({ technician: null, technician_name: "Tecnico Gama", technician_role: "technician" })), {
      id: null,
      name: "Tecnico Gama",
      linkable: false,
    });
    // A linha inteira leva o mesmo responsável.
    assert.deepEqual(activityView(analyst, FORMAT, C.ACTIVITY_RESULT).technician, { id: ANALISTA, name: "Analista Exemplo", linkable: false });
    assert.equal(activityView(activity(), FORMAT, C.ACTIVITY_RESULT).technician.linkable, true);
  });

  it("a linha de cima: \"Atividade 2\", os auxiliares (\"e mais 2\"), o resultado e o motivo", () => {
    const view = activityView(
      activity({
        seq: 2,
        helpers: [
          { id: BETA, name: "Tecnico Beta" },
          { id: "00000000-0000-4000-8000-0000000000d4", name: "Tecnico Delta" },
        ],
        result: "unproductive",
        reason: "Loja Exemplo fechada",
        finished_at: at("11-19", "10:30"),
      }),
      FORMAT,
      C.ACTIVITY_RESULT,
    );
    assert.equal(view.title, "Atividade 2");
    assert.deepEqual(view.helpers, { text: "e mais 2", names: ["Tecnico Beta", "Tecnico Delta"] });
    assert.equal(view.result, "Improdutiva");
    assert.equal(view.reason, "Loja Exemplo fechada");
    assert.deepEqual(activityView(activity(), FORMAT, C.ACTIVITY_RESULT).helpers, { text: "", names: [] });
    assert.equal(activityView(activity({ result: "reassigned" }), FORMAT, C.ACTIVITY_RESULT).result, "Técnico trocado");
  });

  it("técnico corrigido: quando, por quem e quem era (sem um deles, a parte some)", () => {
    const corrected = {
      technician: { id: BETA, name: "Tecnico Beta" },
      corrected_from: { id: ALFA, name: "Tecnico Alfa" },
      corrected_at: at("11-20", "16:00"),
      corrected_by: { id: GESTORA, name: "Ana Gestora" },
    };
    assert.deepEqual(activityNotes(activity(corrected), FORMAT), ["Técnico corrigido em 20/11 por Ana Gestora (era Tecnico Alfa)"]);
    assert.deepEqual(activityNotes(activity({ ...corrected, corrected_by: null, corrected_from: null }), FORMAT), ["Técnico corrigido em 20/11"]);
    const all = activityNotes(
      activity({ ...corrected, source: "fieldcontrol", times_corrected: { en_route: [at("11-19", "09:00"), at("11-19", "09:10")] }, times_corrected_at: at("11-21", "08:00") }),
      FORMAT,
    );
    assert.deepEqual(all, ["Técnico corrigido em 20/11 por Ana Gestora (era Tecnico Alfa)", "Horários corrigidos em 21/11", "Field Control"]);
  });
});

describe("o vazio da aba pela situação da OS", () => {
  const OPEN = ["new", "triage", "assigned", "scheduled", "en_route", "in_progress", "on_hold_customer", "on_hold_vendor", "reopened"];
  const ENDED = ["resolved", "closed", "cancelled"];

  it("OS aberta: \"Nenhuma atividade ainda.\" e \"A atividade começa quando a OS ganha um técnico.\"", () => {
    for (const status of OPEN) {
      assert.deepEqual(
        activitiesEmpty(status),
        { title: "Nenhuma atividade ainda.", description: "A atividade começa quando a OS ganha um técnico." },
        status,
      );
    }
  });

  it("OS resolvida, fechada ou cancelada: só o título (a atividade não começa mais quando ela ganha um técnico)", () => {
    for (const status of ENDED) {
      assert.deepEqual(activitiesEmpty(status), { title: "Nenhuma atividade ainda.", description: null }, status);
    }
  });

  it("toda situação de lib/constants.ts cai num dos dois grupos", () => {
    assert.deepEqual([...OPEN, ...ENDED].sort(), Object.keys(C.STATUS).sort());
  });
});

const RESULT = {
  open: "Em aberto",
  completed: "Concluída",
  unproductive: "Improdutiva",
  rescheduled: "Remarcada",
  reassigned: "Técnico trocado",
  cancelled: "Cancelada",
  unfinished: "Sem desfecho",
};
const ARRIVAL = { app: "Pelo app", app_offline: "Pelo app sem internet", central: "Pela central", fieldcontrol: "Field Control" };

describe("lib/constants.ts: os rótulos das atividades (o app recebe este arquivo)", () => {
  it("ACTIVITY_RESULT e ARRIVAL_SOURCE: os rótulos exatos, na ordem", () => {
    assert.deepEqual(C.ACTIVITY_RESULT, RESULT);
    assert.deepEqual(Object.keys(C.ACTIVITY_RESULT), Object.keys(RESULT));
    assert.deepEqual(C.ARRIVAL_SOURCE, ARRIVAL);
  });

  it("nenhum texto com dígito nem \"Ex.:\"", () => {
    for (const text of [...Object.values(C.ACTIVITY_RESULT), ...Object.values(C.ARRIVAL_SOURCE)]) {
      assert.ok(!/\d|Ex\.:/.test(text), text);
    }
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
    ["ACTIVITY_RESULT", "ACTIVITY_RESULT_LABELS"],
    ["ARRIVAL_SOURCE", "ARRIVAL_SOURCE_LABELS"],
  ]) {
    it(`${labels} = ${name}`, { skip }, () => {
      const block = pythonBlock(readText(labelsPy), labels);
      assert.ok(block, `${labels} não encontrado em backend/app/core/labels.py`);
      const enums = existsSync(enumsPy) ? readText(enumsPy) : "";
      assert.deepEqual(pythonLabels(block, enums), C[name]);
    });
  }
});
