"""Uso do Qwen: quanto do tempo o modelo esteve ocupado, por quem, e se ha gargalo.

Le o log do Ollama (~/Library/Logs/ollama.log, gravado pelo servico
com.tihee.ollama desde 07/12/2026) ou, sem ele, o log do exo
(~/.exo/exo_log/exo.log).

O exo registra cada pedido: quando chegou, quando comecou a gerar, quando
terminou e o comeco do texto. O Ollama so' registra quando terminou, quanto
durou, o status e de onde veio (o IP): da' para medir ocupacao, disputa,
pedidos longos, falhas e recargas, mas nao a espera na fila nem quem dentro
do Mac pediu. Ai' o "quem" sai do IP: o Mac mini (radar, doll, tm-push) ou a
rede (LibreChat no Docker, outro micro). Nao pede nada ao modelo e nao fica no caminho de ninguem: se este
modulo quebrar, o Radar e o tm-push seguem iguais.

    python -m radar.uso                  # a ultima hora cheia; avisa se houve uso ou alerta
    python -m radar.uso --sempre         # avisa mesmo sem uso
    python -m radar.uso --horas 24 --seco   # resumo do dia, so' na tela

Roda de hora em hora pelo launchd (mac/ligar_uso.sh). O aviso vai para o
celular por NTFY_URL (app ntfy) ou, sem ele, pelo DISCORD_WEBHOOK do alerta.py.
Cada hora fica guardada em saida/uso/uso-qwen.jsonl.

Quem fez o pedido sai do comeco do texto (APPS, abaixo): o exo nao sabe quem
chama. Pedido que nao bate com nenhuma marca aparece como "outro", com o
comeco do texto no relatorio, para virar marca nova.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

# (nome, trecho que so' aquele uso tem no comeco do pedido). A primeira que bater vale.
APPS = [
    ("teste do exo", "Responda so: ok"),
    ("radar: classifica", "Site sobre:"),
    ("radar: texto", "Hub da pauta:"),
    ("tm-push", "pushes foram os que"),
]
PASTA_LOG = Path(os.getenv("EXO_LOG_DIR") or Path.home() / ".exo" / "exo_log")
LOG_OLLAMA = Path(os.getenv("OLLAMA_LOG") or Path.home() / "Library" / "Logs" / "ollama.log")
LOG_OLLAMA_MAX = 20 * 1024 * 1024  # passou disso, vira ollama.log.1 e o atual zera
SAIDA = Path(__file__).resolve().parent.parent / "saida" / "uso"

# Limites dos alertas (por hora analisada).
OCUPADO_ALTO = 0.70      # modelo ocupado em 70% da hora: esta' perto do teto
DISPUTA_S = 300          # 5 min com dois pedidos ao mesmo tempo
ESPERA_S = 60            # pedido esperou mais de 1 min para comecar
PEDIDO_LONGO_S = 480     # 8 min: perto do prazo de 600 s do tm-push
PRESO_S = 900            # pedido sem fim ha' 15 min
RECARGAS = 2             # modelo recarregado 2x ou mais na hora

_TS = re.compile(r"^\[ (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3}) \|")
_ID = re.compile(r"command_id='([^']+)'")


def _t(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S.%f")


def quem(texto: str) -> str:
    for nome, marca in APPS:
        if marca in texto:
            return nome
    return "outro"


def le_log(linhas) -> tuple[dict, list[tuple[datetime, float]], datetime | None]:
    """(pedidos por id, recargas [(quando, segundos)], primeira hora do log).

    As recargas trazem tambem as quedas, com segundos negativos como marca:
    -1 = o outro Mac saiu do cluster ("removing node ... due to inactivity"),
    -2 = o runner morreu (segmentation fault)."""
    pedidos: dict[str, dict] = {}
    recargas: list[tuple[datetime, float]] = []
    primeiro = None
    aberto = None
    for linha in linhas:
        m = _TS.match(linha)
        if not m:  # continuacao do pedido (o texto tem varias linhas)
            if aberto and len(pedidos[aberto]["texto"]) < 400:
                pedidos[aberto]["texto"] += linha
            continue
        aberto = None
        t = _t(m.group(1))
        primeiro = primeiro or t
        if "Executing command: TextGeneration(" in linha:
            c = _ID.search(linha).group(1)
            pedidos[c] = {"chegou": t, "comecou": None, "fim": None, "cancelado": False,
                          "texto": linha[linha.find("content="):][:400]}
            aberto = c
        elif "received chat request" in linha:
            c = _ID.search(linha)
            if c and c.group(1) in pedidos and not pedidos[c.group(1)]["comecou"]:
                pedidos[c.group(1)]["comecou"] = t
        elif "TaskFinished(" in linha:
            c = re.search(r"finished_command_id='([^']+)'", linha)
            if c and c.group(1) in pedidos:
                pedidos[c.group(1)]["fim"] = t
        elif "TaskCancelled(" in linha:
            c = re.search(r"cancelled_command_id='([^']+)'", linha)
            if c and c.group(1) in pedidos:
                pedidos[c.group(1)]["cancelado"] = True
                pedidos[c.group(1)]["fim"] = pedidos[c.group(1)]["fim"] or t
        elif "Manually removing node" in linha:
            recargas.append((t, -1.0))
        elif "Runner terminated with signal" in linha:
            recargas.append((t, -2.0))
        elif "runner initialized in" in linha:
            s = re.search(r"initialized in ([\d.]+)", linha)
            recargas.append((t, float(s.group(1)) if s else 0.0))
    return pedidos, recargas, primeiro


# Ollama: "[GIN] 2026/12/07 - 14:06:51 | 200 |  296.24ms |  ::1 | POST  "/v1/chat/completions""
_GIN = re.compile(r'^\[GIN\] (\d{4}/\d\d/\d\d - \d\d:\d\d:\d\d) \|\s*(\d+) \|\s*(\S+) \|\s*(\S+) \|\s*(\w+)\s+"([^"]+)"')
_TIME = re.compile(r"^time=(\S+) level=(\w+)")
_GERA = ("/v1/chat/completions", "/v1/completions", "/api/chat", "/api/generate")
_LOCAIS = ("::1", "127.0.0.1")


def _duracao_go(s: str) -> float:
    """Duracao no formato do Go ("8.92s", "296.24ms", "1m3.5s", "172.625µs") em segundos."""
    total = 0.0
    for n, u in re.findall(r"([\d.]+)(h|ms|µs|us|ns|m|s)", s):
        total += float(n) * {"h": 3600, "m": 60, "s": 1, "ms": 1e-3, "µs": 1e-6, "us": 1e-6, "ns": 1e-9}[u]
    return total


def le_log_ollama(linhas) -> tuple[dict, list[tuple[datetime, float]], datetime | None]:
    """O mesmo que le_log, a partir do log do Ollama. Cada pedido de geracao vira
    {chegou = fim - duracao, comecou None, fim, cancelado = status >= 400, app};
    recarga = de "starting mlx/llama runner" ate' "runner is ready"; runner que
    morre (linha ERROR falando do runner) entra como -2, igual ao exo."""
    pedidos: dict[str, dict] = {}
    recargas: list[tuple[datetime, float]] = []
    primeiro = subindo = None
    for i, linha in enumerate(linhas):
        g = _GIN.match(linha)
        if g:
            fim = datetime.strptime(g.group(1), "%Y/%m/%d - %H:%M:%S")
            primeiro = primeiro or fim
            if g.group(5) != "POST" or g.group(6).split("?")[0] not in _GERA:
                continue
            ip = g.group(4)
            pedidos[f"o{i}"] = {"chegou": fim - timedelta(seconds=_duracao_go(g.group(3))), "comecou": None,
                                "fim": fim, "cancelado": int(g.group(2)) >= 400, "texto": "",
                                "app": "Mac mini" if ip in _LOCAIS else "rede (LibreChat)"}
            continue
        m = _TIME.match(linha)
        if not m:
            continue
        try:
            t = datetime.fromisoformat(m.group(1)).replace(tzinfo=None)
        except ValueError:
            continue
        primeiro = primeiro or t
        if "starting" in linha and "runner" in linha:
            subindo = t
        elif "runner is ready" in linha or "llama runner started" in linha:
            recargas.append((t, (t - subindo).total_seconds() if subindo else 0.0))
            subindo = None
        elif m.group(2) == "ERROR" and "runner" in linha:
            recargas.append((t, -2.0))
    return pedidos, recargas, primeiro


def _uniao(trechos: list[tuple[datetime, datetime]]) -> list[list[datetime]]:
    junto: list[list[datetime]] = []
    for a, b in sorted(trechos):
        if junto and a <= junto[-1][1]:
            junto[-1][1] = max(junto[-1][1], b)
        else:
            junto.append([a, b])
    return junto


def _seg(trechos) -> float:
    return sum((b - a).total_seconds() for a, b in trechos)


def resume(pedidos: dict, recargas, ini: datetime, fim: datetime, agora: datetime | None = None) -> dict:
    """Os numeros da janela [ini, fim)."""
    agora = agora or fim
    apps: dict[str, dict] = {}
    todos, por_app, esperas, presos, outros = [], {}, [], [], []
    for p in pedidos.values():
        nome = p.get("app") or quem(p["texto"])
        comecou, acabou = p["comecou"] or p["chegou"], p["fim"]
        if not acabou and (agora - p["chegou"]).total_seconds() >= PRESO_S and p["chegou"] < fim:
            presos.append({"app": nome, "desde": p["chegou"].strftime("%H:%M")})
        a, b = max(comecou, ini), min(acabou or agora, fim)
        if b <= a and not (ini <= p["chegou"] < fim):
            continue
        d = apps.setdefault(nome, {"pedidos": 0, "ocupado_s": 0.0, "mais_longo_s": 0.0, "cancelados": 0})
        if ini <= p["chegou"] < fim:
            d["pedidos"] += 1
            d["cancelados"] += p["cancelado"]
            if p["comecou"]:
                esperas.append((p["comecou"] - p["chegou"]).total_seconds())
            if nome == "outro":
                outros.append(re.sub(r"\s+", " ", p["texto"])[:90])
        if b > a:
            d["ocupado_s"] += (b - a).total_seconds()
            todos.append((a, b))
            por_app.setdefault(nome, []).append((a, b))
        if acabou:
            d["mais_longo_s"] = max(d["mais_longo_s"], (acabou - comecou).total_seconds())
    janela = (fim - ini).total_seconds()
    ocupado = _seg(_uniao(todos))
    # Disputa: tempo em que dois usos DIFERENTES geravam ao mesmo tempo.
    disputa, pares = 0.0, {}
    nomes = sorted(por_app)
    for i, x in enumerate(nomes):
        for y in nomes[i + 1:]:
            s = 0.0
            for a1, b1 in _uniao(por_app[x]):
                for a2, b2 in _uniao(por_app[y]):
                    s += max(0.0, (min(b1, b2) - max(a1, a2)).total_seconds())
            if s >= 1:
                pares[f"{x} x {y}"] = round(s)
                disputa += s
    rec = [(t, s) for t, s in recargas if ini <= t < fim and s >= 0]
    quedas = [t.strftime("%H:%M") for t, s in recargas if ini <= t < fim and s == -1.0]
    mortes = [t.strftime("%H:%M") for t, s in recargas if ini <= t < fim and s == -2.0]
    r = {
        "inicio": ini.isoformat(timespec="minutes"), "fim": fim.isoformat(timespec="minutes"),
        "pedidos": sum(d["pedidos"] for d in apps.values()),
        "ocupado_pct": round(100 * ocupado / janela, 1) if janela else 0.0,
        "ocupado_s": round(ocupado),
        "disputa_s": round(disputa), "disputa_pares": pares,
        "espera_media_s": round(sum(esperas) / len(esperas), 1) if esperas else 0.0,
        "espera_max_s": round(max(esperas), 1) if esperas else 0.0,
        "recargas": len(rec), "recarga_max_s": round(max((s for _, s in rec), default=0)),
        "quedas_do_outro_mac": quedas, "runner_morreu": mortes,
        "presos": presos, "outros": sorted(set(outros))[:3],
        "apps": {n: {**d, "ocupado_s": round(d["ocupado_s"]), "mais_longo_s": round(d["mais_longo_s"]),
                     "parte_pct": round(100 * d["ocupado_s"] / janela, 1) if janela else 0.0}
                 for n, d in sorted(apps.items(), key=lambda kv: -kv[1]["ocupado_s"])},
    }
    r["alertas"] = alertas(r)
    return r


def alertas(r: dict) -> list[str]:
    a = []
    if r["ocupado_pct"] >= OCUPADO_ALTO * 100:
        a.append(f"modelo ocupado {r['ocupado_pct']}% do periodo: perto do teto")
    if r["disputa_s"] >= DISPUTA_S:
        a.append(f"{_dur(r['disputa_s'])} com dois usos ao mesmo tempo ({', '.join(r['disputa_pares'])})")
    if r["espera_max_s"] >= ESPERA_S:
        a.append(f"pedido esperou {_dur(r['espera_max_s'])} para comecar")
    for nome, d in r["apps"].items():
        if d["mais_longo_s"] >= PEDIDO_LONGO_S:
            a.append(f"{nome}: pedido de {_dur(d['mais_longo_s'])} (o prazo e' 10 min)")
        if d["cancelados"] and nome != "teste do exo":
            a.append(f"{nome}: {d['cancelados']} pedido(s) cancelado(s) ou com erro")
    if r["apps"].get("teste do exo", {}).get("cancelados"):
        a.append("o teste do exo estourou o prazo: a rodada do Radar nao rodou")
    if r["quedas_do_outro_mac"]:
        a.append(f"o outro Mac saiu do cluster {len(r['quedas_do_outro_mac'])}x ({', '.join(r['quedas_do_outro_mac'][:6])}): o modelo caiu")
    if r["runner_morreu"]:
        a.append(f"o runner morreu as {', '.join(r['runner_morreu'][:6])}")
    if r["recargas"] >= RECARGAS:
        a.append(f"modelo recarregado {r['recargas']}x no periodo (a mais lenta: {_dur(r['recarga_max_s'])})")
    for p in r["presos"]:
        a.append(f"{p['app']}: pedido sem resposta desde {p['desde']}")
    return a


def _dur(s: float) -> str:
    s = int(round(s))
    return f"{s} s" if s < 90 else f"{s // 60} min" if s % 60 < 5 else f"{s // 60} min {s % 60} s"


def texto(r: dict) -> str:
    ini, fim = datetime.fromisoformat(r["inicio"]), datetime.fromisoformat(r["fim"])
    horas = (fim - ini).total_seconds() / 3600
    titulo = f"{ini:%d/%m %Hh}–{fim:%Hh}" if horas <= 1 else f"{ini:%d/%m %Hh} a {fim:%d/%m %Hh}"
    linhas = [f"Qwen {titulo}: ocupado {r['ocupado_pct']}% ({_dur(r['ocupado_s'])}), {r['pedidos']} pedidos"]
    for a in r["alertas"]:
        linhas.append(f"⚠ {a}")
    for nome, d in r["apps"].items():
        linhas.append(f"• {nome}: {d['parte_pct']}% · {d['pedidos']} pedidos · mais longo {_dur(d['mais_longo_s'])}")
    disputa = f"disputa {_dur(r['disputa_s'])}" if r["disputa_s"] else "sem disputa"
    if r["espera_max_s"]:  # o Ollama nao registra a espera: ai' so' a disputa
        linhas.append(f"Espera para comecar: media {r['espera_media_s']} s, maior {r['espera_max_s']} s · {disputa}")
    else:
        linhas.append(disputa[0].upper() + disputa[1:])
    if r["recargas"]:
        linhas.append(f"Modelo recarregado {r['recargas']}x")
    for o in r["outros"]:
        linhas.append(f"? pedido sem marca: {o}")
    return "\n".join(linhas)


def _linhas_do_log(desde: datetime):
    """O exo.log e, se ele comecou depois de `desde` (o exo reiniciou e girou o
    log), tambem o ultimo log compactado — quando ha' zstd no Mac."""
    atual = PASTA_LOG / "exo.log"
    if not atual.exists():
        return
    with atual.open(errors="replace") as f:
        primeira = f.readline()
    m = _TS.match(primeira)
    if m and _t(m.group(1)) > desde and shutil.which("zstd"):
        antigos = sorted(PASTA_LOG.glob("exo.*.log.zst"))
        if antigos:
            r = subprocess.run(["zstd", "-dc", str(antigos[-1])], capture_output=True, timeout=120)
            if r.returncode == 0:
                yield from r.stdout.decode(errors="replace").splitlines(keepends=True)
    with atual.open(errors="replace") as f:
        yield from f


