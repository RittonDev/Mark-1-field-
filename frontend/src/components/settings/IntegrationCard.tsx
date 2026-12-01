"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy, KeyRound, Lock, Plus } from "lucide-react";
import { useId, useState } from "react";
import { useConfirm } from "@/components/Confirm";
import { FieldError, InactiveChip } from "@/components/settings/shared";
import { useToast } from "@/components/Toaster";
import { Button, Card, CardHeader, Dialog, EmptyState, ErrorBox, Field, Input, LoadingBlock, Table, Td, Th } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { PRIORITY, PRIORITY_ORDER } from "@/lib/constants";
import { formatDate, formatDateTime } from "@/lib/format";
import { useUnsavedChanges } from "@/lib/hooks";
import {
  API_KEY_HEADER,
  cleanName,
  DISABLE_CONFIRM,
  integrationState,
  KEY_NAME,
  keyNameProblem,
  keyNameReady,
  keyPreview,
  keyState,
  lastUseText,
  ORDERS_ROUTE,
  revokeConfirm,
  SECRET_WARNING,
  sortKeys,
  toggleLabel,
  toggleToast,
} from "@/lib/integration";
import { useIntegration } from "@/lib/queries";
import type {
  IntegrationKey,
  IntegrationKeyCreate,
  IntegrationKeyCreated,
  IntegrationSettings,
  IntegrationToggle,
  SlaPolicy,
  TicketPriority,
} from "@/lib/types";
import { copyText } from "@/lib/whatsapp";

// Configurações › Integração: a API no formato do "Criar OS" do Field Control (POST /api/v1/orders). Só o administrador
// vê e altera (as rotas /integration são dele): ligar e desligar, criar chave (a chave inteira aparece uma vez, com
// copiar) e revogar (com confirmação; revogada não volta). Os outros papéis veem só o aviso.

/** O cartão da API de integração. `isAdmin`: só o administrador lê e grava; os demais veem o aviso. */
export function IntegrationCard({ isAdmin }: { isAdmin: boolean }) {
  const integration = useIntegration(isAdmin);
  const [creating, setCreating] = useState(false);
  const data = integration.data;
  const newButton =
    isAdmin && data ? (
      <Button size="sm" onClick={() => setCreating(true)}>
        <Plus aria-hidden className="size-3.5" />
        Nova chave
      </Button>
    ) : null;

  return (
    <Card>
      <CardHeader
        title="API de integração"
        description={
          <>
            Outros sistemas abrem OS pela rota <code className="font-mono">{ORDERS_ROUTE}</code>, com a chave no cabeçalho{" "}
            <code className="font-mono">{API_KEY_HEADER}</code>.
          </>
        }
        actions={newButton}
      />
      {!isAdmin ? (
        <p className="flex items-start gap-2 px-5 py-4 text-sm text-ink-muted">
          <Lock aria-hidden className="mt-0.5 size-4 shrink-0" />
          Só o administrador vê e altera a integração.
        </p>
      ) : data ? (
        <>
          <StateRow settings={data} />
          <KeysTable keys={data.keys} newButton={newButton} />
          <ContractIds />
        </>
      ) : integration.error ? (
        <div className="p-4">
          <ErrorBox message={errorMessage(integration.error)} onRetry={() => void integration.refetch()} />
        </div>
      ) : (
        <LoadingBlock rows={2} />
      )}
      {creating ? <NewKeyDialog onClose={() => setCreating(false)} /> : null}
    </Card>
  );
}

/** "Ligada" ou "Desligada", a linha de baixo e o botão que troca (desligar pede confirmação). */
function StateRow({ settings }: { settings: IntegrationSettings }) {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const confirm = useConfirm();
  const state = integrationState(settings.enabled, settings.keys);
  const toggle = useMutation({
    mutationFn: (enabled: boolean) => {
      const body: IntegrationToggle = { enabled };
      return api.put<IntegrationSettings>("/integration", body);
    },
    onSuccess: (saved) => {
      queryClient.setQueryData(["integration"], saved);
      toast({ title: toggleToast(saved.enabled), tone: "success" });
    },
    onError: (error) => toast({ title: "Não foi possível mudar a integração", description: errorMessage(error), tone: "error" }),
  });
  const onToggle = async () => {
    const next = !settings.enabled;
    if (!next && !(await confirm({ ...DISABLE_CONFIRM, tone: "danger" }))) return;
    toggle.mutate(next);
  };
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-5 py-3.5">
      <div className="min-w-0">
        <p className="text-sm text-ink">
          <span className="text-ink-muted">Situação: </span>
          <span className="font-bold">{state.label}</span>
        </p>
        <p className="mt-0.5 text-xs text-ink-muted">{state.hint}</p>
      </div>
      <Button size="sm" variant={settings.enabled ? "secondary" : "primary"} loading={toggle.isPending} onClick={() => void onToggle()}>
        {toggleLabel(settings.enabled)}
      </Button>
    </div>
  );
}

