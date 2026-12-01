// Integração no formato do "Criar OS" do Field Control (contrato qa/fc-integracao-contrato.md, §4): os textos e as regras
// do cartão "API de integração" (lib/integration.ts), os cadastros de acordos de atendimento e tipos de atividade, os
// campos novos da OS (Prazo, ID externo, acordo, tipo de atividade, coordenadas), o Prazo no rascunho da Nova OS (o
// rascunho guardado antes do campo continua abrindo) e a origem "Integração" (igual ao SOURCE_LABELS de
// backend/app/core/labels.py, com a pasta backend ao lado; sem ela, essa pula). Dados fictícios. Sem dependência nova:
// node:test com o type stripping do Node 22. Na pasta frontend: node --experimental-strip-types --test "tests/*.test.mjs"
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { describe, it } from "node:test";
import { blankDraft, DRAFT_VERSION, draftDeadline, isFilled, restoredDraft } from "../src/components/new-ticket/draft.ts";
import { TICKET_SOURCE } from "../src/lib/constants.ts";
import {
  activeKeyCount,
  API_KEY_HEADER,
  cleanName,
  coordsMapsUrl,
  coordsText,
  deadlineValue,
  DISABLE_CONFIRM,
  duplicateName,
  filterByName,
  foldName,
  identificationExtras,
  integrationState,
  KEY_NAME,
  KEY_STATE_LABEL,
  keyNameProblem,
  keyNameReady,
  keyPreview,
  keyState,
  lastUseText,
  nameLength,
  ORDERS_ROUTE,
  OS_CATALOG_NAME,
  OS_CATALOG_ORDER,
  OS_CATALOGS,
  osCatalogNameProblem,
  revokeConfirm,
  SEARCH_FROM,
  SECRET_WARNING,
  shortId,
  sortKeys,
  toggleLabel,
  toggleToast,
} from "../src/lib/integration.ts";

const ID = "3f2c8a1e-5b7d-4c9a-8e6f-1a2b3c4d5e6f";
const key = (over = {}) => ({
  id: ID,
  name: "ERP Exemplo",
  prefix: "mfk_AbCdEfGh",
  created_at: "2026-11-20T12:00:00Z",
  created_by: { id: "u-1", name: "Admin Exemplo" },
  last_used_at: null,
  revoked_at: null,
  ...over,
});

describe("cartão API de integração: rota, cabeçalho e aviso", () => {
  it("a rota e o cabeçalho do contrato", () => {
    assert.equal(ORDERS_ROUTE, "POST /api/v1/orders");
    assert.equal(API_KEY_HEADER, "X-Api-Key");
  });
  it("o aviso da chave nova, à letra", () => {
    assert.equal(SECRET_WARNING, "Guarde agora: ela não aparece de novo.");
  });
});

describe("nome da chave (3 a 80)", () => {
  it("limites iguais aos do POST /integration/keys", () => {
    assert.deepEqual(KEY_NAME, { min: 3, max: 80 });
  });
  it("em branco: sem erro, mas não pode criar", () => {
    assert.equal(keyNameProblem(""), null);
    assert.equal(keyNameProblem("   "), null);
    assert.equal(keyNameReady("   "), false);
  });
  it("curto, no limite e longo", () => {
    assert.equal(keyNameProblem("ab"), "Use pelo menos 3 caracteres.");
    assert.equal(keyNameProblem("  ab  "), "Use pelo menos 3 caracteres.");
    assert.equal(keyNameReady("ab"), false);
    assert.equal(keyNameProblem("ERP"), null);
    assert.equal(keyNameReady("ERP"), true);
    assert.equal(keyNameProblem("a".repeat(80)), null);
    assert.equal(keyNameReady("a".repeat(80)), true);
    assert.equal(keyNameProblem("a".repeat(81)), "Use no máximo 80 caracteres.");
    assert.equal(keyNameReady("a".repeat(81)), false);
  });
  it("espaços: as pontas saem e os do meio juntam", () => {
    assert.equal(cleanName("  ERP   Loja  Exemplo "), "ERP Loja Exemplo");
    assert.equal(nameLength(" a  b "), 3);
  });
});

