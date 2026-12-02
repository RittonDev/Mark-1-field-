# Contrato da API — Maxx Field (MaxxChamados)

Base: `http://localhost:8000/api/v1` · JSON · datas em ISO-8601 com fuso (UTC) · IDs são UUID.
OpenAPI interativo: `http://localhost:8000/docs`.

Autenticação: `Authorization: Bearer <access_token>`. Erros seguem `{"detail": "mensagem"}`
(422 de validação do FastAPI traz `detail` como lista). Códigos: 401 sem token/expirado,
403 sem permissão, 404 não encontrado, 409 conflito de versão, 422 regra de negócio/validação.
Os erros em que a tela reage por um código trazem também `code` (`{"detail", "code"}`): os do acesso
(`MODULE_FORBIDDEN`...), das ofertas (`OFFER_*`), do conflito de agenda e, desde 25/11/2026, os de `CodedError`
(`services/errors.py`, com o status dele: `LINK_GONE`, `MAIL_DISABLED`, `CEP_NOT_FOUND`, `PAYOUT_METHOD_DUPLICATE`...;
ver [Cadastro V2](#cadastro-v2-2026-11-25); desde 26/11/2026, também `CATALOG_IN_USE`, `AREA_NOT_FOUND`,
`SKILL_NOT_FOUND`, `DOCUMENT_NOT_FOUND`, `RATING_NOT_CONCLUDED`...: ver
[Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26)).

Valor que o banco recusa (SQLSTATE da classe 22, "data exception": texto maior que a coluna, U+0000 num texto que vai
ao banco como está) responde 422 em qualquer rota, com um aviso no log (o SQLSTATE, sem traceback):
`{"detail": "Algum valor está fora do tamanho ou do formato aceito. Confira os campos."}`. O asyncpg entrega esses
erros como `DBAPIError` genérico, e o handler de `main.py` decide pelo SQLSTATE (desde 24/11/2026; antes, a API respondia
500 nesses casos). Registro repetido e referência que não existe (`IntegrityError`) continuam 409 com a mensagem da
restrição. Desde 26/11/2026, a gravação que o banco desfaz por causa de outra ao mesmo tempo (impasse, SQLSTATE 40P01, ou
falha de serialização, 40001) responde 503 `{"detail": "Outra gravação ao mesmo tempo. Tente de novo"}`, sem `code` e
sem traceback no log; as rotas dos links do e-mail repetem uma vez antes (ver [Cadastro V2](#cadastro-v2-2026-11-25)).
Os outros erros do banco seguem como erro não tratado: 500 `{"detail": "Erro interno. Tente de novo; se continuar,
avise a central."}` e o log "Erro não tratado em …". Os avisos no log do 409, do 422 e do 503 levam só o SQLSTATE, o
nome da restrição (no 409) e, no 503, o método e o caminho da rota com os parâmetros pelo nome (nunca o pedido, que pode
levar o token de um link): nunca o texto do erro do banco, que traz os valores (o DETAIL de um índice único mostra a
chave, como o CPF; `app/db/errors.py`). O SQL vai para o log sem os valores (`hide_parameters` em `db/session.py`,
também no `DB_ECHO`), que levariam dados pessoais (nome, contato, formação, chave PIX).

## Papéis

| Papel | Valor | Vê | Pode |
|---|---|---|---|
| Administrador | `admin` | tudo | tudo, inclusive usuários e SLA |
| Supervisor | `supervisor` | tudo | o mesmo do analista + grupos e categorias |
| Analista | `analyst` | **todas as OS** (interface web) | gestão completa das OS: abrir, editar, atribuir a qualquer técnico ou analista, mudar qualquer status, comentar, apontar horas; cadastrar clientes, locais e ativos |
| Técnico de campo (terceiro) | `technician` | **só as OS atribuídas a ele** (app mobile), e delas **só o básico**: cliente, local (nome e endereço da loja), agenda e escopo; grupo ou fila não bastam | sair, iniciar e concluir a visita, formulários, fotos, assinatura e pedir peça **nas OS dele**. Nunca mexe no horário (agenda, pausa e horas são da central; o tempo dele corre do início à conclusão). Não assume nem se atribui OS: quem coloca o técnico na OS é a gestão, ou ele aceita pelo valor uma oferta que a central mandou para ele ([Ofertas de OS](#ofertas-de-os-2026-11-18)). Sem acompanhamentos (a central fala com ele pelo WhatsApp) |
| Cliente (portal) | `requester` | **pelo portal**, as solicitações de todas as lojas da empresa dele (`users.customer_id`), com lista fechada de campos | abrir solicitação e acompanhar a visita; cancelar enquanto a central não começou (nova ou em triagem). Não usa as rotas internas: `/tickets`, cadastros, painel e grupos respondem 403 (ou 404 por id) |

Supervisor e analista: as telas que cada um vê e edita e as filas que vê dependem do **perfil de acesso** (os
perfis padrão reproduzem a tabela acima). Ver [Acesso: perfis por tela e visibilidade de filas](#acesso-perfis-por-tela-e-visibilidade-de-filas).

**Técnico é terceiro: só o básico.** Na OS (detalhe, sync e respostas do push) o servidor zera para o
técnico: prazos, motivos e veredito de SLA (`resolution_sla_met_at`), analista (`owner`), grupo, projeto,
categoria, etiquetas, solicitante, quem abriu, nº do chamado do cliente, CNPJ e contato da loja (nome e telefone:
quem fala com a loja é a central), reincidência e dados migrados (`services/tickets.py::field_view`). E-mail dos colegas e de quem
lançou custos também sai. Anexos: só fotos, fotos dos formulários, assinatura e o que ele mesmo enviou
(documentos do escritório ficam fora). Horas: não aponta (só a gestão) e vê só as dele. Comentários: nem lê nem escreve (403; no sync, `comments` vem vazio e a
operação `comment` é recusada). Rotas de cadastro, usuários, grupos, painel, relatórios de SLA,
atividades do dia, catálogo (exceto motivos de violação e de visita improdutiva e os catálogos do perfil técnico,
`GET /technician-tools`, `/technician-areas` e `/technician-skills`, que ele recebe só com os itens ativos), listagem de
OS e histórico da OS respondem 403 para ele (`NoTechnicianUser` / `TicketManagerUser`). A avaliação do cliente e os
anexos internos (desde 26/11/2026) também não chegam a ele. No WebSocket ele
recebe só que a OS mudou (tipo, OS, status, versão e, na equipe da visita, `added_ids`) e, desde 26/11/2026, o
`me.profile_changed` (a central mudou o cadastro dele: ver [Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26)).

## Status da OS

| Valor | Rótulo | Grupo | SLA |
|---|---|---|---|
| `new` | Novo | open | corre |
| `triage` | Em triagem | open | corre |
| `assigned` | Atribuído | active | corre |
| `scheduled` | Agendado | active | corre |
| `en_route` | Em deslocamento | active | corre |
| `in_progress` | Em atendimento | active | corre |
| `on_hold_customer` | Aguardando cliente | pending | **pausado** |
| `on_hold_vendor` | Aguardando fornecedor/peça | pending | **pausado** |
| `resolved` | Resolvido | done | para |
| `closed` | Fechado | final | — |
| `cancelled` | Cancelado | final | — |
| `reopened` | Reaberto | open | corre |

Transições permitidas e regras: `GET /meta` e `docs/STATUS_E_SLA.md`. Cada OS detalhada traz
`allowed_transitions` já filtradas pelo papel do usuário logado — a UI só precisa exibir esses botões.

Prioridades: `critical` (P1), `high` (P2), `medium` (P3), `low` (P4).
Tipos: `incident`, `service_request`, `preventive`, `installation`.
Origem: `web`, `mobile`, `email`, `phone`, `whatsapp`, `monitoring`.
`sla_status`: `ok`, `at_risk`, `breached`, `paused`, `met`.

## Endpoints

### Auth
- `POST /auth/login` `{email, password, channel?: "web" | "mobile"}` → `TokenResponse {access_token, refresh_token, token_type, expires_in, user: UserOut}`
  - **Canais de acesso:** `web` aceita `admin`, `supervisor`, `analyst` e `requester`; `mobile` aceita só `technician`.
    Papel fora do canal → **403** com a orientação em `detail`. Senha errada é sempre 401.
    Sem `channel` (integrações e scripts), não há restrição.
- `POST /auth/refresh` `{refresh_token}` → `TokenResponse`. O canal vai gravado no refresh token: se o
  papel do usuário mudou e não é mais aceito no canal, responde **401** e o cliente faz logout.
- `GET /auth/me` → `UserOut`
- `POST /auth/change-password` `{current_password, new_password (min 8)}` → `TokenResponse` (200). Encerra as outras sessões do usuário (`sessions_revoked_at`) e devolve tokens novos para este aparelho. 422 com "Senha atual incorreta" ou "A nova senha precisa ser diferente da atual". `UserOut.must_change_password = true` (senha provisória): o app obriga a trocar antes de seguir.
  - Limite: a tentativa conta antes de conferir a senha, então pedidos em paralelo não furam o limite. São 5 em 15 min, somando as do Meu cadastro do técnico (e-mail, dados da empresa e formas de recebimento); a partir da 6ª sai 429 com `Retry-After`, sem conferir a senha. A senha certa zera a conta.
  - Técnico: grava no histórico do cadastro (via app, autor o técnico) `password` "criada no app" (era a provisória) ou "trocada no app", e sai `profile.changed` com `fields: ["password"]` via app (só atualiza as listas da central). Ver [Meu cadastro do técnico](#meu-cadastro-do-técnico-2026-11-18).
  - Desde 25/11/2026, a troca também invalida os links de nova senha mandados por e-mail e ainda não usados, e o pedido
    de nova senha que ainda está na fila não sai mais.
- **Esqueci minha senha e os links do e-mail** (sem login, desde 25/11/2026): `POST /auth/forgot-password` `{email}` →
  202; `POST /auth/password-reset/check` `{token}` → `PasswordResetCheck`; `POST /auth/password-reset`
  `{token, password}` → `PasswordResetDone`; `POST /auth/verify-email` `{token}` → `VerifyEmailResult`. O token chega
  no corpo (a página o lê do `#token=` do link). Ver [Cadastro V2](#cadastro-v2-2026-11-25).
- **Sessões encerradas:** tokens emitidos antes de `sessions_revoked_at` (troca/redefinição de senha, desativação) recebem **401** "Sessão encerrada" na API, no refresh e no WebSocket (fecha com 4401). Trate como logout.
- `GET /auth/providers` → `{microsoft, password_for_staff, microsoft_domains}` (tela de login).
- **Login Microsoft (Entra ID), só gestão:** o navegador abre `GET /auth/microsoft/start` (302 para a Microsoft, com PKCE). A volta `GET /auth/microsoft/callback` redireciona para `WEB_URL/login/microsoft#code=<código de uso único, 60 s>` ou `WEB_URL/login?sso_error=<not_registered|domain_not_allowed|wrong_tenant|role_not_allowed|inactive|account_mismatch|cancelled|invalid_state|invalid_token|provider_error>`. O site troca o código em `POST /auth/microsoft/exchange` `{code}` → `TokenResponse`. Com `ENTRA_ENFORCE_FOR_STAFF`, analistas e gestores do domínio recebem 403 no login com senha.

### Meta
- `GET /meta` → `{statuses:[{value,label,group,color,sla_paused,final,requires_assignee,description}], transitions:{status:[status]}, priorities:[{value,label,code,color}], priority_matrix:[{impact,urgency,priority}], ticket_types, sources, asset_types, roles, impacts, urgencies, access_channels:{web:[role], mobile:[role]}, mail_enabled}` (`ticket_types`…`urgencies` como `[{value,label}]`; `mail_enabled`, desde 25/11/2026: o envio de e-mail está ligado, com `SMTP_HOST` e `MAIL_FROM`; a central usa para mostrar "Não enviado" e oferecer o WhatsApp e a senha provisória)

### Usuários e grupos
- `GET /users?role=&team_id=&q=&active=` → `UserOut[]`
- `GET /users/assignable?team_id=&all=` → `[{id,name,role,team_id,team_name,open_tickets,operational_status,operational_reason,unavailability,app_access}]`
  (analistas, técnicos e supervisores ativos, com carga; o técnico, só com o acesso ao app liberado; desde 25/11/2026, ele vem com a situação na
  operação, o motivo só fora de Ativo, e os períodos de indisponibilidade que não terminaram: a web trava Inativo e
  Bloqueado e avisa a indisponibilidade; ver [Cadastro V2](#cadastro-v2-2026-11-25)). Desde 01/12/2026, `app_access`
  (= `is_active`) e `all=true`: vêm também os técnicos e a gestão sem acesso ao app (`app_access` falso), para corrigir
  quem atendeu uma OS resolvida ou fechada (ver [Atividades da OS](#atividades-da-os-2026-12-01))
- `POST /users` (admin) `UserCreate` → `UserOut`
- `GET /users/{id}` · `PATCH /users/{id}` (admin) `UserUpdate` (desativar o técnico ou tirar dele o papel
  `technician` fecha as ofertas de OS em aberto dele: ver [Ofertas de OS](#ofertas-de-os-2026-11-18); desativar ou
  definir a senha invalida os links de nova senha mandados por e-mail; trocar o e-mail de um técnico troca o login na
  hora e manda a validação para o novo, como em Técnicos)
- `GET /teams` → `TeamOut[]` · `POST /teams` · `PATCH /teams/{id}` (admin/supervisor)

`UserOut = {id,name,email,phone,role,job_title,team_id,team:{id,name}|null,is_active,last_login_at,location_consent_at,must_change_password,created_at}`

### Clientes, locais e ativos
Modelo inspirado no Field Control: o eixo da operação é o **local** (filial com CNPJ próprio), não o cliente.

- `GET /customers?q=` → `CustomerOut[]` · `POST /customers` · `GET/PATCH /customers/{id}`. `q` busca por palavras em nome e CNPJ/CPF (ver "Busca por palavras")
  - `CustomerOut = {id, name, document, email, phone, notes, is_active, created_at, locations_count, open_tickets, total_tickets, last_ticket_at, tags, contacts, address_line, district, city, state, zip_code, latitude, longitude, logo_url, legacy}` (ficha completa: ver "Fichas completas")
- `GET /locations?q=&customer_id=&active=&page=&page_size=` → `Page<LocationOut>` (até 200 por página). `q` busca por palavras em nome, código, CNPJ (com ou sem pontuação), endereço, bairro, cidade e nome do cliente
- `GET /locations/{id}` · `PATCH /locations/{id}` · `GET/POST /customers/{id}/locations` (lista sem paginação, para um cliente;
  `GET ?order=tickets&limit=8`: as lojas com mais OS primeiro, contando só as OS que a pessoa vê, e o empate pelo nome;
  sem `order`, por nome)
  - `LocationOut = {id, customer_id, customer:{id,name}, name, code, document, address_line, district, city, state, zip_code, latitude, longitude, contact_name, contact_phone, notes, is_active, open_tickets, total_tickets, last_ticket_at, contacts, legacy}`
  - Desde 01/12/2026, `LocationOut` ganha `is_primary` (o **local principal** do cliente, padrão `false`), e o `POST
    /customers/{id}/locations` e o `PATCH /locations/{id}` aceitam `is_primary: bool` opcional (`null` → 422). Um por
    cliente: marcar um local desmarca o anterior do mesmo cliente na mesma transação (o cliente fica travado até gravar;
    o índice único parcial `uq_locations_primary` fica de reserva, 409 "Este cliente já tem outro local principal. Tente
    de novo"). Desmarcar deixa o cliente sem principal. A [integração](#integração-no-formato-do-field-control-2026-12-01)
    usa o principal quando a OS vem sem local.
- **Métricas derivadas:** `open_tickets`, `total_tickets` e `last_ticket_at` são calculadas a partir das OS, no escopo que o usuário pode ver. Não são digitadas.
- **CPF/CNPJ** (`document`): aceita com ou sem pontuação e valida os dígitos verificadores, inclusive o **CNPJ alfanumérico** (Receita, jul/2026). Guardado sem pontuação e em maiúsculas. Inválido → 422.
- `GET /assets?customer_id=&location_id=&asset_type=&q=` → `AssetOut[]` · `POST /assets` · `GET/PATCH /assets/{id}`

### Catálogo e SLA
- `GET /categories` → `CategoryOut[]` (`{id,name,full_name,description,parent_id,default_team_id,default_team,is_active}`; `full_name` = "Impressoras > Atolamento de papel")
- `POST /categories` · `PATCH /categories/{id}` (admin/supervisor)
- `GET /sla-policies` → `[{priority,response_minutes,resolution_minutes,id}]` (o `id` é o `deadlineContract.id` da
  integração, `POST /orders`; nulo na prioridade que ainda usa o padrão, sem meta salva)
- `PUT /sla-policies/{priority}` (admin) `{response_minutes, resolution_minutes}`

### Tipos de serviço (duração estimada × real)
Equivale ao "Tipo de OS" do Field Control. Sem `customer_id`, o tipo vale para todos os clientes; com ele, entra no catálogo daquele cliente.

- `GET /service-types?customer_id=&q=&active=` → `ServiceTypeOut[]`. Com `customer_id`, devolve os tipos gerais mais os daquele cliente (é o que a Nova OS usa).
  - `ServiceTypeOut = {id, name, description, estimated_minutes, customer_id, customer, category_id, is_active, observed_median_minutes, observed_count, suggested_minutes}`
- `POST /service-types` · `PATCH /service-types/{id}` (analista, supervisor, admin)
- `POST /service-types/{id}/apply-observed`: adota a mediana observada como nova estimativa (arredondada a 5 min). Dá 422 se não houver sugestão.
- **A estimativa aprende:** `observed_median_minutes` é a mediana do tempo em atendimento das OS concluídas do tipo. `suggested_minutes` aparece com 3 ou mais OS e quando a mediana fica 25% acima ou 20% abaixo da estimativa. Quem aplica é uma pessoa.

### OS / Chamados
- `GET /tickets` → `Page<TicketListItem> {items,total,page,page_size}`
  - filtros: `status` (repetível), `priority` (repetível), `type`, `source`, `project_id`, `assignee_id`, `team_id`, `customer_id`, `location_id`, `service_type_id`, `violation_pending=true`, `category_id`, `asset_id`, `owner_id`, `no_owner=true`, `q` (título, descrição, número), `mine=true` (analista: executa ou é o responsável), `unassigned=true`, `open_only=true`, `sla_breached=true`
  - lista de atividades (como no Field Control): `number` (nº exato da OS, o "Identificador"), `created_from`/`created_to` e
    `scheduled_from`/`scheduled_to`, `resolved_from`/`resolved_to` (resolvida nesses dias: houve a resolução no período, mesmo se reaberta depois, como os rankings dos relatórios) (AAAA-MM-DD, dias inteiros no fuso da operação, inclusive; OS sem agenda saem do filtro de
    agendamento; datas fora de 2000–2100 → 422), `tag` (repetível, até 20: OS com qualquer uma dessas etiquetas, sem
    diferenciar maiúsculas nem espaços sobrando), `technician_id` (técnico que atuou: o responsável atual, quem foi junto
    ou quem já foi o responsável antes de uma troca, inclusive no histórico importado do FC, pelo `data.technician_id` do
    evento; o nome só vale no evento sem esse id; trocar o nome do técnico não tira a OS da busca, salvo nas atribuições
    antigas do FC que ficaram sem o id: nome repetido, também entre papéis, ou sem casamento; `assignee_id` continua
    sendo só o atual)
  - `page` (1..), `page_size` (1..500, padrão 25), `order_by` ∈ `updated_at, created_at, priority, resolution_due_at, number, scheduled_start, customer` (nome do cliente) com `-` para desc (padrão `-updated_at`); vazios (sem agenda, sem cliente) por último nas duas direções
- `GET /tickets/export` (gestão) → `text/csv; charset=utf-8` com BOM, separado por `;`, `Content-Disposition: attachment;
  filename="chamados-AAAA-MM-DD.csv"` (dia de hoje no fuso da operação). Os mesmos filtros e o mesmo `order_by` da lista,
  mais `ids` (repetível, até 300: vão na URL; para mais, exporte pelos filtros) para exportar só as OS escolhidas; até
  20.000 linhas (as primeiras na ordem pedida).
  Colunas: `Identificador; Etiquetas; Data do agendamento; Cliente; Localização; Cidade; Situação; Técnico; Tipo de OS;
  Escopo; Analista; Criada em` (datas `dd/mm/aaaa HH:MM` no fuso da operação; Localização sem loja = endereço do
  atendimento; Cidade `cidade/UF`; Escopo = descrição, ou o título sem descrição). Célula que começa com `=`, `+`, `-`, `@`,
  tab ou retorno ganha um `'` na frente (a planilha não roda como fórmula).
- `POST /tickets/bulk-tags` `{ids: uuid[] (1..500), add: [{name, color}], remove: [nome]}` (gestão) → `{updated}`: inclui e tira
  etiquetas nas OS que a pessoa pode editar (ids desconhecidos ficam de fora; `updated` conta só as que mudaram). 422 sem
  nada para incluir ou tirar, com nome vazio ou com a mesma etiqueta nos dois lados. Cada OS alterada ganha um evento no
  histórico e um `ticket.updated` `{fields: ["tags"]}` só para a gestão.
- `POST /tickets` `TicketCreate` → `TicketDetail` (201). `tags: [{name, color}] | null` (até 20): sem informar (ou `null`),
  a OS nasce com as etiquetas automáticas da abertura (`on_project` com `project_id`, senão `on_create`); uma lista, mesmo
  vazia, vale como está (a web manda a que o analista vê, já preenchida pelas regras).
  `forms: [{template_id, required}] | null` (até 20) e `forms_left_out: uuid[] | null` (até 20, só vale com `forms`): os
  formulários, gravados junto com a OS.
  - Sem `forms` (omitido ou `null`): entram os ligados ao tipo de OS e à categoria ([Formulários](#módulos-de-operação-2026-11)),
    como obrigatórios ou opcionais pelo `default_required` de cada modelo, sem autor no histórico e com o motivo.
    `forms_left_out` é ignorado.
  - Com `forms` (uma lista, mesmo vazia): ela, na ordem, com quem abriu como autor (os da lista que são ligados ficam com
    `auto_attached`: saem sozinhos se o tipo ou a categoria mudarem antes da visita). Em `forms_left_out` a Nova OS manda
    todos os formulários que o analista tirou (desmarcou ou pôs e tirou), até 20, sem filtrar pelos vínculos que a tela
    conhece. A API considera só os ligados ao tipo de OS ou à categoria e ignora o resto (o não ligado, o inativo, o id
    desconhecido e o que também está em `forms`): esses ligados vão para `created.data.forms_left_out` e não entram
    sozinhos depois. Os ligados que não vieram em nenhuma das duas listas (a tela não conhecia o vínculo) entram depois
    da lista como automáticos (`auto_attached`), pelo `default_required`, sem autor e com o motivo.
  - `forms` sem `forms_left_out` (ou com `null`, a Nova OS anterior a ele): todos os ligados fora da lista ficam de fora e
    vão para `created.data.forms_left_out`.
  - O `PATCH /tickets/{id}` não tem os dois campos.
  - 422 "Formulário repetido na lista", "Modelo de formulário não encontrado" ou "Modelo de formulário inativo: {nome}"
    antes de gravar: a OS recusada não gasta número. O portal não usa (a solicitação nasce sem tipo e sem categoria).
  - Na web, a Nova OS manda as duas listas sempre que tem os modelos, mesmo sem a lista de categorias (sem os modelos, vai
    sem elas). O `template_id` enviado que não volta em `TicketDetail.forms` (API anterior à lista na abertura) aparece
    no resumo da OS criada como "Formulários que não entraram: …".
- `GET /tickets/{id}` → `TicketDetail`
- `PATCH /tickets/{id}` `TicketUpdate` → `TicketDetail`. Efeitos da troca do tipo de OS (`service_type_id`):
  - a categoria acompanha: vazia, ou a padrão do tipo anterior, passa a ser a padrão do novo (`null` se ele não tem). A
    escolhida à mão fica, `category_id` no mesmo corpo vence e tirar o tipo não mexe na categoria;
  - antes da visita (`new`, `triage`, `assigned`, `scheduled` ou `en_route`, sem chegada), trocar o tipo ou a categoria
    reconcilia os formulários: entram os ligados que faltam, menos os que uma pessoa tirou da OS (`form_removed` com autor)
    ou deixou de fora na abertura; saem só os que entraram sozinhos (`auto_attached`), não casam mais e ninguém começou
    (pendente, sem resposta e sem foto), com `note` "Saiu com a troca do tipo de OS" (ou "da categoria", ou "do tipo de OS
    e da categoria"). Posto à mão, respondido ou de modelo desativado nunca sai (só uma pessoa tira). A exigência de
    assinatura acompanha e entra no `changes` do `updated`; o `ticket.updated` leva `"forms"` em `fields` quando algum
    formulário entrou ou saiu. Depois da chegada, em OS pausada, reaberta, concluída ou cancelada, nada muda sozinho.
- `POST /tickets/{id}/assign` `{assignee_id|null, team_id?, note?, expected_version?}` → `TicketDetail`. Desde
  01/12/2026, com a OS resolvida ou fechada, trocar o técnico é corrigir quem atendeu: o novo responsável só precisa ser
  da equipe (técnico de qualquer situação e acesso, ou da gestão), o evento `assigned` leva `data.correction: true` e
  ninguém recebe push; a atividade concluída passa para ele. Com a OS aberta ou cancelada, como antes (o técnico sem
  acesso ao app ou fora de Ativo é recusado). O mesmo vale para `assignee_id` no `PATCH`.
- `POST /tickets/{id}/take` → `TicketDetail` (atribui ao usuário logado); se a OS não tem analista responsável, ele passa a ser
- `POST /tickets/{id}/claim` → `TicketDetail` (puxa para a fila do usuário logado: vira o `owner`; o técnico não muda)
- `POST /tickets/{id}/transition` `{to_status, note?, resolution_notes?, scheduled_start?, scheduled_end?, latitude?, longitude?, expected_version?}` → `TicketDetail`
- `GET /tickets/{id}/comments` → `CommentOut[]` · `POST` `{body, is_internal}` → `CommentOut`
- `GET /tickets/{id}/events` → `EventOut[]` (histórico, mais recente primeiro)
- `GET /tickets/{id}/activities` (gestão, desde 01/12/2026) → `TicketActivityOut[]`: as atividades (visitas) da OS, em
  ordem de `seq`; ver [Atividades da OS](#atividades-da-os-2026-12-01)
- `GET /tickets/{id}/worklogs` → `WorklogOut[]` · `POST` `{description, started_at, ended_at?|minutes?, latitude?, longitude?}`
- `GET /tickets/{id}/attachments` → `AttachmentOut[]` · `POST` multipart `file` + `kind` (`file|photo|signature`)
  - O comprovante de um custo extra (`receipt_attachment_id`) é custo: a gestão sem Custos extras não o recebe na
    lista, e `PATCH|DELETE /attachments/{id}` dele respondem 404, como se não existisse.
  - `DELETE /attachments/{id}`: assinatura não sai (nem a de um atendimento anterior, 422); comprovante de custo
    reembolsado também não (422 "Comprovante de custo já reembolsado: volte o custo para Aprovado antes de
    excluir"); nos outros custos, o custo fica sem comprovante (`receipt_attachment_id: null`).
- `GET /attachments/{id}/download?token=` → arquivo (o `download_url` da listagem já vem assinado, expira em 15 min)

`TicketListItem = {id, number, code:"OS-000123", title, status, priority, type, source, category:{id,name,full_name}|null, customer:{id,name}|null, location:{id,name,code,document,address_line,city,state,latitude,longitude,contact_name,contact_phone}|null, assignee:{id,name,email,role}|null, team:{id,name}|null, requester_name, scheduled_start, scheduled_end, response_due_at, resolution_due_at, first_response_at, resolved_at, sla_paused_at, resolution_sla_met_at, sla_paused_seconds, created_at, updated_at, version, sla_status, tags:[{name,color}], service_type:{id,name,estimated_minutes}|null, description}`
(na lista, `description` é o começo do escopo, até 300 caracteres; `service_type` vem preenchido em `GET /tickets` e
pode vir null em outras listas; `resolution_sla_met_at`: o prazo de solução encerrado antes da conclusão, na OS
migrada em que o Field Control deu o prazo como cumprido; o relógio de solução para aí, ver `docs/STATUS_E_SLA.md`;
`work_started_at`: a entrada na loja da visita em curso, só em `in_progress`, null fora dela; o tempo na loja das
listas conta daí, e não da 1ª chegada, `arrived_at`)

`TicketDetail = TicketListItem + {description, impact, urgency, asset:{id,name,asset_type,brand,model,serial_number,asset_tag,ip_address}|null, requester:UserRef|null, requester_contact, service_address, service_type:{id,name,estimated_minutes}|null, estimated_minutes, work_seconds, work_started_at, actual_minutes, created_by:UserRef|null, closed_at, cancelled_at, reopen_count, resolution_notes, open_offers, next_offer_expires_at, accepted_offer, allowed_transitions:[status], can_edit, can_assign}`
(`open_offers`: ofertas da OS esperando o técnico responder, pendentes e no prazo; toda a gestão recebe o número,
e o técnico recebe 0. `next_offer_expires_at`: o menor `expires_at` entre essas ofertas, null se nenhuma tem prazo;
sem valor, para toda a gestão; o técnico recebe null. Sem rotina de vencimento, a web relê a OS nesse horário.
`accepted_offer`: `{accepted_at, scope_read_at|null}` da oferta aceita pelo responsável atual (a mais recente, se ele
aceitou mais de uma vez; a mesma consulta do `open_offers`), sem valor, para toda a gestão; null sem ela, e o técnico
recebe null. Ver [Ofertas de OS](#ofertas-de-os-2026-11-18).)

**Desde 01/12/2026** ([integração no formato do Field Control](#integração-no-formato-do-field-control-2026-12-01)):
- `TicketCreate` e `TicketUpdate` ganham `deadline_at: "AAAA-MM-DD" | null`, o **"Prazo"** da OS (uma data, separada dos
  prazos de resposta e solução do SLA). No `POST /tickets`, opcional (sem ele, a OS nasce sem prazo); no `PATCH`,
  omitido mantém e `null` apaga, como os outros campos, e a troca entra no `changes` do evento `updated`
  (`{"deadline_at": ["2026-12-20", "2026-12-24"]}`). Data inválida: 422 com o rótulo "Prazo".
- `TicketDetail` ganha `deadline_at`, `external_id` (o id externo da integração, até 100, único quando preenchido),
  `latitude` e `longitude` (as coordenadas que vieram na OS; as do local continuam no local),
  `service_agreement: {id, name} | null` (acordo de atendimento), `task_type: {id, name} | null` (tipo de atividade) e
  `request_ticket: {id, code} | null` (a solicitação do portal vinculada pela integração; nada muda nela). O técnico
  recebe `null` em `deadline_at`, `external_id`, `service_agreement` e `request_ticket` (as coordenadas e o tipo de
  atividade vêm).
- `source` ganha o valor `integration` (rótulo "Integração" no `/meta`): a OS aberta pela integração.
- Nada mais muda no `POST /tickets` nem no `PATCH /tickets/{id}`.

`CommentOut = {id, ticket_id, author:UserRef|null, body, is_internal, created_at}`
`EventOut = {id, ticket_id, actor:UserRef|null, event_type, from_value, to_value, note, data, created_at}` — `event_type` ∈ `created, updated, status_changed, assigned, comment_added, worklog_added, attachment_added`
`WorklogOut = {id, ticket_id, user:UserRef|null, description, started_at, ended_at, minutes, latitude, longitude, created_at}`
`AttachmentOut = {id, ticket_id, filename, content_type, size_bytes, kind, uploaded_by, created_at, download_url}`

**Concorrência:** toda OS tem `version`. Envie `expected_version` em PATCH/assign/transition;
se outra pessoa (web ou app) alterou antes, a API responde **409** e o cliente recarrega.

### Motivos de violação de SLA
O "Motivo da violação" do Field Control: um campo por relógio, escolhido de um cadastro. Assim o motivo vira estatística em vez de texto solto.

- `GET /violation-reasons?active=` → `[{id, name, description, applies_to, responsibility, is_active}]`.
  - `applies_to` ∈ `response`, `resolution`, `both`.
  - `responsibility` ∈ `internal`, `customer`, `third_party`, `technician` (o técnico; nos motivos de visita
    improdutiva é o que pesa no elo dele, ver [Elo dos técnicos](#elo-dos-técnicos-2026-11-18)). O
    `by_responsibility` do relatório traz as quatro chaves.
  - `POST` e `PATCH /violation-reasons/{id}`: supervisor e admin.
- Na OS:
  - os campos `response_violation_reason`, `resolution_violation_reason` (`{id, name, responsibility}`) e `violation_note`;
  - os calculados `response_breached`, `resolution_breached` e `violation_reason_pending` (resolvida ou fechada com prazo violado e sem o motivo correspondente).
- Para informar o motivo:
  - ao resolver: `POST /tickets/{id}/transition` com `response_violation_reason_id`, `resolution_violation_reason_id` e `violation_note`. O motivo precisa valer para aquele relógio; se não valer, a resposta é 422;
  - depois, inclusive com a OS fechada: `PATCH /tickets/{id}/violation` (analista ou supervisor; técnico só nas OS dele ou do grupo).
- O técnico pode resolver sem informar o motivo. A OS fica pendente, e `GET /tickets?violation_pending=true` lista as que faltam justificar.
- `GET /reports/sla-violations?days=30` → `{period_days, tickets_total, response, resolution, by_responsibility, pending_justification}`. A janela começa à 0h (fuso da operação) do dia de `days` atrás, o mesmo corte de `created_from` na lista de OS. Cada relógio vem como `{breached, justified, by_reason:[{reason_id, name, responsibility, count}]}`.

### Atividades do dia
Tela própria da operação, como no Field Control (aquela em que, segundo o levantamento, quem opera passa o dia).

- `GET /activities/day?date=YYYY-MM-DD&team_id=&assignee_id=` → `DayActivities {date, timezone, is_today, summary, activities[]}`. Sem `date`, usa o dia de hoje no fuso `TIMEZONE`. `date` fora de 2000–2100 → 422 "Escolha uma data entre 2000 e 2100" (o mesmo período de `/reports/daily`, `/my-queue` e `/tracking/history`).
  - Entram no dia: as OS agendadas para ele; as que tiveram deslocamento, atendimento ou conclusão nele (pelo histórico); e, se for hoje, as que estão em campo agora (há até 12 h, a regra de `services/field.py`).
  - `Activity = {ticket: TicketListItem, state, scheduled_start, scheduled_end, started_at, arrived_at, finished_at, start_delay_minutes, start_has_gps, service_type_name, estimated_minutes, actual_minutes}`: o previsto e o realizado na mesma linha.
  - `state` ∈ `scheduled` (agendada), `late` (30 min ou mais depois do horário, sem saída nem início: a tolerância do "Atrasada" da Minha fila e da Início), `en_route`, `in_progress`, `on_hold`, `rescheduled` (teve atividade no dia e foi remarcada), `done` (concluída no dia), `pending` (voltou para a fila; também a visita do dia que deu improdutiva no horário ou depois).
  - `summary` traz a contagem por `state` e `unassigned`. Hoje, `stuck_in_field` conta as OS a caminho ou em atendimento há mais de 12 h (dado parado): ficam fora da lista e dos outros números.
  - Ordem: pela hora de atuação, a manhã primeiro (a agendada ou, sem agenda, a de início; sem hora no fim),
    e só depois pelo técnico. A tela agrupa por técnico na ordem em que aparecem: quem começa mais cedo
    fica em cima e, dentro do bloco, as OS seguem o relógio.

### Dashboard
- `GET /dashboard/summary` → `{by_status:{status:n}, by_priority:{priority:n}, open_total, unassigned, sla_breached, sla_at_risk, created_today, resolved_today, avg_resolution_minutes_30d, sla_compliance_30d, by_assignee:[{user_id,name,open,in_progress,breached}]}`
  - `sla_compliance_30d`: das resolvidas em 30 dias com prazo de solução (sem as canceladas), a % em que o relógio de solução parou até o prazo (a conclusão ou, antes dela, `resolution_sla_met_at`).
  - `by_assignee[].in_progress`: em campo agora, há até 12 h (a parada há mais tempo não conta).

### Sincronização mobile
Ver `docs/MOBILE_SYNC.md`.
- `GET /sync/pull?since=<iso>` → `{server_time, tickets:TicketDetail[], comments, worklogs, revoked_ticket_ids}`
- `POST /sync/push` `{operations:[{client_op_id, type:"transition"|"comment"|"worklog"|"update"|"form_answers"|"unproductive"|"part_request", ticket_id, payload, client_timestamp?}]}` → `{server_time, results:[{client_op_id, status:"applied"|"duplicate"|"rejected"|"conflict", error?, ticket?}]}`
  - Desde 01/12/2026, uma operação do lote que bate num impasse com outra gravação (40P01 ou 40001) derruba o lote
    inteiro: 503 `{"detail": "Outra gravação ao mesmo tempo. Tente de novo"}` e nada do lote fica gravado; o app reenvia
    o lote inteiro (ver [Atividades da OS](#atividades-da-os-2026-12-01), **Montagem e ganchos**). Antes a operação
    voltava `rejected`.
- `POST /devices` `{platform:"ios"|"android"|"web", token, app_version?}` → `200 {push:"live"|"simulated"}` (`live`: o provedor entrega push a essa plataforma e o app não repete o aviso com notificação própria; hoje sempre `simulated`, o push ainda não está ligado) · `DELETE /devices/{token}` → 204 (404 para token de outro usuário)

### Rastreamento do técnico (jornada e GPS)
Coleta só durante a jornada e só depois do aceite do termo (LGPD). Posições fora de uma jornada aberta
(tolerância de 2 min no relógio do aparelho) ou no futuro são descartadas; o mesmo `(técnico, recorded_at)`
não duplica (reenvio seguro do lote). Histórico apagado após `TRACKING_RETENTION_DAYS` (90).
- Técnico: `POST /tracking/consent` (204, grava `location_consent_at`) · `GET /tracking/shift` → `{shift|null}` ·
  `POST /tracking/shift/start {latitude?, longitude?}` (409 sem o aceite; idempotente) · `POST /tracking/shift/end` ·
  `POST /tracking/pings {pings:[{recorded_at, latitude, longitude, accuracy_m?, speed_mps?, heading?, battery_pct?, is_mock}]}` (1–500) → `{accepted, discarded}`
- Gestão: `GET /tracking/live?team_id=` → técnicos com `state` (`offline|no_signal|available|en_route|in_progress`),
  `on_shift`, `last_position` (null fora da jornada), `current_ticket` (com o local e coordenadas) e `open_tickets`.
  `current_ticket` e o estado `en_route|in_progress` só contam a OS em campo há até 12 h (a regra única de
  `services/field.py`): a parada há mais tempo não vira a OS atual (a Início a mostra como alerta).
  `no_signal` = em jornada sem posição há mais de 5 min. `GET /tracking/history?user_id=&date=` → pontos do dia e
  as mudanças de status que o técnico fez, com o GPS de cada uma (`date` fora de 2000–2100: 422).
  `GET /tracking/distances?location_id=&team_id=` → `{place, technicians: [{id, name, phone, live, live_at, home,
  live_to_place, home_to_place, live_to_home, operational_status, operational_reason}]}`: a posição de agora e a casa
  de cada técnico e, com a loja, as distâncias até ela ("Medir técnicos"). O rótulo da casa junta rua, número e
  complemento ("Casa · Rua das Flores, 10 - Casa 2, Bairro Exemplo, Cidade Exemplo-SP"; `map_distances.street_text`).
- Situação na operação no mapa (cadastro V2): `/tracking/live` e `/tracking/distances` trazem `operational_status`
  (padrão `active`) e `operational_reason` (só fora de Ativo). Inativo e Bloqueado continuam nas respostas (as
  distâncias seguem só pela distância); a web mostra o selo com o motivo no título, manda quem não está Ativo para o
  fim na ordem por loja e mostra o Inativo ou Bloqueado em jornada e sem OS em campo como "Em jornada", em cinza, fora
  da contagem e do filtro "Disponível" (ele não recebe OS).
- As transições de status aceitam `latitude`/`longitude` (check-in); o app deve mandar em deslocamento, atendimento e resolução.

### Calendário e conflito de horário (gestão)
- `GET /calendar?start=&end=&assignee_id=&assignee_id=&unassigned=&team_id=&customer_id=&location_id=&city=&status=` (até 62 dias)
  → `[{id, code, title, status, priority, start, end, end_is_estimated, assignee, team, customer, location{id,name,city}, service_type, conflict_with:[id]}]`.
  Sem fim, a visita dura a estimativa da OS (ou 1 h).
- `GET /calendar/conflicts?assignee_id=&start=&end=&estimated_minutes=&exclude_id=` → `[ConflictItem]` (prévia antes de salvar).
- Abrir, editar horário, atribuir e reagendar (transição com `scheduled_start`) feitos pela gestão respondem
  **409** `{detail, code: "SCHEDULE_CONFLICT", conflicts: [{id, code, title, customer, location, start, end}]}` quando o
  responsável já tem OS ativa sobreposta. Reenviar com `allow_conflict: true` confirma. A ação do técnico (sync offline) não é barrada.

### Homologação de técnicos
Público (sem login, pelo link): `GET /public/onboarding/catalog` (áreas de atuação e, desde 26/11/2026, `skills`, os
ativos dos catálogos de Configurações › Técnicos com `key` = id; disponibilidade, níveis, veículos, versão do aviso de
privacidade; `skill_suggestions`, os nomes das aptidões, ficam só para o app e a ficha de antes) ·
`GET /public/onboarding/{token}` → `{valid, expires_at}` ·
`POST /public/onboarding/{token}` (ficha + `password` + `privacy_consent: true` + `photo` em data URL) →
`{protocol, email_verification, upload_token, upload_expires_at}` (desde 25/11/2026, a ficha traz também telefone
secundário, RG, o endereço em partes, mini biografia, empresa e veículo, e o link de validação do e-mail vai para a
fila: ver [Cadastro V2](#cadastro-v2-2026-11-25); desde 26/11/2026, as áreas e as aptidões vêm do catálogo e o
`upload_token`, de 2 h, envia os arquivos depois, por `POST /public/onboarding-documents`: ver
[Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26));
410 se o link expirou, foi cancelado ou já usado; 422 com CPF/UF/e-mail inválido ou e-mail ou CPF já cadastrado. E-mail de
domínio da empresa (`ENTRA_ALLOWED_DOMAINS`, o domínio exato): 422 "Use um e-mail que não seja da empresa", antes da
checagem de e-mail já usado, e o link não é gasto. Cada código de `availability` tem até 32 caracteres (os de hoje têm
até 16): maior, 422 "No máximo 32 caracteres", sem o valor na resposta, e o link não é gasto; o código desconhecido
dentro do limite continua na mensagem ("Disponibilidade desconhecida: …"). Desde 26/11/2026, cada área
(`service_areas`, 0 a 20) é o id do catálogo ou o código antigo, até 40 caracteres; desconhecida ou desativada, 422
`AREA_NOT_FOUND` (saiu o "Área desconhecida: …").
Gestão: `GET|POST /onboarding/invites` (`{label?, reusable, days_valid}`; o `token` só aparece na criação) ·
`DELETE /onboarding/invites/{id}` · `GET /onboarding/applications?status=` · `GET /onboarding/applications/pending-count` ·
`GET /onboarding/applications/{id}` (com `photo_url` assinado; desde 25/11/2026, também `has_password`, `reviews`,
`reopened_by` e `purge_at`; desde 26/11/2026, `areas`, as aptidões com `skill_id` e `documents`, e a lista também traz
`areas`) · `POST .../{id}/approve` (num passo, corpo opcional `{team_id?, job_title?, note?}`; a web
manda `{}`) → `ApplicationApproved {technician: UserOut, welcome: EmailQueued, password_link}` (o técnico entra com o
e-mail e a senha da ficha e com tudo o que ela coletou, o perfil técnico já vem com a disponibilidade, o transporte e
as aptidões da ficha, ver [Perfil técnico](#perfil-técnico-2026-11-19), e, desde 26/11/2026, com as áreas de atuação e
os arquivos da ficha; a boas-vindas vai para a fila; sem senha na
ficha, ela leva o link de criar a senha só com o e-mail validado, `password_link`) ·
`POST .../{id}/reject {reason}` · `POST .../{id}/reopen {reason}` (a reprovada volta para análise) ·
`POST .../{id}/email-verification` (reenvia a validação do e-mail da ficha). As regras de 25/11/2026 estão em
[Cadastro V2](#cadastro-v2-2026-11-25).

### Técnicos (gestão do acesso)
Analistas e gestores, e só sobre usuários técnicos: `GET /technicians?q=&team_id=&active=&state=&city=&tool_id=&day=&period=`
(com jornada, OS abertas, foto, as áreas de atuação, do cadastro desde 25/11/2026 (antes, da ficha aprovada; desde
26/11/2026, `area_ids`, os ids do catálogo, no lugar de `service_areas`), o resumo do perfil técnico e, desde
26/11/2026, a certificação vencendo e a média das avaliações; a web pede só `q` e `limit=5000` e filtra na tela; `q`
busca por palavras em nome, e-mail e telefone; `on_shift` é a jornada aberta e dentro do limite de 14 h, a mesma
regra do mapa: a esquecida aberta não fica "em jornada"; `tool_id`, `day` e `period` filtram pelo perfil técnico, ver
[Perfil técnico](#perfil-técnico-2026-11-19); paginada por `limit`, 1 a 5000, padrão 2000, e `offset`, com o total
do filtro no cabeçalho `X-Total-Count`) · `POST /technicians` →
`{technician, temporary_password}` · `PATCH /technicians/{id}` (nome, e-mail, telefone, grupo, cargo, `is_active`;
desativar encerra as sessões, fecha as ofertas de OS em aberto dele e invalida os links de nova senha; e a ficha
completa: endereço, jornada e serviços, ver "Fichas completas"; desde 25/11/2026, também CPF, RG, nascimento, telefone
secundário, mini biografia, número, complemento e empresa, e trocar o e-mail troca o login na hora e manda a
validação, ver [Cadastro V2](#cadastro-v2-2026-11-25); desde 26/11/2026, também o perfil profissional, com as regras
do app e o carimbo `central`, ver [Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26)) ·
`POST /technicians/{id}/reset-password` → `{technician, temporary_password}` (encerra as sessões e invalida os links
de nova senha) ·
`POST|DELETE /technicians/{id}/photo` (JPG/PNG/WebP até 2 MB, tipo conferido pelo conteúdo; a anterior sai do disco
quando ninguém mais usa; o DELETE tira também a foto do Field Control) ·
`POST /technicians/import?dry_run=true|false` (CSV/XLSX: nome, email, telefone, grupo, cargo) →
`{rows:[{line, action: create|update|error, errors}], created, updated, errors, credentials}` (senhas provisórias só na gravação).
Um técnico e o histórico do cadastro (em páginas, pelo `before`; desde 25/11/2026, `field` filtra um campo)
(`GET /technicians/{id}`, `GET /technicians/{id}/changes`): ver
[Meu cadastro do técnico](#meu-cadastro-do-técnico-2026-11-18). A remoção da chave PIX (`DELETE /technicians/{id}/pix`)
saiu em 25/11/2026: as formas de recebimento ficam em `GET`/`DELETE /technicians/{id}/payout-methods` (Pagamentos).
Também desde 25/11/2026: a situação na operação (`POST /technicians/{id}/operational-status`), os e-mails da central
(`POST /technicians/{id}/email-verification` e `/password-reset-link`, `GET /technicians/{id}/emails`) e os campos novos
de `TechnicianOut` (situação, indisponibilidade, e-mail validado ou pendente, formas de recebimento e, só no detalhe, os
dados pessoais, a empresa e o veículo; saíram `has_pix` e `pix_updated_at`): ver [Cadastro V2](#cadastro-v2-2026-11-25).
`TechnicianOut.skills` passou a vir do perfil técnico (`users.skills`, com o "desde"; as da ficha aprovada foram
copiadas na migração), e a lista traz o resumo do perfil técnico; `GET /technicians/{id}` e as outras respostas de
um técnico trazem também o detalhe (ferramentas, formação e a data de cada parte): ver
[Perfil técnico](#perfil-técnico-2026-11-19). `TechnicianOut.level` (o selo do elo) e as rotas
`/technicians/{id}/level` e `/technicians/{id}/stats`: ver [Elo dos técnicos](#elo-dos-técnicos-2026-11-18) e
[Perfil do técnico: estatísticas e histórico](#perfil-do-técnico-estatísticas-e-histórico-2026-11-19). Desde 26/11/2026:
os documentos (`GET|POST /technicians/{id}/documents`, `POST …/{document_id}/replace`, `PATCH`/`DELETE …/{document_id}`),
as avaliações do cliente (`GET /technicians/{id}/ratings`) e os campos `area_ids`, `areas` (só no detalhe),
`certification_due`, `rating_average` e `rating_count` de `TechnicianOut` (sai `service_areas`): ver
[Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26).

### Importação de locais
`POST /locations/import?dry_run=true|false&customer_id=` (CSV/XLSX) → `{rows, created, updated, errors, customers_created}`.
Colunas: cliente, cnpj_cliente, codigo, local, cnpj, endereco, bairro, cidade, uf, cep, latitude, longitude, contato,
telefone, observacoes. Cliente por CNPJ ou nome (criado se não existir, só para quem tem Clientes em Editar; sem
isso, a linha dá erro "Cliente não cadastrado: só quem edita Clientes cadastra cliente novo", na prévia e na
gravação); local por código, CNPJ ou nome (atualiza só o que veio preenchido). CSV em UTF-8 ou Windows-1252,
separado por `;` ou `,`; coordenadas com vírgula decimal.

## Tempo real (WebSocket)

`ws://localhost:8000/api/v1/ws?token=<access_token>`

Servidor envia ao conectar `{"type":"hello","user_id":"..."}` e depois um evento por mudança:

```json
{
  "type": "ticket.status_changed",
  "ticket_id": "uuid",
  "ticket_code": "OS-000042",
  "status": "in_progress",
  "priority": "high",
  "assignee_id": "uuid|null",
  "team_id": "uuid|null",
  "actor_id": "uuid",
  "actor_name": "Carlos Técnico",
  "version": 7,
  "occurred_at": "2026-11-11T19:00:00Z",
  "data": {"from": "assigned", "to": "in_progress"}
}
```

Tipos: `ticket.created`, `ticket.updated`, `ticket.assigned`, `ticket.status_changed`,
`ticket.comment_added`, `ticket.worklog_added`, `ticket.attachment_added`, `ticket.offer` (oferta de OS, só para os
técnicos dela: ver [Ofertas de OS](#ofertas-de-os-2026-11-18)).
Cada usuário só recebe eventos de OS que pode ver (o técnico, só das OS atribuídas a ele, inclusive a que
acabou de sair dele, e o `ticket.offer` das ofertas dele); notas internas não chegam ao solicitante.

Só para a gestão (analistas, supervisores, admin): `technician.location` `{user_id, name, latitude, longitude, recorded_at,
accuracy_m, speed_mps, heading, battery_pct, is_mock}` (o ponto mais novo do lote, inteiro: o que não veio do app vai null),
`technician.shift` `{user_id, name, on_shift}` (esses dois só com o Mapa ao vivo), `onboarding.submitted` `{application_id, name}`
(ficha nova na homologação), `onboarding.updated` `{application_id, name, data: {action}}` (desde 25/11/2026: a ficha
teve o e-mail validado, foi reaberta, aprovada ou reprovada; só com Homologação) e `profile.changed` `{user_id, name,
actor_id, actor_name, occurred_at, data: {fields, via, after_reset?}}` (cadastro do técnico alterado no app, pela
central, pela aprovação da ficha ou pelo link do e-mail, inclusive o perfil técnico e, desde 26/11/2026, os documentos,
os anexos internos, as avaliações do cliente e os favoritos; só com Técnicos ou Pagamentos: ver
[Meu cadastro do técnico](#meu-cadastro-do-técnico-2026-11-18) e [Cadastro V2](#cadastro-v2-2026-11-25)). A avaliação do
cliente na OS (desde 26/11/2026) sai como `ticket.updated` com `data.fields: ["ratings"]`, só para a gestão e sem push.

Só para o técnico (desde 26/11/2026): `me.profile_changed` `{type, occurred_at, data: {}}`, sem dados nem quem fez,
quando a central, a aprovação da ficha ou o link do e-mail muda algo que o app mostra; o app relê `GET /me/profile`. Ver
[Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26).
O cliente pode mandar `{"type":"ping"}` e recebe `{"type":"pong"}`.
Ao receber um evento, recarregue a OS/lista (o evento não carrega o objeto inteiro).

## Duração da OS

- `estimated_minutes`: copiada do tipo de serviço na abertura (ou informada) e gravada na OS. Corrigir o catálogo depois não muda as OS antigas.
- `work_seconds` / `work_started_at`: a API soma o tempo em `in_progress` a cada mudança de status. O técnico não digita nada.
- `actual_minutes`: duração real, calculada na leitura e incluindo o atendimento em andamento.
- Ao agendar (`scheduled`) só com `scheduled_start`, a API preenche `scheduled_end = início + estimated_minutes`.

## Módulos de operação (2026-11)

Todos exigem analista ou gestor, salvo indicação. Valores em R$ chegam como número.

- **Formulários:** `GET|POST /form-templates`, `GET|PUT /form-templates/{id}` (o PUT aceita `base_updated_at`, o `updated_at` de onde a tela partiu: se outra pessoa salvou depois, 409), `GET /form-templates/catalog`.
  Na OS: `GET /tickets/{id}/forms/suggestions` · `POST /tickets/{id}/forms {template_id, required}` ·
  `PATCH|DELETE /tickets/{id}/forms/{form_id}` · `PUT /tickets/{id}/forms/{form_id}/answers {answers, complete}`
  (técnico responsável ou gestão; respostas gravadas mesmo quando a conclusão falha) ·
  `POST|DELETE /tickets/{id}/forms/{form_id}/photos[/{attachment_id}]` (multipart `file` + `field_id`) ·
  `POST /tickets/{id}/signature` (multipart `file`, `signer_name`, `signer_role?`, `latitude?`, `longitude?`).
  `TicketDetail.forms`, `signature_required`, `signer_*`, `signed_at`. Concluir a OS (resolved/closed) devolve 422 sem os
  obrigatórios ou sem a assinatura exigida. Sync offline: operação `form_answers {form_id, answers, complete}`.
  - **Entram sozinhos** (2026-11-18). O modelo ativo entra na OS cujo tipo de OS está em `service_type_ids` ou cuja
    categoria, ou qualquer uma acima dela (até 10 níveis), está em `category_ids`: ligar à categoria-mãe vale para as
    subcategorias, e tipo e categoria somam. Entra como obrigatório ou opcional pelo `default_required` (padrão `true`); o
    obrigatório que pede assinatura liga `signature_required`. Quando: na abertura (sem lista, ou os ligados que a Nova OS
    não trouxe nem desmarcou: ver `forms_left_out` em `POST /tickets`), na troca do tipo ou da categoria antes da visita
    (`PATCH /tickets/{id}`) e com "Levar também às OS que ainda não começaram" no modelo. Os eventos `form_added` desses
    vêm sem autor ("Sistema"), com `note` 'Pelo tipo de OS “{nome}”' ou 'Pela categoria “{nome completo}”' e
    `data {form_id, template_id, required, auto}`; `form_removed` leva `data.template_id` (os antigos, só com `form_id`,
    ganharam o `template_id` na migração `e4b6d8f0a2c3` quando o nome é de um modelo só: a remoção feita por uma pessoa
    antes da subida também não volta sozinha). Modelo desativado não entra mais. As OS que já têm o formulário continuam
    com ele: a troca do tipo ou da categoria antes da visita não o tira, nem salvar o modelo com "Levar também…" (modelo
    inativo não entra nem sai); só uma pessoa tira.
  - `FormTemplate` ganha `category_ids: uuid[]` (as categorias ligadas; id de categoria apagada é ignorado) e
    `default_required`. No POST, omitidos valem `[]` e `true`; no PUT, omitidos (ou `null`) mantêm o que o modelo tem.
  - `POST /form-templates?apply_to_pending=true` e `PUT /form-templates/{id}?apply_to_pending=true`: além do `applied_to`
    (PUT: a versão nova nas cópias que ninguém começou), os vínculos valem nas OS antes da visita: `attached_to` (em
    quantas o formulário entrou: casam e não o têm, menos onde uma pessoa tirou ou deixou de fora na abertura) e
    `detached_from` (de quantas saiu: entrou sozinho, não casa mais e ninguém começou; `note` "O modelo não está mais
    ligado ao tipo nem à categoria desta OS"). O POST devolve só `attached_to`; sem a opção, os três vêm `null`. Cada
    OS alterada ganha o histórico e um `ticket.updated` `{fields: ["forms"]}`. Salvar só os vínculos (ou o padrão de
    obrigatório) não sobe a `version`.
  - `GET /form-templates/{id}/usage` (Formulários, ver) → `{service_types: [{id, name, customer: {id, name}|null, used,
    total}]}`: os tipos de OS ativos em que o modelo está em pelo menos 3 OS e em pelo menos metade das OS do tipo, nos
    últimos 12 meses (OS não canceladas), os 10 mais usados. Serve para ligar os modelos migrados, que chegam sem vínculo.
  - `GET /tickets/{id}/forms/suggestions`: os modelos ativos ligados ao tipo e à categoria da OS (com as de cima) que ainda
    não estão nela.
  - `TicketFormOut` ganha `auto_attached` (entrou sozinho) e `prefill`.
  - **Resposta automática:** `FormField.prefill` (`null`: a pergunta é do técnico) liga a pergunta a um dado da OS que o
    técnico já vê: `location_name`, `location_code`, `customer`, `address` (o endereço do atendimento; sem ele,
    "rua, bairro, cidade-UF" da loja), `city` ("cidade-UF"), `ticket_code` (OS-000123), `technician`, `service_type` e
    `visit_date`. Texto e texto longo aceitam todas; data, só `visit_date` (combinação inválida volta `null`). O modelo
    grava `prefill` só quando preenchido. `GET /form-templates/catalog` traz `prefill_sources: [{key, label, types}]`.
    - `visit_date` é o dia local da visita, pela mesma regra ao vivo e na conclusão do formulário (a resposta gravada é
      a que a pergunta mostrava):
      - em atendimento (`in_progress`): `work_started_at`, o início do trecho atual (na volta ao local, o dia da volta);
        na OS do Field Control em atendimento, sem ele, `arrived_at`;
      - resolvida ou fechada: `resolved_at` (sem ele, `closed_at`), também quando a central conclui o formulário depois;
      - sem chegada ainda (`arrived_at` nulo): `scheduled_start`, a visita agendada;
      - nos outros casos (pausada, a caminho depois de uma chegada, reaberta sem nova ida, improdutiva depois da
        chegada): não vem, nem na conclusão. A pergunta opcional fica sem resposta e a obrigatória precisa ser digitada.
    - No POST do modelo, a pergunta sem a chave `prefill` é do técnico. No `PUT /form-templates/{id}`, a pergunta enviada
      sem a chave mantém a fonte gravada na pergunta de mesmo `id` (se o tipo ainda aceitar a fonte), sem subir a versão
      por isso; `prefill: null` explícito limpa. O construtor da web sempre manda a chave (uma aba aberta antes da
      resposta automática não apaga a fonte).
  - `TicketFormOut.prefill` = `{campo: valor}` das perguntas com fonte e ainda sem resposta (valor vazio não entra), ao
    vivo enquanto o formulário não está concluído (vem em `TicketDetail.forms`, no sync e nas rotas do formulário). A
    conclusão grava nas respostas, antes de conferir os obrigatórios, o mesmo valor que a pergunta mostrava, sem consulta
    a mais (sem data da visita, a pergunta de data fica sem resposta; se for obrigatória, a conclusão volta 422 "Falta
    preencher: …"); depois disso, trocar o técnico ou remarcar não muda nada e `prefill` vem `{}`. O técnico pode
    corrigir: o app trata `{...prefill, ...answers}` como a resposta do servidor e manda tudo ao salvar.
- **Custos extras:** `GET|POST /tickets/{id}/expenses` (técnico só lê; solicitante recebe vazio) · `PATCH|DELETE /expenses/{id}` ·
  `GET /expenses?start&end&technician_id&status&customer_id` (relatório) · `POST /expenses/mark-paid {ids}` → `{updated}`
  (marca como reembolsados só os aprovados; os demais ids são ignorados, sem erro, e não entram em `updated`) ·
  `GET|PUT /settings/expenses {km_rate}` (PUT: supervisor/admin). `TicketDetail.expenses`. Lançar um custo inclui na OS as
  etiquetas `on_extra_cost` que ela ainda não tem (ex.: "Custo Extra"; ver "Etiquetas automáticas"). No `POST`,
  `technician_id` (a quem reembolsar): sem o campo, o técnico responsável pela OS; `null`, custo da empresa (não entra
  no reembolso de ninguém).
- **Visita improdutiva:** `GET|POST|PATCH /unproductive-reasons` · `POST /tickets/{id}/unproductive {reason_id, note?, latitude?, longitude?, expected_version?}`
  (técnico responsável ou gestão) → a OS volta para `assigned` sem agenda; `unproductive_count`. Sync: operação `unproductive`.
- **Orçamentos:** `GET|POST /quote-items` e `PUT /quote-items/{id}` (catálogo, com `kind`) · `GET|POST /tickets/{id}/quotes` ·
  `PUT /quotes/{id}` · `POST /quotes/{id}/send` · `POST /quotes/{id}/link/rotate` → `{token, path, url}` ·
  `POST /quotes/{id}/cancel` · `GET /quotes?status&start&end`.
  - Itens: `{description, quantity, unit (medida), unit_price, catalog_item_id?, kind}` com `kind` = `product` (padrão),
    `service` ou `expense`. `QuoteOut.totals_by_kind {product, service, expense}` soma os itens por tipo.
  - **Link do cliente persistente:** `QuoteOut.link {token, path: "/orcamento/{token}", url}` existe a partir do primeiro envio
    (só a gestão vê) e pode ser copiado a qualquer momento. Token `<id>.<HMAC>` (só o id fica no banco). Reenviar e editar
    mantêm o mesmo link; editar volta o orçamento a rascunho (o cliente vê o conteúdo atual "em revisão" e responde depois do
    novo envio). Só `link/rotate` (troca; o anterior para de abrir) e `cancel` (tira do ar) mudam o link. Links antigos (só
    hash, enviados antes desta versão) seguem abrindo até a troca. `send` ainda devolve `token` (= `link.token`).
  - Público (sem login): `GET /public/quotes/{token}` → `PublicQuote` com, além do que já havia, `company` (dados da empresa),
    `customer_info {name, document, email, phone}`, `address {line, district, city, state, zip_code, full}` (endereço do
    atendimento da OS ou o do local), `ticket_number`, `issued_at`, `totals_by_kind`, `approver_registration`,
    `client_comment` e `signature_url` (absoluta, 24 h, só aprovado). `status` pode ser `draft` (em revisão: abre, não aceita
    resposta).
  - `POST /public/quotes/{token}/approve {name, registration? (matrícula), comment?, signature (data URL), accept: true}`
    (`document`/`role` seguem aceitos) · `POST /public/quotes/{token}/reject {name?, reason, comment?}`. 410 para link
    inexistente, trocado ou cancelado; 409 com o motivo quando não aceita resposta (respondido, vencido ou em revisão).
    Evento WS `quote.decided` (gestão).
- **Dados da empresa:** `GET /settings/company` (gestão) · `PUT /settings/company` (supervisor/admin)
  `{name, document?, email?, phone?, address?, website?}`. Vão no cabeçalho do orçamento e do relatório do cliente
  (`PublicQuote.company`, `PublicReport.company`; `PublicReport.company_name` = nome do cadastro).
- **Projetos:** `GET|POST /projects`, `GET|PUT /projects/{id}` (com `stats` e `margin`). OS: `project_id` em criar/editar (gestão)
  e filtro `GET /tickets?project_id=`; `TicketListItem.project`.
- **Assistência externa:** `GET /repairs?status&customer_id&q&open_only` · `GET /repairs/summary` · `POST /repairs` ·
  `GET|PUT /repairs/{id}` · `POST /repairs/{id}/status {to_status, note?, vendor_quote_value?, expected_return_date?}` ·
  `POST /repairs/{id}/photos`. Etapas: withdrawn → received → sent_to_vendor → vendor_quote → in_repair → ready_at_vendor →
  back_in_stock → delivered (e unrepairable/cancelled). No `PUT`, `vendor_quote_value` e `expected_return_date` (que a
  etapa também grava) só mudam quando vêm no corpo; os outros campos são o cadastro inteiro.
- **Relatórios:** `GET /reports/daily?date=` (sem data: o dia anterior, já fechado) · `GET /reports/monthly?month=AAAA-MM`.
- **Sugestão de técnicos:** `GET /tickets/{id}/technician-suggestions` · `GET /technicians/suggest?city&state&latitude&longitude`
  → `[{id, name, home_city, home_state, open_tickets, on_shift, distance_km, score, reasons[]}]`.
- **Textos do WhatsApp:** `GET /tickets/{id}/messages` → `[{key, name, text, suggested}]` já preenchidos com os dados da OS ·
  `GET /message-templates` → `{templates: [{key, name, body}], variables: [{key, description}]}` ·
  `PUT /message-templates {templates}` · `POST /message-templates/reset`. Variáveis desconhecidas ficam como estão;
  `{chegada_prevista}` usa a última posição do técnico na jornada (até 30 min) e cai para o horário agendado.
  Modelos padrão, para o grupo do cliente e nesta ordem: `agendamento` "Atividade confirmada", `deslocamento` "Técnico em
  deslocamento", `chegada` "Técnico chegou", `atraso` "Atraso na chegada", `fechamento` "Atividade encerrada" (termina com
  "Relatório do atendimento: {link_relatorio}"; o técnico vai numa linha própria, "Técnico: {tecnico}.") e `improdutiva`
  "Visita improdutiva". Modelos já gravados pela gestão ficam como estão. `suggested` marca no máximo um texto, o da
  situação da OS: em deslocamento → `deslocamento` (`atraso` quando a chegada já está atrasada; sem esse modelo, o de
  deslocamento); em atendimento → `chegada`; resolvida ou fechada → `fechamento`; última visita improdutiva e a OS ainda
  sem agenda → `improdutiva`; antes de sair para o local (nova, em triagem, atribuída, agendada, reaberta) com técnico e
  agenda em dia → `agendamento`; cancelada ou nada que combine → nenhum.
  - Atraso: na primeira ida, o prazo de chegada vencido (`arrival_due_at`). Na revisita (depois da primeira chegada) e na
    OS reaberta esse prazo não vale mais (não muda depois da chegada): conta a visita marcada para esta ida, com a mesma
    tolerância de 30 min. Visita marcada para esta ida = agenda depois da última saída de "Em atendimento" (concluída,
    pausada, improdutiva) e da última reabertura.
  - Agenda em dia (para `agendamento`): do dia de hoje em diante (fuso da operação) e marcada para esta ida. A OS
    reaberta guarda a agenda da visita anterior: sem remarcar, nenhum texto vem marcado.
  - Dado que falta: nos modelos padrão (mesmo gravados pela gestão sem mudar o texto) a frase com `{chegada_prevista}` sem
    previsão ou com `{tecnico}`/`{equipe}` sem técnico sai inteira (ex.: "O técnico X está a caminho de Loja 27." sem
    "Chegada prevista às __:__."). Nos modelos escritos pela gestão a marca (`__:__`, "(técnico a definir)") fica.
  Variáveis novas: `{hora_chegada}` (início do atendimento; antes disso, a hora atual) e `{hora_conclusao}`.
- **Puxar OS do colega:** `GET /tickets?owner_id=` (fila de outro analista) + `POST /tickets/{id}/claim` (vira o responsável; ver abaixo).

## Fila do analista e relatório do cliente

**Analista responsável (`owner`).** Separado de quem executa (`assignee`, técnico em campo ou analista no
remoto): é a fila em que a OS aparece até o fim. `TicketListItem.owner: UserRef | null` (e no detalhe).
Quem abre pela gestão vira o responsável (ou escolha `owner_id` em `POST /tickets`); OS aberta pelo
solicitante fica sem analista. `PATCH /tickets/{id} {owner_id|null}` transfere ou tira da fila (só gestão;
o destino precisa ser analista/supervisor/admin ativo, senão 422 "Escolha um analista ou gestor").
`POST /tickets/{id}/claim` puxa para a minha fila (422 se já é minha ou se a OS não está em aberto).
Assumir (`/take`) ou iniciar uma OS sem analista também coloca na fila de quem assumiu. Cada troca gera o
evento interno `owner_changed` (`data: {from_name, to_name}`, `note` ex.: "Bruno puxou a OS de Carla").

**Minha fila.** `GET /my-queue?user_id=&date=AAAA-MM-DD` (gestão; sem `user_id`, a minha; sem `date`, hoje no
fuso `TIMEZONE`; `date` fora de 2000–2100: 422) → `{user, date, generated_at, counts, items, total, truncated, executing_only}`. Entram as OS
em aberto em que a pessoa é responsável ou executa, mais as resolvidas no dia (`resolved_at` no dia: o
fechamento automático, dias depois, não conta de novo). A lista vai até 500 itens, primeiro as em aberto de
prazo mais apertado; `total` é o tamanho de verdade e `truncated` avisa do corte. Cada item é um
`TicketListItem` com:
- `section`: `in_field` (em deslocamento/atendimento há até 12 h; parada há mais tempo, vai para `attention`)
  → `done` (resolvida no dia) → `attention` (algum motivo `danger`/`warning`) → `today` (agendada no dia) →
  `waiting` (aguardando cliente/fornecedor) → `upcoming` (agendada depois) → `unscheduled`. Os itens vêm nessa
  ordem de tela: attention (pior primeiro, depois prazo), in_field (mais recente), today/upcoming (horário),
  waiting/unscheduled (prazo), done.
- `reasons: [{code, label, tone}]`: `sla_violated` (danger), `sla_at_risk` (warning), `late_start` (danger,
  agendada que passou 30 min do horário sem sair, a tolerância da Início e do prazo de chegada; não vale com
  visita improdutiva no horário ou depois), `no_technician` (warning, sem técnico de campo),
  `inactive_technician` (warning, "Técnico sem acesso: libere ou troque": técnico Ativo e sem acesso ao app,
  `is_active` falso), `technician_inactive` (warning, "Técnico inativo: troque") e `technician_blocked` (danger,
  "Técnico bloqueado: troque"): o técnico responsável fora de Ativo na operação, que fica com a OS até a central trocar
  (sem o `inactive_technician` junto: liberar o acesso não resolve; a mesma regra na contagem de `counts` e de
  `GET /queues`), `unproductive` (warning, improdutiva sem nova agenda, fora de campo; enquanto espera a data
  nova, sem os motivos de chegada), `violation_pending` (info, concluída
  com SLA a justificar), `field_stuck` (danger, "Em campo há 13 h: conclua ou corrija", em dias a partir de
  24 h; dado parado, a regra de `services/field.py`) e as regras de campo (ver abaixo): `arrival_late`,
  `arrival_at_risk`, `onsite_over`, `onsite_warning`, `checkin_far` (warning, check-in a mais de 1 km da
  loja) e `part_request`. Uma OS em campo continua em `in_field`, mas com os motivos; com `field_stuck`, os
  relógios da visita (`arrival_*` e `onsite_*`) saem.
- `counts`: só as OS de que a pessoa é a responsável, sem o limite da lista (a mesma conta da linha dela em
  `GET /queues`): `open` (em aberto), `attention` (seção "atenção" mais as em campo com motivo
  `danger`/`warning`), `today` (em aberto agendadas para o dia), `in_field` (em campo há até 12 h), `done`
  (resolvidas no dia) e `waiting`, `upcoming` e `unscheduled` (o tamanho dessas seções).
- `executing_only`: em aberto em que a pessoa só executa (o responsável é outro ou ninguém): estão na lista,
  fora de `counts`.

`GET /queues` (gestão) → `{queues: [{user, role, open, attention, today, in_field}], unowned, scope, total}`: a
fila de cada analista/gestor ativo e as OS sem analista, com a mesma conta de `counts` da Minha fila
(`services/queues.queue_counts`). `attention` conta a seção "atenção" e também as OS em campo com motivo
`danger`/`warning` (ex.: passou do tempo na loja); a parada em campo há mais de 12 h conta em `attention`, não
em `in_field`.

**Relatório para o cliente.** Como no Field Control, toda OS tem o link público do relatório desde a
abertura (as OS antigas ganharam o link na migração `d5f1a7c3e9b2`). Antes de concluir, a página mostra o
andamento (agendada, técnico a caminho, em atendimento, reaberta); concluída, o resumo do atendimento,
que o cliente pode salvar em PDF. O token é `<id>.<assinatura HMAC>`: só o id fica no banco, então o
link pode ser copiado de novo a qualquer momento e trocado quando preciso.
- `TicketDetail.report_link` (a gestão sempre; o técnico responsável só com a OS concluída, para enviar
  pelo app): `{token, path: "/relatorio/<token>", url, created_at, views, last_viewed_at}` ou `null`
  (link desativado).
- `POST /tickets/{id}/report-link` (a gestão em qualquer status, e cria um link novo se o anterior foi desativado;
  o técnico responsável só com a OS concluída, senão 422 "Disponível quando a OS for concluída", e só pega o link
  que existe: desativado pela central, 422 "O link do relatório foi desativado pela central. Fale com a central no grupo."; outro técnico, 403) ·
  `POST /tickets/{id}/report-link/rotate` (gestão; novo link, o anterior para de funcionar) ·
  `DELETE /tickets/{id}/report-link` (gestão; 204). Nenhum dos três muda a `version` da OS. O link nasce na
  abertura e na conclusão (`resolved`) quando não há um; o fechamento (inclusive o automático) não recria o link
  desativado.
- Na web, o botão "Link do relatório da atividade" (rodapé da OS) compartilha por e-mail, WhatsApp, copia
  o link, abre o relatório, baixa o PDF e gerencia o link (trocar ou desativar).
- Público, sem login: `GET /public/reports/{token}` → `PublicReport {code, title, description, status,
  status_label, company_name, company {name, document, email, phone, address, website}, customer {name, document}, location {name, code, address, city, state},
  service_address, requester_name, service_type, technician {name}, opened_at, scheduled_start,
  scheduled_end, en_route_at, arrived_at, finished_at, closed_at, on_site_minutes, check_in_gps,
  resolution_notes, forms [{name, completed_at, items [{label, type, value, photos [{url, filename}]}]}],
  photos [{url, filename, taken_at}], signature {name, role, signed_at, image_url}, timeline [{at, label}],
  generated_at}`. Respostas formatadas (Sim/Não, dd/mm/aaaa, vírgula decimal); `type: "section"` é título.
  Fotos com URL absoluta assinada (24 h; base `API_PUBLIC_URL` ou o endereço da requisição). 404 "Link
  inválido ou expirado" (token adulterado, trocado ou revogado). Vale em qualquer status: a OS reaberta
  aparece como "reaberta" até ser concluída de novo. `resolution_notes` e `signature` só com a OS concluída
  (como no portal): a nota adiantada pela central numa OS aberta e o resultado anterior de uma OS reaberta não
  saem. Cada visita soma em `views` sem mexer na OS. Nunca inclui acompanhamentos, apontamentos, custos, orçamentos,
  notas internas nem motivos de violação.
- Textos do WhatsApp: variável `{link_relatorio}` (toda OS tem link: antes de concluir, a página mostra o
  andamento), já no texto padrão "Atividade encerrada". Link desativado pela gestão: o texto sai sem a linha do
  link e não cria outro sozinho (um novo sai pelo menu "Link do relatório da atividade"). `{analista}` agora é o
  responsável pela OS.
- Configuração: `COMPANY_NAME` (nome no relatório, padrão "Maxx Field") e `API_PUBLIC_URL` (opcional).

## Regras de campo, horário do técnico e pedido de peça

O que a Maxx Field promete ao varejo, no sistema:
- técnico na loja em até 4h nas capitais;
- até 4h de técnico na loja por chamado, contadas da chegada;
- peça só com orçamento aprovado e assinado.

**Horário: só a central mexe (2026-11-12).** O técnico nunca altera horário: no app ele só sai
(`en_route`), inicia o atendimento (`in_progress`, a chegada) e conclui (`resolved`)
(`workflow.TECHNICIAN_TARGETS`, espelhado em `lib/workflow.ts`). Agendar, reagendar, pausar
(`on_hold_*`), devolver e cancelar são da gestão (403 para o técnico). O tempo dele é automático: corre
do início do atendimento até a conclusão (`work_seconds`). Mudança de status do técnico com
`scheduled_start`/`scheduled_end` volta 403; `PATCH /tickets/{id}` e apontamento de horas
(`POST /tickets/{id}/worklogs` e a operação `worklog` do sync) também são só da gestão. `can_edit` é só
da gestão; o técnico responsável trabalha na OS (formulários, fotos, assinatura) por `can_work`.

**Editar a OS (gestão), a qualquer momento.** `can_edit` e `can_assign` valem para a gestão mesmo com a OS
concluída, fechada ou cancelada (como no Field Control): `PATCH /tickets/{id}` troca cliente, loja, escopo,
agenda, analista, projeto, outros técnicos, `resolution_notes` (descrição da conclusão) e `tags`
(`[{name, color}]`, até 20, sem repetir); `POST /tickets/{id}/assign` troca o técnico. Editar não muda o status.
Com `tags_base` (os nomes das etiquetas que o editor carregou, até 40), `tags` vale como diferença sobre as etiquetas de
agora: o que o analista incluiu entra, o que tirou sai e o que mudou nesse meio-tempo sem mexer na `version` (custo
extra, técnico pago, etiquetas em lote) fica. Sem `tags_base`, `tags` substitui a lista inteira.
**Reabrir** uma OS fechada ou cancelada: `POST /tickets/{id}/transition` `{to_status: "reopened", note}`, só a
gestão e com motivo (técnico 403; sem motivo 422). Limpa `resolved_at`, `closed_at`, `cancelled_at`,
`resolution_sla_met_at` e a assinatura (`signed_at`, `signer_name`, `signer_role`, `signature_attachment_id`; o
anexo e o evento da assinatura ficam no histórico), soma 1 em `reopen_count` e a OS volta ao fluxo; o prazo de SLA
continua o original. Com a assinatura exigida, a nova conclusão pede outra (o técnico volta a mexer nos
formulários); reaberta por engano, conclua com assinatura nova ou torne o formulário opcional.
`GET /ticket-tags` (gestão) lista as etiquetas já usadas, as mais usadas primeiro. Na web a OS abre no formato
do "Editar atividade" do Field Control (abas Geral, Prazos, Localização, Vínculos, Orçamentos, Peças e custos,
Formulários, Anexos, Acompanhamentos e Histórico), na página e por cima das listas; a aba Geral traz os 5
técnicos mais indicados para a loja.

**Etiquetas automáticas (como no Field Control).** `GET /ticket-tag-rules` (gestão) → `{on_create, on_project,
on_extra_cost, remove_on_payout_paid}`, com `on_*: [{name, color}]` e `remove_on_payout_paid: [nome]`. `PUT` com o mesmo
corpo, só supervisor e admin (analista 403): nomes de 1 a 40 caracteres (espaços sobrando saem), sem repetir na mesma
lista (maiúsculas não contam), até 10 por lista; `color` null ou uma das cores do Field Control (`green, pink, yellow,
indigo, purple, field-pale, light-blue, brown, red, blue-grey, blue, teal, orange, grey`). Gravado em `system_settings`
(`tickets.tag_rules`). Padrão: abertura "Pendente Envio PGTO" (field-pale) + "Ticket Avulso" (green); OS de projeto
"Projeto" (purple); custo extra "Custo Extra" (yellow); técnico pago tira "Pendente Envio PGTO". Regras: a OS nova recebe
`on_project` (com projeto) ou `on_create`, a menos que `POST /tickets` traga `tags`; lançar um custo extra inclui as
`on_extra_cost` que faltam; quando todos os valores dos técnicos da OS ficam pagos (`POST /payouts/pay`), saem as
`remove_on_payout_paid` (na OS cancelada o valor ainda pendente conta como cancelado, como na lista de pagamentos: a etiqueta sai quando a
central paga o que vai pagar, ex.: o deslocamento de um dos técnicos). Nada mais mexe nas etiquetas sozinho (as OS migradas só mudam por estes eventos). O nome se
compara sem maiúsculas e a grafia e a cor que a OS já tem ficam. Cada mudança automática (e a em lote) vira um evento
`updated` no histórico (`data: {changes: {tags: [antes, depois]}, added, removed}` e um `note` como "Custo extra lançado.
Incluída: Custo Extra"); muda o `updated_at` e não a `version` da OS (o app do técnico não entra em conflito por etiqueta,
que ele nem vê).

**Correção dos horários reais (gestão).** `PUT /tickets/{id}/times`
`{en_route_at?, arrived_at?, resolved_at?, work_minutes?, reason, expected_version?}` → `TicketDetail`
(403 para técnico e solicitante). Para quando o técnico esqueceu de iniciar ou concluir no app. Só os
campos informados mudam: a saída move o último deslocamento antes da chegada; o início move a chegada
(`arrived_at`, o primeiro "Em atendimento") e recalcula o limite na loja; o término move a conclusão
(`resolved_at`, o último "Resolvido"). O histórico de status acompanha (Atividades do dia e o relatório
do cliente leem dele). `work_minutes` é o tempo de atendimento (menor que o intervalo quando houve
pausa); sem ele, ao mexer no início ou no término, vale o intervalo. Valida: só horários que existem,
saída ≤ início ≤ término, nada no futuro nem antes da abertura; com o atendimento correndo, só o início.
O motivo e os valores antigos ficam no evento `times_corrected` (interno). Na web: "Corrigir horários"
na OS (perto do relógio de chegada) e o botão de relógio em Atividades do dia.

**Autorização do cliente: retirada (2026-11-12).** A central combina a visita com o cliente; o técnico
não espera registro nenhum. Saíram `POST /tickets/{id}/authorization`, o objeto `authorization` da
abertura, os campos `authorization_status` e `authorized_*` da OS, a regra `require_authorization` (valor
antigo guardado é ignorado), o motivo "Aguardando autorização" da fila, a variável `{autorizado_por}` e o
push "Visita autorizada". As colunas ficaram no banco como histórico; a migração `c3f8a1d6e4b2` passou
as OS pendentes ou recusadas para `not_required`.

**Regras (Configurações).** `GET /settings/field` (qualquer usuário logado; o app do técnico usa nos avisos)
e `PUT /settings/field` (supervisor/admin):
`{arrival_hours_capital: 4, arrival_hours_interior: 24, onsite_hours: 4, onsite_warning_minutes: 30}`. `null` no prazo de chegada = sem prazo. Capital ou interior vem da cidade/UF
do local (as 27 capitais, sem acento); OS sem local conta como interior.

**Os dois relógios.** Campos de `TicketListItem` (listas, detalhe, fila e app):
- `arrival_due_at`: prazo de chegada.
  - Conta da abertura (nas OS antigas com autorização registrada, da autorização).
  - Recalculado ao trocar o local antes da chegada.
- `arrived_at`: a primeira vez "Em atendimento".
- `onsite_due_at`: chegada + `onsite_hours`.
- `arrival_status`: `met` | `late` | `at_risk` (falta menos de 1h) | `pending` | `null` (sem prazo, OS
  concluída/cancelada sem visita, ou OS esperando data nova depois da improdutiva: a última visita deu
  improdutiva e nenhuma outra foi marcada depois dela, `services/field.awaiting_new_visit`; o técnico foi e
  não há chegada a cobrar. Com a visita nova marcada, o prazo volta a valer).
- Esperando data nova, a OS também fica sem "Chegada atrasada" e "Chegada em risco" na Minha fila e sem o
  grupo `late_arrival` ("Chegada atrasada") da Início; o motivo é o `unproductive` ("Improdutiva:
  reagendar"), que não aparece com a OS em campo.
- `onsite_status`: `ok` | `warning` (dentro de `onsite_warning_minutes` do limite) | `over` | `null`.
  - Ao vivo em "Em atendimento".
  - Numa OS concluída, compara a conclusão com o limite.

**Pedido de peça (técnico).**
- `POST /tickets/{id}/part-requests` (técnico da OS ou gestão)
  `{description, quantity=1, unit="un", note?, attachment_ids?, client_id?}` → 201.
  - As fotos precisam ser anexos desta OS (422 se não forem).
  - Com `client_id` repetido, devolve o pedido existente, sem duplicar.
- `GET /tickets/{id}/part-requests` (equipe que vê a OS).
- `PATCH /part-requests/{id}` (gestão) `{status?, quote_id?, response_note?}`.
  - Ligar um orçamento desta OS muda o pedido aberto para `quoted`, ou para `approved`/`rejected` se o
    orçamento já foi decidido.
  - Orçamento de outra OS → 422.
- Formato:
  `PartRequestOut {id, ticket_id, description, quantity, unit, note, status (open|quoted|approved|rejected|cancelled), quote_id, quote_code, requested_by: Ref, attachment_ids, attachments: [{id, url}], response_note, created_at, updated_at}`.
  - `url` é o link assinado de download para quem pediu.
- `TicketDetail.part_requests` traz a mesma lista (vazia para o solicitante).
- Quando o cliente aprova ou recusa pelo link o orçamento ligado, o pedido fica `approved`/`rejected` e o
  técnico recebe push.
- Eventos internos: `part_requested`, `part_request_updated`. Tempo real:
  - `part_request.created` (só gestão: `ticket_id`, `ticket_code`, `data {description, quantity, unit, status}`);
  - `ticket.part_request_decided` (técnico e gestão);
  - `ticket.authorization` (técnico e gestão).
- Sync offline: operação `part_request {description, quantity?, unit?, note?, attachment_ids?, client_id?}`.

**Reincidência.**
- `TicketListItem.recurrence_30d`: outras OS no mesmo local nos últimos 30 dias, preenchido em
  `GET /tickets` e em `/my-queue`.
- `TicketDetail.recurrence` (equipe) `{count_30d, previous: [{id, number, code, title, status, created_at}]}`:
  até 5, da mais recente.

**Relatórios e relatório do cliente.**
- `DayNumbers` (diário e mensal) ganhou:
  - `arrivals` (chegadas no período), `arrivals_on_time`;
  - `arrival_on_time_pct`: sobre as chegadas com prazo; `null` sem chegadas;
  - `avg_arrival_minutes`: do início do relógio até a chegada;
  - `avg_onsite_minutes`: tempo em atendimento das OS resolvidas.
- `PublicReport` ganhou `arrival_due_at`, `arrival_minutes` e `arrival_on_time`.

**Textos do WhatsApp.**
- Novas variáveis:
  - `{prazo_chegada}`: HH:MM no fuso da operação, ou "(sem prazo)".
- O texto padrão de deslocamento termina em "Chegada prevista às {chegada_prevista}." (frase que sai sem previsão; ver
  "Textos do WhatsApp" acima).

## Migração do Field Control

Importação única (e repetível sem duplicar) do export do Field Control: o JSON de cada entidade,
como vem da API GraphQL dele. O export tem dados pessoais e **nunca** entra no repositório: a
pasta fica fora dele e é copiada só para o container na hora de rodar.

```
python -m app.importers.fieldcontrol /tmp/fc_export --dry-run
python -m app.importers.fieldcontrol /tmp/fc_export --wipe-demo --report /tmp/fc_report.json
```

- `--dry-run`: tudo numa transação desfeita no fim (mostra as contagens).
- `--wipe-demo`: apaga antes os dados de demonstração. Saem OS e tudo que pende delas, orçamentos, projetos, assistência externa, homologação, clientes, locais, tipos de serviço, formulários, catálogo de preços e usuários que não são admin. Ficam equipes, categorias e configurações. O livro de pontos do elo sai primeiro (TRUNCATE) e, desde 01/12/2026, logo depois a abertura do elo (`level_opening_records`, `level_opening_reviews`, `level_openings`) e as atividades das OS com as marcas do histórico (`ticket_activities`, `ticket_activity_backfill`), antes das OS e dos usuários; o elo por pontos volta a inativo (`activated_at` e `activated_by` nulos em `level.rules`, com a versão seguinte; as regras e as aprovações ficam, e quem reimporta ativa de novo).
- `--stale-days 120`: OS em aberto sem atividade há mais tempo entram canceladas, com a nota "Encerrada na migração: sem atividade desde dd/mm/aaaa" em `legacy.migration_note`.
- `--report`: relatório em JSON (contagens por entidade, itens pulados e motivo, tempos), sem dados pessoais.

**Mapeamento.**
- Usuários do escritório: admin/dono vira gestor (`supervisor`), o resto vira analista. Colaboradores viram técnicos (com ou sem acesso ao app, como ativos ou inativos no Field Control), com cidade/UF de moradia. O mesmo e-mail é uma pessoa só. Ninguém entra com senha antes de uma redefinição; a gestão também entra com a Microsoft.
- Endereço do técnico em partes, como o cadastro guarda desde o cadastro V2 (`technician_address`): a rua em `address_line`, o número como o app e a central gravam (em maiúsculas; "SN" e "S / N" viram "S/N") e o complemento. Número com mais de 10 caracteres fica junto da rua ("rua, número") e complemento com mais de 60 vai para a linha; o endereço padrão do escritório não entra. Rodar de novo grava os três, também vazios, sem repetir na rua o número que a migração já separou. Clientes e locais continuam com a linha inteira.
- Clientes: CNPJ só com dígitos (repetido fica vazio e vai para as observações), e-mail/telefone principal e etiquetas (`tags`).
- Locais: o código sai do nome ("43 - Barra Salvador" vira código 43). Também vêm CNPJ, endereço, UF, CEP, coordenadas, contato e observações.
- Tipos de serviço (com a duração) e catálogo de preços. Os produtos entram como produto; os serviços com preço que aparecem nos orçamentos entram como serviço.
- Modelos de formulário: foto/assinatura viram fotos, número, escolha (até 30 opções, senão texto) e texto longo/curto.
- Motivos de violação (SLA e prazo) entram juntos, pelo nome.
- OS:
  - o número do Field Control é mantido; identificador não numérico ganha o próximo número livre, e a sequência continua depois do maior;
  - a situação sai das atividades (a última concluída fecha a OS; cancelada, improdutiva, agendada etc.);
  - responsável e agenda vêm da última atividade, e o analista responsável é quem abriu;
  - prazos de resposta/solução e motivos, tempo em atendimento e chegada;
  - etiquetas, assinatura (anexo externo) e solicitação do portal (`source = portal`, mensagem e anexos);
  - `legacy`: valores, itens, arquivos e situação dos prazos no Field Control.
- Histórico:
  - a atribuição de cada atividade vira `assigned` com `to_value` = nome do colaborador e
    `data {source: "fieldcontrol", task, technician_id}` (`technician_id` quando o colaborador veio no export). A migração
    `e4b6d8f0a2c3` (só dados) preencheu o `technician_id` das atribuições antigas quando o nome é de um usuário só e ele
    é técnico (o nome repetido, também entre um técnico e um usuário de escritório, fica sem o id), e o `template_id` dos
    `form_removed` antigos (só com `form_id`) quando o nome é de um modelo só. A busca "técnico que atuou" usa o id; o
    nome só vale no evento sem ele;
  - cada atividade concluída vira apontamento e eventos (em atendimento, resolvida);
  - improdutivas viram `unproductive_visit`; canceladas viram evento de status;
  - comentários entram como notas internas;
  - formulários respondidos entram com as respostas, e as fotos como anexos externos ligados ao campo.
- Orçamentos: só os que têm OS. Mantêm itens (produto/serviço, medida), desconto, total, validade, situação, quem aprovou, comentário e assinatura (em `legacy.signature_url`). O código antigo fica em `legacy.identifier`.

**API.**
- `TicketListItem.tags` e `CustomerOut.tags`: `[{name, color}]`.
- `TicketDetail.legacy`, só para a equipe: `{source, identifier, fc_status, values {products, services, expenses, total}, items [{type, name, quantity, value, total}], request {subject, message, contact_email, contact_phone, created_at} | null, files [{url, title, type}], deadline {response_status, solution_status} | null, migration_note}`.
- `TicketSource` ganhou `portal`.
- Anexos: `TicketAttachment.external_url` (arquivo que continua no armazenamento do Field Control) e `storage_key` opcional.
  - A lista de anexos devolve o link de origem em `download_url`.
  - O link interno `/attachments/{id}/download` redireciona (307) para ele.
  - O relatório público usa o link de origem nas fotos e na assinatura.
- Orçamento migrado: `signature_url` cai para `legacy.signature_url` (também no link público).
- `legacy_refs (source, kind, external_id → internal_id)` guarda a origem de cada registro. Rodar de novo atualiza clientes, locais, usuários e catálogos, e não duplica OS, formulários, comentários nem orçamentos.

## Região de atuação dos técnicos e técnicos mais próximos

O endereço que veio do Field Control não é confiável para a maioria dos técnicos (muitos ficaram com o
endereço padrão do escritório). Por isso a **região de atuação** (`base_*`) sai principalmente do
histórico: a cidade onde o técnico mais atendeu nos últimos 36 meses (OS em que ele é o responsável,
não canceladas, e OS em que ele apontou trabalho). Sem histórico, vale o endereço dele, se tiver
coordenadas de verdade. A importação limpa o endereço quando a mesma coordenada é usada por mais de 20
colaboradores.

- **Usuário (técnico):** `home_latitude`/`home_longitude` e a base: `base_city`, `base_state`,
  `base_source` (`history` | `home` | null), `base_visits`, `last_visit_at`, `base_updated_at`.
  `TechnicianOut` traz `base_city`, `base_state`, `base_source`, `base_visits`, `last_visit_at`.
- **Recalcular:** automático no fim da importação e quando a conta tem mais de 6 h (a lista, a busca e
  as sugestões verificam antes de responder); manual: `POST /technicians/regions/refresh` (gestão)
  -> `{technicians, history, home, none}`.
- **Filtros da lista:** `GET /technicians?state=CE&city=fortaleza` (além de `q`, `team_id`, `active`).
  A UF e a cidade batem com a base **ou** com o endereço; cidade sem acento e sem diferença de
  maiúsculas.
- **Estados e cidades:** `GET /technicians/regions?active=` ->
  `[{state, total, cities: [{city, total}]}]` (região efetiva: a base, senão o endereço; ordenado pelo
  total).
- **Mais próximos:** `GET /technicians/nearby` com **um** destes pontos: `location_id` (a loja),
  `latitude`+`longitude` (coordenadas coladas) ou `city`+`state` (centro das lojas da cidade). Opcionais:
  `limit` (1-50, padrão 15), `include_inactive` (padrão `true`) e `max_km`.
  - Distância = a menor entre: as lojas que ele atendeu nos últimos 36 meses, o endereço e a posição ao
    vivo (em jornada, sinal dos últimos 30 min). Calculada no banco (haversine), sem uma consulta por
    técnico.
  - Resposta: `{point: {latitude, longitude, label}, technicians: [{id, name, email, phone, is_active,
    operational_status, operational_reason, avatar_url, base_city, base_state, base_source, distance_km, nearest_kind
    (store_history | home | live), visits_at_location, last_visit_at_location, visits_in_city, total_visits,
    last_visit_at, open_tickets, on_shift, reasons[]}]}`, do mais perto para o mais longe (empate: mais visitas à loja).
    `operational_status` e `operational_reason` (o motivo, só fora de Ativo), do cadastro V2: Inativo e Bloqueado
    aparecem no lugar deles, com o selo na web (o motivo no título), e não recebem OS.
  - `reasons`, por exemplo: "Atendeu esta loja 5x (última em 03/10/2026)", "Em jornada agora a 4 km",
    "Já atendeu a 1,2 km daqui", "Mora a 3 km", "Base em Fortaleza-CE (128 OS)", "3 OS abertas agora",
    "Sem acesso ao app" (o técnico sem acesso; era "Inativo no app").
  - Erros (422): "A loja não tem coordenadas"; "Não há lojas com coordenadas em {cidade}-{UF} para
    calcular a distância"; sem ponto: "Informe a loja, as coordenadas ou a cidade com o estado". Loja
    inexistente: 404.
- **Sugestões da OS** (`GET /tickets/{id}/technician-suggestions` e `GET /technicians/suggest`): usam o
  mesmo cálculo (distância pelo histórico/endereço/ao vivo, visitas a esta mesma loja e a base na
  cidade), somado a agenda livre, skill, equipe do projeto e carga. Só técnicos com acesso ao app e, desde 25/11/2026,
  **Ativos** na operação e sem período de indisponibilidade nos dias da visita (OS sem horário: hoje); as áreas de
  atuação são as do cadastro (`users.service_areas`; vazias, as da ficha aprovada): ver
  [Cadastro V2](#cadastro-v2-2026-11-25). Desde 26/11/2026, as áreas são ids do catálogo, comparadas pelo código das 10
  áreas de antes, sem a reserva da ficha, e o motivo "Atende …" leva o nome atual da área: ver
  [Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26).
  `home_city`/`home_state` trazem a região efetiva (a base, senão o endereço). Os favoritos da cidade da loja
  ganham pontos e vaga garantida (ver "Técnicos favoritos por cidade"). Com horário na OS, a disponibilidade que o
  técnico informou no app soma ou tira poucos pontos (`availability`, `availability_gaps` e o motivo "Fora da
  disponibilidade (sáb · tarde)"): ver [Perfil técnico](#perfil-técnico-2026-11-19).
- **Coordenadas de loja inválidas** (`app/services/geo.py`): não valem para distância nem mapa o
  `(0, 0)`, o centro do Brasil (`-14,2350, -51,9253`, ponto padrão do geocodificador quando o endereço
  não foi achado) e qualquer ponto repetido em lojas de **2 ou mais UFs** (lojas do mesmo shopping, na
  mesma UF, continuam valendo). A importação ignora esses pontos; `python -m app.services.geo` limpa os
  que já estão na base e recalcula a região dos técnicos. A busca e as sugestões também filtram na hora.
- **Loja sem coordenada** no `nearby`: mede pelo centro das lojas válidas da cidade, com o rótulo
  "<loja> (centro de <Cidade>-<UF>, a loja não tem coordenadas)"; as visitas a essa loja continuam
  contando. 422 só quando a cidade também não tem nenhuma loja válida ("A loja não tem coordenadas e não
  há lojas com coordenadas em {Cidade}-{UF} para calcular a distância").
- O mapa ao vivo, o ETA/link do mapa dos textos do WhatsApp e as sugestões da OS também ignoram
  coordenada inválida.

## Técnicos favoritos por cidade

Até 3 técnicos por cidade pela regra automática, mais os que a central fixar. Só as decisões manuais ficam no banco
(`technician_favorites`); a regra é calculada na hora (cerca de 50 ms no banco real).

**Regra automática** (`app/services/technician_favorites.py`):
- Cidade = a da **loja** da OS, com a UF: `(UF em maiúsculas, cidade sem acento)`, a mesma chave das cidades
  padronizadas. Loja sem UF ou sem cidade fica fora. "SANTOS" e "Santos" são a mesma cidade; Bom Jesus-PI e
  Bom Jesus-RS, não.
- Atendimento = o mesmo de "Base em X (N OS)": responsável ou outro técnico da visita numa OS não cancelada que teve
  chegada ou foi concluída, ou quem apontou trabalho. Conta 1 por técnico e OS.
- Janela de 365 dias, mínimo de 2 OS, até 3 por cidade.
- Ordem: mais OS; no empate, quem tem acesso ao app (`is_active`), depois a visita mais recente, depois o nome.
- Os sem acesso ao app entram na regra e aparecem na lista (com o "Liberar acesso"), mas nunca nas sugestões da OS.
- Situação na operação (desde 25/11/2026): Inativo e Bloqueado ficam no ranking, mas fora dos automáticos (o
  próximo Ativo sobe); o fixado pela central continua, com o selo. `FavoriteTechnician` ganha `operational_status` e
  `operational_reason` (o motivo, só fora de Ativo: o título do selo na web; sem ele, "Não recebe OS").

**Decisões da central** (analista, supervisor e admin):
- Fixado: favorito mesmo sem OS ou fora do top 3. Até 10 por cidade, com nota opcional (até 300 caracteres; espaços
  das pontas saem e vazio vira `null`). Fixar não muda os automáticos.
- Tirado: sai da regra daquela cidade e o próximo sobe. Vale até alguém desfazer.
- Favorito efetivo = fixado ou automático. Ordem: os fixados (mais OS, depois o nome), depois os automáticos pelo
  ranking.
- `set_by`/`set_at`: quem gravou a decisão por último e quando. Desfazer apaga a decisão e só deixa o registro no log.
  Técnico apagado leva as decisões junto.
- Desde 26/11/2026, cada decisão também vai ao histórico do cadastro do técnico (campo `favorites`, via central, com a
  nota do pedido em `note`: "fixado em Cidade Exemplo-SP", "tirado da lista de Cidade Exemplo-SP", "voltou para a regra
  em Cidade Exemplo-SP", "nota alterada em Cidade Exemplo-SP"; nada mudou, nenhuma linha) e ao `profile.changed` da
  gestão. A ficha do técnico, seção
  Favoritos, fixa, tira, troca a nota e inclui cidade: ver [Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26).

**Rotas** (técnico e solicitante recebem 403):
- `GET /technicians/favorites?state=&technician_id=` → `FavoritesOut {window_days, min_visits, top, max_pinned,
  cities: [FavoriteCity]}`.
  - Todas as cidades com loja, também as sem favorito. Ordem: OS na janela, depois UF, depois cidade.
  - `technician_id`: só as cidades em que ele é favorito ou foi tirado.
- `FavoriteCity {state, city, key, stores, visits, favorites: [FavoriteTechnician], hidden_count, others_count}`:
  - `city` é a grafia mais usada nas lojas; `stores` conta as lojas ativas;
  - `visits` = OS distintas atendidas nas lojas da cidade na janela (uma OS com 2 técnicos conta 1);
  - `others_count` = quantos mais atenderam na janela sem ser favoritos nem tirados.
- `FavoriteTechnician {id, name, email, phone, avatar_url, is_active, operational_status, operational_reason, on_shift,
  open_tickets, base_city, base_state, visits, last_visit_at, rank, automatic, pinned, hidden, note,
  set_by: Ref | null, set_at}`. `visits` e `last_visit_at` são da cidade, na janela; `rank` é a posição no ranking da
  cidade (`null` sem OS na janela).
- `GET /technicians/favorites/city?location_id=` ou `?state=SP&city=Santos` → `FavoriteCityDetail` =
  `FavoriteCity` + `hidden: [FavoriteTechnician]` + `others` (até 10, pelo ranking).
- `PUT /technicians/favorites/{technician_id}` `{state, city, favorite: true, note?}` → `FavoriteCityDetail`.
  - `favorite=true`: fixa o técnico; um tirado vira fixado. A nota do corpo substitui a gravada.
  - `favorite=false`: se ele está tirado, só troca a nota; se é automático agora, tira da lista com a nota; senão,
    apaga a decisão.
  - `hide=true` (só o Desfazer de um tirado usa): com `favorite=false`, grava tirado mesmo fora do top 3.
  - Decisões de quem deixou de ser técnico ficam guardadas, mas não contam (voltam se ele voltar a ser técnico).
- `DELETE /technicians/favorites/{technician_id}?state=&city=` → `FavoriteCityDetail`. Volta a valer só a regra;
  sem decisão gravada, responde 200 do mesmo jeito.
- Erros:
  - 404: "Técnico não encontrado" (não existe ou não é técnico), "Loja não encontrada", "Nenhuma loja em
    Santos-SP";
  - 422: "UF inválida", "Até 10 técnicos fixados por cidade", "A loja não tem cidade e UF", "Informe a loja ou a
    cidade com a UF" e nota com mais de 300 caracteres ("No máximo 300 caracteres", com `label` "Nota" ao
    fixar e "Motivo" ao tirar, como a tela chama esse texto).
  - O limite de 10 fixados vale também para dois "Fixar" ao mesmo tempo (trava por cidade na gravação).

**Nas sugestões da OS** (`GET /tickets/{id}/technician-suggestions` e `GET /technicians/suggest`):
- `TechnicianSuggestion` ganhou `favorite: "auto" | "manual" | null` (manual = fixado) e `favorite_note`.
- O favorito ativo da cidade da loja ganha +25 pontos e o primeiro motivo "Favorito em Santos-SP".
- Vaga garantida: os favoritos entram sempre entre os `limit` (se forem mais, os de mais pontos); as outras vagas
  seguem o ranking. Sem UF no alvo, não há favoritos.
- `GET /technicians/suggest` aceita `exclude_ticket_id`: no editor de uma OS aberta, a própria OS não deixa o técnico
  "Ocupado no horário" nem conta na carga do dia.

## Fichas completas (técnico, cliente e loja)

Tudo o que o Field Control tinha de cada cadastro fica guardado aqui. A importação preenche a ficha e, ao rodar de novo,
atualiza os dados de cadastro.

**Contatos** (`contacts` em cliente e loja): `[{kind: "email" | "phone", value, name, label, primary}]`.
- Telefone só com dígitos e com o DDI na frente (`"5585999991111"`). Na entrada, um número com DDD e sem DDI
  (10 ou 11 dígitos) ganha o 55; começando com `+`, fica como veio. Mínimo de 8 dígitos.
- E-mail em minúsculas, com `@`. `label` (`work`, `personal`, `mobile`, `home`, como no Field Control, ou livre) também
  em minúsculas.
- Sem repetidos (mesmo tipo e valor). Se o repetido era o principal ou tinha nome/rótulo, isso passa para o que ficou.
- **Os campos únicos seguem a lista:** ao gravar `contacts`, o principal de cada tipo (ou o primeiro, se nenhum estiver
  marcado) vai para `email`/`phone` do cliente e para `contact_phone`/`contact_name` da loja. O telefone fica legível:
  `"(85) 3333-2222"`. Um campo único enviado no mesmo pedido vale mais que a lista. Até 50 contatos.

**Cliente** (`CustomerOut`, `POST /customers`, `PATCH /customers/{id}`):
- `contacts`, endereço da matriz (`address_line`, `district`, `city`, `state`, `zip_code`, `latitude`, `longitude`) e
  `logo_url`. `created_at` é a data de cadastro no Field Control.
- `legacy` (só leitura, só para a equipe interna; `null` para os outros): `{source, id, created_at, rating: {average,
  last_star, last_comment} | null, service: {first_at, last_at, total} | null, attachments: [{url, title, type}]}`.

**Loja** (`LocationOut`, `POST /customers/{id}/locations`, `PATCH /locations/{id}`): `contacts` e `legacy` (só para a
equipe: `{source, id, created_at, territories: [nome]}`). `created_at` é a data de cadastro no Field Control.

**Técnico** (`TechnicianOut`):
- `address_line`, `address_district`, `address_zip` (o endereço padrão do escritório, usado por mais de 20
  colaboradores, não entra). Desde 25/11/2026, `address_line` é só o logradouro, com `address_number` e
  `address_complement` no detalhe (a migração separou as linhas "rua, número - complemento", e a importação grava as
  partes: ver [Migração do Field Control](#migração-do-field-control)); ver [Cadastro V2](#cadastro-v2-2026-11-25).
- `work_schedule: {start, end, break_start, break_end} | null`, com horários em `"HH:MM:SS"`.
- `services: [{id, name}]`: os tipos de serviço que ele faz (as skills do Field Control).
- `legacy: {source, id, territories: [nome]} | null`.
- `avatar_url`: a foto enviada aqui (link assinado) ou, sem ela, a foto que veio do Field Control.

`PATCH /technicians/{id}` aceita também:
- `address_line`, `address_number`, `address_complement`, `address_district` e `address_zip` (o CEP é gravado como
  `00000-000`);
- `work_schedule`: horários em `HH:MM` ou `HH:MM:SS`. Horário inválido → 422 ("Horário inválido: use HH:MM"). Jornada
  toda em branco ou `null` limpa;
- `service_type_ids: [uuid]`: ids repetidos contam uma vez; id que não existe → 422 ("Tipo de serviço não encontrado");
  `[]` ou `null` limpa.

**Importação** (relatório em `counts`): `customers.with_2plus_contacts`, `locations.with_2plus_contacts`,
`technicians.with_address`, `technicians.with_schedule`, `technicians.with_services` e `cities_normalized`
(`{"tabela.coluna": registros alterados}`).

## Busca por palavras

`GET /locations?q=`, `GET /customers?q=` e `GET /technicians?q=` separam a busca em palavras (até 8). Cada palavra
precisa aparecer em algum dos campos, em qualquer ordem, sem diferença de acento ou de maiúscula. Pontuação separa
palavras, então CNPJ e telefone acham com ou sem pontuação. "Le Biscuit Iguatemi Fortaleza" acha "Le Biscuit - Shopping
Iguatemi Fortaleza".

| Rota | Campos |
| --- | --- |
| `/locations` | nome, código, CNPJ, endereço, bairro, cidade e nome do cliente |
| `/customers` | nome e CNPJ/CPF |
| `/technicians` | nome, e-mail e telefone |

Ordem: primeiro o código ou o documento igual à busca (só lojas e clientes), depois o nome que começa com a busca
inteira, depois o nome que começa com a primeira palavra, e o resto pelo nome.

## Cidades padronizadas

A mesma cidade vinha escrita de vários jeitos ("FORTALEZA" e "Fortaleza"; "SAO BERNARDO DO CAMPO" e "São Bernardo do
Campo"). Agora cada cidade tem uma grafia só, por UF. Vale para as lojas, a matriz dos clientes, a cidade de casa e a
de atuação dos técnicos, e por isso também para as regiões (`GET /technicians/regions`).

Para escolher a grafia, as variantes são comparadas sem acento e sem maiúsculas. Fica, nesta ordem:
1. a mais usada com grafia de nome próprio e acento ("São Paulo");
2. sem nenhuma assim, a mais usada com grafia de nome próprio ("Aracaju" ganha de "ARACAJÚ");
3. sem nenhuma de nome próprio, a mais usada (a acentuada, se houver) em título pt-BR, com "de", "da", "do", "das",
   "dos" e "e" em minúsculas ("SAO JOAO DEL-REI" vira "Sao Joao del-Rei").

Grafia de nome próprio = iniciais maiúsculas, o resto minúsculo e os conectores em minúsculas.

A importação padroniza no fim, antes de recalcular a região dos técnicos. Para rodar avulso (padroniza e recalcula as
bases): `python -m app.services.cities`.

## Portal do cliente e valor por chamado (2026-11-13)

**Por quê.** Os chamados chegavam pelo WhatsApp e por e-mail e o analista digitava a OS. Pelo portal o
próprio cliente abre (no navegador ou no app instalado no Windows), a central analisa, chama um técnico
parceiro pelo WhatsApp e, quando ele topa, coloca na OS. Os técnicos não têm vínculo: recebem por chamado.

### Portal (papel `requester`, ligado à empresa por `users.customer_id`)
- `GET /portal/me` → `{customer: {id, name}, locations}`. Sem empresa → 403 com a orientação.
- `GET /portal/locations?q=` → lojas ativas da empresa (`id, code, name, address, city, state`).
- `GET /portal/requests?scope=open|done|all&location_id=&q=&page=&page_size=` → `Page[PortalRequestItem] + {waiting}`
  (todas da empresa; `q` busca no assunto, no nº da OS e no nº do chamado do cliente; `waiting`: quantas aguardam um
  retorno do cliente com os mesmos filtros, em todas as páginas).
- `POST /portal/requests` `{location_id, title, description?, urgency: low|medium|high, contact?, client_reference?}`
  → 201 `PortalRequestDetail`. Vira OS `source=portal`, `status=new`, prioridade pela matriz (impacto médio ×
  urgência), sem analista e sem técnico. Loja de outra empresa → 422.
- `GET /portal/requests/{id}` → `PortalRequestDetail` (`timeline` de status, `technician`, visita,
  `resolution_notes` e `report_url` quando concluída, `can_cancel`). De outra empresa → 404.
- `POST /portal/requests/{id}/cancel` `{reason}` → só com a OS `new`/`triage` (depois, 422: fala com a central).
- `GET /portal/inbox-count` (gestão) → `{pending}`: OS do portal esperando a central (menu "Solicitações").
- O portal devolve só os campos acima: nada de etiquetas, analista, grupo, prazos de SLA, custos, pedidos de
  peça ou valores do técnico.
- `GET /tickets?source=portal` filtra a lista interna pela origem (a tela "Solicitações" usa isso).
- Usuários: `POST/PATCH /users` aceitam `customer_id`; para `role=requester` é obrigatório (422 sem ele) e para
  os outros papéis é limpo.

### App instalável (Windows)
`/manifest.webmanifest` (ícone oficial, `start_url=/`, atalho "Nova solicitação") e `/sw.js` (só mostra um
aviso quando a página abre sem internet; não guarda dados em cache). No Edge/Chrome aparece "Instalar no
computador" no portal: vira app com ícone na área de trabalho e no menu Iniciar.

### Valor por chamado (técnicos parceiros)
- `ServiceType.technician_fee` (opcional): valor padrão ao colocar o técnico na OS.
- `PUT /tickets/{id}/payouts/{technician_id}` `{amount, note?}` (gestão) → `Payout[]`. O técnico precisa estar
  na OS (responsável ou junto); pago não muda (422: desfaça antes). `DELETE` tira o valor ainda não pago.
- Regras automáticas (só para técnico parceiro, papel `technician`): ao colocar o técnico como responsável, entra o
  padrão do tipo de serviço; trocar o responsável leva o valor ainda não pago para o novo técnico; quem sai da
  visita perde o valor não pago (o pago fica). Analista ou supervisor que assume a OS (equipe interna) não ganha o
  padrão nem herda o valor de quem saiu (o valor não pago do técnico é retirado, com histórico); o "Definir valor"
  continua valendo para qualquer um na OS.
- `TicketDetail.payouts` (só a gestão) e `TicketDetail.my_payout` (só o técnico, o dele).
- `GET /payouts?technician_id=&status=pending|paid&concluded=&date_from=&date_to=&with_payout_methods=` (gestão) →
  `{items, summary, total_count, payout_methods}` com `summary = {to_pay (OS concluídas), expected (OS abertas), paid}`;
  o período vale pela conclusão da OS. Com `with_payout_methods=true`, `payout_methods` traz, por técnico, a forma de
  recebimento preferencial (inteira, para quem paga copiar) e quantas formas ele tem (ver
  [Cadastro V2](#cadastro-v2-2026-11-25)); sem ele, `{}`. Até 24/11/2026 eram `with_pix` e `pix` (a chave PIX única).
- `POST /payouts/pay` e `POST /payouts/unpay` `{ids}` → `{changed}`. Pagar o último valor pendente de uma OS tira dela as
  etiquetas `remove_on_payout_paid` (ex.: "Pendente Envio PGTO"); desfazer o pagamento não traz de volta. O pagamento
  grava no histórico da OS a forma de recebimento preferencial daquele momento, mascarada (`data.payout_method`; antes
  de 25/11/2026, `data.pix`); sem forma, o pagamento sai do mesmo jeito.
- `GET /me/earnings?month=AAAA-MM` (técnico; os outros papéis: 403 "Só para técnicos") → os chamados dele (até 1.000,
  com `total_count` = quantos batem com o filtro), o resumo e os reembolsos (custos extras aprovados a receber e
  pagos no mês). É o mês do Faturamento do app (`/faturamento/AAAA-MM`). Mês fora de AAAA-MM ou de 2000–2100: 422
  "Mês inválido (use AAAA-MM)".
- `GET /me/earnings/months` (técnico): os meses do Faturamento, ver [Faturamento do app](#faturamento-do-app-2026-11-19).
- `PayoutLine.invoice` (`{id, number, status}` ou null), em `GET /payouts` e `GET /me/earnings`: a nota fiscal do
  técnico que cobre o valor (ver [Notas fiscais dos técnicos](#notas-fiscais-dos-técnicos-2026-11-18)).
- Mudar o valor ou pagar marca a OS como alterada (`updated_at`), para o app do técnico baixar de novo.

### Faturamento do app (2026-11-19)

**Por quê.** A aba Faturamento do app (substitui o Ganhos) mostra o total pago, o que falta receber e um cartão por
mês de conclusão com a situação, calculada aqui para o app não repetir a regra. Tocar no mês abre o mês de
`GET /me/earnings?month=` com as notas fiscais dele; o "Outro mês" da aba abre qualquer mês, de 2000-01 ao atual (também
os que não têm cartão). Código: `services/payouts.py` (`MONTHS_DEFAULT`, `MONTHS_MAX`,
`shift_month`, `month_state`, `my_earnings_months`), `schemas/payout.py` e `api/routes/payouts.py`. Só leitura.

**`GET /me/earnings/months?months=12`** (papel `technician`; gestão e cliente: 403 "Sem permissão para esta ação").
`months` de 1 a 24 (padrão 12; fora: 422 de validação) → `EarningsMonths {since, until, totals, months}`:
- `until` = o mês atual no fuso da operação e `since` = o primeiro mês da janela ("AAAA-MM"). `months` traz **todos**
  os meses da janela, o mais novo primeiro, também os sem valor (`empty`: o app só mostra o que tem nota da
  competência, `invoices` maior que 0).
- `EarningsMonth {month, state, count, total, to_pay, expected, paid, due_without_invoice, due_in_review, due_checked,
  paid_without_invoice, last_paid_at, rejection, invoices}`. Cada balde é `{count, amount}` (quantos valores e a soma):

  | Balde | Valores do técnico no mês |
  |---|---|
  | `to_pay` (a receber) | pendentes de OS resolvida ou fechada |
  | `expected` (previsto) | pendentes de OS em andamento |
  | `paid` (pago) | pagos (também os de OS cancelada que a central pagou) |
  | `due_without_invoice`, `due_in_review`, `due_checked` | partes do `to_pay`: sem nota dele, com a nota aguardando conferência e com a nota conferida |
  | `paid_without_invoice` | parte do `paid` sem nota dele |

  `count` = `to_pay.count + expected.count + paid.count`; `total` = a soma dos três (o "Valor total" do cartão);
  `last_paid_at` = o último pagamento das OS do mês.
- `invoices` = quantas notas do técnico com a competência do mês não foram recusadas (aguardando conferência ou
  conferidas), desde 24/11/2026; a API de antes não manda o campo: ausente, o app conta 0. Não muda o `state`. A nota
  pode cobrir OS de meses anteriores, então o mês da competência pode vir `empty` com nota: o app mostra o cartão dele
  ("Sem valores", R$ 0,00 e "1 nota fiscal"), e é por ele que o técnico abre, apaga ou acompanha a nota. Enviada noutra
  competência, o app vai do envio direto para o mês dela (o aviso diz qual), em vez de voltar ao mês de onde veio.
- **Mês de um valor:** a conclusão da OS (aberta: o lançamento do valor), no fuso da operação: a régua de
  `list_payouts` e do `GET /me/earnings`. A data do pagamento não muda o mês; horário corrigido para o futuro conta no
  mês atual. O pendente de OS cancelada não conta (o pago, sim).
- **Nota de um valor:** só a nota do próprio técnico; a recusada não cobre nada (a recusa solta as OS), e a ligação com
  nota de outro técnico conta como "sem nota".
- **Recusa em aberto** (`rejection {invoice_id, number, reason, rejected_at}`): entre as notas do técnico com a
  competência do mês, a recusada mais recente (pela hora da recusa; sem ela, pelo envio), se nenhuma nota não recusada
  da mesma competência foi enviada depois. A recusada que o técnico apagou não existe mais.
- **Situação** (`state`), a primeira que vale, pelas contagens (valor de R$ 0,00 também conta):
  1. `rejected`: recusa em aberto, e o mês sem valor ou com algum valor sem nota;
  2. `empty`: sem valor;
  3. `in_progress`: só previsto;
  4. `partial`: algo pago e algo a receber ou previsto;
  5. `no_invoice`: nada pago, algo a receber sem nota (só informativo: a central paga com ou sem nota);
  6. `in_review`: nada pago, a receber com nota, alguma aguardando conferência;
  7. `to_pay`: nada pago, a receber com as notas conferidas;
  8. `paid_no_invoice`: tudo pago, algum sem nota;
  9. `paid`: tudo pago, com nota.

  `rejection` pode vir preenchida também quando a situação não é `rejected` (a recusa continua em aberto, mas todas
  as OS do mês têm outra nota): o app decide pelo `state`.
- `totals {paid, to_pay, expected, to_pay_older, last_paid_at, reimbursement_to_receive, reimbursement_paid}`: valores
  das OS de todos os meses, não só da janela; `to_pay_older` é a parte de `to_pay` de meses antes da janela (já
  somada em `to_pay`). Os reembolsos de custos extras ficam à parte: aprovados e não pagos, e pagos.
- Os valores por OS existem desde 13/11/2026 (o Field Control não trazia valores): os meses de antes vêm `empty`.
- Custo: 3 consultas, todas pelo técnico (os valores agrupados por mês, as notas da janela, de onde saem a recusa em
  aberto e o `invoices`, e os reembolsos). Sem tempo real e sem histórico: o app relê ao abrir a aba, ao puxar, depois
  de enviar ou apagar uma nota e depois de uma sincronização (`docs/MOBILE_SYNC.md`).
- A API desta entrega está publicada desde 20/11/2026. Com uma API anterior (sem esta rota: 404), o mês
  (`GET /me/earnings?month=`, que a API anterior tem) abre pelo "Outro mês" (ou por um cartão), mas a linha e os
  cartões só aparecem com os meses guardados no aparelho de uma busca que deu certo antes ("Não deu para atualizar ·
  valores de …"). Sem nada guardado, a aba mostra só "Não foi possível carregar o faturamento." e "Tentar de novo", sem
  cartões e sem o "Outro mês", e o mês e o "Enviar nota fiscal" ficam fora de alcance.

## Orçamentos: cobrança, aberturas e preço do cliente (2026-11-17)

**Campos novos** em `QuoteOut`, `QuoteSent` e `QuoteListRow` (sempre presentes no JSON):
- `client_views`, `client_first_viewed_at`, `client_last_viewed_at`: aberturas do link pelo cliente.
- `reminder_count`, `last_reminded_at`, `last_reminded_by: Ref | null`: cobranças registradas pelo "Cobrar".
- `follow_up`: `not_opened` | `no_answer` | `expiring` | `in_review` | `expired` | `null` (por que está na fila
  "Para cobrar").
- `legacy_code` (código do Field Control), `legacy_description` (só quando difere do título) e
  `legacy_attachments: [{url, title, type}]`. Nada disso vai para o `PublicQuote`.
- `QuoteListRow.customer_id` e `QuoteListRow.ticket_status` (situação da OS: cancelada, a lista não oferece renovar,
  enviar, cobrar, editar nem duplicar, que a API recusa).

**Fila "Para cobrar".** A mesma regra vale para a lista, o campo `follow_up` e o Início. Contato = a última cobrança
ou, sem ela, o envio. Orçamento de OS cancelada nunca entra. Motivos, nesta ordem:
1. `expired`: vencido (situação vencido, ou enviado com a validade passada) há até 7 dias;
2. `expiring`: enviado, vence hoje ou amanhã e ainda sem contato hoje;
3. `not_opened`: enviado há até 30 dias, sem contato há 48 h, com link e nenhuma abertura;
4. `no_answer`: como o anterior, mas já aberto (ou sem link);
5. `in_review`: voltou a rascunho depois de enviado e está parado há 24 h.

**Rotas.**
- `GET /quotes?follow_up=true[&q=&customer_id=&start=&end=&limit=]` → `QuoteListRow[]` só da fila. Ordem: validade
  (sem validade no fim), depois o contato mais antigo. `X-Total-Count` = tamanho da fila. Sem `follow_up`, a lista
  funciona como antes.
- `GET /quotes?q=` também acha o orçamento pelo código do Field Control, sem diferença de maiúsculas.
- `POST /quotes/{id}/remind` (analista, supervisor e admin) → `QuoteOut` com `reminder_count + 1`,
  `last_reminded_at`, `last_reminded_by` e `follow_up: null`.
  - Grava na OS o evento interno `quote_reminded` (`to_value` "ORC-000123", `data {quote_id, count, total}`); o
    solicitante não vê.
  - 422: "Só orçamento aguardando o cliente pode ser cobrado", "O orçamento venceu: renove a validade antes de
    cobrar", "Gere o link antes de cobrar", "A OS foi cancelada: reabra a OS antes de mexer no orçamento".
  - 403 para técnico e solicitante; 404 "Orçamento não encontrado".
- `GET /quote-items` → `CatalogItemOut` com `uses_12m` (orçamentos não cancelados criados nos últimos 365 dias com o
  item) e `last_used_at`. `POST` e `PUT` devolvem `uses_12m = 0`.
- `GET /quote-items/last-prices?customer_id=` (gestão; 422 sem `customer_id`) →
  `[{catalog_item_id, unit_price, quote_id, quote_code, decided_at}]`: o preço mais recente de cada item do catálogo
  em orçamentos aprovados de OS do cliente.

**Aberturas.** `GET /public/quotes/{token}[?preview=1]`, com `Authorization` opcional, devolve o mesmo
`PublicQuote` de antes.
- Conta uma abertura sem sessão válida (ou com sessão de solicitante) e sem `preview=1`. A equipe com sessão e a
  prévia não contam.
- Aberturas repetidas em 10 min contam uma vez. Contar não muda o `updated_at` do orçamento.
- `GET /public/reports/{token}?preview=1` também não conta visita no relatório.

**Início e relatórios.**
- Grupo de atenção `quotes_waiting`: "Orçamentos para cobrar", link `/orcamentos?cobrar=1`, `count` = tamanho da
  fila e o motivo em cada item (ex.: "ORC-000123 (R$ 300,00) enviado há 3 dias, não aberto").
- Orçamentos aguardando e aprovados de OS cancelada saem do Financeiro do Início, do relatório mensal e dos projetos.
  A lista de orçamentos continua mostrando o aprovado.

**Outros.**
- O evento WS `quote.decided` ganha `total`.
- Cancelar um orçamento devolve os pedidos de peça ligados a ele (abertos ou orçados) para `open`, sem `quote_id`,
  com o evento `part_request_updated`.

## Ofertas de OS (2026-11-18)

**Por quê.** A central manda o chamado com o preço para os técnicos parceiros aceitarem, sem a opção de
contraproposta. Quem aceita primeiro fica com a OS, como no "quem pega?" do grupo de WhatsApp, mas com o valor
combinado de antemão. Código: `services/offers.py` (regras), `api/routes/offers.py`, `models/offer.py` e os
ganchos na OS em `services/tickets.py` (`close_pending_offers`, `close_technician_offers`).

**Regras.**
- A central (gestão com Pagamentos em Editar, que pode atribuir técnico) oferta uma OS **sem técnico** e **em
  aberto** (não resolvida, fechada nem cancelada) para 1 a 10 técnicos de campo com acesso ao app (desde 25/11/2026,
  também **Ativos** na operação e sem indisponibilidade nos dias da visita; sem agenda, hoje) que ainda não estão na
  OS, com o valor do técnico (R$, ≥ 0, 2 casas), o prazo para responder (opcional, no futuro) e um recado (até 500).
- O técnico responde "Aceitar por R$ X" ou "Recusar" (motivo opcional, até 300). Não há contraproposta nem chat (a
  conversa é pelo WhatsApp).
- Para aceitar, ele precisa ter aberto a oferta: `GET /me/offers/{id}` grava `viewed_at` (sem ele, 422
  `OFFER_NOT_VIEWED`). O "Escopo lido" é do app (abrir o escopo libera o botão de aceitar); o app guarda a hora em que
  o técnico abriu o escopo e manda no aceite (`scope_read_at`, desde 2026-11-19), e a central vê "escopo lido às
  HH:MM". A hora prova que ele abriu o escopo, não que leu, e vem do relógio do aparelho acertado pelo do servidor.
- **Quem aceita primeiro leva.** O aceite trava a OS (`SELECT ... FOR UPDATE`), confere que a oferta está pendente e
  no prazo e que a OS continua em aberto e sem técnico, e faz a atribuição normal (`tickets._assign`, a mesma do
  `POST /tickets/{id}/assign`, com o técnico como autor e `data.via = "offer"` no evento `assigned`). Depois dela, o
  valor da oferta vira o valor do técnico na OS (`payouts.set_payout`, nota "Valor da oferta aceita", autor = quem
  mandou a oferta ou, sem ele, o técnico): vence o padrão do tipo de serviço ou o valor transferido. As outras
  ofertas pendentes da OS fecham como canceladas (`taken`, "outro técnico aceitou"); o segundo aceite recebe 409
  `OFFER_TAKEN`.
- **O técnico fica com exatamente o valor que aceitou.** O valor pago não muda e é um por técnico na OS, então quem
  já tem valor **pago** nesta OS (foi o técnico dela antes) não recebe oferta dela (422 no envio) e, pago depois do
  envio, não aceita (409 `OFFER_UNAVAILABLE`, conferido antes de mudar qualquer coisa: a oferta continua pendente e a
  OS sem técnico). Se o pagamento entrar no meio do aceite, o aceite inteiro é desfeito com o mesmo 409.
- **Status depois do aceite** = o da central colocando o técnico pela tela (o editor manda o técnico pelo
  `POST /assign`; o PATCH e o `PUT /times` não mudam o status): `new`/`triage`/`reopened` → `assigned`; a agenda que a
  OS já tinha fica, e ela **não** vira `scheduled` sozinha (o "Agendado" continua sendo a transição da central, como
  na tela); em espera (`on_hold_*`) continua em espera. Conta como 1ª resposta (o técnico é da equipe), como a
  atribuição pela central. O aceite não confere conflito de agenda (as ações do técnico não conferem; a central vê
  no calendário).
- Definir o técnico na mão (`/assign`, `PATCH assignee_id`, `/take`, o "Atribuído" do menu) fecha as pendentes como
  `assigned`; colocar o técnico da oferta entre os outros técnicos da visita (`PATCH helper_ids`) fecha a dele como
  `assigned` (nota "A central incluiu o técnico na visita"). Se ele aceitou enquanto a central salvava a visita com a
  OS lida antes, o `PATCH` recebe 409 "A OS foi alterada por outra pessoa..." (`current_version`): mudar só a visita
  não muda a versão, e ele ficaria responsável e na visita ao mesmo tempo. Cancelar, resolver ou fechar a OS
  (`/transition` e o cancelamento pelo portal) fecha como `ticket_closed`. Desativar o técnico
  (`PATCH /technicians/{id}` ou `PATCH /users/{id}` com `is_active: false`) ou tirar dele o papel `technician` fecha
  as pendentes dele em todas as OS como `central` (nota "Técnico sem acesso ao app", autor = quem alterou); reativar
  não as traz de volta. Desde 25/11/2026, tirar o técnico de Ativo na operação (`POST /technicians/{id}/operational-status`)
  também fecha, com a nota "Técnico inativo na operação" ou "Técnico bloqueado na operação". Cada fechamento grava um
  `offer_cancelled` por OS e avisa a gestão e os técnicos afetados (o tempo real sai no commit da rota, inclusive nas
  de Técnicos e Usuários).
- Reenviar para quem já tem oferta pendente (ou vencida) da mesma OS **substitui** a anterior: a antiga vira
  cancelada com `cancel_reason: "replaced"`, sem evento próprio (o `offer_sent` traz `data.replaced`).
- Prazo vencido não tem rotina: a oferta continua gravada como pendente e o estado efetivo é `expired` quando
  `expires_at <= agora` (relógio do servidor). A vencida não conta em `open_offers` e não é fechada pelos ganchos
  (continua `expired`); a central ainda pode cancelá-la. `TicketDetail.next_offer_expires_at` traz o prazo mais
  próximo entre as pendentes no prazo, para a web reler a OS quando ele passa.
- O preço é dado de Pagamentos: ver as ofertas com os valores pede Pagamentos (Visualizar); mandar e cancelar pedem
  Editar. Quem não tem a tela vê só `TicketDetail.open_offers` (contador sem valores) e não recebe os `offer_*` do
  histórico.

**Estados** (`state`): `pending` | `expired` | `accepted` | `declined` | `cancelled`. Gravados (`OfferStatus`):
`pending`, `accepted`, `declined`, `cancelled`. `cancel_reason`: `central` (a central cancelou, ou o técnico ficou
sem acesso ao app) | `taken` (outro técnico aceitou) | `assigned` (a central definiu o técnico, ou pôs o técnico da
oferta na visita) | `ticket_closed` (OS cancelada, resolvida ou fechada) | `replaced` (trocada por uma oferta nova da
mesma OS).

**Central** (gestão, sempre dentro da fila de quem pede: OS de outra fila → 403 `QUEUE_FORBIDDEN`):
- `GET /tickets/{id}/offers` (Pagamentos em Visualizar) → `TicketOfferOut[]`, todas as ofertas da OS (também as
  fechadas e as substituídas), a mais nova primeiro (as de um mesmo envio, pelo nome do técnico).
- `POST /tickets/{id}/offers` (Pagamentos em Editar) `{technician_ids: uuid[1..10], amount, expires_at?, note?}` →
  **201** `TicketOfferOut[]` (as criadas, na ordem dos ids, sem repetir). `amount` aceita número ou texto
  (`"90.00"`); `expires_at` sem fuso vale como hora de Brasília. 422: "A OS já tem técnico: só dá para ofertar uma OS
  sem técnico", "Só dá para ofertar uma OS em aberto (não resolvida, fechada nem cancelada)", "O prazo para responder
  precisa ser no futuro", "Técnico não encontrado", "<nome> não é técnico de campo", "<nome> está sem acesso ao app:
  libere o acesso em Técnicos antes de ofertar", "<nome> já está na OS", "<nome> já tem valor pago nesta OS e não
  pode receber oferta dela" e, desde 25/11/2026, "<nome> está inativo e não recebe OS: <motivo>" (ou "bloqueado") e
  "<nome> está indisponível <período>" ("até 30/11", "de 20/12 a 05/01/2027"); validação com `label` "Técnicos",
  "Valor", "Prazo para responder" e "Recado". O envio
  trava a OS: dois envios juntos para o mesmo técnico viram uma troca (`replaced`); o índice único parcial é a rede de
  segurança (409 "Este técnico já tem uma oferta em aberto nesta OS").
- `POST /tickets/{id}/offers/{offer_id}/cancel` (Pagamentos em Editar, sem corpo) → `TicketOfferOut` (pendente ou
  vencida → `cancelled`/`central`; já cancelada: devolve como está). Já respondida pelo técnico: 422 "O técnico já
  respondeu esta oferta. Recarregue a OS."; oferta de outra OS: 404 "Oferta não encontrada".

`TicketOfferOut = {id, ticket_id, technician: {id, name}, amount: number, state, expires_at|null, note|null,
decline_reason|null, cancel_reason|null, viewed_at|null, scope_read_at|null, responded_at|null, created_by: {id,
name}|null, created_at}` (`amount` sai como número, como os outros valores da API: `90.0`; `scope_read_at`: quando o
técnico abriu o escopo no app, gravado no aceite; null na oferta não aceita e no aceite de app antigo).

**Técnico** (só papel `technician`; os outros: 403 "Sem permissão para esta ação"):
- `GET /me/offers` → `FieldOfferOut[]`, a mais nova primeiro: **todas** as pendentes no prazo e até 50 das que
  fecharam nas últimas 24 h (aceitas, recusadas, canceladas pelo `updated_at`; vencidas pelo `expires_at`). O limite
  é só das fechadas: o app tira do aparelho a oferta que não vem, e a pendente antiga não some atrás de fechadas mais
  novas. A substituída (`replaced`) não aparece (a nova aparece). Nas que não estão pendentes, o recorte da OS vem
  mínimo: sem escopo (`description: null`), sem formulários (`forms: []`) e sem bairro (`district: null`).
- `GET /me/offers/{id}` → `FieldOfferOut`; grava `viewed_at` na primeira vez (só a pendente no prazo) e a gestão
  recebe o `ticket.updated` com `offer.action: "viewed"`. Oferta de outro técnico: 404.
- `POST /me/offers/{id}/accept` (corpo opcional `OfferAccept {scope_read_at?}`) → `TicketDetail` da OS na visão do
  técnico (como o `GET /tickets/{id}` devolve a ele), já atribuída: agora vêm cliente, loja e endereço, e `my_payout`
  com o valor da oferta. Aceite repetido da oferta que já é dele (toque duplo, outro aparelho): 200 com a OS, sem
  mudar nada (a hora da leitura também não muda).
  - `scope_read_at`: quando o técnico abriu o escopo, no relógio do servidor (o app usa `serverNow`: o relógio do
    aparelho mais a diferença medida para o servidor); sem fuso, vale a hora de Brasília. Valor inválido vira null:
    a hora nunca recusa o aceite, e o aceite sem ela (app antigo) continua como antes. Só na passagem para aceita, a
    API grava `offer.scope_read_at = min(max(scope_read_at, criação da oferta), agora)` (relógio errado não põe a
    leitura antes da oferta nem no futuro). Nenhum erro novo.
- `POST /me/offers/{id}/decline` `{reason?: até 300}` (corpo opcional) → `FieldOfferOut` (`declined`). Recusa repetida:
  200 como está. Recusar não exige abrir a oferta.

`FieldOfferOut = {id, state, amount: number, expires_at|null, note|null, cancel_reason|null, viewed_at|null,
scope_read_at|null, responded_at|null, created_at, ticket: {id, code, title, description|null, service_type: {id,
name}|null, forms: [{name, required}], district|null, city|null, state|null, scheduled_start|null, scheduled_end|null,
estimated_minutes|null}}`.
Sem cliente, loja (nome, código, CNPJ), endereço, contato, recado da visita (`visit_note`), SLA, analista, etiquetas,
projeto nem valores de outros técnicos (a regra do convite: "só serviço, bairro e cidade, data e valor"). Sem agenda,
`scheduled_start` vem null ("data a combinar"); bairro, cidade e UF são os da loja (OS sem loja: null).
`ticket.estimated_minutes` (desde 2026-11-19, também no recorte mínimo): a duração estimada da OS (a do tipo de
serviço, copiada na abertura), null sem estimativa; o app mostra a duração ao lado da data e da hora.
`ticket.title` (também no recorte mínimo) sai sem o nome da loja, o código da loja (a partir de 3 caracteres), o nome
do cliente (também sem o sufixo da razão social: "Cliente Exemplo Ltda" tira "Cliente Exemplo"; Ltda, S.A., S/A,
EIRELI, ME, EPP), o nome do projeto e o nº do chamado do cliente (a partir de 3 caracteres), sem diferença de caixa ou
acento e só palavra inteira, junto com a preposição logo antes ("na Matriz"), os separadores que sobram (" · ", " - ",
"–", "|", ":", ","...), os parênteses e aspas que ficam vazios e o sinal solto nas pontas ("&", "+"): o
título automático da Nova OS é "<Tipo de OS> · <Localização>", e "Troca de PDV · Matriz" chega como "Troca de PDV".
Se sobrar menos de 3 caracteres, vem o nome do tipo de serviço (com o mesmo corte) ou "Atendimento técnico". O
título da OS em si não muda. `ticket.service_type.name` passa pelo mesmo corte (desde 2026-11-19: é o destaque do
cartão "Serviços" do app, e um tipo de serviço próprio de um cliente pode trazer o nome dele); se sobrar menos de 3
caracteres, "Atendimento técnico". O cadastro do tipo de serviço e o texto do grupo da web (`offerText`) não mudam.
`cancel_reason` (acréscimo ao contrato inicial) diz ao app por que fechou ("outro técnico aceitou" = `taken`).

**Erros do aceite e da recusa** (`{"detail": "...", "code": "..."}`):

| HTTP | code | detail | Quando |
|---|---|---|---|
| 409 | `OFFER_TAKEN` | Outro técnico já aceitou esta OS. | cancelada como `taken` |
| 409 | `OFFER_EXPIRED` | O prazo para responder esta oferta acabou. | pendente com `expires_at` vencido |
| 409 | `OFFER_CANCELLED` | A central cancelou esta oferta. | cancelada como `central` ou `replaced` (o app busca as ofertas de novo e acha a nova) |
| 409 | `OFFER_UNAVAILABLE` | Esta OS não está mais disponível. | cancelada como `assigned`/`ticket_closed`; a OS já tem técnico ou foi encerrada; o técnico tem valor pago nesta OS; aceite de uma oferta aceita cuja OS não é mais dele; o técnico saiu de Ativo na operação (desde 25/11/2026; ele nunca vê a situação) |
| 409 | `OFFER_ANSWERED` | Você já respondeu esta oferta. | aceitar a recusada ou recusar a aceita (acréscimo ao contrato inicial) |
| 422 | `OFFER_NOT_VIEWED` | Abra a oferta e leia o escopo antes de aceitar. | aceite sem `viewed_at` |

A ordem das conferências: o estado da oferta (aceita, recusada, cancelada), o prazo, a OS (em aberto e sem
técnico) e, só no aceite, a leitura e o valor pago do técnico nesta OS.

**Histórico** (eventos novos, só para quem tem Pagamentos: levam o valor; `HISTORY_ITEMS`):
- `offer_sent` (autor: quem mandou): `to_value` "90.00", `note` = recado, `data {amount: "R$ 90,00", expires_at,
  offers: [{id, technician_id, technician}], replaced?: [nomes]}`.
- `offer_accepted` (autor: o técnico): `to_value` "90.00", `data {offer_id, technician_id, technician, amount,
  scope_read_at}` (`scope_read_at`: a hora gravada na oferta, ISO, ou null; desde 2026-11-19).
- `offer_declined` (autor: o técnico): `to_value` "90.00", `note` = motivo, `data {offer_id, technician_id,
  technician, amount}`.
- `offer_cancelled` (autor: quem cancelou, definiu o técnico, incluiu o técnico na visita, desativou o técnico ou
  encerrou a OS; null no `taken`): `to_value` = motivo, `note` ("Cancelada pela central", "Técnico sem acesso ao
  app", "Outro técnico aceitou a OS", "A central definiu o técnico da OS", "A central incluiu o técnico na visita",
  "OS cancelada", "OS resolvida", "OS fechada"), `data {reason, offers: [{id, technician_id, technician, amount}]}`.
- O aceite também grava o `assigned` normal (autor: o técnico, `note` "Aceitou a oferta", `data.via = "offer"`), o
  `status_changed` da atribuição e os `payout_set` (o padrão do tipo de serviço, quando houver, e o valor da oferta).

**Tempo real.**
- Gestão: `ticket.updated` com `data {fields: ["offers"], offer: {action, technician_name|null, reason|null,
  sender_id|null}}`, interno e só da gestão, **sem valor**. `action`: `sent` | `viewed` | `accepted` | `declined` |
  `cancelled` (`viewed` é acréscimo ao contrato inicial). `technician_name` quando é um técnico só; `reason` = o
  `cancel_reason` no `cancelled` e o motivo do técnico no `declined`; `sender_id` = quem mandou a oferta
  (`created_by` dela) no `accepted` e no `declined`, para a web avisar também quem mandou sem ser o analista da OS
  (null nas outras ações). Vai a toda a gestão que vê a OS (com ou sem Pagamentos: não leva valor).
- Técnicos da oferta: `ticket.offer` com `audience.user_ids` = os técnicos afetados (só eles recebem), em `sent`,
  `accepted`, `declined` e `cancelled` (inclusive `taken`, `assigned` e `ticket_closed`). No app o evento chega como
  `{type: "ticket.offer", ticket_id, ticket_code, status: null, assignee_id: null, actor_id: null, version: null,
  occurred_at, data: {action}}`: sem versão (a oferta não muda a OS, e o app não descarta o aviso pela versão que já
  tem). O app repassa os `ticket.*`: ao receber, sincroniza e busca `GET /me/offers`.
- O aceite gera também o `ticket.assigned` normal (o técnico que aceitou recebe, como numa atribuição) e o
  `ticket.status_changed`.
- Push (o provedor ainda só registra no log): `ticket.offer` com `action: "sent"` avisa os técnicos da oferta ("OS
  para aceitar: OS-000123" · "Veja o valor e o escopo no app e responda").

**Na central (web).** Nenhuma rota nova; o que a tela usa:
- Aba Geral da OS sem técnico: o bloco "Ofertas" (`components/ticket/OffersCard.tsx`, chave `["ticket", id,
  "offers"]`) lista as ofertas (sem as `replaced`) com o técnico, o valor e a situação ("Vista às 14:41 · vence às
  15:30", "Recusou às 14:50: motivo", "Outro técnico aceitou"...), o "Cancelar" da pendente (com confirmação), o
  "Copiar texto para o grupo" e o "Ofertar com preço" (Pagamentos em Editar, OS em aberto e sem técnico; travado com
  alteração não salva, como a Situação). Os botões quebram a linha no celular. Nada disso entra no formulário da OS.
  Escolher o técnico na mão com ofertas em aberto mostra o aviso de que elas serão canceladas ao salvar. O
  "Cancelar" de uma oferta que já tinha fechado por outro motivo (lista velha; a API devolve como estava) avisa, em
  tom neutro, "Esta oferta já tinha sido encerrada: <motivo>" e, na `replaced`, que a oferta nova para o técnico
  continua como estava. A aceita mostra "Aceitou às 14:50 · escopo lido às 14:45" (sem a leitura, só o aceite).
- Aba Geral da OS com técnico (toda a gestão, sem valor, pelo `TicketDetail.accepted_offer`): embaixo do valor do
  técnico (`PayoutLine`, para quem tem Pagamentos), a linha `AcceptedOfferLine` "Aceitou a oferta pelo app às 14:50"
  com o chip "Escopo lido às 14:45" (noutro dia: "ontem às 18:10", "em 17/11 às 18:10"). Sem oferta aceita, a linha
  não aparece. Precisa do `accepted_offer` porque, com técnico, a Geral troca o bloco "Ofertas" pelo valor do técnico.
- Diálogo "Ofertar a OS com preço" (também no resumo da OS recém-criada): de 1 a 10 técnicos (`GET
  /technicians/suggest` com `exclude_ticket_id` e `limit=10`, mais a busca: `GET /technicians` com a tela Técnicos,
  senão os técnicos de `GET /users/assignable`; sem acesso ao app e já na OS aparecem travados, e desde 25/11/2026
  também Inativo e Bloqueado, com os chips e o motivo no título, e o indisponível nos dias da visita (do dia do início
  ao do fim, `unavailableBetween`: a mesma conta da API), com "Indisponível até 30/11"; o sugerido fora da
  disponibilidade informada ganha o chip âmbar "Fora da disponibilidade (sáb · tarde)"), o valor (começa no
  `technician_fee` do tipo de serviço), o prazo (sem prazo, 30 min, 1 h, 2 h, 4 h ou até o fim do dia; o `expires_at` é
  calculado no clique) e o recado. Depois do envio, o aviso "Oferta enviada" com "Copiar texto para o grupo". Sem
  texto de exemplo nem explicação fixa nos campos. Escopo ou recado que cita o cliente ou a loja (os nomes que a API
  tira do título: o do cliente também sem o sufixo da razão social e o código da loja a partir de 3 caracteres;
  palavra inteira, sem caixa nem acento) mostra "O escopo cita o cliente ou a loja, e o técnico lê o escopo antes de
  aceitar" (ou o mesmo aviso do recado, embaixo do campo).
  Na aba Geral o diálogo fica fora do bloco: se a OS ganha técnico ou sai de "em aberto" com ele aberto, ele continua
  (com o erro de um envio em andamento), diz "A OS já tem técnico: <nome>." ou "A OS não está mais em aberto." e trava
  o Enviar.
- Texto do grupo de técnicos (`offerText` em `components/new-ticket/invite.ts`): o tipo de serviço (sem ele,
  "Atendimento técnico"; nunca o título da OS, que pode trazer a loja), bairro e cidade, data (ou "data a combinar"),
  valor, para quem foi no app e "Aceite pelo app até HH:MM" (ou sem prazo). Nunca cliente, loja ou endereço. O
  convite antigo (Geral e Nova OS) segue a mesma regra do serviço.
- Cabeçalho da OS (toda a gestão, pelo `open_offers`): sem técnico e com oferta esperando resposta, o chip "Sem
  técnico" vira "Oferta enviada" / "N ofertas enviadas", em tom neutro. Sem Pagamentos, a Geral também mostra só
  esse contador, sem valores. O editor da OS (página e painel, com ou sem Pagamentos) relê o detalhe (`["ticket",
  id]`, exato) e a lista de ofertas 1 s depois do `next_offer_expires_at`, em etapas quando passa do teto do
  `setTimeout`; se a resposta ainda traz o mesmo prazo (relógio do computador adiantado), tenta de novo até 4 vezes,
  a cada 15 s. Trocar de OS ou fechar desarma.
- Histórico: os quatro `offer_*` (técnicos e valor no envio, valor e "escopo lido às HH:MM" no aceite, ou "escopo
  lido em 18/11 às 18:10" quando a leitura foi noutro dia, motivo na recusa, motivo no encerramento) e o `assigned`
  com `via: "offer"` ("assumiu a OS pela oferta"). No `offer_cancelled`, as notas
  "A central incluiu o técnico na visita" e "Técnico sem acesso ao app" viram "encerrou a oferta ao incluir o técnico
  na visita" e "encerrou a oferta: técnico sem acesso ao app".
- Tempo real: o `ticket.updated` com `fields` exatamente `["offers"]` (inclusive o `viewed`) recarrega só a OS
  (`["ticket", id]`: a lista de ofertas, o contador e o histórico); listas de OS, Início e lista de atribuição não
  (o aceite chega também como `ticket.assigned`, que recarrega tudo). O aceite e a recusa viram aviso para o analista
  da OS (sem analista, para a central toda) e para quem mandou a oferta (`sender_id` = usuário logado), sem o valor.
- Técnicos e Usuários: desativar um técnico sempre pede confirmação, que diz que as ofertas em aberto para ele são
  canceladas. Em Usuários, tirar o papel de técnico avisa o mesmo no texto do formulário.

## Notas fiscais dos técnicos (2026-11-18)

**Por quê.** O técnico parceiro emite a nota de serviço (no portal da prefeitura) pelos chamados do mês e envia pelo
app (aba Faturamento, no mês); a central confere em Pagamentos. A nota é opcional e nunca trava pagamento. O Field Control não tem
nota do técnico: segue-se o padrão dele "o colaborador envia pelo app, o escritório confere no painel", com o documento
com metadados do GLPI. Código: `services/invoices.py`, `api/routes/invoices.py`, `models/invoice.py` e, em
`services/storage.py`, `save_upload_in` e `sniff_document`.

**Dados.**
- Tabela `technician_invoices`: `technician_id`, `number` (até 30), `issue_date`, `amount`, `competence` (o mês do
  serviço, gravado como o dia 1; a API usa "AAAA-MM"), `note` (até 500), `status` (`pending` aguardando conferência,
  `checked` conferida, `rejected` recusada), `reject_reason`, `reviewed_at`, `reviewed_by_id`, o arquivo (`filename`,
  `content_type` real, `size_bytes`, `storage_key` em `media/invoices/{técnico}/`) e `client_upload_id` (a chave de
  idempotência do app, única por técnico).
- `ticket_payouts.invoice_id`: a nota que cobre aquele valor. Um valor fica em no máximo uma nota; uma nota cobre
  vários valores do mesmo técnico. A ligação é opcional.

**Rotas do técnico** (papel `technician`; gestão e cliente recebem 403). Tudo pede internet: o envio não entra na fila
offline (`docs/MOBILE_SYNC.md`).
- `GET /me/invoices?month=AAAA-MM` → `MyInvoice[]`, as da competência (sem `month`, todas, até 200), as mais novas
  primeiro. `MyInvoice = {id, number, issue_date, amount, competence, note, status, reject_reason, reviewed_at, filename,
  content_type, size_bytes, file_kind: "pdf"|"xml"|"image", download_url, payouts: InvoicePayoutRef[], payouts_total,
  created_at}`, com `InvoicePayoutRef = {payout_id, ticket_id, code, title, amount, status, concluded}`. Sem o nome de
  quem conferiu. Mês inválido: 422 "Mês inválido (use AAAA-MM)".
- `GET /me/invoices/payouts?month=AAAA-MM` (obrigatório) → `InvoicePayoutCandidate[] = {payout_id, ticket_id, code,
  title, amount, status, resolved_at, in_month, invoice: {id, number, status}|null}`. Primeiro os valores do mês (OS
  resolvida ou fechada, ou valor já pago; a data é a da conclusão, sem ela a do lançamento, no fuso da operação), com
  qualquer situação de nota; depois os de meses anteriores ainda a receber, de OS concluída e sem nota dele (`in_month`
  false). Por data, até 300. A ligação com nota de outro técnico conta como livre: no mês vem com `invoice` null, e
  entre as anteriores também aparece.
- `POST /me/invoices` (multipart): `file`, `number`, `issue_date` (AAAA-MM-DD), `amount` ("1234.56"), `competence`
  (AAAA-MM), `note`, `payout_ids` (UUIDs separados por vírgula) e `client_upload_id` (UUID do app, um por abertura da
  tela, repetido nas novas tentativas) → 201 `MyInvoice`. A mesma `client_upload_id` de novo (resposta perdida): 200 com
  a nota já gravada, sem gravar nada. Dois envios iguais ao mesmo tempo: 409 "Esta nota já foi recebida. Atualize a
  lista.".
- `DELETE /me/invoices/{id}` → 204. Só a própria (a de outro técnico: 404 "Nota fiscal não encontrada") e só enquanto
  a central não conferiu (422 "A central já conferiu esta nota: ela não pode mais ser apagada"); a recusada também. As
  OS ficam livres e o arquivo sai do disco depois do commit.

**Envio, nesta ordem** (422 com a mensagem). Tudo do banco é conferido antes de gravar o arquivo; se a gravação falhar
depois, o arquivo sai do disco. Um envio de cada técnico por vez (trava por técnico até o fim da transação).
1. Campos:
   - sem arquivo: "Escolha o arquivo da nota";
   - número, 1 a 30 caracteres sem os espaços das pontas: "Informe o número da nota", "O número da nota tem no máximo
     30 caracteres";
   - emissão, de 2000-01-01 até hoje no fuso da operação: "Informe a data de emissão", "Data de emissão inválida (use
     AAAA-MM-DD)", "A data de emissão não pode ser no futuro";
   - valor maior que zero, com ponto e até 2 casas: "Informe o valor da nota", "Valor inválido", "O valor da nota
     precisa ser maior que zero";
   - competência, de 2000-01 até o mês atual: "Informe a competência", "Competência inválida (use AAAA-MM)", "A
     competência não pode ser um mês que ainda não chegou";
   - "A observação tem no máximo 500 caracteres"; "Escolha até 200 OS por nota"; `client_upload_id` que não é UUID:
     "Envio inválido: atualize o app e tente de novo".
2. A mesma `client_upload_id` do técnico: 200 com a nota existente.
3. Até 20 notas por técnico em cada competência, contando as recusadas: "Limite de 20 notas por competência: apague
   as recusadas para enviar outra".
4. Número único entre as notas não recusadas do técnico, comparado sem espaços, em maiúsculas e sem zeros à esquerda
   ("01 234" = "1234"): "A nota nº 1234 já foi enviada". Outro técnico pode ter o mesmo número.
5. As OS escolhidas, travadas (`FOR UPDATE`): do técnico ("Uma das OS escolhidas não é sua", também para id inválido
   ou valor que não existe mais), com a OS resolvida ou fechada ou o valor já pago ("A OS-000123 ainda não foi
   concluída") e sem outra nota dele ("A OS-000123 já está na nota nº 1200" só cita nota do próprio técnico). Ligação
   com nota de outro técnico (não devia existir) conta como livre e é sobrescrita pelo envio, sem mostrar o número da
   nota do outro.
6. O tipo pelo conteúdo (`storage.sniff_document`, os primeiros 1024 bytes): PDF (`%PDF-`), XML (começa com `<` depois
   do BOM e dos espaços, sem ser HTML, SVG ou script) ou foto JPG, PNG ou WebP. Vazio: "O arquivo da nota está vazio";
   outro tipo: "Envie a nota em PDF, XML ou foto (JPG, PNG ou WebP)".
7. Até 10 MB: "Arquivo maior que 10 MB".

**Rotas da central** (Pagamentos: Visualizar para ver e baixar, Editar para conferir, desfazer e recusar; nenhum item
novo na matriz). A lista não segue a fila do analista: a nota é do técnico, não de uma OS (abrir a OS continua
obedecendo a visibilidade de cada um).
- `GET /technician-invoices?technician_id=&status=pending|checked|rejected&month=AAAA-MM&offset=` →
  `TechnicianInvoiceList = {items, summary, total_count}`. `month` é a competência.
  - `items`: `TechnicianInvoice` (`MyInvoice` + `technician: Ref` + `reviewed_by: Ref|null`), até 500 por vez, a partir
    de `offset` (inteiro ≥ 0, padrão 0; negativo ou acima de 2^63−1: 422).
  - Com `status=pending`, na ordem da fila: as mais antigas primeiro (pela data de envio, desempate por id). É o que a
    aba "A conferir" pede.
  - Sem `status`, ou com `checked` ou `rejected`: as mais novas primeiro.
  - `total_count` é o total do filtro (técnico, mês e situação), sem o offset: há outra página enquanto
    `offset + items.length < total_count`.
  - `summary = {pending, checked, rejected, pending_amount, checked_amount}` continua só com os filtros de técnico e mês
    (os contadores das abas).
  - Na web (Pagamentos › Notas fiscais), a aba "A conferir" pede `status=pending` e avisa quando `total_count` passa dos
    itens que vieram; as outras abas usam a lista sem `status` (as 500 mais novas). O CSV da aba junta as páginas pelo
    `offset`, uma depois da outra, até o `total_count`.
- `POST /technician-invoices/{id}/check` → `TechnicianInvoice`: aguardando vira conferida (`reviewed_at`,
  `reviewed_by`); já conferida fica como está; recusada, 422 "Nota recusada: o técnico envia outra".
- `POST /technician-invoices/{id}/uncheck` → volta a aguardar, sem `reviewed_*`; aguardando fica como está; recusada,
  422 (a mesma mensagem).
- `POST /technician-invoices/{id}/reject` `{reason}` (3 a 300 caracteres, sem os espaços das pontas) → recusada, com o
  motivo e `reviewed_*`, e as OS ficam livres. Só a que aguarda: conferida, 422 "Desfaça a conferência antes de
  recusar"; recusada, 422 "Esta nota já foi recusada". A recusa é final: o técnico apaga e envia outra (o número da
  recusada pode ser usado de novo). Na web, o "Avisar no WhatsApp" da recusada leva o motivo e termina em "Envie a nota
  corrigida pelo app, em Faturamento.".
- 404 "Nota fiscal não encontrada". A central nunca apaga nem edita a nota ou a ligação com as OS (ligação errada:
  recusa com o motivo) e não envia nota em nome do técnico.

**Arquivo.** `download_url` = `/api/v1/technician-invoices/{id}/download?token=` (rota pública com link assinado de
30 min: JWT `download` com `sub` "invoice:{id}" e `uid` de quem pediu), gerado só nas respostas de quem pode ver (o
técnico dono e quem tem Pagamentos). Token adulterado ou vencido: 401 "Link expirado"; de outra nota: 401 "Link
inválido"; nota apagada: 404 "Nota fiscal não encontrada"; arquivo sumido do disco: 404 "Arquivo não encontrado". A
foto abre na tela; PDF e XML baixam (`attachment`), sempre com `nosniff` e CSP `sandbox`, como os anexos da OS.

**Valores.** `PayoutLine.invoice = {id, number, status} | null` em `GET /payouts` e `GET /me/earnings` (só a nota do
próprio técnico do valor). Trocar o responsável da OS leva o valor não pago para o novo técnico sem a nota
(`invoice_id` volta a null; a nota fica com o técnico, sem aquela OS). A troca trava a OS e depois o valor de quem sai
(`FOR UPDATE`) e relê o valor do banco antes de passá-lo ao novo técnico: se o técnico que sai estiver enviando uma nota
com essa OS, a troca espera o envio terminar e a ligação sai do mesmo jeito; o envio que chega depois da troca recebe
422 "Uma das OS escolhidas não é sua". Ligação com nota de outro técnico nunca aparece (`GET /payouts`,
`GET /me/earnings`, candidatas) e não ocupa o valor. Remover o valor ou tirar o técnico da visita apaga a linha e a
ligação. Mudar o valor de um pagamento ligado continua permitido (a central vê a diferença). Pagar não depende da nota.
A situação de cada mês no Faturamento do app usa as notas do mesmo jeito (a ligação de cada valor com a nota do
próprio técnico e a recusa por competência): ver [Faturamento do app](#faturamento-do-app-2026-11-19).

**Privacidade (LGPD).** A nota traz CPF/CNPJ e endereço do técnico. Só o próprio técnico (as rotas `/me` sempre
filtram por ele) e quem tem Pagamentos veem; nada vai para o portal do cliente nem para outros técnicos. A nota
conferida fica guardada (documento fiscal: o técnico só apaga se a central desfizer a conferência); a que aguarda
conferência ou foi recusada, o técnico apaga, com o arquivo. Sem push, tempo real ou evento no histórico da OS: a
central vê a nota nova ao focar ou recarregar a tela, e o técnico vê a conferência ou a recusa ao abrir o
Faturamento ("Nota em conferência", "A pagar", "Nota recusada" com o motivo).

## Meu cadastro do técnico (2026-11-18)

**Por quê.** O técnico mantém o próprio cadastro no app (Perfil › Configurações; até 2026-11-19, Conta › Meu
cadastro, e `/meu-cadastro` continua abrindo as Configurações): foto, nome, celular (WhatsApp), e-mail de login,
endereço, cidade/UF, região que atende, onde recebe por chamado e o perfil técnico
([Perfil técnico](#perfil-técnico-2026-11-19)). Desde 25/11/2026 ([Cadastro V2](#cadastro-v2-2026-11-25)), também o
CPF, o RG, o nascimento, o telefone secundário, o endereço em partes, a mini biografia, os dados da empresa, o veículo,
a indisponibilidade e as **formas de recebimento** (chaves PIX e contas, uma preferencial, no lugar da chave PIX única),
nos mesmos grupos da ficha da central. A central é avisada na hora quando mudam as formas de recebimento, o e-mail, o
CNPJ, o nome ou o celular, e toda mudança, do app, da central, da aprovação da ficha ou do link do e-mail, fica no
histórico do cadastro. Motivo da senha e do histórico: uma conta invadida não pode desviar o pagamento. Código:
`services/my_profile.py`, `services/user_history.py`, `services/payout_methods.py`, `core/pix.py`, `core/payout.py`,
`api/routes/my_profile.py` e `models/user_change.py`.

**Quem muda o quê.**
- O técnico, pelo app: nome, celular, telefone secundário, RG, nascimento, mini biografia, veículo, indisponibilidade,
  cidade/UF, região, endereço (logradouro, número, complemento, bairro) e CEP sem senha; o CPF uma vez (enquanto está
  vazio); e-mail, dados da empresa e formas de recebimento (incluir, editar, tornar preferencial, excluir) com a senha
  atual; a foto; e o perfil técnico (ferramental, disponibilidade, transporte e CNH, aptidões e formação e, desde
  26/11/2026, as áreas de atuação), sem senha e sem a trava da senha provisória. Desde 26/11/2026, também os próprios
  documentos pessoais, certificações e o currículo, por rotas próprias (ver
  [Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26)).
- Só a central (Técnicos ou Usuários): grupo, cargo, acesso ao app, situação na operação, papel, serviços que faz,
  jornada, senha provisória e a correção do CPF. A central também muda os dados pessoais, o endereço e a empresa (sem
  senha). Até 25/11/2026 ela só via o perfil técnico e o veículo (`PATCH /technicians/{id}` ignorava esses campos);
  desde 26/11/2026 ela também os muda, com as regras do app e o carimbo `central`, e o app recebe `me.profile_changed`
  (ver [Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26)). Os textos livres de ferramentas e de certificações
  continuam só na ficha da homologação (não viram lista).
- Formas de recebimento: só o técnico cadastra e muda. A central vê (Pagamentos em Visualizar) e só remove (Pagamentos
  em Editar); `PATCH /technicians/{id}` ignora esses campos.

**Rotas do técnico** (papel `technician`; gestão e cliente recebem 403). Nada entra na fila offline: tudo pede internet
(a senha não fica guardada e o aviso tem de sair na hora). `GET /auth/me` e `UserOut` não mudam.
- `GET /me/profile` → `MyProfile {id, name, email, phone, job_title, team: Ref|null, home_city, home_state,
  coverage_area, address_line, address_district, address_zip, avatar_url, pix: PixInfo|null, tool_ids, availability,
  transport, skills, education, tech_profile_updated}`, com `PixInfo = {key_type, key, holder_name, updated_at}` (os
  campos do perfil técnico: ver [Perfil técnico](#perfil-técnico-2026-11-19)). Desde 25/11/2026, `MyProfile` traz
  também `email_pending`, `email_verified_at`, `email_link_sent_at`, `mail_enabled`, `phone_secondary`, `cpf`,
  `rg_number`, `rg_issuer`, `rg_state`, `birth_date`, `address_number`, `address_complement`, `bio`,
  `company_document`, `company_name`, `company_trade_name`, `vehicle_model`, `vehicle_plate`, `payout_methods` e
  `unavailability`; `pix` fica só para o app de antes (a forma preferencial quando ela é PIX). Ver
  [Cadastro V2](#cadastro-v2-2026-11-25). Desde 26/11/2026, também `area_ids` e `documents` (sem link), e as aptidões
  com `skill_id`: ver [Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26).
- As rotas do e-mail (`POST /me/profile/email/verification`, `DELETE /me/profile/email/pending`) e das formas de
  recebimento (`POST /me/profile/payout-methods`, `PUT …/{method_id}`, `POST …/{method_id}/preferred` e
  `POST …/{method_id}/remove`), todas respondendo o `MyProfile`: ver [Cadastro V2](#cadastro-v2-2026-11-25).
- `PATCH /me/profile` `MyProfileUpdate` (campo fora da lista: 422 "Campo não aceito"). Só o que vier no corpo muda:
  - `name`: 3 a 160 caracteres, espaços colapsados e NFC (null: "Informe seu nome completo"). Só letras (com acento),
    espaço, apóstrofo (' ’ ‘ ´ ʼ e o acento grave solto), hífen e ponto; recusa "www", "http" e endereço colado (duas
    letras, ponto e letra, como "site.com" e "wa.me"; iniciais como "J.R." passam): 422 "Use só letras no nome". O nome
    vai para os textos do grupo do cliente, o relatório e o portal. Vale só para o nome que vem no corpo: o app manda o
    nome só quando ele muda (e confere antes com a mesma regra), e os nomes antigos ficam como estão;
  - `phone`: 10 a 13 dígitos (aceita +55), volta "(11) 98888-7777" (null ou inválido: "Informe o celular com DDD");
  - `email`: em minúsculas, validado só quando vem (há logins de teste sem "@"; null: "Informe um e-mail válido");
  - `home_city`: 2 a 120, na grafia padrão da base (null: "Informe a cidade"); `home_state`: uma UF ("UF inválida");
  - `coverage_area` (até 1000), `address_line` (255, o logradouro) e `address_district` (120): vazio vira null;
  - `address_zip`: 8 dígitos, volta "00000-000" ("CEP com 8 dígitos"); vazio ou null tira o CEP;
  - desde 25/11/2026: `cpf`, `rg_number`, `rg_issuer`, `rg_state`, `birth_date`, `phone_secondary`, `address_number`,
    `address_complement`, `bio`, `company_document`, `company_name`, `company_trade_name`, `vehicle_model`,
    `vehicle_plate` e `unavailability` (regras e mensagens em [Cadastro V2](#cadastro-v2-2026-11-25));
  - `pix`: desde 25/11/2026, 422 "Atualize o app: a chave PIX agora fica em Configurações › Formas de recebimento" (a
    chave virou forma de recebimento, com rotas próprias; até 24/11/2026 era `{key_type, key, holder_name}`, e null
    tirava a chave);
  - `tool_ids`, `availability`, `transport`, `skills` e `education` e, desde 26/11/2026, `area_ids`: o perfil técnico,
    cada parte inteira e sem senha (ver [Perfil técnico](#perfil-técnico-2026-11-19) e
    [Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26));
  - `current_password` (até 256).
- Ordem do `PATCH`:
  1. Conta só o que muda de verdade (o mesmo celular ou a mesma cidade escritos de outro jeito não contam). Sem nada
     novo: 200, sem histórico e sem aviso. O CPF já gravado e diferente: 422 "O CPF já foi informado. Para corrigir,
     fale com a central pelo WhatsApp"; RG e empresa incompletos: 422 com a mensagem do grupo.
  2. E-mail novo (diferente do login e do pendente), desde 25/11/2026: envio de e-mail desligado, 422 "O envio de
     e-mail está desligado: para trocar o e-mail, fale com a central pelo WhatsApp"; endereço que não recebe
     mensagens, 422 "Este e-mail não recebe mensagens".
  3. E-mail ou dados da empresa mudando com `must_change_password` (a senha provisória da central: "Redefinir senha"
     em Técnicos, senha definida em Usuários ou ficha sem senha): 422 "Crie sua senha no app antes de mudar o e-mail,
     os dados da empresa ou as formas de recebimento". O app nem abre as Configurações nesse estado (pede a troca da
     senha antes). O resto do cadastro e o perfil técnico não passam por esta trava nem pelas duas seguintes.
  4. E-mail novo de domínio da empresa (`ENTRA_ALLOWED_DOMAINS`, o domínio exato): 422 "Use um e-mail que não seja da
     empresa". Não pede senha, porque é regra fixa. Quem já tem e-mail da empresa continua com ele, e a central pode
     definir esse e-mail em Técnicos.
  5. Senha atual (e-mail ou empresa mudando): sem `current_password`, 422 "Confirme com a sua senha atual para mudar o
     e-mail, os dados da empresa ou as formas de recebimento"; errada, 422 "Senha atual incorreta". A tentativa conta
     antes de conferir, no contador da troca de senha (5 em 15 min, somando as telas): passou disso, 429 "Muitas
     tentativas de confirmar a senha. Tente de novo em N minutos." com `Retry-After`, e o `POST /auth/change-password`
     também fica bloqueado.
  6. E-mail mudando, já com a senha certa: no máximo 10 conferências por hora por técnico (a 11ª: 429 "Muitas
     tentativas. Tente mais tarde." com `Retry-After`); e-mail de outro usuário ou de ficha pendente: 422 "E-mail já
     cadastrado". Sem a senha certa, ninguém descobre se um e-mail existe. CPF novo: no máximo 10 conferências por
     hora (429); de outro usuário, 409 `CPF_TAKEN` "Este CPF já está em outro cadastro".
  7. Grava com o histórico. Mudou a cidade ou a UF (não só a grafia): as coordenadas antigas de casa saem (vale também
     para o `PATCH /technicians/{id}` da central). Parte do perfil técnico que mudou: as colunas e o carimbo `{at, via:
     "app"}` dela. E-mail novo: fica em `email_pending` e o link de validação sai depois do commit.
  8. Depois do commit, o aviso `profile.changed`.
- Uma gravação por vez por técnico: antes do passo 1, o `PATCH` trava a linha do técnico (`SELECT … FOR UPDATE`, até o
  fim da transação) e relê o cadastro do banco. Outro `PATCH` do mesmo técnico que chega junto (a gravação seguinte do
  app quando a anterior passou dos 20 s, o técnico em dois aparelhos) espera e compara, carimba e monta o histórico
  sobre o que o primeiro gravou: um não apaga o carimbo nem o histórico do outro.
- Trocar o e-mail não encerra as sessões (a senha é a mesma). Desde 25/11/2026, o login só passa a ser o e-mail novo
  quando o técnico abre o link de validação (até lá, ele entra com o de antes); o e-mail do login com um pedido aberto
  cancela o pedido, sem senha.
- `POST /me/profile/photo` (multipart `file`; JPG, PNG ou WebP pelo conteúdo, até 2 MB) → `MyProfile`. O app manda a
  foto já recortada (quadrada) e reduzida (512 px). A anterior sai do disco quando nenhum outro usuário nem ficha de
  homologação usa.
- `DELETE /me/profile/photo` → `MyProfile`: tira a foto enviada e também a que veio do Field Control
  (`avatar_external_url`); sem foto, 200 sem histórico.

**Chave PIX** (`core/pix.py`; os mesmos formatos em `formatPixKey` de `constants.ts`). Desde 25/11/2026 são as regras
da chave de cada forma de recebimento PIX (`pix_key_type` e `pix_key`; erro na chave: 422 com `label` "Chave PIX";
vazia: "Informe a chave PIX"; o titular e as contas: ver [Cadastro V2](#cadastro-v2-2026-11-25)). No app (Configurações
› Formas de recebimento e a linha "Recebe no PIX" do Faturamento), a chave aparece mascarada por `maskPixKey` de
`constants.ts`, a mesma regra da coluna "Mascarada" com "•" no lugar de "*" ("CPF •••.456.789-••"). O extrato do
WhatsApp na web usa o mesmo texto mascarado (`payoutMethodText`) para todos os tipos de chave e para as contas.

| Tipo | Fica gravada | Mostra | Mascarada | Erro |
|---|---|---|---|---|
| `cpf` | 11 dígitos | 123.456.789-09 | `***.456.789-**` | "CPF inválido: confira os números" |
| `cnpj` | 14 caracteres em maiúsculas (aceita o alfanumérico) | 12.345.678/0001-95 | `12.345.678/****-**` | "CNPJ inválido: confira os números" |
| `email` | minúsculas, até 77 | como está | `t***@exemplo.com` | "E-mail inválido" |
| `phone` | "+55" e 11 dígitos (DDD sem zero e o número com o 9; 12 ou 13 dígitos começando com 55 perdem o 55) | +55 (11) 98888-7777 | `+55 (11) *****-7777` | "Celular inválido: use DDD e número, com o 9" |
| `random` | 8-4-4-4-12 em minúsculas (32 hexadecimais) | como está | `…4000` | "Chave aleatória inválida: copie a chave do app do seu banco" |

**Histórico do cadastro** (tabela `user_changes`): uma linha por gravação, `UserChange {id, created_at, via:
"app"|"central"|"ficha"|"link", actor: Ref|null, note: string|null, changes: [{field, from, to}]}` (`ficha`, `link`
e `note` desde 25/11/2026: a aprovação na Homologação, o técnico pelo link do e-mail e o motivo da situação na
operação), com o texto pronto para a tela:
- `name`, `email`, `phone`, `job_title`, `home_city`, `home_state`, `coverage_area`, `address_line` (o logradouro),
  `address_district`, `address_zip`: o valor como está;
- `team`: o nome do grupo; `is_active`: "Liberado" ou "Sem acesso" (até 24/11/2026, "Bloqueado": a migração trocou as
  linhas antigas); `role`: o rótulo do papel; `work_schedule`: "08:00–17:00, intervalo 12:00–13:00"; `services`: "12
  serviços";
- `pix`: a chave mascarada (`"CPF ***.456.789-**"`), null sem chave; `pix_holder`: o titular da conta (só nas linhas
  de antes de 25/11/2026; agora são `payout_methods` e `payout_preferred`);
- `avatar`: `to` "nova" na troca e null na remoção (`from` "anterior"); `password`: `to` "provisória" (Redefinir senha
  em Técnicos), "definida pela central" (Usuários), "criada no app" (o técnico trocou a provisória), "trocada no app"
  e, pelo link do e-mail, "criada pelo link do e-mail" ou "redefinida pelo link do e-mail";
- perfil técnico: `tools`, `availability`, `skills` e `education` com o que **saiu** em `from` e o que **entrou** em
  `to`, e `transport` de → para (ver [Perfil técnico](#perfil-técnico-2026-11-19));
- os campos do cadastro V2 (dados pessoais, empresa, veículo, e-mail pendente e validado, situação, formas de
  recebimento, indisponibilidade, `application`, `password_link`): ver [Cadastro V2](#cadastro-v2-2026-11-25);
- desde 26/11/2026, `areas` (como `tools`), `documents`, `internal_attachments` (sem Técnicos Editar, "***"), `favorites`
  e `ratings`, os quatro com a frase em `to`: ver [Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26).

E-mail e celular ficam em claro (a central desfaz uma troca indevida); chave PIX e conta, nunca. Gravam o histórico: o
`PATCH /me/profile`, o cancelamento da troca de e-mail, as rotas das formas de recebimento, a foto e o
`POST /auth/change-password` de técnico
(via app, autor o técnico); `PATCH /technicians/{id}`, `POST /technicians/{id}/reset-password`,
`POST /technicians/{id}/operational-status`, `POST /technicians/{id}/password-reset-link`, `POST`/`DELETE
/technicians/{id}/photo`, `DELETE /technicians/{id}/payout-methods/{method_id}` e o `PATCH /users/{id}` de técnico (via
central, com o autor); a aprovação da ficha (via ficha, autor: quem aprovou; a linha "Aprovado na homologação", e o
perfil técnico que vem da ficha entra sem linha própria); e o link do e-mail (via link: a senha nova e o e-mail
validado). A importação por planilha e a do Field Control não entram. Desde 26/11/2026, gravam também as rotas de
documentos (app e central), a avaliação do cliente e os favoritos (via central), e a aprovação põe na linha um item
`documents` por arquivo da ficha.

Na web (cadastro do técnico), a senha aparece como "Senha redefinida (provisória)", "Senha definida pela central",
"Senha criada no app" ou "Senha trocada no app" (e as duas pelo link do e-mail).

**Central.**
- `GET /technicians/{id}` (Técnicos, ver) → `TechnicianOut`; 404 "Técnico não encontrado" (também para quem não é
  técnico). Declarada depois das rotas fixas (`/regions`, `/nearby`, `/suggest`).
- `GET /technicians/{id}/changes?limit=50&before=&field=` (`limit` de 1 a 200; Técnicos, ver) → `UserChange[]`, do mais
  novo para o mais antigo (`created_at DESC, id DESC`). `field` (desde 25/11/2026; `^[a-z_]{1,40}$`, senão 422): só as
  linhas que mexeram nesse campo (a ficha usa `operational_status` para o histórico da situação).
  - Páginas: `before` = `"{created_at}|{id}"` da última linha recebida (o `created_at` como veio, ISO com fuso) traz
    as `limit` linhas seguintes, mais antigas, sem repetir nem pular (o id desempata as do mesmo instante). Sem
    `before`, ou vazio, as mais novas. Estragado (mais de 100 caracteres, separador errado, data sem fuso ou fora da
    faixa, id que não é UUID): 422 `{"detail": "Página do histórico inválida. Recarregue a ficha."}`. Desde 24/11/2026; a API
    de antes não tem o parâmetro: ignora e devolve as mais novas de novo.
  - Com Pagamentos (Visualizar ou Editar), como acima.
  - Com Técnicos e sem Pagamentos (`commercial.payouts` Sem acesso; `user_history.hide_payout`, até 24/11/2026
    `hide_pix`): o `from`/`to` de `pix`, `payout_methods` e `payout_preferred` vira `"***"` (null continua null) e os
    itens `pix_holder` das linhas antigas não vêm (a troca só do titular aparece como
    `{"field": "pix", "from": "***", "to": "***"}`). Na web, "Formas de recebimento alteradas", "Forma preferencial
    alterada" e, nas linhas antigas, "Chave PIX cadastrada", "Chave PIX alterada" ou "Chave PIX removida", sem valor e
    sem titular. A máscara vale em todas as páginas.
  - Na web (seção Histórico da ficha do técnico), páginas de 50: a vista começa com 10 linhas e cada "Ver mais" mostra mais 20,
    buscando a página seguinte quando as carregadas acabam, até a primeira linha (a troca antiga de PIX ou de e-mail
    continua ao alcance, mesmo com muitas linhas do salvar ao tocar). As páginas se juntam sem repetir linha, e o "Ver
    mais" some quando a página vem incompleta ou sem linha nova (com a API sem o `before`, nas 50 mais novas). Com a
    página seguinte em erro, o aviso com "Tentar de novo" fica no lugar do botão. O tempo real e o salvar da ficha
    releem as páginas já abertas.
- Formas de recebimento (desde 25/11/2026, no lugar da chave PIX única): `GET /technicians/{id}/payout-methods`
  (Pagamentos, ver) e `DELETE /technicians/{id}/payout-methods/{method_id}` (Pagamentos, editar), com o histórico via
  central e o aviso `["payout_methods"]`; `TechnicianOut.payout_methods_count` e `payout_changed_at`. Saíram
  `DELETE /technicians/{id}/pix` e `TechnicianOut.has_pix`/`pix_updated_at`. Ver [Cadastro V2](#cadastro-v2-2026-11-25).
- `GET /payouts?with_payout_methods=true` → `PayoutBoard = PayoutList + payout_methods: {technician_id:
  PayoutMethodSummary}` (a preferencial inteira e quantas formas): os técnicos das linhas e o do `technician_id`, só os
  que têm forma. Sem o parâmetro, `payout_methods: {}`. Até 24/11/2026 eram `with_pix` e `pix: {technician_id: PixInfo}`.
  `GET /me/earnings` não muda.
- Na web (Pagamentos), o extrato do WhatsApp (botão WhatsApp e "Copiar extrato") passa pelo endereço do wa.me e leva a
  linha "Forma de recebimento: {payoutMethodText}" ("PIX CPF •••.456.789-••", "Banco Exemplo ••••5678-9"), mascarada
  para todos os tipos de chave e para as contas, ou "Forma de recebimento: não cadastrada (cadastre no app, em Perfil ›
  Configurações › Formas de recebimento)". "Copiar PIX" copia a chave crua; "Copiar dados" copia a conta inteira com o
  titular.
- Na web, os textos que mandam o técnico cadastrar onde recebe citam o caminho do app, Perfil › Configurações › Formas
  de recebimento: o "Pedir no WhatsApp" de Pagamentos e da ficha do técnico ("Olá, {primeiro nome}! Cadastre onde quer
  receber no app Maxx Field, em Perfil › Configurações › Formas de recebimento, para receber pelos chamados.") e a linha
  do extrato.
- `POST /payouts/pay`: o `payout_set` do pagamento (`data.action: "paid"`) ganha `data.payout_method`, a forma
  preferencial mascarada daquele momento (`"PIX CPF ***.456.789-**"`, `"Banco Exemplo ****5678-9"`), quando o técnico
  tem forma; os eventos de antes de 25/11/2026 têm `data.pix`, e a web lê os dois.
- Rótulos dos erros de validação (`main.py`): `pix` "Chave PIX", `key_type` "Tipo da chave PIX", `holder_name`
  "Titular da conta", `home_city` "Cidade", `home_state` "UF", `coverage_area` "Região que atende",
  `address_district` "Bairro" e `address_zip` "CEP" (os do perfil técnico: ver
  [Perfil técnico](#perfil-técnico-2026-11-19); os do cadastro V2: ver [Cadastro V2](#cadastro-v2-2026-11-25)).

**Tempo real.** Depois do commit sai `{"type": "profile.changed", "user_id", "name", "actor_id", "actor_name",
"occurred_at", "data": {"fields": [...], "via": "app" | "central" | "ficha" | "link", "after_reset"?: {"by", "at"}}}`
(`audience.managers_only`; `ficha` e `link` desde 25/11/2026). Vai só para quem tem Técnicos ou Pagamentos; o técnico e
o cliente não recebem. `fields` usa os nomes crus do histórico (o titular das linhas antigas conta como "pix"). O nome
não começa com "technician." (a web mandaria o evento para o mapa).
- `after_reset` vai só na troca de e-mail (ou do pedido de troca), de forma de recebimento (`payout_methods`,
  `payout_preferred`, e o `pix` de antes) ou do CNPJ pelo app ou pelo link do e-mail, quando houve redefinição de senha
  pela central (linha do histórico via central com `password`) nas últimas 72 h: `by` é o nome de quem redefiniu
  ("Sistema" sem autor) e `at`, a hora (ISO). É só sinal: não bloqueia (quem redefiniu também soube a senha). O link
  de senha mandado pela central (`password_link`) não conta como redefinição.
- Na web, o sino avisa a troca pelo app das formas de recebimento, do e-mail (o pedido de troca), do CNPJ, do nome ou
  do celular (foto, endereço, senha, o resto do cadastro e o perfil técnico só atualizam as listas). A troca do destino
  do pagamento sai vermelha, com "Confirme com ele no grupo antes do próximo pagamento.", e "Ver" abre a ficha do
  técnico na seção do que mudou (Formas de recebimento só com Pagamentos). Com `after_reset`, o título termina em "logo
  depois de a senha ser redefinida por {by}" e o aviso fica vermelho, também na troca só de e-mail.
- `fields` traz também as partes do perfil técnico (`tools`, `availability`, `transport`, `skills`, `education`): ver
  [Perfil técnico](#perfil-técnico-2026-11-19). Desde 26/11/2026, também `areas`, `documents`, `internal_attachments`,
  `ratings` e `favorites` (sem aviso no sino: só atualizam as telas).
- Desde 26/11/2026, quando a mudança não vem do app (via central, ficha ou link) e mexe em algo que o app mostra, sai
  também `me.profile_changed`, só para o técnico e sem dados: ver [Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26).

**Aviso de privacidade.** `PRIVACY_VERSION` = "2026-12-02", o dia da publicação da Entrega 2 (antes, "2026-11-26",
o dia da publicação do cadastro V2, e "2026-11-20"; o `GET /public/onboarding/catalog` devolve a versão nova e a ficha
grava a do servidor no aceite). Na publicação, vale a data do dia, igual nos três lugares (publicada noutro dia que não
26/11/2026, a Entrega 2 sai com a data desse dia).
- O texto (`PRIVACY_NOTICE`) e a versão (`PRIVACY_VERSION`) ficam em `frontend/src/lib/constants.ts` e
  `mobile/src/lib/constants.ts`, cópias idênticas; `frontend/src/lib/onboarding.ts` só reexporta. Mudar o texto pede
  mudar a versão nos dois lados (as duas cópias e `backend/app/schemas/onboarding.py`), no mesmo dia.
- Formato "AAAA-MM-DD"; uma segunda versão no mesmo dia ganha ".2" ("AAAA-MM-DD.N"). As versões se comparam como texto.
  Para mostrar, `PRIVACY_DATE` = os 10 primeiros caracteres em "DD/MM/AAAA" ("26/11/2026"; um ".2" não aparece).
- A ficha da web compara a versão do servidor com a do pacote ao abrir, na última etapa e no envio: se a do servidor
  for mais nova, a página está velha, mostra "O aviso de privacidade mudou" com **Recarregar** e não envia. Por isso,
  publique a web antes da API, ou junto: com a API na frente, nenhuma ficha envia até a web nova entrar.
- O aviso cita as notas fiscais (número, valor, datas e o arquivo, que pode trazer CPF ou CNPJ e endereço, guardadas
  pelo prazo da legislação fiscal); o Elo (atendimentos dos últimos 12 meses: quantidade, chegada no horário, retornos
  e visitas perdidas, visto em Meu elo, com revisão de uma ocorrência pela central); desde a "2026-11-20", o perfil
  técnico, informado na ficha ou no app (aptidões, formação, ferramental, meios de transporte e CNH, e os dias e turnos
  disponíveis), que ajuda a central a escolher quem convidar para cada OS e que o técnico atualiza no app, em
  Configurações, e os registros das ofertas de OS no app (quando o técnico vê a oferta, abre o escopo e aceita ou
  recusa: `viewed_at`, `scope_read_at`, `responded_at`); e, desde a "2026-11-26", 11 seções na ordem: Quem trata seus
  dados, Quais dados (CPF, RG com órgão emissor e UF, nascimento, telefone secundário, a validação de que o e-mail é
  dele, mini biografia, veículo com modelo e placa, os dados da empresa, as formas de recebimento, chaves PIX e contas
  bancárias com o nome e o CPF ou CNPJ do titular, e os períodos de indisponibilidade), Para quê (o pagamento na forma
  marcada como preferencial), **Situação na operação** (ativo, inativo ou bloqueado, com o motivo, quem e quando; só
  quem está ativo recebe OS; a situação sozinha não tira o acesso ao app), Com quem compartilhamos (o envio dos e-mails
  e a consulta de CEP, que leva só o CEP; a instituição financeira no pagamento), **E-mails** (só mensagens do
  cadastro, automáticas e sem resposta), Localização (GPS), Notas fiscais, Elo, Por quanto tempo (a ficha reprovada
  fica 180 dias contados da última análise e pode ser reaberta nesse prazo; o registro dos e-mails, 180 dias) e Seus
  direitos (o CPF, depois de informado, só a central corrige); e, desde a "2026-12-02", os documentos enviados na
  ficha ou no app, ou pela central (documentos pessoais, certificações com a validade e o currículo), o perfil técnico também pela
  central, a seção **Avaliações e anexos internos** (só da equipe, fora do app e do Elo) e a retenção dos arquivos e das
  versões: ver [Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26). O texto final pede a revisão do dono ou do
  jurídico antes de publicar.
- No app (Perfil › Aviso de privacidade), a tela mostra o mesmo texto, só para leitura, com "Atualizado em
  {PRIVACY_DATE}": não grava ciência nem pede aceite de novo. Na versão nova, o cartão de Hoje avisa "Agora ele inclui
  documentos, currículo e avaliações." (na "2026-11-26": "Agora ele inclui RG, veículo, empresa e formas de
  recebimento."; na "2026-11-20": "Agora ele fala do seu perfil técnico e dos registros das ofertas de OS.").

## Perfil técnico (2026-11-19)

**Por quê.** O técnico informa no app (Perfil › Configurações, grupo Perfil profissional; até 24/11/2026, Atendimento) o
que ajuda a central a escolher quem chamar: o ferramental que tem, os dias e turnos em que está disponível, o
transporte e a CNH, as aptidões e a formação. Só ele muda; a central vê na ficha do técnico em Técnicos (desde
25/11/2026, nas seções do grupo Perfil profissional da página `/tecnicos/{id}`; antes, na aba **Perfil técnico**),
filtra a base e mantém o catálogo de ferramentas. Código: `services/tech_profile.py` (regras, textos e o sinal da sugestão), `schemas/tech_profile.py` (os
itens e o catálogo), `schemas/my_profile.py` (as listas inteiras), `services/my_profile.py`, `services/user_history.py`,
`api/routes/catalog.py` (seção "ferramental dos técnicos"), `services/technicians.py`, `services/suggestions.py` e
`services/onboarding.py`.

**Desde 26/11/2026** ([Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26)): a central também edita o perfil técnico
(`PATCH /technicians/{id}`, com as regras daqui e o carimbo `central`); as **Áreas de atuação** viram a sexta parte
(`area_ids`, carimbo `areas`, do catálogo de Configurações › Técnicos); as aptidões vêm do catálogo **Aptidões** (gravadas
`{skill_id, level, since}`; a entrada é `{skill_id, level}` ou, do app de antes, `{name, level}`; o "desde" fica pelo
id); o Ferramental passa a excluir o que nunca foi usado, o `GET` traz `applications` e `in_use` e o 409 ganha o código
`CATALOG_NAME_TAKEN`. O resto desta seção vale com essas trocas, marcadas onde mudam.

**Dados** (migração `f5a7c9e1b3d6`, depois de `e4b6d8f0a2c3`).
- `users` ganha colunas, todas NOT NULL com default (a importação do Field Control e os INSERT em lote não passam por
  elas):

  | Coluna | Default | Conteúdo |
  |---|---|---|
  | `tool_ids` | `[]` | ids (texto) do catálogo, ordenados pelo texto; inclui os desativados que já estavam marcados (ficam guardados) |
  | `availability` | `[]` | turnos `"dia:turno"` (`"sat:afternoon"`), sem repetir, na ordem da grade |
  | `transport_modes` | `[]` | meios de transporte, na ordem da lista |
  | `has_driver_license` | `false` | CNH (só vale com a parte `transport` informada) |
  | `skills` | `[]` | `[{name, level, since}]`, já ordenadas (desde 26/11/2026, `[{skill_id, level, since}]`) |
  | `education` | `[]` | `[{id, course, level, institution, start, end}]`, já ordenadas |
  | `tech_profile_stamps` | `{}` | `{parte: {at, via}}`, só das partes já informadas |

- Tabela `tool_catalog` (modelo `TechnicianTool`, em `models/catalog.py`): `id`, `name` (até 80, único exato:
  `uq_tool_catalog_name`), `is_active` (padrão true), `created_at` e `updated_at` (desde 26/11/2026, também `name_key`,
  único, e `used_at`). Começa com 20 ferramentas de TI de
  campo (`DEFAULT_TOOLS`): Alicate de corte, Alicate de crimpar, Alicate de inserção (punch down), Caneta óptica (VFL),
  Escada, Etiquetadora, Ferro de solda, Furadeira, HD externo, Jogo de chaves Phillips e fenda, Kit de limpeza,
  Lanterna, Localizador de cabos, Máquina de fusão de fibra óptica, Multímetro, Notebook com cabo console,
  Parafusadeira, Pendrive de instalação, Testador de cabo de rede e Trena.
- `ticket_offers.scope_read_at` (ver [Ofertas de OS](#ofertas-de-os-2026-11-18)).
- Backfill: os técnicos com ficha aprovada recebem a disponibilidade, o transporte e as aptidões da ficha, via "ficha"
  (o mapa de "Aprovação da ficha", abaixo, copiado na migração; `tests/test_tech_profile.py` confere a cópia). Só
  preenche quem ainda tem `tech_profile_stamps` vazio: rodar de novo não muda nada. Disponibilidade ou aptidões da
  ficha que não são lista (um texto JSON, um objeto, null) viram nada, como na aprovação (a migração lê o JSONB da
  ficha como texto, `::text`, e decodifica), e os nomes saem limpos como no serviço. O downgrade apaga o perfil técnico
  e o catálogo. Depois de rodar em produção (20/11/2026), o arquivo da migração mudou só nessas duas coisas do backfill
  e nas docstrings, sem schema: um banco que já está em `f5a7c9e1b3d6` não roda a migração de novo.
- Sem índice novo: os filtros varrem só os técnicos (GIN em `tool_ids`/`availability` se a base passar de dezenas de
  milhares de técnicos). As colunas JSONB se gravam sempre com objetos novos (`user.skills = [...]`): mudar a lista
  no lugar não grava.

**Valores e limites** (`services/tech_profile.py`; os rótulos e os limites são os mesmos de `lib/constants.ts`).
- Dias (`Weekday`): `mon` a `sun`. Turnos (`DayPeriod`), em horas do fuso da operação (a hora do fim não entra):
  `morning` manhã 06h–12h, `afternoon` tarde 12h–18h, `evening` noite 18h–24h e `night` madrugada 00h–06h **do
  próprio dia** (`sat:night` é sábado das 00h às 06h). São 28 turnos (`ALL_SLOTS`), na ordem da grade: de segunda a
  domingo; manhã, tarde, noite, madrugada. Não é a jornada (o turno com GPS) nem o `work_schedule` da central.
- Meios (`TransportMode`): `car` Carro, `motorcycle` Moto, `bicycle` Bicicleta, `public_transport` Transporte público,
  `ride_app` Carro de aplicativo, `on_foot` A pé.
- Nível da aptidão (`SkillLevel`): os da ficha, `basico` Básico, `intermediario` Intermediário, `avancado` Avançado.
- Nível da formação (`EducationLevel`): `high_school` Ensino médio, `technical` Técnico, `undergraduate` Graduação,
  `postgraduate` Pós-graduação, `certification` Certificação, `free_course` Curso livre.
- Limites: 200 ferramentas (também o tamanho do catálogo), 28 turnos (cada um com até 16 caracteres), 6 meios, 30
  aptidões (nome de 2 a 80), 20 cursos (curso e instituição de 2 a 120), meses de "1950-01" até o mês atual (o servidor
  aceita até o atual + 1: folga de fuso entre o aparelho e Brasília).
- Textos (nome da aptidão, curso, instituição e nome da ferramenta) se gravam limpos (`clean`): saem os caracteres de
  controle (categoria Cc, como U+0000) e de formatação (Cf: espaço de largura zero, BOM, marcas de direção como
  U+202E), e tab, LF, VT, FF e CR viram espaço; depois, NFC e espaços colapsados. O tamanho conta depois de limpar:
  nome só de invisíveis recebe a mensagem de vazio do campo ("Informe o nome da aptidão", "Informe o curso"…), e um
  U+0000 no curso sai do texto (200). A comparação sem acento e sem maiúsculas (`fold`: aptidão e formação repetidas,
  nome repetido no catálogo) limpa do mesmo jeito: "Lin<U+200B>ux" repete "Linux". A aprovação da ficha e a cópia da
  migração limpam igual, e o app também (`cleanText` e `foldName` em `mobile/src/lib/techProfileForm.ts`).
- Textos curtos, iguais na API e nas telas: "sáb · tarde", "seg a sex · manhã e tarde; sáb · manhã" (`slots_text` e
  `slotsText`), "Carro, Moto · com CNH" e "Nenhum · sem CNH" (`transport_text`), "02/2022 a 12/2023" e "desde 02/2024
  (em andamento)" (`education_period_text`).

**`GET /me/profile`** (papel `technician`) → `MyProfile` com o perfil técnico:
- `tool_ids`: só as ferramentas **ativas** do catálogo, na ordem do nome;
- `availability`: na ordem da grade;
- `transport: {modes, driver_license} | null` (null: nunca informou);
- `skills: [{skill_id, name, level, since}]` (até 25/11/2026, `{name, level, since}`; desde 26/11/2026, só as ativas do
  catálogo, com o nome atual dele), com `since` "AAAA-MM-DD" (o dia, em Brasília, em que a aptidão entrou no perfil): o
  "desde" mais novo primeiro, depois o nome;
- `education: [{id, course, level, institution, start, end}]`, meses "AAAA-MM", `end` null em andamento: os em
  andamento primeiro, depois o fim e o início mais novos, depois o curso;
- desde 26/11/2026, `area_ids`: as áreas de atuação ativas do catálogo, na ordem do nome;
- `tech_profile_updated: {tools, availability, transport, skills, education}` (desde 26/11/2026, + `areas`), cada uma
  `{at, via: "app" | "ficha" | "central"} | null` (null: nunca informada; `central` desde 26/11/2026).

```json
{
  "id": "…", "name": "Tecnico Alfa", "email": "tecnico.alfa@exemplo.com", "...": "...",
  "tool_ids": ["5b1e…", "9c40…"],
  "availability": ["mon:morning", "mon:afternoon", "sat:morning"],
  "transport": {"modes": ["car"], "driver_license": true},
  "skills": [{"skill_id": "3c1a…", "name": "Windows 10/11", "level": "intermediario", "since": "2026-11-12"}],
  "area_ids": ["7d2e…"],
  "education": [{"id": "1f0c…", "course": "Técnico em redes", "level": "technical",
                 "institution": "Escola Exemplo", "start": "2024-02", "end": null}],
  "tech_profile_updated": {
    "tools": {"at": "2026-11-19T14:02:11Z", "via": "app"},
    "availability": {"at": "2026-11-12T10:00:00Z", "via": "ficha"},
    "transport": {"at": "2026-11-12T10:00:00Z", "via": "ficha"},
    "skills": {"at": "2026-11-12T10:00:00Z", "via": "ficha"},
    "education": null,
    "areas": {"at": "2026-11-26T15:30:00Z", "via": "central"}
  }
}
```

**`PATCH /me/profile`** com `tool_ids`, `availability`, `transport`, `skills` ou `education` (desde 26/11/2026, também
`area_ids`) (`MyProfileUpdate`):
- Nenhuma parte pede `current_password`, e a senha provisória não trava (só e-mail, dados da empresa e formas de
  recebimento; até 24/11/2026, e-mail e PIX).
- Cada parte vem **inteira** e substitui a gravada: `[]` ou null limpa (menos `transport`). Só conta o que veio no
  corpo; o app manda uma parte por vez.
- A resposta é o `MyProfile` normalizado. Sem nada novo: 200, sem histórico, sem carimbo e sem aviso. A parte que muda
  de verdade ganha o carimbo `{at: agora, via: "app"}`.
- Uma gravação por vez por técnico (a trava da linha: ver "Ordem do `PATCH`" em
  [Meu cadastro do técnico](#meu-cadastro-do-técnico-2026-11-18)): duas partes gravadas juntas ficam as duas
  carimbadas (o transporte não volta null no `GET`), e o histórico de cada gravação sai do que a outra já gravou.

| Parte | Normaliza | Muda quando |
|---|---|---|
| `tool_ids` (ids de `GET /technician-tools`, até 200) | repetidos contam uma vez; id **desativado** é ignorado; os desativados já gravados ficam guardados (voltam se a central reativar) | o conjunto final (os enviados ativos mais os guardados desativados) é outro |
| `availability` (até 28) | sem repetir, na ordem da grade | o conjunto é outro; `[]` sem a parte informada não muda nada |
| `transport` (`{modes, driver_license}`, até 6 meios) | meios sem repetir, na ordem da lista | a parte nunca foi informada, ou (meios, CNH) mudou. `{modes: [], driver_license: false}` na 1ª vez é informação ("Nenhum · sem CNH"; no app, o "Nenhum" no fim dos meios) |
| `skills` (desde 26/11/2026, `[{skill_id, level}]` ou, do app de antes, `[{name, level}]`, casado pelo nome sem acento e sem maiúsculas; até 30 ativas, com até 60 no corpo: a regra dos limites em [Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26)) | o servidor põe o `since`: o da aptidão gravada de mesmo id fica, e a nova ganha hoje (dia de Brasília); desativada enviada é ignorada e as desativadas guardadas ficam (até 25/11/2026: pelo nome limpo, e o `since` ficava pelo nome) | o conjunto de (`skill_id`, nível) é outro |
| `area_ids` (desde 26/11/2026; ids de `GET /technician-areas`; até 40 no corpo) | repetidos contam uma vez; desativada enviada é ignorada; as desativadas guardadas ficam; até 20 ativas (a mesma regra dos limites) | o conjunto é outro |
| `education` (`[{id?, course, level, institution, start, end?}]`, até 20) | textos limpos; `end` vazio = null; item com o `id` de um curso gravado mantém o id; sem `id` (ou com um desconhecido), reaproveita o id de um gravado igual (curso, nível, instituição, início e fim) que nenhum outro item citou, senão ganha um novo | o conjunto de (id, curso, nível, instituição, início, fim) é outro |

Reordenar não é mudança. As comparações são as mesmas do histórico do cadastro (`tech_profile.wanted` e
`user_history.snapshot` usam `tool_set`, `slot_set`, `transport_key`, `skill_set` e `education_set`): a rota só grava
quando o histórico tem mudança, e uma comparação diferente devolveria 200 sem gravar.

```json
{"tool_ids": ["5b1e…", "9c40…"]}
{"availability": ["mon:morning", "mon:afternoon", "sat:morning"]}
{"transport": {"modes": ["car", "motorcycle"], "driver_license": true}}
{"skills": [{"skill_id": "3c1a…", "level": "avancado"}, {"skill_id": "8f42…", "level": "basico"}]}
{"area_ids": ["7d2e…", "a91b…"]}
{"education": [{"id": null, "course": "Técnico em redes", "level": "technical", "institution": "Escola Exemplo",
                "start": "2024-02", "end": null}]}
```

**Erros (422).** Os de validação vêm em `detail` como lista, com `msg` e `label`; a ferramenta que não existe vem como
`{"detail": "..."}`.

| Situação | Mensagem | `label` |
|---|---|---|
| id que não existe no catálogo | `{"detail": "Ferramenta não encontrada. Atualize a lista."}` | — |
| id que não é UUID | "Identificador inválido" | Ferramental |
| mais de 200 ferramentas, 28 turnos, 6 meios, 60 aptidões (até 25/11/2026, 30; desde 26/11/2026 o limite de 30 ativas é do serviço, `SKILLS_LIMIT`) ou 20 cursos | "No máximo N itens" | Ferramental, Disponibilidade, Meios de transporte, Aptidões, Formação |
| turno fora da grade | "Turno desconhecido: sat:lunch" (o primeiro da lista) | Disponibilidade |
| turno com mais de 16 caracteres (recusado antes, sem o valor na resposta) | "No máximo 16 caracteres" | Disponibilidade |
| `transport: null` | "Informe os meios de transporte" | Transporte |
| meio fora da lista | "Escolha uma das opções: …" | Meios de transporte |
| `driver_license` ausente / null | "Campo obrigatório" / "Informe sim ou não" | CNH |
| nome da aptidão com menos de 2 caracteres, depois de limpo | "Informe o nome da aptidão" | Nome |
| nome da aptidão com mais de 80 | "No máximo 80 caracteres" | Nome |
| nível fora da lista | "Escolha uma das opções: basico, intermediario ou avancado" (na formação, os 6 códigos) | Nível |
| aptidão repetida (desde 26/11/2026, pelo id ou pelo nome, no serviço: `{"detail", "code": "SKILL_REPEATED"}`) | "Aptidão repetida: Linux" (o nome do catálogo) | — |
| `skill_id` e `name` juntos, ou nenhum dos dois (desde 26/11/2026) | "Escolha a aptidão" | — |
| curso / instituição com menos de 2 | "Informe o curso" / "Informe a instituição" | Curso / Instituição |
| curso ou instituição com mais de 120 | "No máximo 120 caracteres" | Curso / Instituição |
| mês fora de AAAA-MM (mês de 01 a 12) | "Mês inválido: use AAAA-MM" | Início / Fim |
| mês antes de 1950-01 | "Confira o ano" | Início / Fim |
| mês depois do atual + 1 (Brasília) | "Use um mês até o atual" | Início / Fim |
| fim antes do início (início igual ao fim vale: curso de um mês) | "O fim não pode ser antes do início" | Formação |
| o mesmo `id` duas vezes, ou o mesmo curso, instituição (sem acento e sem maiúsculas), nível e início | "Formação repetida: Técnico em redes" | Formação |
| chave a mais num item (`since`, `added_at`…) ou no `transport` | "Campo não aceito" | — |

Desde 26/11/2026, as áreas e as aptidões do catálogo dão também os 422 com código `AREA_NOT_FOUND`, `AREAS_LIMIT`,
`SKILLS_LIMIT`, `SKILL_NOT_FOUND` e `SKILL_UNKNOWN_NAME` (ver [Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26)).

**Ferramental: o catálogo** (`api/routes/catalog.py`, seção "ferramental dos técnicos"; desde 26/11/2026, a mesma regra
das Áreas de atuação e das Aptidões, em `services/technician_catalogs.py`).

| Rota | Quem | Entrada | Resposta | Erros |
|---|---|---|---|---|
| `GET /technician-tools?active=` | a gestão e o técnico (`StaffUser`) | `active` (só a gestão: true as ativas, false as inativas; sem ele, todas) | 200 `TechnicianTool[] = [{id, name, is_active, technicians}]` (desde 26/11/2026, + `applications`, sempre 0, e `in_use`), em ordem alfabética (sem acento e sem maiúsculas) | 401; 403 (cliente) |
| `POST /technician-tools` | Configurações em Editar (`setup.settings`) | `{name}` (limpo, 2 a 80) | 201 `TechnicianTool`, já ativa, com `technicians: 0` | 422 "Informe o nome da ferramenta" (desde 26/11/2026, `{"detail"}`) / "No máximo 80 caracteres" (`label` "Nome"); 409 "Já existe uma ferramenta com este nome" (desde 26/11/2026, com o `code` `CATALOG_NAME_TAKEN`); 422 "O catálogo aceita até 200 ferramentas" (até 25/11/2026, ativas e inativas; desde 26/11/2026, "O catálogo aceita até 200 ferramentas ativas": só as ativas contam, e reativar também confere); 403 `MODULE_FORBIDDEN` |
| `PATCH /technician-tools/{tool_id}` | Configurações em Editar | `{name?, is_active?}` (null é ignorado; chave a mais: "Campo não aceito") | 200 `TechnicianTool` | 404 "Ferramenta não encontrada"; 409 nome repetido (a própria não conta); 422 nome; 403 `MODULE_FORBIDDEN` |
| `DELETE /technician-tools/{tool_id}` (desde 26/11/2026) | Configurações em Editar | — | 204 | 409 `CATALOG_IN_USE` "Esta ferramenta já foi usada: desative para tirar das escolhas"; 404 "Ferramenta não encontrada" |

- O técnico recebe só as ativas, com `technicians: null`, e o `active` é ignorado para ele. A gestão recebe em
  `technicians` quantos técnicos (papel técnico, ativos ou não) marcaram cada uma: a mesma regra do filtro `tool_id` de
  `GET /technicians`, cuja lista padrão mostra todas as situações (o número bate com o que o link abre).
- Cadastrar e renomear travam o catálogo até o fim da transação (`pg_advisory_xact_lock`; desde 26/11/2026, a trava
  por tabela de `technician_catalogs`) e só então conferem o nome repetido sem acento e sem maiúsculas ("Multimetro" =
  "Multímetro"; desde 26/11/2026, pelo `name_key`) e, no cadastro, o limite de 200: dois pedidos juntos com "Multímetro"
  e "multimetro" dão 201 e 409, e o catálogo com 199 recebe só mais uma. Só ativar ou desativar não trava (desde
  26/11/2026, só desativar: reativar trava e confere o limite, que passou a contar só as ativas). Os índices
  únicos (`uq_tool_catalog_name` e, desde 26/11/2026, `uq_tool_catalog_name_key`) ficam de reserva, com a mesma
  mensagem.
- Sem ordem manual. Até 25/11/2026, sem excluir; desde 26/11/2026, exclui só a ferramenta nunca usada (`in_use` falso;
  com uso, 409 `CATALOG_IN_USE`: desative). Renomear muda para todos (o técnico guarda o id). Desativar não mexe nos
  técnicos: a ferramenta some do app, da ficha (`tool_ids`/`tools` só trazem as ativas) e do filtro da web (que lista
  só as ativas), e volta para quem tinha marcado quando reativada. O `tool_id` de uma desativada, mandado direto na API (ou
  num link `?ferramenta=` antigo), ainda acha quem a tem guardada.
- Sem evento em tempo real: outra aba da central vê a mudança na próxima busca (até 1 min), e o app busca o catálogo
  ao abrir o Ferramental e guarda na memória por 10 min (puxar a tela busca de novo).
- Ferramenta que sumiu do banco (a API só exclui a nunca usada; fora disso, só apagando direto no banco) fica guardada
  nos técnicos como as desativadas, e o histórico do cadastro a mostra como "Ferramenta removida".
- Na web, Configurações › seção **Técnicos** › cartão **Ferramental**: a lista com Ferramenta, Técnicos ("{n}
  técnicos" abre `/tecnicos?ferramenta={id}`), Situação e Editar, a busca a partir de 13 ferramentas, "Nova ferramenta"
  e o diálogo com "Nome" e "Ativa". Com Configurações só em Visualizar, a lista fica sem os botões. Contra uma API sem
  estas rotas (404), o cartão mostrava "O servidor ainda não tem o ferramental. Tente de novo mais tarde.". Desde
  26/11/2026, o mesmo cartão (`TechCatalogCard`) serve também às Áreas de atuação e às Aptidões, com o Excluir da
  ferramenta nunca usada, e a rota que falta dá "Indisponível no momento. Tente de novo mais tarde.", com "Tentar de
  novo": ver [Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26).

**Central** (Técnicos, ver).
- `TechnicianOut`, na lista e no detalhe: `tool_ids` (só as ativas, na ordem do nome), `availability`, `transport`
  (null: nunca informou), `skills` (agora do perfil técnico, com o `since`), `education_count` e
  `tech_profile_updated_at` (a parte mudada por último; null: nada informado). `application_id` continua da ficha
  aprovada; `service_areas`, desde 25/11/2026, vem do cadastro (`users.service_areas`, copiadas da ficha na aprovação e
  na migração; vazias, as da ficha aprovada). Desde 26/11/2026, `service_areas` saiu: `area_ids` (as ativas) e, no
  detalhe, `areas`; `skills` traz o `skill_id` (ver [Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26)).
- Só no detalhe (`GET /technicians/{id}` e as respostas de um técnico: `PATCH`, foto, redefinição de senha e criação;
  null na lista): `tools: Ref[]` (as ativas, em ordem alfabética), `education` e `tech_profile_updated` (as cinco
  datas; desde 26/11/2026, seis, com `areas`).
- `GET /technicians` filtra por `tool_id` (quem marcou a ferramenta; id inválido: 422 "Identificador inválido"), `day`
  (`mon` a `sun`) e `period` (`morning`, `afternoon`, `evening`, `night`), cada um opcional: os dois juntos, aquele
  turno daquele dia; só o dia, qualquer turno dele; só o turno, em qualquer dia. Quem nunca informou a disponibilidade
  não entra quando há `day` ou `period`. Valor fora da lista: 422 "Escolha uma das opções: …" (`label` "Dia" /
  "Turno"). Os filtros entram no `X-Total-Count`.
- Até 25/11/2026, `PATCH /technicians/{id}` não editava o perfil técnico (ignorava esses campos, como qualquer campo
  desconhecido). Desde 26/11/2026 edita (Técnicos E), com as regras e as mensagens daqui, o carimbo `central` e a trava
  do app: ver [Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26).
- Custo: +1 consulta (o catálogo, até 200 linhas) por chamada, e só quando algum técnico da página marcou ferramenta
  (desde 26/11/2026, o mesmo para os catálogos de aptidões e de áreas, mais a certificação vencendo e as avaliações).
- Na web (Técnicos), desde 25/11/2026 a ficha é a página `/tecnicos/{id}`, e o perfil técnico fica nas seções do grupo
  **Perfil profissional** (Dias e horários, Transporte, Formação, Aptidões e Ferramental; até 24/11/2026, a aba
  **Perfil técnico** do diálogo). Cada parte aparece com a data ("Informado pelo técnico em 19/11/2026", "Da ficha da
  homologação, 12/11/2026" ou "Não informado"): a grade de 7 dias × 4 turnos ("{n} de 28 turnos"), o ferramental, o
  transporte com "Com CNH" ou "Sem CNH" (e o veículo), as aptidões com o nível e "desde 11/2026", a formação com o
  período e as áreas da homologação com o link para a ficha (desde 26/11/2026, as seis seções são editáveis com Técnicos
  E, com "Informado pela central em …", e a seção Áreas de atuação toma o lugar das áreas da homologação). A lista
  ganha os filtros "Ferramenta", "Disponível no dia" e "Disponível no turno" (com dia ou turno, o aviso "Só quem
  informou a disponibilidade no app."; os filtros ficam na URL, como `?ferramenta={id}`) e, no CSV, as colunas
  `ferramental`, `disponibilidade`, `transporte`, `cnh`, `aptidoes` e `perfil_tecnico_atualizado_em` (desde 26/11/2026,
  os filtros e as colunas novas da lista: ver [Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26)).
  Os nomes do ferramental vêm do catálogo (a lista só traz os ids): enquanto ele carrega, o Exportar fica desligado;
  com erro, avisa "Não deu para carregar o ferramental", busca de novo e não baixa.

**Histórico do cadastro** (`services/user_history.py`).
- `tools`, `availability`, `skills` e `education` (`DELTA_FIELDS`) gravam o que **saiu** em `from` e o que **entrou**
  em `to` (null: nada), e não o de → para:
  - `tools`: os nomes, em ordem alfabética, separados por ", ";
  - `availability`: os turnos em texto curto (`slots_text`);
  - `skills`: "Linux (Básico)", em ordem alfabética, separados por ", " (desde 26/11/2026, pelo nome atual do catálogo;
    `areas`, do mesmo jeito que `tools`);
  - `education`: "Técnico em redes · Escola Exemplo · Técnico · desde 02/2024 (em andamento)", pelo início, separados
    por "; ";
  - lista com mais de 10 itens: os 10 primeiros e " e mais N" (a disponibilidade já sai curta, sem esse corte).
- `transport` segue de → para: "Carro, Moto · com CNH"; null: não informado.
- Exemplos: `{"field": "tools", "from": "Furadeira", "to": "Escada, Multímetro"}`,
  `{"field": "availability", "from": "seg · madrugada", "to": "sáb · tarde e noite"}`,
  `{"field": "transport", "from": null, "to": "Carro, Moto · com CNH"}`,
  `{"field": "skills", "from": "Linux (Básico)", "to": "Linux (Intermediário)"}`.
- A aprovação da ficha não grava linhas do perfil técnico (desde 25/11/2026, grava só a linha `application` "Aprovado
  na homologação (HOM-…)", via ficha). Na web: "Ferramental: incluiu Escada, Multímetro" e "Ferramental: tirou
  Furadeira" (uma linha cada); "Transporte: não informado → Carro, Moto · com CNH". Rótulos: Ferramental,
  Disponibilidade, Transporte, Aptidões e Formação (`USER_CHANGE_LABEL`).
- Cada envio do salvar ao tocar é uma linha (os toques de 0,6 s vão juntos), e o histórico cresce rápido: a central
  chega até a primeira linha pelo `before`, no "Ver mais" da seção Histórico (ver "Central" em
  [Meu cadastro do técnico](#meu-cadastro-do-técnico-2026-11-18)).

**Tempo real.** O `profile.changed` de sempre (só para quem tem Técnicos ou Pagamentos), com as partes em `data.fields`
(`"tools"`, `"availability"`, `"transport"`, `"skills"`, `"education"` e, desde 26/11/2026, `"areas"`) e `via: "app"`
(desde 26/11/2026, também `central`, e o técnico recebe `me.profile_changed`). **Sem aviso no sino** para
essas partes. Com um evento só de partes do perfil técnico, a web relê a base técnica (`["technicians"]`: a lista, a
ficha aberta e o histórico), as sugestões quando mudou a disponibilidade e as contagens do catálogo quando mudou o
ferramental; os outros eventos continuam relendo tudo o que depende do cadastro.

**Aprovação da ficha** (`services/onboarding.approve`, com `tech_profile.from_ficha`). O técnico criado já vem com o
perfil técnico da ficha, carimbado "ficha" com a hora em que a ficha chegou, sem linha própria no histórico (o mesmo
mapa da migração; o resto do que a ficha coletou, desde 25/11/2026: ver [Cadastro V2](#cadastro-v2-2026-11-25)):

| Parte | Da ficha |
|---|---|
| Disponibilidade | a união dos códigos: `dias_uteis_manha`, `dias_uteis_tarde` e `dias_uteis_noite` → de segunda a sexta naquele turno; `sabado` e `domingo_feriado` → manhã, tarde e noite do dia; `plantao` → os 28 turnos. Código desconhecido é ignorado, e o feriado (sem equivalente) se perde |
| Transporte | com veículo, `carro` → `car` e `moto` → `motorcycle` (`outro` ou sem tipo: nenhum meio); a CNH da ficha. Só conta como informado com algum meio ou com CNH |
| Aptidões | as de nível válido, com o nome limpo (de 2 a 80), sem repetir o nome (fica a primeira), até 30; `since` = o dia (Brasília) em que a ficha chegou (desde 26/11/2026, pelo `skill_id` da ficha: `{skill_id, level, since}`) |
| Áreas de atuação (desde 26/11/2026) | os ids da ficha, sem repetir, até 20 (carimbo `areas`) |

Parte vazia fica sem carimbo (não informada). O ferramental e a formação começam vazios: os textos livres de
ferramentas e de certificações da ficha não viram lista. A ficha pública (`cadastro-tecnico`) não mudou nesta entrega
(a de 25/11/2026 trouxe os campos novos e as aptidões em cartões; a de 26/11/2026, as áreas e as aptidões do catálogo e
os arquivos depois do envio).

**Sugestão de técnicos** (`services/suggestions.py`). Com horário na OS, a API calcula uma vez os turnos que a visita
toca (`visit_slots`: `[início, fim)` no fuso da operação, com o fim informado, a estimativa ou 60 min; fim igual ou
antes do início: o turno do início; até 7 dias). Para cada técnico com disponibilidade informada:
- todos os turnos da visita dentro dela: +2 pontos (`AVAILABILITY_INSIDE_POINTS`), sem motivo (não disputa espaço com
  "Livre no horário");
- algum fora: −6 (`AVAILABILITY_OUTSIDE_POINTS`, um peso bem menor que os −40 de "Ocupado no horário") e o motivo
  "Fora da disponibilidade (sáb · tarde)", com os turnos que faltam (sexta das 23h à 01h, com só "sex · noite"
  informado: "Fora da disponibilidade (sáb · madrugada)");
- sem disponibilidade informada (também quem desmarcou tudo) ou OS sem horário: neutro (0, sem motivo).

Nunca tira ninguém da lista; a vaga dos favoritos continua e o elo continua fora da conta. `TechnicianSuggestion` ganha
`availability: "inside" | "outside" | null` e `availability_gaps` (os turnos fora, na ordem da grade), em
`GET /technicians/suggest` e `GET /tickets/{id}/technician-suggestions`. Zero consulta a mais. Os pesos são um palpite
inicial, como os limites do elo. Na web, o chip âmbar "Fora da disponibilidade (…)", com o título "Pela disponibilidade
que o técnico informou no app", aparece nas sugestões e no diálogo de oferta.

**Publicação.** A migração roda antes de a API nova atender. A web e a API sobem juntas, a web segundos antes (a regra
do `PRIVACY_VERSION`; nesses segundos, a API velha ignora os filtros novos, e o cartão do Ferramental e o gráfico da
ficha mostram erro). O app sobe depois da API: `MyProfileUpdate` recusa campo desconhecido, e o app novo com a API velha
receberia 422 "Campo não aceito"; nas telas, ele trata o servidor antigo ("Indisponível no momento" / "O servidor
ainda não tem esta parte do cadastro. Tente de novo mais tarde."). A API nova com o app velho funciona. Publicado
noutro dia que não 19/11/2026, a versão do aviso vira a data do dia ("AAAA-MM-DD"), nos três lugares, no mesmo dia.
Subiu em 20/11/2026 (a versão do aviso é "2026-11-20"). As correções que vieram depois (24/11/2026) são só
código, sem migração nova: o `before` do histórico do cadastro, o `invoices` dos meses do Faturamento, o cursor "fora da faixa" do
`/me/history`, as travas do `PATCH /me/profile` e do catálogo, o 422 dos erros do banco da classe 22, os limites por
item e a limpeza dos invisíveis. A web e o app novos funcionam com a API de 20/11/2026 (sem o `before`, a ficha mostra
as 50 linhas mais novas do histórico; sem o `invoices`, o mês sem valores fica sem cartão e abre pelo "Outro mês"), e
a API nova funciona com a web e o app de antes (o campo novo é ignorado; o parâmetro novo é opcional).

**Privacidade (LGPD).** Só o próprio técnico e a gestão com Técnicos veem o perfil técnico (o aviso `profile.changed`
vai também a quem tem Pagamentos, só com os nomes das partes); o cliente, o portal e os outros técnicos nunca. O aviso
de privacidade cita o perfil técnico desde a versão "2026-11-20".

## Elo dos técnicos (2026-11-18)

**Por quê.** O técnico ganha um elo (na interface, "Elo" com a medalha: um hexágono com o emblema da faixa, a mesma
arte na web e no app, em `LEVEL_MEDAL_*` de `lib/constants.ts`) pela quantidade e pela qualidade dos
atendimentos: Bronze, Prata, Ouro e Diamante. É só reconhecimento: o elo não muda a pontuação nem a ordem das
sugestões. Código: `services/technician_levels.py`, `api/routes/technician_levels.py`,
`models/technician_level.py` e `schemas/technician_level.py`. Na API os valores ficam em inglês
(`LevelTier` = `bronze` | `silver` | `gold` | `diamond`).

**Arquivado na ativação do elo por pontos** (Etapa 2, ver
[Elo por pontos: abertura e ativação](#elo-por-pontos-abertura-e-ativação)). Vale o que está abaixo até a ativação.
Depois dela, a categoria vem do livro de pontos: o selo das listas e das sugestões, `GET /me/level` (os mesmos campos,
com as métricas dos 12 meses só lidas e critérios, faixas e ocorrências vazios) e `GET /technicians/{id}/level` (mais
`archived` e `points`). Nada mais grava a conta: a rotina "Elos dos técnicos" continua e devolve 0, a lista e as
sugestões não recalculam, e `POST /technicians/levels/refresh`, `POST /technicians/{id}/level/waivers` e
`DELETE /technicians/{id}/level/waivers/{waiver_id}` dão 409 `LEVEL_ARCHIVED` "O elo de 12 meses foi arquivado: a
categoria vem dos pontos". As tabelas ficam como estavam.

**O que conta** (janela rolando de 365 dias até agora, "últimos 12 meses"):
- Atendimento (`services`): OS distintas resolvidas ou fechadas, concluídas na janela, com visita (chegada
  registrada ou OS migrada do Field Control), em que o técnico foi o responsável (`as_assignee`) ou outro técnico da
  visita (`as_helper`, sem contar duas vezes quem também é o responsável). As OS do Field Control entram.
- Atendimento medido (`measured`): os mesmos, só como responsável e só OS deste sistema (`legacy` nulo). A qualidade
  é medida nele: nas OS migradas a agenda sem hora virou 08:00 e o Field Control não trouxe reaberturas nem os
  motivos das improdutivas.
- Chegada no horário combinado: medidos com agenda e chegada (`arrivals`). Atraso (`late`) é chegar mais de 30 min
  depois do horário agendado (a regra do "Atrasada", `field.SCHEDULE_TOLERANCE`); `on_time` = `arrivals` - `late`.
  OS sem horário agendado não entram (atraso de despacho é da central). Não é o prazo de chegada do SLA.
- Retorno (`reworks`): reabertura (`status_changed` para `reopened`) de OS **deste sistema** (`legacy` nulo) resolvida
  ou fechada na janela, até 30 dias depois da conclusão reaberta (a última `status_changed` para `resolved` antes
  dela). Reabrir a cancelada não conta. A OS migrada do Field Control reaberta não conta, nem a concluída aqui depois da
  migração: ela não entra na base (`measured`).
- Visita perdida (`lost`): visita improdutiva **em OS deste sistema**, na janela, cujo motivo está **hoje** com
  responsabilidade `technician` (vale a classificação atual do catálogo, como no relatório de violações). `visits` =
  `measured` + `lost`, as duas pontas só com OS deste sistema.
- Atribuição dos eventos: o `data.technician_id` gravado no evento (daqui em diante); sem ele, o autor da conclusão
  (retorno) ou do registro (visita perdida), se for técnico; senão, o responsável atual da OS.
- Não contam: ofertas recusadas, cancelamentos, tempo na loja, formulários e assinatura (já travam a conclusão),
  violação de SLA, despesas, favoritos, "nova OS na mesma loja" (reincidência) e dados do Field Control na qualidade.

**Faixas** (`TIERS` no serviço, devolvido em `tiers`; as telas não repetem os números). Taxas só com 5 casos ou mais:
abaixo disso, "Ainda sem dados suficientes" e o critério conta como cumprido. A comparação é em inteiros
(`100*on_time >= meta*arrivals`, `100*reworks <= limite*measured`, `100*lost <= limite*visits`); a chegada no horário
aparece arredondada para baixo e as outras taxas para cima, e o número mostrado nunca contradiz o "cumprido".

| Faixa | Atendimentos | Medidos | Chegada no horário | Retorno | Visitas perdidas |
|---|---|---|---|---|---|
| Bronze | 0 | 0 | - | - | - |
| Prata | 15 | 0 | 80% ou mais | até 10% | até 8% |
| Ouro | 50 | 15 | 90% ou mais | até 5% | até 4% |
| Diamante | 120 | 30 | 95% ou mais | até 3% | até 2% |

Faixa calculada = a mais alta com todos os critérios cumpridos. **Carência** de 30 dias: sobe na hora; se a calculada
ficar abaixo da faixa em vigor, a faixa fica e começa o risco (`at_risk_since`); com 30 dias seguidos abaixo, desce
direto para a calculada (`tier_since` = agora); voltando a cumprir, o risco sai. No primeiro cálculo, vale a
calculada. Todo técnico começa no Bronze; quem tem só histórico do Field Control chega no máximo à Prata até ter
atendimentos medidos.

**Desconsiderar.** A central (Técnicos em Editar) pode desconsiderar uma ocorrência do técnico, com motivo: o atraso
vira chegada no horário; o retorno e a visita perdida deixam de contar. Fica registrado quem, quando e o motivo
(tabela `technician_level_waivers`, uma por ocorrência). O técnico não vê as desconsiderações nem as notas.

**Dados.** `technician_levels` (uma linha por técnico; sem linha, Bronze): `tier`, `computed_tier`, `tier_since`,
`at_risk_since`, `metrics` (JSONB com `window_start`, `window_end`, `services`, `as_assignee`, `as_helper`,
`measured`, `arrivals`, `late`, `reworks`, `lost`, `waived`) e `computed_at`. Caem junto com o usuário. Índice parcial
`ix_ticket_events_reopened` (a consulta dos retornos usa o mesmo predicado escrito por extenso). Sem backfill.

**Quando recalcula.** A rotina periódica (`app.main`, "Elos dos técnicos", a cada 10 min sob a trava) refaz todos
quando a conta mais antiga tem 6 h ou mais, ou quando falta algum técnico (inclusive inativos). A lista de Técnicos e
as sugestões calculam todos quando falta a conta de algum técnico, inclusive inativos (primeiro uso, técnico novo, ou só
a conta solta que o app gravou com `GET /me/level`). Um cálculo por vez (`pg_try_advisory_xact_lock`, sem esperar): quem
chega junto lê o que está guardado. `GET /me/level`, `GET /technicians/{id}/level`, desconsiderar e voltar a contar
recalculam o técnico na hora, mas só regravam a linha quando faixa, risco ou números mudam: o `computed_at` da resposta
é a hora do cálculo, e o da linha, o da última gravação. Mudar a responsabilidade de um motivo de improdutiva
(`PATCH /unproductive-reasons/{id}`) marca todos para a próxima rodada. Fora isso, a lista e as sugestões só leem a
conta guardada (até 6 h de atraso).

**Eventos.** A visita improdutiva (`unproductive_visit`) grava `data.technician_id` (o responsável da OS, também
quando a central registra) e a reabertura de OS resolvida ou fechada (`status_changed` para `reopened`) grava
`data.technician_id` do responsável no momento. Só no histórico: o tempo real não muda.

**Rotas.**
- `GET /me/level` (papel `technician`; gestão e cliente: 403) → `MyLevel {tier, since, at_risk: LevelRisk|null,
  computed_at, metrics: LevelMetrics, criteria (os da faixa em vigor; vazio no Bronze), next: {tier, criteria}|null
  (null no Diamante), tiers, rules, occurrences (as que contam, as mais recentes primeiro, até 30),
  occurrences_total}`. Só o do próprio técnico: sem outros técnicos, ranking, notas da central ou desconsiderações.
- `GET /technicians/{id}/level` (Técnicos, ver) → `TechnicianLevelDetail` = `MyLevel` + `technician: Ref`,
  `computed_tier`, `waived`, `technician_reasons` (motivos de improdutiva ativos com responsabilidade `technician`;
  0 = visitas perdidas não contam) e `occurrences` com as desconsideradas (até 200, cada uma com
  `waiver: {id, note|null, created_by: Ref|null, created_at}|null`; no retorno, o detalhe leva " · Motivo: {nota}", até
  200 caracteres). 404 "Técnico não encontrado" (também para quem não é técnico).
  - Na central, o `ticket` da ocorrência é `{id, code, title, hidden}`, com `hidden` false na OS visível (no app, em
    `/me/level`, continua `{id, code, title}`).
  - As ocorrências seguem a fila de quem pede. Com "Somente a própria fila", a de OS fora dela vem com
    `ticket: {id: null, code: null, title: "OS de outra fila", hidden: true}`, o detalhe sem " · Motivo: …" e
    `waiver.note` null (ficam `waiver.id`, `created_by` e `created_at`). `ref_id` não é mascarado (no atraso, é o id da
    OS).
  - Contagens, faixa, critérios, `waived` e `occurrences_total` continuam com todas.
- `POST /technicians/{id}/level/waivers` (Técnicos, editar) `{kind: "late"|"rework"|"unproductive", ref_id, note}` →
  201 `TechnicianLevelDetail`. `ref_id`: a OS no atraso; o evento do histórico no retorno e na visita perdida. `note`
  de 1 a 300 caracteres, sem os espaços das pontas (422 com `label` "Motivo"). Ocorrência que não é do técnico na
  janela: 422 "Ocorrência não encontrada nos últimos 12 meses"; OS de outra fila: 403 `QUEUE_FORBIDDEN` "Esta OS é de
  outra fila."; repetida: 409 "Esta ocorrência já foi desconsiderada" (`uq_technician_level_waivers_occurrence`).
- `DELETE /technicians/{id}/level/waivers/{waiver_id}` (Técnicos, editar) → 200 `TechnicianLevelDetail` (volta a
  contar); 404 "Ocorrência desconsiderada não encontrada"; OS da desconsideração em outra fila: 403 `QUEUE_FORBIDDEN`.
- `POST /technicians/levels/refresh` (Técnicos, editar) → `{technicians, bronze, silver, gold, diamond, at_risk}`.
- `TechnicianOut.level` (`GET /technicians` e as respostas de um técnico) e `TechnicianSuggestion.level`
  (`GET /technicians/suggest`, `GET /tickets/{id}/technician-suggestions`): `LevelSummary {tier, since, at_risk}`,
  sempre presente (sem conta ainda: `bronze`, `since` null). Nas sugestões, só o selo: a pontuação e a ordem não
  mudam. `TicketOfferOut` não traz o selo.
- Estatísticas e Histórico de atendimentos (`GET /me/stats`, `GET /me/history` e `GET /technicians/{id}/stats`): ver
  [Perfil do técnico: estatísticas e histórico](#perfil-do-técnico-estatísticas-e-histórico-2026-11-19).

**Formatos.**
- `LevelCriterion {key: "services"|"measured"|"on_time"|"rework"|"lost", label, met, enough_data, value, base,
  target, text, missing}`: `value` é a contagem ou os casos da taxa; `base`, a base da taxa (null nas contagens);
  `target`, o mínimo ou a meta/limite em %. Textos: "38 de 50" / "Faltam 12 atendimentos" ("Falta 1 atendimento");
  "10 de 15" / "Faltam 5 atendimentos medidos"; "92% (23 de 25) · meta 90% ou mais" / "Faltam {x} chegadas no
  horário seguidas"; "3% (1 em 40) · limite 5%" / "Com mais {y} atendimentos sem retorno, volta ao limite"; "6% (3
  em 50) · limite 4%" / "Com mais {y} atendimentos sem visita perdida, volta ao limite"; "Ainda sem dados suficientes
  (3 de 5 chegadas)".
- `LevelRisk {since, until, falls_to, failing, text}`: "Abaixo do critério desde 01/12: chegada no horário
  combinado. Se não voltar a cumprir até 31/12, passa para Prata." (datas no fuso da operação).
- `LevelMetrics {window_start, window_end, services, as_assignee, as_helper, measured, arrivals, on_time, late,
  reworks, lost, visits, on_time_pct, rework_pct, lost_pct}` (taxas null com menos de 5 casos).
- `LevelTierRule {tier, services, measured, on_time_pct, rework_pct, lost_pct, summary}` e `rules` ("Como
  funciona"), prontos para a tela.
- `LevelOccurrence {kind, ref_id, ticket: {id, code, title}, at, detail}`: "Chegou 52 min depois do horário
  combinado (10:00 de 12/11)", "Reaberta 6 dias depois da conclusão", "Visita improdutiva: {motivo}". Na central,
  `CentralLevelOccurrence` = o mesmo com `ticket: {id|null, code|null, title, hidden}` e `waiver`.

**Na central (web).** A ocorrência de OS de outra fila (`ticket.hidden`) aparece como "OS de outra fila", sem link e sem
Desconsiderar ou Voltar a contar; a desconsiderada mostra só quem e quando. Desde 25/11/2026 o elo é a seção **Elo** do
grupo Gestão da ficha do técnico (`/tecnicos/{id}?secao=elo`): o motivo de Desconsiderar digitado e não enviado segura a
saída da página como um formulário não salvo ("O motivo de desconsiderar ainda não foi enviado."; recarregar ou fechar a
aba, o Sair e os links internos perguntam antes). Até 24/11/2026, no diálogo da ficha, o motivo não enviado punha o
ponto âmbar na aba Elo e o Salvar do Cadastro perguntava "Descartar o motivo não enviado?". O cadastro do técnico relê
`GET /technicians/{id}/level` em evento de OS só quando o técnico é o responsável (`assignee_id`) ou entrou na visita
(`data.added_ids`). Não relê em comentário, anexo, apontamento, decisão de pedido de peça, nem em `ticket.updated` só de
`forms`, `signature`, `expenses`, `part_requests`, `payouts`, `quotes`, `offers`, `repairs` ou `tags`. Fora isso, relê ao
voltar para a janela ou ao abrir o cadastro, quando a leitura tem mais de 1 min (cada leitura recalcula no servidor).
Os atendimentos por mês da ficha (`GET /technicians/{id}/stats`) são relidos junto com o elo. A medalha
(`LevelMedal`, a mesma arte do app) aparece no selo das listas e das sugestões, nos chips do filtro de Elo, no
cabeçalho da ficha e na seção Elo.

**Responsabilidade `technician`.** Valor novo de `Responsibility` (rótulo "Técnico" em `/meta`), para motivos de
improdutiva e de violação. Nenhum motivo foi reclassificado: enquanto a gestão não marcar algum motivo de improdutiva
como "Técnico", visitas perdidas não pesam (o cadastro na central avisa). No app, o técnico continua sem ver a
responsabilidade ao escolher o motivo.

**Privacidade (LGPD).** É dado de desempenho de um terceiro: só a gestão com Técnicos e o próprio técnico veem;
cliente e portal nunca. O elo lê só 12 meses; as Estatísticas e o Histórico do técnico leem todas as OS concluídas
dele, sem gravar nada (seção seguinte). As linhas caem junto com o usuário ou a OS.

## Perfil do técnico: estatísticas e histórico (2026-11-19)

**Por quê.** A aba Perfil do app mostra o total de atendimentos desde sempre e a medalha do elo; as telas Estatísticas
e Histórico de atendimentos detalham. A central vê o gráfico "Atendimentos por mês" na seção Elo da ficha do técnico
(até 24/11/2026, a aba Elo).
Código: `services/technician_levels.py` (`attended_clause`, `month_key`, `local_month`, `last_months`, `metrics_of` e
`stats`), `services/my_history.py`, `api/routes/technician_levels.py`, `schemas/technician_level.py` e
`schemas/my_history.py`. Só leitura: nada é gravado, não há evento e não há migração.

**Atendimento** (`attended_clause`): OS resolvida ou fechada, com a conclusão (`resolved_at`) e com visita (chegada
registrada ou OS migrada do Field Control), em que o técnico é **hoje** o responsável ou outro técnico da visita
(`schedule.works_on`, a mesma regra de quem vê a OS no app). É o atendimento do elo sem a janela de 12 meses. O total,
as Estatísticas e o Histórico usam o mesmo predicado, então a lista e o número batem. A busca "técnico que atuou" da
central continua com `tickets.acted_by_clause`, que também acha quem foi o responsável antes de uma troca (inclusive
pelo nome nas OS do Field Control): essas OS ficam fora daqui, porque não são atendimento dele e ele não as abre no
app.

**`GET /me/stats`** (papel `technician`; gestão e cliente: 403 "Sem permissão para esta ação") → `MyStats {computed_at,
lifetime, metrics, months}`:
- `lifetime {services, as_assignee, as_helper, legacy, first_month}`, desde sempre: `as_helper` = `services` −
  `as_assignee` (responsável e junto ao mesmo tempo conta como responsável); `legacy` = OS do Field Control;
  `first_month` = o mês ("AAAA-MM") da conclusão mais antiga, null sem atendimento.
- `metrics`: o `LevelMetrics` do elo (365 dias corridos, com as desconsiderações), a mesma conta de Meu elo. A tela
  usa `on_time_pct`, `on_time` e `arrivals` ("Chegada no horário").
- `months`: 12 meses de calendário no fuso da operação, do mais antigo ao atual (`current` true só no último), cada um
  `StatsMonth {month, current, services, as_assignee, as_helper, legacy, legacy_only, measured, arrivals, late,
  reworks, lost}`. Atendimentos, medidos e chegadas contam pelo mês da conclusão; `late`, pelo mês da chegada;
  `reworks`, pelo da reabertura; `lost`, pelo da visita improdutiva. Ocorrências desconsideradas pela central não
  contam. `legacy_only` = teve atendimento e todos vieram do Field Control: o mês não mede chegada, retorno nem visita
  perdida.
- A soma das barras pode ser menor que `metrics`: o elo conta 365 dias corridos, com a ponta do 13º mês, e o atraso
  conta pelo mês da chegada. A série não é congelada: muda com reabertura, "Corrigir horários", desconsideração e
  reclassificação de motivo. Só contam conclusões até agora (relógio errado no futuro fica de fora até a hora chegar).

```json
{
  "computed_at": "2026-11-19T13:00:00Z",
  "lifetime": {"services": 1284, "as_assignee": 1250, "as_helper": 34, "legacy": 1190, "first_month": "2019-03"},
  "metrics": {"window_start": "…", "window_end": "…", "services": 143, "...": "..."},
  "months": [
    {"month": "2025-12", "current": false, "services": 14, "as_assignee": 14, "as_helper": 0, "legacy": 14,
     "legacy_only": true, "measured": 0, "arrivals": 0, "late": 0, "reworks": 0, "lost": 0},
    {"month": "2026-11", "current": true, "services": 6, "as_assignee": 6, "as_helper": 0, "legacy": 0,
     "legacy_only": false, "measured": 6, "arrivals": 5, "late": 1, "reworks": 0, "lost": 0}
  ]
}
```

**`GET /technicians/{id}/stats`** (Técnicos, ver; sem a tela: 403 `MODULE_FORBIDDEN`; técnico: 403 "Sem permissão
para esta ação") → `TechnicianStats` = `MyStats` + `technician: Ref`. 404 "Técnico não encontrado" (também para quem
não é técnico). Só contagens, sem OS nenhuma: a fila de quem pede não muda nada, como nas contagens do elo. Na web, o
gráfico "Atendimentos por mês" da seção Elo ("143 nos últimos 12 meses · 1.284 no total"), com as séries "Maxx Field" e
"Field Control" (a segunda só quando algum mês tem atendimento do Field Control), o mês atual tracejado e a tabela "Ver
em tabela"; a resposta fica guardada por 60 s e é relida junto com o elo do técnico. O "143 nos últimos 12 meses" é o
`metrics.services` (365 dias corridos), o mesmo número da linha "Últimos 12 meses" do Elo, logo acima; a soma das barras
pode ser menor. Sem atendimento nas duas contas, "Sem atendimentos nos últimos 12 meses."; com atendimento só na ponta
do 13º mês, o gráfico sai zerado.

**`GET /me/history?limit=&cursor=`** (papel `technician`; gestão e cliente: 403) → `MyHistoryPage {items, next_cursor,
total, months}`:
- `limit` de 1 a 50 (padrão 30; fora: 422 de validação). `cursor`: o `next_cursor` da página anterior (até 200
  caracteres), opaco (base64url sem "=" de `"{resolved_at ISO com fuso}|{id}"`); null no fim.
- Ordem `resolved_at DESC, id DESC`, com paginação por chave: OS concluída enquanto o técnico rola não repete nem pula
  itens nas páginas seguintes.
- `HistoryItem {id, code, service, location_code, location_name, city, state, resolved_at, month, role, legacy}`, o
  recorte de campo: `service` = o nome do tipo de serviço ou, sem tipo, o título da OS; `location_*`, `city` e `state` =
  os da loja; `month` = o mês da conclusão no fuso da operação (as seções da lista); `role` = `assignee` (responsável)
  ou `helper` (junto); `legacy` = OS do Field Control. Nunca vêm cliente, endereço, contato, valores, etiquetas, SLA,
  analista, solicitante nem descrição.
- `total`: só na primeira página (sem `cursor`), null nas outras; é o `lifetime.services` de `/me/stats` (as duas
  diferem só numa conclusão no futuro, que a lista mostra e o total das Estatísticas ainda não conta). `months`:
  `[{month, count}]` dos meses que aparecem na página, do mais novo para o mais antigo, cada um com o total do mês
  inteiro (mesmo quando o mês continua na próxima página).
- Cursor estragado (base64, separador, data sem fuso ou fora da faixa, id): 422 `{"detail": "Página do histórico
  inválida. Puxe a lista para recarregar."}`. Fora da faixa é a data que não cabe em UTC (o ano 1 com +14:00, o
  9999-12-31 com -14:00): o servidor passa a data do cursor para UTC antes de consultar, e ela não chega ao banco. Não
  há limite de ano: o `next_cursor` sai da conclusão gravada, mesmo antiga.

**Custo.**
- `/me/stats`: as consultas do elo (`collect()`) só para o técnico (responsável, junto, atrasos, reaberturas e as
  conclusões delas, improdutivas e desconsiderações) mais 1 consulta agrupada por mês. Não chama `refresh_one`: sem
  trava, sem gravar a conta e sem commit.
- `/me/history`: no máximo 3 idas por página (a página com `limit + 1`, o `count` só na primeira e a contagem dos meses
  da página).
- Sem índice novo: rápido na base de hoje (cerca de 15 mil OS). Se um técnico passar de uns 20 mil atendimentos, vale um
  índice parcial `(assignee_id, resolved_at DESC)` nas concluídas.
- O app guarda as duas (kv `my_stats` e a primeira página em `my_history`, com a hora e o técnico) e busca fora da
  rodada de sincronização: ver `docs/MOBILE_SYNC.md`. Servidor sem estas rotas (404): o app mostra "O servidor ainda
  não tem as estatísticas. Tente de novo mais tarde." (ou "… o histórico …"). A OS do Histórico que não está no
  aparelho abre pela tela da OS, que a busca na central; enquanto a tela está aberta, a limpeza do fim do pull não a
  apaga, mesmo fechada há mais de 30 dias (`docs/MOBILE_SYNC.md` §2).

**Privacidade (LGPD).** São dados do próprio técnico: só ele e a gestão com Técnicos veem; o cliente e o portal nunca. O
histórico traz só o recorte de campo, e a central vê só contagens.

## Cadastro V2 (2026-11-25)

**Por quê.** O levantamento do QA sobre o cadastro e a gestão dos técnicos pediu um cadastro mais completo, organizado do
mesmo jeito na central e no app. Entraram: o endereço em partes com busca de CEP; CPF, RG, nascimento, telefone
secundário e mini biografia; veículo; dados da empresa; várias formas de recebimento (chaves PIX e contas, uma
preferencial); a indisponibilidade por período; a situação na operação (Ativo, Inativo, Bloqueado), separada do acesso
ao app; os e-mails transacionais (validação do e-mail, boas-vindas e nova senha, com o "Esqueci minha senha" do app); a
aprovação da ficha num passo e a reabertura da ficha reprovada. Na central, a ficha do técnico virou a página
`/tecnicos/{id}` (`?secao=` abre a seção); no app, as Configurações seguem os mesmos grupos e nomes
(`TECH_SECTION_GROUPS` de `lib/constants.ts`: Dados pessoais e cadastrais, Dados financeiros e empresariais e Perfil
profissional; no app, "Credenciais" é "Senha"; o grupo Gestão é só da central). Código:
`services/{mail,mail_templates,account,cep,payout_methods,unavailability,technician_status}.py`, `core/payout.py`,
`schemas/{personal,payout_method,account,cep}.py`, `models/{payout_method,account_token,email_outbox}.py`,
`db/errors.py` (os erros do banco pelo SQLSTATE e pela restrição), `api/routes/cep.py` e as rotas novas em
`api/routes/{auth,my_profile,payouts,technicians,onboarding}.py`. Testes: `test_cadastro_v2_migration.py`,
`test_cep.py`, `test_mail.py`, `test_account_links.py`, `test_cadastro_v2_links_fixes.py`, `test_payout_methods.py`,
`test_cadastro_v2_profile.py`, `test_unavailability.py`, `test_operational_status.py`, `test_onboarding_v2.py` e
`test_technician_credentials.py`.

**Dados** (migração `b7e2d4f6a8c1`, depois de `f5a7c9e1b3d6`).
- `users`, colunas novas (nulas, salvo indicação):

  | Coluna | Conteúdo |
  |---|---|
  | `address_number` (10), `address_complement` (60) | número, em maiúsculas ("S/N" vale) e complemento; `address_line` passa a ser só o logradouro |
  | `cpf` (11, único: `uq_users_cpf`) | só os números |
  | `rg_number` (20), `rg_issuer` (20), `rg_state` (2) | RG, órgão emissor e UF |
  | `birth_date`, `phone_secondary` (40), `bio` | nascimento, telefone secundário ("(11) 98888-7777") e mini biografia (até 500 pela API) |
  | `vehicle_model` (60), `vehicle_plate` (7) | veículo; a placa sem hífen |
  | `company_document` (14), `company_name` e `company_trade_name` (160) | CNPJ (aceita o alfanumérico), razão social e nome fantasia |
  | `service_areas` (JSONB NOT NULL, `[]`) | as áreas de atuação (copiadas da ficha na aprovação; desde 26/11/2026, ids do catálogo) |
  | `email_verified_at`, `email_pending` (255), `email_pending_at` | o e-mail de login validado; o e-mail novo pedido no app, à espera do link |
  | `operational_status` (NOT NULL, `active`), `operational_reason`, `operational_changed_at`, `operational_changed_by_id` (→ users, SET NULL) | a situação na operação |
  | `unavailability` (JSONB NOT NULL, `[]`) | `[{id, start, end}]`, dias "AAAA-MM-DD", os dois inclusive, sem motivo |

  Saem `pix_key_type`, `pix_key`, `pix_holder_name`, `pix_updated_at` e `ck_users_pix_pair` (depois da cópia para as
  formas de recebimento).
- `technician_applications`: `address` passa a ser o logradouro; entram `address_number`, `address_complement`,
  `address_district` (120), `rg_number`, `rg_issuer`, `rg_state`, `phone_secondary`, `bio`, `company_name`,
  `company_trade_name`, `vehicle_model`, `vehicle_plate`, `email_verified_at`, `reopened_at`, `reopened_by_id` (SET
  NULL) e `reviews` (JSONB NOT NULL, `[]`): `[{action, at, by: {id, name} | null, note}]`, com `action` = `approved` |
  `rejected` | `reopened` | `expired`.
- `user_changes.note`: o motivo da gravação (a situação na operação).
- `technician_payout_methods` (`TechnicianPayoutMethod`): `user_id` (→ users, CASCADE), `kind` (`pix` | `bank`),
  `pix_key_type`, `pix_key` (80), `bank_code` (3), `bank_name` (80), `branch` (4), `account_number` (20),
  `account_digit` (1: um número ou "X"), `account_type` (`checking` | `savings` | `payment`), `holder_name` (160, NOT
  NULL), `holder_document` (14: CPF ou CNPJ sem pontuação; null na chave antiga que não é CPF nem CNPJ), `preferred`
  (NOT NULL, false), `preferred_since` (null fora da preferencial), `changed_at` (NOT NULL: a última troca da chave, da
  conta ou do titular), `created_at` e `updated_at`. Índices únicos parciais `uq_technician_payout_methods_preferred`
  (`user_id` onde `preferred`), `uq_technician_payout_methods_pix` (`user_id`, `pix_key_type`, `pix_key` onde
  `kind = 'pix'`) e `uq_technician_payout_methods_bank` (`user_id`, `bank_code`, `branch`, `account_number`,
  `account_digit` onde `kind = 'bank'`); checks `ck_technician_payout_methods_pix_fields` e
  `ck_technician_payout_methods_bank_fields` (os campos de cada tipo preenchidos só nele).
- `account_tokens` (`AccountToken`): os links por e-mail. `purpose` (`verify_email` | `reset_password`), `reason` (na
  validação, `signup`, `change` ou `check`; na senha, `self`, `central` ou `welcome`), `token_hash` (SHA-256, único),
  `user_id` ou `application_id` (um dos dois: `ck_account_tokens_one_target`; CASCADE), `email`, `expires_at`,
  `used_at`, `revoked_at`, `created_by_id` e `created_at`.
- `email_outbox` (`EmailOutbox`): a fila e o registro dos e-mails. `template` (`verify_email` | `welcome` |
  `password_reset`), `to_email`, `user_id` ou `application_id` (CASCADE), `context` (JSONB: o nome e o motivo; nunca o
  token), `status` (`pending` | `sent` | `failed` | `expired`), `attempts`, `next_attempt_at`, `send_by`, `sent_at`,
  `last_error` (500, sem endereço nem link), `created_by_id` e `created_at`; índice `ix_email_outbox_status_next`.
- Passos de dados (laço simples; funções puras testadas em `tests/test_cadastro_v2_migration.py`):
  1. o endereço "Rua Exemplo, 123 - Apto 4" vira logradouro, número e complemento (`split_address_line`); o que não casa
     com segurança (também o complemento com mais de 60 caracteres) fica inteiro no logradouro;
  2. a chave PIX de cada técnico vira a 1ª forma de recebimento, preferencial: o titular é o da chave (sem ele, o nome
     do técnico), o documento do titular é a própria chave CPF ou CNPJ e as datas são o `pix_updated_at`;
  3. das fichas aprovadas, só no que está vazio no técnico: o CPF (11 números e de ninguém mais; com duas fichas do
     mesmo CPF, fica com a aprovada mais antiga), o nascimento, o CNPJ (14 caracteres) e as áreas de atuação;
  4. cada ficha analisada ganha a entrada em `reviews` (a nota "Expirada sem análise", sem quem analisou, vira
     `expired`);
  5. no histórico, o acesso ao app "Bloqueado" vira "Sem acesso".

  Todos os técnicos começam Ativos.
- Downgrade: a preferencial que é PIX volta às colunas `pix_*` (a data é a mais nova entre `changed_at` e
  `preferred_since`), o endereço volta a uma linha ("rua, número - complemento"; na ficha, também o bairro), "Sem
  acesso" volta a "Bloqueado", as linhas `via` "ficha" e "link" viram "central" e "app" (o código de antes só conhece
  esses dois) e, no histórico, os itens das formas de recebimento (`payout_methods` e `payout_preferred`, com a chave ou
  a conta mascarada e o titular) viram um item `pix` com "***" (o código de antes só esconde `pix` de quem não tem
  Pagamentos). Contas, chaves não preferenciais, situação, indisponibilidade, os dados pessoais novos, as análises, os
  links e a fila se perdem. A ordem para voltar uma publicação está em **Publicação**, no fim desta seção.

**Rotas** (prefixo `/api/v1`; a classificação está em `tests/test_access_routes.py`; V = Visualizar, E = Editar).

| Rota | Guarda | Entrada → saída |
|---|---|---|
| `GET /public/cep/{cep}` | sem login (logado, o limite é por pessoa) | → `CepAddress {cep, street, district, city, state}` |
| `POST /auth/forgot-password` | sem login | `{email}` → 202 `{detail}` |
| `POST /auth/password-reset/check` | sem login | `{token}` → `PasswordResetCheck {email, name, kind, app_url}` |
| `POST /auth/password-reset` | sem login | `{token, password}` (8 a 128) → `PasswordResetDone {email, app_url}` |
| `POST /auth/verify-email` | sem login | `{token}` → `VerifyEmailResult {email, kind}` |
| `GET /meta` | sem login | + `mail_enabled` |
| `GET`/`PATCH /me/profile` | técnico | campos novos → `MyProfile` |
| `POST /me/profile/email/verification` · `DELETE /me/profile/email/pending` | técnico | → `MyProfile` |
| `POST /me/profile/payout-methods` · `PUT /me/profile/payout-methods/{method_id}` | técnico | `PayoutMethodCreate` / `PayoutMethodUpdate` → `MyProfile` |
| `POST /me/profile/payout-methods/{method_id}/preferred` · `…/remove` | técnico | `{current_password}` → `MyProfile` |
| `GET /technicians/{user_id}/payout-methods` | Pagamentos V | → `PayoutMethodAdmin[]` |
| `DELETE /technicians/{user_id}/payout-methods/{method_id}` | Pagamentos E | → 204 |
| `GET /payouts` | Pagamentos V | `with_payout_methods` (sai `with_pix`) → + `payout_methods` (sai `pix`) |
| `GET /technicians`, `GET`/`PATCH /technicians/{user_id}` | Técnicos V / E | campos novos |
| `GET /technicians/{user_id}/changes` | Técnicos V | + `field` |
| `POST /technicians/{user_id}/operational-status` | Técnicos E | `{status, reason, cut_access?}` → `Technician` |
| `POST /technicians/{user_id}/email-verification` · `…/password-reset-link` | Técnicos E | → 202 `EmailQueued` |
| `GET /technicians/{user_id}/emails` | Técnicos V | `limit` 1 a 50 (padrão 20) → `EmailLog[]` |
| `DELETE /technicians/{user_id}/pix` | **saiu** | |
| `GET /users/assignable`, `/technicians/favorites…`, `/technicians/nearby` | como antes | + a situação e o motivo (e, em `assignable`, a indisponibilidade) |
| `GET /tracking/live`, `GET /tracking/distances` | como antes (Mapa) | + `operational_status` e `operational_reason` |
| `GET /onboarding/applications`, `…/{application_id}` | Homologação V | campos novos |
| `POST /onboarding/applications/{application_id}/approve` | Homologação E | corpo opcional → `ApplicationApproved {technician, welcome, password_link}` |
| `POST /onboarding/applications/{application_id}/reopen` | Homologação E | `{reason}` → `ApplicationDetail` |
| `POST /onboarding/applications/{application_id}/email-verification` | Homologação E | → 202 `EmailQueued` |
| `POST /public/onboarding/{token}` | sem login | + campos novos → `{protocol, email_verification}` |

`EmailQueued {status, to}`: `queued` (na fila; sai logo depois do commit), `not_configured` (envio desligado: a linha
entra e vence sem sair, "Não enviado") ou `not_sendable` (o endereço não recebe mensagens: nada entra; `to` null).

**Erros com código.** `CodedError` (`services/errors.py`) responde o status dele com `{"detail", "code"}`; a web e o app
reagem pelo `code` e mostram o `detail`. Os 422 de regra sem código continuam `{"detail"}`.

| HTTP | `code` | `detail` |
|---|---|---|
| 410 | `LINK_GONE` | senha: "Este link expirou ou já foi usado. Peça outro em “Esqueci minha senha”, no app, ou fale com a central pelo WhatsApp"; validação: "Este link de validação expirou ou já foi usado. Peça um novo no app, em Configurações › Contato, ou à central pelo WhatsApp" |
| 410 | `ACCESS_CUT` | link de senha que ainda vale, com o acesso ao app cortado (`password-reset/check` e `password-reset`): "Seu acesso ao app está desativado. Fale com a central pelo WhatsApp" |
| 409 | `EMAIL_IN_USE` | "Este e-mail já está em uso em outro cadastro. Fale com a central pelo WhatsApp" |
| 503 | `MAIL_DISABLED` | "O envio de e-mail está desligado. Peça à central pelo WhatsApp para redefinir sua senha" (Esqueci minha senha) / "O envio de e-mail está desligado. Fale com a central pelo WhatsApp" (link de validação pelo app) |
| 404 / 503 | `CEP_NOT_FOUND` / `CEP_UNAVAILABLE` | "CEP não encontrado" / "Busca de CEP indisponível" |
| 409 | `PAYOUT_METHOD_DUPLICATE` | "Esta chave PIX já está na lista" / "Esta conta já está na lista" |
| 422 | `PAYOUT_METHODS_LIMIT` | "Limite de 10 formas de recebimento. Exclua uma para incluir outra" |
| 404 | `PAYOUT_METHOD_NOT_FOUND` | "Esta forma de recebimento não existe mais. Atualize a lista" |
| 422 | `PAYOUT_METHOD_KIND_LOCKED` | "Para mudar o tipo, exclua e cadastre de novo" |
| 409 | `CPF_TAKEN` | "Este CPF já está em outro cadastro" |
| 409 | `EMAIL_ALREADY_VERIFIED` | "Seu e-mail já está validado" (app) / "O e-mail deste técnico já está validado" (Técnicos) / "E-mail já validado" (ficha) |
| 409 | `OPERATIONAL_STATUS_UNCHANGED` | "O técnico já está ativo" (ou inativo, bloqueado) |
| 409 | `APP_ACCESS_REQUIRED` | "Libere o acesso ao app antes de enviar o link" |
| 409 | `APPLICATION_NOT_REJECTED` / `EMAIL_TAKEN` / `APPLICATION_DUPLICATE` | "Só a ficha reprovada pode ser reaberta" / "Já existe um usuário com este e-mail" / "Há outra ficha desta pessoa em análise ou aprovada" |
| 409 | `APPLICATION_NOT_PENDING` | "Reenvio só para ficha em análise" |

Sem `code`: 503 "Outra gravação ao mesmo tempo. Tente de novo" em qualquer rota, quando o banco desfaz a gravação por
causa de outra ao mesmo tempo (40P01 ou 40001; ver o começo deste documento).

**Dados pessoais** (`schemas/personal.py`: as mesmas regras na ficha pública, no app e na central; o servidor responde
sem ponto final, as telas com).

| Campo | Regra | Erro (422) |
|---|---|---|
| `cpf` | 11 números ("123.456.789-09" vale), com os dígitos verificadores; grava só os números | "CPF inválido" |
| `company_document` | CNPJ de 14 caracteres (aceita o alfanumérico); grava sem pontuação, em maiúsculas | "CNPJ inválido" |
| `rg_number` | maiúsculas, só números, letras, ".", "/", "-" e espaço; 5 a 20 com pelo menos 4 números ("12.345.678-X", "MG-12.345.678") | "Confira o número do RG" |
| `rg_issuer` | letras sem acento, espaço, "/" e "-", em maiúsculas; com a UF no fim ("SSP/SP", "ssp-sp", "SSP / SP"), grava o órgão e a UF separados ("SSP" e "SP"; a UF do campo, quando vem, vale mais e o fim sai); o fim que não é UF vira espaço ("SSP/XX" → "SSP XX"); 2 a 20 no órgão já separado (`split_issuer` = `splitIssuer`) | "Confira o órgão emissor" |
| `rg_state` | uma das 27 UFs | "UF inválida" |
| RG em grupo | os três ou nenhum; o número vazio limpa os três; a UF vazia aceita a que veio no fim do órgão | "Informe o número, o órgão emissor e a UF do RG" |
| `vehicle_plate` | antiga (ABC1234) ou Mercosul (ABC1D23); grava sem hífen ("abc-1234" → "ABC1234") e mostra "ABC-1234" | "Placa inválida: confira as letras e os números" |
| `phone_secondary` | 10 a 13 números; grava como o celular, "(11) 98888-7777" | "Informe o telefone com DDD" |
| `birth_date` | de 18 a 90 anos completos no dia de Brasília; só "AAAA-MM-DD" ou data (um número viraria data sem passar pela idade) | "O cadastro é para maiores de 18 anos: confira a data de nascimento"; acima de 90, data que não existe ou número: "Confira a data de nascimento" |
| `bio` | com os parágrafos (= `normalizeBio`): `\r\n` vira `\n`, sem espaços no fim das linhas, três ou mais quebras viram duas (uma linha em branco entre os parágrafos), sem quebras nem espaços nas pontas; os espaços do meio da linha ficam e saem os invisíveis; os 500 contam depois disso | "No máximo 500 caracteres" |
| `address_number` | texto limpo, em maiúsculas ("100a" → "100A"); "SN" e "S / N" viram "S/N"; até 10 (`address_number`; o mesmo na importação do Field Control) | "No máximo 10 caracteres" |
| `full_name` (ficha) e `name` (app) | só letras (com acento), espaço, apóstrofo, hífen e ponto, sem "www", "http" nem endereço colado ("site.com"): o nome vai aos textos do cliente e à saudação dos e-mails | "Use só letras no nome" |
| empresa em grupo | razão social ou nome fantasia pedem o CNPJ | "Informe o CNPJ" |

Os tamanhos (número 10, complemento 60, bairro 120, modelo do veículo 60, razão social e nome fantasia 160) dão "No
máximo N caracteres", com o rótulo do campo (`main.FIELD_LABELS`: "CPF", "RG", "Órgão emissor", "UF do RG", "Telefone
secundário", "Número", "Complemento", "Mini biografia", "Razão social", "Nome fantasia", "Modelo do veículo", "Placa",
"Indisponibilidade" e os das formas de recebimento). Os mesmos casos estão nas sondas da web e do app
(`frontend/tests/cadastro.test.mjs`, `mobile/tests/masks.test.mjs`) e no pytest.

**Meu cadastro pelo app** (`PATCH /me/profile`, `extra="forbid"`; o resto em
[Meu cadastro do técnico](#meu-cadastro-do-técnico-2026-11-18)).
- Campos novos: `cpf`, `rg_number`, `rg_issuer`, `rg_state`, `birth_date`, `phone_secondary`, `address_number`,
  `address_complement`, `bio`, `company_document`, `company_name`, `company_trade_name`, `vehicle_model`,
  `vehicle_plate` e `unavailability` (a lista inteira). Só conta o que muda de verdade.
- CPF: com o gravado vazio, entra (de outro usuário: 409 `CPF_TAKEN`; até 10 conferências por hora por técnico, 429);
  gravado e diferente: 422 "O CPF já foi informado. Para corrigir, fale com a central pelo WhatsApp"; igual: nada.
- RG e empresa vão em grupo: o que não vier no corpo fica como está gravado (e o gravado não é conferido de novo). A
  empresa pede `current_password` e fica fechada com a senha provisória.
- `address_line` sem `address_number` no corpo (o app de antes, de campo único): a linha vira o logradouro, e número e
  complemento ficam vazios (só quando a linha muda).
- `pix` no corpo: 422 "Atualize o app: a chave PIX agora fica em Configurações › Formas de recebimento" (o `GET`
  continua mandando `pix`, só de leitura, para o app de antes).
- E-mail novo: fica em `email_pending` (e `email_pending_at`) até o técnico abrir o link de validação; **o login não
  muda** até lá e as sessões continuam. As guardas, na ordem: envio desligado (422 "O envio de e-mail está desligado:
  para trocar o e-mail, fale com a central pelo WhatsApp"), endereço que não recebe mensagens (422 "Este e-mail não
  recebe mensagens"), senha provisória, e-mail da empresa, senha atual, 10 trocas por hora e "E-mail já cadastrado" (ver
  "Ordem do `PATCH`" em [Meu cadastro do técnico](#meu-cadastro-do-técnico-2026-11-18)). O mesmo pendente de novo: nada
  (não reenvia). O e-mail do login com um pedido aberto: cancela o pedido, sem senha. Trocar o pendente revoga os links
  do anterior e vence os e-mails dele que não saíram.
- `POST /me/profile/email/verification`: manda (de novo) o link para o e-mail pendente ou, sem ele, para o login ainda
  não validado. Validado e sem pendente: 409 `EMAIL_ALREADY_VERIFIED`; não recebe: 422 "Este e-mail não recebe
  mensagens. Troque o e-mail"; envio desligado: 503 `MAIL_DISABLED`; 3 por hora por técnico: 429 "Aguarde N minutos
  para pedir outro link" (`Retry-After`). Responde o `MyProfile`, com o `email_link_sent_at` novo.
- `DELETE /me/profile/email/pending`: cancela o pedido (os links dele deixam de valer e os e-mails que não saíram
  vencem), com a linha `email_pending` no histórico; sem pedido, 200 igual.
- `MyProfile` ganha os campos acima e `email_pending`, `email_verified_at`, `email_link_sent_at` (o último link de
  validação, na fila ou enviado, para o e-mail que falta validar), `mail_enabled`, `payout_methods: PayoutMethod[]` (a
  preferencial primeiro, depois as mais novas) e `unavailability` (os períodos que não acabaram, pelo início). `pix`
  fica só de leitura (a preferencial quando é PIX, com `updated_at` = `changed_at`). Nada de situação na operação em
  `/me/*`. O app novo só mostra as telas do cadastro quando a API manda esses campos (`hasCadastroV2`, em
  `mobile/src/lib/profile.ts`).

**Formas de recebimento** (`services/payout_methods.py`, `schemas/payout_method.py`, `core/payout.py`).
- Entrada (`PayoutMethodIn`, um corpo só para os dois tipos, pelo `kind`; os campos do outro tipo são ignorados):
  - PIX: `pix_key_type` e `pix_key`, normalizada por `core/pix` (as mensagens de lá; vazia: "Informe a chave PIX");
  - conta: `bank_code` ("Código do banco com 3 números"), `bank_name` (2 a 80: "Informe o banco"), `branch` (1 a 4
    números, grava com 4: "Agência inválida: use até 4 números"), `account_number` (1 a 20 números: "Conta inválida:
    use só números"), `account_digit` (um número ou "X": "Dígito da conta inválido") e `account_type` ("Escolha o tipo
    de conta");
  - titular: `holder_name` (3 a 160: "Informe o nome do titular") e `holder_document` (CPF ou CNPJ válido: "Informe o
    CPF ou CNPJ do titular" / "CPF ou CNPJ do titular inválido"; na chave CPF ou CNPJ, a própria chave);
  - `PayoutMethodCreate` = + `preferred` (padrão false) e `current_password`; `PayoutMethodUpdate` = + `current_password`.
- Regras: trava o técnico (`FOR UPDATE`); a senha como a do e-mail (o mesmo contador de erros, fechada com a senha
  provisória); a 1ª é a preferencial e, com a lista não vazia, sempre há uma; `preferred: true` ou `/preferred` movem
  (`preferred_since` na nova, null na antiga); excluir a preferencial promove a mais nova das que ficam; repetida = o
  mesmo tipo e a mesma chave, ou o mesmo banco, agência, conta (sem os zeros à esquerda) e dígito; até 10; o `PUT`
  manda a forma inteira, do mesmo tipo. Mudar a chave, a conta, o tipo de conta ou o titular grava `changed_at` (o nome
  do banco sozinho, não).
- `PayoutMethod` (app): `{id, kind, preferred, holder_name, holder_document, created_at, changed_at}` + os campos do
  tipo (os do outro vêm null). `PayoutMethodAdmin` (central) = + `holder_differs` (o titular não é o técnico nem a
  empresa dele: com o documento do titular e o técnico com CPF ou CNPJ, compara os documentos; senão, o nome sem acento
  e maiúsculas contra o nome, a razão social e o nome fantasia) e `destination_changed_at` (o mais novo entre
  `changed_at` e `preferred_since`: o "Nova" da central, por `PAYOUT_RECENT_DAYS` = 7 dias).
- Texto mascarado (`core/payout.describe` = `payoutMethodText` de `lib/constants.ts`, com "•" no lugar de "*"): "PIX
  CPF ***.456.789-**", "Banco Exemplo ****5678-9" (com até 4 números na conta, os 2 últimos: "**34-4"). É o que vai no
  histórico do cadastro, no registro do pagamento e no extrato do WhatsApp; a conta inteira (`bankAccountText`: "Banco
  Exemplo (999) · Ag. 0001 · Conta 12345-6 · Conta corrente") só aparece na central, com Pagamentos.
- Central: `GET /technicians/{user_id}/payout-methods` (Pagamentos V; 404 "Técnico não encontrado" para quem não é
  técnico) e `DELETE …/{method_id}` (Pagamentos E, sem senha; a mesma regra da preferencial; histórico via "central" e
  o aviso `profile.changed`). Quem cadastra é sempre o técnico.
- `GET /payouts?with_payout_methods=true` → `PayoutBoard.payout_methods: {technician_id: PayoutMethodSummary
  {preferred: PayoutMethodAdmin, total}}`, dos técnicos das linhas e do `technician_id`; sem forma, fora do mapa; sem o
  parâmetro, `{}`.
- `POST /payouts/pay`: o `payout_set` do pagamento grava `data.payout_method` (a preferencial daquele momento,
  mascarada; os eventos de antes têm `data.pix`, e a web lê os dois). Sem forma de recebimento, o pagamento sai do
  mesmo jeito.

**Indisponibilidade** (`services/unavailability.py`; o técnico informa no app, em Dias e horários).
- O `PATCH /me/profile` manda a lista inteira dos períodos que não acabaram (`[{id?, start, end}]`, "AAAA-MM-DD", os
  dois dias inclusive, sem motivo). O servidor tira os que já acabaram, mantém o id gravado e dá id novo ao resto. Erros
  (422): "O fim não pode ser antes do início"; "O início não pode ser antes de hoje" (com um dia de folga para o fuso do
  aparelho; o período gravado com o mesmo id e o mesmo início, que já começou, passa); "Até 365 dias a partir de hoje";
  "Já há um período nessas datas" (dias em comum); "Até 10 períodos"; "Confira as datas do período".
- Leitura: os de fim ≥ hoje, pelo início (`MyProfile`, `TechnicianOut` e `AssignableUser`). Textos iguais na API e nas
  telas: `period_text` = `periodText` ("20/12/2026 a 05/01/2027"; um dia, "20/12/2026") e `period_short` =
  `periodShort` ("até 30/11" quando já começou, "em 10/12", "de 20/12 a 05/01/2027").
- No período, o técnico sai das sugestões e das ofertas nos dias da visita (`days_of`, do dia do início ao do fim:
  a visita que vira a noite conta os dois dias; OS sem horário: hoje); a atribuição manual não trava (a web avisa). Na
  oferta, só contam os períodos que não acabaram (numa visita que já passou, o período que terminou antes de hoje não
  recusa): os mesmos que a central recebe. A web confere os mesmos dias (`unavailableBetween` de `lib/constants.ts`, o
  primeiro período, pelo início, com algum dia entre o primeiro e o último dia da visita). A central só vê.

**Situação na operação e quem recebe OS** (`services/technician_status.py`).
- `POST /technicians/{user_id}/operational-status` `{status: "active" | "inactive" | "blocked", reason (3 a 500),
  cut_access?}` → `Technician`. A mesma situação: 409 `OPERATIONAL_STATUS_UNCHANGED`; motivo curto: 422 "Informe o
  motivo"; situação ausente, nula ou desconhecida: 422 "Escolha a situação" (`label` "Situação"; o "Status" das OS
  continua). Para Inativo ou Bloqueado, as ofertas em aberto para ele fecham antes (`offer_cancelled` com a nota
  "Técnico inativo na operação" ou "Técnico bloqueado na operação"). Grava a situação, o motivo, quem e quando;
  `cut_access` (só fora de Ativo e com o acesso liberado) corta também o acesso ao app, encerra as sessões e revoga os
  links de senha. Histórico via "central", com o motivo em `note`, e `profile.changed`. Reativar não devolve o acesso
  (isso é o "Liberar acesso").
- A situação é separada do acesso ao app (`is_active`, "Acesso ao app: Liberado / Sem acesso"): Inativo e Bloqueado
  continuam entrando no app (histórico, faturamento, notas). O técnico nunca vê a situação: nada em `/me/*`, nos e-mails
  nem nas mensagens que chegam ao app.
- Receber OS pede o acesso **e** Ativo:
  - sugestões (`GET /tickets/{id}/technician-suggestions`, `GET /technicians/suggest`): só quem tem acesso, está Ativo e
    não tem indisponibilidade nos dias da visita; as áreas de atuação são as do cadastro (`users.service_areas`; vazias,
    as da ficha aprovada; desde 26/11/2026, pelo catálogo, sem a reserva da ficha: ver
    [Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26));
  - ofertas: 422 "{nome} está inativo e não recebe OS: {motivo}" (ou bloqueado) e "{nome} está indisponível
    {period_short}"; o aceite de quem saiu de Ativo (a oferta que escapou do fechamento) dá 409 `OFFER_UNAVAILABLE`;
  - atribuição (`POST /tickets/{id}/assign`, o responsável no `PATCH` e na abertura) e outros técnicos da visita: só
    quem **entra** precisa do acesso ao app e de estar Ativo, nessa ordem (sem acesso: 422 "{nome} está sem acesso ao
    app: libere o acesso em Técnicos", a frase das ofertas; fora de Ativo, a mesma 422 das ofertas; na abertura, antes
    de a OS ganhar número; quem não existe ou não é da equipe: "Responsável inválido" ou "Técnico auxiliar inválido");
    quem já está na OS fica, também sem acesso (o Bloquear com "Cortar acesso" não trava incluir ou trocar outro
    auxiliar), e a indisponibilidade não trava;
  - `GET /users/assignable`: só quem tem acesso, com `operational_status`, `operational_reason` (só fora de Ativo) e
    `unavailability` (a web mostra Inativo e Bloqueado travados, com o motivo, e avisa a indisponibilidade);
  - favoritos: o automático só põe Ativos (o fixado pela central continua); `FavoriteTechnician` e `NearbyTechnician`
    ganham `operational_status` e `operational_reason` (no Mais próximos, o motivo do técnico sem acesso é "Sem acesso
    ao app");
  - mapa: `GET /tracking/live` e `/tracking/distances` trazem os mesmos dois campos (ver
    [Rastreamento](#rastreamento-do-técnico-jornada-e-gps));
  - Minha fila: o responsável fora de Ativo dá `technician_inactive` ("Técnico inativo: troque") ou `technician_blocked`
    ("Técnico bloqueado: troque"), no lugar do "Técnico sem acesso" (ver
    [Fila do analista](#fila-do-analista-e-relatório-do-cliente)).

**Homologação** (`services/onboarding.py`).
- Ficha pública (`POST /public/onboarding/{token}`), campos novos, todos opcionais: `phone_secondary`, `rg_number`,
  `rg_issuer` e `rg_state` (em grupo), `address` (o logradouro), `address_number`, `address_complement`,
  `address_district`, `bio`, `company_name` e `company_trade_name` (pedem o CNPJ), `vehicle_model` e `vehicle_plate` (só
  com veículo próprio); nascimento de 18 a 90. O nome segue a regra do app ("Use só letras no nome": ele entra na
  saudação do e-mail de validação, que vai para o endereço digitado); o órgão emissor com a UF no fim ("SSP/SP") grava o
  órgão e a UF separados; o número vai em maiúsculas; a mini biografia guarda os parágrafos. O CPF de um usuário também
  barra ("Já existe um cadastro com este CPF. Se você já enviou a ficha, aguarde a análise."). Ao enviar, o link de
  validação do e-mail vai para a fila (`signup`), e a resposta é `{protocol, email_verification}` (o status do
  `EmailQueued`).
- `ApplicationSummary` + `email_verified_at`, `reopened_at`. `ApplicationDetail` + os campos novos, `has_password`,
  `reviews` (a mais antiga primeiro), `reopened_by` e `purge_at` (na reprovada: a última análise +
  `ONBOARDING_RETENTION_DAYS`, 180 dias).
- **Aprovar num passo** (`POST …/approve`, corpo opcional `{team_id?, job_title?, note?}`; a web manda `{}`), com a
  ficha travada: CPF da ficha já de outro usuário → 409 `CPF_TAKEN`; e-mail já de um usuário → 422 "Já existe um usuário
  com este e-mail". O técnico nasce com tudo o que a ficha coletou: contato e telefone secundário, a senha da ficha (sem
  ela, uma aleatória e a troca obrigatória), a foto, a cidade na grafia padrão, o endereço em partes e o CEP, CPF e CNPJ
  (só os válidos; razão social e nome fantasia só com o CNPJ), nascimento, RG, mini biografia, veículo, as áreas
  (`service_areas`), a validação do e-mail, Ativo e o perfil técnico da ficha (ver
  [Perfil técnico](#perfil-técnico-2026-11-19)). A ficha com o logradouro e sem o número (a de antes da publicação,
  com a linha inteira "Rua Exemplo, 123 - Apto 4") tem a linha separada pela regra da migração
  (`onboarding.ficha_address`, com `personal.split_address_line`), com o complemento da ficha depois do que veio na
  linha; o que não separa com segurança, ou os dois complementos juntos com mais de 60, fica como está. `reviews` ganha
  `approved`; o histórico do cadastro começa com `application` "Aprovado na homologação (HOM-XXXXXXXX)" via "ficha"
  (autor: quem aprovou); a boas-vindas vai para a fila. Resposta `ApplicationApproved {technician: User, welcome:
  EmailQueued, password_link}`: `password_link` verdadeiro quando a boas-vindas leva o link de criar a senha (a ficha
  sem senha e o e-mail validado; `welcome.status` diferente de `queued`: nada sai); depois do commit saem a
  boas-vindas, o `profile.changed` e o `onboarding.updated` "approved".
- Reprovar (`{reason}`, 3 a 2000, como antes): apaga a senha da ficha, `reviews` ganha `rejected` e sai
  `onboarding.updated` "rejected". O candidato não vê o motivo.
- **Reabrir** (`POST …/reopen {reason}`, 3 a 500): só a reprovada (também a expirada). 409: "Só a ficha reprovada pode
  ser reaberta" (`APPLICATION_NOT_REJECTED`), "Já existe um usuário com este e-mail" (`EMAIL_TAKEN`), "Há outra ficha
  desta pessoa em análise ou aprovada" (`APPLICATION_DUPLICATE`: o mesmo e-mail ou CPF) e "Este CPF já está em outro
  cadastro" (`CPF_TAKEN`). Volta a pendente com `reopened_at`/`reopened_by`, sem a última análise (`reviewed_*` e
  `review_note` limpos; ela fica em `reviews`, com a reabertura e o motivo), e sai `onboarding.updated` "reopened". A
  reaberta não tem senha (a reprovação apagou): aprovada, a boas-vindas leva o link para criar a dele só com o e-mail
  validado; sem a validação, ela diz "Senha: a central manda uma senha provisória pelo WhatsApp.", e a central gera a
  provisória (o link num e-mail digitado errado daria a conta a quem abrisse).
- Retenção (`purge_expired`): a pendente expira contando de `reopened_at` (sem ela, do envio) e entra em `reviews` como
  `expired` ("Expirada sem análise"); a reprovada é apagada 180 dias depois da última análise, com a foto, os links e os
  e-mails dela.
- `POST …/email-verification`: reenvia o link da ficha, só a pendente (409 `APPLICATION_NOT_PENDING`) e não validada
  (409 `EMAIL_ALREADY_VERIFIED` "E-mail já validado"); 5 por hora por ficha (429) → 202 `EmailQueued`.

**Central: técnicos** (`services/technicians.py`, `api/routes/technicians.py`).
- `TechnicianOut`, na lista e no detalhe: `operational_status`, `operational_reason`, `operational_changed_at`,
  `operational_changed_by` (`Ref`), `unavailability` (os períodos que não terminaram), `email_verified_at`,
  `email_pending`, `payout_methods_count` (0: "Sem forma de recebimento") e `payout_changed_at` (o destino da
  preferencial mudou: o "Nova"); `service_areas` passa a vir do cadastro (desde 26/11/2026, sai: `area_ids` e
  `areas`). Só no detalhe (null na lista): `cpf`,
  `rg_number`, `rg_issuer`, `rg_state`, `birth_date`, `phone_secondary`, `bio`, `address_number`,
  `address_complement`, `company_document`, `company_name`, `company_trade_name`, `vehicle_model` e `vehicle_plate`.
  Saíram `has_pix` e `pix_updated_at`.
- `PATCH /technicians/{user_id}` aceita também `cpf` (muda e limpa, sem senha; de outro usuário: 409 `CPF_TAKEN`),
  `rg_number`, `rg_issuer`, `rg_state`, `birth_date`, `phone_secondary`, `bio`, `address_number`, `address_complement`,
  `company_document`, `company_name` e `company_trade_name` (RG e empresa conferidos em grupo com o que está gravado: a
  web manda só o que mudou). O veículo e o perfil técnico continuavam só com o técnico; desde 26/11/2026, a central
  também os muda (ver [Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26)).
- Trocar o e-mail (aqui ou no `PATCH /users/{id}` de um técnico) troca o login na hora (`account.central_email_changed`):
  zera a validação e o pedido de troca do app, revoga os links, vence as validações na fila, passa para o endereço novo a
  boas-vindas e a nova senha que ainda não saíram e manda a validação (`check`) para o novo, logo depois do commit. No
  `PATCH /users/{id}`, que também encerra as sessões, a nova senha que ainda não saiu vence ("Não enviado": ver
  E-mails) e a boas-vindas sai sem o link de criar senha; a central manda outro link se precisar. Cortar o acesso, gerar
  a senha provisória (`reset-password`) ou definir a senha em Usuários revogam os links de senha, e o link de senha
  pedido antes disso que ainda está na fila não sai mais.
- `POST …/email-verification`: o link de validação para o e-mail pendente ou, sem ele, para o login não validado.
  Validado e sem pendente: 409 `EMAIL_ALREADY_VERIFIED`; sem endereço que recebe mensagens: 422 "Este técnico não tem
  e-mail válido. Corrija em Contato ou use a senha provisória"; 5 por hora por técnico (429) → 202 `EmailQueued`.
- `POST …/password-reset-link`: o link de senha nova (2 h; a senha de hoje continua até ele usar o link) para o login.
  Sem acesso ao app: 409 `APP_ACCESS_REQUIRED`; a mesma 422; 5 por hora (429). Com o e-mail na fila, o histórico ganha
  `password_link` "enviado para {e-mail}" via "central" (não conta como redefinição para o `after_reset`). A senha
  provisória continua em `POST …/reset-password`.
- `GET …/emails?limit=` → `EmailLog[] {id, template, to_email, status, attempts, created_at, sent_at, created_by}`, os
  do técnico, o mais novo primeiro (o pendente que passou do prazo já sai `expired`). Na web: "Na fila", "Enviado",
  "Falhou" e "Não enviado" (`expired` e, com o envio desligado, `pending`).
- `GET …/changes?field=` (`^[a-z_]{1,40}$`): só as linhas que mexeram nesse campo.

**E-mails** (`services/mail.py`, `services/mail_templates.py`, `services/account.py`).
- Fila no banco (`email_outbox`): quem pede chama `mail.enqueue` na transação dele e, depois do commit,
  `mail.deliver_soon` (sai na hora, numa sessão própria); a rotina `_mail_loop` (a cada `MAIL_RETRY_SECONDS`) vence o
  que passou do prazo e tenta de novo o resto. Várias instâncias da API não mandam o mesmo e-mail (`FOR UPDATE SKIP
  LOCKED`). O mesmo e-mail ainda na fila (modelo, alvo e endereço) não duplica: a próxima tentativa passa a ser agora.
- Prazo para sair (`send_by`): validação 72 h, boas-vindas 7 dias, nova senha 2 h; depois, `expired` ("Não enviado").
  Erro temporário (conexão, tempo, 4xx, autenticação): nova tentativa em 1, 5, 15 e 60 min, e a 5ª falha dá `failed`;
  recusa permanente do servidor (5xx no remetente, no destinatário ou nos dados): `failed` na hora.
- Sem SMTP (`settings.mail_enabled` falso: falta `SMTP_HOST` ou `MAIL_FROM`), nada sai: a linha entra `pending`, a
  resposta diz `not_configured` e ela vence no prazo. Endereço que não recebe mensagens: nada entra (`not_sendable`);
  recebe (`mail.sendable` = `isSendableEmail`) o que tem "@" e domínio com ponto e não termina em `.invalid` nem
  `.local` (os endereços de mentira dos importados).
- Os três modelos, em texto e HTML, sem Reply-To e com `Auto-Submitted: auto-generated`; remetente `MAIL_FROM` com o
  nome `MAIL_FROM_NAME` (vazio, `COMPANY_NAME`); terminam com o nome da empresa (Configurações › Empresa) e "Mensagem
  automática: este endereço não recebe respostas. Para falar com a central, use o WhatsApp.":
  - `verify_email`, "Confirme seu e-mail", botão "Confirmar e-mail": a ficha (`signup`), o e-mail novo pedido no app
    (`change`: até validar, ele continua entrando com o e-mail atual) ou o login de sempre (`check`); vale 72 h;
  - `welcome`, "Cadastro aprovado: boas-vindas à {empresa}": como entrar (o login de agora; a senha da ficha ou, sem
    ela, o link para criar a dele, 72 h, só com o e-mail validado e a senha sem troca desde a aprovação
    (`mail.sends_password_link`); senão, "Senha: a central manda uma senha provisória pelo WhatsApp.", sem link de
    senha nem de validação, porque validar e pedir "Esqueci minha senha" daria a conta do mesmo jeito; o link do app,
    `TECH_APP_URL`, ou "peça o link à central pelo WhatsApp"), "Confirme também o seu e-mail" quando ele tem a senha
    da ficha e o e-mail não está validado, os primeiros passos, o Elo sem números e "Dúvidas sobre o trabalho? Fale
    com a central pelo WhatsApp.";
  - `password_reset`, "Criar uma nova senha", botão "Criar nova senha": pelo "Esqueci minha senha" (`self`) ou pela
    central (`central`); vale 2 h e avisa que o app pede para entrar de novo nos aparelhos.
- A saudação ("Olá, {primeiro nome}.") usa a primeira palavra do nome só quando ela é um nome: letras (também
  acentuadas), apóstrofo ou hífen, até 30 caracteres e com uma letra pelo menos (`mail_templates.first_name`); senão,
  só "Olá." (um "nome" com site viraria link dentro de um e-mail legítimo da empresa). O `name` de
  `/auth/password-reset/check` segue a mesma regra ("" quando não é nome).
- Nova senha e boas-vindas conferem o técnico no envio, antes de criar o link: sem acesso ao app, a linha vence sem
  sair (`expired`, "Não enviado"; `last_error` "Sem acesso ao app": a boas-vindas diria que ele já pode entrar);
  senha trocada, provisória gerada, acesso cortado ou outra troca que encerra as sessões depois do pedido
  (`sessions_revoked_at` depois de `created_at`): a nova senha vence ("A senha mudou ou o acesso caiu depois do
  pedido": o link desfaria a senha nova) e a boas-vindas sai sem o link de criar senha, com a linha da senha
  provisória. Depois de uma dessas trocas, um pedido igual (outro "Esqueci minha senha") vira linha nova, e a pendente
  de antes vence.
- Links `{WEB_URL}/validar-email#token=…` e `{WEB_URL}/definir-senha#token=…`: o token nasce na hora do envio e vai no
  fragmento (não chega a servidor nem a log); o banco guarda só o SHA-256. Uso único. Um link de senha novo revoga os
  anteriores; os de validação não (qualquer um válido serve). Falhou o envio, o link criado é desfeito junto.
- Retenção (rotina "Fila de e-mails (retenção)"): o registro dos e-mails fica 180 dias; os links, até 30 dias depois de
  vencer.

**Links públicos** (`api/routes/auth.py`, sem login; o token vem no corpo, lido do `#token=` pela página).
- `POST /auth/forgot-password {email}` (texto livre): 10 por hora por IP (429); envio desligado: 503 `MAIL_DISABLED`;
  senão sempre 202 `{"detail": "Se o e-mail estiver cadastrado e validado, enviamos um link para criar uma nova senha.
  Confira também o spam."}`, exista ou não o e-mail. O link só vai para o técnico com acesso ao app, o e-mail de login
  validado e que recebe mensagens, até 3 por hora por e-mail (o excesso some calado). Quem ainda não validou o e-mail
  (a base importada) valida pelo app (Contato › "Enviar link") ou recebe o link ou a senha provisória da central.
- As três rotas de token somam 30 aberturas a cada 10 min por IP (429).
- `POST /auth/password-reset/check {token}`: não gasta o link → `{email: "t***@exemplo.com", name: o primeiro nome,
  kind: "create" (o link da boas-vindas) | "reset", app_url}`. Vencido, usado, revogado ou mandado a um endereço que
  não é mais o login: 410 `LINK_GONE`; o link que vale, com o acesso ao app cortado: 410 `ACCESS_CUT` ("Seu acesso ao
  app está desativado. Fale com a central pelo WhatsApp"; o mesmo no `POST /auth/password-reset`).
- `POST /auth/password-reset {token, password}`: grava a senha, tira a provisória (`must_change_password` false),
  encerra os acessos abertos (`sessions_revoked_at`), revoga os outros links de senha e valida o e-mail de login (o link
  chegou nele). Histórico via "link" (autor: o técnico): `password` "criada pelo link do e-mail" (boas-vindas) ou
  "redefinida pelo link do e-mail", e `email_verified` quando validou. Zera os contadores de senha errada (o login e a
  senha atual no app) e publica `profile.changed` → `{email, app_url}`.
- `POST /auth/verify-email {token}`: `signup` valida a ficha (e o técnico dela, se já aprovado com o mesmo e-mail) e
  publica `onboarding.updated` "email_verified"; `change`, só se o pedido de troca ainda é aquele e-mail: ele vira o
  login, validado, o pedido sai, os links anteriores são revogados e a fila segue o login novo; se o e-mail virou o
  login de outro cadastro antes, 409 `EMAIL_IN_USE` (e o pedido sai); `check` valida o login, só se ainda é ele. O mesmo
  link aberto de novo com o e-mail já validado responde igual (200). Histórico via "link" → `{email, kind}`.
- `POST /auth/password-reset` e `POST /auth/verify-email` repetem uma vez quando o banco desfaz a gravação por causa
  de outra ao mesmo tempo no cadastro (40P01 ou 40001: o link trava o token e depois o técnico; o app, a central e a
  fila travam o técnico e depois os tokens), já com o que a outra deixou e sem contar de novo o limite do IP
  (`auth._apply_link`); se acontecer de novo, 503 "Outra gravação ao mesmo tempo. Tente de novo".
- `POST /auth/change-password` (a de sempre) também revoga os links de senha.
- Na web, as páginas `/validar-email` e `/definir-senha` (fora do login, sem indexação) leem o `#token=`, tiram o
  fragmento da barra (`history.replaceState`) e chamam essas rotas: "Validando o e-mail…" e "E-mail validado"; "Definir
  nova senha" (ou "Criar senha"), "Senha definida"; "Link vencido ou já usado" no 410 `LINK_GONE`; "Acesso ao app
  desativado", com o texto do servidor, no 410 `ACCESS_CUT` (ao abrir ou ao salvar); "Abrir o app" só com o
  `app_url`. Nas duas, sem conexão, "Tentar de novo".

**CEP** (`services/cep.py`, `api/routes/cep.py`).
- `GET /public/cep/{cep}` ("01001-000" ou "01001000") → `{cep: "01001-000", street, district, city, state}`; no CEP geral
  da cidade, `street` e `district` vêm null. 422 "CEP com 8 dígitos" (sem `code`); 404 `CEP_NOT_FOUND`; 503
  `CEP_UNAVAILABLE`; 429 com `Retry-After`.
- O ViaCEP responde primeiro e vale; a BrasilAPI só entra quando ele falha (tempo, rede, status, JSON, ou resposta sem
  a cidade ou com uma UF que não existe). Texto em NFC e sem espaços sobrando; o `complemento` do ViaCEP fica fora.
  Cache (Redis ou memória): achou, 7 dias; "não achou" do ViaCEP, 1 dia; a falha dos dois e o "não achou" da BrasilAPI
  não ficam guardados.
- Limites por janela de 10 min: 30 por IP sem login (a ficha pública); 120 por pessoa logada (a central e o app); a
  sessão inválida conta como sem login. Logada, a conexão do banco volta ao pool antes da busca.
- O CEP não vai para o log (`main.RedactTokens`: o caminho da rota e as URLs do ViaCEP e da BrasilAPI que o `httpx`
  registra).
- As telas preenchem pela mesma regra (`cepFill` de `lib/constants.ts`) nos 6 lugares: a ficha pública, o Endereço da
  ficha do técnico, Clientes, Locais, Configurações › Empresa e o Endereço do app. O campo livre (vazio, igual ao que
  abriu ou preenchido pela busca anterior) recebe o valor; o digitado fica e, se difere, aparece "CEP de {resumo}." com
  "Usar este endereço"; sem o serviço, os campos ficam livres e nada trava.
  - O que o CEP não traz (o CEP geral da cidade: logradouro e bairro null) não mexe no digitado nem no gravado: só se
    esvazia o campo que ainda tem o valor da busca anterior (o `stale` de `cepFill`, também no "Usar este endereço"). Um
    CEP geral digitado depois de um CEP de rua não deixa a rua e o bairro do outro lugar.
  - Na ficha do técnico e no app, o número e o complemento que a pessoa não mexeu só saem quando o logradouro muda de
    fato (`sameStreet`: sem diferença de acento, maiúscula ou espaços; "R. Exemplo" é outra rua).
  - Clientes e Locais (`cepLineFill`, a linha "rua, número e complemento"): a linha só é livre vazia ou com o valor da
    busca anterior. A gravada ou digitada que não começa pela rua do CEP fica como está, com o aviso "CEP de …", e
    então bairro, cidade e UF só recebem o valor quando vazios ou da busca anterior; "Usar este endereço" troca tudo. Ao
    gravar, a linha perde a vírgula, o ";", o "-" e os espaços do fim (`tidyLine`; também na busca do mapa do Local).
  - Configurações › Empresa: o campo CEP acompanha o CEP escrito na linha (fica vazio quando ele sai de lá), e o CEP
    incompleto mostra "CEP inválido: use os 8 números." e não salva.

**Histórico do cadastro e tempo real** (`services/user_history.py`).
- `via`: `app` (o técnico no app), `central`, `ficha` (a aprovação na Homologação; autor: quem aprovou) e `link` (o
  técnico pelo link do e-mail); `UserChange.note`: o motivo (a situação). Na web: "pelo técnico, no app", "por {nome} na
  central", "por {nome}, na aprovação da ficha", "pelo técnico, pelo link do e-mail" e "Motivo: {note}".
- Campos novos (o valor como está, salvo indicação): `cpf` "123.456.789-09", `rg` "12.345.678-9 · SSP/SP",
  `birth_date` "25/11/1990", `phone_secondary`, `address_number`, `address_complement`, `bio`, `company_document`
  "12.345.678/0001-95", `company_name`, `company_trade_name`, `vehicle` "Modelo Exemplo · ABC-1234", `email_pending`
  (o e-mail novo pedido no app), `email_verified` ("validado" / "pendente"), `operational_status` ("Ativo", "Inativo",
  "Bloqueado"), `payout_preferred` (a preferencial mascarada; com a mesma máscara dos dois lados, também o titular e o
  documento dele mascarado e, se ainda sair igual, " (outra forma)" no `to`) e as linhas de `record`: `application`
  ("Aprovado na homologação (HOM-…)"), `password` pelo link e `password_link` ("enviado para {e-mail}"). `is_active`
  passa a "Liberado" / "Sem acesso". Gravam o que saiu em `from` e o que entrou em `to`: `payout_methods` ("PIX CPF
  ***.456.789-** · Tecnico Alfa", `describe_with_holder`) e `unavailability` (`period_text`, separados por "; "). Quando
  o destino muda sem mudar a máscara (os mesmos 4 finais da conta, a chave e-mail com a mesma inicial e o mesmo
  domínio), a linha diz o que mudou sem abrir o dado (`_methods_delta`): o documento do titular mascarado; ainda igual,
  o código do banco, a agência e o tipo de conta dos dois lados ("banco 999" → "banco 998", "Ag. 0001" → "Ag. 0002",
  "Conta corrente" → "Conta poupança") e "outra conta", "outra chave" ou "outro documento" só no `to`; sem nada que se
  possa mostrar, "dados alterados" no `to`. `pix` e `pix_holder` saíram do snapshot; as linhas antigas continuam
  legíveis.
- Sem Pagamentos (`hide_payout`, era `hide_pix`): `pix`, `pix_holder`, `payout_methods` e `payout_preferred` vêm como
  "***" (null continua null); na web, "Formas de recebimento alteradas" e "Forma preferencial alterada".
- `profile.changed` em toda gravação nova, com os nomes crus em `fields` e o `via`. `after_reset` (quem redefiniu a senha
  nas últimas 72 h) vai na troca de `email`, `email_pending`, `payout_methods`, `payout_preferred` ou `company_document`
  (e o `pix` das linhas antigas). Na web, o sino avisa a troca pelo app das formas de recebimento, do e-mail, do CNPJ,
  do nome ou do celular; a troca do destino do pagamento sai em vermelho com "Confirme com ele no grupo antes do próximo
  pagamento.", e "Ver" abre a ficha na seção do que mudou.
- `onboarding.updated` `{application_id, name, data: {action: "email_verified" | "reopened" | "approved" | "rejected"}}`,
  só para quem tem Homologação (`EVENT_ITEMS`): a web relê a Homologação.

**Na central (web).**
- Ficha do técnico (`/tecnicos/{id}`, `app/(app)/tecnicos/[id]/page.tsx` e `components/technicians/ficha/`): o menu com
  os três grupos de `TECH_SECTION_GROUPS` e o grupo Gestão (Situação, Equipe e jornada, Favoritos, Elo e Histórico), só
  as seções com `delivery <= CADASTRO_DELIVERY` (as das Entregas 2 e 3 ficavam fora; desde 26/11/2026,
  `CADASTRO_DELIVERY = 2`, e só Desempenho, da Entrega 3, fica fora); cada seção tem o próprio Salvar, que
  manda só o que mudou, e sair com alteração não salva pergunta antes. Só com Visualizar, tudo fica só de leitura.
  Credenciais: o acesso ao app ("Cortar acesso" ou "Liberar acesso", que oferece manter a senha dele, mandar o link
  por e-mail ou gerar a provisória), o e-mail de login (validado, pendente ou "Sem e-mail válido.", com "Reenviar
  validação"), "Redefinir senha" (o link por e-mail, que vale 2 h, ou a senha provisória) e os últimos e-mails enviados.
  Formas de recebimento só com Pagamentos ("Preferencial", "Nova", "Titular diferente", Copiar e, com Pagamentos em
  Editar, Remover; sem nenhuma, "Pedir no WhatsApp"). Situação: Inativar, Bloquear (já com "Cortar também o acesso ao
  app" marcado) ou Reativar, com o motivo, e o histórico da situação. O Número vai em maiúsculas enquanto se digita e
  segue a regra do servidor ("s/n" é o "S/N" gravado, não uma mudança); o órgão emissor aceita "SSP/SP", e ao salvar
  a UF do fim vai para a UF do RG quando ela está vazia; a mini biografia guarda os parágrafos (`normalizeBio`). Com a
  API de antes do cadastro V2 (o detalhe sem a chave `address_number`, `isLegacyDetail`), Endereço, Mini biografia e
  Dados empresariais ficam só de leitura com "Indisponível no momento.", e também CPF, RG e nascimento ("CPF, RG e
  nascimento: indisponível no momento."; o nome segue editável) e o telefone secundário: a API de antes descartaria
  esses campos calada (no endereço, que nela é uma linha só, o número e o complemento sumiriam).
- Lista de Técnicos: o nome e a linha são links reais para a ficha (Ctrl/⌘+clique e o botão do meio abrem outra aba),
  os filtros ficam na URL, o `?tecnico=` antigo redireciona para a ficha, os selos "Inativo"/"Bloqueado" (o motivo no
  título) e "Indisponível {periodShort}", o filtro "Acesso ao app" (Liberado / Sem acesso), o chip "Sem forma de
  recebimento" (`payout_methods_count === 0`) e, no CSV, `acesso_app`, `situacao`, `situacao_motivo`, `email_validado` e
  `forma_recebimento` (sem CPF, RG, nascimento ou dados de pagamento).
- Homologação: e-mail validado ou pendente (com "Reenviar validação"; só na ficha que não foi aprovada: depois da
  aprovação, o estado certo é o da ficha do técnico), o chip "Reaberta", as análises, aprovar num passo (com o e-mail
  não validado, a confirmação diz "E-mail ainda não validado: confira o endereço com o candidato pelo WhatsApp antes de
  aprovar."; sem senha e sem a validação ou sem o envio, ela não promete o link: "A ficha está sem senha: depois de
  aprovar, gere uma senha provisória."; o painel diz se a boas-vindas foi para a fila e traz o texto do WhatsApp; sem
  senha e sem o link, pelo `password_link`, "Gerar senha provisória" e, com a boas-vindas na fila, "Sem o link de
  senha: o e-mail ainda não foi validado."), "Reabrir para análise" com motivo e "Excluída automaticamente em
  dd/mm/aaaa." na reprovada.
- Pagamentos: a forma preferencial de cada técnico (a chave ou a conta inteira, "Copiar PIX" ou "Copiar dados", "Nova",
  o titular diferente em âmbar e "+N outras"), "Sem forma de recebimento" com "Pedir no WhatsApp" e a linha "Forma de
  recebimento: …" no extrato.
- OS: no Colaborador (Nova OS) e na Geral, Inativo e Bloqueado aparecem travados, por último, com o motivo (nos outros
  técnicos da visita, só quem pode receber OS); o indisponível continua escolhível, com "Indisponível até 30/11" e o
  aviso "{Nome} está indisponível …"; nas ofertas, os dois ficam travados. A indisponibilidade vale nos dias da visita
  (`unavailableBetween`): na oferta, do dia de `scheduled_start` ao de `scheduled_end`; na Nova OS, do início ao início
  mais a duração estimada; na Geral, o início e o fim gravados ou, com a agenda mudada, o início mais a duração que o
  salvar manda. O responsável ou o auxiliar que já está na OS e ficou sem acesso ao app aparece com "· sem acesso ao
  app" (e continua na visita).
- Mapa, Favoritos por cidade e Mais próximos: o selo Inativo/Bloqueado com o motivo no título (sem motivo, "Não recebe
  OS"); no Mapa, quem não está Ativo vai para o fim na ordem por loja e, em jornada sem OS em campo, fica "Em jornada"
  em cinza, fora do "Disponível".
- Mesmo vocabulário nas outras telas: em Usuários, o técnico sem acesso tem o chip "Sem acesso ao app" (os outros
  papéis seguem com "Inativo"); a busca Ctrl+K, Pagamentos ("Sem acesso ao app: o telefone dele não aparece aqui") e
  as Atividades do dia ("Sem técnico ou com técnico sem acesso ao app") falam em acesso, não em "inativo".

**Variáveis de ambiente** (`core/config.py`, `.env.example` e o serviço `api` do `docker-compose.yml`; as da homologação
ficam em `deploy/`).

| Variável | Padrão | Uso |
|---|---|---|
| `SMTP_HOST` | vazio | o servidor SMTP; sem ele (ou sem `MAIL_FROM`), o envio fica desligado e `mail_enabled` é falso |
| `SMTP_PORT` | 587 | |
| `SMTP_USERNAME`, `SMTP_PASSWORD` | vazio | as credenciais: só no `.env` (o repositório é público) |
| `SMTP_SECURITY` | `starttls` | `starttls` (587), `ssl` (465) ou `none` (texto puro, só no desenvolvimento: a API não sobe em produção com ele) |
| `SMTP_TIMEOUT_SECONDS` | 20 | |
| `MAIL_FROM` | vazio | só o endereço do remetente, um que não recebe resposta (conferido ao subir) |
| `MAIL_FROM_NAME` | vazio | o nome do remetente; vazio, `COMPANY_NAME` |
| `MAIL_RETRY_SECONDS` | 60 | o intervalo da rotina da fila |
| `TECH_APP_URL` | vazio | o link do app na boas-vindas e o `app_url` das páginas dos links; vazio, a boas-vindas manda pedir o link à central |

Os links dos e-mails usam o `WEB_URL` de sempre. Configure SPF e DKIM do domínio no provedor.

**Publicação.**
1. **Backup antes.** A `b7e2d4f6a8c1` é a primeira migração que apaga colunas (`users.pix_*` e `ck_users_pix_pair`,
   depois da cópia para as formas de recebimento): a API de antes não roda com o banco migrado (o `User` dela lê essas
   colunas, e o login e toda tela que carrega usuário dão 500). Antes de publicar, `pg_dump -Fc` do banco real direto
   para o host, conferido com `pg_restore -l` (a lista sai sem erro). Por exemplo, com o `docker compose` daqui:
   `docker compose exec -T db pg_dump -U chamados -Fc -f /tmp/antes-v2.dump chamados`, depois
   `docker compose exec -T db pg_restore -l /tmp/antes-v2.dump` e `docker compose cp db:/tmp/antes-v2.dump .` (o
   `-f` e o `cp` evitam o `>` do Windows PowerShell, que estraga arquivo binário).
2. **A migração roda só no start da API nova, com a antiga parada** (o comando do contêiner é
   `alembic upgrade head && uvicorn …`, e há uma instância só). Não rode `alembic upgrade head` à parte com a API antiga
   no ar, nem o comando de checagem do README, que neste ambiente usa o banco real:
   `docker compose run --rm api sh -c "alembic upgrade head && alembic check"`.
3. **Para voltar** (a API nova não sobe ou dá um erro grave):
   1. com o código **novo** ainda no contêiner da API (nele mesmo, com `docker exec`; um contêiner novo da imagem pode
      ter o código antigo), `alembic downgrade f5a7c9e1b3d6`. Perde as contas, as chaves PIX não preferenciais, a
      situação e o motivo, a indisponibilidade, os dados pessoais novos, as análises das fichas, os links e a fila de
      e-mails (ver Downgrade, em Dados);
   2. recoloque o código antigo **e** apague do contêiner
      `/app/alembic/versions/20261125_b7e2d4f6a8c1_cadastro_v2_dos_tecnicos.py`: o `docker cp` por cima não apaga
      arquivo, e com ele lá o `alembic upgrade head` do start aplica a migração de novo e derruba a API;
   3. reinicie e confira o `/health`, um login e o log.

   Sem o downgrade, o código antigo não sobe (o alembic dele não conhece a revisão gravada no banco). A outra saída é
   restaurar o dump, com a API parada e num banco recriado (o `pg_restore --clean` sozinho deixa as tabelas que a
   migração criou, e a próxima publicação falharia ao criá-las de novo), e seguir com os passos 2 e 3; perde tudo o que
   foi gravado depois da publicação.
4. **A web e o app deste ambiente ficam à frente da API durante a construção** (a prévia ao vivo,
   `scripts/dev-preview.ps1`: o código novo chega ao `mc-web-dev` e ao `mc-expo` em segundos, e a API real continua a
   de antes até a publicação), e não "segundos antes". A web nova com a API de antes: os campos novos vêm vazios, as
   rotas novas dão 404 (a tela mostra o erro com "Tentar de novo"), a busca de CEP fica "indisponível" (campos
   livres), a ficha do técnico deixa só de leitura as partes que a API de antes descartaria ("Indisponível no
   momento."), aprovar devolve só o técnico (sem `password_link`, o painel oferece a senha provisória) e a ficha
   pública grava só o logradouro: o número, o complemento, o bairro e os outros campos novos se perdem, e o aceite fica
   com a versão do servidor ("2026-11-20"). Publique a API logo depois da rodada de correção e, até lá, não mande
   fichas de verdade pela prévia. Na ordem inversa (a API na frente da web), a ficha pública pede para recarregar e não
   envia até a web nova entrar. Depois de publicar, confira a gravação campo a campo.
5. O app sobe depois da API (`MyProfileUpdate` recusa campo desconhecido). O app novo com a API velha (sem os campos
   novos no `MyProfile`): Dados pessoais, Endereço, Contato, Mini biografia, Dados empresariais e Formas de recebimento
   mostram "Indisponível no momento" e não gravam nada (Foto, Senha e o perfil profissional seguem como antes, sem o
   veículo e a indisponibilidade), e o "Esqueci minha senha" cai no texto de pedir à central (404). O app de antes com
   a API nova: lê `pix` (a preferencial PIX); gravar `pix` recebe "Atualize o app…"; trocar o e-mail fica pendente até
   o link; `address_line` grava o logradouro e limpa número e complemento.
6. `PRIVACY_VERSION` = a data do dia da publicação, igual em `backend/app/schemas/onboarding.py` e nas duas cópias de
   `constants.ts` (o cadastro V2 saiu com "2026-11-26"; a Gestão, com "2026-12-02").
7. Sem SMTP tudo funciona: `mail_enabled` falso, os e-mails ficam "Não enviado", o "Esqueci minha senha" manda falar com
   a central, e a central segue com o WhatsApp e a senha provisória. O provedor, o remetente, SPF e DKIM são do dono.
8. **Fichas de antes da publicação.** As enviadas pela ficha de antes têm o endereço numa linha só ("Rua Exemplo, 123 -
   Apto 4"): aprovadas depois, a aprovação separa a linha em logradouro, número e complemento quando a ficha não tem
   número (a regra da migração; o que não separa com segurança fica inteiro no logradouro). As enviadas pela ficha nova
   à API de antes (item 4) chegaram só com o logradouro: antes de aprovar, confira o endereço com o candidato pelo
   WhatsApp.

**Privacidade (LGPD).** CPF, RG, nascimento, empresa e veículo: só o próprio técnico (`/me/profile`) e a gestão com
Técnicos (no detalhe; a lista não traz). Formas de recebimento: só o técnico e quem tem Pagamentos (o histórico vem
mascarado e, sem Pagamentos, "***"). A situação e o motivo: só a central. A indisponibilidade não tem motivo. O registro
dos e-mails fica 180 dias e os links, até 30 dias depois de vencer; a ficha reprovada, 180 dias depois da última
análise. O aviso de privacidade "2026-11-26" cita tudo isso: ver "Aviso de privacidade" em
[Meu cadastro do técnico](#meu-cadastro-do-técnico-2026-11-18).

## Gestão dos técnicos (2026-11-26)

**Por quê.** O levantamento do QA sobre o cadastro e a gestão dos técnicos (V2) pediu o que faltava para a central gerir
a base de terceiros: os catálogos de **Áreas de atuação** e **Aptidões** ao lado do Ferramental, em Configurações ›
Técnicos (excluir só o que nunca foi usado); as áreas e as aptidões do técnico escolhidas nesses catálogos, no app, na
ficha pública e na central; a central editando o perfil profissional; **documentos e certificações** com validade (no
app, na ficha pública e na central), o **currículo** e os **anexos internos** (só da central); os favoritos geridos pela
ficha do técnico, com histórico; os filtros novos da lista de Técnicos, na URL e na planilha; e a **avaliação do
cliente**, registrada pela central na OS concluída. A ficha do técnico e as Configurações do app ganham as seções
Documentos, Currículo e Áreas de atuação, e a ficha, também Avaliações e Anexos internos (`CADASTRO_DELIVERY = 2`;
Desempenho, da Entrega 3, segue fora). Código: `services/{technician_catalogs,technician_documents,technician_ratings}.py`,
`core/text.py` (`visible`, `fold`, `clean`, que saíram de `services/tech_profile.py`),
`models/{catalog,technician_document,technician_rating}.py`, `schemas/{technician_document,technician_rating}.py`, as
rotas em `api/routes/{catalog,technician_documents,technician_ratings}.py` e as mudanças em
`services/{tech_profile,technicians,my_profile,user_history,technician_favorites,unavailability,suggestions,onboarding,home}.py`.
Testes: `test_gestao_migration.py`, `test_technician_catalogs.py`, `test_technician_documents.py`,
`test_technician_ratings.py`, `test_central_tech_profile.py`, `test_profile_compat.py` e `test_favorites_history.py`.

**Dados** (migração `c8f2a4e6b0d3`, depois de `b7e2d4f6a8c1`).
- `area_catalog` (`ServiceArea`) e `skill_catalog` (`Skill`), em `models/catalog.py`: `id`, `name` (até 80), `name_key`
  (até 160: o nome sem acento, sem maiúsculas e com os espaços juntados, `core/text.fold`; único:
  `uq_area_catalog_name_key`, `uq_skill_catalog_name_key`), `is_active` (padrão true), `used_at` (o 1º uso: o item entrou
  no perfil de alguém pelo app, pela central ou pela ficha) e as datas. Só a área tem `code` (até 32, único:
  `uq_area_catalog_code`): o código das 10 áreas fixas de antes ("redes"). `tool_catalog` ganha `name_key` (NOT NULL,
  `uq_tool_catalog_name_key`; o `uq_tool_catalog_name` fica) e `used_at`. Os três modelos gravam o `name_key` sozinhos
  (`@validates("name")`, cortado em 160 como na migração).
- `technician_documents` (`TechnicianDocument`): `user_id` (→ users, CASCADE) ou `application_id` (→
  technician_applications, SET NULL), pelo menos um (`ck_technician_documents_owner`); `version_of_id` (→
  technician_documents, CASCADE: a versão de um arquivo substituído, com `replaced_at`: `…_version`); `kind`
  (`certification`, `personal`, `resume` ou `internal`; o anexo interno nunca é da ficha: `…_internal`), `title` (até
  80), `expires_on` (só na certificação: `…_expiry`), `file_name`, `content_type`, `size_bytes`, `storage_key`,
  `uploaded_at`, `uploaded_by_id` (SET NULL), `uploaded_via` (`app`, `central` ou `ficha`) e `client_upload_id` (único).
  Índices parciais: `uq_technician_documents_user_resume` (um currículo atual por técnico) e
  `ix_technician_documents_expiry` (as certificações atuais com validade).
- `technician_ratings` (`TechnicianRating`): `ticket_id` e `technician_id` (CASCADE), `score` (1 a 5:
  `ck_technician_ratings_score`), `comment`, `rater_name` (até 120), `source` (`central`; `client` fica para o formulário
  do cliente, depois), `created_by_id` e `updated_by_id` (SET NULL); uma por OS e técnico
  (`uq_technician_ratings_ticket_technician`).
- Nas colunas JSONB, os ids em texto: `users.service_areas` e `technician_applications.service_areas` (as áreas),
  `users.skills` `[{skill_id, level, since}]` e `technician_applications.skills` `[{skill_id, level}]`. O carimbo
  `tech_profile_stamps` ganha a parte `areas` e a `via` `central`.
- Passos de dados (laço simples; funções puras testadas em `tests/test_gestao_migration.py`, sem importar `app.*`):
  1. as 10 áreas fixas entram no catálogo, com o código;
  2. as aptidões: as 16 sugestões de antes e depois os nomes já gravados pelos técnicos e pelas fichas (por
     `created_at`), sem repetir pelo `name_key`; o nome que só aparece em ficha reprovada (também a expirada sem
     análise, que a rotina reprova) entra **desativado** (não vira escolha pública);
  3. o `name_key` do ferramental: as repetidas por ele fundem na mais antiga (ativa se alguma estava) e `users.tool_ids`
     troca o id;
  4. as áreas dos técnicos e das fichas viram ids (o código desconhecido vira uma área nova, ativa; a que só aparece em
     ficha reprovada ou expirada, desativada);
  5. as aptidões dos técnicos viram `{skill_id, level, since}` (sem "desde": o dia local do cadastro) e as das fichas,
     `{skill_id, level}`; nível desconhecido vira "basico";
  6. o 1º uso do que está nos técnicos e nas fichas não reprovadas e das ferramentas e aptidões citadas no histórico do
     cadastro (a ficha reprovada ou expirada não conta como uso: quando ela sai pela retenção, o item pode ser excluído);
  7. o carimbo `areas` (via "ficha", na data da ficha aprovada ou do cadastro) de quem tem áreas.

  Rodar de novo não muda nada. No fim, o log do alembic (`INFO [alembic.runtime.migration]`) diz quantos itens a
  migração criou em cada catálogo, com os ativos e os desativados ("c8f2a4e6b0d3: Aptidões: 19 itens criados (ativos
  17, desativados 2)"; o Ferramental, quantos ficaram), e avisa quando os ativos passam do limite ("…; acima do limite de
  300 ativos: desative em Configurações › Técnicos para poder incluir outros").
- Downgrade (`alembic downgrade b7e2d4f6a8c1`, com o código novo): apaga os eventos de OS `rating_set` e
  `rating_removed`, tira do histórico do cadastro os itens `internal_attachments` (a linha que fica vazia sai), volta as
  aptidões a `{name, level[, since]}` e as áreas a códigos, tira o carimbo `areas`, troca o `central` dos carimbos por
  `app` e apaga as tabelas novas e as colunas `name_key` e `used_at` do ferramental. Perdas: os documentos e as
  avaliações (os arquivos ficam em `MEDIA_ROOT/documents/`: limpeza manual), as áreas sem código, as aptidões que saíram
  do catálogo, a grafia que cada técnico e cada ficha deu à aptidão (volta a do catálogo: "linux" volta "Linux"; a
  renomeada na central volta com o nome novo), as ferramentas fundidas e o 1º uso.

**Rotas** (prefixo `/api/v1`; a classificação está em `tests/test_access_routes.py`; V = Visualizar, E = Editar).

| Rota | Guarda | Entrada → saída |
|---|---|---|
| `GET /technician-areas` · `/technician-skills` · `/technician-tools` (muda) | a equipe (o técnico, só os ativos) | `active` (só a gestão) → `TechCatalogItem[]` |
| `POST /technician-areas` · `/technician-skills` · `/technician-tools` | Configurações E | `{name}` → 201 `TechCatalogItem` |
| `PATCH /technician-areas/{area_id}` · `/technician-skills/{skill_id}` · `/technician-tools/{tool_id}` | Configurações E | `{name?, is_active?}` → `TechCatalogItem` |
| `DELETE /technician-areas/{area_id}` · `/technician-skills/{skill_id}` · `/technician-tools/{tool_id}` | Configurações E | → 204; com uso, 409 `CATALOG_IN_USE` |
| `GET /public/onboarding/catalog` (muda) | sem login | + `skills`; `service_areas` e `skills` com `key` = id |
| `POST /public/onboarding/{token}` (muda) | sem login | áreas e aptidões do catálogo → + `upload_token`, `upload_expires_at` |
| `POST /public/onboarding-documents` | `upload_token` | multipart → 201 `FichaDocument` |
| `POST /public/onboarding-documents/{document_id}/remove` | `upload_token` | `{token}` → 204 |
| `GET /onboarding/applications`, `…/{application_id}`, `POST …/approve` (mudam) | Homologação V / E | + `areas`; aptidões com `skill_id`; + `documents` |
| `GET`/`PATCH /me/profile` (mudam) | técnico | + `area_ids` e `documents`; aptidões por `skill_id` |
| `POST /me/profile/documents` · `POST …/{document_id}/replace` | técnico | multipart → `MyProfile` |
| `PATCH /me/profile/documents/{document_id}` · `DELETE …/{document_id}` | técnico | `TechDocumentUpdate` / nada → `MyProfile` |
| `GET /me/profile/documents/{document_id}/link` | técnico | → `DocumentLink` |
| `GET /technicians`, `GET`/`PATCH /technicians/{user_id}` (mudam) | Técnicos V / E | campos novos; o `PATCH` grava o perfil profissional |
| `GET /technicians/{user_id}/documents` | Técnicos V (anexo interno só com E) | → `TechDocument[]` |
| `POST /technicians/{user_id}/documents` · `POST …/{document_id}/replace` | Técnicos E | multipart → 201/200 `TechDocument` |
| `PATCH /technicians/{user_id}/documents/{document_id}` · `DELETE …/{document_id}` | Técnicos E | `TechDocumentUpdate` → `TechDocument` / 204 |
| `GET /technician-documents/{file_id}/download?token=` | link assinado | → o arquivo |
| `GET /technicians/{user_id}/ratings` | Técnicos V | `limit` 1 a 100 (padrão 20), `offset` → `TechnicianRatings` |
| `GET /tickets/{ticket_id}/ratings` | a gestão, com a OS na fila | → `TicketRatings` |
| `PUT`/`DELETE /tickets/{ticket_id}/ratings/{technician_id}` | a gestão, com a OS na fila | `RatingIn` → `TechnicianRating` / 204 |
| `PUT`/`DELETE /technicians/favorites/{technician_id}` (mudam) | Técnicos E | como antes, + o histórico |
| `GET /home/overview` (muda) | como antes | + `pulse.team.certifications_due` |

**Erros com código** (`CodedError`, `{"detail", "code"}` com o status da tabela; os 422 sem código seguem `{"detail"}`).

| HTTP | `code` | `detail` |
|---|---|---|
| 409 | `CATALOG_NAME_TAKEN` | "Já existe uma área com este nome" (ou aptidão, ferramenta) |
| 409 | `CATALOG_IN_USE` | "Esta área já foi usada: desative para tirar das escolhas" (ou aptidão, ferramenta) |
| 422 | `AREA_NOT_FOUND` | "Área não encontrada. Atualize a lista" |
| 422 | `AREAS_LIMIT` | "Até 20 áreas de atuação" (as ativas; a regra dos limites no perfil profissional) |
| 422 | `SKILLS_LIMIT` | "Até 30 aptidões" (as ativas; a mesma regra) |
| 422 | `AREA_REQUIRED` | "Escolha pelo menos uma área de atuação" (ficha pública) |
| 422 | `SKILL_NOT_FOUND` | "Aptidão não encontrada. Atualize a lista" |
| 422 | `SKILL_UNKNOWN_NAME` | "Atualize o app: as aptidões agora são escolhidas numa lista" (o nome fora do catálogo, do app ou da ficha de antes) |
| 422 | `SKILL_REPEATED` | "Aptidão repetida: {nome do catálogo}" |
| 422 | `DOCUMENTS_LIMIT` | "Limite de 30 documentos e certificações. Exclua um para enviar outro" |
| 422 | `INTERNAL_LIMIT` | "Limite de 30 anexos internos. Exclua um para enviar outro" |
| 404 | `DOCUMENT_NOT_FOUND` | "Este documento não existe mais. Atualize a lista" |
| 401 | `LINK_EXPIRED` / `LINK_INVALID` | "Link expirado" (vencido ou estragado) / "Link inválido" (de outro arquivo), no download |
| 404 | `FILE_MISSING` | "Arquivo não encontrado" (download) |
| 410 | `FICHA_UPLOAD_GONE` | "O prazo para enviar arquivos desta ficha acabou. Fale com a central pelo WhatsApp" |
| 409 | `APPLICATION_NOT_PENDING` | "A ficha já foi analisada. Fale com a central pelo WhatsApp" (arquivos da ficha; o reenvio da validação segue com o texto de 25/11/2026) |
| 422 | `FICHA_DOCUMENTS_LIMIT` | "Limite de 10 arquivos na ficha" |
| 409 | `RATING_NOT_CONCLUDED` | "Só a OS concluída recebe avaliação" |
| 422 | `RATING_NOT_IN_TICKET` | "Este técnico não está nesta OS" |
| 404 | `RATING_NOT_FOUND` | "Avaliação não encontrada" |

Rótulos dos erros de validação (`main.FIELD_LABELS`): `area_ids` e `service_areas` "Áreas de atuação", `skill_id`
"Aptidão", `title` "Título", `expires_on` "Validade", `file` "Arquivo", `score` "Nota", `comment` "Comentário" e
`rater_name` "Quem avaliou". Reserva dos índices únicos (`CONSTRAINT_MESSAGES`, para dois pedidos juntos que passem a
trava): "Já existe uma área com este nome" (e aptidão, ferramenta), "Já há um currículo. Atualize a lista", "Este arquivo
já foi recebido. Atualize a lista" e "Este técnico já foi avaliado nesta OS. Atualize a OS".

**Catálogos** (`services/technician_catalogs.py`, rotas em `api/routes/catalog.py`): Ferramental, Áreas de atuação e
Aptidões com uma regra só.
- Nome limpo (`core/text.clean`) de 2 a 80: curto, 422 "Informe o nome da área" (aptidão, ferramenta; `{"detail"}`);
  acima de 80, a lista do pydantic com "No máximo 80 caracteres". Repetido pelo `name_key` (sem acento e sem maiúsculas,
  também entre os desativados): 409 `CATALOG_NAME_TAKEN`, conferido sob a trava da tabela (`pg_advisory_xact_lock`):
  "Multímetro" e "multimetro" juntos dão 201 e 409; o índice único fica de reserva.
- Limite, só dos **ativos** (= `CATALOG_LIMITS`; o desativado não ocupa lugar, e a migração pode ter criado mais): 100
  áreas, 300 aptidões e 200 ferramentas ativas (422 "O catálogo aceita até 100 áreas ativas", "… 300 aptidões ativas",
  "… 200 ferramentas ativas"). Criar e reativar conferem, sob a trava da tabela; com o catálogo cheio, desative um item
  para incluir ou reativar outro.
- `PATCH` muda só o que vem (null é ignorado; 404 "Área não encontrada", "Aptidão não encontrada" ou "Ferramenta não
  encontrada"). Renomear mantém o id e vale para todos. Desativar tira das escolhas (o app, a ficha pública e os filtros
  da web) e o item fica guardado com quem tinha; reativado, volta (o item que já está ativo não confere o limite).
- `DELETE` só do que nunca foi usado: `in_use` = `used_at` gravado, ou algum técnico ou ficha com o item agora (a
  ferramenta não tem ficha). Com uso, 409 `CATALOG_IN_USE` ("desative"). A linha fica travada (`FOR UPDATE`) durante a
  exclusão, e quem grava o perfil (app, central e ficha) lê os itens escolhidos com `FOR KEY SHARE` até o commit
  (`technician_catalogs.hold`): excluir enquanto um técnico grava o item espera e responde 409 (o 1º uso já gravado); a
  exclusão que veio antes faz a gravação responder 422 "Área não encontrada. Atualize a lista" (aptidão: a mesma de
  `SKILL_NOT_FOUND`; ferramenta: "Ferramenta não encontrada. Atualize a lista."). Renomear e desativar não esperam. Um
  id que ainda assim sumir do catálogo (apagado direto no banco) é ignorado nas leituras e aparece no histórico como
  "Ferramenta removida", "Aptidão removida" ou "Área removida".
- `TechCatalogItem {id, name, is_active, technicians, applications, in_use}`, em ordem alfabética (sem acento e sem
  maiúsculas): `technicians`, os do papel técnico, com ou sem acesso, que têm o item (a regra dos filtros da lista);
  `applications`, as fichas de qualquer situação que o citam (Ferramental: 0, a ficha tem o ferramental em texto livre).
  O técnico recebe só os ativos, com os três null, e o `active` é ignorado.
- Catálogo inicial: as 10 áreas fixas de antes, com o código (Impressoras e multifuncionais, Computadores e notebooks,
  Redes e cabeamento estruturado, Wi-Fi e access points, CFTV e câmeras IP, Alarmes e controle de acesso, Telefonia e
  PABX, Servidores e storage, Nobreaks e energia, Automação comercial (PDV)); as 16 sugestões de aptidão de antes
  (`technician_catalogs.DEFAULT_AREAS` e `DEFAULT_SKILLS`, que eram `SERVICE_AREAS` e `SKILL_SUGGESTIONS` de
  `schemas/onboarding.py`) mais os nomes já gravados; as 20 ferramentas de sempre. A área criada na central não tem código.
  A operação revisa os três em Configurações › Técnicos depois de publicar.
- `GET /public/onboarding/catalog`: `service_areas` e `skills` (novo) = os ativos `{key: id, label}`, em ordem
  alfabética; `skill_suggestions` = os nomes das aptidões ativas, só para o app e a ficha abertos antes da publicação
  (sai quando o app novo estiver em todos).
- Sem evento em tempo real dos catálogos, como no Ferramental de antes: outra aba vê na próxima busca, e o app guarda
  cada catálogo na memória por 10 min.

**Perfil profissional pelo app e pela central** (`schemas/my_profile.ProfessionalProfileIn`, `services/tech_profile.py`).
- O mixin `ProfessionalProfileIn` (`vehicle_model`, `vehicle_plate`, `unavailability`, `tool_ids`, `availability`,
  `transport`, `skills`, `education` e `area_ids`) vale em `MyProfileUpdate` (via "app") e em `TechnicianUpdate` (via
  "central", Técnicos E), com os mesmos validadores e mensagens. Só o que vem no corpo muda; cada parte vem inteira.
  `PARTS` ganha `areas` (grava `users.service_areas` e o carimbo `areas`).
- **Os limites** (a regra única de áreas e aptidões): 20 áreas e 30 aptidões **ativas** (as desativadas guardadas não
  contam). A gravação passa quando a lista ativa enviada não passa do limite **ou** não cresce em relação à ativa
  guardada: quem ficou com 31 aptidões ou 21 áreas ativas porque a central reativou itens grava a lista inteira (muda o
  nível, troca um item, tira), só não acrescenta. Fora disso, 422 `AREAS_LIMIT` "Até 20 áreas de atuação" ou
  `SKILLS_LIMIT` "Até 30 aptidões". O corpo aceita até o dobro (40 áreas, 60 aptidões; acima, "No máximo N itens"), só
  como proteção. A ficha pública não tem lista guardada: até 20 e 30, também no corpo.
- Áreas (`area_ids`, ids de `GET /technician-areas`; até 40 no corpo): desativada enviada é ignorada; as desativadas
  guardadas ficam (voltam se a central reativar); desconhecida, 422 `AREA_NOT_FOUND`; o limite, a regra acima; muda
  quando o conjunto é outro.
- Aptidões (`skills`, até 60 no corpo; o limite, a regra acima): `TechnicianSkillIn` = `{skill_id, level}` ou, só
  para o app de antes, `{name, level}` (casado com a ativa de mesmo `name_key`); um e só um dos dois ("Escolha a aptidão"; `since` no corpo: "Campo não
  aceito"). `skill_id` desconhecido, 422 `SKILL_NOT_FOUND`; nome fora do catálogo, 422 `SKILL_UNKNOWN_NAME`; a mesma duas
  vezes (pelo id ou pelo nome), 422 `SKILL_REPEATED` com o nome do catálogo (saiu do schema e foi para o serviço);
  desativada enviada é ignorada e as guardadas desativadas ficam; o `since` da guardada de mesmo id fica e a nova ganha
  hoje (dia de Brasília); muda quando o conjunto de (`skill_id`, nível) é outro. Grava `[{skill_id, level, since}]`.
- Gravou Ferramental, Aptidões ou Áreas (app, central ou ficha): `mark_used` grava o 1º uso dos itens (sem mexer no
  `updated_at` do catálogo).
- Central (`PATCH /technicians/{user_id}`): trava a linha do técnico e relê (`technicians.lock_technician`, a mesma trava
  do app; `my_profile.lock` virou apelido dela); com `is_active: false`, as ofertas dele fecham antes da trava (a ordem do
  aceite). O perfil profissional é conferido antes de qualquer gravação, com as mensagens do app ("Ferramenta não
  encontrada. Atualize a lista.", os códigos de área e aptidão, turnos, placa e períodos; `transport: null` agora dá 422
  "Informe os meios de transporte", antes ignorado); grava cada parte que mudou com o carimbo `{at, via: "central"}`, a
  indisponibilidade pela regra do app (`unavailability.wanted`) e o veículo; o histórico sai via "central" e, depois do
  commit, o `profile.changed` e, quando é algo que o app mostra, o `me.profile_changed`. `TechnicianUpdate` continua sem
  `extra="forbid"`: campo desconhecido é ignorado. O `update` agora monta o histórico e devolve as mudanças.
- `MyProfile` + `area_ids` (as ativas, na ordem do nome) e `documents` (`MyDocument[]`); `skills` =
  `[{skill_id, name, level, since}]` (só as ativas, com o nome atual do catálogo, o "desde" mais novo primeiro);
  `tech_profile_updated` + `areas`, com `via` `app` | `ficha` | `central`.
- `TechnicianOut`: sai `service_areas`; entram `area_ids` (lista e detalhe), `areas: Ref[] | null` (só no detalhe:
  `[]` sem áreas; null na lista), `certification_due: CertificationDue | null`, `rating_average` (uma casa; null sem
  avaliação) e `rating_count`; `skills` com `skill_id`. Leitura a mais por página: os catálogos de aptidões e áreas
  (inteiros, só quando alguém tem item), a certificação vencendo e as avaliações (uma consulta cada).
- Aprovação da ficha (`tech_profile.from_ficha`): também as áreas (ids, sem repetir, até 20) e as aptidões
  `{skill_id, level, since}` (o "desde" é o dia local do envio), com os carimbos `areas` e `skills` via "ficha"; o item
  estragado fica de fora. O `approve` usa só `from_ficha` (saiu o `service_areas=` à parte).

**Documentos** (`services/technician_documents.py`, rotas em `api/routes/technician_documents.py`).
- Tipos (`TechDocumentKind`): `certification` (a única com validade), `personal`, `resume` (um só por técnico) e
  `internal` (anexo interno da parceria: só a central, com Técnicos E; nunca chega ao app). O técnico vê e mexe nos
  próprios certificação, documento pessoal e currículo, de qualquer origem (app, ficha ou central).
- **Enviar** (multipart): `file`, `kind`, `title`, `expires_on` ("AAAA-MM-DD") e `client_upload_id` (opcional; o app e a
  ficha sempre mandam). **Substituir** (`…/replace`): `file`, `client_upload_id` e, opcionais, `title` e `expires_on`
  (ausente mantém, "" tira a validade, data troca; o formulário é lido cru, porque o FastAPI entrega "" como ausente).
  **Editar** (`PATCH`, `TechDocumentUpdate {title?, expires_on?}`, `extra="forbid"`): sem arquivo; `expires_on` null ou
  "" tira a validade; `title` null fica. O tipo nunca muda.
- Arquivo pelo conteúdo (`storage.sniff_document`): só PDF, JPG, PNG ou WebP (GIF, HEIC, XML e HTML ficam fora, também
  com a extensão trocada; o que começa com `<`, depois do BOM e dos espaços, é recusado mesmo com um "%PDF-" no meio);
  até 10 MB (`storage.save_upload_in`); o nome limpo como na nota fiscal, com a **extensão do tipo detectado**: a certa
  fica como veio ("nr10.pdf", "FOTO.JPEG"), a de outro tipo aceito troca ("foto.png" que é JPEG vira "foto.jpg") e
  qualquer outra ganha a certa no fim ("curriculo.html" que é PDF vira "curriculo.html.pdf"; sem extensão, "rg.png"),
  até 255 caracteres. No disco, `{uuid}_{nome}` com o fim do nome até 120 bytes UTF-8 (o nome longo com acentos grava; o
  arquivo pela metade de um envio que falhou sai, e uma falha do disco nisso não troca o erro de verdade). Pastas
  `documents/{user_id}/` e `documents/fichas/{application_id}/` (a aprovação não move).
- Título limpo de 2 a 80 (o currículo é sempre "Currículo"); validade só na certificação, de 2000-01-01 a hoje + 20 anos
  (fuso da operação).
- Limites (= `DOCUMENT_LIMITS`): 30 certificações e documentos pessoais atuais por técnico (o currículo não conta), 30
  anexos internos, 10 arquivos por ficha e 3 versões por documento. Até 30 envios por hora no app (por técnico, contando
  enviar e substituir, também os recusados) e na ficha (por IP): 429 "Muitos arquivos enviados. Tente mais tarde", com
  `Retry-After`. A central não tem limite por hora.
- Uma gravação por vez de cada dono (trava "technician-documents:{user_id | application_id}"). A mesma
  `client_upload_id` do mesmo dono devolve o documento já gravado, sem gravar nada (a resposta perdida não vira documento
  repetido); de outro dono ou estragada, 422 "Envio inválido: atualize e tente de novo".
- **Versões com id estável**: substituir copia o arquivo atual para uma linha de versão (`version_of_id`, `replaced_at`
  agora, `client_upload_id` null) e grava o novo no documento, que mantém o id (`uploaded_*` agora); ficam as 3 versões
  mais novas, e a mais antiga além disso sai do banco e do disco. Currículo: enviar com um atual substitui. Excluir leva
  as versões. Os arquivos saem do disco só depois do commit; se o commit do envio falhar, o arquivo novo sai.
- Ordem: certificação (a validade mais próxima primeiro; sem validade por último), documento pessoal, currículo, anexo
  interno; dentro de cada tipo, o título sem acento e sem maiúsculas. Versões: a mais nova primeiro.
- Tipos (`lib/types.ts`): `MyDocument {id, kind, title, expires_on, file_name, content_type, size, uploaded_at, via}`
  (sem link); `DocumentLink {url, expires_at}`; `TechDocument {id, kind, title, expires_on, file: TechDocumentFile,
  previous: TechDocumentFile[], created_at, updated_at}`, com `TechDocumentFile {id, file_name, content_type, size,
  uploaded_at, uploaded_by: Ref | null, via, url}` (`url`: o link assinado de 30 min, relativo à API; `uploaded_by`
  null: o candidato, pela ficha); `CertificationDue {document_id, title, expires_on, count}`; `FichaDocument {id, kind,
  title, expires_on, file_name, size}`.
- **App** (`/me/profile/documents*`, só o técnico; tudo online, nada entra na fila offline): enviar, substituir, editar e
  excluir respondem o `MyProfile` inteiro (200; a lista em `MyProfile.documents`, sem link), e o link de 30 min
  (`GET …/{document_id}/link`) é pedido na hora. Anexo interno, versão ou documento de outro técnico: 404
  `DOCUMENT_NOT_FOUND`.
- **Central** (`/technicians/{user_id}/documents*`; 404 "Técnico não encontrado" para quem não é técnico): ver com
  Técnicos V (o anexo interno só com E, nem na lista sem ele); enviar responde 201 (ou 200 com a `client_upload_id`
  repetida ou com o currículo que trocou o arquivo do atual), e enviar, substituir e editar devolvem o `TechDocument`
  relido do banco, com as versões e os links; excluir, 204.
- **Download** (`GET /technician-documents/{file_id}/download?token=`, `file_id` = o documento ou uma versão): o token é
  `create_token("document:{id}", "download", 30 min, {"uid": quem pediu})`; foto `inline`, PDF `attachment`;
  `X-Content-Type-Options: nosniff`, `Content-Security-Policy: default-src 'none'; img-src 'self' data:; sandbox` e
  `Cache-Control: private, no-store` (documento pessoal não fica em cache do navegador, de proxy nem de CDN). Como na
  nota fiscal, o download não confere de novo o acesso de quem pediu o link.
- Mensagens sem código (422): "Escolha o arquivo" · "O arquivo está vazio" · "Envie PDF ou foto (JPG, PNG ou WebP)" ·
  "Arquivo maior que 10 MB" · "Escolha o tipo do documento" (também o `internal` vindo do app ou da ficha) · "Informe o
  título" · "O título tem no máximo 80 caracteres" · "Só a certificação tem validade" · "Confira a validade".
- **Vencimento**: `due_map` dá, por técnico, a certificação atual de menor validade entre as vencidas e as que vencem até
  hoje + 30 (`count`: quantas estão assim) → `TechnicianOut.certification_due`. `due_count` (o Início,
  `pulse.team.certifications_due`, null sem Técnicos V): os técnicos com papel técnico, Ativos na operação (com ou sem
  acesso ao app), com `certification_due`. `expiry_status`: antes de hoje `expired`; de hoje a hoje + 30 `soon`; depois
  `ok` (= `documentDue` de `lib/constants.ts`; o texto, `documentDueText`: "Vencida em 25/11/2026", "Vence hoje", "Vence
  amanhã", "Vence em 30 dias", "Válida até 27/12/2026").

**Ficha pública: áreas, aptidões e arquivos** (`services/onboarding.py` e `services/technician_documents.py`).
- `ApplicationIn.service_areas`: 0 a 20 valores de até 40 caracteres, cada um o id do catálogo ou, na ficha aberta antes
  da publicação, o código antigo ("redes"). Desconhecida ou desativada: 422 `AREA_NOT_FOUND` (a lista da ficha está
  velha); nenhuma, com o catálogo tendo alguma área ativa: 422 `AREA_REQUIRED` (sem área ativa no catálogo, passa sem
  área). `skills`: até 30 `TechnicianSkillIn` (`{skill_id, level}` ou, da ficha de antes, `{name, level}`), com os
  erros do perfil; gravadas `{skill_id, level}`, sem "desde"; a desativada é ignorada. Saíram o "Área desconhecida: …" e
  o `SkillIn`. O envio marca o 1º uso das áreas e das aptidões. A recusa pelo catálogo conta no limite de 5 fichas por IP
  por hora, como as outras recusas do envio.
- `POST /public/onboarding/{token}` responde também `upload_token` (`create_token("application:{id}", "ficha_upload",
  2 h)`, só desta ficha) e `upload_expires_at`: os arquivos vão depois do envio, sem área temporária nem arquivo de quem
  não enviou (o convite pode ser reutilizável). O texto livre "Certificações e cursos" continua.
- `POST /public/onboarding-documents` (multipart `token`, `file`, `kind` `certification` | `personal` | `resume`,
  `title`, `expires_on`, `client_upload_id`) → 201 `FichaDocument` (200 com a `client_upload_id` repetida ou com o
  currículo que trocou o da ficha). Token inválido ou vencido, ou a ficha que não existe mais: 410 `FICHA_UPLOAD_GONE`;
  ficha já analisada: 409 `APPLICATION_NOT_PENDING`; 10 arquivos: 422 `FICHA_DOCUMENTS_LIMIT`; 30 envios na hora do
  mesmo IP: 429. A ficha fica travada para leitura durante o envio: aprovar, reprovar e excluir esperam.
- `POST /public/onboarding-documents/{document_id}/remove` `{token}` → 204, só arquivo da ficha do token e pendente (410
  e 409 como no envio; já removido: 404 `DOCUMENT_NOT_FOUND`).
- `ApplicationSummary` + `areas: Ref[]` (todas as gravadas, também as desativadas, pelo nome atual; `service_areas`
  passa a ser ids). `ApplicationDetail.skills: [{skill_id, name, level}]` (também as desativadas, em ordem alfabética) e
  `documents: TechDocument[]` (os arquivos que vieram da ficha, com as versões e os links de 30 min de quem abriu). Na
  ficha **aprovada** os arquivos já são do técnico (o app pode ter trocado o arquivo): só saem para quem tem Técnicos em
  Visualizar; com só a Homologação, `documents` vem `[]` (nem os links). A pendente e a reprovada mostram os da ficha a
  quem tem a Homologação.
- Aprovar (`attach_to_user`): os documentos da ficha (e as versões) passam ao técnico (`user_id`), sem mover arquivo e
  mantendo o `application_id`; a linha "Aprovado na homologação (HOM-…)" ganha um item `documents` por arquivo ("incluiu
  Certificação NR10 (vence 10/12/2027)").
- Ficha apagada (o pedido do titular, que agora trava a ficha, e a rotina de retenção): `drop_for_application` apaga os
  documentos só dela antes da ficha (o envio em curso termina antes e sai junto) e os arquivos saem do disco depois do
  commit, com a foto (`technician_documents.remove_files`; saiu `onboarding.remove_photos`).

**Avaliações do cliente** (`services/technician_ratings.py`, `api/routes/technician_ratings.py`).
- Até o módulo de OS ter o formulário do cliente, a central registra na OS concluída (resolvida ou fechada) a avaliação
  que o cliente fez de cada técnico dela. Uma por OS e técnico: o responsável ou um auxiliar com papel técnico (o analista
  que assumiu a OS fica fora); quem saiu da OS e já tem avaliação ainda é corrigido ou excluído, não avaliado de novo.
- `PUT /tickets/{ticket_id}/ratings/{technician_id}` `RatingIn {score, comment?, rater_name?}` (`extra="forbid"`; vazio
  vira null; o comentário guarda as linhas): nota inteira de 1 a 5 ("Escolha uma nota de 1 a 5"); comentário até 1000 e
  quem avaliou até 120 ("No máximo {n} caracteres"). OS aberta: 409 `RATING_NOT_CONCLUDED`; técnico que não está na OS
  (sem avaliação): 422 `RATING_NOT_IN_TICKET`. Igual ao gravado: 200 sem mudança (sem evento nem histórico); corrigir
  grava `updated_by` (e `source` `central`). Trava "technician-rating:{ticket_id}:{technician_id}": dois pedidos juntos
  dão um registro só. → `TechnicianRating`.
- `DELETE …/ratings/{technician_id}` → 204; sem avaliação, 404 `RATING_NOT_FOUND`; também pede a OS concluída (409). A
  OS reaberta mantém as avaliações, só para consulta.
- `GET /tickets/{ticket_id}/ratings` → `TicketRatings {concluded, technicians: [{technician: Ref, role: "assignee" |
  "helper" | "former", rating: TechnicianRating | null}]}`: o responsável, os auxiliares e quem saiu com avaliação (por
  nome).
- Guarda: a gestão (`TicketManagerUser`) com a OS visível (`tickets.get_visible_ticket`; outra fila, 403
  `QUEUE_FORBIDDEN`): é do núcleo da OS, sem tela própria. O técnico recebe 403.
- `GET /technicians/{user_id}/ratings?limit=&offset=` (Técnicos V) → `TechnicianRatings {average, count, items}`: a média
  com uma casa (ROUND_HALF_UP: [4, 5, 4, 4] → 4.3; null sem avaliação) e a contagem de todas, e a página, a mais nova
  primeiro. Vale a fila de quem pede, como no Elo (`technician_levels.hidden_tickets`): com "Somente a própria fila", a
  avaliação de OS de outra fila vem com `ticket` = `{id: null, code: null, title: "OS de outra fila", location: null,
  resolved_at, hidden: true}` e `comment` e `rater_name` null (ficam a nota, as datas e quem registrou); a web mostra
  "OS de outra fila" sem link. A média e a contagem continuam com todas.
- `TechnicianRating {id, ticket: {id, code, title, location, resolved_at, hidden}, technician: Ref, score, comment,
  rater_name, source, created_at, created_by, updated_at, updated_by}` (`updated_by` null: nunca corrigida; `ticket.id` e
  `ticket.code` só são null com `hidden` true, na ficha do técnico; na OS, `hidden` é sempre false).
- Rastro: na OS, os eventos `rating_set` (`from_value` "4 de 5" ou null, `to_value` "5 de 5", `note` = o comentário,
  `data {technician_id, technician_name}`) e `rating_removed` (`from_value`), só da gestão (`managers_only` e nos tipos
  internos de `GET /tickets/{id}/events`), e o `ticket.updated` com `fields: ["ratings"]` só para a gestão, sem push; no
  cadastro do técnico, o histórico `ratings` e o `profile.changed`. Nada em `/me/*` nem no app, fora do Elo e do
  relatório do cliente.

**Favoritos** (`services/technician_favorites.py`). Nenhuma rota nova: `PUT`/`DELETE /technicians/favorites/{technician_id}`
gravam no histórico do cadastro do técnico a linha `favorites` (via central, com a nota do pedido em `note`), com `to`
({c} = "Cidade-UF" na grafia das lojas): "fixado em {c}" · "tirado da lista de {c}" · "voltou para a regra em {c}" (a
decisão apagada) · "nota alterada em {c}". Nada mudou: nenhuma linha (o upsert de quem decidiu e quando continua). O
`DELETE` trava a cidade como o `PUT` (espera a decisão em curso) e só grava a linha quando apagou a decisão de verdade:
dois "Voltar para a regra" juntos dão 200 e 200 e uma linha só. Depois do commit, o `profile.changed` só para a gestão
(favorito não chega ao técnico). Inativo e Bloqueado seguem fora dos automáticos.

**Sugestão de técnicos** (`services/suggestions.py`). As áreas do técnico (ids do catálogo) se comparam com a OS pelo
código das 10 áreas de antes (`area_catalog.code`): a área nova, sem código, ou desativada não entra. O motivo "Atende …"
usa o nome atual do catálogo, em ordem alfabética ("Atende CFTV e câmeras IP, Redes e cabeamento estruturado"; antes,
rótulos curtos como "Atende CFTV, redes"). Saiu a reserva das áreas da ficha aprovada.

**Histórico do cadastro e tempo real** (`services/user_history.py`).
- `skills` passa a comparar o conjunto (`skill_id`, nível), com o texto pelo nome atual do catálogo ("Linux (Básico)",
  em ordem alfabética; a que saiu do catálogo, "Aptidão removida"); `areas` (novo, em `DELTA_FIELDS`: o que saiu em
  `from`, o que entrou em `to`) pelos nomes ("Área removida"). Os nomes vêm de `technician_catalogs.picked`, só dos ids
  do técnico.
- Linhas de `record` (`from` null, `to` = a frase):
  - `documents` (certificação, documento pessoal e currículo) e `internal_attachments`, com {nome} = "{Tipo} {título}"
    ("Certificação NR10"; o currículo, "Currículo"): "incluiu {nome}" (+ " (vence dd/mm/aaaa)") · "substituiu o arquivo
    de {nome}" (+ " (vence dd/mm/aaaa)" ou " (sem validade)" quando a validade mudou junto; trocando também o título,
    antes vem a linha "renomeou …") · "renomeou {Tipo} {antigo} → {novo}" · "mudou a validade de {nome}: {antes} →
    {depois}" ("sem validade" no vazio) · "excluiu {nome}";
  - `ratings`: "registrou OS-000123: 4 de 5" · "corrigiu OS-000123: 4 → 5 de 5" · "corrigiu OS-000123" (só o
    comentário ou quem avaliou) · "excluiu a avaliação de OS-000123";
  - `favorites`: as frases de Favoritos, acima.
- `for_viewer`: além do `hide_payout` (sem Pagamentos), quem não tem Técnicos E recebe os itens `internal_attachments`
  com `from`/`to` "***" (null continua null; na web, "Anexos internos alterados").
- `profile.changed` em toda gravação nova, também de documentos, anexos internos, avaliações e favoritos, só para a
  gestão com Técnicos ou Pagamentos. Na web, nenhum desses campos avisa no sino: só atualizam as telas.
- **`me.profile_changed`** (novo, só para o técnico; `ME_PROFILE_EVENT` de `lib/constants.ts`): quando a gravação não
  veio do app (`via` central, ficha ou link) e mexe em algum campo que o app mostra (`APP_FIELDS`: os do cadastro, a
  foto, as formas de recebimento, o perfil técnico com as áreas e os documentos), `publish_changed` manda também
  `{"type": "me.profile_changed", "occurred_at", "data": {}}`, endereçado só a ele (`audience.user_ids`) e sem quem fez.
  Nunca pela situação, pelo acesso, pela senha, pelos favoritos, pelas avaliações nem pelos anexos internos. O app relê
  `GET /me/profile` (ver `mobile/README.md`, Configurações). Cada aviso tem o próprio `try`: um que falha não segura o
  outro nem desfaz a gravação. A validação pelo link do e-mail (via "link", `email_verified`) também avisa o app.

**Na central (web).**
- **Configurações › Técnicos** (`components/settings/TechCatalogCard.tsx` e `lib/techCatalog.ts`; saiu
  `ToolCatalogCard`): três cartões, Áreas de atuação, Aptidões e Ferramental, com a coluna Técnicos ("{n} técnicos" abre
  `/tecnicos?area|aptidao|ferramenta={id}`, só do item ativo e com Técnicos V), a Situação e Editar; a busca a partir de
  13 itens; "Nova área", "Nova aptidão" e "Nova ferramenta"; o diálogo com "Nome" e "Ativa", as dicas ("Muda também para
  3 técnicos.", "Sai das escolhas e fica guardada em 3 técnicos.", "Volta para 3 técnicos.") e o uso ("Em uso: 3
  técnicos e 1 ficha." ou "Já foi usada: desative para tirar das escolhas."). **Excluir** só com `in_use === false`, com
  confirmação. O nome repetido é avisado antes do 409; um 404 ou 409 ao salvar relê a lista.
- **Ficha do técnico** (`/tecnicos/{id}`): o menu passa a ter Documentos (Dados pessoais e cadastrais), Currículo e
  Áreas de atuação (Perfil profissional), Avaliações e Anexos internos (Gestão). Anexos internos só com Técnicos E
  (`fichaMenu(canPayouts, canEditTechnicians)`; quem abre o endereço sem o acesso vê o aviso no lugar).
  - Perfil profissional editável com Técnicos E: Dias e horários (com a indisponibilidade), Transporte (com o veículo),
    Formação, Áreas de atuação, Aptidões (do catálogo, com o nível) e Ferramental, cada seção com o próprio Salvar e o
    `PATCH` só do que mudou; o carimbo "Informado pela central em {dd/mm/aaaa}" ao lado dos de antes ("Informado pelo
    técnico em …", "Da ficha da homologação, …"). Saiu `HomologationAreas`.
  - Documentos, Currículo e Anexos internos (uma consulta para as três seções, relida a cada 20 min): os blocos
    "Certificações" e "Documentos pessoais"; cada documento com o título, o selo da validade (`documentDueText`: vermelho
    vencida, âmbar vencendo, "Válida até …" neutro), "{arquivo} · {tamanho} · Enviado pelo técnico em …" (ou "Enviado
    por {nome} em …", "Da ficha da homologação, …"), **Abrir** (outra aba; com a lista lida há mais de 25 min, relê antes
    para pegar o link novo) e, com Técnicos E, Substituir, Editar (não no currículo) e Excluir (pergunta antes);
    "Versões anteriores ({n})". O diálogo: "Título" (com as sugestões; não no currículo), "Validade" (só na
    certificação) e o arquivo (PDF ou foto até 10 MB, conferido antes; o servidor confere de novo pelo conteúdo).
  - Avaliações: a média com as estrelas e "{n} avaliações", a lista da mais nova para a mais antiga (a OS abre no painel;
    a loja, a conclusão, a nota, até 2 em vermelho, o comentário, "Avaliado por …" e "Registrada por … em …" + " ·
    corrigida por …"), "Ver mais" de 20 em 20 e "Nenhuma avaliação."; sem ações (a avaliação se registra na OS).
  - Favoritos: a estrela tira dos favoritos (com Desfazer), Fixar, Editar nota, "Tirados da lista" com "Voltar para a
    lista" e "Incluir cidade" (a busca da cidade e a nota até 300).
  - Histórico: os rótulos novos (Áreas de atuação, Documentos, Anexos internos, Favoritos, Avaliações); `areas` como
    lista (incluiu, tirou); os outros "{rótulo}: {to}"; com "***", "Anexos internos alterados".
- **Lista de Técnicos**: pede `GET /technicians?q=&limit=5000` (só a busca vai ao servidor) e filtra na tela
  (`lib/techListFilter.ts`), um valor por filtro, combinados com E; cada opção mostra quantas linhas a lista terá ao
  escolhê-la. Filtros: Cidade (a região de atuação, sem exigir UF), UF, Situação, Acesso ao app, Área, Aptidão e
  Ferramenta (com busca), Grupo, Dia, Turno, os chips "Favoritos" e "Certificação vencendo" (título "Vencidas ou
  vencendo em até 30 dias"), Cadastro incompleto e Elo; "Limpar filtros" (a aba e a ordem ficam). Na URL
  (`lib/technicians.ts`): `cidade` ("Cidade Exemplo-SP"; aceita o `cidade` + `uf` dos links antigos), `uf`, `situacao`
  (`ativo`, `inativo`, `bloqueado`), `acesso` (`liberado`, `sem-acesso`), `area`, `aptidao`, `ferramenta` e `grupo` (os
  ids), `dia` (`seg` a `dom`), `turno` (`manha`, `tarde`, `noite`, `madrugada`), `favorito=sim`,
  `certificacao=vencendo`, `incompleto`, `elo` e `ordem`; valor desconhecido vira vazio. Na linha, a estrela "Favorito
  em {cidades}" e o selo da certificação.
- **Planilha** (gerada na tela; `TECH_CSV_HEADER` em `lib/techListFilter.ts`), com o cabeçalho:

  ```
  nome;email;celular;grupo;cidade;uf;regiao_atuacao;situacao;situacao_motivo;acesso_app;email_validado;forma_recebimento;ultimo_acesso;ultima_os;os_abertas;elo;elo_em_risco;ferramental;disponibilidade;transporte;cnh;aptidoes;areas_atuacao;favorito_em;certificacao_vencendo;avaliacao_media;avaliacoes;perfil_tecnico_atualizado_em
  ```

  As áreas pelo nome, em ordem alfabética, com "; "; `favorito_em` "Cidade-UF; …"; `certificacao_vencendo` "{título}
  vencida em dd/mm/aaaa" ou "{título} vence em dd/mm/aaaa" (vencer hoje conta como "vence"); `avaliacao_media` com uma
  casa e vírgula (vazia sem avaliação). O Exportar espera o ferramental, as áreas e os favoritos. Sem CPF, RG,
  nascimento nem dados de recebimento.
- **Início**: no cartão Equipe, "1 técnico com certificação vencendo" ou "{n} técnicos com certificação vencendo", com o
  link para `/tecnicos?certificacao=vencendo&situacao=ativo` (só com Técnicos V e n > 0).
- **OS**: o cartão **Avaliação do cliente** (aba Geral, no painel e na página, abaixo do formulário), com a OS concluída
  ou com alguma avaliação: uma linha por técnico (o nome, "Responsável", "Auxiliar" ou "Saiu da OS", as estrelas e "{n}
  de 5", o comentário, "Avaliado por …", "Registrada por …", ou "Sem avaliação."; sem técnico, "Nenhum técnico nesta
  OS."); com a OS concluída e editável, "Registrar" ou "Editar" abre o diálogo "Avaliação de {nome}" ("Nota",
  "Comentário" até 1000, "Quem avaliou" até 120, "Excluir" com confirmação; toasts "Avaliação salva" e "Avaliação
  excluída"). No Histórico da OS, "registrou a avaliação do cliente" e "excluiu a avaliação do cliente", com o técnico e
  a nota.
- **Links**: o nome do técnico vira link real da ficha (Ctrl/⌘+clique e o botão do meio abrem outra aba), com Técnicos
  V e quando a pessoa tem papel técnico: na aba Geral ("Ver ficha" no Colaborador), nas ofertas, nos pagamentos da OS,
  na avaliação, em Atividades do dia e no detalhe do Mapa; em Pagamentos, em outra aba.
- **Homologação**: a URL guarda `aba` (aprovadas, reprovadas ou links), `q`, `uf`, `area` (ids separados por vírgula),
  `veiculo=sim` e a ficha aberta (`?ficha=`, com uma entrada no histórico: o Voltar fecha); o nome na tabela é link
  real; Atuação e o filtro de áreas pelos nomes de `areas` (o id da URL que não está em lugar nenhum, "Área removida");
  as aptidões com o nível; a seção **Documentos**, só quando há, com o tipo e sem ações.
- **Ficha pública** (`/cadastro-tecnico/{token}`): as áreas em fichas do catálogo (até 20; sem área no catálogo, o grupo
  some) e as aptidões pela busca "Buscar aptidão", em cartões com o nível (até 30); manda `skill_id` (com o catálogo de
  antes, os nomes e os códigos); `DRAFT_VERSION` 3 (o rascunho antigo perde áreas e aptidões). Depois do envio, o bloco
  **Documentos (opcional)**: Certificações ("Adicionar certificação"), Documentos pessoais ("Adicionar documento") e
  Currículo ("Adicionar currículo", um só); cada cartão com "Título" (as sugestões; não no currículo), "Validade" (só na
  certificação) e "Tirar foto" / "Escolher arquivo", e escolher o arquivo já envia; "Envie até as {hora}."; até 10
  arquivos; 409 e 410 travam o bloco com o texto do servidor; 429 "Muitos envios. Espere um pouco e tente de novo."; sem
  rede, "Sem internet. Tente de novo.". A ficha enviada, os arquivos recebidos e os cartões abertos ficam guardados na
  aba (sessionStorage) até o prazo: se a câmera recarregar a página, "Ficha enviada!" e os documentos voltam.
- **Tempo real**: os campos novos do `profile.changed` só releem a base técnica (`["technicians"]`) e o que depende de
  cada um (áreas: as sugestões e a contagem do catálogo de áreas; aptidões: a contagem do catálogo; favoritos: os
  favoritos por cidade e as sugestões; documentos: o Início). A avaliação (`ticket.updated` com `ratings`) relê a OS.
- Com a API de antes (a prévia ao vivo, até a publicação): Áreas e Aptidões de Configurações e as seções Documentos,
  Currículo, Anexos internos e Avaliações mostram "Indisponível no momento. Tente de novo mais tarde." com "Tentar de
  novo"; o Ferramental fica sem Excluir; pelo `isPreGestao` (`lib/techProfileEdit.ts`: o detalhe sem `area_ids`), Áreas
  de atuação diz "Indisponível no momento" e as outras cinco seções do perfil profissional ficam só de leitura, com
  "Indisponível no momento." para quem tem Técnicos E; na lista, Área, Aptidão e o chip da certificação somem; o cartão
  da avaliação na OS some (404).

**No app** (detalhes em `mobile/README.md`, Configurações): as telas Documentos, Documento e Currículo (Dados pessoais e
cadastrais e Perfil profissional) e Áreas de atuação; as Aptidões pelo catálogo (`{skill_id, level}`; "Adicionar
aptidão" escolhe várias de uma vez); o carimbo "Atualizado pela central em {dd/mm/aaaa}" nas seis telas do perfil
profissional, quando a central mudou a parte por último; o `me.profile_changed` relê o cadastro. Com a API de antes
(`hasCadastroE2` falso), Documentos, Currículo e Áreas de atuação dizem "Indisponível" e as Aptidões seguem pelo nome.

**Aviso de privacidade.** `PRIVACY_VERSION` = "2026-12-02" em `backend/app/schemas/onboarding.py` e nas duas cópias de
`constants.ts` (publicada noutro dia, vira a data do dia, nos três lugares, no mesmo commit). O texto passa a citar os
documentos enviados na ficha ou no app (documentos pessoais, certificações com a validade, se informada, e o currículo);
o perfil técnico "informado na ficha, no app ou pela central"; a conferência das certificações em "Para quê"; a seção
nova **Avaliações e anexos internos**, depois de "Situação na operação" (a nota de 1 a 5 e o comentário do cliente sobre
um atendimento concluído e os documentos internos da parceria ficam só com a equipe, não aparecem no app e não mudam o
Elo); em "Por quanto tempo", a ficha reprovada é excluída com a foto e os arquivos, e o documento substituído guarda as
três versões anteriores mais recentes (excluído, saem todas); e, em "Seus direitos", os documentos. No app, o cartão de
Hoje diz "Agora ele inclui documentos, currículo e avaliações.". O texto pede a revisão do dono ou do jurídico antes de
publicar.

**Publicação.**
1. Antes, o `pg_dump -Fc` do banco, como no cadastro V2. A migração roda no start da API nova (`alembic upgrade head`,
   `c8f2a4e6b0d3`), antes de ela atender. Ela não apaga coluna da API de antes, mas converte as áreas e as aptidões
   gravadas para ids do catálogo e torna obrigatório o `name_key` do ferramental: não deixe a API de antes no ar com o
   banco migrado. Para voltar: `alembic downgrade b7e2d4f6a8c1` com o código novo (as perdas estão em Dados), depois o
   código de antes, apagando do contêiner `/app/alembic/versions/20261126_c8f2a4e6b0d3_gestao_dos_tecnicos.py` (o
   `docker cp` por cima não apaga arquivo; o mesmo roteiro do cadastro V2).
2. A web e a API sobem juntas, a web segundos antes (`PRIVACY_VERSION`): a ficha aberta antes pede para recarregar e não
   envia; se enviar sem ler a versão, a API aceita os códigos de área e os nomes de aptidão.
3. O app sobe depois da API. O app de antes com a API nova: lê as aptidões (com o nome), grava pelo nome (fora do
   catálogo: 422 "Atualize o app…"), sugere pelas `skill_suggestions` e não vê documentos, áreas nem o
   `me.profile_changed`. O app novo com a API de antes: Documentos, Currículo e Áreas de atuação "Indisponível"; as
   Aptidões pelo nome, e a folha de incluir diz que o servidor ainda não tem a lista.
4. Os arquivos ficam em `MEDIA_ROOT/documents/` (o volume das notas e das fotos; nada muda em `deploy/`).
5. A web e o app deste ambiente ficam à frente da API até a publicação (a prévia ao vivo): rota nova dá 404 e campo novo
   vem ausente, e as telas mostram os estados acima (nada quebra). Até lá, não mande documentos de verdade pela prévia.
6. Depois de publicar, a operação revisa os catálogos iniciais em Configurações › Técnicos e confere uma gravação de cada
   parte (documento, avaliação, área, aptidão).

**Privacidade (LGPD).** Documentos: só o próprio técnico (nunca os anexos internos) e a central com Técnicos (os anexos
internos só com Editar); o arquivo sai por link assinado de 30 min, ficam as 3 versões anteriores e a ficha reprovada é
apagada com os arquivos. Avaliações e anexos internos: só a central; nada no app nem em `/me/*`, fora do Elo. O
`me.profile_changed` não leva dado nenhum. O aviso de privacidade "2026-12-02" cita tudo isso.

## Elo por pontos: regras e livro

**Por quê.** O documento do QA "ELO por pontos" troca o elo de 12 meses por uma categoria pelo saldo de pontos: a abertura
sai da quantidade histórica de atendimentos concluídos e, depois, a categoria sobe ou desce com os ganhos e as perdas.
Etapa 1 (27/11/2026): as regras em Configurações › Elo (só a central), o livro de pontos imutável (tabela, serviço e
gatilho; sem tela nem rota) e a permissão "Elo: confirmar ocorrências". Nada muda para o técnico: o elo de 12 meses
([Elo dos técnicos](#elo-dos-técnicos-2026-11-18)) continua valendo até a ativação (Etapa 2). Nenhum valor que o QA deixou
pendente foi inventado (os +10/+5/−10 da conversa não entram). Código: `services/{level_rules,level_ledger}.py`,
`api/routes/level_rules.py`, `models/level_points.py` e `schemas/level_rules.py`. Testes: `test_level_rules.py`,
`test_level_ledger.py` e `test_level_rules_migration.py`.

**Dados** (migração `d9e1f3a5b7c2`, depois de `c8f2a4e6b0d3`).
- `system_settings["level.rules"]` (chave própria: o app lê `GET /settings/field`): `{version, activated_at,
  activated_by, items: {chave: {value, origin ("qa"|"default"|"central"), changed_at, changed_by: {id, name}|null,
  approved: {value, text, at, by: {id, name}}|null}}}`; `confirmers` não tem `value` (sai dos perfis de acesso). A
  migração grava as sugestões do QA "a validar" e as pendentes vazias (`ON CONFLICT DO NOTHING`) e, se a chave entrou,
  o 1º histórico (Sistema, "Sugestões do QA e padrões, a validar"). Sem a linha (o banco dos testes), vale o mesmo
  documento, versão 1, e a 1ª gravação grava o seed antes.
- `level_rule_changes` (`LevelRuleChange`): `id`, `actor_id` (users, SET NULL; null = Sistema), `action` (`seed` |
  `save` | `approve` e, desde a Etapa 2, `activate`: a ativação, com `changes` vazio e a nota), `changes` (JSONB
  `[{item, from, to}]` com os textos da tela; `from` null no seed e na aprovação), `note` e `created_at`; índice
  `ix_level_rule_changes_created` (created_at, id).
- `technician_level_entries` (`TechnicianLevelEntry`), o livro (vazio nesta etapa): `technician_id` (users, RESTRICT),
  `seq` (1, 2, 3... por técnico), `kind` (`LevelEntryKind`: `opening`, `completion`, `on_time`, `late`, `abandonment`,
  `rework_failure`, `adjustment`, `reversal`, `recategorization`; rótulos em `LEVEL_ENTRY_KIND_LABELS` =
  `LEVEL_ENTRY_KIND`), `points` (os aplicados, com sinal), `rule_points` (os da regra quando o aplicado foi outro: a
  perda cortada pelo saldo mínimo, o estorno e o lançamento de novo; abaixo, em **Histórico válido refeito**),
  `balance_before`/`balance_after`, `tier_before` (null só na abertura)/`tier_after`, `ticket_id` (tickets, RESTRICT,
  indexado), `activity_id` (desde a Etapa 2, FK `fk_technician_level_entries_activity_id_ticket_activities` para
  `ticket_activities`, RESTRICT, e índice `ix_technician_level_entries_activity_id`; ver
  [Atividades da OS](#atividades-da-os-2026-12-01)), `opening_count` (só na abertura), `reason`,
  `occurrence` (até 160) com `generation` (0), `reverses_id` (o lançamento estornado; RESTRICT), `created_by_id` (users,
  RESTRICT; null = Sistema) e `created_at`. Únicas: `uq_technician_level_entries_seq` (técnico, seq), `…_occurrence`
  (ocorrência, geração) e `…_reverses_id`. Checks `ck_technician_level_entries_*`: `balance` (antes + pontos = depois),
  `counters`, `first` (o 1º é a abertura, do zero e sem categoria anterior), `tier_before`, `reversal`, `author` (ajuste e
  estorno com autor), `reason`, `opening_count`, `rule_points` (null ou diferente de `points`) e `sign` (abertura ≥ 0;
  conclusão e chegada no SLA ≥ 0 com a regra > 0, porque o lançamento de novo pode aplicar 0; atraso, abandono e retorno
  com falha ≤ 0; ajuste ≠ 0; recategorização = 0; estorno livre).
- Imutável: o gatilho de linha `technician_level_entries_immutable` (BEFORE UPDATE OR DELETE) recusa com o erro 23001 e o
  nome dele, e a API responde 409 "Lançamento de pontos não muda nem se apaga: use o estorno". As FKs RESTRICT não deixam
  apagar técnico, autor nem OS com lançamento. TRUNCATE não dispara gatilho de linha: a limpeza dos testes e a da
  demonstração passam (o `WIPE_SQL` do importador do Field Control começa pelo livro). O banco dos testes nasce dos
  modelos, com o gatilho (event `after_create`, o mesmo SQL da migração).
- Volta: `alembic downgrade c8f2a4e6b0d3` apaga a chave `level.rules`, o gatilho, a função e as duas tabelas (o histórico
  das regras se perde; o livro está vazio).

**As 13 regras**, na ordem da tela (`RULE_KEYS` e `RULE_LABELS` em `schemas/level_rules.py` = `LEVEL_RULE_ORDER` e
`LEVEL_RULE_LABEL` em `lib/constants.ts`):

| chave | rótulo | valor | ao publicar | aceita |
|---|---|---|---|---|
| `count_bands` | Abertura por atendimentos | `{silver, gold, diamond}`, o início de cada uma; Bronze em 0 | 51 · 101 · 151 (QA) | 1 a 100.000, crescentes |
| `points_bands` | Faixas de pontos | `{bronze, silver, gold, diamond}`; abaixo da Prata é Bronze, mesmo negativo; Diamante sem fim | 100 · 901 · 1.401 · 1.850 (QA) | 0 a 1.000.000, crescentes |
| `opening_bonus` | Bônus de abertura | abertura = início da faixa + bônus | 100 (QA) | 0 a 1.000.000, a abertura dentro da faixa |
| `completion_gain` | Atendimento concluído | ganho (0 = não gera) | em branco | 0 a 1.000 |
| `on_time_gain` | Chegada dentro do SLA | ganho | em branco | 0 a 1.000 |
| `late` | Chegada fora do SLA | `{mode: "deduct"\|"no_gain", points}` (`no_gain` grava `points` null) | em branco | `deduct`: 1 a 1.000 |
| `abandonment_loss` | Abandono confirmado | perda | 80 (QA) | 80 a 10.000 |
| `rework_loss` | Retorno com falha confirmada | perda | 50 (QA) | 50 a 10.000 |
| `min_balance` | Saldo mínimo | `"negative"` \| `"zero"` | em branco | a lista |
| `arrival_tolerance` | Tolerância do SLA de chegada | minutos (no limite conta no prazo) | em branco | 0 a 240 |
| `arrival_time` | Hora da chegada | `"server"` \| `"device"` | em branco | a lista |
| `confirmers` | Quem confirma abandono e retorno | o administrador, os perfis e os ajustes próprios com "Elo: confirmar ocorrências" em Editar | Supervisor | só leitura |
| `app_reasons` | Motivos no app | booleano | `false` | — |

As cinco do QA e `app_reasons` são obrigatórias; as outras podem voltar a vazio (o saldo mínimo, só sem o elo ativo e
sem pontos no livro). Faixas contíguas por construção: só o
início é guardado (o fim é o início da próxima menos 1). Estado de cada regra pelo valor comparável (o valor; no bônus,
`{bonus, points_bands}`, e faixa nova pede nova aprovação da abertura; em quem confirma, `{profiles, people}` com os ids
ordenados): `pending` (vazio), `approved` (igual ao aprovado; voltar ao valor aprovado volta a aprovar) e `to_validate`
(o resto). Textos (`value_text`, com ponto de milhar; null = falta definir): "Bronze 0 a 50 · Prata 51 a 100 · Ouro 101
a 150 · Diamante 151 ou mais", "100 pontos: Bronze 200 · Prata 1.001 · Ouro 1.501 · Diamante 1.950", "Ganha {n}
pontos" / "Não gera pontos", "Desconta {n} pontos" / "Só deixa de ganhar", "Perde 80 pontos", "Pode ficar negativo" /
"Para em zero", "{n} min", "Hora do servidor" / "Hora do aparelho", "Administrador · Supervisor · Ana Exemplo (ajuste
próprio)" e "Desligado" / "Ligado (sem pontos)".

**Rotas** (só a central; técnico e cliente: 403 "Sem permissão para esta ação"). Na tabela rota → tela, `setup.settings`
ganha V: `GET /level-rules`, `/level-rules/history` e E (só administrador e supervisor): `PUT /level-rules`,
`POST /level-rules/approve`.
- `GET /level-rules` (Configurações, ver; padrão: administrador e supervisor, o analista só com o perfil) →
  `LevelRulesOut {version, active, activated_at, activated_by: Ref|null (desde a Etapa 2: quem ativou), values (os 12
  valores; null = falta definir), items: {chave: {state, origin (null em quem confirma), text (null = falta definir),
  changed: {at, by: Ref|null}|null, approved: {at, by, text}|null}}, missing: {define, approve} (na ordem da tela),
  confirmers: {profiles: Ref[], people: Ref[]}, can_edit}`. Cria os perfis padrão que faltarem e faz commit; as regras
  não são gravadas. `can_edit`: administrador ou supervisor com Configurações em Editar.
- `PUT /level-rules` (Configurações, editar; só administrador e supervisor) `LevelRulesIn` (os 12 valores, todos, e a
  `version` lida; inteiros e booleano estritos) → `LevelRulesOut`. O que mudou ganha `origin` "central", quem e quando; a
  aprovação fica guardada; `version` + 1 e uma linha `save` com o texto que mudou (o do bônus também quando mudam as
  faixas). Nada mudou: nada é gravado. 409 `LEVEL_RULES_CHANGED` "As regras do elo mudaram em outra tela. Recarregue"
  (outra versão); 422 `LEVEL_RULE_INVALID` com o 1º problema, na ordem da tela (abaixo); 422 `LEVEL_MIN_BALANCE_LOCKED`
  "Depois da ativação do elo, o saldo mínimo não muda" quando o saldo mínimo muda com o elo ativo ou com pontos no livro
  (nada é gravado; a tela mostra a regra só para leitura depois da ativação).
- `POST /level-rules/approve` (a guarda do PUT) `{version, keys, confirmers?: {profiles: uuid[], people: uuid[]}}` (1 a
  13 chaves) → `LevelRulesOut`: aprova as pedidas que estão `to_validate` (valor, texto, quem e quando; `version` + 1 e
  uma linha `approve`); a aprovada fica como está (nada a aprovar: nada gravado); uma vazia dá 422 `LEVEL_RULE_EMPTY`
  "Falta definir: {rótulo}" e nada é aprovado; 409 `LEVEL_RULES_CHANGED` (outra versão). Quem confirma sai dos perfis de
  acesso e muda sem subir a versão: a tela manda em `confirmers` os ids de `confirmers.profiles` e `confirmers.people`
  do GET que ela mostrou, e quem confirma a validar só é aprovado com esses ids iguais aos de agora (comparados como
  texto, sem repetição e ordenados). Sem o campo ou com ids diferentes: o mesmo 409 `LEVEL_RULES_CHANGED` "As regras do
  elo mudaram em outra tela. Recarregue", e nada é gravado, nem as outras chaves do pedido. As outras regras não pedem o
  campo; quem confirma já aprovado fica como está, sem conferir. O saldo mínimo a validar com o elo ativo ou com pontos
  no livro: o mesmo 422 `LEVEL_MIN_BALANCE_LOCKED` do PUT, e nada é gravado. Desde a Etapa 2, com o elo ativo: a
  aprovação que deixaria o Bônus de abertura fora do que vale (as faixas de pontos sem o bônus, ou o bônus sem as faixas)
  dá 422 `LEVEL_RULES_TOGETHER` "Com o elo ativo, aprove junto: Faixas de pontos e Bônus de abertura", e nada é gravado,
  nem as outras chaves do pedido (o bônus mudado com as faixas já aprovadas aprova sozinho); faixas de pontos aprovadas
  recategorizam, na mesma transação, quem mudou de faixa (ver
  [Elo por pontos: abertura e ativação](#elo-por-pontos-abertura-e-ativação)).
- `GET /level-rules/history` (a guarda do GET) `?limit=` (1 a 200, padrão 50) `&before={created_at}|{id}` (os da última
  linha recebida) → `[{id, created_at, action, actor: Ref|null (null = Sistema), note, changes: [{item, from, to}]}]`,
  do mais novo para o mais antigo. `before` estragado: 422 "Página do histórico inválida. Recarregue a tela". `action`:
  `seed`, `save`, `approve` e, desde a Etapa 2, `activate` (a ativação: `changes` vazio e a nota "Abertura de 12
  técnicos: Bronze 9 · Prata 2 · Ouro 1 · Diamante 0").
- Gravar e aprovar: uma gravação por vez (`pg_advisory_xact_lock(hashtextextended('level-rules', 0))`, a trava
  exclusiva das regras), com a versão conferida depois da trava.

O 422 `LEVEL_RULE_INVALID` é "{rótulo}: {mensagem}", a mesma da tela com inicial minúscula e sem ponto: "Faixas de
pontos: o início do Ouro tem de ser maior que o da Prata"; "use um número inteiro de {mín} a {máx}" (fora da faixa,
obrigatório vazio, não inteiro, perda acima de 10.000); "use minutos inteiros de 0 a 240" (tolerância); "com este bônus,
a abertura da Prata (1.401) passa do fim da faixa (1.400)"; "no mínimo 80 pontos" (abandono) e "no mínimo 50 pontos"
(retorno); "escolha se o atraso desconta pontos ou só deixa de ganhar" e "informe quantos pontos o atraso desconta".
Tipo errado (texto, decimal, null no booleano): o 422 de validação de sempre.

**Trava de ativação.** `level_rules.activation_missing(doc, confirmers)` dá as regras `pending` ou `to_validate`, na
ordem da tela: a ativação (Etapa 2) recusa com 422 `LEVEL_RULES_PENDING`. `effective(doc)` devolve só os valores
aprovados (a mudança vale depois de aprovada, mesmo com o elo ativo; o bônus, só com as faixas aprovadas com ele). O
saldo mínimo é a exceção: com o elo ativo ou com pontos no livro ele não muda (422 `LEVEL_MIN_BALANCE_LOCKED`), porque o
livro refaz o histórico com o aprovado agora e os saldos gravados seguiram o de antes. `activated_at` e `activated_by` só
a ativação grava (Etapa 2, `POST /level-opening/activate`); antes dela, `active` fica falso e o livro recusa tudo menos a
abertura.

**Livro** (`services/level_ledger.py`; sem rota própria: desde a Etapa 2, a ativação, `POST /level-opening/activate`,
abre os saldos, aprovar as faixas com o elo ativo recategoriza e `GET /technicians/{id}/level` mostra o saldo):
`current(db, technician_id)` (o último `seq`) e
`balances(db, ids)` (`DISTINCT ON`) → `Balance {technician_id, points, tier, seq, entry_id, at}`; `post(db, technician,
*, kind, points, reason, occurrence, actor, ticket_id, activity_id, rules)`; `open_balance(db, technician, count,
actor)`; `adjust(db, technician, *, points, reason, actor, request_id, ticket_id)`; `reverse(db, entry_id, *, reason,
actor)`; desde a Etapa 2, `tier_since(db, ids)` (o "desde" da categoria de vários técnicos numa consulta: o último
lançamento que mudou a categoria), `valid_entry(db, occurrence)` (a última geração, se não foi estornada),
`opening_entry(db, technician_id)` e `open_balances(...)` (a abertura em lote, só da ativação).
Todo lançamento: primeiro a trava compartilhada das regras (`pg_advisory_xact_lock_shared(hashtextextended('level-rules',
0))`, antes de ler as regras; salvar, aprovar, revisar e ativar pegam a exclusiva); só técnico, menos no estorno (o
lançamento original existe: o estorno vale mesmo que a pessoa não seja mais técnica); só as regras aprovadas; fora a
abertura, o elo ativo; um por técnico de cada vez (`pg_advisory_xact_lock(hashtextextended('level-points:{id}', 0))`,
com o último lançamento lido depois da trava; dois técnicos, em ordem de id e depois da compartilhada); a
mesma `occurrence` vale uma vez por geração (estornada, a correção entra na geração seguinte); fora a abertura, pede um
lançamento anterior; os pontos aplicados (abaixo); a categoria pelas faixas aprovadas (Diamante sem teto). Abertura: a
categoria pela contagem, o saldo = início + bônus, `opening:{técnico}`, "Abertura: 73 atendimentos concluídos" ("1
atendimento concluído"); não pede o elo ativo (a ativação abre os saldos antes de gravar `activated_at`). Ajuste:
−10.000 a 10.000, diferente de zero, motivo de 10 a 500 caracteres (grava o texto limpo), autor, `adjustment:{id do
diálogo}`. Estorno: motivo de 10 a 500, a mesma OS e atividade, `reversal:{id}` e `reverses_id`.

**Histórico válido refeito.** Correção = estorno + o lançamento de novo, que entra no lugar da ocorrência; o saldo é o
do histórico válido refeito: os lançamentos que não são estorno nem foram estornados, cada um com os pontos da regra
(`rule_points` quando houver, senão `points`), na ordem da ocorrência (o `seq` da 1ª geração daquela `occurrence` no
livro do técnico), aplicando a partir de 0 o saldo mínimo aprovado agora a cada passo. Os pontos aplicados, sempre com
o saldo mínimo sobre o saldo atual (`apply_floor`; em zero, a perda para no zero):
- lançamento novo (geração 0: abertura, ajuste e os do sistema): os da regra; cortados, a regra fica em `rule_points`;
- estorno: refeito sem o original − refeito com ele; pode dar 0 (o estorno fica registrado). `rule_points` = os
  aplicados do original ao contrário, quando o estorno aplicou outro;
- lançamento de novo (geração 1 em diante, por `post`, `open_balance` ou `adjust`, de uma ocorrência cuja última geração
  foi estornada): entra no lugar da ocorrência (o `seq` da 1ª geração dela no livro do técnico; no fim, se ela ainda não
  passou por ele); refeito com o novo no lugar − refeito sem ele.
  `rule_points` = os da regra, quando o aplicado foi outro. Ajuste de novo que não muda o saldo: 422
  `LEVEL_ADJUST_NO_EFFECT`.

O ganho aplicado fica entre 0 e o da regra e a perda, entre a da regra e 0. Com "Pode ficar negativo", tudo fica exato (o
estorno é −pontos e o lançamento de novo, os pontos da regra). Com "Para em zero", a correção não apaga penalidade nem
cria pontos: abertura 73 (1.001), abandono −80 (921), estorno da abertura −921 (`rule_points` −1.001, saldo 0) e a
abertura de novo com 101 atendimentos aplica +1.421 (`rule_points` 1.501), Ouro com 1.421, o mesmo saldo de abrir com
101 e perder 80.

Tudo isso pede o mesmo saldo mínimo para o livro inteiro: ele não muda com o elo ativo nem com pontos lançados (acima).
Antes de lançar, o estorno e o lançamento de novo conferem que o saldo atual é o do histórico refeito; se não for (o
saldo mínimo mudou por fora), 409 `LEVEL_HISTORY_MISMATCH` e nada é lançado (a diferença sobre o saldo gravado criaria
pontos ou deixaria uma penalidade que não sai mais). O lançamento novo (geração 0) segue sobre o saldo gravado.

| código | HTTP | mensagem |
|---|---|---|
| `LEVEL_NOT_TECHNICIAN` | 422 | "Pontos só para técnicos" |
| `LEVEL_RULES_PENDING` | 422 | "Falta aprovar as regras do elo: {rótulos}" |
| `LEVEL_NOT_ACTIVE` | 422 | "O elo por pontos ainda não está ativo" |
| `LEVEL_DUPLICATE` | 409 | "Esta ocorrência já foi lançada no elo" |
| `LEVEL_NO_OPENING` | 422 | "O técnico ainda não tem saldo de abertura" |
| `LEVEL_ADJUST_POINTS` | 422 | "Use um número inteiro de −10.000 a 10.000, diferente de zero" |
| `LEVEL_REASON` | 422 | "Escreva o motivo com 10 a 500 caracteres" |
| `LEVEL_ADJUST_NO_EFFECT` | 422 | "Com o saldo mínimo em zero, este ajuste não muda o saldo" |
| `LEVEL_NOT_REVERSIBLE` | 422 | "Estorno e recategorização não se estornam" |
| `LEVEL_ALREADY_REVERSED` | 409 | "Este lançamento já foi estornado" |
| `LEVEL_HISTORY_MISMATCH` | 409 | "O saldo do técnico não confere com o histórico do elo: a correção não foi lançada" |
| — | 404 | "Lançamento não encontrado" |

Erros do banco (`CONSTRAINT_MESSAGES`, 409), de reserva para duas gravações juntas: o gatilho → "Lançamento de pontos não
muda nem se apaga: use o estorno"; `uq_technician_level_entries_occurrence` → "Esta ocorrência já foi lançada no elo";
`…_reverses_id` → "Este lançamento já foi estornado"; `…_seq` → "Outro lançamento deste técnico entrou agora. Tente de
novo".

**Permissão.** "Elo: confirmar ocorrências" (`base.level_confirm`, `/pendencias-elo`, níveis Sem acesso ou Editar, dica
"Confirmar ou dispensar abandono e retorno"), depois de Técnicos no catálogo: supervisor Editar; analista e perfil criado
na tela, Sem acesso; administrador sempre. Nenhuma rota usa o item até as Etapas 3 e 4 (abandono, retorno e a fila
"Pendências do elo"); Configurações › Elo mostra quem o tem. Perfil ou ajuste com "Visualizar" nele: 422 "Elo: confirmar
ocorrências só tem Sem acesso ou Editar". O catálogo passa a ter 20 telas.

**Privacidade.** Pontos só na central (nesta etapa, as regras em Configurações › Elo; o extrato vem na Etapa 5). O app e
`GET /me/level` não mudam e nunca recebem pontos (`lib/constants.ts`, que o app também recebe, não tem números). O aviso de
privacidade muda antes de ligar a ativação em produção (Etapa 6: `LEVEL_ACTIVATION_ENABLED` só liga com ele e o app da
Etapa 5).

**Publicação.** A API primeiro (tabelas vazias, gatilho, `level.rules` e o 1º histórico), depois a web; o app não sai.
Até lá, a central deste ambiente fica à frente da API: `GET /level-rules` dá 404 e a seção Elo mostra o erro com "Tentar
de novo", sem quebrar Configurações.

## Atividades da OS (2026-12-01)

**Por quê.** O elo por pontos conta atendimentos por visita, não por OS (a OS é a missão; a atividade é a visita,
"Atividade 2", no vocabulário do Field Control e do QA). Etapa 2 do elo por pontos: cada visita vira uma linha gravada,
mantida pelo fluxo de hoje (a montagem no começo de cada escrita e os ganchos nos pontos únicos de escrita da OS), com o
histórico (Field Control e nativas) montado em lotes; a aba só leitura "Atividades" na OS; e corrigir quem atendeu uma OS
resolvida ou fechada deixa de pedir acesso ao app. "Atividades do dia" ([acima](#atividades-do-dia)) continua igual: é
derivada na hora, uma linha por OS. Nada muda para o técnico. Código: `services/ticket_activities.py` (a máquina, a
montagem e os ganchos), `services/ticket_activities_history.py` (as marcas, a montagem pelo histórico e os lotes),
`services/level_hooks.py` (os efeitos no livro de pontos, sem efeito até a abertura e ativação do elo),
`models/ticket_activity.py`, `schemas/ticket_activities.py`. Testes: `test_ticket_activities.py`,
`test_ticket_activities_history.py` e `test_activities_migration.py`.

**Dados** (migração `e2a4c6e8f0b1`, depois de `d9e1f3a5b7c2`).
- `ticket_activities` (`TicketActivity`): `ticket_id` (tickets, CASCADE), `seq` (1, 2, 3... por OS; único com a OS,
  `uq_ticket_activities_ticket_seq`), `source` (`native` | `fieldcontrol`), `external_ref` (o id da atividade no Field
  Control), `technician_id` (users, SET NULL, indexado: o responsável da atividade), `technician_name` (só no Field
  Control sem técnico achado), `helper_ids` (uuid[], os auxiliares durante a atividade, sem o responsável),
  `scheduled_start`/`scheduled_end` (o combinado; no Field Control, sempre nulo) e `scheduled_set_at` (quando o combinado
  foi gravado: a abertura da atividade que nasceu com agenda, ou a hora em que o início mudou; mudar só o fim não mexe),
  `en_route_at`/`en_route_declared_at` e `arrived_at`/`arrived_declared_at` (a 1ª saída e a 1ª chegada desta atividade:
  a hora do servidor e a do aparelho), `arrival_source` (`app` | `app_offline` | `central` | `fieldcontrol`; nulo ⇔ sem
  chegada), `arrival_distance_m`, `finished_at`/`finished_declared_at`, `result` (`open` | `completed` | `unproductive` |
  `rescheduled` | `reassigned` | `cancelled` | `unfinished`), `reason_id` (unproductive_reasons, SET NULL)/`reason` (a
  improdutiva nativa), `opened_at`, `corrected_from_id`/`corrected_at`/`corrected_by_id` (a última correção do técnico de
  uma OS concluída), `times_corrected` (JSONB `{"en_route" | "arrival" | "finished": [antigo, novo]}`, ISO; numa 2ª
  correção do mesmo campo, o antigo continua o original), `times_corrected_at`/`times_corrected_by_id`, `created_at`,
  `updated_at`. Uma em aberto por OS (`uq_ticket_activities_open`, índice único parcial `WHERE result = 'open'`); checks
  `ck_ticket_activities_finished` (em aberto ⇔ sem fim), `_seq` (≥ 1), `_arrival` (chegada ⇔ fonte) e `_schedule_set`
  (combinado ⇔ carimbo). FKs de usuário SET NULL, como o responsável da OS. Ninguém muda `ticket_id` nem `seq`, e nenhuma
  atividade é apagada (só pelo CASCADE da OS). Os ganchos gravam por SQL direto: a linha da OS não é gravada por eles (a
  versão não sobe nem gera conflito no app).
- `ticket_activity_backfill` (as marcas do histórico): `ticket_id` (PK, tickets, CASCADE), `created_at`, `failed_at` e
  `error` (até 200: só o tipo do erro e o nome da restrição, sem dado). A migração marca toda OS que já existe
  (`INSERT ... SELECT id FROM tickets ON CONFLICT DO NOTHING`).
- `level_opening_reviews`, `level_openings` (uma linha só, `uq_level_openings_singleton`) e `level_opening_records`: a
  estrutura da abertura do elo pelo histórico (as rotas vêm com a abertura e a ativação). O livro de pontos ganha a FK de
  `activity_id` (RESTRICT) e o índice dela.
- Rótulos (`core/labels.py`, só a central, fora do `/meta`; iguais aos de `lib/constants.ts`): `ACTIVITY_RESULT_LABELS`
  (Em aberto, Concluída, Improdutiva, Remarcada, Técnico trocado, Cancelada, Sem desfecho), `ARRIVAL_SOURCE_LABELS` (Pelo
  app, Pelo app sem internet, Pela central, Field Control), `OPENING_EXCEPTION_LABELS`, `OPENING_DECISION_LABELS` e
  `OPENING_RECORD_STATUS_LABELS`.

**Regras** (a máquina, pura). Abertas O = `new`, `triage`, `assigned`, `scheduled`, `en_route`, `in_progress`,
`on_hold_*`, `reopened`; finais F = `resolved`, `closed`, `cancelled`; em campo = `en_route`, `in_progress`, `on_hold_*`.
Invariante: OS em O com responsável T tem exatamente uma atividade em aberto, de T; fora disso, nenhuma. Nova atividade de
T em t: `seq` = máximo + 1, nativa, os auxiliares de agora sem T, aberta em t; a agenda da OS só entra se não venceu
(início ≥ t), com o carimbo t.

| # | quando | o que faz |
|---|---|---|
| R1 | o responsável muda (a pessoa; trocar só o grupo não conta), OS resolvida ou fechada | corrige a última concluída: o técnico novo (tirar o responsável deixa a concluída sem técnico), fora dos auxiliares; `corrected_from` = o técnico dela antes (ela sem técnico: fica o `corrected_from` que já tinha, e nulo quando ficaria igual ao novo: Alfa → ninguém → Beta fica "era Alfa"; Alfa → ninguém → Alfa, sem "era"); `corrected_at/by`; efeito "corrigida" com o técnico dela antes e o novo. Sem concluída: nada |
| R1 | idem, OS cancelada | nada |
| R1 | idem, OS em O | fecha a aberta como `reassigned`; com o novo, abre a dele |
| R2 | → `en_route` | garante a aberta; 1ª saída: hora do servidor e a do aparelho |
| R2 | → `in_progress` | garante a aberta; 1ª chegada: a hora, a do aparelho, a fonte (técnico com a hora do aparelho: `app_offline`; técnico sem: `app`; gestão: `central`) e a distância. Retomada: nada |
| R2 | de em campo → `assigned`, `scheduled`, `new` ou `triage` | a aberta iniciada fecha `rescheduled` e, com responsável, abre outra ("Nova visita") |
| R2 | → `resolved` | garante a aberta (com responsável) e fecha `completed`; efeito "concluída" |
| R2 | → `cancelled` | fecha a aberta como `cancelled` |
| R2 | → `reopened` (de F) | com responsável e sem aberta: abre o retorno (sem a agenda vencida) |
| R2 | → `closed`, `on_hold_*` | nada |
| R2 | outra mudança | repara a invariante (abre a que falta) |
| R3 | a agenda da OS muda | aberta não iniciada: com o início mudado e o dela vencido, fecha `rescheduled` e abre outra com a agenda nova (mesmo no passado: remarcar é explícito); senão troca no lugar (o carimbo muda com o início; nulo sem agenda). Aberta iniciada ou nenhuma: nada |
| R4 | improdutiva no momento v | v = a hora do aparelho aceita; sem ela, o início da última ida a campo quando a agenda nova da OS ficou; senão, agora. A aberta posterior a v com a anterior do mesmo técnico remarcada depois de v: a improdutiva é da anterior (ela vira `unproductive`, com o motivo e a hora do aparelho; o fim fica) e a aberta continua com a agenda da OS. Senão fecha a aberta como `unproductive` e abre outra do técnico, com a agenda que a OS manteve se não venceu |
| R5 | auxiliares mudam | os da aberta, sem o responsável |
| R6 | "Corrigir horários" | por campo: a atividade do valor antigo; sem ela, na OS do Field Control a concluída de maior `seq` e na nativa a de menor chegada (na conclusão, a concluída de maior `seq`). Grava o novo, zera a hora do aparelho do campo e guarda o par em `times_corrected`; a fonte não muda; só corrige valor que existe |

O sync "já aplicada" (a central já tinha feito a mudança pelo técnico): a hora do aparelho aceita e anterior à gravada
preenche só o campo vazio na última atividade dele com aquele passo (a saída; a chegada, que passa a "Pelo app sem
internet", com a distância se faltava; o fim da última concluída). O horário do servidor, a OS e o histórico não mudam.

**Montagem e ganchos.** `prepare` é o 1º passo de todo caminho que grava na OS (o PATCH, atribuir, assumir, mudar a
situação, a improdutiva, corrigir horários, o acompanhamento, o aceite da oferta, o cancelamento pelo portal, cada OS do
fechamento automático, o sync "já aplicada" e o GET das atividades): trava a linha da OS (`SELECT id ... FOR UPDATE`, sem
reler a OS; a versão segue conferida) e, com a marca sem falha, monta pelo histórico com a OS de antes da operação, os
eventos nativos anteriores a ela e todos os do Field Control (abaixo, em **Histórico**). Os ganchos rodam nos pontos
únicos de escrita (`_change_status`, agora assíncrono, `_assign`, `_set_helpers`, a agenda do PATCH e da transição, a
improdutiva, os horários corrigidos): OS ainda marcada (falha registrada) → não mexem; senão a máquina, as linhas e os
efeitos para o livro de pontos (`level_hooks.on_completed` e `on_corrected`), cada um no seu SAVEPOINT (erro de regra do
livro ou do banco desfaz só o efeito e vai para o log; impasse e falha de serialização sobem). No PATCH, a agenda entra
depois do técnico e antes dos auxiliares: quem sai fica com a agenda dele, a atividade nova pega a já gravada e os
auxiliares novos caem nela. O `push` do sync trava as linhas de todas as OS do lote, em ordem de id, antes das
operações; o fechamento automático trava as OS em ordem de id e pula as travadas (a OS em edição fecha na rodada
seguinte), conferindo a situação sob a trava. No `push`, o impasse (40P01) ou a falha de serialização (40001) de uma
operação sobe (`db.errors.retryable`): o lote inteiro responde 503
`{"detail": "Outra gravação ao mesmo tempo. Tente de novo"}` (o `CONCURRENT_WRITE` de `main.py`, sem `code`) sem
gravar nada, nem as operações anteriores do lote, nem o registro delas, nem aviso em tempo real; o app mantém a fila e
reenvia o lote (`SERVER_DOWN` em `mobile/src/lib/sync.ts`; as operações são idempotentes por `client_op_id`). Antes
virava `rejected`, e o app descartava a ação. Os outros erros de uma operação continuam virando `rejected`.

**Histórico.** A marca (`ticket_activity_backfill`) vem da migração (toda OS que existia) e do importador do Field
Control (cada OS que ele insere, na mesma transação; a pulada por já existir não é marcada; o `--report` conta as
marcadas em `counts.tickets.activities_marked`); a OS criada pela API nasce com atividades e nunca é marcada. Montar uma
OS: num SAVEPOINT, reivindica a marca (`DELETE ... WHERE failed_at IS NULL RETURNING`: duas montagens da mesma OS nunca
rodam juntas), lê os eventos nativos anteriores à operação (`created_at < now`) e todos os eventos e apontamentos do
Field Control (guardam a hora do Field Control: um com hora no futuro não some da montagem), monta e grava. A que falha
volta ao SAVEPOINT (a marca também), ganha `failed_at` e `error` e vai para o log: o lote pula, o `prepare` não tenta de
novo, os ganchos não mexem nas atividades dela, a operação segue; `retry_failed` limpa as falhas. A montagem nunca lança
pontos.
- Field Control (eventos com `data.source = "fieldcontrol"`): cada `assigned` é uma âncora (o id da atividade em
  `data.task`); as concluídas e as improdutivas, em ordem de hora, casam com elas pelo técnico (ou pelo nome, com a
  normalização da migração `e4b6d8f0a2c3`), e a chegada da concluída vem do apontamento do Field Control. A âncora que é
  a única com a hora de uma cancelada fica separada (a cancelada sem completedAt fica na hora da criação da task): a
  concluída ou a improdutiva só fica com ela quando não sobra outra (a task criada no instante do cancelamento, ou a
  cancelada sem âncora própria). Depois as canceladas: a âncora livre de hora igual, senão a mais antiga até a hora
  delas. Âncora sem desfecho fica `unfinished` (o fim é o desfecho ou a âncora seguinte, senão o último evento do Field
  Control da OS) ou, na OS aberta com o técnico dela, a aberta. Fonte da chegada `fieldcontrol`, sem agenda nem
  auxiliares.
- Nativas e as OS do Field Control com eventos nativos: os eventos alimentam a mesma máquina, em ordem, partindo do
  que o Field Control montou. "Corrigir horários" move eventos de qualquer origem (a saída, a 1ª chegada e a última
  conclusão, também os do Field Control): por isso a montagem desfaz as correções em todos os eventos antes de montar
  (o Field Control monta com as horas de antes), e o `times_corrected` aplica a R6 na hora dele, como o gancho. A OS do
  Field Control corrigida antes da marca (ou com a marca em falha) fica igual à corrigida depois, menos quando outro
  evento com o mesmo destino já está na hora antiga (OS do Field Control com várias visitas: o antigo gravado é o
  início de outra task, e a 1ª visita fica sem a chegada).
- Lotes de até 100 OS, cada um na sua sessão e transação (`FOR UPDATE OF t SKIP LOCKED`: a OS em edição fica para o
  `prepare` dela). Job "Atividades do histórico", a última rotina das rotinas periódicas (a primeira rodada 10 min depois
  da subida): blocos até o limite ou o tempo, cada um com o seu commit. Idempotente: OS sem marca nunca é remontada.

**Rota.** `GET /tickets/{id}/activities` (o núcleo da OS: toda a gestão, com a visibilidade de filas; técnico e cliente,
403; OS de outra fila, 403 `QUEUE_FORBIDDEN`) → `[{id, seq, source, external_ref, technician: Ref|null, technician_name,
helpers: Ref[], scheduled_start, scheduled_end, en_route_at, en_route_declared_at, arrived_at, arrived_declared_at,
arrival_source, arrival_distance_m, finished_at, finished_declared_at, result, reason, opened_at, corrected_from:
Ref|null, corrected_at, corrected_by: Ref|null, times_corrected, times_corrected_at, technician_role}]`, em ordem de
`seq`. OS com marca sem falha: monta na hora (com a linha travada) e grava; marca com falha: devolve o que houver. Sem
pontos. `technician_role` é o papel de agora do cadastro de `technician` (nulo sem cadastro, como na do Field Control
só com o nome): o responsável pode ser da gestão (o analista que assumiu a OS, o e-mail do escritório no Field
Control), e só o técnico tem ficha.

**Aba "Atividades"** (na OS, depois de "Prazos"; só leitura; chave `["ticket", id, "activities"]`, relida pelas mutações
da OS e pelo tempo real): "**Atividade {seq}** · {responsável}" (+ "e mais N" auxiliares) · {resultado} (· motivo); as
horas (Combinado ou Aberta, Saída, Chegada, Fim); "Técnico corrigido em {dd/mm} por {nome} (era {nome})", "Horários
corrigidos em {dd/mm}" e "Field Control". O nome leva à ficha só com `technician_role` = `technician` (e com acesso a
Técnicos); o da gestão fica só com o nome, sem cadastro vem o nome do Field Control e, sem os dois, "Sem técnico".
Vazio: "Nenhuma atividade ainda." e, só com a OS aberta, "A atividade começa quando a OS ganha um técnico." (na
resolvida, fechada ou cancelada, ganhar um técnico não abre atividade).

**Corrigir quem atendeu.** Com a OS resolvida ou fechada, `POST /tickets/{id}/assign` (e `assignee_id` no `PATCH`) aceita
qualquer pessoa da equipe, sem acesso ao app e fora de Ativo inclusive; o evento `assigned` leva `data.correction: true` e
não gera push ("Nova OS atribuída" nem "saiu da sua lista"). A web busca em `GET /users/assignable?all=true`
(`app_access` diz quem está sem acesso). Com a OS aberta ou cancelada, como antes.

**Erros do banco** (`CONSTRAINT_MESSAGES`, 409), de reserva (o serviço trava a OS e a ativação trava as regras antes):
`uq_ticket_activities_open` → "Esta OS já tem uma atividade em aberto. Tente de novo"; `uq_level_openings_singleton` → "A
abertura do elo já foi registrada".

**Publicação e volta** (a cadeia `c8f2a4e6b0d3` → `d9e1f3a5b7c2` → `e2a4c6e8f0b1`: só depois da Entrega 2 e da Etapa 1
publicadas).
1. **Backup antes**: o `pg_dump -Fc` do banco direto para o host, conferido com `pg_restore -l`, como no
   [Cadastro V2](#cadastro-v2-2026-11-25) (**Publicação**, item 1).
2. **A API primeiro, com a antiga parada antes da migração.** O deploy deste ambiente é o `docker cp` de `backend/app` e
   `backend/alembic` para o contêiner da API e o `docker restart` dele (o comando do contêiner roda
   `alembic upgrade head` ao subir), ou o `docker compose up -d --build`. Nunca o `docker compose up -d` sem `--build`
   depois de um `docker cp`: ele recria o contêiner pela imagem e joga fora o código copiado (a linha nova
   `LEVEL_ACTIVATION_ENABLED` do `docker-compose.yml` força essa recriação). A migração marca todas as OS; o job monta o
   histórico a partir de 10 min depois da subida, e a 1ª escrita ou leitura das atividades de uma OS marcada monta
   antes. Depois, a web (a aba Atividades chama a rota nova em toda OS); o app não sai (as cópias de `lib/` vão no
   próximo build). A chave `LEVEL_ACTIVATION_ENABLED` fica desligada.
3. **Conferir só lendo**: a aba Atividades numa OS do Field Control e numa nativa; a página "Abertura do elo" em
   "Preparando…" e depois com os números; Configurações › Elo "Ainda não ativo"; o app do técnico igual; se há "Corrigir
   horários" em OS do Field Control (só para saber: a montagem desfaz, acima em **Histórico**). E, logo depois de
   **toda** subida da API nova, nenhuma OS sem marca, sem atividade e com `assigned` para uma pessoa (no `psql` do
   banco, o 1º comando). Se houver (OS gravada por uma API sem os ganchos, como o código antigo rodando com a migração
   aplicada), o 2º marca essas OS para a montagem pelo histórico:

   ```sql
   SELECT t.id FROM tickets t
   WHERE NOT EXISTS (SELECT 1 FROM ticket_activity_backfill b WHERE b.ticket_id = t.id)
     AND NOT EXISTS (SELECT 1 FROM ticket_activities a WHERE a.ticket_id = t.id)
     AND EXISTS (SELECT 1 FROM ticket_events e WHERE e.ticket_id = t.id
                 AND e.event_type = 'assigned' AND e.to_value IS NOT NULL);

   INSERT INTO ticket_activity_backfill (ticket_id, created_at)
   SELECT t.id, now() FROM tickets t
   WHERE NOT EXISTS (SELECT 1 FROM ticket_activity_backfill b WHERE b.ticket_id = t.id)
     AND NOT EXISTS (SELECT 1 FROM ticket_activities a WHERE a.ticket_id = t.id)
     AND EXISTS (SELECT 1 FROM ticket_events e WHERE e.ticket_id = t.id
                 AND e.event_type = 'assigned' AND e.to_value IS NOT NULL)
   ON CONFLICT DO NOTHING;
   ```

   A que continua na lista depois de montada não tem atividade mesmo (por exemplo, o técnico entrou com a OS já
   cancelada).
4. **Para voltar, só antes da ativação do elo** (a API nova não sobe ou dá um erro grave):
   1. com o código **novo** ainda no contêiner da API (nele mesmo, com `docker exec`; um contêiner novo da imagem pode
      ter o código antigo), `alembic downgrade d9e1f3a5b7c2`. Perde as atividades gravadas pelos ganchos (a nova subida
      marca todas as OS de novo e remonta pelo histórico) e as revisões da abertura do elo;
   2. recoloque o código antigo **e** apague do contêiner
      `/app/alembic/versions/20261201_e2a4c6e8f0b1_atividades_e_abertura_do_elo.py`: o `docker cp` por cima não apaga
      arquivo, e com ele lá o `alembic upgrade head` do start aplica a migração de novo, sem erro e sem os ganchos
      (as OS que o código antigo criar ficam sem marca e sem atividade, fora da abertura do elo);
   3. reinicie, confira no contêiner que `alembic current` dá `d9e1f3a5b7c2` e volte a web anterior.

   Depois da ativação não há volta: com uma linha em `level_openings` ou um lançamento do livro com `activity_id`,
   `alembic downgrade d9e1f3a5b7c2` recusa antes de apagar qualquer coisa (`RuntimeError` "O elo por pontos já foi
   ativado: a e2a4c6e8f0b1 não desce (o livro aponta para as atividades)"), e o banco continua em `e2a4c6e8f0b1`.

## Elo por pontos: abertura e ativação

**Por quê.** Etapa 2 do elo por pontos (01/12/2026): a categoria inicial de cada técnico sai do histórico de
atendimentos concluídos (por atividade, a visita: [Atividades da OS](#atividades-da-os-2026-12-01)), com as exceções
revisadas pela central, a simulação antes de ativar e a ativação numa transação, que abre o saldo de todos e registra a
abertura. Depois dela, a conclusão ganha pontos, a correção do técnico de uma OS concluída move o ganho, quem chega
depois abre pelo registro, faixas novas recategorizam, o selo sai do livro e o elo de 12 meses
([Elo dos técnicos](#elo-dos-técnicos-2026-11-18)) fica arquivado. A ativação só roda com a chave do servidor ligada
(`LEVEL_ACTIVATION_ENABLED`, desligada até a Etapa 6). Código: `services/level_opening.py`, `services/level_hooks.py`,
`api/routes/level_opening.py`, `schemas/level_opening.py` e `models/level_opening.py`. Testes: `test_level_opening.py`,
`test_level_hooks.py` e o `LEVEL_RULES_TOGETHER` de `test_level_rules.py`.

**Dados** (migração `e2a4c6e8f0b1`, com as atividades).
- `level_opening_reviews` (`LevelOpeningReview`): uma revisão por atividade (`activity_id` PK, FK `ticket_activities`
  CASCADE): `decision` (`count` | `exclude`), `technician_id` (o escolhido no "Contar"; users, RESTRICT; só com
  `count`, check `ck_level_opening_reviews_technician`), `kind` (o motivo da exceção na hora da revisão; null = contava
  por padrão), `activity_technician_id` (o técnico da atividade na hora, sem FK), `reason` (10 a 500, o texto limpo),
  `decided_by_id` (users, RESTRICT) e `decided_at`. A nova substitui; "Voltar ao padrão" apaga. Congeladas depois da
  ativação.
- `level_openings` (`LevelOpening`, uma linha: `uq_level_openings_singleton`): `activated_at` = `cutoff_at` (o corte),
  `activated_by_id`, `fingerprint`, `rules` (as três regras da abertura com o texto), `totals` (`{totals,
  reconciliation, context}`) e `technicians` (a lista da simulação que gerou a impressão: `[{technician_id, counted,
  pending, helper, file_count, tier, opening_points}]`).
- `level_opening_records` (`LevelOpeningRecord`, só INSERT): um por atendimento recebido na ativação, com
  `ticket_id` (cópia sem FK: filtro e máscara de fila; uma FK pegaria a linha da OS na ativação), `technician_id`,
  `credited_id` (quem recebe o atendimento; null fora dos considerados), `status` (`counted`, `included`, `excluded`,
  `pending`), `kind` e `finished_at`.

**O que conta.** Recebidos = atividades concluídas com o fim até o corte (agora na simulação; o instante da ativação no
registro), fora as OS ainda marcadas para montar pelo histórico, na ordem (fim, `seq`, id). Cada uma cai na 1ª regra que
valer (`kind`, rótulos em `OPENING_EXCEPTION_LABELS` = `OPENING_EXCEPTION`): 1. `no_technician` "Sem técnico
identificável"; 2. `not_technician` "Responsável não é técnico" (gestão que pegou a OS, e-mail do escritório no Field
Control); 3. `cancelled_ticket` "OS cancelada"; 4. `no_arrival` "Concluída sem chegada" (só nativa: a do Field Control
sem chegada conta); 5. `duplicate` "Mesmo técnico de novo na OS" (a 1ª do técnico na OS que passou nas regras 1 a 4
conta; as seguintes esperam revisão, e a revisão não muda quem é a 1ª); senão conta (`kind` null). Auxiliar não conta
(aparece como informação). A revisão vale enquanto a atividade tem o mesmo `kind` e o mesmo técnico da hora da revisão
e, no "Contar" com técnico escolhido, ele ainda tem papel técnico; senão fica desatualizada (`stale`) e vale a situação
de agora. Situação final: `counted` (por padrão, creditada ao técnico), `included` (contada na revisão, para o técnico
dela ou o escolhido), `excluded` ou `pending` (exceção sem revisão: fica fora). Considerados = `counted` + `included`,
pelo creditado.

**Por técnico** (todos com papel técnico, de qualquer situação e acesso): `counted` (os considerados creditados a ele),
`pending` (as exceções da atividade dele), `helper` (como auxiliar), `file_count` (a contagem de hoje até o corte: o
atendimento das Estatísticas, `attended_clause` sem janela, numa consulta agrupada; explica a diferença), `tier`
(`tier_for_count` com a Abertura por atendimentos) e `opening_points` (início da faixa de pontos + bônus). A impressão
(`fingerprint`) = 16 hex do sha256 de `{rules: {count_bands, points_bands, opening_bonus}, techs: [[id, tier]…]}`
(ordenado): a contagem que muda sem mudar a categoria não muda a impressão. Nomes repetidos: técnicos com o mesmo nome
sem acento nem maiúsculas (`core.text.fold`), com os considerados de cada cadastro.

**Rotas** (Configurações; Técnicos em Visualizar conferido no serviço, antes de travar ou gravar: sem ele, 403
`MODULE_FORBIDDEN` do item `base.technicians`, menos no preparar; técnico e cliente: 403).
- `GET /level-opening` (Configurações, ver) → `LevelOpeningOut {active, activated_at, activated_by: Ref|null,
  activation_enabled, can_edit, cutoff, rules: {approved, missing: {define, approve}, count_bands, points_bands,
  opening_bonus}, preparation: {pending, total, failed, failed_tickets: [{ticket: {id, code, hidden}}]}, fingerprint,
  totals: {technicians, tiers: [{tier, technicians, opening_points}]}, reconciliation: {received, counted: {total,
  by_default, by_review}, excluded, pending: [{kind, count}]}, context: {tickets, tickets_with_completed, activities,
  results: {resultado: n}}, technicians: [{technician: Ref, email, operational_status, counted, pending, helper,
  file_count, tier, opening_points}], repeated_names: [{name, technicians: [{technician: Ref, counted}]}]}`. Com as 13
  regras aprovadas, os valores que valem; senão os de agora, com `approved` falso e o `missing` de `GET /level-rules`.
  `preparation.failed_tickets`: as primeiras 50 OS com falha, por id. Com OS por montar (`pending` > 0): `technicians`
  vazio e `totals`, `reconciliation`, `context` e `fingerprint` null (a simulação parcial não aparece; os considerados
  dos nomes repetidos ficam 0); só com falhas, a simulação aparece sem elas. Com o elo ativo: o registro da ativação
  (regras, totais, conciliação, contexto, corte, impressão e os técnicos gravados, com o nome, o e-mail e a situação de
  agora), `preparation` zerada; aberturas posteriores e correções da abertura não entram. `can_edit`: administrador ou
  supervisor com Configurações em Editar e Técnicos em Visualizar. Cria os perfis padrão que faltarem.
- `GET /level-opening/records` (a guarda do GET) `?status=` (`pending`, padrão; `reviewed` = `included` + `excluded`;
  `counted`, `included`, `excluded`, `all`) `&kind=` `&technician_id=` (o da atividade ou o creditado) `&page=` (≥ 1)
  `&page_size=` (1 a 5.000, padrão 50) → `{items: [{activity_id, ticket: {id, code, hidden}, seq, technician: Ref|null,
  technician_name, credited: Ref|null, finished_at, source, kind, status, review: {decision, reason, technician:
  Ref|null, by: Ref, at, stale}|null}], total, page, page_size, kinds: [{kind, count}]}`, do fim mais recente para o mais
  antigo (depois `seq`). `kinds`: a contagem por motivo com a situação e o técnico do filtro, sem o de motivo. Com o elo
  ativo, o registro congelado (o técnico, a situação e o motivo gravados; `stale` = a decisão não bate com a situação
  gravada). Com OS por montar: 422 `LEVEL_HISTORY_NOT_READY`.
- `POST /level-opening/prepare` (Configurações, editar; só administrador e supervisor; não confere Técnicos)
  `{retry_failed?}` → `{pending, total, failed}`: um bloco do histórico (até 100 OS) e o progresso; com `retry_failed`,
  as OS que falharam voltam à fila antes.
- `POST /level-opening/reviews` (a guarda do preparar, mais Técnicos) `{activity_ids (1 a 1.000, sem repetir), decision:
  count|exclude|clear, technician_id?, reason?, duplicate?, seen: {activity_id: decided_at|null}}` → `{updated}`, tudo
  ou nada: Técnicos (403, antes da trava); a trava exclusiva das regras e, depois dela, elo ativo 422
  `LEVEL_OPENING_CLOSED` e OS por montar 422 `LEVEL_HISTORY_NOT_READY`; cada atendimento: inexistente 404 "Atendimento
  não encontrado", OS de outra fila 403 `QUEUE_FORBIDDEN` (o lote todo), não recebido 422 `LEVEL_OPENING_RECORD`; a
  revisão gravada diferente da que a tela mostrou (`seen`): 409 `LEVEL_OPENING_REVIEW_CHANGED`; `clear` apaga (sem
  motivo); `exclude` vale para qualquer recebido, sem `technician_id` (422 `LEVEL_OPENING_TECHNICIAN`); `count`: nas
  regras 1 e 2, `technician_id` obrigatório e com papel técnico; técnico da atividade com nome repetido, `technician_id`
  opcional e de outro cadastro do mesmo grupo (vale também para o que conta por padrão, que sai do cadastro original);
  sem `technician_id`, as regras 3 a 5 contam para o técnico da atividade e o que conta por padrão (inclusive revisado
  para não contar, que volta por "Voltar ao padrão") dá 422 `LEVEL_OPENING_COUNT_DEFAULT`; `technician_id` fora desses
  casos ou fora do grupo, 422 `LEVEL_OPENING_TECHNICIAN`; creditar ao escolhido numa OS em que ele já tem atendimento
  considerado (inclusive outro item do pedido) pede `duplicate: true` (422 `LEVEL_OPENING_DUPLICATE`); motivo de 10 a
  500 (422 `LEVEL_REASON`). Grava com o motivo da exceção e o técnico da atividade de agora.
- `POST /level-opening/activate` (a guarda das revisões) `{fingerprint}` → `LevelOpeningOut` (ativo), numa transação:
  Técnicos (403); a chave `LEVEL_ACTIVATION_ENABLED` (422 `LEVEL_ACTIVATION_DISABLED`); a trava exclusiva das regras e
  o corte = o relógio do servidor logo depois dela; ativo 409 `LEVEL_ALREADY_ACTIVE`; regra a definir ou a validar 422
  `LEVEL_RULES_PENDING`; OS por montar ou com falha 422 `LEVEL_HISTORY_NOT_READY`; livro com qualquer lançamento 409
  `LEVEL_LEDGER_NOT_EMPTY`; a simulação com as regras que valem e o corte; impressão diferente 409
  `LEVEL_OPENING_CHANGED`; as aberturas de todos os técnicos pelo INSERT do Core em blocos de até 1.000 (o mesmo
  lançamento de `open_balance`, com quem ativou); o registro (`level_openings` e um `level_opening_records` por
  recebido, em blocos); o documento (`activated_at` = o corte, `activated_by`, versão + 1 e a linha `activate` com a
  nota "Abertura de 12 técnicos: Bronze 9 · Prata 2 · Ouro 1 · Diamante 0") com flush logo depois. As exceções sem
  revisão ficam fora (a tela diz quantas).

**Depois da ativação** (`services/level_hooks.py`; cada efeito no seu SAVEPOINT: erro de regra do livro ou do banco
desfaz só o efeito e fica no log, e a operação da OS segue; impasse e falha de serialização sobem).
- Conclusão (R2): o técnico da atividade com papel técnico, a atividade com chegada (sem chegada não ganha: fica para a
  fila da Etapa 3) e o ganho aprovado maior que 0 → a abertura dele, se falta, e `completion` com o ganho,
  `completion:{atividade}:{técnico}`, "Atendimento concluído: OS-000123 · atividade 2", Sistema, a OS e a atividade. O
  mesmo lançamento repetido é ignorado.
- Correção do técnico de uma OS concluída (R1; o antigo ou o novo podem faltar: o responsável tirado de OS resolvida
  ou fechada, ou a concluída sem técnico): a trava compartilhada, o elo ativo e os técnicos em ordem de id; sem autor,
  nada (fica no log).
  - Com o ganho que vale do antigo (`completion:{atividade}:{antigo}`, a última geração sem estorno): o estorno
    ("Correção do técnico da atividade 2 da OS-000123", quem corrigiu; também de quem não é mais técnico), e o novo
    leva os pontos da regra desse ganho (`rule_points`, senão `points`).
  - Sem ele (o antigo nulo, da gestão ou já estornado), sem estorno, pelas conclusões desta atividade no livro (por
    `activity_id`) e os estornos delas: alguma ainda vale (de outro técnico), nada (fica no log; não duplica); todas
    estornadas, o novo leva os pontos da regra da última; nenhuma, o ganho aprovado de agora, menos na atividade
    recebida na ativação (no registro `level_opening_records`: corrigir a abertura é da Etapa 5), sem chegada (a fila
    da Etapa 3) ou com o ganho aprovado que não é maior que 0.
  - O novo com papel técnico (de qualquer situação e acesso): a abertura dele, se falta, e
    `completion:{atividade}:{novo}` com esses pontos, quem corrigiu e o motivo da conclusão; nulo ou da gestão, só o
    estorno, se houve. De volta a quem já ganhou, a geração seguinte dele, no lugar. Assim Alfa → gestão → Alfa,
    Alfa → ninguém → Alfa e a visita concluída pela gestão e corrigida para o técnico (também sem acesso ao app)
    terminam com o ganho no técnico certo.
  - "Antes da ativação" é estar no registro, nunca a hora do fim: "Corrigir horários" pode levar o fim de uma conclusão
    de depois da ativação para antes do `activated_at`, e a conclusão que esperou a trava exclusiva da ativação termina
    antes dela; nenhuma das duas está no registro, e a correção delas segue as regras acima.
- Abertura de quem chega depois: sem lançamento, abre com os atendimentos do registro congelado creditados a ele
  (considerados); sem registro, 0 (Bronze). Não reconta o histórico de agora.
- Faixas de pontos aprovadas: cada técnico com saldo cuja categoria muda ganha `recategorization` (0 pontos,
  `recategorization:{versão}:{técnico}`, "Faixas de pontos aprovadas: {texto}", quem aprovou), em ordem de id; quem não
  é mais técnico fica como está. As faixas e o bônus se aprovam juntos (422 `LEVEL_RULES_TOGETHER`).
- Selo (`LevelSummary`, as mesmas 3 chaves): a categoria do livro, `since` = o último lançamento que mudou a categoria
  (`level_ledger.tier_since`, uma consulta para a lista toda), `at_risk` falso; sem lançamento, Bronze.
- `GET /me/level` (`MyLevel`, os mesmos campos): a categoria do livro (Bronze sem abertura), `since` (ou a ativação),
  `at_risk` null, as métricas dos 12 meses só lidas, critérios, faixas e ocorrências vazios, `next` null e `rules` =
  ["A categoria muda conforme os atendimentos."]; sem pontos nem saldo. `GET /technicians/{id}/level` também, com
  `computed_tier` = `tier`, `waived` 0, os motivos de verdade e mais `archived: true` e `points: {balance, tier, since,
  opening_count, opened_at}` (null sem abertura; só a central).
- O elo de 12 meses fica arquivado: a rotina devolve 0, `ensure_computed`, `mark_stale` e o recálculo de um técnico
  não gravam, e `POST /technicians/levels/refresh` e as desconsiderações dão 409 `LEVEL_ARCHIVED`.

**Travas.** `level-rules` exclusiva em salvar, aprovar (com a recategorização), revisar e ativar; compartilhada
(`pg_advisory_xact_lock_shared`) no começo de todo lançamento e de todo efeito, antes de ler se o elo está ativo (também
inativo: aí o efeito só pega a trava, lê o documento e sai) e antes de qualquer `level-points:*`. Ordem: as linhas das OS
(em ordem de id) → as regras (compartilhada) → os técnicos (em ordem de id). Assim, toda conclusão ou entra na contagem
da ativação ou ganha depois, nunca as duas e nunca nenhuma, e nenhum lançamento usa faixa velha durante uma aprovação.
Nada que salvar, aprovar, revisar ou ativar grava aponta para `tickets`. A abertura em lote da ativação não trava
técnico (o livro vazio é conferido sob a exclusiva).

**A chave.** `LEVEL_ACTIVATION_ENABLED` (padrão `false`; no `docker-compose.yml` da raiz,
`${LEVEL_ACTIVATION_ENABLED:-false}`, e no `.env.example`): sem ela, a página simula e revisa, e ativar dá 422
`LEVEL_ACTIVATION_DISABLED` (`activation_enabled` diz à tela). Fica desligada em produção até a Etapa 6 (o aviso de
privacidade e o app da Etapa 5); na homologação, ligar é passo do dono.

| código | HTTP | mensagem |
|---|---|---|
| `LEVEL_ACTIVATION_DISABLED` | 422 | "A ativação do elo por pontos ainda não foi liberada neste servidor" |
| `LEVEL_ALREADY_ACTIVE` | 409 | "O elo por pontos já está ativo" |
| `LEVEL_HISTORY_NOT_READY` | 422 | "O histórico ainda não está pronto: faltam {n} OS" (as marcas, com e sem falha) |
| `LEVEL_LEDGER_NOT_EMPTY` | 409 | "Já há lançamentos no livro de pontos: a ativação não roda" |
| `LEVEL_OPENING_CHANGED` | 409 | "A simulação mudou: confira de novo antes de ativar" |
| `LEVEL_OPENING_CLOSED` | 422 | "A abertura já foi registrada: não muda mais aqui" |
| `LEVEL_OPENING_RECORD` | 422 | "Só atendimentos concluídos entram na abertura" |
| `LEVEL_OPENING_COUNT_DEFAULT` | 422 | "Este atendimento já conta" |
| `LEVEL_OPENING_TECHNICIAN` | 422 | "Escolha o técnico que fez o atendimento"; sobrando: "Só sem técnico identificável, com responsável que não é técnico ou com nome repetido se escolhe o técnico"; fora do grupo: "Escolha outro cadastro com o mesmo nome" |
| `LEVEL_OPENING_DUPLICATE` | 422 | "Este técnico já tem um atendimento contado nesta OS" |
| `LEVEL_OPENING_REVIEW_CHANGED` | 409 | "Outra pessoa revisou estes atendimentos agora: confira de novo" |
| `LEVEL_RULES_TOGETHER` | 422 | "Com o elo ativo, aprove junto: Faixas de pontos e Bônus de abertura" |
| `LEVEL_ARCHIVED` | 409 | "O elo de 12 meses foi arquivado: a categoria vem dos pontos" |
| — | 404 | "Atendimento não encontrado" |

**Fila.** Os atendimentos de OS de outra fila vêm mascarados (`ticket: {id: null, code: null, hidden: true}`, sem o
motivo da revisão; ficam a decisão, o técnico escolhido, quem e quando), como as OS com falha na preparação; revisar
nelas dá 403 `QUEUE_FORBIDDEN`. Contagens, totais e conciliação ficam globais.

**Publicação.** Com a API das atividades (migração `e2a4c6e8f0b1`), antes da web; a chave fica desligada. Conferir só
lendo: a página "Abertura do elo" em "Preparando…" e depois com os números; Configurações › Elo "Ainda não ativo". O
roteiro, a conferência das OS sem marca depois de toda subida e a volta (só antes da ativação; perde também as revisões
da abertura) estão em [Atividades da OS](#atividades-da-os-2026-12-01), **Publicação e volta**. Depois da ativação não
há volta: a descida da `e2a4c6e8f0b1` recusa (o livro aponta para as atividades).

## Integração no formato do Field Control (2026-12-01)

Um sistema de fora (ERP, chamados do cliente) abre OS aqui no formato do "Criar ordem de serviço" do Field Control
(`POST /orders`), com uma chave de API. Contrato: `qa/fc-integracao-contrato.md`. Nada do que existe muda: `POST
/tickets`, `PATCH /tickets/{id}` e os erros das outras rotas continuam iguais. Migração `f4a6c8e0b2d5` (depois da
`e2a4c6e8f0b1`): as tabelas `integration_keys`, `service_agreements` e `task_types`, `locations.is_primary` e, em
`tickets`, `deadline_at`, `external_id`, `latitude`, `longitude`, `service_agreement_id`, `task_type_id` e
`request_ticket_id` (todas opcionais; a descida tira só isso).

### Administração (só o administrador)
- `GET /integration` → `{enabled, keys: IntegrationKeyOut[]}` (as chaves das mais novas para as antigas, as
  revogadas também). Sem linha em `system_settings` (`integration.enabled` = `{"enabled": bool}`), desligada.
- `PUT /integration` `{enabled: bool}` → o mesmo.
- `POST /integration/keys` `{name}` (3 a 80, espaços sobrando saem) → 201 `{key: IntegrationKeyOut, secret}`. `secret`
  é a chave inteira (`mfk_` + `secrets.token_urlsafe(32)`) e **só aparece nesta resposta**: o banco guarda o sha256
  (hex, único) e o começo (`prefix`, os 12 primeiros caracteres).
- `POST /integration/keys/{id}/revoke` → `IntegrationKeyOut` (revogada não volta; revogar de novo não muda nada; 404
  "Chave não encontrada").
- `IntegrationKeyOut = {id, name, prefix, created_at, created_by: {id, name} | null, last_used_at, revoked_at}`.
- Outros papéis: 403 de sempre.

### Acordos de atendimento e tipos de atividade (Configurações)
Cadastros mínimos (nome e ativo, sem regra de cálculo): a OS só guarda o escolhido pela integração.
- `GET /service-agreements` e `GET /task-types` (toda a gestão; o técnico não) `?q=&include_inactive=` →
  `[{id, name, is_active}]` por nome; `q` acha parte do nome sem acento e sem maiúsculas; sem `include_inactive`, só os
  ativos.
- `POST` `{name}` (2 a 160) → 201, já ativo. `PATCH /service-agreements/{id}` e `PATCH /task-types/{id}` `{name?,
  is_active?}` (null é ignorado; 404 "Acordo de atendimento não encontrado" / "Tipo de atividade não encontrado").
  Gravar pede Configurações em Editar (como os motivos de violação).
- Nome repetido (sem diferença de acento ou maiúsculas, também entre os desativados): 409 `{"detail": "Já existe um
  acordo de atendimento com este nome" | "Já existe um tipo de atividade com este nome", "code":
  "CATALOG_NAME_TAKEN"}`; os índices únicos do nome ficam de reserva, com a mesma mensagem. Sem exclusão: desativar.

### `POST /orders`
Sem login. Na ordem:
1. `X-Api-Key` ausente → 401 `{"message": "Chave de API ausente"}`; desconhecida ou revogada → 401 `{"message": "Chave
   de API inválida"}` (procura pelo sha256; a chave nunca vai para o log).
2. Integração desligada → 403 `{"message": "Integração desligada"}`; quem criou a chave não é mais administrador ativo →
   403 `{"message": "Quem criou a chave não está mais ativo"}`.
3. Limite: 100 por minuto por chave (janela fixa de 60 s; com `REDIS_URL`, vale para todas as instâncias). Acima → 429
   `{"message": "Muitas requisições"}` com `Retry-After` (segundos). Toda resposta com chave válida (inclusive os 403, o
   422, o 429 e o 500) leva `RateLimit-Limit`, `RateLimit-Remaining` e `RateLimit-Reset` (segundos até a janela
   acabar). Dentro do limite, grava o `last_used_at` da chave na hora (mesmo que a OS seja recusada depois).
4. `User-Agent` ausente ou vazio → 422 com `property` "User-Agent", `reason` "required".
5. O corpo (JSON). Erros → 422 `{"code": "resourceValidationErr", "errors": [{"code": null, "reason", "message",
   "property"}]}`, todos de uma vez quando der; `reason` ∈ `required`, `invalid value`, `not found`, `duplicated`;
   `property` no formato do FC (`@.customer`, `@.tasks[0].scheduling.coords.latitude`, `@.customFields[1].value`);
   `message` em pt-BR sem ponto final. Corpo que não é JSON: `invalid value` em `@`.
6. Erro inesperado → 500 `{"errorEventId": "<32 hex>", "message": "Erro interno"}` (o mesmo id vai para o log, com o
   erro). Envio maior que o limite: o 413 de sempre (`{"detail"}`).

A OS nasce pela abertura de sempre (todas as validações dela valem), com `source = integration`, **sem analista** (fila
geral: `owner_id` null), quem criou a chave como autor (`created_by` e o ator do histórico) e os formulários ligados ao
tipo de OS. Erro de uma regra da abertura que não tem campo próprio: `invalid value` em `@`. A OS recusada não gasta
número (as conferências vêm antes de gravar).

| Campo | Regra | Vai para |
|---|---|---|
| `identifier` | ausente ou `null`; com valor → `invalid value` "A numeração das OS é automática" | o número automático |
| `description` | texto, cortado em 2.000 | descrição (Escopo) |
| (título) | o nome do tipo de OS (até 200; tipo com nome de menos de 3 caracteres → `invalid value` em `@.service`) | título |
| `customer` (obrigatório) | `{id}` (o cliente, ativo ou não) ou `{name}` (parte do nome, sem acento e maiúsculas, entre os ativos, o 1º por nome); `not found` "Cliente não encontrado" | cliente |
| `service` (obrigatório) | `{id}` ou `{name}` do mesmo jeito: tipo de OS ativo, geral ou do catálogo do cliente; `not found` "Tipo de OS não encontrado" | tipo de OS (e a duração dele) |
| `location` | `{id}` ou `{name}`: local ativo do cliente; `not found` "Localização não encontrada". Omitido (ou `{}`): o local principal ativo; sem ele, o único local ativo; senão `required` "Informe a localização: o cliente não tem local principal" | local |
| `ticket` | `{id}` de uma OS com `source = portal`, ou `null`; senão `not found` "Solicitação não encontrada" | `request_ticket` (a solicitação não muda) |
| `deadlineAt` | `AAAA-MM-DD` ou `null` | `deadline_at` ("Prazo") |
| `deadlineContract` | `{id}` de uma linha gravada em `sla_policies` (a meta de uma prioridade salva em Configurações; o id sai em `GET /sla-policies` e, para copiar, no card "API de integração"); `not found` "Contrato de prazos não encontrado" | a prioridade dela (e os prazos do SLA) |
| `serviceAgreement` | `{id}` de um acordo ativo; `not found` "Acordo de atendimento não encontrado". Com `deadlineContract` junto → `invalid value` em `@.serviceAgreement` "Envie o contrato de prazos ou o acordo de atendimento, não os dois" | `service_agreement` |
| `external` | `{id}` (texto ou número, até 100) ou `null`; acima de 100 → `invalid value`; já usado → `duplicated` "Já existe uma OS com este id externo" | `external_id` |
| `address` (obrigatório) | `zipCode` (8 dígitos, com ou sem traço; senão `invalid value` "O CEP deve ter 8 dígitos"), `street`, `number`, `city`, `state` obrigatórios; `neighborhood` e `complement` opcionais (`complement` aceita `null`); cortes: rua 50, número 10, bairro 50, complemento 50, cidade 50, estado 30 | igual ao do local (mesmo CEP em dígitos e a rua, sem acento e maiúsculas, dentro da linha do endereço do local): nada. Diferente: "Endereço do atendimento" (`service_address`, até 255) = "Rua, número - complemento, bairro, cidade/UF, CEP 00000-000" (partes vazias somem) |
| `coords` (obrigatório) | `latitude` -90..90 e `longitude` -180..180 (números) | `latitude`/`longitude` da OS |
| `customFields` | lista ou `null`; ver abaixo | respostas dos formulários |
| `tasks` (obrigatório) | exatamente 1; ver abaixo | técnico, agenda, duração, recado |

**`customFields`.** Cada item `{id, value}`; `id` = `"{id do modelo de formulário}:{id do campo}"` de um modelo ativo
ligado ao tipo de OS (`service_type_ids`). Modelo de outro tipo, campo inexistente ou id fora do formato → `invalid
value` "Campo de outro tipo de OS"; sem `id` (o formato antigo do FC, com `name`/`type`/`position`) → `invalid value`
"Envie o id do campo"; o mesmo `id` duas vezes → `duplicated` "Campo repetido". `value: null` = sem resposta. Por tipo:
texto e texto longo até 500 caracteres; número (número ou texto como "23,5"); data `AAAA-MM-DD`; escolha única = uma
das opções; sim/não = `true`/`false`. Várias escolhas, confirmação, foto e seção → `invalid value` "Este campo não pode
ser respondido pela API". As respostas entram no formulário da OS pela gravação de sempre (o formulário fica "em
andamento"); os obrigatórios **não** são exigidos aqui (o técnico responde em campo).

**`tasks[0]`.**
- `status` (obrigatório): `pending` ou `scheduled`; `in-progress`, `done`, `canceled`, `reported`, `on-route` e `paused` →
  `invalid value` "Situação não aceita na criação"; outro valor → `invalid value` "Situação inválida".
- `employee` `{id, name}` (opcional): o colaborador pelo `id` (o `name` não liga) vira o técnico responsável, com as
  regras de hoje de quem recebe OS (a mensagem de hoje em `invalid value`, ex. "Responsável inválido", "{nome} está sem
  acesso ao app: libere o acesso em Técnicos"); não achou → `not found` "Colaborador não encontrado".
- `taskType` `{id}` (opcional): tipo de atividade ativo → `task_type`; senão `not found` "Tipo de atividade não
  encontrado".
- `description` → "Recado para o técnico" (`visit_note`, cortado em 5.000). `statusDescription` até 6.000 (acima →
  `invalid value`), aceito e não gravado. `position` (inteiro) e `archived` (booleano): aceitos e não gravados.
- `duration` (minutos, 1 a 10.080, ou `null`) → duração estimada; sem ela, a do tipo de OS.
- `scheduling` (obrigatório): `date` `AAAA-MM-DD` e `time` `HH:MM:SS` (ou `HH:MM`), hora de Brasília → início da
  agenda (o fim vem da duração). Só a data → `invalid value` em `.time` "Informe a hora: não há agenda só com data"; só a
  hora → `invalid value` em `.date`; sem as duas, sem agenda. `coords` obrigatórias (mesmas faixas), aceitas e não
  gravadas; `type` é ignorado. `status: scheduled` sem data e hora → `invalid value` em `.status` "Atividade agendada
  precisa de data e hora".
- Conflito de agenda do técnico → `invalid value` em `@.tasks[0].scheduling` com a mensagem de hoje, sem o ponto
  ("Tecnico Alfa já tem 1 OS neste horário").

**Resposta 201** (nomes do FC):
```json
{"id": "uuid", "identifier": "OS-000123", "number": 123,
 "customer": {"id": "uuid", "name": "Cliente Exemplo"}, "service": {"id": "uuid", "name": "Manutenção preventiva"},
 "location": {"id": "uuid", "name": "Loja Exemplo"}, "description": "...", "deadlineAt": "2026-12-20",
 "deadlineContract": null, "serviceAgreement": {"id": "uuid"}, "external": {"id": "ERP-000123"},
 "coords": {"latitude": -23.5, "longitude": -46.6},
 "tasks": [{"id": "uuid | null", "status": "scheduled", "employee": {"id": "uuid", "name": "Tecnico Alfa"},
            "taskType": {"id": "uuid"}, "duration": 120,
            "scheduling": {"type": "scheduled-date-and-time", "date": "2026-12-02", "time": "14:00:00"}}]}
```
`tasks[0].id` é a atividade aberta da OS (com técnico), senão `null`; `status` é `scheduled` com técnico e agenda,
senão `pending`; `scheduling.type` é `scheduled-date-and-time` com data e hora, `non-scheduled` sem (data e hora
`null`); `duration` é a duração estimada gravada. A OS com técnico nasce "Atribuído" (como na Nova OS).

**O que fica diferente do Field Control.** Os ids são os daqui (UUID); id numérico do FC → `not found`. Sem numeração
manual (`identifier`). Uma atividade só por OS, criada só como `pending` ou `scheduled`, sem agenda só com data. As
coordenadas da atividade, `statusDescription`, `position` e `archived` não ficam gravados. O contrato de prazos é a
`SlaPolicy` (a prioridade); o acordo de atendimento e o tipo de atividade só ficam gravados, sem cálculo. Sem
`condition` nos campos customizados (nem `hidden by condition`) e sem o formato antigo. O 403 é a integração desligada
ou quem criou a chave fora (não há conta nem plano). A solicitação vinculada não muda de situação. Ainda sem `PUT
/orders/{id}`.

## Acesso: perfis por tela e visibilidade de filas

O papel (`users.role`) continua decidindo o canal (web ou app), a hierarquia de cadastro (quem cria e altera
quem em Usuários) e as regras duras (o SLA é só do administrador; a exclusão da ficha de homologação, de
admin e supervisor). Por cima do papel:

- **Perfil de acesso** (`access_profiles`), só de supervisor e analista: o nível de cada tela do menu
  (`none` | `view` | `edit`) e a visibilidade de filas. Os perfis padrão "Supervisor" e "Analista"
  (`system_key`) nascem vazios e reproduzem o acesso de antes; tela sem nível gravado segue o padrão do papel.
- **Ajustes da pessoa** (`users.access_overrides`): `{items?: {tela: nível}, queue_scope?, queue_unowned?}`
  por cima do perfil, item por item. Ajuste igual ao perfil não é gravado.
- **Administrador**: acesso total sempre (ignora perfil e ajustes).
- **Técnico e cliente**: fora da matriz (`access: null`); valem as regras do papel.
- **Núcleo sem tela**: Início, Minha fila, Solicitações, Chamados, Nova OS e tudo dentro da OS ficam com a
  gestão (admin, supervisor e analista), sempre com a visibilidade de filas. As exceções dentro da OS são os
  blocos comerciais (abaixo).

### Catálogo (`core/permissions.py`)

| Tela | Chave | Níveis | Supervisor | Analista |
|---|---|---|---|---|
| Calendário (`/agenda`) | `operation.calendar` | none, view, edit | edit | edit |
| Atividades do dia (`/dia`) | `operation.day` | none, view | view | view |
| Mapa ao vivo (`/mapa`) | `operation.map` | none, view | view | view |
| Assistência externa (`/assistencia`) | `operation.repairs` | none, view, edit | edit | edit |
| Orçamentos (`/orcamentos`, aba da OS) | `commercial.quotes` | none, view, edit | edit | edit |
| Projetos (`/projetos`) | `commercial.projects` | none, view, edit | edit | edit |
| Custos extras (`/custos`, custos da OS) | `commercial.expenses` | none, view, edit | edit | edit |
| Pagamentos (`/pagamentos`, valor do técnico na OS) | `commercial.payouts` | none, view, edit | edit | edit |
| Clientes (`/clientes`) | `base.customers` | none, view, edit | edit | edit |
| Locais (`/locais`) | `base.locations` | none, view, edit | edit | edit |
| Técnicos (`/tecnicos`; editar inclui Liberar acesso e, desde 26/11/2026, os anexos internos: a dica "Editar inclui Liberar acesso e os anexos internos") | `base.technicians` | none, view, edit | edit | edit |
| Elo: confirmar ocorrências (`/pendencias-elo`, a fila das Etapas 3 e 4; o administrador sempre) | `base.level_confirm` | none, edit | edit | none |
| Homologação (`/homologacao`) | `base.onboarding` | none, view, edit | edit | edit |
| Dashboard (`/dashboard`) | `analysis.dashboard` | none, view | view | view |
| Relatórios (`/relatorios`) | `analysis.reports` | none, view | view | view |
| Formulários (`/formularios`) | `setup.forms` | none, view, edit | edit | edit |
| Textos do WhatsApp (`/textos`) | `setup.messages` | none, view, edit | edit | edit |
| Tipos de serviço (`/tipos-servico`) | `setup.service_types` | none, view, edit | edit | edit |
| Usuários (`/usuarios`) | `setup.users` | none, view, edit | edit | view |
| Configurações (`/configuracoes`) | `setup.settings` | none, view, edit | edit | none |

Fila padrão dos dois perfis: todas as filas. "Editar" em Usuários deixa o supervisor cadastrar só os papéis
que ele já cuidava (analista e cliente) e os grupos técnicos; "Editar" no Calendário é remarcar arrastando
(o editor da OS é do núcleo).

### Erros 403

| Corpo | Quando |
|---|---|
| `{"detail": "Sem acesso a Pagamentos.", "code": "MODULE_FORBIDDEN", "item": "commercial.payouts", "module": "commercial", "required": "view"}` | tela fora do perfil |
| `{"detail": "Seu acesso a Orçamentos é só de visualização.", "code": "MODULE_FORBIDDEN", "item": "commercial.quotes", "module": "commercial", "required": "edit"}` | gravação com Visualizar |
| `{"detail": "Esta OS é de outra fila.", "code": "QUEUE_FORBIDDEN"}` | OS fora da fila de quem pede (qualquer rota da OS, as ações por orçamento ou custo, as desconsiderações do elo e, desde 01/12/2026, as revisões da abertura do elo) |
| `{"detail": "Sem acesso a Técnicos.", "code": "MODULE_FORBIDDEN", "item": "base.technicians", "module": "base", "required": "view"}` | desde 01/12/2026, a abertura do elo (`/level-opening`, menos o preparar) sem Técnicos: a rota pede Configurações, e o serviço confere Técnicos antes de travar ou gravar |
| `{"detail": "Seu acesso mostra só a sua fila.", "code": "QUEUE_FORBIDDEN"}` | `GET /my-queue?user_id=<outro>` com "Somente a própria fila" |
| `{"detail": "Você não pode dar mais acesso do que tem.", "code": "ACCESS_CAP"}` | supervisor dando acesso acima do dele |
| `{"detail": "Só o administrador troca a senha ou o e-mail de quem tem mais acesso que você.", "code": "ACCESS_CAP"}` | supervisor trocando a senha ou o e-mail de quem tem mais acesso que ele |

Técnico e cliente numa rota da gestão recebem o 403 de sempre (`{"detail": "Sem permissão para esta ação"}`);
numa OS que não é deles, 404.

### Rotas

- `GET /access/catalog` (gestão) → `{modules: [{key, label, items: [{key, label, href, levels, hint}]}],
  defaults: {supervisor: {...}, analyst: {...}}}`.
- `GET /access/profiles` (Usuários em Visualizar) → `[{id, name, description, system_key, items, effective_items,
  queue_scope, queue_unowned, users_count, updated_at}]`: Supervisor, Analista e depois por nome; `items` só o
  gravado e `effective_items` todas as 20 telas; `users_count` conta ativos e inativos. Cria os perfis padrão
  que faltarem.
- Só o administrador:
  - `POST /access/profiles` `{name, description?, copy_from_id?, items?, queue_scope?, queue_unowned?}` → 201.
    Grava o `effective_items` do perfil de origem (sem ele, o do Analista) mais as telas enviadas, sempre
    completo. 409 "Já existe um perfil com este nome".
  - `PATCH /access/profiles/{id}` (parcial; em `items`, `null` tira a tela e ela volta ao padrão). Perfil
    padrão: 422 "O nome dos perfis padrão não muda".
  - `POST /access/profiles/{id}/reset`: perfil padrão volta a `items {}` e todas as filas (422 nos outros).
  - `DELETE /access/profiles/{id}` → 204; 409 "Perfis padrão não são excluídos." ou "Perfil em uso por N
    usuários. Troque o perfil deles antes."
- Validação (422): "Tela desconhecida: <chave>"; "<Tela> só tem Sem acesso ou Visualizar" ("Elo: confirmar
  ocorrências só tem Sem acesso ou Editar").
- Depois de mudar um perfil, todos que o usam (e, num perfil padrão, quem do mesmo papel está sem perfil)
  recebem `access.changed`.

**Usuários.** `UserOut` ganha `access_profile_id`, `access_profile: Ref | null`, `access_overrides` e
`access: EffectiveAccessOut | null` = `{full, profile: Ref | null, customized, items: {20 telas: nível},
queues: {scope: "own" | "all", unowned}}` (admin: `full: true`, tudo no máximo; técnico e cliente: `null`).
Vem também em `/auth/me` e no `user` do login, do refresh, da troca de senha e do login Microsoft.

- `POST /users` e `PATCH /users/{id}` (Usuários em Editar, admin e supervisor, com a hierarquia de antes)
  aceitam `access: {profile_id: uuid | null, overrides: {items?, queue_scope?, queue_unowned?} | null}`;
  `profile_id` `null` é o perfil padrão do papel.
  - Supervisor ou analista sem `access` entra no perfil padrão do papel; outros papéis com `access`: 422 "Este
    papel não usa perfil de acesso".
  - Troca de papel sem `access`: quem estava no padrão do papel antigo (ou sem perfil) passa ao padrão do
    novo; papel fora da matriz fica sem perfil e sem ajustes.
  - Teto do supervisor: nenhuma tela acima do nível dele (a não ser que a pessoa já tivesse esse nível) e, se
    ele só vê a própria fila, nada de "todas as filas" nem de OS sem analista que ele não vê (403
    `ACCESS_CAP`). Ao criar alguém, o teto vale para o acesso inteiro.
  - Senha e e-mail: o supervisor só troca os de quem cabe no teto dele (o acesso atual da pessoa, telas e
    fila); senão, 403 `ACCESS_CAP` (entrar como a pessoa daria a ele o acesso que o teto não deixa dar).
  - Mudança de acesso publica `access.changed` para a pessoa.
- `GET /users?access_profile_id=` filtra por perfil (num perfil padrão, também quem do papel está sem perfil,
  que cai nele; o `users_count` do perfil padrão conta essas pessoas).
- Supervisor ou analista sem perfil (`access_profile_id: null`, de antes dos perfis): `GET /users`,
  `GET /users/{id}` e a resposta do `PATCH` mostram em `access` o perfil padrão gravado do papel, o mesmo que vale
  no `/auth/me` e nas guardas. O autocadastro pelo login Microsoft e o escritório importado do Field Control já
  entram com o perfil padrão do papel gravado.

### Visibilidade de filas

A fila de X são as OS com `owner_id = X` (analista responsável). "Somente a própria fila" vê as OS de que a
pessoa é a responsável **ou** a executora (`assignee_id`) e, com `queue_unowned`, as "sem analista" (sem
responsável, ou com responsável desativado ou fora da gestão). "Todas as filas" vê tudo e já inclui as sem
analista.

Vale em:
- `GET /tickets`, `/tickets/export` e `/tickets/bulk-tags` (OS de outra fila fica de fora; `owner_id=<outro>`
  e `no_owner` sem a opção voltam vazios); toda rota de uma OS (`QUEUE_FORBIDDEN`), inclusive, desde 01/12/2026,
  `GET /tickets/{id}/activities` (a fila é a da OS, não a do técnico de cada atividade).
- `GET /tickets/lookup?number=N` (novo) → `{id, code}`; 404 "OS não encontrada"; 403 `QUEUE_FORBIDDEN` quando
  existe mas é de outra fila (técnico e cliente: 404).
- `GET /queues` → `TeamQueues {queues, unowned: QueueCounts | null, scope, total}`: com "própria fila", só a
  linha de quem pede e a sem analista se ele a vê; `total` soma as linhas devolvidas e a sem analista.
- `GET /my-queue?user_id=` (403 acima); Início (`/home/overview`: números, grupos, exemplos, sugestões e sinais
  vitais; com "própria fila" sem a opção, o grupo `no_owner` e o motivo antigo `no_owner` não saem, como no
  `/queues` e no Dashboard, mesmo para a OS sem analista que a pessoa executa); `/search/smart` (OS, chip
  "OS nº" e OS abertas de cada cliente); `/dashboard/summary`, `/reports/daily`, `/reports/monthly`,
  `/reports/sla-violations`; `/activities/day`; `/portal/inbox-count`.
- `GET /calendar` (só as OS visíveis); conflitos (`/calendar/conflicts` e o 409 `SCHEDULE_CONFLICT`): a OS de
  outra fila vem como `{who, id: null, code: null, title: "OS de outra fila", customer: null, location: null,
  start, end, hidden: true}`.
- `GET /tracking/live`: OS em campo de outra fila → `current_ticket: null`, `current_ticket_hidden: true` (o
  estado continua); `/tracking/history` só com as mudanças de status das OS visíveis.
- Comercial: `/quotes` e `/quotes/summary`, `/expenses`, `/payouts` só com as OS visíveis; `mark-paid`, `pay` e
  `unpay` ignoram os ids de outra fila; ações por orçamento ou custo de outra fila: 403. Projetos contam só as
  OS visíveis.
- Clientes e locais: contagens de OS; `GET /intake/context` (agendadas, 30 dias e última visita) e o novo
  `other_queues_open` (OS abertas da loja em filas que a pessoa não vê; só com "própria fila").
- Reincidência do detalhe e das listas.
- Elo dos técnicos: `GET /technicians/{id}/level` e as respostas de desconsiderar e de voltar a contar mascaram a
  ocorrência de OS de outra fila (`ticket: {id: null, code: null, title: "OS de outra fila", hidden: true}`, sem a nota
  da reabertura e com `waiver.note` null). `POST /technicians/{id}/level/waivers` e
  `DELETE /technicians/{id}/level/waivers/{waiver_id}` em OS de outra fila: 403 `QUEUE_FORBIDDEN`. As contagens do elo
  continuam globais (agregado).
- Abertura do elo por pontos (desde 01/12/2026): `GET /level-opening/records` mascara o atendimento de OS de outra fila
  (`ticket: {id: null, code: null, hidden: true}`, `review.reason` null; ficam a decisão, o técnico escolhido, quem e
  quando), e `GET /level-opening` as OS com falha na preparação; `POST /level-opening/reviews` com um atendimento de
  outra fila: 403 `QUEUE_FORBIDDEN` para o lote todo. Contagens, totais, conciliação e `kinds` continuam globais.
- Ficam globais, por serem agregados: `/users/assignable` (carga), OS abertas por técnico, sugestões de técnico.
- Passar a OS para outra fila (`PATCH owner_id`) continua permitido; depois disso a OS some para quem passou.

**Blocos comerciais da OS** (`GET /tickets/{id}` da gestão): sem Custos extras, `expenses: []`; sem
Pagamentos, `payouts: []`; sem Orçamentos, `legacy.values` e o `value`/`total` dos itens do pedido migrado vêm
`null`. No Início, `pulse.finance` só com Custos extras e Pagamentos, `pulse.quotes` só com Orçamentos, e os
grupos `costs_pending`, `payouts_pending`, `quotes_waiting` e a sugestão `slow_service_type` só com a tela deles.
Os mesmos valores fora dessas telas:
- `GET /tickets/{id}/events` (Histórico): sem a tela, saem inteiros os eventos com o valor dela
  (`payout_set`/`payout_removed` e `offer_sent`/`offer_accepted`/`offer_declined`/`offer_cancelled`;
  `expense_added`/`expense_updated`/`expense_removed`; `quote_sent`/`quote_approved`/`quote_rejected`/`quote_reminded`).
- Ofertas de OS: sem Pagamentos, só o contador `open_offers` do detalhe (a lista `GET /tickets/{id}/offers` é 403).
- `GET /projects` e `/projects/{id}`: sem Projetos, `contract_value`, `pricing_notes` e `margin` vêm `null` e
  os totais em dinheiro, 0 (a lista continua aberta para o seletor da Nova OS). Cada total de `stats`
  (`expenses_total`, `payouts_total`, `quotes_approved_total`) também pede a tela dele (sem ela, 0), e
  `margin` pede Custos extras, Pagamentos e "Todas as filas" (com a própria fila, os totais são só das OS dela e o
  contrato é do projeto inteiro: `margin` vem `null`).
- Anexos da OS: sem Custos extras, o comprovante de custo não vem na lista (nem pelo id: 404).
- `GET /reports/monthly`: `expenses_total` `null` sem Custos extras e `quotes_approved_total` `null` sem
  Orçamentos.
- `pulse.finance` sem Orçamentos: `quotes_waiting*` e `quotes_approved_month*` saem 0.
- `GET /tickets/{id}/expenses` segue as regras do detalhe (o técnico vê o reembolso dele e o material da OS,
  sem quem lançou).

### Tempo real

- Eventos de OS ganham `owner_id`; a `audience` interna ganha `owner_id`, `previous_owner_id` e `unowned`. Na
  troca de analista, `data` traz `from_id` e `to_id` (além dos nomes).
- Quem só vê a própria fila recebe só eventos das OS dele (responsável atual ou anterior, executor) e, com a
  opção, das sem analista. `quote.decided` só vai para quem tem Orçamentos; `onboarding.submitted` e
  `onboarding.updated` (desde 25/11/2026), para quem tem Homologação; `technician.location` e `technician.shift`, para
  quem tem o Mapa ao vivo; `profile.changed`, para quem tem Técnicos ou Pagamentos (basta uma das duas). O
  `me.profile_changed` (desde 26/11/2026) vai só ao técnico dono do cadastro, fora da matriz.
- `{"type": "access.changed"}` vai só para a pessoa afetada; logo depois o servidor fecha o socket com 4401 e o
  cliente renova o token e reconecta com o acesso novo. O vigia de 5 minutos também fecha quando o acesso muda.

### Tabela rota → tela

V = Visualizar, E = Editar; "a \| b" = basta uma das telas.

| Tela | Rotas |
|---|---|
| `operation.calendar` | V: `GET /calendar` |
| `operation.day` \| `operation.map` | V: `GET /activities/day` |
| `operation.map` | V: `GET /tracking/live`, `/tracking/distances`, `/tracking/history` |
| `operation.repairs` | V: `GET /repairs`, `/repairs/summary`, `/repairs/{id}`. E: `POST /repairs`, `PUT /repairs/{id}`, `POST /repairs/{id}/status`, `POST /repairs/{id}/photos` |
| `commercial.quotes` | V: `GET /quote-items`, `/quote-items/last-prices`, `/tickets/{id}/quotes`, `/quotes`, `/quotes/summary`. E: `POST`/`PUT /quote-items`, `POST /tickets/{id}/quotes`, `PUT /quotes/{id}`, `POST /quotes/{id}/send`, `/remind`, `/link/rotate`, `/cancel` |
| `commercial.projects` | V: `GET /projects/{id}`. E: `POST /projects`, `PUT /projects/{id}` |
| `commercial.expenses` | V: `GET /tickets/{id}/expenses` (só a gestão; o técnico como antes). E: `POST /tickets/{id}/expenses`, `PATCH`/`DELETE /expenses/{id}`, `POST /expenses/mark-paid` |
| `commercial.expenses` \| `commercial.payouts` | V: `GET /expenses` |
| `commercial.payouts` | V: `GET /payouts`, `GET /tickets/{id}/offers`, `GET /technician-invoices`, `GET /technicians/{id}/payout-methods`. E: `PUT`/`DELETE /tickets/{id}/payouts/{tech}`, `POST /payouts/pay`, `/payouts/unpay`, `POST /tickets/{id}/offers`, `POST /tickets/{id}/offers/{offer_id}/cancel`, `DELETE /technicians/{id}/payout-methods/{method_id}` (até 24/11/2026, `DELETE /technicians/{id}/pix`), `POST /technician-invoices/{id}/check`, `/uncheck`, `/reject` |
| `base.customers` | V: `GET /customers/{id}`, `GET /assets`, `/assets/{id}`. E: `POST /customers`, `PATCH /customers/{id}`, `POST`/`PATCH /assets` |
| `base.locations` | E: `POST /customers/{id}/locations`, `PATCH /locations/{id}`, `POST /locations/import` |
| `base.technicians` | V: `GET /technicians`, `/technicians/favorites`, `/technicians/{id}`, `/technicians/{id}/changes`, `/technicians/{id}/level`, `/technicians/{id}/stats`, `/technicians/{id}/emails`, `/technicians/{id}/documents` (o anexo interno só com E), `/technicians/{id}/ratings`. E: `POST /technicians`, `PATCH /technicians/{id}`, `POST /technicians/{id}/reset-password`, `POST /technicians/{id}/operational-status`, `POST /technicians/{id}/email-verification`, `POST /technicians/{id}/password-reset-link`, `POST`/`DELETE /technicians/{id}/photo`, `POST /technicians/import`, `POST /technicians/regions/refresh`, `PUT`/`DELETE /technicians/favorites/{id}`, `POST /technicians/{id}/level/waivers`, `DELETE /technicians/{id}/level/waivers/{waiver_id}`, `POST /technicians/levels/refresh`, `POST /technicians/{id}/documents`, `POST /technicians/{id}/documents/{document_id}/replace`, `PATCH`/`DELETE /technicians/{id}/documents/{document_id}` |
| `base.technicians` \| `base.onboarding` | V: `GET /technicians/regions` |
| `base.technicians` \| `base.locations` | V: `GET /technicians/nearby` |
| `base.level_confirm` | nenhuma ainda: as rotas de confirmar abandono e retorno entram nas Etapas 3 e 4 |
| `base.onboarding` | V: `GET /onboarding/invites`, `/onboarding/applications`, `/applications/pending-count`, `/applications/{id}`. E: `POST`/`DELETE /onboarding/invites`, `POST .../approve`, `.../reject`, `.../reopen`, `.../email-verification`; `DELETE /onboarding/applications/{id}` (E e só admin e supervisor) |
| `analysis.dashboard` | V: `GET /dashboard/summary` |
| `analysis.dashboard` \| `analysis.reports` | V: `GET /reports/sla-violations`, `GET /reports/daily` |
| `analysis.reports` | V: `GET /reports/monthly` |
| `setup.forms` | V: `GET /form-templates/catalog`, `/form-templates/{id}`, `/form-templates/{id}/usage`. E: `POST /form-templates`, `PUT /form-templates/{id}` |
| `setup.messages` | V: `GET /message-templates`. E: `PUT /message-templates`, `POST /message-templates/reset` |
| `setup.service_types` | E: `POST /service-types`, `PATCH /service-types/{id}`, `POST /service-types/{id}/apply-observed` |
| `setup.users` | V: `GET /access/profiles`. E: `POST /users`, `PATCH /users/{id}` (admin e supervisor), `POST`/`PATCH /teams` |
| `setup.settings` | V: `GET /level-rules`, `/level-rules/history`; `GET /level-opening` e `/level-opening/records` (e Técnicos, no serviço). E: `PUT /settings/company`, `/settings/expenses`, `/settings/field`, `/ticket-tag-rules`, `POST`/`PATCH /categories`, `POST`/`PATCH /violation-reasons`, `POST /technician-tools`, `PATCH`/`DELETE /technician-tools/{id}`, `POST /technician-areas`, `PATCH`/`DELETE /technician-areas/{id}`, `POST /technician-skills`, `PATCH`/`DELETE /technician-skills/{id}`; `PUT /level-rules` e `POST /level-rules/approve` (E e só admin e supervisor); `POST /level-opening/prepare`, e `POST /level-opening/reviews` e `/level-opening/activate` (e Técnicos, no serviço) (E e só admin e supervisor); desde 01/12/2026, `POST /service-agreements`, `PATCH /service-agreements/{id}`, `POST /task-types`, `PATCH /task-types/{id}` |

Sem tela (toda a gestão): as leituras que a Nova OS, o editor, a OS, os filtros, a Minha fila e o Início usam
(`/customers`, `/customers/{id}/locations`, `/locations`, `/locations/{id}`, `/intake/context`,
`/service-types`, `/categories`, `/sla-policies`, `/violation-reasons`, `/unproductive-reasons`,
`/ticket-tags`, `/ticket-tag-rules`, `/form-templates`, `/users`, `/users/assignable`, `/users/{id}`,
`/teams`, `/technicians/suggest`, `/technicians/favorites/city`, `/tickets/{id}/technician-suggestions`,
`/calendar/conflicts`, `/projects`, `/queues`, `/settings/company`, `/settings/expenses`, `/settings/field`,
`/portal/inbox-count`, `/access/catalog`, `/technician-tools` e, desde 26/11/2026, `/technician-areas` e
`/technician-skills`) e o núcleo da OS (desde 26/11/2026, também a avaliação do cliente: `GET /tickets/{id}/ratings` e
`PUT`/`DELETE /tickets/{id}/ratings/{technician_id}`, com a visibilidade de filas; desde 01/12/2026, as atividades da OS:
`GET /tickets/{id}/activities`, também com a visibilidade de filas). Os três catálogos do perfil técnico
também respondem ao técnico (só os itens ativos). `PUT /sla-policies` continua só do administrador e os motivos de
visita improdutiva continuam com toda a gestão. Desde 01/12/2026, também sem tela: `GET /service-agreements` e
`GET /task-types` (o técnico não).

Integração no formato do Field Control (desde 01/12/2026): `GET`/`PUT /integration`, `POST /integration/keys` e
`POST /integration/keys/{id}/revoke` são só do administrador (regra dura, fora da matriz); `POST /orders` é sem login,
com a chave no `X-Api-Key` (o inventário a vê como pública; ver
[Integração no formato do Field Control](#integração-no-formato-do-field-control-2026-12-01)).

Só do técnico (o papel; fora da matriz, gestão e cliente recebem 403): as rotas `/me/*` de sempre (ofertas, cadastro
e foto, notas fiscais, elo), desde 2026-11-19 `GET /me/stats`, `GET /me/history` e `GET /me/earnings/months`, desde
25/11/2026, `POST /me/profile/email/verification`, `DELETE /me/profile/email/pending`, `POST /me/profile/payout-methods`,
`PUT /me/profile/payout-methods/{method_id}` e `POST /me/profile/payout-methods/{method_id}/preferred` e `/remove` e,
desde 26/11/2026, `POST /me/profile/documents`, `POST /me/profile/documents/{document_id}/replace`,
`PATCH`/`DELETE /me/profile/documents/{document_id}` e `GET /me/profile/documents/{document_id}/link`.

Sem login (desde 25/11/2026, além das públicas de antes): `GET /public/cep/{cep}` (com sessão, o limite é por pessoa;
o inventário a vê como pública), `POST /auth/forgot-password`, `/auth/password-reset/check`, `/auth/password-reset` e
`/auth/verify-email` (ver [Cadastro V2](#cadastro-v2-2026-11-25)); desde 26/11/2026, `POST /public/onboarding-documents`
e `POST /public/onboarding-documents/{document_id}/remove` (pelo `upload_token`) e
`GET /technician-documents/{file_id}/download` (o link assinado; ver
[Gestão dos técnicos](#gestão-dos-técnicos-2026-11-26)). O inventário completo está em
`backend/tests/test_access_routes.py` (rota nova sem classificação faz o teste falhar).
