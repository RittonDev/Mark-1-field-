"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useEffectEvent, useState } from "react";
import { api } from "@/lib/api";
import { PREPARE_WAIT_MS, prepareStep } from "@/lib/levelOpening";
import type { LevelOpening } from "@/lib/types";
import { LEVEL_OPENING_KEY } from "./data";

/** A resposta de um lote (POST /level-opening/prepare). */
export interface PrepareProgress {
  pending: number;
  total: number;
  failed: number;
}

/** idle: nada a montar (ou sem Editar); running: lote atrás de lote; background: deixou com a rotina; error: falhou. */
export type PreparePhase = "idle" | "running" | "background" | "error";

/**
 * A montagem do histórico pela página. Com Editar (`can_edit`) e OS por montar, pede um lote atrás do outro e mostra o
 * progresso; um lote que não diminui as pendentes espera 5 s e tenta de novo, até 3 vezes, e depois deixa com a rotina
 * (a linha vira "em segundo plano"). Acabou: relê a página (a simulação aparece). `retry` recomeça depois de um erro;
 * `retryFailed` devolve à fila as OS que falharam (`retry_failed`) e recomeça.
 */
export function usePreparation(opening: LevelOpening) {
  const queryClient = useQueryClient();
  const [progress, setProgress] = useState<PrepareProgress | null>(null);
  const [outcome, setOutcome] = useState<"background" | "error" | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [round, setRound] = useState(0);
  const [retrying, setRetrying] = useState(false);
  const shouldRun = opening.can_edit && !opening.active && opening.preparation.pending > 0;
  // As pendentes da página quando o lote começa (sem reiniciar a cada releitura).
  const startPending = useEffectEvent(() => opening.preparation.pending);

  useEffect(() => {
    if (!shouldRun) return;
    let cancelled = false;
    let timer: number | undefined;
    let before = startPending();
    let stalls = 0;
    const run = async () => {
      try {
        const result = await api.post<PrepareProgress>("/level-opening/prepare", {}, { timeoutMs: 60_000 });
        if (cancelled) return;
        setProgress(result);
        const step = prepareStep(before, result.pending, stalls);
        before = result.pending;
        if (step.next === "done") {
          await queryClient.invalidateQueries({ queryKey: LEVEL_OPENING_KEY });
          if (cancelled) return;
          setProgress(null);
          // Entraram OS novas no meio (a importação marca as que cria): começa outra rodada.
          if ((queryClient.getQueryData<LevelOpening>(LEVEL_OPENING_KEY)?.preparation.pending ?? 0) > 0) setRound((r) => r + 1);
          return;
        }
        if (step.next === "background") {
          setOutcome("background");
          return;
        }
        stalls = step.stalls;
        if (step.next === "wait") timer = window.setTimeout(() => void run(), PREPARE_WAIT_MS);
        else void run();
      } catch (e) {
        if (cancelled) return;
        setError(e);
        setOutcome("error");
      }
    };
    void run();
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [shouldRun, round, queryClient]);

  const restart = () => {
    setOutcome(null);
    setError(null);
    setRound((r) => r + 1);
  };

  const retryFailed = async () => {
    setRetrying(true);
    try {
      await api.post<PrepareProgress>("/level-opening/prepare", { retry_failed: true }, { timeoutMs: 60_000 });
      setProgress(null);
      await queryClient.invalidateQueries({ queryKey: LEVEL_OPENING_KEY });
      restart();
    } catch (e) {
      setError(e);
      setOutcome("error");
    } finally {
      setRetrying(false);
    }
  };

  const phase: PreparePhase = !shouldRun && outcome !== "error" ? "idle" : (outcome ?? "running");
  return {
    phase,
    progress: progress ?? opening.preparation,
    error,
    retrying,
    retry: restart,
    retryFailed: () => void retryFailed(),
  };
}
