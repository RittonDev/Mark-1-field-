"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import clsx from "clsx";
import { ChevronRight, FolderTree, Lock, Plus, Save } from "lucide-react";
import Link from "next/link";
import { useEffect, useId, useMemo, useState } from "react";
import { PriorityBadge, StatusBadge } from "@/components/badges";
import { CompanyProfileCard } from "@/components/CompanyProfileCard";
import { FieldRulesCard } from "@/components/FieldRulesCard";
import { NoAccess } from "@/components/NoAccess";
import { IntegrationCard } from "@/components/settings/IntegrationCard";
import { LevelRulesCard } from "@/components/settings/LevelRulesCard";
import { LevelRulesHistory } from "@/components/settings/LevelRulesHistory";
import { OsCatalogCard } from "@/components/settings/OsCatalogCard";
import { ActiveState, FieldError, fold, RowEditButton, useLeaveGuard } from "@/components/settings/shared";
import { TagRulesCard } from "@/components/settings/TagRulesCard";
import { TechCatalogCard } from "@/components/settings/TechCatalogCard";
import { useToast } from "@/components/Toaster";
import { UnproductiveReasonsCard } from "@/components/UnproductiveReasonsCard";
import { ViolationReasonsCard } from "@/components/ViolationReasonsCard";
import {
  Button,
  Card,
  CardHeader,
  Checkbox,
  Dialog,
  EmptyState,
  ErrorBox,
  Field,
  Input,
  LoadingBlock,
  PageHeader,
  Select,
  Table,
  Td,
  Textarea,
  Th,
} from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { PRIORITY, PRIORITY_ORDER, STATUS, STATUS_ORDER, TRANSITIONS } from "@/lib/constants";
import { formatMinutes, formatMoney } from "@/lib/format";
import { useCan } from "@/lib/permissions";
import { useCategories, useTeams } from "@/lib/queries";
import type { Category, FormTemplate, SlaPolicy, TicketPriority } from "@/lib/types";

// Limites de backend/app/schemas/catalog.py (SlaPolicyUpdate): 60 e 120 dias.
const MAX_RESPONSE = 60 * 24 * 60;
const MAX_RESOLUTION = 60 * 24 * 120;

const SECTIONS = [
  { id: "empresa", label: "Empresa" },
  { id: "campo", label: "Campo" },
  { id: "tecnicos", label: "Técnicos" },
  { id: "elo", label: "Elo" },
  { id: "sla", label: "SLA" },
  { id: "categorias", label: "Categorias" },
  { id: "etiquetas", label: "Etiquetas" },
  { id: "motivos", label: "Motivos" },
  { id: "status", label: "Status" },
  { id: "atendimento", label: "Atendimento" },
  { id: "integracao", label: "Integração" },
];

/** Número inteiro digitado (vazio, com vírgula ou ponto vira NaN). */
const whole = (v: string) => (/^\d+$/.test(v.trim()) ? Number(v.trim()) : Number.NaN);

function slaProblems(response: number, resolution: number): { response?: string; resolution?: string } {
  const out: { response?: string; resolution?: string } = {};
  if (!(response >= 1)) out.response = "Use minutos inteiros, maiores que zero.";
  else if (response > MAX_RESPONSE) out.response = `No máximo ${MAX_RESPONSE.toLocaleString("pt-BR")} min (${formatMinutes(MAX_RESPONSE)}).`;
  if (!(resolution >= 1)) out.resolution = "Use minutos inteiros, maiores que zero.";
  else if (resolution > MAX_RESOLUTION) {
    out.resolution = `No máximo ${MAX_RESOLUTION.toLocaleString("pt-BR")} min (${formatMinutes(MAX_RESOLUTION)}).`;
  } else if (!out.response && resolution < response) out.resolution = "Não pode ser menor que a primeira resposta.";
  return out;
}

