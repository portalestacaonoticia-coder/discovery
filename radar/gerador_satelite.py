"""Artigo-satelite: a nota rapida que puxa a atualidade para o texto ancora.

Tres guarda-corpos que o mantem defensavel (o fato e' de terceiro, nao nosso):
  1. O gancho da noticia entra CITADO e ATRIBUIDO a fonte, com link — nunca
     afirmado como apuracao propria. Erro da fonte fica com a fonte.
  2. O corpo tem valor PROPRIO: o dado da nossa base (PTAX, variacao).
  3. Fecha com link para o texto ancora do hub — a finalidade do satelite.

Sem LLM (o radar nao tem chave de texto): titulo e corpo sao template,
derivados do dado + hub. Por isso o fluxo limita a um satelite por hub por
dia — varios sobre o mesmo dado viraria o conteudo em escala que queremos
evitar.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import llm
from .confere_satelite import confere, posicao
from .dado_categoria import dado as dado_da_categoria
from .gerador_dolar import DIAS, MESES, brl, pct, _rumo

FUSO_SP = timezone(timedelta(hours=-3))


# Exemplos-modelo ("escreva assim"), mantidos por quem revisa os posts.
EXEMPLOS = Path(__file__).resolve().parent.parent / "config" / "exemplos_satelite.md"


def _exemplos(hub: str | None = None) -> str:
    """Os exemplos sem o comentario de cabecalho; '' se o arquivo sumir.
    Categoria com dado proprio tem os seus (exemplos_satelite_<hub>.md)."""
    arquivo = EXEMPLOS
    if hub and hub != "cotacao":
        proprio = EXEMPLOS.with_name(f"exemplos_satelite_{hub}.md")
        if proprio.exists():
            arquivo = proprio
    try:
        texto = arquivo.read_text(encoding="utf-8")
    except OSError:
        return ""
    return re.sub(r"<!--.*?-->", "", texto, flags=re.S).strip()


def _primeiro_do_mes(texto: str) -> str:
    """'1 de outubro' -> '1º de outubro': o modelo esquecia o ordinal (3 de 10
    na v5 do ensaio) e e' regra fixa, nao precisa de modelo."""
    return re.sub(rf"\b1 de ({'|'.join(MESES)})\b", r"1º de \1", texto,
                  flags=re.I)


def _data_extenso(d) -> str:
    return f"{DIAS[d.weekday()]}, {d.day} de {MESES[d.month - 1]} de {d.year}"

# Por hub: (titulo do satelite, texto do link ancora). Titulos distintos por
# hub para dois satelites do dia nao saírem com a mesma cara. {quando} vira
# "nesta sexta-feira" ou "no fechamento de sexta-feira" conforme o dia real.
ENQUADRE_HUB = {
    "cotacao": ("Dólar a {v} {quando}: cotação, variação e quanto custa comprar",
                "quanto custa comprar dólar hoje"),
    "viagem": ("Dólar a {v}: o que muda para quem vai viajar",
               "quanto custa o dólar para a sua viagem"),
    "politica-monetaria": ("Dólar a {v} {quando}: o câmbio do dia em números",
                           "quanto custa comprar dólar hoje"),
    "indicadores": ("Dólar a {v} {quando}: o número e o que ele mostra",
                    "quanto custa comprar dólar hoje"),
}


def _data_manchete(item: dict):
    """Dia (Sao Paulo) em que a manchete saiu; None se o feed nao disse."""
    bruto = (item or {}).get("publicado_em")
    if not bruto:
        return None
    try:
        return datetime.fromisoformat(str(bruto).replace("Z", "+00:00")) \
            .astimezone(FUSO_SP).date()
    except ValueError:
        return None


def _veiculo_limpo(item: dict) -> str:
    v = (item or {}).get("veiculo") or ""
    # news.google.com nao e' um veiculo — e' o agregador. Vira "veiculos de
    # imprensa" quando nao da' para nomear a fonte real.
    if not v or "google" in v.lower():
        return ""
    return v


