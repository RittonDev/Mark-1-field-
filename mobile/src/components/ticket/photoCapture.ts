// Fotos da OS pela câmera e pela galeria, com as mesmas opções em todas as telas (avulsa, campo de
// formulário e pedido de peça), mensagens claras quando algo falha e a recuperação da foto quando o
// Android fecha o app com a câmera aberta (comum em aparelho simples): antes de abrir a câmera o alvo
// fica guardado no aparelho e, ao voltar para a OS, ImagePicker.getPendingResultAsync devolve a foto.
// A foto do Meu cadastro (alvo "avatar") passa pelo mesmo caminho, com recorte quadrado, e a da nota
// fiscal (alvo "invoice", tela /nota-fiscal) e a do documento ou do currículo (alvo "document",
// Configurações › Documentos e Currículo), com qualidade maior para o texto ficar legível.

import * as ImagePicker from "expo-image-picker";
import { Platform } from "react-native";
import { getKv, setKv } from "../../lib/db";
import { askOpenSettings, notify } from "../../lib/dialogs";
import type { DocumentCaptureTarget } from "../../lib/documentRules";
import { isSupportedPhoto } from "../../lib/photoFormat";

/**
 * Pedido de peça que estava sendo preenchido quando a câmera abriu: se o Android fechar o app, a
 * folha volta igual (descrição, quantidade, unidade, observação e as fotos já escolhidas).
 */
export interface PartDraft {
  description: string;
  quantity: string;
  unit: string;
  note: string;
  photos: { uri: string; mimeType?: string | null }[];
}

export type CaptureTarget =
  | { kind: "loose"; ticketId: string }
  | { kind: "form"; ticketId: string; formId: string; fieldId: string }
  | { kind: "part"; ticketId: string; draft?: PartDraft }
  /** Foto do Meu cadastro (não é de OS): lib/profile.ts reduz para 512 px e envia. */
  | { kind: "avatar" }
  /** Foto da nota fiscal (não é de OS): sem `ticketId`, a recuperação da tela da OS nunca fica com ela. */
  | { kind: "invoice"; ticketId?: undefined }
  /**
   * Foto de um documento ou certificação (formulário de Configurações › Documentos, `slot` "document", com o grupo e o
   * documento editado, null no incluir: a foto recuperada só volta para o mesmo formulário) ou do currículo (`slot`
   * "resume"). Não é de OS: sem `ticketId`, como a da nota fiscal.
   */
  | (DocumentCaptureTarget & { ticketId?: undefined })
  | { kind: "document"; slot: "resume"; ticketId?: undefined };

type StoredTarget = CaptureTarget & { at: string };

const TARGET_KEY = "camera_target";
const RECOVER_WINDOW_MS = 30 * 60_000;

/**
 * Qualidade 0,5: a foto fica bem menor e continua servindo de evidência. Na galeria do iPhone, a
 * representação "compatível" faz o sistema entregar JPEG no lugar do HEIC (o servidor não aceita
 * HEIC como foto e o relatório do cliente não mostra); a câmera e o Android ignoram a opção.
 */
const OPTIONS: ImagePicker.ImagePickerOptions = {
  mediaTypes: ["images"],
  quality: 0.5,
  exif: false,
  preferredAssetRepresentationMode: ImagePicker.UIImagePickerPreferredAssetRepresentationMode.Compatible,
};

/**
 * Foto do cadastro: o técnico recorta o quadrado na hora (no iPhone o recorte é sempre quadrado) e a câmera
 * abre na frontal. Qualidade maior que a da OS: a redução para 512 px é depois, em lib/profile.ts.
 */
const AVATAR_OPTIONS: ImagePicker.ImagePickerOptions = { ...OPTIONS, quality: 0.8, allowsEditing: true, aspect: [1, 1] };

/**
 * Nota fiscal, documento e currículo fotografados: uma foto só, com qualidade maior que a da OS (número, CNPJ, valor,
 * nome e validade precisam ser lidos).
 */
const INVOICE_OPTIONS: ImagePicker.ImagePickerOptions = { ...OPTIONS, quality: 0.8 };

function pickerOptions(source: "camera" | "library", target: CaptureTarget, limit: number): ImagePicker.ImagePickerOptions {
  if (target.kind === "avatar") {
    return source === "camera" ? { ...AVATAR_OPTIONS, cameraType: ImagePicker.CameraType.front } : AVATAR_OPTIONS;
  }
  if (target.kind === "invoice" || target.kind === "document") return INVOICE_OPTIONS;
  return source === "camera" ? OPTIONS : { ...OPTIONS, allowsMultipleSelection: limit > 1, selectionLimit: Math.max(1, limit) };
}

