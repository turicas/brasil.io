# Duração e silêncio no Falaê

A triagem mede o pico da gravação inteira. Não detecta fala: um ruído isolado pode passar. O limiar conservador evita descartar gravações de quem fala baixo ou faz pausas longas.

## Reproduzir na imagem do projeto

Na raiz do repositório, no host com Docker Compose:

```bash
docker compose build worker
docker compose run --rm --no-deps worker python -m falae.audio.analise sinteticos
docker compose run --rm --no-deps -e PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 worker \
  python -m pytest -c /dev/null -p no:cacheprovider --noconftest -q falae/tests/test_analise.py
```

Dentro do container, em `/app`, com `ffmpeg` e `ffprobe` no `PATH`:

```bash
python -m falae.audio.analise sinteticos
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -c /dev/null -p no:cacheprovider --noconftest -q falae/tests/test_analise.py
```

O comando gera os sinais em CPU, em uma pasta temporária, e apaga a pasta ao terminar. Não precisa do Django, de banco nem de acesso à Internet. O JSON traz contagens e intervalos `[mínimo, máximo]` por grupo. `tempo_ms` inclui a abertura dos processos e a análise, não a geração. Arquivos inválidos entram no tempo, mas não na duração nem no pico.

## Medições com sinais sintéticos

Uma execução local no container de desenvolvimento Debian 13, com os binários estáticos FFmpeg e ffprobe `n8.0.1-48-g0592be14ff-20260116`. Não é uma medição da imagem reconstruída com o pacote Debian nem uma estimativa de desempenho da VM de produção. Cada linha reúne duas codificações do mesmo sinal mono a 48 kHz (WAV/PCM de 16 bits e Ogg/Opus), exceto a última, com um único arquivo inválido.

| Sinal | Duração (ms) | Pico (dBFS) | Análise (ms) | Resultado |
| --- | ---: | ---: | ---: | --- |
| Tom abaixo do mínimo | 29.999 | -18,1 a -17,9 | 40,42 a 41,38 | Recusa |
| Tom no mínimo | 30.000 | -18,1 a -17,9 | 42,95 a 43,83 | Aceite |
| Tom no máximo | 180.000 | -18,1 a -17,9 | 45,40 a 142,14 | Aceite |
| Tom acima do máximo | 180.001 | -18,1 a -17,9 | 47,78 a 136,09 | Recusa |
| Silêncio digital | 30.000 | -91,0 | 36,53 a 41,58 | Recusa |
| Tom baixo | 30.000 | -84,3 | 41,42 a 43,72 | Aceite |
| Tom no menor nível não nulo | 30.000 | -90,3 | 43,91 a 45,22 | Aceite |
| Pausa de 29,8 s antes do tom | 30.000 | -18,1 a -17,9 | 32,72 a 42,82 | Aceite |
| Ruído branco | 30.000 | -59,9 a -52,5 | 45,08 a 49,96 | Aceite |
| Tom com ruído branco | 30.000 | -19,0 a -15,2 | 41,92 a 45,26 | Aceite |
| Dados corrompidos | Sem medida | Sem medida | 9,27 | Inválido |

Das 14 entradas sintéticas que deveriam passar, nenhuma foi recusada. As outras sete não passaram. Não houve medição com vozes humanas.

## Regras provisórias e integração

- Duração: nos Ogg/Opus gerados, o `ffprobe` informou 30,0065 s e 180,0065 s. O primeiro pacote manda descartar 312 amostras a 48 kHz, ou 6,5 ms. A análise desconta o `skip_samples` do arquivo, não uma margem fixa. Arredonda para o milissegundo mais próximo e aceita de 30.000 a 180.000 ms, inclusive. Não arredonda para segundos inteiros.
- Silêncio: o filtro [`volumedetect`](https://ffmpeg.org/ffmpeg-filters.html#volumedetect) trabalha com amostras de 16 bits. Um corte em -90 dBFS descartaria também o sinal de -90,3 dBFS. A regra provisória recusa apenas picos abaixo de -90,5 dBFS, entre esse sinal e o silêncio observado.
- Integridade: o FFmpeg conseguiu ler um Ogg truncado ignorando a última página. A análise confere o marcador de fim e o tamanho da última página e trata erro de CRC como corrupção mesmo quando o processo sai com código zero. Isso não substitui conferir tamanho e conclusão da transferência.

No processamento assíncrono, `falae.audio.analise.analisar(caminho: Path)` lê a primeira faixa de áudio local e devolve `Analise(duracao_ms: int, pico_db: float, motivo: str)`. `motivo` é vazio no aceite ou contém uma orientação para o participante. A função não modifica nem apaga o original. A triagem da mensagem `voice` e a remoção do arquivo temporário cabem ao chamador.

Mídia inválida, incompleta ou sem áudio gera `MidiaInvalida`, uma subclasse de `ValueError`. Os processos têm limite individual de 30 s. Falhas de infraestrutura, inclusive binário ausente, tempo excedido ou saída inesperada do filtro, devem interromper o processamento para nova tentativa ou investigação. Não traduzir essas falhas como silêncio nem expor a saída dos processos ao participante ou nos registros.

## Validação pendente com vozes autorizadas

Use mensagens de voz originais do Telegram, com autorização específica para o teste. Não recodifique. Fora do repositório, separe os arquivos em pastas por condição e resultado esperado, sem nomes de pessoas. Classifique antes de executar o teste, com escuta autorizada e uma referência independente para a duração. Separe casos de 30 s e 180 s, imediatamente dentro e fora das bordas, fala baixa, pausas longas, fala em ambiente ruidoso e microfone aberto só com ruído de fundo. Este último mede ruído que passa sem fala; não equivale a silêncio digital.

Exemplo no host, com as pastas `fala-baixa` e `abaixo-de-30s` já preenchidas:

```bash
amostras="$HOME/falae-amostras"
medir() {
  docker compose run --rm --no-deps -v "$amostras:/amostras:ro" worker \
    python -m falae.audio.analise amostras "/amostras/$1" "$2"
}
medir fala-baixa aceitar
medir abaixo-de-30s recusar
```

O comando lê todos os arquivos da pasta, sem entrar em subpastas. `aceitar` conta recusas e arquivos inválidos como `recusas_indevidas`; `recusar` conta os que passaram como `aceites_indevidos`. Falhas de infraestrutura interrompem o lote sem publicar um resumo parcial. Guarde apenas os agregados por condição, sem identificar participantes. Não versione áudios, nomes de arquivos ou dados individuais. Remova as cópias locais após a medição. Antes de fixar as regras do piloto, confira a duração nas bordas e investigue qualquer recusa de fala baixa.
