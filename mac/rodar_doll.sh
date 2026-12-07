#!/bin/bash
# Uma rodada do doll no Mac, com o modelo local (Ollama; antes o exo) e a busca
# local (SearXNG).
# Quem chama de 30 em 30 min e' o launchd (mac/com.tihee.radar-doll.plist).
#
#   RADAR_MODO=ensaio   (padrao) reescreve as 10 ultimas pautas JA' publicadas
#                       e poe cada texto ao lado do que esta' no ar, em
#                       saida/ensaio/ (radar/ensaio_local.py). So' le o banco:
#                       o GitHub segue dono do doll. Roda a' mao.
#   RADAR_MODO=publicar o Mac vira dono do doll (coleta, grava e publica),
#                       desde que a tela Radar diga que o doll roda no Mac.
set -u
cd "$(dirname "$0")/.." || exit 1

# Uma rodada por vez: o modelo local leva minutos por post.
TRAVA=/tmp/radar-doll.trava
if ! mkdir "$TRAVA" 2>/dev/null; then
  echo "$(date '+%d/%m %H:%M') rodada anterior ainda em curso — pulando"
  exit 0
fi
trap 'rmdir "$TRAVA"' EXIT

# RADAR_MODO dado na chamada vence o do .env: em 07/12/2026 um
# "RADAR_MODO=ensaio bash mac/rodar_doll.sh" virou publicar (o .env tem
# RADAR_MODO=publicar) e um post foi ao ar durante o teste.
MODO_CHAMADA="${RADAR_MODO:-}"
set -a; [ -f .env ] && . ./.env; set +a
# Este ambiente e' o MAC: so' roda site que a tela Radar do conteudo.tihee
# marcou como 'mac' (metas.ambiente; ver radar/config.py:site_ativo).
export RADAR_AMBIENTE=mac
PY=.venv/bin/python
MODO="${MODO_CHAMADA:-${RADAR_MODO:-ensaio}}"
echo "=== $(date '+%d/%m/%Y %H:%M') — rodada do Mac, modo $MODO ==="

# A tela Qwen do conteudo.tihee acompanha a rodada pelo banco (radar/cluster.py):
# inicio, etapa em curso, resultado do teste do exo e fim. So' no modo publicar.
cluster() { [ "$MODO" = "publicar" ] && $PY -m radar.cluster "$@" || true; }
cluster rodada inicio
trap 'cluster rodada fim; rmdir "$TRAVA"' EXIT

# Sem o exo de pe' nao adianta rodar: tudo cairia no fallback sem texto.
# Aviso no Mac quando o exo falha 2 rodadas seguidas (24-25/10/2026: travou
# as 19:55 e so' foi notado na manha seguinte). Avisa de novo a cada 2 horas.
FALHAS_EXO=/tmp/radar-doll.falhas-exo
avisa_exo() {
  n=$(( $(cat "$FALHAS_EXO" 2>/dev/null || echo 0) + 1 ))
  echo "$n" > "$FALHAS_EXO"
  if [ "$n" -ge 2 ] && [ $(( (n - 2) % 4 )) -eq 0 ]; then
    osascript -e "display notification \"$1 ha' $n rodadas (o doll nao publica). Reinicie o EXO nos dois Macs.\" with title \"Radar do doll\" sound name \"Basso\"" >/dev/null 2>&1 || true
  fi
}

if ! curl -sf -m 10 "${LLM_LOCAL_URL:-http://localhost:11434/v1}/models" >/dev/null; then
  echo "exo fora do ar em ${LLM_LOCAL_URL:-http://localhost:11434/v1} — nada rodou"
  avisa_exo "o exo esta' fora do ar"
  cluster teste falha
  exit 0
fi

# So' do exo: o Ollama nao tem /state (instancias_exo sai vazio e o bloco nao
# roda) e carrega o modelo sozinho no primeiro pedido.
# Aberto sem modelo: depois de reiniciar (02/11/2026) ou de um runner cair
# (16-17/11/2026) o exo fica de pe' com 0 instancias, e o doll parava ate'
# alguem carregar o modelo a' mao. Sem instancia, carrega nos 2 Macs e espera
# ate' 5 min os runners ficarem prontos. Runner travado COM instancia nao e'
# isso: segue para o teste abaixo, que avisa para reiniciar o EXO.
EXO_BASE="${LLM_LOCAL_URL:-http://localhost:11434/v1}"
EXO_BASE="${EXO_BASE%/v1}"
EXO_ESPERA_S="${RADAR_EXO_ESPERA_S:-300}"
instancias_exo() {
  curl -sf -m 10 "$EXO_BASE/state" | "$PY" -c "import json,sys; print(len(json.load(sys.stdin).get('instances') or {}))" 2>/dev/null
}
prontos_exo() {
  n=$(curl -sf -m 10 "$EXO_BASE/state" | "$PY" -c "import json,sys; print(sum('RunnerReady' in r for r in (json.load(sys.stdin).get('runners') or {}).values()))" 2>/dev/null)
  echo "${n:-0}"
}
# LLM_LOCAL_NOS=1 (03/12/2026): o modelo roda so' neste Mac (Pipeline + MlxRing),
# sem depender do MacBook. Sem a variavel, 2: dividido por RDMA, como antes.
if [ "${LLM_LOCAL_NOS:-2}" = "1" ]; then
  EXO_NOS=1; EXO_DIVISAO='"sharding":"Pipeline","instance_meta":"MlxRing","min_nodes":1'
else
  EXO_NOS=2; EXO_DIVISAO='"sharding":"Tensor","instance_meta":"MlxJaccl","min_nodes":2'
