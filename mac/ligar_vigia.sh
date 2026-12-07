#!/bin/bash
# Liga (ou religa) o vigia do exo: de minuto em minuto ele confere se o Qwen
# esta' gerando e, se parou, reinicia o EXO DESTE Mac e avisa (radar/vigia.py).
# Ligar nos DOIS Macs: cada um cuida do proprio EXO.
#
#   bash mac/ligar_vigia.sh mini        # no Mac mini: reinicia e recarrega o modelo
#   bash mac/ligar_vigia.sh macbook     # no MacBook: so' reinicia
#   bash mac/ligar_vigia.sh teste       # mostra o que ele faria agora, sem mexer
#   bash mac/ligar_vigia.sh desligar
#   tail -f ~/Library/Logs/vigia-exo.log
#
# No MacBook nao precisa do .venv nem do .env: bastam radar/vigia.py e estes
# dois arquivos de mac/. O aviso sai por NTFY_URL ou DISCORD_WEBHOOK do .env,
# se houver; sem eles, fica so' no log.
set -e
cd "$(dirname "$0")/.."
ROTULO=com.tihee.vigia-exo
DEST="$HOME/Library/LaunchAgents/$ROTULO.plist"
LOG="$HOME/Library/Logs/vigia-exo.log"
PY=".venv/bin/python"
[ -x "$PY" ] && PY="$(pwd)/$PY" || PY="$(command -v python3)"

case "${1:-}" in
  teste)
    exec "$PY" radar/vigia.py --seco ;;
  desligar)
    launchctl bootout "gui/$(id -u)/$ROTULO" 2>/dev/null || true
    rm -f "$DEST"
    echo "vigia desligado: se o exo parar, ninguem reinicia"
    exit 0 ;;
  mini) CARREGA=1 ;;
  macbook) CARREGA=0 ;;
  *)
    echo "diga em qual Mac: bash mac/ligar_vigia.sh mini   ou   bash mac/ligar_vigia.sh macbook"
    exit 1 ;;
esac
launchctl bootout "gui/$(id -u)/$ROTULO" 2>/dev/null || true
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
sed -e "s#__PY__#$PY#g" -e "s#__PASTA__#$(pwd)#g" -e "s#__LOG__#$LOG#g" -e "s#__CARREGA__#$CARREGA#g" \
  mac/$ROTULO.plist > "$DEST"
launchctl bootstrap "gui/$(id -u)" "$DEST"
echo "vigia ligado ($1): confere o exo de minuto em minuto"
echo "acompanhe com: tail -f $LOG"