def _linhas_ollama():
    """O ollama.log.1 (o pedaco girado por ultimo) e o ollama.log atual."""
    for arq in (LOG_OLLAMA.with_name(LOG_OLLAMA.name + ".1"), LOG_OLLAMA):
        if arq.exists():
            with arq.open(errors="replace") as f:
                yield from f


def gira_log_ollama(limite: int = LOG_OLLAMA_MAX) -> bool:
    """O launchd nao gira o log do servico do Ollama. Passou do limite, copia
    para ollama.log.1 (por cima do anterior) e zera o atual: o Ollama escreve
    em modo de acrescentar, entao segue no comeco do arquivo zerado."""
    try:
        if LOG_OLLAMA.stat().st_size <= limite:
            return False
        shutil.copyfile(LOG_OLLAMA, LOG_OLLAMA.with_name(LOG_OLLAMA.name + ".1"))
        with LOG_OLLAMA.open("r+") as f:
            f.truncate(0)
        return True
    except OSError as erro:
        print(f"[uso] nao girei o log do Ollama: {erro}")
        return False


def notifica(mensagem: str) -> None:
    import requests
    from .alerta import avisa
    from .config import env
    url = env("NTFY_URL")
    if not url:
        avisa(mensagem)
        return
    titulo, _, corpo = mensagem.partition("\n")
    try:
        requests.post(url, data=(corpo or titulo).encode(), timeout=10,
                      headers={"Title": titulo.encode("utf-8").decode("latin-1", "ignore"),
                               "Priority": "high" if "⚠" in mensagem else "default"})
    except requests.RequestException as erro:
        print(f"[uso] ntfy falhou: {erro}")