/** As chaves: nome, começo da chave, quem criou e quando, último uso e situação; "Revogar" nas ativas. */
function KeysTable({ keys, newButton }: { keys: IntegrationKey[]; newButton: React.ReactNode }) {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const confirm = useConfirm();
  const revoke = useMutation({
    mutationFn: (key: IntegrationKey) => api.post<IntegrationKey>(`/integration/keys/${key.id}/revoke`),
    onSuccess: (saved) => {
      void queryClient.invalidateQueries({ queryKey: ["integration"] });
      toast({ title: `Chave “${saved.name}” revogada`, tone: "success" });
    },
    onError: (error) => {
      void queryClient.invalidateQueries({ queryKey: ["integration"] });
      toast({ title: "Não foi possível revogar a chave", description: errorMessage(error), tone: "error" });
    },
  });
  const askRevoke = async (key: IntegrationKey) => {
    if (await confirm({ ...revokeConfirm(key.name), tone: "danger" })) revoke.mutate(key);
  };

  if (keys.length === 0) {
    return (
      <EmptyState
        icon={<KeyRound />}
        title="Nenhuma chave"
        description="Crie uma chave para cada sistema que vai abrir OS."
        action={newButton}
      />
    );
  }
  return (
    <Table label="Chaves da API de integração">
      <thead>
        <tr>
          <Th>Nome</Th>
          <Th>Começo da chave</Th>
          <Th>Criada</Th>
          <Th>Último uso</Th>
          <Th>Situação</Th>
          <Th className="text-right">Revogar</Th>
        </tr>
      </thead>
      <tbody>
        {sortKeys(keys).map((key) => {
          const revoked = keyState(key) === "revoked";
          return (
            <tr key={key.id} className="transition-colors hover:bg-[var(--row-hover)]">
              <Td className="font-semibold">{key.name}</Td>
              <Td>
                <span className="font-mono text-xs text-ink-muted">{keyPreview(key.prefix)}</span>
              </Td>
              <Td className="text-xs">
                <span className="block whitespace-nowrap text-ink">{formatDateTime(key.created_at)}</span>
                {key.created_by ? <span className="block text-ink-muted">por {key.created_by.name}</span> : null}
              </Td>
              <Td className="text-xs whitespace-nowrap text-ink-muted">{lastUseText(key, formatDateTime)}</Td>
              <Td>
                {revoked ? (
                  <span className="inline-flex flex-col items-start gap-0.5">
                    <InactiveChip label="Revogada" />
                    <span className="text-[11px] text-ink-subtle">em {formatDate(key.revoked_at)}</span>
                  </span>
                ) : (
                  <span className="text-xs text-ink-muted">Ativa</span>
                )}
              </Td>
              <Td className="text-right">
                {revoked ? null : (
                  <Button
                    size="sm"
                    variant="ghost"
                    loading={revoke.isPending && revoke.variables?.id === key.id}
                    disabled={revoke.isPending}
                    onClick={() => void askRevoke(key)}
                    aria-label={`Revogar a chave ${key.name}`}
                  >
                    Revogar
                  </Button>
                )}
              </Td>
            </tr>
          );
        })}
      </tbody>
    </Table>
  );
}

/**
 * Os ids dos contratos de prazos para a integração (`deadlineContract.id` = o id da política de SLA de cada prioridade),
 * com copiar. Lê a mesma lista do card de SLA.
 */