def _manchete(item: dict) -> str:
    """O titulo da noticia sem o sufixo ' - Veiculo' que o feed cola."""
    t = ((item or {}).get("titulo") or "").strip()
    return t.rsplit(" - ", 1)[0].strip() if " - " in t else t


def _variacao(serie: list[dict], pregoes: int) -> float | None:
    if len(serie) <= pregoes:
        return None
    return (serie[-1]["venda"] / serie[-1 - pregoes]["venda"] - 1) * 100


_POSICAO_TEXTO = {"piso": "mais perto do piso", "topo": "mais perto do topo",
                  "meio": "no meio"}


def _numeros(serie: list[dict]) -> dict:
    """Os numeros da base que o corpo (template ou LLM) usa. A serie pode
    ter ate um ano — quanto mais longa, mais contexto honesto o texto tem
    (era a reclamacao de 01/09: posts rasos)."""
    venda = serie[-1]["venda"]
    anterior = serie[-2]["venda"] if len(serie) >= 2 else None
    var_dia = ((venda / anterior - 1) * 100) if anterior else None
    ult30 = serie[-22:]
    janela = [l["venda"] for l in ult30]
    var_janela = ((venda / janela[0] - 1) * 100) if len(janela) >= 2 else None

    # sequencia de pregoes na mesma direcao (0.5 centavo de tolerancia)
    seq, direcao = 0, 0
    for i in range(len(serie) - 1, 0, -1):
        d = serie[i]["venda"] - serie[i - 1]["venda"]
        passo = 1 if d > 0.005 else -1 if d < -0.005 else 0
        if seq == 0:
            direcao = passo
        if passo == 0 or passo != direcao:
            break
        seq += 1

    tudo = [l["venda"] for l in serie]
    max_ano, min_ano = max(tudo), min(tudo)
    max_quando = serie[tudo.index(max_ano)]["data"]
    min_quando = serie[tudo.index(min_ano)]["data"]
    return {"venda": venda, "var_dia": var_dia, "var_janela": var_janela,
            "maior": max(janela), "menor": min(janela), "n": len(janela),
            "var_semana": _variacao(serie, 5), "var_mes": _variacao(serie, 21),
            "seq": seq, "direcao": direcao,
            "max_ano": max_ano, "min_ano": min_ano,
            "max_quando": max_quando, "min_quando": min_quando,
            "pregoes_serie": len(serie), "data": serie[-1]["data"]}


def _apendices(site: dict, serie: list[dict], leia_tambem: list[dict],
               evitar_url: str | None) -> str:
    """Blocos determinISTICOS (fora do LLM, zero invencao): a conversao do
    dia com IOF e os links internos. E' o que da corpo de servico ao post."""
    venda = serie[-1]["venda"]
    iof = float((site.get("iof") or {}).get("cartao_credito", 3.5))
    linhas = "\n".join(
        f"| US$ {v:,.0f}".replace(",", ".")
        + f" | {brl(v * venda)} | {brl(v * venda * (1 + iof / 100))} |"
        for v in (100, 500, 1000))
    partes = [
        "\n\n## O dólar na prática, hoje\n\n"
        "| Valor | Pela PTAX | No cartão (com IOF de "
        f"{pct(iof)}) |\n|---|---|---|\n{linhas}\n\n"
        f"*Conversão pela PTAX de venda de {brl(venda, 4)}; casas de câmbio "
        "e bancos somam o próprio spread.*"]
    # Variedade no Leia tambem: 1 por tipo (guia evergreen > artigo do dia >
    # nota), senao saem tres notas gemeas da mesma cotacao.
    candidatos = [a for a in (leia_tambem or [])
                  if a.get("url_publicada") and a["url_publicada"] != evitar_url]
    uteis, tipos_vistos = [], set()
    for tipo in ("ancora", "calendario", "satelite", "reserva"):
        for a in candidatos:
            if (a.get("tipo") or "satelite") == tipo and tipo not in tipos_vistos:
                uteis.append(a)
                tipos_vistos.add(tipo)
                break
    urls_usadas = {a["url_publicada"] for a in uteis}
    for a in candidatos:      # completa ate 3 se faltou variedade
        if len(uteis) >= 3:
            break
        if a["url_publicada"] not in urls_usadas:
            uteis.append(a)
            urls_usadas.add(a["url_publicada"])
    uteis = uteis[:3]
    if uteis:
        partes.append("\n\n**Leia também**\n" + "\n".join(
            f"- [{a['titulo']}]({a['url_publicada']})" for a in uteis))
    partes.append("\n\n*Números apurados pela Doll a partir da PTAX do "
                  "Banco Central.*")
    return "".join(partes)


