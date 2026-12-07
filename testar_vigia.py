"""Teste offline do vigia do exo (radar/vigia.py): log simulado, sem rede e sem
mexer no Mac.

    python testar_vigia.py
"""
from datetime import datetime

from radar import vigia


def L(hora, resto):
    return f"[ 2026-11-26 {hora}.000 | INFO     | exo.x:y:1 ] {resto}\n"


def H(hora):
    return datetime.strptime(f"2026-11-26 {hora}", "%Y-%m-%d %H:%M:%S")


def decide(log, hora, api=None, mem=None, carrega=False):
    return vigia.decide(vigia.le_log(log), api, {} if mem is None else mem, H(hora), carrega)


CHEGA = "Executing command: TextGeneration(command_id='{}' task_params=X"
COMECA = "received chat request: TextGeneration(task_id='t' command_id='{}'"
PRONTO = "runner ready"
CANCELA = "Worker plan: CancelTask"

# Saudavel: pedido chega, comeca, termina.
ok = [L("10:00:00", CHEGA.format("a")), L("10:00:00", COMECA.format("a")), L("10:03:00", PRONTO)]
assert decide(ok, "10:30:00") == ("nada", "tudo certo")

# Gerando: nao mexe, mesmo com um teste na fila cancelado por prazo.
gerando = ok + [L("11:00:00", COMECA.format("b")), L("11:10:00", CANCELA), L("11:12:00", CANCELA)]
assert decide(gerando, "11:13:00")[0] == "nada"
# tm-push estourou os 10 min e o runner ficou pronto logo depois: nao e' parada.
assert decide(gerando + [L("11:13:40", PRONTO)], "11:20:00") == ("nada", "tudo certo")
# B: gerando ha' mais de 40 min, ou ha' 25 min com 2 cancelados atras.
assert decide(gerando, "11:24:00")[0] == "nada"
assert decide(gerando, "11:26:00")[0] == "reiniciar"
assert decide(ok + [L("11:00:00", COMECA.format("b"))], "11:39:00")[0] == "nada"
assert decide(ok + [L("11:00:00", COMECA.format("b"))], "11:41:00")[0] == "reiniciar"

# A (25/11): o exo aceita, ninguem executa, tudo cancela por prazo.
a = ok + [L("10:27:00", CANCELA), L("10:37:00", CANCELA)]
assert decide(ok + [L("10:27:00", CANCELA)], "10:30:00")[0] == "nada"
acao, motivo = decide(a, "10:38:00")
assert acao == "reiniciar" and "2 pedidos cancelados" in motivo, motivo
# master e worker registram o mesmo cancelamento: conta um so'.
dobro = ok + [L("10:27:00", "Executing command: TaskCancelled(command_id='z' cancelled_command_id='q')"), L("10:27:00", CANCELA)]
assert decide(dobro, "10:30:00")[0] == "nada"

# G: no master, pedido chegou e nenhum runner comecou.
g = ok + [L("10:17:00", CHEGA.format("c"))]
assert decide(g, "10:20:00")[0] == "nada"
acao, motivo = decide(g, "10:23:00")
assert acao == "reiniciar" and "10:17" in motivo, motivo

# C (26/11): troca de master, runner desligado e o novo preso em "connecting".
c = ok + [L("15:46:00", COMECA.format("d")), L("15:53:02", "Runner supervisor shutting down"),
          L("15:53:20", "hello from the runner"), L("15:53:20", "runner connecting")]
assert decide(c, "15:58:00")[0] == "nada"
acao, motivo = decide(c, "16:04:00")
assert acao == "reiniciar" and "carregando desde 15:53" in motivo, motivo
# carga normal (17 s) nao dispara.
assert decide(c + [L("15:53:40", PRONTO)], "16:30:00") == ("nada", "tudo certo")

# O exo abriu de novo: o que ficou para tras nao conta.
novo = a + [L("10:40:00", "exo.main:main:275 ] ========")]
novo[-1] = "[ 2026-11-26 10:40:00.000 | INFO     | exo.main:main:275 ] ========\n"
assert decide(novo, "10:45:00") == ("nada", "tudo certo")

# D: exo fora do ar por 3 tiques seguidos.
mem = {}
assert decide(ok, "10:30:00", {"no_ar": False}, mem)[0] == "nada"
assert decide(ok, "10:31:00", {"no_ar": False}, mem)[0] == "nada"
assert decide(ok, "10:32:00", {"no_ar": False}, mem)[0] == "reiniciar"
assert decide(ok, "10:33:00", {"no_ar": True, "instancias": 1, "nos": 2}, mem) == ("nada", "tudo certo")

# Sem modelo: pede a carga so' no Mac que carrega, com os 2 Macs no cluster.
vazio = {"no_ar": True, "instancias": 0, "nos": 2}
mem = {}
for hora in ("10:30:00", "10:31:00"):
    assert decide(ok, hora, vazio, mem, carrega=True)[0] == "nada"
assert decide(ok, "10:32:00", vazio, mem, carrega=True)[0] == "carregar"
mem = {}
for hora in ("10:30:00", "10:31:00", "10:32:00", "10:33:00"):
    assert decide(ok, hora, vazio, mem)[0] == "nada"                       # MacBook: nao carrega
    assert decide(ok, hora, {**vazio, "nos": 1}, {}, carrega=True)[0] == "nada"
# LLM_LOCAL_NOS=1: o mini sozinho no cluster pede a carga (so' nele).
mem = {}
so_o_mini = {**vazio, "nos": 1}
for hora in ("10:30:00", "10:31:00"):
    assert vigia.decide(vigia.le_log(ok), so_o_mini, mem, H(hora), True, nos_min=1)[0] == "nada"
assert vigia.decide(vigia.le_log(ok), so_o_mini, mem, H("10:32:00"), True, nos_min=1)[0] == "carregar"

# Freios: 20 min entre reinicios e 6 por dia.
mem = {"reinicios": ["2026-11-26T10:00:00"]}
assert not vigia.pode_reiniciar(mem, H("10:15:00"))[0]
assert vigia.pode_reiniciar(mem, H("10:21:00"))[0]
mem = {"reinicios": [f"2026-11-26T0{h}:00:00" for h in range(1, 7)]}
pode, freio = vigia.pode_reiniciar(mem, H("12:00:00"))
assert not pode and "6x" in freio, freio
mem = {"reinicios": ["2026-11-24T10:00:00"]}                                 # mais de 24 h: esquece
assert vigia.pode_reiniciar(mem, H("12:00:00"))[0] and mem["reinicios"] == []

print("vigia: ok")
