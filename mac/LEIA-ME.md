# Radar do doll nos Macs (IA local)

Desde 16/10/2026 o doll pode rodar nos Macs, com o modelo local (exo) no lugar
da OpenAI. Custo por post: zero. O preço é tempo: ~4 min por post no
Qwen3.8-27B em dois Macs (14,7 tok/s).

## O que muda

| Parte | Na nuvem (GitHub Actions) | No Mac |
|---|---|---|
| Texto (classificação, brief, artigo, checagem) | OpenAI | exo (`LLM_LOCAL_URL`) |
| Busca nas fontes oficiais | busca da OpenAI | SearXNG + leitura das páginas (`radar/busca_local.py`) |
| Número de fato | vem da página que a OpenAI leu | tem de estar no **texto** da página lida, conferido por código (`pesquisa._valor_lido`) |
| Imagem destacada | OpenAI/Pexels | Pexels (sem `OPENAI_API_KEY`, a IA de imagem não roda) |
| SerpAPI do motor | se houver chave | sem chave: só o RSS grátis |
| Cotação diária e textos-âncora | GitHub (não usam IA) | continuam no GitHub |
| Coleta, satélites, guias, piso | GitHub | Mac, só no modo `publicar` |

## Instalar (uma vez, no Mac mini)

1. Docker aberto e o exo com o modelo **READY**.
2. Baixar o repositório para `~/discovery` (fora de Documentos/Mesa, que o
   macOS protege do agendador).
3. `bash mac/instalar.sh` — Python 3.12, dependências, `.env`, SearXNG.
4. Preencher no `.env` (`open -e .env`): `SUPABASE_URL`,
   `SUPABASE_SERVICE_KEY`, `WP_DOLL_USUARIO`, `WP_DOLL_SENHA`,
   `PEXELS_API_KEY`. **Não** preencher `OPENAI_API_KEY` nem `SERPAPI_KEY`.
5. Ensaio à mão: `bash mac/rodar_doll.sh` — os textos saem em `saida/ensaio/`.

## Ensaio → publicação

`RADAR_MODO=ensaio` (padrão) reescreve com o modelo local as **10 últimas
pautas já publicadas** e salva cada texto ao lado do que está no ar
(`saida/ensaio/<ref>-local.md` × `<ref>-no-ar.md`), com o veredito da checagem
e o tempo gasto (`radar/ensaio_local.py`). Só lê o banco: o GitHub continua
dono do doll, então nada interfere. É a revisão dos 10 primeiros posts.

Aprovado, a troca é feita junta, nos dois lados:

1. No Mac: `RADAR_MODO=publicar` no `.env` e `bash mac/ligar_agendamento.sh`
   (de 30 em 30 min; log em `tail -f ~/Library/Logs/radar-doll.log`).
2. Na tela Radar do conteudo.tihee: em "Onde roda", escolher **Mac** para o
   doll. Fica em `metas.ambiente` e vale na rodada seguinte dos dois lados;
   sem isso o Mac pula o doll e a nuvem continua dona dele.

Voltar à nuvem: escolher **Nuvem** na tela e `bash mac/ligar_agendamento.sh desligar`.

## 7d no mesmo cluster (desde 17/11/2026)

O 7d roda na **mesma rodada** do doll (`mac/rodar_doll.sh`), depois dele e sob
a mesma trava: o cluster atende um pedido por vez e o doll nunca perde a vez.

O esquema é outro: **a pauta chega planejada e o Qwen só escreve.**

1. O planejamento (uma sessão do Claude) escolhe as pautas e apura os fatos,
   cada um com a URL onde foi lido, e grava um plano em JSON.
2. `python -m radar.pautas_planejadas plano.json --site 7d` põe as pautas na
   tabela `ideias` como `marcada` (`--seco` só confere). Pauta com menos de 5
   fatos com fonte é recusada.
3. A cada rodada o motor pega até `RADAR_IDEIAS_POR_RODADA` pautas (padrão 2)
   e o Qwen faz ângulo → brief → texto → checagem. Número que não está nos
   fatos da pauta reprova o texto.
4. O texto vai para o WordPress do 7d. Enquanto `publicacao.radar` for
   `rascunho` no `config/sites.yaml`, entra como rascunho; `auto` publica.