def _monta_llm(pauta: dict, serie: list[dict], url_ancora: str | None,
               site: dict, titulos_recentes: list[str] | None = None
               ) -> tuple[dict | None, str]:
    """Escreve o satelite com o gpt-5.6-luna (radar/llm.py). (None, motivo) se
    nao houver chave ou falhar — quem chama cai no template. Os guarda-corpos
    vao no prompt (gancho atribuido a fonte, corpo ancorado no dado, fecho
    com link ancora) e o texto passa pelo conferente (radar/confere_satelite.py):
    reprovado, o modelo reescreve UMA vez com a lista do que errou."""
    if not llm.tem_chave():
        return None, "sem chave de IA"
    n = _numeros(serie)
    item = pauta.get("itens") or {}
    veiculo = _veiculo_limpo(item)
    manchete = _manchete(item)
    fonte_url = item.get("url") or ""
    hoje = datetime.now(FUSO_SP).date()
    data_manchete = _data_manchete(item)
    hub = pauta.get("hub") or "cotacao"
    _, servico = ENQUADRE_HUB.get(hub, ENQUADRE_HUB["cotacao"])

    def _mov(v):
        return "subiu" if v > 0.005 else "caiu" if v < -0.005 else "ficou estavel"

    fatos = [f"PTAX de venda do DOLAR: {brl(n['venda'], 4)}"]
    if n["var_dia"] is not None:
        fatos.append(f"no pregao o dolar {_mov(n['var_dia'])} {pct(abs(n['var_dia']))}")
    if n["var_semana"] is not None:
        fatos.append(f"na semana (5 pregoes) {_mov(n['var_semana'])} "
                     f"{pct(abs(n['var_semana']))}")
    if n["var_mes"] is not None:
        fatos.append(f"nos ultimos 21 pregoes (cerca de um mes — NAO e' o mes "
                     f"do calendario: nao diga 'outubro', 'inicio do mes' etc.) "
                     f"{_mov(n['var_mes'])} "
                     f"{pct(abs(n['var_mes']))}")
    if n["var_janela"] is not None:
        fatos.append(f"nos ultimos {n['n']} pregoes oscilou entre "
                     f"{brl(n['menor'], 4)} e {brl(n['maior'], 4)} — a PTAX esta' "
                     f"{brl(n['maior'] - n['venda'], 4)} abaixo do topo e "
                     f"{brl(n['venda'] - n['menor'], 4)} acima do piso, ou seja, "
                     f"{_POSICAO_TEXTO[posicao(n['venda'], n['menor'], n['maior'])]}"
                     " da faixa")
    if n.get("seq", 0) >= 2:
        fatos.append(f"e' o {n['seq']}o pregao seguido de "
                     f"{'alta' if n['direcao'] > 0 else 'queda'}")
    if n.get("pregoes_serie", 0) >= 120:
        fatos.append(
            f"nos ultimos {n['pregoes_serie']} pregoes (~1 ano): maxima de "
            f"{brl(n['max_ano'], 4)} em {n['max_quando']:%d/%m/%Y} e minima "
            f"de {brl(n['min_ano'], 4)} em {n['min_quando']:%d/%m/%Y} — a PTAX "
            f"esta' {pct((1 - n['venda'] / n['max_ano']) * 100)} abaixo da maxima "
            f"e {pct((n['venda'] / n['min_ano'] - 1) * 100)} acima da minima, "
            + {"piso": "mais perto da minima do ano",
               "topo": "mais perto da maxima do ano",
               "meio": "no meio da faixa do ano"}[
                   posicao(n['venda'], n['min_ano'], n['max_ano'])])
    dado = "; ".join(fatos)
    # Categoria com dado proprio (Focus, Selic, moeda de viagem): o texto e'
    # sobre ELE, e a PTAX do dolar vira so' contexto. Sem a fonte, cai na PTAX.
    # recorte = quantos satelites desta categoria ja' sairam hoje (o fluxo de
    # satelites/ensaio informa em pauta["_recorte"]): o 2o do dia usa outro dado
    dc = (dado_da_categoria(hub, n, site, hoje, int(pauta.get("_recorte") or 0),
                            manchete)
          if hub != "cotacao" else None)
    if hub != "cotacao" and not dc:
        # Sem o dado da categoria NAO recai na PTAX do dolar: em 24/10/2026 o
        # 2o de indicadores saiu sobre a PTAX, repetindo o de cotacao do dia.
        return None, f"dado da categoria '{hub}' indisponivel (fonte do BC nao respondeu)"
    if dc:
        dado = "; ".join(dc["fatos"])

    sistema = (
        "Voce e' redator de um portal brasileiro de cambio (doll.com.br). "
        "Escreve NOTAS CURTAS de atualidade que puxam o leitor para as "
        "paginas-guia do site. Regras inegociaveis:\n"
        "- O fato da noticia de terceiro entra SEMPRE atribuido a fonte "
        "('segundo a X', 'a X noticiou') — nunca afirmado como apuracao "
        "propria. Voce NAO tem o texto da materia, so' a manchete: nao "
        "invente numero, data, causa ou detalhe que nao esteja nos dados "
        "fornecidos.\n"
        + ((f"- O ASSUNTO do texto e' {dc['tema']}. {dc['foco']} Use os "
            "numeros fornecidos (todos ja' calculados) e respeite a direcao "
            "exata de cada um. Quando uma moeda estrangeira sobe, o real "
            "perde valor (e vice-versa).\n") if dc else
           ("- O valor proprio do texto e' o DADO da base (PTAX e variacoes) — "
            "use TODOS os numeros fornecidos, tecendo o contexto: o dia, a "
            "semana, o mes, a sequencia e a posicao frente aos extremos do ano "
            "(ex.: a que distancia esta da maxima). Atencao: quando o DOLAR "
            "sobe, o real cai (e vice-versa) — respeite a direcao exata, nunca "
            "inverta quem subiu.\n")) +
        "- Vocabulario: a PTAX e' a taxa de referencia do Banco Central — "
        "NUNCA a chame de 'dolar comercial'. A maxima e a minima fornecidas "
        "sao do ultimo ano: diga 'maxima/minima do ano' ou 'dos ultimos 12 "
        "meses', NUNCA 'historica'.\n"
        "- Nada de analise propria: sem suporte, resistencia, barreira, "
        "rompimento, rotacao de posicoes, derivativos, hedge, previsao ou "
        "explicacao de causa que nao esteja na manchete. Descreva os numeros.\n"
        "- Se a fonte nao tiver nome, escreva 'segundo a imprensa' — nunca "
        "'o veiculo' nem placeholder.\n"
        "- Da materia voce so' tem o TITULO: nao descreva o conteudo, a "
        "analise, os argumentos ou o tema da reportagem alem do que o titulo "
        "diz.\n"
        "- 'Segundo a imprensa' / 'a X noticiou' vale SO' para o fato da "
        "manchete. A PTAX, as variacoes, a sequencia e os extremos sao dado "
        "NOSSO, do Banco Central: nunca os ponha na boca da imprensa, nem na "
        "mesma frase da atribuicao.\n"
        "- Para dar analise, use as comparacoes JA' CALCULADAS nos dados e diga "
        "o que isso significa para o leitor. Nao faca contas: todo numero "
        "do texto tem de estar nos dados.\n"
        "- Estruture em 3-4 paragrafos com UM subtitulo markdown (##) no "
        "meio; NADA de lista de topicos. O texto tem de usar os numeros "
        "fornecidos: texto generico, sem os dados, e' reprovado.\n"
        "- O UNICO link permitido e' o da pagina-guia indicada, exatamente como "
        "vem; nao invente outra URL.\n"
        "- Termine convidando a ler a pagina-guia, com o link em markdown.\n"
        "- Portugues do Brasil, tom jornalistico e direto, 250-350 palavras.\n"
        "Responda SO um JSON: {\"titulo\": \"...\", \"corpo_md\": \"...\"} — "
        "titulo ate 90 caracteres, corpo em markdown (sem repetir o titulo "
        "como H1).")
    prompt = (
        f"Hub da pauta: {hub}.\n"
        f"Gancho (manchete de terceiro): \"{manchete or 'dolar no noticiario'}\"\n"
        f"Fonte: {veiculo or 'a imprensa (sem nome do veiculo)'}"
        + (f" — link: {fonte_url}" if fonte_url else "") + "\n"
        + (f"A manchete foi publicada em: {_data_extenso(data_manchete)}"
           + (" (NAO e' hoje: nao diga que a noticia e' de hoje).\n"
              if data_manchete != hoje else ".\n")
           if data_manchete else
           "A data da manchete e' desconhecida: nao atribua a noticia a "
           "nenhum dia.\n") +
        (f"Dado proprio (Banco Central / IBGE, ja' conferido): {dado}.\n" if dc else
           f"Dado proprio (nossa base, PTAX do Banco Central): {dado}.\n") +
        f"HOJE e': {_data_extenso(hoje)}.\n"
        f"A cotacao e' do PREGAO de: {_data_extenso(n['data'])}.\n"
        "Se hoje e o pregao forem dias DIFERENTES (noite, fim de semana), "
        "deixe isso claro no texto (ex.: 'no fechamento de sexta-feira') e "
        "NUNCA chame o dia do pregao de hoje.\n"
        f"Pagina-guia para linkar no fecho: "
        + (f"[{servico}]({url_ancora})" if url_ancora
           else "(nenhuma disponivel — feche sem link)") + "\n\n"
        + (("\nEXEMPLOS DO ESTILO ESPERADO. Os numeros, datas e manchetes "
             "deles sao de OUTRO dia: nunca os copie, use so' os seus dados. "
             "Copie a atribuicao, o cuidado com os numeros e o tom — NAO copie "
             "frases nem o formato do titulo. Escolha um jeito proprio de abrir "
             "(pelo numero, pela manchete ou pelo que muda para quem compra) e "
             "use a 'posicao' dos dados exatamente como vem.\n\n"
             + _exemplos((dc or {}).get("exemplos") or hub) + "\n\n")
            if _exemplos((dc or {}).get("exemplos") or hub) else "")
        + (("Titulos recentes do site — o seu tem de ser DIFERENTE deles, na "
            "forma e nas palavras:\n"
            + "\n".join(f"- {t}" for t in (titulos_recentes or [])[:10]) + "\n\n")
           if titulos_recentes else "")
        + "Escreva a nota.")

    motivo = ""
    for tentativa in (1, 2):
        pedido = prompt if tentativa == 1 else (
            prompt + "\n\nSua versao anterior foi REPROVADA pelo conferente:\n"
            + motivo + "\nReescreva a nota inteira corrigindo isso.")
        saida = llm.gera(pedido, sistema=sistema, max_tokens=1800)
        if not saida:
            return None, "o modelo nao respondeu"
        bruto = re.search(r"\{.*\}", saida, re.S)
        try:
            # strict=False: quebra de linha crua no corpo (1 de 30 no ensaio
            # por categoria caiu no template so' por isso)
            d = json.loads(bruto.group(0), strict=False) if bruto else None
        except json.JSONDecodeError:
            d = None
        if not isinstance(d, dict):
            motivo = "- a resposta nao foi um JSON valido {\"titulo\", \"corpo_md\"}"
            continue
        titulo = _primeiro_do_mes(str(d.get("titulo") or "").strip()[:110])
        corpo = _primeiro_do_mes(str(d.get("corpo_md") or "").strip())
        if not titulo or len(corpo) < 500:
            # saida pobre/rasa
            motivo = "- o texto veio sem titulo ou curto demais (minimo 250 palavras)"
            continue
        problemas = confere(titulo, corpo, n, manchete, hoje, data_manchete,
                            titulos_recentes, extras=dc["extras"] if dc else None,
                            links_permitidos=[url_ancora, fonte_url])
        if not problemas:
            break
        motivo = "\n".join(f"- {p}" for p in problemas)
    else:
        return None, "reprovado 2x: " + motivo.replace("\n", " ")

    agora = datetime.now().astimezone().isoformat(timespec="seconds")
    jsonld = json.dumps({
        "@context": "https://schema.org", "@type": "NewsArticle",
        "headline": titulo, "datePublished": agora, "dateModified": agora,
        "inLanguage": site.get("idioma", "pt-BR"), "isAccessibleForFree": True,
        "publisher": {"@type": "NewsMediaOrganization", "name": site["entidade"]},
        "about": {"@type": "Thing", "name": dc["about"] if dc else "Cotação do dólar"},
    }, ensure_ascii=False, indent=2)
    markdown = f"# {titulo}\n\n{corpo}\n"
    resumo = corpo.split("\n\n")[0][:280]
    return {"titulo": titulo, "markdown": markdown, "resumo": resumo,
            "jsonld": jsonld, "por": "llm",
            "dado": ((dc.get("exemplos") or hub) if dc else "cotacao")
                    + (f" ({dc['tema'][:40]})" if dc else ""),
            "motivo": "aprovado na 1a" if tentativa == 1 else "aprovado na 2a"}, ""