describe("lista de chaves", () => {
  it("situação de cada chave", () => {
    assert.equal(keyState(key()), "active");
    assert.equal(keyState(key({ revoked_at: "2026-11-25T10:00:00Z" })), "revoked");
    assert.deepEqual(KEY_STATE_LABEL, { active: "Ativa", revoked: "Revogada" });
  });
  it("ativas primeiro (a mais nova em cima), depois as revogadas (a última revogada em cima)", () => {
    const list = [
      key({ id: "a", name: "Antiga", created_at: "2026-10-01T12:00:00Z" }),
      key({ id: "r1", name: "Revogada cedo", created_at: "2026-09-01T12:00:00Z", revoked_at: "2026-10-05T12:00:00Z" }),
      key({ id: "n", name: "Nova", created_at: "2026-11-30T12:00:00Z" }),
      key({ id: "r2", name: "Revogada tarde", created_at: "2026-08-01T12:00:00Z", revoked_at: "2026-11-29T12:00:00Z" }),
    ];
    const before = list.map((k) => k.id);
    assert.deepEqual(sortKeys(list).map((k) => k.id), ["n", "a", "r2", "r1"]);
    assert.deepEqual(list.map((k) => k.id), before, "não mexe na lista de entrada");
  });
  it("o começo da chave com reticências", () => {
    assert.equal(keyPreview("mfk_AbCdEfGh"), "mfk_AbCdEfGh…");
  });
  it("último uso: nunca usada ou a data no formato de quem chama", () => {
    assert.equal(lastUseText(key(), () => "x"), "Nunca usada");
    assert.equal(lastUseText(key({ last_used_at: "2026-11-30T15:00:00Z" }), (v) => `em ${v.slice(0, 10)}`), "em 2026-11-30");
  });
  it("conta só as ativas", () => {
    assert.equal(activeKeyCount([key(), key({ revoked_at: "2026-11-25T10:00:00Z" }), key()]), 2);
  });
});

describe("ligada ou desligada", () => {
  it("desligada: recusa mesmo com chave ativa", () => {
    assert.deepEqual(integrationState(false, [key()]), {
      label: "Desligada",
      hint: "As chamadas são recusadas, mesmo com chave ativa.",
    });
  });
  it("ligada sem chave ativa (a revogada não conta)", () => {
    assert.deepEqual(integrationState(true, [key({ revoked_at: "2026-11-25T10:00:00Z" })]), {
      label: "Ligada",
      hint: "Nenhuma chave ativa: crie uma para começar.",
    });
  });
  it("ligada com uma e com várias", () => {
    assert.equal(integrationState(true, [key()]).hint, "Uma chave ativa.");
    assert.equal(integrationState(true, [key(), key(), key({ revoked_at: "2026-11-25T10:00:00Z" })]).hint, "2 chaves ativas.");
  });
  it("o botão e o aviso de cada lado", () => {
    assert.equal(toggleLabel(true), "Desligar");
    assert.equal(toggleLabel(false), "Ligar");
    assert.equal(toggleToast(true), "Integração ligada");
    assert.equal(toggleToast(false), "Integração desligada");
  });
});

describe("confirmações", () => {
  it("desligar", () => {
    assert.deepEqual({ ...DISABLE_CONFIRM }, {
      title: "Desligar a integração?",
      description: "As chamadas passam a ser recusadas até ligar de novo. As chaves continuam.",
      confirmLabel: "Desligar",
    });
  });
  it("revogar diz o nome e que não volta", () => {
    assert.deepEqual(revokeConfirm("ERP Exemplo"), {
      title: "Revogar a chave “ERP Exemplo”?",
      description: "Quem usa esta chave deixa de abrir OS na hora. Não dá para desfazer.",
      confirmLabel: "Revogar",
    });
  });
  it("textos da tela terminam com ponto (títulos com interrogação)", () => {
    const sentences = [
      SECRET_WARNING,
      DISABLE_CONFIRM.description,
      revokeConfirm("ERP Exemplo").description,
      integrationState(false, []).hint,
      integrationState(true, []).hint,
      integrationState(true, [key()]).hint,
      keyNameProblem("ab"),
      keyNameProblem("a".repeat(81)),
    ];
    for (const text of sentences) assert.match(text, /\.$/, text);
    assert.match(DISABLE_CONFIRM.title, /\?$/);
    assert.match(revokeConfirm("X").title, /\?$/);
  });
});

