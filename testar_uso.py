"""Teste offline do uso do Qwen (radar/uso.py): log do exo simulado, sem rede.

    python testar_uso.py
"""
from datetime import datetime

from radar import uso


def L(hora, resto):
    return f"[ 2026-11-25 {hora}.000 | INFO     | exo.x:y:1 ] {resto}\n"


def pedido(cid, chegou, comecou, fim, texto, cancelado=False):
    linhas = [L(chegou, f"Executing command: TextGeneration(command_id='{cid}' task_params=X(input=[InputMessage(role='user', content=<InputMessageContent: {texto}")]
    linhas.append("segunda linha do pedido\n")
    linhas.append(L(comecou, f"received chat request: TextGeneration(task_id='t' command_id='{cid}'"))
    if fim:
        tipo = "TaskCancelled(command_id='z' cancelled_command_id" if cancelado else "TaskFinished(command_id='z' finished_command_id"
        linhas.append(L(fim, f"Executing command: {tipo}='{cid}')"))
    return linhas


LOG = (
    pedido("a", "10:00:00", "10:00:00", "10:10:00", "Site sobre: Doll")
    + pedido("b", "10:05:00", "10:07:00", "10:15:00", "Estes pushes foram os que MAIS renderam")
    + pedido("c", "10:20:00", "10:20:00", "10:30:00", "Hub da pauta: viagem", cancelado=True)
    + pedido("d", "10:40:00", "10:40:00", None, "Oi, tudo bem?")
    + [L("10:45:00", "Manually removing node 12D3 due to inactivity"), L("10:46:00", "Runner terminated with signal=11 (Segmentation fault: 11)")]
    + [L("10:50:00", "runner initialized in 20.5 seconds"), L("10:55:00", "runner initialized in 300.0 seconds")]
)

pedidos, recargas, _ = uso.le_log(LOG)
r = uso.resume(pedidos, recargas, datetime(2026, 11, 25, 10), datetime(2026, 11, 25, 11))
assert r["pedidos"] == 4, r
# a: 10 min, b: 8 min (5 juntos), c: 10 min, d: 20 min sem fim -> uniao 15+10+20 = 45 min
assert r["ocupado_pct"] == 75.0, r["ocupado_pct"]
assert r["disputa_s"] == 180 and "radar: classifica x tm-push" in r["disputa_pares"], r
assert r["espera_max_s"] == 120.0, r
assert r["recargas"] == 2 and r["recarga_max_s"] == 300, r
assert r["apps"]["radar: texto"]["cancelados"] == 1
assert r["apps"]["outro"]["pedidos"] == 1 and r["outros"], r
assert r["presos"] and r["presos"][0]["app"] == "outro", r
juntos = " | ".join(r["alertas"])
assert r["quedas_do_outro_mac"] == ["10:45"] and r["runner_morreu"] == ["10:46"], r
for trecho in ("saiu do cluster 1x", "runner morreu", "perto do teto", "esperou", "cancelado", "recarregado 2x", "sem resposta desde 10:40"):
    assert trecho in juntos, (trecho, juntos)
# hora vazia: nada a dizer
vazio = uso.resume(pedidos, recargas, datetime(2026, 11, 25, 12), datetime(2026, 11, 25, 13), datetime(2026, 11, 25, 10, 45))
assert vazio["pedidos"] == 0 and vazio["ocupado_pct"] == 0.0, vazio
print(uso.texto(r))

# --- Ollama (07/12/2026): so' fim, duracao, status e IP de cada pedido
def G(hora, status, dur, ip, metodo, rota):
    return f'[GIN] 2026/12/07 - {hora} | {status} | {dur:>10} | {ip:>15} | {metodo}      "{rota}"\n'

OLL = [
    "time=2026-12-07T10:00:01.000-03:00 level=INFO source=client.go:549 msg=\"starting mlx runner subprocess\" model=qwen4:latest\n",
    "time=2026-12-07T10:00:10.500-03:00 level=INFO source=client.go:114 msg=\"mlx runner is ready\" port=1\n",
    G("10:00:10", 200, "9.5s", "::1", "POST", "/api/generate"),
    G("10:10:00", 200, "10m0s", "::1", "POST", "/v1/chat/completions"),
    G("10:15:00", 200, "8m0s", "172.17.0.2", "POST", "/v1/chat/completions"),
    G("10:20:00", 499, "1m0s", "::1", "POST", "/v1/chat/completions"),
    G("10:20:01", 200, "287.75µs", "::1", "GET", "/api/ps"),
    "time=2026-12-07T10:30:00.000-03:00 level=ERROR source=sched.go:1 msg=\"runner terminated unexpectedly\"\n",
]
assert abs(uso._duracao_go("1m3.5s") - 63.5) < 1e-9 and abs(uso._duracao_go("296.24ms") - 0.29624) < 1e-9
op, orec, _ = uso.le_log_ollama(OLL)
assert len(op) == 4, op  # o GET /api/ps nao conta
ro = uso.resume(op, orec, datetime(2026, 12, 7, 10), datetime(2026, 12, 7, 11))
assert ro["apps"]["Mac mini"]["pedidos"] == 3 and ro["apps"]["rede (LibreChat)"]["pedidos"] == 1, ro
assert ro["apps"]["Mac mini"]["cancelados"] == 1, ro
assert ro["disputa_s"] == 180 and "Mac mini x rede (LibreChat)" in ro["disputa_pares"], ro
assert ro["recargas"] == 1 and ro["recarga_max_s"] == 10 and ro["runner_morreu"] == ["10:30"], ro
assert ro["espera_max_s"] == 0.0, ro  # o Ollama nao diz quanto esperou
print(uso.texto(ro))
# giro do log: passou do limite, vira .1 e o atual zera; a leitura junta os dois
import tempfile
from pathlib import Path
with tempfile.TemporaryDirectory() as pasta:
    uso.LOG_OLLAMA = Path(pasta) / "ollama.log"
    uso.LOG_OLLAMA.write_text("".join(OLL))
    assert not uso.gira_log_ollama(limite=10**9)
    assert uso.gira_log_ollama(limite=10)
    assert uso.LOG_OLLAMA.stat().st_size == 0 and (Path(pasta) / "ollama.log.1").exists()
    uso.LOG_OLLAMA.write_text(G("10:40:00", 200, "5s", "::1", "POST", "/v1/chat/completions"))
    assert len(uso.le_log_ollama(uso._linhas_ollama())[0]) == 5
print("ollama: ok")
print("\nuso: ok")
