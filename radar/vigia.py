"""Vigia do exo: percebe quando o Qwen parou de gerar e reinicia o EXO sozinho.

Roda de minuto em minuto pelo launchd (mac/ligar_vigia.sh), em CADA Mac do
cluster: cada um olha o proprio exo e reinicia o proprio EXO. Nunca pede texto
ao modelo (nao disputa com a rodada): le o log do exo (~/.exo/exo_log/exo.log)
e o /state. So' usa a biblioteca padrao, entao roda tambem como arquivo solto
(`python3 radar/vigia.py`), sem o .venv — e' assim no MacBook.

    python3 radar/vigia.py                 # 1 tique: decide e age
    python3 radar/vigia.py --seco          # so' mostra o que faria
    python3 radar/vigia.py --seco --sem-api --ate "2026-11-26 16:10:00"
                                           # refaz a decisao num momento do log

O que conta como parado (cada regra nasceu de uma parada de verdade):
  A. 2 pedidos cancelados por prazo sem nenhum concluido no meio, com o runner
     livre (25/11/2026: o exo aceitava e ninguem executava);
  B. um pedido gerando ha' mais de 40 min (o mais longo normal foi 21 min), ou
     ha' 25 min com 2 cancelados atras dele (27/11/2026: o primeiro pedido
     depois de um reinicio nunca terminou e o Qwen ficou 27 h parado);
  C. runner preso carregando/conectando ha' mais de 10 min (26/11/2026: ficou
     17 h em "runner connecting" depois de uma troca de master);
  D. o exo nao responde no /state por 3 tiques seguidos;
  G. no master: pedido que chegou ha' 5 min e nenhum runner comecou.
Pedido do tm-push que estoura os 10 min NAO e' parada: o runner segue gerando
e fica pronto logo depois; por isso A exige o runner livre.

De pe' sem modelo (0 instancias) por 3 tiques: pede a carga (so' no Mac com
VIGIA_CARREGA=1, o mini), igual ao mac/rodar_doll.sh.

Freios: no maximo 1 reinicio a cada 20 min e 6 por dia; passou disso, so' avisa.
Aviso por NTFY_URL ou DISCORD_WEBHOOK (ambiente ou .env do repositorio).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
PASTA_LOG = Path(os.getenv("EXO_LOG_DIR") or Path.home() / ".exo" / "exo_log")
MEMORIA = Path(os.getenv("VIGIA_MEMORIA") or Path.home() / ".exo-vigia.json")
MODELO_PADRAO = "mlx-community/Qwen3.8-27B-8bit"

CANCELADOS = 2          # regra A
GERANDO_MIN = 40        # regra B
GERANDO_FILA_MIN = 25   # regra B com fila: gerando ha' 25 min e 2 cancelados atras
CARREGANDO_MIN = 10     # regra C
API_FALHAS = 3          # regra D (tiques)
SEM_RUNNER_MIN = 5      # regra G
SEM_MODELO = 3          # tiques com 0 instancias antes de pedir a carga
INTERVALO_MIN = 20      # entre dois reinicios
TETO_DIA = 6            # reinicios em 24 h
CAUDA = 6 * 1024 * 1024  # quanto do fim do log e' lido

_TS = re.compile(r"^\[ (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3}) \|")
_CMD = re.compile(r"command_id='([^']+)'")
_CARREGANDO = ("hello from the runner", "runner created", "runner connecting", "runner connected",
               "runner loading", "runner loaded", "runner warming up")
_RUNNER_FORA = ("Runner supervisor shutting down", "bye from the runner", "Runner terminated with signal",
                "Runner communication closed")


def _t(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S.%f")


def le_log(linhas, ate: datetime | None = None) -> dict:
    """O estado do exo no fim do log (ou em `ate`)."""
    e = {"em_curso": None, "cancelados": 0, "ultimo_cancelado": None, "carregando": None,
         "pendentes": {}, "concluidos": 0, "ultimo": None}
    for linha in linhas:
        m = _TS.match(linha)
        if not m:
            continue
        t = _t(m.group(1))
        if ate and t > ate:
            break
        e["ultimo"] = t
        if "exo.main:main:" in linha and "====" in linha:  # o exo abriu de novo: zera
            e.update(em_curso=None, cancelados=0, ultimo_cancelado=None, carregando=None, pendentes={})
        elif "Executing command: TextGeneration(" in linha:
            c = _CMD.search(linha)
            if c:
                e["pendentes"][c.group(1)] = t
        elif "received chat request" in linha:
            e["em_curso"] = t
            c = _CMD.search(linha)
            if c:
                e["pendentes"].pop(c.group(1), None)
        elif "runner ready" in linha:
            if e["em_curso"]:
                e["concluidos"] += 1
            e.update(em_curso=None, cancelados=0, carregando=None)
        elif "TaskFinished(" in linha:
            c = re.search(r"finished_command_id='([^']+)'", linha)
            if c:
                e["pendentes"].pop(c.group(1), None)
            e["cancelados"] = 0
        elif "TaskCancelled(" in linha or "Worker plan: CancelTask" in linha:
            c = re.search(r"cancelled_command_id='([^']+)'", linha)
            if c:
                e["pendentes"].pop(c.group(1), None)
            # master e worker registram o mesmo cancelamento: conta uma vez
            if not e["ultimo_cancelado"] or (t - e["ultimo_cancelado"]).total_seconds() > 5:
                e["cancelados"] += 1
            e["ultimo_cancelado"] = t
        elif any(x in linha for x in _RUNNER_FORA):
            e.update(em_curso=None, carregando=None)
        elif any(x in linha for x in _CARREGANDO):
            e["carregando"] = e["carregando"] or t
    return e


def _min(a: datetime, b: datetime) -> int:
    return int((a - b).total_seconds() // 60)


def decide(e: dict, api: dict | None, mem: dict, agora: datetime, carrega: bool = False,
           nos_min: int = 2) -> tuple[str, str]:
    """("nada" | "reiniciar" | "carregar", por que). `api` None = nao consultada;
    {"no_ar": False} = nao respondeu. `nos_min`: quantos Macs o modelo precisa
    (LLM_LOCAL_NOS); com menos que isso no cluster nao adianta pedir a carga."""
    if api is not None:
        mem["api_falhas"] = 0 if api.get("no_ar") else mem.get("api_falhas", 0) + 1
        sem = api.get("no_ar") and api.get("instancias") == 0 and api.get("nos", 0) >= nos_min
        mem["sem_modelo"] = mem.get("sem_modelo", 0) + 1 if sem else 0
        if mem["api_falhas"] >= API_FALHAS:
            return "reiniciar", f"o exo nao responde ha' {mem['api_falhas']} min"
    if e["carregando"] and _min(agora, e["carregando"]) >= CARREGANDO_MIN:
        return "reiniciar", f"runner preso carregando desde {e['carregando']:%H:%M} ({_min(agora, e['carregando'])} min)"
    if e["em_curso"]:
        m = _min(agora, e["em_curso"])
        if m >= GERANDO_MIN or (m >= GERANDO_FILA_MIN and e["cancelados"] >= CANCELADOS):
            return "reiniciar", f"pedido gerando desde {e['em_curso']:%H:%M} sem terminar ({m} min, {e['cancelados']} cancelados atras dele)"
        return "nada", f"gerando desde {e['em_curso']:%H:%M}"
    if e["cancelados"] >= CANCELADOS:
        return "reiniciar", f"{e['cancelados']} pedidos cancelados por prazo e nenhum concluido (ultimo as {e['ultimo_cancelado']:%H:%M})"
    velhos = [t for t in e["pendentes"].values() if _min(agora, t) >= SEM_RUNNER_MIN]
    if velhos:
        return "reiniciar", f"pedido chegou as {min(velhos):%H:%M} e nenhum runner comecou"
    if carrega and mem.get("sem_modelo", 0) >= SEM_MODELO and not e["carregando"]:
        return "carregar", f"exo de pe' sem modelo ha' {mem['sem_modelo']} min"
    return "nada", "tudo certo"


def pode_reiniciar(mem: dict, agora: datetime) -> tuple[bool, str]:
    feitos = [datetime.fromisoformat(x) for x in mem.get("reinicios", [])]
    feitos = [x for x in feitos if agora - x < timedelta(hours=24)]
    mem["reinicios"] = [x.isoformat(timespec="seconds") for x in feitos]
    if feitos and agora - max(feitos) < timedelta(minutes=INTERVALO_MIN):
        return False, f"reiniciei as {max(feitos):%H:%M}; espero {INTERVALO_MIN} min antes de tentar de novo"
    if len(feitos) >= TETO_DIA:
        return False, f"ja' reiniciei {len(feitos)}x em 24 h e nao resolveu: precisa de alguem"
    return True, ""


# ---------- o que mexe no Mac (nao roda em --seco) ----------

def _env(nome: str) -> str:
    if os.getenv(nome):
        return os.environ[nome]
    # A ultima linha preenchida vale, como no shell: o .env tem o bloco do
    # exemplo com LLM_LOCAL_* vazio e, mais abaixo, o do Mac com os valores.
    valor = ""
    try:
        for linha in (RAIZ / ".env").read_text(errors="replace").splitlines():
            if linha.startswith(nome + "="):
                valor = linha.split("=", 1)[1].strip().strip("'\"") or valor
    except OSError:
        pass
    return valor


def _base() -> str:
    b = (_env("LLM_LOCAL_URL") or "http://localhost:52415/v1").rstrip("/")
    return b[:-3] if b.endswith("/v1") else b


def le_api() -> dict:
    try:
        with urllib.request.urlopen(f"{_base()}/state", timeout=10) as r:
            s = json.load(r)
        return {"no_ar": True, "instancias": len(s.get("instances") or {}),
                "nos": len(s.get("nodeIdentities") or {})}
    except Exception:
        return {"no_ar": False}


def acha_app(mem: dict) -> str | None:
    """O caminho do EXO.app: o que esta' rodando, senao o ultimo visto."""
    if os.getenv("VIGIA_APP"):
        return os.environ["VIGIA_APP"]
    try:
        ps = subprocess.run(["ps", "-axo", "command="], capture_output=True, text=True, timeout=10).stdout
        m = re.search(r"(/[^\n]*?/EXO\.app)/Contents/", ps, re.I)
        if m:
            mem["app"] = m.group(1)
    except Exception:
        pass
    for c in (mem.get("app"), "/Applications/EXO.app", "/Volumes/EXO/EXO.app"):
        if c and Path(c).exists():
            return c
    return None