/** Atalhos para as seções (a página é longa); marca a seção que está na tela. */
function SectionNav() {
  const [active, setActive] = useState(SECTIONS[0].id);
  useEffect(() => {
    const visible = new Set<string>();
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) visible.add(entry.target.id);
          else visible.delete(entry.target.id);
        }
        const first = SECTIONS.find((s) => visible.has(s.id));
        if (first) setActive(first.id);
      },
      // Faixa logo abaixo da barra do topo e destes atalhos.
      { rootMargin: "-120px 0px -55% 0px" },
    );
    for (const s of SECTIONS) {
      const el = document.getElementById(s.id);
      if (el) observer.observe(el);
    }
    // Aberta por um link com a seção (ex.: "Configurar motivos" no Elo do técnico): o navegador não acha a
    // seção sozinho, porque ela só aparece depois de carregar a sessão.
    const target = SECTIONS.find((s) => `#${s.id}` === window.location.hash);
    if (target) document.getElementById(target.id)?.scrollIntoView();
    return () => observer.disconnect();
  }, []);
  return (
    <nav aria-label="Seções das configurações" className="sticky top-16 z-20 mb-4">
      <ul className="inline-flex max-w-full gap-1 overflow-x-auto rounded-xl border border-line bg-surface/95 p-1 shadow-elev-1 backdrop-blur-sm">
        {SECTIONS.map((s) => (
          <li key={s.id}>
            <a
              href={`#${s.id}`}
              aria-current={active === s.id ? "location" : undefined}
              className={clsx(
                "block rounded-lg px-3 py-1.5 text-xs font-semibold whitespace-nowrap transition-colors focus-visible:ring-2 focus-visible:ring-brand/45 focus-visible:outline-none",
                active === s.id ? "bg-nav-active text-brand-ink" : "text-ink-muted hover:bg-surface-2 hover:text-ink",
              )}
            >
              {s.label}
            </a>
          </li>
        ))}
      </ul>
    </nav>
  );
}

function SlaRow({ policy, editable }: { policy: SlaPolicy; editable: boolean }) {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const id = useId();
  const [response, setResponse] = useState(String(policy.response_minutes));
  const [resolution, setResolution] = useState(String(policy.resolution_minutes));
  const r = whole(response);
  const s = whole(resolution);
  const dirty = r !== policy.response_minutes || s !== policy.resolution_minutes;
  const problems = slaProblems(r, s);
  const invalid = Boolean(problems.response || problems.resolution);
  const label = PRIORITY[policy.priority].label;
  useLeaveGuard(editable && dirty, `O SLA da prioridade ${label} foi alterado e ainda não foi salvo.`);

  const mutation = useMutation({
    mutationFn: () =>
      api.put<SlaPolicy>(`/sla-policies/${policy.priority}`, { response_minutes: r, resolution_minutes: s }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["sla-policies"] });
      toast({ title: `SLA da prioridade ${label} atualizado`, description: "Vale para as novas OS e mudanças de prioridade.", tone: "success" });
    },
    onError: (error) => toast({ title: "Não foi possível salvar o SLA", description: errorMessage(error), tone: "error" }),
  });
  const submit = () => {
    if (dirty && !invalid) mutation.mutate();
  };
  // Enter no campo salva a linha (como num formulário).
  const onKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter") {
      e.preventDefault();
      submit();
    }
  };

  const cell = (
    value: string,
    setValue: (v: string) => void,
    minutes: number,
    problem: string | undefined,
    name: string,
    key: string,
  ) => (
    <div className="flex flex-col gap-1">
      <div className="flex items-center gap-2">
        <Input
          inputMode="numeric"
          value={value}
          onChange={(e) => setValue(e.target.value)}
          onKeyDown={onKeyDown}
          className="w-24 tabular-nums"
          aria-label={`${name} em minutos, prioridade ${label}`}
          aria-invalid={problem ? true : undefined}
          aria-describedby={problem ? `${id}-${key}` : undefined}
        />
        <span className="text-xs text-ink-muted">{Number.isFinite(minutes) && minutes > 0 ? formatMinutes(minutes) : ""}</span>
      </div>
      {problem ? <FieldError id={`${id}-${key}`}>{problem}</FieldError> : null}
    </div>
  );

  return (
    <tr>
      <Td className="align-top">
        <PriorityBadge priority={policy.priority} />
      </Td>
      <Td className="align-top">
        {editable ? cell(response, setResponse, r, problems.response, "Primeira resposta", "resposta") : formatMinutes(policy.response_minutes)}
      </Td>
      <Td className="align-top">
        {editable ? cell(resolution, setResolution, s, problems.resolution, "Solução", "solucao") : formatMinutes(policy.resolution_minutes)}
      </Td>
      <Td className="text-right align-top">
        {editable ? (
          <Button size="sm" variant="primary" disabled={!dirty || invalid} loading={mutation.isPending} onClick={submit}>
            <Save className="size-3.5" />
            Salvar
          </Button>
        ) : null}
      </Td>
    </tr>
  );
}