function ContractIds() {
  const { toast } = useToast();
  const policies = useQuery({ queryKey: ["sla-policies"], queryFn: () => api.get<SlaPolicy[]>("/sla-policies"), refetchOnWindowFocus: false });
  const rows = PRIORITY_ORDER.map((p) => ({ priority: p, id: policies.data?.find((x) => x.priority === p)?.id }))
    .filter((row): row is { priority: TicketPriority; id: string } => Boolean(row.id));
  if (rows.length === 0) return null;
  const copy = async (id: string, label: string) => {
    const ok = await copyText(id);
    toast(ok ? { title: `Id de ${label} copiado`, tone: "success" } : { title: "Não foi possível copiar", tone: "error" });
  };
  return (
    <div className="border-t border-line px-5 py-3.5">
      <p className="text-sm font-bold text-ink">Contratos de prazos</p>
      <p className="mt-0.5 text-xs text-ink-muted">
        O id vai em <code className="font-mono">deadlineContract</code> e define a prioridade da OS.
      </p>
      <ul className="mt-2 space-y-1.5">
        {rows.map(({ priority, id }) => {
          const label = `${PRIORITY[priority].code} - ${PRIORITY[priority].label}`;
          return (
            <li key={priority} className="flex flex-wrap items-center gap-2 text-xs">
              <span className="w-36 shrink-0 text-ink">{label}</span>
              <code className="min-w-0 break-all font-mono text-ink-muted">{id}</code>
              <Button size="sm" variant="ghost" onClick={() => void copy(id, label)} aria-label={`Copiar o id de ${label}`}>
                <Copy aria-hidden className="size-3.5" />
                Copiar
              </Button>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/**
 * Nova chave: o nome (3 a 80); criada, a chave inteira aparece uma vez, com copiar e o aviso. Fechar sem ter copiado
 * pergunta antes (e fechar a aba também), porque ela não volta.
 */
function NewKeyDialog({ onClose }: { onClose: () => void }) {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const confirm = useConfirm();
  const formId = useId();
  const nameErrorId = useId();
  const secretId = useId();
  const [name, setName] = useState("");
  const [created, setCreated] = useState<IntegrationKeyCreated | null>(null);
  const [copied, setCopied] = useState(false);
  const problem = keyNameProblem(name);
  const ready = keyNameReady(name);
  // A chave na tela e ainda não copiada: fechar a aba pede confirmação.
  useUnsavedChanges(Boolean(created) && !copied);

  const create = useMutation({
    mutationFn: () => {
      const body: IntegrationKeyCreate = { name: cleanName(name) };
      return api.post<IntegrationKeyCreated>("/integration/keys", body);
    },
    onSuccess: (result) => {
      setCreated(result);
      void queryClient.invalidateQueries({ queryKey: ["integration"] });
    },
  });

  const copy = async () => {
    if (!created) return;
    const ok = await copyText(created.secret);
    if (ok) setCopied(true);
    toast(
      ok
        ? { title: "Chave copiada", description: SECRET_WARNING, tone: "success" }
        : { title: "Não deu para copiar a chave", description: "Selecione o texto da chave e copie.", tone: "error" },
    );
  };

  const close = async () => {
    if (created && !copied) {
      const ok = await confirm({
        title: "Fechar sem copiar a chave?",
        description: "Ela não aparece de novo: para usar, será preciso criar outra.",
        confirmLabel: "Fechar",
        cancelLabel: "Voltar",
        tone: "danger",
      });
      if (!ok) return;
    }
    onClose();
  };

  if (created) {
    return (
      <Dialog
        open
        onClose={() => void close()}
        title={`Chave “${created.key.name}” criada`}
        footer={
          <Button variant="primary" onClick={() => void close()}>
            Concluir
          </Button>
        }
      >
        <div className="flex flex-col gap-3">
          <div className="flex flex-col gap-1.5">
            <label htmlFor={secretId} className="text-xs font-semibold text-ink/80">
              Chave
            </label>
            <div className="flex gap-2">
              <Input
                id={secretId}
                value={created.secret}
                readOnly
                spellCheck={false}
                autoComplete="off"
                onFocus={(e) => e.currentTarget.select()}
                className="bg-surface-2 font-mono text-xs"
              />
              <Button onClick={() => void copy()}>
                <Copy aria-hidden className="size-3.5" />
                {copied ? "Copiada" : "Copiar"}
              </Button>
            </div>
          </div>
          <p role="status" className="text-sm font-semibold text-ink">
            {SECRET_WARNING}
          </p>
          <p className="text-xs text-ink-muted">
            Envie no cabeçalho <code className="font-mono">{API_KEY_HEADER}</code> de cada chamada.
          </p>
        </div>
      </Dialog>
    );
  }

  return (
    <Dialog
      open
      onClose={onClose}
      dirty={name.trim() !== ""}
      busy={create.isPending}
      title="Nova chave"
      footer={
        <>
          <Button onClick={onClose} disabled={create.isPending}>
            Cancelar
          </Button>
          <Button variant="primary" type="submit" form={formId} loading={create.isPending} disabled={!ready}>
            Criar chave
          </Button>
        </>
      }
    >
      <form
        id={formId}
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          if (ready && !create.isPending) create.mutate();
        }}
        className="flex flex-col gap-4"
      >
        <Field label="Nome" required hint={problem ? undefined : "O sistema que vai usar a chave, para reconhecer depois."}>
          <Input
            value={name}
            onChange={(e) => setName(e.target.value)}
            required
            minLength={KEY_NAME.min}
            maxLength={KEY_NAME.max}
            autoComplete="off"
            autoFocus
            aria-invalid={problem ? true : undefined}
            aria-describedby={problem ? nameErrorId : undefined}
          />
          {problem ? <FieldError id={nameErrorId}>{problem}</FieldError> : null}
        </Field>
        {create.error ? <ErrorBox message={errorMessage(create.error)} /> : null}
      </form>
    </Dialog>
  );
}