def monta(pauta: dict, serie: list[dict], url_ancora: str | None,
          site: dict, leia_tambem: list[dict] | None = None) -> dict:
    """Satelite pelo modelo quando ha' um; senao, pelo template. Ambos
    respeitam os mesmos guarda-corpos (fonte atribuida, dado proprio, link)
    e ganham os apendices deterministicos: conversao do dia + Leia tambem.

    Com modelo configurado e falha (resposta vazia, reprovado 2x, dado da
    categoria indisponivel) NAO cai no template: devolve {"por": "falhou",
    "motivo": ...} e a pauta espera a proxima rodada. Em 23/10/2026 o exo
    devolveu respostas vazias e saíram 4 templates no dia, 2 com o mesmo
    titulo. Sem modelo nenhum (nuvem sem chave), o template continua."""
    titulos = [a["titulo"] for a in (leia_tambem or []) if a.get("titulo")]
    art, motivo = _monta_llm(pauta, serie, url_ancora, site, titulos)
    if not art and llm.tem_chave():
        return {"por": "falhou", "motivo": motivo}
    if not art:
        art = _monta_template(pauta, serie, url_ancora, site)
        art["por"], art["motivo"] = "template", motivo
    art["markdown"] = art["markdown"].rstrip() + _apendices(
        site, serie, leia_tambem or [], url_ancora)
    return art