function SlaCard({ editable }: { editable: boolean }) {
  const policies = useQuery({
    queryKey: ["sla-policies"],
    queryFn: () => api.get<SlaPolicy[]>("/sla-policies"),
    // Voltar para a aba no meio da edição não relê: outra versão salva recriaria a linha e apagaria o digitado.
    refetchOnWindowFocus: false,
  });
  const sorted = useMemo(() => {
    const rank = (p: TicketPriority) => PRIORITY_ORDER.indexOf(p);
    return [...(policies.data ?? [])].sort((a, b) => rank(a.priority) - rank(b.priority));
  }, [policies.data]);
  return (
    <Card>
      <CardHeader
        title="Acordos de nível de serviço (SLA)"
        description={`Minutos corridos (24x7). O relógio pausa nos status Aguardando cliente e Aguardando fornecedor/peça.${
          editable ? "" : " Só o administrador altera o SLA."
        }`}
      />
      {policies.isLoading ? (
        <LoadingBlock />
      ) : policies.error ? (
        <div className="flex flex-col items-start gap-3 p-4">
          <ErrorBox message={errorMessage(policies.error)} />
          <Button size="sm" loading={policies.isFetching} onClick={() => policies.refetch()}>
            Tentar de novo
          </Button>
        </div>
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>Prioridade</Th>
              <Th>Primeira resposta (min)</Th>
              <Th>Solução (min)</Th>
              {editable ? <Th className="text-right">Salvar</Th> : <Th />}
            </tr>
          </thead>
          <tbody>
            {sorted.map((p) => (
              <SlaRow key={`${p.priority}-${p.response_minutes}-${p.resolution_minutes}`} policy={p} editable={editable} />
            ))}
          </tbody>
        </Table>
      )}
    </Card>
  );
}

/** Formulário que entra nas OS da categoria: ligado a ela (`from` null) ou a uma categoria de cima. */
interface CategoryForm {
  template: FormTemplate;
  from: Category | null;
}

/**
 * Formulários ativos que entram sozinhos nas OS de cada categoria: os ligados a ela e os herdados das de cima
 * (a ligação na categoria-mãe vale para as subcategorias, até 10 níveis, como na API), por nome.
 */
function formsByCategory(categories: Category[], templates: FormTemplate[]): Map<string, CategoryForm[]> {
  const byId = new Map(categories.map((c) => [c.id, c]));
  const out = new Map<string, CategoryForm[]>();
  for (const category of categories) {
    const list: CategoryForm[] = [];
    const visited = new Set<string>();
    for (let node: Category | undefined = category; node && visited.size <= 10; node = node.parent_id ? byId.get(node.parent_id) : undefined) {
      if (visited.has(node.id)) break;
      visited.add(node.id);
      for (const template of templates) {
        if (!list.some((f) => f.template.id === template.id) && (template.category_ids ?? []).includes(node.id)) {
          list.push({ template, from: node.id === category.id ? null : node });
        }
      }
    }
    out.set(category.id, list.sort((a, b) => a.template.name.localeCompare(b.template.name, "pt-BR")));
  }
  return out;
}

/** Nome do formulário na lista da categoria: o herdado diz de qual categoria vem. */
const categoryFormLabel = (f: CategoryForm) => (f.from ? `${f.template.name} · de ${f.from.full_name}` : f.template.name);

