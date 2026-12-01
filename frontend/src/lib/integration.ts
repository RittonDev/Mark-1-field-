// Integração no formato do "Criar OS" do Field Control (contrato em qa/fc-integracao-contrato.md, §4): os textos e as
// regras do cartão "API de integração" (ligar, chaves), dos cadastros "Acordos de atendimento" e "Tipos de atividade" e
// dos campos novos da OS (Prazo, ID externo, acordo, tipo de atividade, solicitação vinculada, coordenadas). Puro e só
// com `import type` (a sonda tests/integracao.test.mjs roda direto no Node).

import type { IntegrationKey, ISODate, TicketDetail } from "./types";

// ---------------------------------------------------------------------------- cartão "API de integração"

/** A rota que os outros sistemas chamam e o cabeçalho da chave (os mesmos do backend). */
export const ORDERS_ROUTE = "POST /api/v1/orders";
export const API_KEY_HEADER = "X-Api-Key";

/** Nome da chave: de 3 a 80 caracteres (= POST /integration/keys). */
export const KEY_NAME = { min: 3, max: 80 } as const;

/** O aviso embaixo da chave recém-criada (ela só aparece uma vez). */
export const SECRET_WARNING = "Guarde agora: ela não aparece de novo.";

/** O nome como vai para a API: espaços das pontas fora e os do meio juntados. */
export function cleanName(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

/** Tamanho em caracteres (um emoji conta um). */
export function nameLength(text: string): number {
  return Array.from(cleanName(text)).length;
}

/** O que há de errado com o nome da chave; em branco, nada (o botão Criar só fica desabilitado). */
export function keyNameProblem(text: string): string | null {
  const length = nameLength(text);
  if (length === 0) return null;
  if (length < KEY_NAME.min) return `Use pelo menos ${KEY_NAME.min} caracteres.`;
  if (length > KEY_NAME.max) return `Use no máximo ${KEY_NAME.max} caracteres.`;
  return null;
}

/** O nome pode ir para a API. */
export function keyNameReady(text: string): boolean {
  const length = nameLength(text);
  return length >= KEY_NAME.min && length <= KEY_NAME.max;
}

export type KeyState = "active" | "revoked";

export const KEY_STATE_LABEL: Record<KeyState, string> = { active: "Ativa", revoked: "Revogada" };

export function keyState(key: Pick<IntegrationKey, "revoked_at">): KeyState {
  return key.revoked_at ? "revoked" : "active";
}

/** Quantas chaves ainda valem. */
export function activeKeyCount(keys: Pick<IntegrationKey, "revoked_at">[]): number {
  return keys.filter((k) => !k.revoked_at).length;
}

const time = (value: ISODate | null | undefined) => {
  const t = value ? Date.parse(value) : Number.NaN;
  return Number.isNaN(t) ? 0 : t;
};

/** As ativas primeiro (a mais nova em cima); depois as revogadas (a revogada por último em cima). */
export function sortKeys<T extends Pick<IntegrationKey, "created_at" | "revoked_at" | "name">>(keys: T[]): T[] {
  return [...keys].sort((a, b) => {
    const revoked = Number(Boolean(a.revoked_at)) - Number(Boolean(b.revoked_at));
    if (revoked) return revoked;
    const at = a.revoked_at ? time(b.revoked_at) - time(a.revoked_at) : time(b.created_at) - time(a.created_at);
    return at || a.name.localeCompare(b.name, "pt-BR");
  });
}

/** O começo da chave com reticências ("mfk_AbCdEfGh…"): a inteira só aparece na criação. */
export function keyPreview(prefix: string): string {
  return `${prefix}…`;
}

/** "Nunca usada" ou a data do último uso (o formato da data vem de quem chama). */
export function lastUseText(key: Pick<IntegrationKey, "last_used_at">, format: (value: ISODate) => string): string {
  return key.last_used_at ? format(key.last_used_at) : "Nunca usada";
}

/** A situação da integração no cartão: o rótulo (Ligada ou Desligada) e a linha de baixo. */
export function integrationState(enabled: boolean, keys: Pick<IntegrationKey, "revoked_at">[]): { label: string; hint: string } {
  const active = activeKeyCount(keys);
  if (!enabled) return { label: "Desligada", hint: "As chamadas são recusadas, mesmo com chave ativa." };
  if (active === 0) return { label: "Ligada", hint: "Nenhuma chave ativa: crie uma para começar." };
  return { label: "Ligada", hint: active === 1 ? "Uma chave ativa." : `${active.toLocaleString("pt-BR")} chaves ativas.` };
}

/** O botão ao lado da situação. */
export const toggleLabel = (enabled: boolean) => (enabled ? "Desligar" : "Ligar");

/** O aviso depois de ligar ou desligar. */
export const toggleToast = (enabled: boolean) => (enabled ? "Integração ligada" : "Integração desligada");

/** A confirmação antes de desligar (ligar não pergunta). */
export const DISABLE_CONFIRM = {
  title: "Desligar a integração?",
  description: "As chamadas passam a ser recusadas até ligar de novo. As chaves continuam.",
  confirmLabel: "Desligar",
} as const;

/** A confirmação antes de revogar. */
export function revokeConfirm(name: string): { title: string; description: string; confirmLabel: string } {
  return {
    title: `Revogar a chave “${name}”?`,
    description: "Quem usa esta chave deixa de abrir OS na hora. Não dá para desfazer.",
    confirmLabel: "Revogar",
  };
}

// ---------------------------------------------------------------------------- acordos de atendimento e tipos de atividade

export type OsCatalogKind = "agreements" | "taskTypes";

export interface OsCatalogConfig {
  /** O título do cartão e a linha de baixo. */
  title: string;
  description: string;
  /** A coluna do nome. */
  column: string;
  /** O botão de incluir e os títulos do diálogo. */
  newLabel: string;
  editTitle: string;
  /** A busca (a partir de SEARCH_FROM itens) e a busca sem resultado. */
  search: string;
  noMatch: string;
  /** A lista vazia. */
  empty: string;
  /** O nome repetido (sem acento e sem maiúsculas). */
  duplicate: string;
  /** Nos avisos: "Acordo “Padrão” cadastrado" (as duas palavras são masculinas). */
  noun: string;
  /** A rota da API e a chave da consulta (useOsCatalog). */
  path: string;
  queryKey: string;
  /** O campo da rota de integração que leva o id (para quem integra). */
  apiField: string;
}

export const OS_CATALOGS: Record<OsCatalogKind, OsCatalogConfig> = {
  agreements: {
    title: "Acordos de atendimento",
    description: "A integração grava o acordo na OS pelo id (serviceAgreement).",
    column: "Acordo",
    newLabel: "Novo acordo",
    editTitle: "Editar acordo",
    search: "Buscar acordo",
    noMatch: "Nenhum acordo com este nome.",
    empty: "Nenhum acordo cadastrado",
    duplicate: "Já existe um acordo com este nome.",
    noun: "Acordo",
    path: "/service-agreements",
    queryKey: "service-agreements",
    apiField: "serviceAgreement",
  },
  taskTypes: {
    title: "Tipos de atividade",
    description: "A integração grava o tipo na OS pelo id (taskType).",
    column: "Tipo",
    newLabel: "Novo tipo",
    editTitle: "Editar tipo de atividade",
    search: "Buscar tipo",
    noMatch: "Nenhum tipo com este nome.",
    empty: "Nenhum tipo cadastrado",
    duplicate: "Já existe um tipo com este nome.",
    noun: "Tipo",
    path: "/task-types",
    queryKey: "task-types",
    apiField: "taskType",
  },
};

/** Os dois na ordem da tela. */
export const OS_CATALOG_ORDER: readonly OsCatalogKind[] = ["agreements", "taskTypes"];

/** Nome: de 2 a 160 caracteres (o padrão dos motivos; a coluna é varchar(160)). */
export const OS_CATALOG_NAME = { min: 2, max: 160 } as const;

/** A busca aparece a partir de tantos itens (como nos catálogos dos técnicos). */
export const SEARCH_FROM = 13;

/** Texto para comparar e buscar: sem acento, sem maiúsculas e com os espaços juntados. */
export function foldName(text: string): string {
  return cleanName(text).normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();
}

/** Outro item da lista já tem este nome (ativo ou não): avisa antes do 409. */
export function duplicateName(list: { id: string; name: string }[], name: string, selfId?: string): boolean {
  const key = foldName(name);
  return key.length > 0 && list.some((item) => item.id !== selfId && foldName(item.name) === key);
}

/** O que há de errado com o nome do cadastro; em branco, nada (o Salvar só fica desabilitado). */
export function osCatalogNameProblem(text: string): string | null {
  const length = nameLength(text);
  if (length === 0) return null;
  if (length < OS_CATALOG_NAME.min) return `Use pelo menos ${OS_CATALOG_NAME.min} caracteres.`;
  if (length > OS_CATALOG_NAME.max) return `Use no máximo ${OS_CATALOG_NAME.max} caracteres.`;
  return null;
}

/** Os itens que casam com a busca (sem acento e sem maiúsculas); busca vazia, todos. */
export function filterByName<T extends { name: string }>(list: T[], search: string): T[] {
  const term = foldName(search);
  return term ? list.filter((item) => foldName(item.name).includes(term)) : list;
}

/** O começo do id na tabela ("3f2a9c1e…"); o botão ao lado copia o id inteiro. */
export function shortId(id: string): string {
  return id.length > 8 ? `${id.slice(0, 8)}…` : id;
}

// ---------------------------------------------------------------------------- campos novos da OS

/** O Prazo no formato do campo de data ("AAAA-MM-DD"); com hora, só o dia; sem prazo ou inválido, vazio. */
export function deadlineValue(value: string | null | undefined): string {
  const day = /^(\d{4})-(\d{2})-(\d{2})/.exec(value ?? "");
  if (!day) return "";
  const [, y, m, d] = day.map(Number);
  const date = new Date(Date.UTC(y, m - 1, d));
  return date.getUTCFullYear() === y && date.getUTCMonth() === m - 1 && date.getUTCDate() === d ? `${day[1]}-${day[2]}-${day[3]}` : "";
}

/** Coordenadas da OS como o Maps aceita ("-23.550520, -46.633308"); sem as duas, null. */
export function coordsText(latitude: number | null | undefined, longitude: number | null | undefined): string | null {
  if (latitude == null || longitude == null || !Number.isFinite(latitude) || !Number.isFinite(longitude)) return null;
  return `${latitude.toFixed(6)}, ${longitude.toFixed(6)}`;
}

/** O ponto no Google Maps (o mesmo formato dos outros links do sistema). */
export function coordsMapsUrl(latitude: number, longitude: number): string {
  return `https://www.google.com/maps?q=${latitude},${longitude}`;
}

/** Um dado só de leitura da OS (vem da integração). */
export interface ReadOnlyItem {
  key: "external" | "agreement" | "taskType";
  label: string;
  value: string;
}

/** Os dados só de leitura da Identificação, na ordem da tela, só os que a OS tem. */
export function identificationExtras(
  t: Pick<TicketDetail, "external_id" | "service_agreement" | "task_type">,
): ReadOnlyItem[] {
  const out: ReadOnlyItem[] = [];
  const external = t.external_id?.trim();
  if (external) out.push({ key: "external", label: "ID externo", value: external });
  if (t.service_agreement?.name) out.push({ key: "agreement", label: "Acordo de atendimento", value: t.service_agreement.name });
  if (t.task_type?.name) out.push({ key: "taskType", label: "Tipo de atividade", value: t.task_type.name });
  return out;
}