/**
 * Só fica a foto que a central abre (JPG, PNG ou WebP). Vale o arquivo que o seletor gerou, não o
 * tipo declarado: no Android a foto já sai regravada em JPEG com o tipo da original ("image/heic").
 */
function keepSupported(assets: ImagePicker.ImagePickerAsset[]): ImagePicker.ImagePickerAsset[] {
  const kept = assets.filter((asset) => isSupportedPhoto(asset.uri, asset.mimeType));
  const dropped = assets.length - kept.length;
  if (dropped) {
    notify(
      dropped === 1 ? "Foto em formato não aceito" : `${dropped} fotos em formato não aceito`,
      "A central só recebe fotos JPG, PNG ou WebP. Tire a foto pela câmera do app ou escolha outra.",
    );
  }
  return kept;
}

// Nenhuma tela mostra o alvo guardado: a escrita não avisa as telas (não redesenha nada).
const QUIET = { notify: false } as const;

async function remember(target: CaptureTarget) {
  if (Platform.OS !== "android") return;
  const stored: StoredTarget = { ...target, at: new Date().toISOString() };
  await setKv(TARGET_KEY, JSON.stringify(stored), undefined, QUIET).catch(() => undefined);
}

async function forget() {
  if (Platform.OS !== "android") return;
  await setKv(TARGET_KEY, null, undefined, QUIET).catch(() => undefined);
}

async function cameraAllowed(target: CaptureTarget): Promise<boolean> {
  const permission = await ImagePicker.requestCameraPermissionsAsync();
  if (permission.granted) return true;
  const purpose =
    target.kind === "avatar"
      ? "tirar a foto do cadastro"
      : target.kind === "invoice"
        ? "fotografar a nota fiscal"
        : target.kind === "document"
          ? target.slot === "resume"
            ? "fotografar o currículo"
            : "fotografar o documento"
          : "fotografar o atendimento";
  const message = `Libere o acesso à câmera nas configurações do aparelho para ${purpose}.`;
  if (permission.canAskAgain) notify("Câmera bloqueada", message);
  else await askOpenSettings("Câmera bloqueada", message);
  return false;
}

/**
 * Abre a câmera (uma foto) ou a galeria (até `limit`). Devolve as fotos escolhidas, ou [] quando o
 * técnico cancelou ou algo falhou (o aviso já foi mostrado).
 */
export async function capturePhotos(
  source: "camera" | "library",
  target: CaptureTarget,
  limit = 1,
): Promise<ImagePicker.ImagePickerAsset[]> {
  let remembered = false;
  try {
    if (source === "camera" && !(await cameraAllowed(target))) return [];
    await remember(target);
    remembered = true;
    const options = pickerOptions(source, target, limit);
    const result =
      source === "camera" ? await ImagePicker.launchCameraAsync(options) : await ImagePicker.launchImageLibraryAsync(options);
    if (result.canceled) return [];
    return keepSupported(result.assets.slice(0, Math.max(1, limit)));
  } catch (error) {
    // O erro técnico fica no log; o técnico recebe o que fazer.
    console.warn("Falha ao abrir a câmera/galeria", error);
    notify(
      source === "camera" ? "Não foi possível abrir a câmera" : "Não foi possível abrir a galeria",
      source === "camera"
        ? "Feche outros apps que estejam usando a câmera e tente de novo."
        : "Feche e abra a galeria de novo. Se continuar, reinicie o aparelho.",
    );
    return [];
  } finally {
    if (remembered) await forget();
  }
}

let recovering: Promise<unknown> | null = null;

/**
 * Foto tirada antes de o Android fechar o app. Só consome o resultado quando o alvo guardado é desta
 * tela (`match`) e tem menos de 30 min; senão deixa para a tela certa.
 */
export function recoverCapture(
  match: (target: CaptureTarget) => boolean,
): Promise<{ target: CaptureTarget; assets: ImagePicker.ImagePickerAsset[] } | null> {
  if (Platform.OS !== "android") return Promise.resolve(null);
  // Uma recuperação por vez: duas telas montando juntas não disputam o mesmo resultado.
  const run = (recovering ?? Promise.resolve()).then(async () => {
    const raw = await getKv(TARGET_KEY).catch(() => null);
    if (!raw) return null;
    let stored: StoredTarget;
    try {
      stored = JSON.parse(raw) as StoredTarget;
    } catch {
      await forget();
      return null;
    }
    if (!(Date.now() - new Date(stored.at).getTime() <= RECOVER_WINDOW_MS)) {
      await forget();
      return null;
    }
    if (!match(stored)) return null;
    const result = await ImagePicker.getPendingResultAsync().catch(() => null);
    await forget();
    if (!result || "code" in result || result.canceled || !result.assets.length) return null;
    return { target: stored as CaptureTarget, assets: result.assets };
  });
  recovering = run.catch(() => undefined);
  return run;
}