describe("Acordos de atendimento e Tipos de atividade", () => {
  it("rotas, chaves e o campo da integração de cada um", () => {
    const rows = OS_CATALOG_ORDER.map((kind) => {
      const c = OS_CATALOGS[kind];
      return [kind, c.title, c.path, c.queryKey, c.apiField];
    });
    assert.deepEqual(rows, [
      ["agreements", "Acordos de atendimento", "/service-agreements", "service-agreements", "serviceAgreement"],
      ["taskTypes", "Tipos de atividade", "/task-types", "task-types", "taskType"],
    ]);
  });
  it("textos curtos, com ponto onde é frase, sem Ex.:", () => {
    for (const kind of OS_CATALOG_ORDER) {
      const c = OS_CATALOGS[kind];
      for (const text of [c.description, c.noMatch, c.duplicate]) assert.match(text, /\.$/, text);
      for (const text of Object.values(c)) assert.ok(!/Ex\.:/.test(text), text);
    }
  });
  it("nome de 2 a 160", () => {
    assert.deepEqual(OS_CATALOG_NAME, { min: 2, max: 160 });
    assert.equal(osCatalogNameProblem(""), null);
    assert.equal(osCatalogNameProblem("A"), "Use pelo menos 2 caracteres.");
    assert.equal(osCatalogNameProblem("Padrão"), null);
    assert.equal(osCatalogNameProblem("a".repeat(160)), null);
    assert.equal(osCatalogNameProblem("a".repeat(161)), "Use no máximo 160 caracteres.");
  });
  it("nome repetido sem acento e sem maiúsculas, menos o próprio item", () => {
    const list = [
      { id: "1", name: "Acordo Padrão" },
      { id: "2", name: "Instalação" },
    ];
    assert.equal(duplicateName(list, " acordo   padrao "), true);
    assert.equal(duplicateName(list, "Acordo Padrão", "1"), false);
    assert.equal(duplicateName(list, "INSTALACAO", "1"), true);
    assert.equal(duplicateName(list, "Manutenção"), false);
    assert.equal(duplicateName(list, "   "), false);
    assert.equal(foldName("  Ação  Rápida "), "acao rapida");
  });
  it("busca sem acento; vazia devolve todos", () => {
    const list = [{ name: "Acordo Padrão" }, { name: "Acordo Expresso" }, { name: "Instalação" }];
    assert.deepEqual(filterByName(list, "padrao").map((i) => i.name), ["Acordo Padrão"]);
    assert.deepEqual(filterByName(list, "ACORDO").length, 2);
    assert.equal(filterByName(list, "  ").length, 3);
    assert.equal(SEARCH_FROM, 13);
  });
  it("o começo do id na tabela", () => {
    assert.equal(shortId(ID), "3f2c8a1e…");
    assert.equal(shortId("abc"), "abc");
  });
});

describe("campos novos da OS", () => {
  it("Prazo no formato do campo de data", () => {
    assert.equal(deadlineValue("2026-12-05"), "2026-12-05");
    assert.equal(deadlineValue("2026-12-05T00:00:00Z"), "2026-12-05");
    assert.equal(deadlineValue(null), "");
    assert.equal(deadlineValue(undefined), "");
    assert.equal(deadlineValue(""), "");
    assert.equal(deadlineValue("2026-02-30"), "");
    assert.equal(deadlineValue("05/12/2026"), "");
  });
  it("coordenadas da OS como o Maps aceita", () => {
    assert.equal(coordsText(-23.5505, -46.6333), "-23.550500, -46.633300");
    assert.equal(coordsText(0, 0), "0.000000, 0.000000");
    assert.equal(coordsText(null, -46.6), null);
    assert.equal(coordsText(-23.5, undefined), null);
    assert.equal(coordsText(Number.NaN, -46.6), null);
    assert.equal(coordsMapsUrl(-23.5505, -46.6333), "https://www.google.com/maps?q=-23.5505,-46.6333");
  });
  it("só leitura na Identificação: só os que a OS tem, na ordem da tela", () => {
    assert.deepEqual(identificationExtras({ external_id: null, service_agreement: null, task_type: null }), []);
    assert.deepEqual(identificationExtras({}), [], "servidor antigo, sem os campos");
    assert.deepEqual(identificationExtras({ external_id: "   " }), []);
    assert.deepEqual(
      identificationExtras({
        external_id: " PED-000123 ",
        service_agreement: { id: "a", name: "Acordo Padrão" },
        task_type: { id: "t", name: "Instalação" },
      }),
      [
        { key: "external", label: "ID externo", value: "PED-000123" },
        { key: "agreement", label: "Acordo de atendimento", value: "Acordo Padrão" },
        { key: "taskType", label: "Tipo de atividade", value: "Instalação" },
      ],
    );
  });
});

