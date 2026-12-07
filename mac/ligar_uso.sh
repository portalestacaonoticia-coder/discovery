#!/bin/bash
# Liga (ou religa) o relatorio de uso do Qwen: toda hora cheia ele le o log do
# Ollama (ou do exo), resume a hora anterior e avisa no celular (radar/uso.py).
#
#   bash mac/ligar_uso.sh              # liga
#   bash mac/ligar_uso.sh desligar     # desliga
#   bash mac/ligar_uso.sh teste        # manda agora o resumo das ultimas 24 h
#   tail -f ~/Library/Logs/uso-qwen.log
#
# O aviso sai por NTFY_URL (ex.: https://ntfy.sh/<topico-secreto>) ou, sem ele,
# por DISCORD_WEBHOOK. Sem nenhum dos dois no .env, so' escreve no log.
set -e
cd "$(dirname "$0")/.."
ROTULO=com.tihee.uso-qwen
DEST="$HOME/Library/LaunchAgents/$ROTULO.plist"
LOG="$HOME/Library/Logs/uso-qwen.log"

if [ "${1:-}" = "teste" ]; then
  exec .venv/bin/python -m radar.uso --horas 24 --sempre
fi
launchctl bootout "gui/$(id -u)/$ROTULO" 2>/dev/null || true
if [ "${1:-}" = "desligar" ]; then
  rm -f "$DEST"
  echo "relatorio de uso desligado"
  exit 0
fi
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
sed -e "s#__PASTA__#$(pwd)#g" -e "s#__LOG__#$LOG#g" mac/$ROTULO.plist > "$DEST"
launchctl bootstrap "gui/$(id -u)" "$DEST"
echo "relatorio de uso ligado: roda no minuto 1 de cada hora"
echo "acompanhe com: tail -f $LOG"
