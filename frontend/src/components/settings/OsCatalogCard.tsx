"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Copy, Plus } from "lucide-react";
import { useId, useMemo, useState } from "react";
import { ActiveState, FieldError, RowEditButton, SearchField } from "@/components/settings/shared";
import { useToast } from "@/components/Toaster";
import { Button, Card, CardHeader, Checkbox, Dialog, EmptyState, ErrorBox, Field, Input, LoadingBlock, Table, Td, Th } from "@/components/ui";
import { api, ApiError, errorMessage } from "@/lib/api";
import {
  cleanName,
  duplicateName,
  filterByName,
  nameLength,
  OS_CATALOG_NAME,
  OS_CATALOGS,
  osCatalogNameProblem,
  type OsCatalogConfig,
  type OsCatalogKind,
  SEARCH_FROM,
  shortId,
} from "@/lib/integration";
import { useOsCatalog } from "@/lib/queries";
import type { NamedItemCreate, NamedItemUpdate, ServiceAgreement, TaskType } from "@/lib/types";
import { copyText } from "@/lib/whatsapp";

// Os cadastros mínimos da integração em Configurações › Atendimento (Acordos de atendimento e Tipos de atividade), no
// padrão dos outros cadastros: listar, incluir, renomear, desativar e reativar (sem excluir). A integração grava o id na
// OS (serviceAgreement e taskType), então cada linha mostra o começo do id e copia o id inteiro para quem integra.

type Item = ServiceAgreement | TaskType;

/** O id da linha: o começo à vista e o botão que copia o id inteiro. */
function IdCell({ item, cfg }: { item: Item; cfg: OsCatalogConfig }) {
  const { toast } = useToast();
  const copy = async () => {
    const ok = await copyText(item.id);
    toast(
      ok
        ? { title: `ID de “${item.name}” copiado`, description: `Vai no campo ${cfg.apiField} da integração.`, tone: "success" }
        : { title: "Não deu para copiar o ID", description: "O navegador não liberou a área de transferência. Tente de novo.", tone: "error" },
    );
  };
  return (
    <span className="inline-flex items-center gap-1.5">
      <span className="font-mono text-xs text-ink-muted" title={item.id}>
        {shortId(item.id)}
      </span>
      <button
        type="button"
        onClick={() => void copy()}
        aria-label={`Copiar o ID de ${item.name}`}
        title="Copiar o ID"
        className="inline-flex size-7 items-center justify-center rounded-md text-ink-muted transition-colors hover:bg-surface-2 hover:text-ink focus-visible:ring-2 focus-visible:ring-brand/45 focus-visible:outline-none"
      >
        <Copy aria-hidden className="size-3.5" />
      </button>
    </span>
  );
}

/**
 * Um dos dois cadastros (Acordos de atendimento ou Tipos de atividade): a lista com a situação, a busca (a partir de 13),
 * incluir e editar (com Configurações em Editar). Servidor sem o cadastro: o erro com "Tentar de novo".
 */
