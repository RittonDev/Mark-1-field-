"use client";

import { useQuery } from "@tanstack/react-query";
import { Route } from "lucide-react";
import { Fragment } from "react";
import { apiErrorText } from "@/components/technicians/ficha/SectionCard";
import { TechnicianLink } from "@/components/technicians/TechnicianLink";
import { Card, EmptyState, ErrorBox, Skeleton } from "@/components/ui";
import { api } from "@/lib/api";
import { ACTIVITY_RESULT } from "@/lib/constants";
import { dayKey, formatShort, formatTime } from "@/lib/format";
import { useCan } from "@/lib/permissions";
import { activitiesEmpty, type ActivityFormat, activityView, NO_TECHNICIAN } from "@/lib/ticketActivities";
import type { TicketActivity, TicketStatus, UUID } from "@/lib/types";

/** As horas da aba com os formatadores de lib/format.ts (o dia e a hora no fuso da operação). */
const FORMAT: ActivityFormat = { short: formatShort, time: formatTime, day: dayKey };

/**
 * As atividades (visitas) da OS, em ordem. A chave fica sob ["ticket", id]: as mutações da OS e o tempo real já releem.
 * O editor busca ao abrir a OS (o contador da aba).
 */
export function useTicketActivities(ticketId: UUID) {
  return useQuery({
    queryKey: ["ticket", ticketId, "activities"],
    queryFn: ({ signal }) => api.get<TicketActivity[]>(`/tickets/${ticketId}/activities`, undefined, { signal }),
  });
}

const NAME_LINK =
  "rounded font-medium text-ink underline-offset-2 hover:text-brand hover:underline focus-visible:ring-2 focus-visible:ring-brand/45 focus-visible:outline-none";

/** Uma atividade: quem e como terminou; as horas (combinado, saída, chegada e fim); as correções e a origem. */
function ActivityItem({ activity, canTechnicians }: { activity: TicketActivity; canTechnicians: boolean }) {
  const view = activityView(activity, FORMAT, ACTIVITY_RESULT);
  const { technician, helpers } = view;
  return (
    <li className="px-4 py-3">
      <p className="text-sm text-ink">
        <span className="font-bold">{view.title}</span>
        {" · "}
        {/* Ficha só de técnico: o responsável da gestão fica com o nome (sem link). */}
        {technician.id && technician.linkable && canTechnicians ? (
          <TechnicianLink id={technician.id} className={NAME_LINK}>
            {technician.name}
          </TechnicianLink>
        ) : (
          <span className={technician.id ? "font-medium" : technician.name === NO_TECHNICIAN ? "text-ink-muted" : undefined}>
            {technician.name}
          </span>
        )}
        {helpers.text ? (
          <span className="text-ink-muted" title={`Junto: ${helpers.names.join(", ")}`}>
            {" "}
            {helpers.text}
          </span>
        ) : null}
        {" · "}
        <span>{view.result}</span>
        {view.reason ? <span className="text-ink-muted"> · {view.reason}</span> : null}
      </p>
      <p className="mt-0.5 text-xs text-ink-muted tabular-nums">
        {view.times.map((part, i) => (
          <Fragment key={i}>
            {i > 0 ? " · " : null}
            <span title={part.title} className={part.danger ? "font-semibold text-red-700 dark:text-red-300" : undefined}>
              {part.text}
            </span>
          </Fragment>
        ))}
      </p>
      {view.notes.length ? <p className="mt-0.5 text-xs text-ink-subtle">{view.notes.join(" · ")}</p> : null}
    </li>
  );
}

/** O formato da lista enquanto carrega: duas atividades. */
function ActivitiesSkeleton() {
  return (
    <div role="status" className="flex flex-col gap-4 p-4">
      <span className="sr-only">Carregando as atividades...</span>
      {[0, 1].map((i) => (
        <div key={i} aria-hidden className="flex flex-col gap-1.5" style={{ opacity: 1 - i * 0.25 }}>
          <Skeleton className="h-3.5 w-1/2" />
          <Skeleton className="h-3 w-3/4" />
        </div>
      ))}
    </div>
  );
}

/**
 * Aba "Atividades" da OS (só leitura): cada ida do técnico, como no Field Control (a OS é a missão; a atividade, a
 * visita). Quem atendeu (link da ficha do técnico com acesso a Técnicos), como terminou, o combinado e o realizado, a hora
 * que o aparelho marcou sem internet, a distância até a loja na chegada e as correções da central. `status`: a situação
 * da OS (o vazio da OS encerrada não diz que a atividade começa quando ela ganha um técnico).
 */
export function ActivitiesTab({ ticketId, status }: { ticketId: UUID; status: TicketStatus }) {
  const activities = useTicketActivities(ticketId);
  // A ficha do técnico é da tela Técnicos: sem ela, o nome fica em texto.
  const canTechnicians = useCan("base.technicians");
  const items = activities.data ?? [];
  const empty = activitiesEmpty(status);
  return (
    <Card>
      {activities.isLoading ? (
        <ActivitiesSkeleton />
      ) : activities.error && !activities.data ? (
        <div className="p-4">
          <ErrorBox message={apiErrorText(activities.error)} onRetry={() => void activities.refetch()} />
        </div>
      ) : items.length === 0 ? (
        <EmptyState size="sm" icon={<Route />} title={empty.title} description={empty.description} />
      ) : (
        <ol className="divide-y divide-line" aria-label="Atividades da OS">
          {items.map((activity) => (
            <ActivityItem key={activity.id} activity={activity} canTechnicians={canTechnicians} />
          ))}
        </ol>
      )}
    </Card>
  );
}