def _monta_template(pauta: dict, serie: list[dict], url_ancora: str | None,
                    site: dict) -> dict:
    """Devolve {titulo, markdown, resumo, jsonld}. serie em ordem crescente."""
    venda = serie[-1]["venda"]
    anterior = serie[-2]["venda"] if len(serie) >= 2 else None
    var_dia = ((venda / anterior - 1) * 100) if anterior else None
    janela = [l["venda"] for l in serie]
    var_janela = ((venda / janela[0] - 1) * 100) if len(janela) >= 2 else None
    maior, menor = (max(janela), min(janela)) if janela else (venda, venda)
    d = serie[-1]["data"]
    data_extenso = f"{d.day} de {MESES[d.month - 1]} de {d.year}"

    hub = pauta.get("hub") or "cotacao"
    molde_titulo, servico = ENQUADRE_HUB.get(hub, ENQUADRE_HUB["cotacao"])

    # "nesta sexta-feira" so' quando o pregao E' hoje; de noite ou no fim de
    # semana o dado e' do fechamento anterior e o texto precisa dizer isso.
    mesmo_dia = d == datetime.now(FUSO_SP).date()
    quando = (f"nesta {DIAS[d.weekday()]}" if mesmo_dia
              else f"no fechamento de {DIAS[d.weekday()]}")
    titulo = molde_titulo.format(v=brl(venda, 4), quando=quando)[:110]

    item = pauta.get("itens") or {}
    veiculo = _veiculo_limpo(item)
    manchete = _manchete(item)
    fonte_url = item.get("url") or ""

    # 1. o gancho, CITADO e atribuido — nunca afirmado como nosso
    if manchete and fonte_url:
        atrib = (f"a {veiculo}" if veiculo else "a imprensa especializada")
        gancho = (f"O dólar voltou ao noticiário: {atrib} destacou a manchete "
                  f"“{manchete}” ([leia na fonte]({fonte_url})). A checagem do "
                  f"fato é da publicação de origem; aqui, o que trazemos é o "
                  f"número {quando.replace('nesta', 'desta')}.")
    else:
        gancho = "O dólar segue no centro das atenções do mercado."

    # 2. o dado PROPRIO — verificavel, da nossa base
    dado = (f"Na PTAX de venda, referência do Banco Central, a moeda está em "
            f"**{brl(venda, 4)}**")
    if var_dia is not None:
        dado += f" — {_rumo(var_dia)} de {pct(abs(var_dia))} ante o pregão anterior"
    dado += "."
    if var_janela is not None:
        dado += (f" Nos últimos {len(janela)} pregões, acumula "
                 f"{'alta' if var_janela > 0 else 'queda'} de "
                 f"{pct(abs(var_janela))}, entre {brl(menor, 4)} e {brl(maior, 4)}.")

    # 3. a ponte para o ancora — a finalidade do satelite
    if url_ancora:
        ponte = (f"👉 Antes de comprar, veja **[{servico}]({url_ancora})** — "
                 f"com tabela de conversão e o IOF de cada forma de levar dólar.")
    else:
        ponte = ""

    resumo = (f"O dólar aparece de novo no noticiário; na PTAX, a moeda está em "
              f"{brl(venda, 4)}"
              + (f", {_rumo(var_dia)} de {pct(abs(var_dia))} no dia" if var_dia is not None else "")
              + ".")

    markdown = f"""# {titulo}

{gancho}

{dado}

{ponte}

---

*Números apurados pela Doll a partir da PTAX de venda do Banco Central
({data_extenso}). A PTAX é a taxa de referência oficial; o preço ao consumidor
soma o spread da instituição e os tributos.*
"""

    agora = datetime.now().astimezone().isoformat(timespec="seconds")
    jsonld = json.dumps({
        "@context": "https://schema.org", "@type": "NewsArticle",
        "headline": titulo, "datePublished": agora, "dateModified": agora,
        "inLanguage": site.get("idioma", "pt-BR"), "isAccessibleForFree": True,
        "publisher": {"@type": "NewsMediaOrganization", "name": site["entidade"]},
        "about": {"@type": "Thing", "name": "Cotação do dólar"},
    }, ensure_ascii=False, indent=2)

    return {"titulo": titulo, "markdown": markdown, "resumo": resumo,
            "jsonld": jsonld}