describe("Prazo no rascunho da Nova OS", () => {
  /** O rascunho como fica na aba (sessionStorage): JSON. */
  const stored = (draft) => JSON.parse(JSON.stringify({ v: DRAFT_VERSION, savedAt: 1, draft }));
  const filledOld = () => {
    const d = blankDraft("whatsapp");
    return { ...d, form: { ...d.form, customer_id: "c-1", description: "Trocar a impressora da Loja Exemplo" } };
  };

  it("a versão do rascunho não subiu (o guardado antes do campo continua abrindo)", () => {
    assert.equal(DRAFT_VERSION, 3);
  });
  it("rascunho de antes do campo: abre, continua preenchido e o Prazo fica vazio", () => {
    const old = stored(filledOld());
    assert.equal("deadline_at" in old.draft.form, false);
    assert.equal(old.v, DRAFT_VERSION);
    const restored = restoredDraft(old.draft);
    assert.equal(isFilled(restored), true);
    assert.equal(draftDeadline(restored), "");
    assert.equal(restored.form.description, "Trocar a impressora da Loja Exemplo");
  });
  it("o Prazo vai e volta no rascunho", () => {
    const d = filledOld();
    const withDeadline = { ...d, form: { ...d.form, deadline_at: "2026-12-10" } };
    assert.equal(draftDeadline(restoredDraft(stored(withDeadline).draft)), "2026-12-10");
  });
  it("só o Prazo preenchido já conta como rascunho; o rascunho em branco não", () => {
    const blank = blankDraft("email");
    assert.equal(isFilled(blank), false);
    assert.equal(draftDeadline(blank), "");
    assert.equal(isFilled({ ...blank, form: { ...blank.form, deadline_at: "2026-12-10" } }), true);
  });
  it("valor que não é data dá vazio (e não conta como preenchido)", () => {
    const blank = blankDraft("phone");
    for (const bad of ["2026-13-01", "2026-02-30", "10/12/2026", "", 20261210, null]) {
      const d = { ...blank, form: { ...blank.form, deadline_at: bad } };
      assert.equal(draftDeadline(d), "", String(bad));
      assert.equal(isFilled(d), false, String(bad));
    }
  });
});

describe("origem Integração", () => {
  it("rótulo no constants.ts (cópia no app)", () => {
    assert.equal(TICKET_SOURCE.integration, "Integração");
  });
  it("os rótulos de origem sem dígitos (o constants.ts vai para o app)", () => {
    for (const label of Object.values(TICKET_SOURCE)) assert.ok(!/\d/.test(label), label);
  });
});

/** O texto de um arquivo com as quebras de linha do Linux (o checkout no Windows vem com CRLF). */
const readText = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");

/** O bloco de um dict Python atribuído a `name`, do abre ao fecha correspondente (sem contar o que está entre aspas). */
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
    let label = m[1];
    if (!label) {
      const klass = new RegExp(`^class ${m[2]}\\b[^\\n]*:\\n((?:[ \\t]+[^\\n]*\\n|\\n)*)`, "m").exec(enums);
      const member = klass ? new RegExp(`^\\s+${m[3]}\\s*=\\s*"([^"]+)"`, "m").exec(klass[1]) : null;
      label = member ? member[1] : m[3].toLowerCase();
    }
    out[label] = m[4];
  }
  return out;
}

describe("origem igual ao servidor (com a pasta backend ao lado)", () => {
  const labelsPy = new URL("../../backend/app/core/labels.py", import.meta.url);
  const enumsPy = new URL("../../backend/app/core/enums.py", import.meta.url);
  const skip = !existsSync(labelsPy) && "backend/app/core/labels.py ausente";
  it("SOURCE_LABELS = TICKET_SOURCE (com Integração)", { skip }, () => {
    const block = pythonBlock(readText(labelsPy), "SOURCE_LABELS");
    assert.ok(block, "SOURCE_LABELS não encontrado em backend/app/core/labels.py");
    const enums = existsSync(enumsPy) ? readText(enumsPy) : "";
    assert.deepEqual(pythonLabels(block, enums), TICKET_SOURCE);
  });
});