fi
if [ "$(instancias_exo)" = "0" ]; then
  echo "exo sem modelo carregado — carregando em $EXO_NOS Mac(s)"
  curl -sf -m 30 -X POST "$EXO_BASE/place_instance" -H 'Content-Type: application/json' \
    -d "{\"model_id\":\"${LLM_LOCAL_MODELO:-qwen4}\",$EXO_DIVISAO}" >/dev/null \
    || echo "  o exo recusou o pedido de carga"
  inicio=$SECONDS
  while [ "$(prontos_exo)" -lt "$EXO_NOS" ] && [ $((SECONDS - inicio)) -lt "$EXO_ESPERA_S" ]; do
    sleep 10
  done
  echo "  $(prontos_exo) runner(s) pronto(s) apos $((SECONDS - inicio)) s"
fi

# De pe' nao basta: em 19/10/2026 o exo respondia /models mas deixava toda
# geracao em "Pending" ate' o prazo de 20 min (um runner parado). Uma frase
# curta de verdade, com prazo de 2 min; sem resposta, a rodada nao comeca
# (senao cada satelite cairia no template depois de 20 min de espera).
TESTE=$(curl -sf -m 120 "${LLM_LOCAL_URL:-http://localhost:11434/v1}/chat/completions" \
  -H 'Content-Type: application/json' \
  -d "{\"model\":\"${LLM_LOCAL_MODELO:-qwen4}\",\"messages\":[{\"role\":\"user\",\"content\":\"Responda so: ok\"}],\"max_tokens\":20,\"reasoning_effort\":\"none\",\"stream\":false}" \
  | "$PY" -c "import json,sys; print(json.load(sys.stdin)['choices'][0]['message']['content'].strip()[:20])" 2>/dev/null)
if [ -z "$TESTE" ]; then
  echo "exo de pe' mas nao gera texto (travado?) — nada rodou; reinicie o EXO nos dois Macs"
  avisa_exo "o exo esta' de pe' mas nao gera texto"
  cluster teste falha
  exit 0
fi
rm -f "$FALHAS_EXO"
cluster teste ok

# Prazo por etapa (29/10/2026: a rodada das 15:38 ficou presa e nenhuma outra
# rodou ate' o reinicio de 01/11). Sem buffer: o log mostra onde parou.
export PYTHONUNBUFFERED=1
PRAZO_ETAPA="${RADAR_PRAZO_ETAPA:-5400}"
com_prazo() {
  "$@" &
  local alvo=$! decorrido=0
  (
    while kill -0 "$alvo" 2>/dev/null; do
      sleep 5
      decorrido=$((decorrido + 5))
      if [ "$decorrido" -ge "$PRAZO_ETAPA" ]; then
        echo "etapa presa ha' $PRAZO_ETAPA s, encerrando: $*"
        osascript -e "display notification \"Uma etapa do doll ficou presa e foi encerrada.\" with title \"Radar do doll\" sound name \"Basso\"" >/dev/null 2>&1 || true
        kill -TERM "$alvo" 2>/dev/null
        sleep 30
        kill -KILL "$alvo" 2>/dev/null
        exit 0
      fi
    done
  ) &
  local vigia=$!
  wait "$alvo"
  wait "$vigia"
}

if [ "$MODO" = "publicar" ]; then
  # Quem roda, e em que ordem, vem do cadastro da tela Qwen (cluster_apps):
  # blogs sem pausa, marcados para o Mac e com a senha do WP no .env, por
  # prioridade. Todos na mesma rodada e sob a mesma trava — o cluster atende
  # um pedido por vez. Sem conseguir ler o cadastro, ninguem roda.
  BLOGS=$($PY -m radar.cluster blogs) || BLOGS=""
  [ -z "$BLOGS" ] && echo "nenhum blog para rodar nesta rodada"
  while read -r SITE POR_RODADA; do
    [ -z "$SITE" ] && continue
    echo "--- $SITE ---"
    if [ "$SITE" = "doll" ]; then
      # O doll tem base propria (PTAX) e esteira dedicada.
      cluster etapa "doll: coleta e pautas"
      com_prazo env RADAR_SITES=doll $PY -m radar.principal --site doll || true
      cluster etapa "doll: satelites"
      com_prazo env RADAR_SITES=doll $PY -m radar.satelites || true
      cluster etapa "doll: guias"
      com_prazo env RADAR_SITES=doll $PY -m radar.publicar --site doll || true
      com_prazo env RADAR_SITES=doll $PY -m radar.reserva || true
    else
      # Blogs de pauta planejada (7d): as pautas chegam na tabela ideias ja'
      # 'marcada', com os fatos apurados; o modelo local so' escreve. Poucas
      # por rodada, para a rodada caber nos 30 min e ninguem ficar sem a vez.
      cluster etapa "$SITE: pautas e brief"
      com_prazo env RADAR_SITES="$SITE" RADAR_IDEIAS_POR_RODADA="$POR_RODADA" $PY -m radar.motor --site "$SITE" || true
      cluster etapa "$SITE: escrevendo e publicando"
      com_prazo env RADAR_SITES="$SITE" $PY -m radar.publicar --site "$SITE" || true
    fi
  done <<< "$BLOGS"
else
  # So' leitura: mesma pauta, texto local x texto no ar, para revisar.
  RADAR_SITES=doll $PY -m radar.ensaio_local --site doll --limite "${RADAR_ENSAIO_LIMITE:-10}" || true
fi
echo "=== fim $(date '+%H:%M') ==="