Para ligar: o 7d precisa estar como **Mac** em "Onde roda" na tela Radar; e preencher `WP_7D_USUARIO` e `WP_7D_SENHA` (senha de aplicativo) no
`.env`. Sem as duas, a rodada pula o 7d. O teto do dia é `metas.pautas_por_dia`
do site `7d`, e a produção só acontece dentro de `producao_inicio`/`producao_fim`.

Conta de tempo: cada texto do motor são ~4 chamadas ao modelo (~10 min). Com 2
por rodada cabem ~4 por hora, perto de 45 por dia na janela das 8h às 20h.

## Tela Qwen (conteudo.tihee.com.br/qwen)

O cluster é gerenciado pela tela **Qwen** do conteudo.tihee. Como o exo só
responde dentro da rede do Mac, a ponte é o banco do radar:

- `bash mac/ligar_agente.sh` liga o **agente** (`radar/cluster.py`), que de
  minuto em minuto publica o estado do exo e executa os comandos da tela
  ("Rodar agora", "Recarregar modelo"). Ele só lê o exo, nunca pede texto.
  Log: `tail -f ~/Library/Logs/cluster-agente.log`.
- A rodada (`mac/rodar_doll.sh`) roda os blogs do **cadastro** da tela, por
  prioridade: sem pausa, marcados como Mac em "Onde roda" e com a senha do
  WordPress no `.env`. "Pautas por rodada" e a pausa valem na rodada seguinte.
- Blog novo no cluster: bloco no `config/sites.yaml`, senha do WP no `.env`
  e cadastro na tela.

## Uso do Qwen no celular (desde 25/11/2026)

`radar/uso.py` lê o log do próprio exo e, a cada hora cheia, resume a hora
anterior: % do tempo em que o modelo esteve ocupado, quanto de cada uso (Radar,
tm-push, teste), espera para começar, tempo com dois usos juntos, pedidos
perto do prazo ou cancelados e quantas vezes o modelo foi recarregado. Só
avisa quando houve uso ou alerta. Ele só lê o log: nunca fala com o modelo.

1. No `.env`: `NTFY_URL=https://ntfy.sh/<um-nome-difícil-de-adivinhar>` e
   assinar esse mesmo tópico no app ntfy do celular. (Sem `NTFY_URL`, usa o
   `DISCORD_WEBHOOK`.)
2. `bash mac/ligar_uso.sh teste` — manda agora o resumo das últimas 24 h.
3. `bash mac/ligar_uso.sh` — liga o relatório de hora em hora.

Uso novo no cluster: acrescentar a marca dele em `APPS` (`radar/uso.py`);
até lá ele aparece como "outro". O histórico fica em `saida/uso/uso-qwen.jsonl`.

## Vigia do exo: reinício automático (desde 27/11/2026)

`radar/vigia.py` confere de minuto em minuto se o Qwen está gerando e, se
parou, **reinicia o EXO daquele Mac** e avisa (NTFY_URL ou DISCORD_WEBHOOK).
Nunca pede texto ao modelo: lê o log do exo e o `/state`. Nasceu de duas
paradas: 25/11 (o exo aceitava pedidos e ninguém executava) e 26/11 (17 h com
o runner preso em "connecting" depois de uma troca de master).

Ligar nos **dois** Macs, porque cada um reinicia só o próprio EXO:

- Mac mini: `bash mac/ligar_vigia.sh mini` (reinicia e, se o exo ficar de pé
  sem modelo, pede a carga).
- MacBook: copiar `radar/vigia.py`, `mac/ligar_vigia.sh` e
  `mac/com.tihee.vigia-exo.plist` (ou o repositório) para uma pasta fora de
  Documentos/Mesa e rodar `bash mac/ligar_vigia.sh macbook`. Não precisa de
  `.venv` nem de `.env`.

`bash mac/ligar_vigia.sh teste` mostra o que ele faria agora, sem mexer.
Log: `tail -f ~/Library/Logs/vigia-exo.log`. Para mexer no EXO à mão sem o
vigia reabrir: `bash mac/ligar_vigia.sh desligar`.

Freios: 1 reinício a cada 20 min e 6 por dia; passou disso, só avisa. Pedido
do tm-push que estoura os 10 min não conta como parada. As regras e os
limites estão no topo de `radar/vigia.py`; `python testar_vigia.py` testa.