function CategoryDialog({
  category,
  categories,
  forms,
  formsFailed,
  onClose,
}: {
  /** null: categoria nova. */
  category: Category | null;
  categories: Category[];
  /** Formulários que entram nas OS desta categoria (null: carregando). */
  forms: CategoryForm[] | null;
  formsFailed: boolean;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const teams = useTeams();
  const nameErrorId = useId();
  // Os formulários são de outra tela: o link só aparece com acesso a ela (abrir o construtor pede Editar).
  const canForms = useCan("setup.forms");
  const canEditForms = useCan("setup.forms", "edit");
  const [initial] = useState(() => ({
    name: category?.name ?? "",
    parent_id: category?.parent_id ?? "",
    default_team_id: category?.default_team_id ?? "",
    description: category?.description ?? "",
    is_active: category?.is_active ?? true,
  }));
  const [form, setForm] = useState(initial);
  const set = <K extends keyof typeof form>(key: K, value: (typeof form)[K]) => setForm((f) => ({ ...f, [key]: value }));
  const dirty = JSON.stringify(form) !== JSON.stringify(initial);
  const name = form.name.trim();

  // Pai: nem a própria categoria nem as que estão abaixo dela (viraria um ciclo); só as ativas,
  // mais a que já era a pai.
  const initialParent = initial.parent_id;
  const parentOptions = useMemo(() => {
    const blocked = new Set<string>();
    if (category) {
      const children = new Map<string, string[]>();
      for (const c of categories) {
        if (c.parent_id) children.set(c.parent_id, [...(children.get(c.parent_id) ?? []), c.id]);
      }
      const stack = [category.id];
      for (let id = stack.pop(); id !== undefined; id = stack.pop()) {
        if (blocked.has(id)) continue;
        blocked.add(id);
        stack.push(...(children.get(id) ?? []));
      }
    }
    return categories.filter((c) => !blocked.has(c.id) && (c.is_active || c.id === initialParent));
  }, [categories, category, initialParent]);
  const teamOptions = (teams.data ?? []).filter((t) => t.is_active || t.id === initial.default_team_id);
  // Mesmo nome no mesmo nível confunde a escolha na OS (e a API recusa o nome repetido sob o mesmo pai).
  const duplicate =
    name.length > 0 &&
    categories.some((c) => c.id !== category?.id && (c.parent_id ?? "") === form.parent_id && fold(c.name.trim()) === fold(name));

  const mutation = useMutation({
    mutationFn: () => {
      const body = {
        name,
        parent_id: form.parent_id || null,
        default_team_id: form.default_team_id || null,
        description: form.description.trim() || null,
      };
      if (!category) return api.post<Category>("/categories", body);
      // Só o que mudou (a API aplica cada campo enviado).
      const patch: Record<string, unknown> = {};
      if (body.name !== category.name) patch.name = body.name;
      if (body.parent_id !== category.parent_id) patch.parent_id = body.parent_id;
      if (body.default_team_id !== category.default_team_id) patch.default_team_id = body.default_team_id;
      if (body.description !== category.description) patch.description = body.description;
      if (form.is_active !== category.is_active) patch.is_active = form.is_active;
      return api.patch<Category>(`/categories/${category.id}`, patch);
    },
    onSuccess: (saved) => {
      queryClient.invalidateQueries({ queryKey: ["categories"] });
      toast({ title: `Categoria ${saved.full_name} ${category ? "atualizada" : "criada"}`, tone: "success" });
      onClose();
    },
  });

  return (
    <Dialog
      open
      onClose={onClose}
      dirty={dirty}
      busy={mutation.isPending}
      title={category ? `Editar ${category.full_name}` : "Nova categoria"}
      footer={
        <>
          <Button onClick={onClose} disabled={mutation.isPending}>
            Cancelar
          </Button>
          <Button
            variant="primary"
            type="submit"
            form="category-form"
            loading={mutation.isPending}
            disabled={duplicate || (category !== null && !dirty)}
          >
            Salvar
          </Button>
        </>
      }
    >
      <form
        id="category-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (!duplicate) mutation.mutate();
        }}
        className="flex flex-col gap-4"
      >
        <Field label="Nome" required>
          <Input
            value={form.name}
            onChange={(e) => set("name", e.target.value)}
            required
            minLength={2}
            maxLength={120}
            aria-invalid={duplicate ? true : undefined}
            aria-describedby={duplicate ? nameErrorId : undefined}
          />
          {duplicate ? <FieldError id={nameErrorId}>Já existe uma categoria com este nome neste nível.</FieldError> : null}
        </Field>
        <Field label="Categoria pai" hint="Vazio: categoria raiz.">
          <Select value={form.parent_id} onChange={(e) => set("parent_id", e.target.value)}>
            <option value="">Nenhuma (raiz)</option>
            {parentOptions.map((c) => (
              <option key={c.id} value={c.id}>
                {c.is_active ? c.full_name : `${c.full_name} (inativa)`}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Grupo padrão" hint="As OS desta categoria vão para este grupo automaticamente.">
          <Select value={form.default_team_id} onChange={(e) => set("default_team_id", e.target.value)}>
            <option value="">Nenhum</option>
            {teamOptions.map((t) => (
              <option key={t.id} value={t.id}>
                {t.is_active ? t.name : `${t.name} (inativo)`}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Descrição">
          <Textarea rows={2} value={form.description} onChange={(e) => set("description", e.target.value)} />
        </Field>
        {category ? (
          <div className="flex flex-col gap-1.5">
            <span className="text-xs font-semibold text-ink/80">Formulários que entram nas OS desta categoria</span>
            {forms === null ? (
              <span className="text-xs text-ink-muted">{formsFailed ? "Não foi possível carregar os formulários agora." : "Carregando..."}</span>
            ) : forms.length ? (
              <ul className="flex flex-wrap gap-1.5">
                {forms.map((f) => (
                  <li key={f.template.id}>
                    {canEditForms ? (
                      <Link
                        href={`/formularios?editar=${f.template.id}`}
                        className="inline-flex rounded-full border border-line px-2.5 py-0.5 text-xs font-medium text-ink hover:border-brand/40 hover:text-brand focus-visible:ring-2 focus-visible:ring-brand/45 focus-visible:outline-none"
                      >
                        {categoryFormLabel(f)}
                      </Link>
                    ) : (
                      <span className="inline-flex rounded-full border border-line px-2.5 py-0.5 text-xs font-medium text-ink">{categoryFormLabel(f)}</span>
                    )}
                  </li>
                ))}
              </ul>
            ) : (
              <span className="text-xs text-ink-muted">
                Nenhum. A ligação é feita no próprio formulário, em{" "}
                {canForms ? (
                  <Link href="/formularios" className="font-medium text-brand-ink hover:underline">
                    Formulários
                  </Link>
                ) : (
                  "Formulários"
                )}
                .
              </span>
            )}
          </div>
        ) : null}
        {category ? (
          <div className="flex flex-col gap-1">
            <Checkbox label="Ativa" checked={form.is_active} onChange={(v) => set("is_active", v)} />
            <span className="text-xs text-ink-muted">Inativa não aparece para escolher nas OS novas; as que já têm a categoria continuam com ela.</span>
          </div>
        ) : null}
        {mutation.error ? <ErrorBox message={errorMessage(mutation.error)} /> : null}
      </form>
    </Dialog>
  );
}

function CategoriesCard({ canEdit }: { canEdit: boolean }) {
  const categories = useCategories();
  const [editing, setEditing] = useState<Category | "new" | null>(null);
  const sorted = useMemo(
    () => [...(categories.data ?? [])].sort((a, b) => a.full_name.localeCompare(b.full_name)),
    [categories.data],
  );
  // Formulários que entram sozinhos nas OS de cada categoria (a ligação fica no formulário).
  const templates = useQuery({
    queryKey: ["form-templates", "active"],
    queryFn: () => api.get<FormTemplate[]>("/form-templates", { active: true }),
  });
  const linkedForms = useMemo(() => (templates.data ? formsByCategory(sorted, templates.data) : null), [sorted, templates.data]);
  // Nível de cada categoria na árvore (para o recuo na lista).
  const depth = useMemo(() => {
    const byId = new Map(sorted.map((c) => [c.id, c]));
    const out = new Map<string, number>();
    for (const c of sorted) {
      let level = 0;
      for (let p = c.parent_id ? byId.get(c.parent_id) : undefined; p && level < 6; p = p.parent_id ? byId.get(p.parent_id) : undefined) {
        level += 1;
      }
      out.set(c.id, level);
    }
    return out;
  }, [sorted]);

  return (
    <Card>
      <CardHeader
        title="Categorias"
        description="Árvore de categorias e roteamento automático para os grupos técnicos."
        actions={
          canEdit ? (
            <Button size="sm" onClick={() => setEditing("new")}>
              <Plus className="size-3.5" />
              Nova categoria
            </Button>
          ) : null
        }
      />
      {categories.isLoading ? (
        <LoadingBlock />
      ) : categories.error ? (
        <div className="flex flex-col items-start gap-3 p-4">
          <ErrorBox message={errorMessage(categories.error)} />
          <Button size="sm" loading={categories.isFetching} onClick={() => categories.refetch()}>
            Tentar de novo
          </Button>
        </div>
      ) : sorted.length === 0 ? (
        <EmptyState
          icon={<FolderTree />}
          title="Nenhuma categoria"
          description="Categorias organizam as OS e mandam cada uma para o grupo certo."
        />
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>Categoria</Th>
              <Th>Grupo padrão</Th>
              <Th className="text-right">Formulários</Th>
              <Th>Situação</Th>
              {canEdit ? <Th className="edit-col">Editar</Th> : null}
            </tr>
          </thead>
          <tbody>
            {sorted.map((c) => {
              const level = depth.get(c.id) ?? 0;
              const forms = linkedForms?.get(c.id) ?? [];
              return (
                <tr key={c.id} className="transition-colors hover:bg-[var(--row-hover)]">
                  <Td>
                    <span className="block" style={{ paddingLeft: `${level}rem` }}>
                      <span className={level ? "font-semibold text-ink" : "font-bold text-ink"}>
                        {level ? `↳ ${c.name}` : c.name}
                      </span>
                      {level ? <span className="ml-2 text-xs text-ink-muted">{c.full_name}</span> : null}
                    </span>
                  </Td>
                  <Td>{c.default_team?.name ?? <span className="text-ink-subtle">—</span>}</Td>
                  <Td className="text-right tabular-nums">
                    {linkedForms === null ? null : forms.length ? (
                      <span title={forms.map(categoryFormLabel).join(", ")}>{forms.length}</span>
                    ) : (
                      <span className="text-ink-subtle">—</span>
                    )}
                  </Td>
                  <Td>
                    <ActiveState active={c.is_active} feminine />
                  </Td>
                  {canEdit ? (
                    <Td className="edit-col">
                      <RowEditButton label={`Editar a categoria ${c.full_name}`} onClick={() => setEditing(c)} />
                    </Td>
                  ) : null}
                </tr>
              );
            })}
          </tbody>
        </Table>
      )}
      {editing ? (
        <CategoryDialog
          category={editing === "new" ? null : editing}
          categories={sorted}
          forms={editing !== "new" && linkedForms ? (linkedForms.get(editing.id) ?? []) : null}
          formsFailed={templates.isError}
          onClose={() => setEditing(null)}
        />
      ) : null}
    </Card>
  );
}

/** Valor do km fica em Custos extras; aqui só o lembrete de onde mudar (o link, com acesso àquela tela). */
function KmRateNote() {
  const canExpenses = useCan("commercial.expenses");
  const settings = useQuery({
    queryKey: ["settings", "expenses"],
    queryFn: () => api.get<{ km_rate: number }>("/settings/expenses"),
  });
  return (
    <p className="px-1 text-xs text-ink-muted">
      Valor do km rodado{settings.data ? `: ${formatMoney(settings.data.km_rate)}` : ""}. Muda em{" "}
      {canExpenses ? (
        <Link href="/custos" className="font-medium text-brand-ink hover:underline">
          Custos extras
        </Link>
      ) : (
        "Custos extras"
      )}
      .
    </p>
  );
}

function StatusFlowCard() {
  return (
    <Card>
      <details className="group">
        {/* Grade com o título direto no <summary> (um título dentro de <span> não é HTML válido), no
            mesmo desenho do CardHeader: marca da seção, título e descrição, e o "Ver fluxo" à direita. */}
        <summary className="grid cursor-pointer list-none grid-cols-[3px_minmax(0,1fr)_auto] items-start gap-x-2.5 rounded-xl px-5 py-3.5 focus-visible:ring-2 focus-visible:ring-brand/45 focus-visible:outline-none [&::-webkit-details-marker]:hidden">
          <span aria-hidden className="mt-[3px] h-3.5 w-[3px] rounded-full bg-linear-to-b from-brand to-brand-cyan" />
          <h2 className="text-[15px] leading-5 font-bold tracking-[-0.01em] text-ink">Fluxo de status</h2>
          <span className="row-span-2 inline-flex items-center gap-1 self-center text-xs font-semibold text-ink-muted">
            <span className="group-open:hidden">Ver fluxo</span>
            <span className="hidden group-open:inline">Esconder</span>
            <ChevronRight aria-hidden className="size-4 transition-transform duration-150 group-open:rotate-90" />
          </span>
          <span className="col-start-2 mt-0.5 text-xs text-ink-muted">
            Para onde cada status pode ir (regra do sistema; referência para a equipe).
          </span>
        </summary>
        <div className="border-t border-line">
          <Table>
            <thead>
              <tr>
                <Th>De</Th>
                <Th>Pode ir para</Th>
              </tr>
            </thead>
            <tbody>
              {STATUS_ORDER.map((s) => (
                <tr key={s}>
                  <Td className="align-top">
                    <StatusBadge status={s} />
                    {STATUS[s].slaPaused ? <p className="mt-1 text-[11px] text-ink-muted">SLA pausado</p> : null}
                  </Td>
                  <Td>
                    <div className="flex flex-wrap gap-1.5">
                      {TRANSITIONS[s].length === 0 ? (
                        <span className="text-xs text-ink-muted">Status final</span>
                      ) : (
                        TRANSITIONS[s].map((to) => <StatusBadge key={to} status={to} />)
                      )}
                    </div>
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
        </div>
      </details>
    </Card>
  );
}

export default function SettingsPage() {
  const { user } = useAuth();
  // Escrita: quem tem Configurações com Editar (o SLA continua só com o administrador). Os motivos de
  // visita improdutiva são de toda a central e ficam editáveis mesmo só com Visualizar.
  const canView = useCan("setup.settings");
  const canEdit = useCan("setup.settings", "edit");
  const isAdmin = user?.role === "admin";

  if (!canView) return <NoAccess kind="module" item="setup.settings" />;

  return (
    <div className="mx-auto max-w-6xl">
      <PageHeader
        title="Configurações"
        description="Dados da empresa, regras de campo, catálogos dos técnicos, elo, SLA, categorias, etiquetas automáticas, motivos e fluxo de status."
      />
      {!canEdit ? (
        <div className="mb-4 flex items-start gap-2.5 rounded-xl border border-line bg-surface px-4 py-3 text-sm text-ink-muted shadow-elev-1">
          <Lock aria-hidden className="mt-0.5 size-4 shrink-0" />
          <p>
            Seu acesso a Configurações é de visualização. Os motivos de visita improdutiva você também cadastra e
            edita.
          </p>
        </div>
      ) : null}
      <SectionNav />

      <div className="flex flex-col gap-4">
        <section id="empresa" className="scroll-mt-28">
          <CompanyProfileCard readOnly={!canEdit} />
        </section>
        <section id="campo" className="flex scroll-mt-28 flex-col gap-2">
          <FieldRulesCard readOnly={!canEdit} />
          <KmRateNote />
        </section>
        <section id="tecnicos" className="flex scroll-mt-28 flex-col gap-4">
          <TechCatalogCard kind="areas" readOnly={!canEdit} />
          <TechCatalogCard kind="skills" readOnly={!canEdit} />
          <TechCatalogCard kind="tools" readOnly={!canEdit} />
        </section>
        {/* Elo por pontos: quem altera e aprova vem da API (can_edit: supervisor ou administrador com Editar). */}
        <section id="elo" className="flex scroll-mt-28 flex-col gap-4">
          <LevelRulesCard />
          <LevelRulesHistory />
        </section>
        <section id="sla" className="scroll-mt-28">
          <SlaCard editable={isAdmin} />
        </section>
        <section id="categorias" className="scroll-mt-28">
          <CategoriesCard canEdit={canEdit} />
        </section>
        <section id="etiquetas" className="scroll-mt-28">
          <TagRulesCard readOnly={!canEdit} />
        </section>
        <section id="motivos" className="flex scroll-mt-28 flex-col gap-4">
          <ViolationReasonsCard readOnly={!canEdit} />
          <UnproductiveReasonsCard />
        </section>
        <section id="status" className="scroll-mt-28">
          <StatusFlowCard />
        </section>
        {/* Cadastros da integração (o id vai na OS pela API) e a própria API, que só o administrador altera. */}
        <section id="atendimento" className="flex scroll-mt-28 flex-col gap-4">
          <OsCatalogCard kind="agreements" readOnly={!canEdit} />
          <OsCatalogCard kind="taskTypes" readOnly={!canEdit} />
        </section>
        <section id="integracao" className="scroll-mt-28">
          <IntegrationCard isAdmin={isAdmin} />
        </section>
      </div>
    </div>
  );
}