def reinicia(app: str) -> None:
    alvo = app.rstrip("/") + "/Contents/"

    def vivo() -> bool:
        return subprocess.run(["pgrep", "-f", alvo], capture_output=True).returncode == 0

    try:
        subprocess.run(["osascript", "-e", f'tell application "{app}" to quit'], capture_output=True, timeout=20)
    except Exception:
        pass
    for sinal in ("-TERM", "-KILL"):
        for _ in range(10):
            if not vivo():
                break
            time.sleep(1)
        if vivo():
            subprocess.run(["pkill", sinal, "-f", alvo], capture_output=True)
    time.sleep(3)
    subprocess.run(["open", "-g", "-a", app], capture_output=True, timeout=30)


def nos_do_modelo() -> int:
    """Em quantos Macs o modelo roda. LLM_LOCAL_NOS=1 (03/12/2026): so' neste Mac,
    sem depender do MacBook; sem a variavel, 2 (dividido por RDMA, como antes)."""
    return 1 if _env("LLM_LOCAL_NOS") == "1" else 2


def pedido_de_carga() -> dict:
    um = nos_do_modelo() == 1
    return {"model_id": _env("LLM_LOCAL_MODELO") or MODELO_PADRAO,
            "sharding": "Pipeline" if um else "Tensor",
            "instance_meta": "MlxRing" if um else "MlxJaccl", "min_nodes": 1 if um else 2}


