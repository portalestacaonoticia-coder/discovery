# MAPA — Radar de pautas

Radar multi-site de noticias: coleta, deduplica, classifica e gera fila de
pautas com angulo e dado proprio. Python + Supabase + GitHub Actions.

```
radar/
├── config/sites.yaml       ← TODA a configuracao de negocio: sites, hubs, fontes,
│                             moldes de titulo e permissao de publicacao automatica.
│                             Site novo se adiciona aqui, sem tocar em codigo.
├── config/exemplos_satelite.md ← exemplos-modelo do satelite ("escreva assim"), mantidos na revisao dos posts
├── sql/schema.sql          ← tabelas Supabase (itens, pautas, fontes, execucoes) +
│                             bases proprias por site (eventos, cotacoes). RLS ligado.
├── radar/
│   ├── config.py           ← le sites.yaml e .env; `site_ativo` decide se o site roda
│   │                         NESTE ambiente (metas.ambiente, escolhido na tela
│   │                         Radar do conteudo.tihee, x RADAR_AMBIENTE)
│   ├── fontes.py           ← coletores: rss, google_news, sitemap_news.
│   │                         So' titulo/URL/data/resumo — nunca texto integral alheio.
│   ├── normaliza.py        ← titulo normalizado, URL canonica e hash de dedup.
│   │                         E' o que impede a mesma noticia virar 10 pautas.
│   ├── banco.py            ← UNICO ponto de acesso ao Supabase (+ modo seco) e
│   │                         as consultas das bases proprias.
│   ├── angulos.py          ← taxonomia de angulos: o gerador de variacoes do
│   │                         mesmo fato. 'exige_dado' marca quem precisa da base.
│   ├── classifica.py       ← relevancia + hub + montagem dos titulos sugeridos.
│   │                         Usa o gpt-5.6-luna (llm.py) se houver chave; senao, palavra-chave.
│   ├── pontua.py           ← pontuacao de pautas (News/Discover): dado proprio >
│   │                         frescor > angulo. Pesos vem de metas.criterios.
│   ├── selecao.py          ← selecao automatica do dia: dentro da meta, aprova
│   │                         sozinho as melhores (uma por fato, acima do piso) e
│   │                         agenda: quente sai ja, fixa se espalha pela janela
│   │                         editorial. Roda no fim de cada ciclo do principal.
│   ├── ptax.py             ← cliente da API PTAX do Banco Central (fonte primaria
│   │                         do doll). Trata dia sem cotacao e o formato ambiguo
│   │                         de data da Olinda.
│   ├── gerador_dolar.py    ← monta o artigo diario de cotacao a partir da serie.
│   │                         NAO explica causa: so' escreve o que e' derivavel do dado.
│   ├── gerador_ancora.py   ← guias de servico evergreen (textos ANCORA do doll):
│   │                         "quanto custa comprar dolar", "dolar para viagem".
│   │                         Template determinístico, ancorado na base + IOF.
│   ├── ancoras.py          ← entrypoint que gera e publica os textos ancora
│   │                         (idempotente: referencia fixa por guia, atualiza a
│   │                         mesma pagina). `python -m radar.ancoras`
│   ├── llm.py              ← ponte unica com a OpenAI (gpt-5.6-luna): classificacao,
│   │                         artigos e busca nas fontes oficiais. Melhoria, nunca
│   │                         dependencia: sem chave devolve None (fallback).
│   │                         Erro da API vai para o log e para o resumo em
│   │                         `execucoes` (resumo_falhas), nunca e' engolido.
│   │                         gera_com_busca(): texto + citacoes, com a busca
│   │                         da API restrita aos dominios das fontes do hub.
│   │                         MODO LOCAL (LLM_LOCAL_URL): o texto sai do exo
│   │                         nos Macs, custo zero; a busca vira busca_local.
│   ├── busca_local.py      ← busca do modo local: SearXNG + leitura das paginas
│   │                         dos dominios permitidos. A citacao leva o texto
│   │                         lido, e pesquisa._valor_lido confere o numero.
│   ├── pautas_planejadas.py ← carrega um PLANO de pautas (JSON) na fila do motor:
│   │                         cada pauta entra em `ideias` ja' 'marcada', com os
│   │                         fatos apurados em detalhes.fatos. E' o esquema do
│   │                         7d: o planejamento vem pronto, o modelo local escreve.
│   ├── cluster.py          ← agente do cluster (tela Qwen do conteudo.tihee): publica
│   │                         o estado do exo em cluster_estado, executa os
│   │                         cluster_comandos e diz quais blogs a rodada roda
│   │                         (cluster_apps: prioridade, pautas por rodada, pausa)
│   ├── uso.py              ← uso do Qwen: le o log do exo (~/.exo/exo_log) e diz % de tempo
│   │                         ocupado, por quem (APPS), espera, disputa e recargas; de hora em
│   │                         hora avisa no celular (NTFY_URL ou DISCORD_WEBHOOK). So' le o log.
│   ├── vigia.py            ← vigia do exo: de minuto em minuto ve se o Qwen parou de gerar
│   │                         (log do exo + /state) e reinicia o EXO do Mac; mac/ligar_vigia.sh
│   ├── ensaio_local.py     ← reescreve pautas ja' publicadas com o modelo local
│   │                         e poe ao lado do que esta' no ar (saida/ensaio/).
│   ├── gerador_satelite.py ← artigo-satelite: escrito pelo gpt-5.6-luna quando ha chave
│   │                         (titulos unicos, fato atribuido a fonte, dado proprio,
│   │                         link ancora); template como fallback.
│   ├── confere_satelite.py ← confere por codigo o satelite do modelo (valores, direcao, datas, estilo); reprovado, reescreve 1x
│   ├── satelites.py         ← entrypoint dos satelites: pautas com dado proprio,
│   │                         no maximo 1 por hub/dia, respeitando horario_sugerido.
│   │                         Roda no cron do radar (30min, todos os dias).
│   ├── rascunhos.py         ← guia escrito e nunca publicado (WP recusou no dia)
│   │                         vai para o WP como RASCUNHO, sem chamar o gpt-5.6-luna.
│   │                         Manual: `python -m radar.rascunhos` / workflow.
│   ├── reserva.py           ← PISO de publicacao (regra: sempre sai post). Depois
│   │                         das 17h SP, dia zerado = publica a nota-reserva
│   │                         (100% da base). Config: sites.yaml publicacao.piso.
│   ├── dolar_diario.py     ← entrypoint da pauta de calendario do dolar:
│   │                         coleta -> base -> portoes -> artigo -> saida/ + banco
│   ├── configurar_wp.py    ← configuracao inicial de um WP novo (titulo, fuso,
│   │                         limpeza dos exemplos, plugins). Uma vez por site.
│   ├── publicador_wp.py    ← publica no WordPress pela REST API (senha de
│   │                         aplicativo). Idempotente: reroda = atualiza o post.
│   ├── alerta.py           ← webhook do Discord (silencioso se nao configurado)
│   └── principal.py        ← orquestra tudo; e' o entrypoint (`python -m radar.principal`)
├── radar-web/              ← so o RELOGIO dos crons da Vercel (tick-*.ts) + redirect
│                             de radar.tihee.com.br. As telas Radar e Discovery
│                             migraram para o conteudo.tihee em 10/09/2026 (repo
│                             conteudotihee). Ver radar-web/MAPA.md.
├── testar_local.py         ← teste offline do radar, com noticias simuladas
├── testar_dolar.py         ← teste offline do gerador de cotacao, com serie simulada
├── testar_selecao.py       ← teste offline da selecao automatica de pautas
├── testar_conferente.py    ← teste offline do conferente do satelite (erros reais do ensaio de 19/10)
├── testar_planejadas.py   ← teste offline das pautas planejadas (carga + fatos na pesquisa)
├── testar_cluster.py      ← teste offline do agente do cluster
├── testar_uso.py          ← teste offline do uso do Qwen (log do exo simulado)
├── testar_vigia.py        ← teste offline do vigia do exo (log simulado)
├── testar_llm_local.py     ← teste offline do modo local (exo + SearXNG simulados)
├── mac/                    ← kit dos Macs: instalar.sh, rodar_doll.sh (a rodada de
│                             todos os blogs do cluster), ligar_agente.sh (agente
│                             da tela Qwen), launchd, SearXNG. Ver mac/LEIA-ME.md.
├── wordpress/
│   ├── radar-jsonld.php    ← mu-plugin: imprime o JSON-LD no <head> e ajusta
│   │                         max-snippet/max-image-preview
│   └── radar-painel.php    ← plugin: painel de acompanhamento DENTRO do wp-admin
│                             (menu Radar). Le o Supabase via PostgREST; chave fica
│                             na configuracao do plugin ou em constantes do wp-config.
│                             Um upload por site; cada site ve os proprios dados.
├── saida/                  ← artigos gerados (.md + .jsonld), prontos para o CMS
└── .github/workflows/
    ├── rascunhos.yml       ← manual: guias antigos para o WP como rascunho
    ├── radar.yml           ← rodada do radar, de 30 em 30 min. Sem schedule
    │                         proprio: quem dispara e' o cron da Vercel (radar-web)
    ├── configurar-wp.yml   ← manual: braco remoto do configurar_wp
    └── dolar.yml           ← cron do artigo de cotacao, dias uteis 14h10 (Brasilia)
```

## Onde mexer

- **Adicionar site** → `config/sites.yaml`
- **Pautas planejadas (7d)** → plano em JSON + `python -m radar.pautas_planejadas plano.json --site 7d`
- **Novo tipo de fonte** → `radar/fontes.py` (funcao `coleta`)
- **Novo angulo de pauta** → `radar/angulos.py`
- **Nova base propria** → tabela em `sql/schema.sql` + consulta em `radar/banco.py`
  + ramo em `principal.dado_proprio`
- **Publicacao no CMS** → ainda nao existe. Entra como `radar/publicador.py`,
  lendo `pautas` com status `aprovada`.
- **Painel** → `painel/src/features/<area>` para uma secao nova;
  `painel/src/lib/consultas.js` para uma leitura nova do banco.