def main() -> int:
    p = argparse.ArgumentParser(description="Uso do Qwen (le o log do Ollama ou do exo)")
    p.add_argument("--horas", type=int, default=1, help="tamanho da janela, terminando na ultima hora cheia")
    p.add_argument("--sempre", action="store_true", help="avisa mesmo sem uso nem alerta")
    p.add_argument("--seco", action="store_true", help="so' mostra na tela: nao avisa nem grava")
    args = p.parse_args()

    agora = datetime.now()
    fim = agora.replace(minute=0, second=0, microsecond=0)
    ini = fim - timedelta(hours=args.horas)
    if LOG_OLLAMA.exists():
        pedidos, recargas, _ = le_log_ollama(_linhas_ollama())
        gira_log_ollama()
    elif (PASTA_LOG / "exo.log").exists():
        pedidos, recargas, _ = le_log(_linhas_do_log(ini))
    else:
        print(f"nao achei o log do Ollama ({LOG_OLLAMA}) nem o do exo ({PASTA_LOG})")
        return 1
    r = resume(pedidos, recargas, ini, fim, agora)
    msg = texto(r)
    print(msg)
    if args.seco:
        return 0
    try:
        SAIDA.mkdir(parents=True, exist_ok=True)
        with (SAIDA / "uso-qwen.jsonl").open("a") as f:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    except OSError as erro:
        print(f"[uso] nao gravei o historico: {erro}")
    if args.sempre or r["pedidos"] or r["alertas"]:  # queda sem uso tambem avisa
        notifica(msg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