def carrega_modelo() -> bool:
    corpo = json.dumps(pedido_de_carga()).encode()
    try:
        req = urllib.request.Request(f"{_base()}/place_instance", data=corpo,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return 200 <= r.status < 300
    except Exception:
        return False


def avisa(texto: str) -> None:
    print(texto)
    ntfy, discord = _env("NTFY_URL"), _env("DISCORD_WEBHOOK")
    try:
        if ntfy:
            req = urllib.request.Request(ntfy, data=texto.encode(), headers={"Title": "Qwen", "Priority": "high"})
        elif discord:
            req = urllib.request.Request(discord, data=json.dumps({"content": texto}).encode(),
                                         headers={"Content-Type": "application/json", "User-Agent": "vigia-exo/1"})
        else:
            return
        urllib.request.urlopen(req, timeout=10).close()
    except Exception as erro:
        print(f"[vigia] aviso nao saiu: {erro}")


def _linhas(ate: datetime | None):
    arq = PASTA_LOG / "exo.log"
    if not arq.exists():
        return
    with arq.open("rb") as f:
        tam = f.seek(0, 2)
        f.seek(0 if ate else max(0, tam - CAUDA))
        if f.tell():
            f.readline()  # linha cortada
        for bruta in f:
            yield bruta.decode(errors="replace")


def main() -> int:
    p = argparse.ArgumentParser(description="Vigia do exo: reinicia o EXO quando o Qwen para")
    p.add_argument("--seco", action="store_true", help="so' mostra o que faria")
    p.add_argument("--sem-api", action="store_true", help="nao consulta o /state (so' o log)")
    p.add_argument("--ate", help='refaz a decisao neste momento do log: "AAAA-MM-DD HH:MM:SS"')
    args = p.parse_args()

    agora = datetime.strptime(args.ate, "%Y-%m-%d %H:%M:%S") if args.ate else datetime.now()
    try:
        mem = json.loads(MEMORIA.read_text())
    except (OSError, ValueError):
        mem = {}
    estado = le_log(_linhas(agora if args.ate else None), agora if args.ate else None)
    api = None if args.sem_api else le_api()
    acao, motivo = decide(estado, api, mem, agora, carrega=os.getenv("VIGIA_CARREGA") == "1",
                          nos_min=nos_do_modelo())
    no = socket.gethostname().split(".")[0]

    if args.seco:
        print(f"{agora:%d/%m %H:%M} {no}: {acao} — {motivo}")
        return 0
    if acao == "reiniciar":
        ok, freio = pode_reiniciar(mem, agora)
        app = acha_app(mem)
        if not ok or not app:
            freio = freio or "nao achei o EXO.app (defina VIGIA_APP)"
            ultimo = mem.get("ultimo_aviso")
            if not ultimo or agora - datetime.fromisoformat(ultimo) > timedelta(hours=2):
                avisa(f"⚠ Qwen parado no {no}: {motivo}. Nao reiniciei: {freio}.")
                mem["ultimo_aviso"] = agora.isoformat(timespec="seconds")
            else:
                print(f"{agora:%d/%m %H:%M} parado ({motivo}); {freio}")
        else:
            avisa(f"⚠ Qwen parado no {no}: {motivo}. Reiniciando o EXO.")
            reinicia(app)
            mem.setdefault("reinicios", []).append(agora.isoformat(timespec="seconds"))
            mem.update(api_falhas=0, sem_modelo=0)
            mem.pop("ultimo_aviso", None)
    elif acao == "carregar":
        feito = carrega_modelo()
        avisa(f"Qwen no {no}: {motivo}. " + ("Carga do modelo pedida." if feito else "O exo recusou a carga."))
        mem["sem_modelo"] = 0
    else:
        acha_app(mem)  # guarda o caminho do EXO.app enquanto ele esta' no ar
        if motivo != "tudo certo" or agora.minute == 0:
            print(f"{agora:%d/%m %H:%M} {motivo}")
    try:
        MEMORIA.write_text(json.dumps(mem))
    except OSError as erro:
        print(f"[vigia] nao gravei a memoria: {erro}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
