"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { LEVEL_RULES_KEY } from "@/components/settings/LevelRulesCard";
import { LEVEL_RULES_HISTORY_KEY } from "@/components/settings/LevelRulesHistory";
import { refreshTechnicianViews } from "@/components/technicians/refresh";
import { useToast } from "@/components/Toaster";
import { Button, Dialog, ErrorBox } from "@/components/ui";
import { api, apiErrorCode, errorMessage } from "@/lib/api";
import { activationLock, activationText } from "@/lib/levelOpening";
import type { LevelOpening } from "@/lib/types";
import { LEVEL_OPENING_KEY, OPENING_LABELS } from "./data";

/**
 * "Ativar o elo por pontos": travado com o motivo no `title` (regras, histórico, a chave do servidor); o diálogo confirma
 * quantos técnicos abrem em cada categoria e quantas situações ficam fora. A ativação confere a impressão da simulação
 * que a tela mostrou: mudou, o aviso e a página relida. Depois dela, tudo fica só leitura.
 */
export function ActivateButton({ opening }: { opening: LevelOpening }) {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const [open, setOpen] = useState(false);
  const lock = activationLock(opening);
  const text = activationText(opening, OPENING_LABELS);
  const activate = useMutation({
    mutationFn: (fingerprint: string) => api.post<LevelOpening>("/level-opening/activate", { fingerprint }, { timeoutMs: 120_000 }),
    onSuccess: (result) => {
      queryClient.setQueryData(LEVEL_OPENING_KEY, result);
      void queryClient.invalidateQueries({ queryKey: LEVEL_OPENING_KEY });
      void queryClient.invalidateQueries({ queryKey: LEVEL_RULES_KEY });
      void queryClient.invalidateQueries({ queryKey: LEVEL_RULES_HISTORY_KEY });
      refreshTechnicianViews(queryClient);
      void queryClient.invalidateQueries({ queryKey: ["technician-level"] });
      setOpen(false);
      toast({ title: "Elo por pontos ativado", tone: "success" });
    },
    onError: (error) => {
      // A situação mudou no servidor (outra revisão, uma conclusão, a chave): a página relida mostra a de agora.
      void queryClient.invalidateQueries({ queryKey: LEVEL_OPENING_KEY });
      if (apiErrorCode(error) === "LEVEL_OPENING_CHANGED") {
        setOpen(false);
        toast({ title: "A simulação mudou. Confira de novo.", tone: "error" });
      }
    },
  });

  if (opening.active || !opening.can_edit || opening.preparation.pending > 0) return null;
  return (
    <>
      {/* O title fica no envoltório: no botão desabilitado ele não aparece. */}
      <span title={lock ?? undefined}>
        <Button
          variant="primary"
          disabled={Boolean(lock)}
          onClick={() => {
            activate.reset();
            setOpen(true);
          }}
        >
          Ativar o elo por pontos
        </Button>
      </span>
      <Dialog
        open={open}
        onClose={() => setOpen(false)}
        role="alertdialog"
        size="sm"
        busy={activate.isPending}
        title={text.title}
        description={text.description}
        footer={
          <>
            <Button autoFocus onClick={() => setOpen(false)} disabled={activate.isPending}>
              Voltar
            </Button>
            <Button
              variant="primary"
              loading={activate.isPending}
              onClick={() => {
                if (opening.fingerprint) activate.mutate(opening.fingerprint);
              }}
            >
              Ativar
            </Button>
          </>
        }
      >
        {activate.error && apiErrorCode(activate.error) !== "LEVEL_OPENING_CHANGED" ? <ErrorBox message={errorMessage(activate.error)} /> : null}
      </Dialog>
    </>
  );
}