export function OsCatalogCard({ kind, readOnly = false }: { kind: OsCatalogKind; readOnly?: boolean }) {
  const cfg = OS_CATALOGS[kind];
  const catalog = useOsCatalog(kind, true);
  const [editing, setEditing] = useState<Item | "new" | null>(null);
  const [search, setSearch] = useState("");
  // Com a lista na tela, uma releitura que falha (rede caiu) não troca a lista pelo erro.
  const list = useMemo(
    () => (catalog.data ? [...catalog.data].sort((a, b) => a.name.localeCompare(b.name, "pt-BR")) : undefined),
    [catalog.data],
  );
  const searchable = (list?.length ?? 0) >= SEARCH_FROM;
  const shown = list ? filterByName(list, searchable ? search : "") : [];
  // Incluir só com a lista carregada: é ela que avisa do nome repetido antes de salvar.
  const newButton =
    readOnly || !list ? null : (
      <Button size="sm" onClick={() => setEditing("new")}>
        <Plus aria-hidden className="size-3.5" />
        {cfg.newLabel}
      </Button>
    );

  return (
    <Card>
      <CardHeader title={cfg.title} description={cfg.description} actions={newButton} />
      {list ? (
        list.length === 0 ? (
          <EmptyState title={cfg.empty} action={newButton} />
        ) : (
          <>
            {searchable ? (
              <div className="border-b border-line p-3">
                <SearchField className="sm:max-w-sm" value={search} onChange={setSearch} placeholder={cfg.search} label={cfg.search} />
              </div>
            ) : null}
            {shown.length === 0 ? (
              <p role="status" className="px-4 py-3 text-xs text-ink-muted">
                {cfg.noMatch}
              </p>
            ) : (
              <Table label={cfg.title}>
                <thead>
                  <tr>
                    <Th>{cfg.column}</Th>
                    <Th>ID</Th>
                    <Th>Situação</Th>
                    {readOnly ? null : <Th edit>Editar</Th>}
                  </tr>
                </thead>
                <tbody>
                  {shown.map((item) => (
                    <tr key={item.id} className="transition-colors hover:bg-[var(--row-hover)]">
                      <Td className="font-semibold">{item.name}</Td>
                      <Td>
                        <IdCell item={item} cfg={cfg} />
                      </Td>
                      <Td>
                        <ActiveState active={item.is_active} />
                      </Td>
                      {readOnly ? null : (
                        <Td edit>
                          <RowEditButton label={`${cfg.editTitle}: ${item.name}`} onClick={() => setEditing(item)} />
                        </Td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </Table>
            )}
          </>
        )
      ) : catalog.error ? (
        <div className="p-4">
          <ErrorBox message={errorMessage(catalog.error)} onRetry={() => void catalog.refetch()} />
        </div>
      ) : (
        <LoadingBlock rows={2} />
      )}
      {editing && list ? (
        <OsCatalogDialog
          cfg={cfg}
          item={editing === "new" ? null : editing}
          list={list}
          onClose={() => setEditing(null)}
          onStale={() => void catalog.refetch()}
        />
      ) : null}
    </Card>
  );
}

/**
 * Incluir (o nome) ou editar (o nome e "Ativo"). O nome repetido (sem acento e sem maiúsculas, também entre os
 * desativados) é avisado aqui antes do 409.
 */
function OsCatalogDialog({
  cfg,
  item,
  list,
  onClose,
  onStale,
}: {
  cfg: OsCatalogConfig;
  /** null: item novo. */
  item: Item | null;
  list: Item[];
  onClose: () => void;
  /** O servidor recusou por algo que a lista na tela não sabia (nome cadastrado agora por outra pessoa): relê. */
  onStale: () => void;
}) {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const formId = useId();
  const nameErrorId = useId();
  const [initial] = useState(() => ({ name: item?.name ?? "", is_active: item?.is_active ?? true }));
  const [form, setForm] = useState(initial);
  const dirty = form.name !== initial.name || form.is_active !== initial.is_active;
  const name = cleanName(form.name);
  const length = nameLength(form.name);
  const duplicate = duplicateName(list, name, item?.id);
  const problem = duplicate ? cfg.duplicate : osCatalogNameProblem(form.name);
  const renamed = item !== null && name !== item.name;
  const changed = item === null || renamed || form.is_active !== item.is_active;
  const ready = length >= OS_CATALOG_NAME.min && length <= OS_CATALOG_NAME.max && !duplicate && changed;

  const save = useMutation({
    mutationFn: () => {
      if (!item) {
        const body: NamedItemCreate = { name };
        return api.post<Item>(cfg.path, body);
      }
      // Só o que mudou.
      const patch: NamedItemUpdate = {};
      if (renamed) patch.name = name;
      if (form.is_active !== item.is_active) patch.is_active = form.is_active;
      return api.patch<Item>(`${cfg.path}/${item.id}`, patch);
    },
    onSuccess: (saved) => {
      void queryClient.invalidateQueries({ queryKey: [cfg.queryKey] });
      toast({ title: `${cfg.noun} “${saved.name}” ${item ? "atualizado" : "cadastrado"}`, tone: "success" });
      onClose();
    },
    onError: (error) => {
      // Outra pessoa cadastrou o mesmo nome (409) ou o item sumiu (404) com o diálogo aberto: a lista relê.
      if (error instanceof ApiError && (error.status === 404 || error.status === 409)) onStale();
    },
  });

  return (
    <Dialog
      open
      onClose={onClose}
      dirty={dirty}
      busy={save.isPending}
      title={item ? cfg.editTitle : cfg.newLabel}
      footer={
        <>
          <Button onClick={onClose} disabled={save.isPending}>
            Cancelar
          </Button>
          <Button variant="primary" type="submit" form={formId} loading={save.isPending} disabled={!ready}>
            Salvar
          </Button>
        </>
      }
    >
      <form
        id={formId}
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          if (ready && !save.isPending) save.mutate();
        }}
        className="flex flex-col gap-4"
      >
        <Field label="Nome" required>
          <Input
            value={form.name}
            onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))}
            required
            minLength={OS_CATALOG_NAME.min}
            maxLength={OS_CATALOG_NAME.max}
            autoComplete="off"
            autoFocus
            aria-invalid={problem ? true : undefined}
            aria-describedby={problem ? nameErrorId : undefined}
          />
          {problem ? <FieldError id={nameErrorId}>{problem}</FieldError> : null}
        </Field>
        {item ? (
          <div className="flex flex-col gap-1">
            <Checkbox label="Ativo" checked={form.is_active} onChange={(v) => setForm((f) => ({ ...f, is_active: v }))} />
            <span className="text-xs text-ink-muted">Inativo é recusado pela integração; as OS que já têm continuam com ele.</span>
          </div>
        ) : null}
        {save.error ? <ErrorBox message={errorMessage(save.error)} /> : null}
      </form>
    </Dialog>
  );
}
