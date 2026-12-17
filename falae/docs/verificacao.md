# Falaê: como conferir a infraestrutura antes de abrir a coleta

Mantenha o piloto pausado e use apenas dados fictícios nos ensaios. As verificações abaixo não registram o robô, não publicam condições de participação e não disparam lembretes. A prova do MinIO grava e remove um único objeto aleatório de 64 bytes. Não execute essa prova se a política de retenção do destino impedir a remoção. Não compartilhe saídas brutas de `nginx -T`, `docker inspect`, `dokku config`, URLs do Telegram ou registros de requisições.

## Depois de reconstruir a imagem local

No host de desenvolvimento, na raiz do repositório:

```bash
set -euo pipefail
echo "-----> Reconstruindo e recriando os serviços de desenvolvimento"
docker compose build web
docker compose up -d --no-build --force-recreate web worker telegram-worker falae-worker scheduler mail-worker
echo "-----> Conferindo os processos"
docker compose ps
# Aguarde a conclusão de bin/release.sh antes de conferir o banco.
```

O serviço `web` executa `bin/release.sh` antes de iniciar o Gunicorn. O Compose inicia o serviço `scheduler`, que também atende o controle de tráfego. Não compartilhe esse Redis com outro ambiente. Se a imagem já estiver atualizada e faltar apenas o `scheduler`, [inicie somente o agendador](../../docs/agendamento-rq.md#desenvolvimento).

Dentro do container `web` de desenvolvimento, depois de dois despachos automáticos (a primeira execução fica para cinco minutos após a instalação da agenda):

```bash
set -euo pipefail
echo "-----> Conferindo Django, migrações e dependências"
python manage.py check
python manage.py showmigrations falae
python manage.py makemigrations --check --dry-run
python -c 'import qrcode; print("Gerador de QR Code disponível")'
command -v ffmpeg ffprobe redis-server
echo "-----> Conferindo o catálogo inicial"
python manage.py shell -c 'from falae.models import Pergunta; print("Perguntas iniciais:", Pergunta.objects.filter(numero_catalogo_inicial__isnull=False).count())'
echo "-----> Medindo um áudio de um minuto"
python manage.py verificar_falae audio
echo "-----> Conferindo gravação, privacidade e remoção no MinIO local"
python manage.py verificar_falae minio
echo "-----> Conferindo as três filas e dois ciclos do despacho"
python manage.py verificar_falae rq
# Compare a escala do Compose com os executores por fila no JSON.
```

Confirme que não há migrações pendentes e que há 80 perguntas em instalação nova. O esquema inicial é `0001_initial` e a carga de perguntas e do grupo é `0002_preparar_piloto`. A migração `0003_sugestao` registra as ideias pedidas pelo botão do Telegram. A `0004_eventos_sem_interacao` permite registrar atualizações sem usuário ou conversa e identificar as prévias de homologação. A `0005_alter_eventotelegram_eh_orientacao` atualiza a descrição das cotas de orientação no Admin, sem alterar as colunas nem o histórico. Uma cópia anterior à publicação pode usar os mesmos nomes de migrações com outro esquema. Compare os campos, as tabelas e as restrições antes da atualização. Nem `--prune` nem `--fake` convertem o esquema. Se houver dados a preservar, pare e prepare uma migração específica a partir daquela versão. Para um teste limpo, use outro banco.

A carga inicial não se repete a cada reinício. Somente se a cópia de desenvolvimento **já usa o esquema atual**, inclusive `numero_catalogo_inicial`, mas aplicou a carga antiga de `0002_preparar_piloto`, indique em `ultimo_numero` o último número da carga anterior (60 ou 30). Com 60, o bloco abaixo inclui apenas as perguntas de 61 a 80, sem sobrescrever edições nem reativar perguntas. Se um texto já estiver em uso, o número correspondente pode ficar de fora. Confira os números ausentes antes de prosseguir. Não reverta migrações nem apague o banco. Não use este bloco para restaurar perguntas que a equipe decidiu remover.

```bash
set -euo pipefail
echo "-----> Completando o catálogo local sem substituir perguntas"
python manage.py shell <<'PY'
from importlib import import_module
from django.conf import settings
from django.db import transaction
from falae.models import Pergunta

if settings.ENV_TYPE != "development":
    raise RuntimeError("Use somente em desenvolvimento.")
ultimo_numero = 60
textos = import_module("falae.migrations.0002_preparar_piloto").PERGUNTAS_INICIAIS
with transaction.atomic():
    Pergunta.objects.bulk_create(
        [
            Pergunta(numero_catalogo_inicial=numero, texto=texto)
            for numero, texto in enumerate(textos, 1) if numero > ultimo_numero
        ],
        ignore_conflicts=True,
    )
    existentes = Pergunta.objects.values_list("numero_catalogo_inicial", flat=True)
    print("Números ausentes:", sorted(set(range(1, 81)).difference(existentes)))
PY
# Confira os números ausentes antes de usar a cópia.
```

## No servidor Dokku

Use Bash. Ajuste os nomes uma vez. O exemplo segue `docs/deploy.md`, mas o nome do PostgreSQL em `scripts/db-dump.sh` é diferente. Confira os serviços reais antes de escolher os caminhos. Não crie nem reinicie serviços durante a conferência.

```bash
set -euo pipefail
export APP_NAME=brasil-io-prd
export S3_EXTERNO=https://data.brasil.io
export DB_NAME="pg_${APP_NAME}"
export REDIS_TASKS_NAME="redis_tasks_${APP_NAME}"
export REDIS_CACHE_NAME="redis_cache_${APP_NAME}"
export BACKUP_DIR=/storage/backup
rodar() { timeout 120 dokku run "$APP_NAME" python manage.py "$@"; }
echo "-----> Conferindo a aplicação e os processos sem imprimir as variáveis de ambiente"
timeout 15 dokku ps:report "$APP_NAME"
rodar check
rodar showmigrations falae
rodar shell -c 'from falae.models import Pergunta; print("Números ausentes:", sorted(set(range(1, 81)).difference(Pergunta.objects.values_list("numero_catalogo_inicial", flat=True))))'
# Continue no mesmo terminal.
```

Na primeira publicação, espere `Números ausentes: []` para as 80 perguntas. Em uma instalação existente, confira as alterações do catálogo com a equipe antes de incluir qualquer pergunta.

O comando `verificar_falae` devolve JSON e código diferente de zero quando a prova solicitada falha. `ok` vale **só para essa prova**. Não é uma autorização para abrir o piloto.

## 1. MinIO privado e remoção dos arquivos

```bash
echo "-----> Testando o bucket privado pelo endereço configurado e pela origem HTTPS"
rodar verificar_falae minio --externo "$S3_EXTERNO"
# Guarde o resultado da verificação. A chave sintética só é necessária se a remoção falhar.
```

- Exija `leitura_autenticada: true`, `removido: true` e HTTP 403 tanto em `leitura` quanto em `listagem` em cada item de `anonimo`. O primeiro endereço é o da aplicação, o segundo é `S3_EXTERNO`. Um 200, 302 ou 404 não comprova a proteção. Não torne um destino público para testar.
- O comando recusa um _bucket_ com política explícita, inclusive se for restritiva. Confira as permissões antes de mudar qualquer coisa. Se houver interrupção, confira somente a chave sintética impressa em _stderr_, inclusive suas versões. Nunca remova o prefixo inteiro.
- Se os endereços coincidirem, as duas consultas percorrem a mesma rota. Mesmo com endereços diferentes, a origem de rede é o container. Repita a [prova com dados sintéticos](armazenamento.md#prova-com-dados-sintéticos) em ambiente autorizado fora da rede da VM, sem credenciais no cliente anônimo. Confira também qualquer outro domínio, CDN ou caminho que sirva os arquivos. A política do MinIO não impede que um intermediário autentique uma requisição indevidamente.

## 2. Criptografia em repouso e recuperação

O comando anterior mostra o versionamento, o algoritmo padrão do MinIO ou o código de erro da consulta e o algoritmo informado no objeto. `null` ou `ServerSideEncryptionConfigurationNotFoundError` não comprovam criptografia. HTTPS não protege dados em disco. `ok: true` no teste do MinIO não altera esse diagnóstico.

No host de cada serviço, identifique os volumes reais. O filtro abaixo exibe só as montagens, não o ambiente dos containers. Inclua PostgreSQL, os dois Redis, MinIO e os volumes dos processos que manipulam temporários.

```bash
echo "-----> Localizando os serviços e volumes"
timeout 15 sudo docker ps --format '{{.Names}}' | grep -Ei 'postgres|redis|minio|silo|brasil-io'
read -r -p 'Nomes dos containers neste host, separados por espaço: ' -a SERVICOS
for servico in "${SERVICOS[@]}"; do
    echo "-----> Montagens de $servico"
    timeout 15 sudo docker inspect --format '{{range .Mounts}}{{println .Source "->" .Destination}}{{end}}' "$servico"
done
echo "-----> Conferindo os caminhos locais e as camadas de disco"
volumes=("/var/lib/dokku/services/postgres/$DB_NAME/data" \
    "/var/lib/dokku/services/redis/$REDIS_TASKS_NAME" \
    "/var/lib/dokku/services/redis/$REDIS_CACHE_NAME" "$BACKUP_DIR")
read -r -p 'Caminho local dos objetos no host do MinIO, ou ENTER se remoto: ' MINIO_DIR
if [[ -n $MINIO_DIR ]]; then volumes+=("$MINIO_DIR"); fi
for pasta in "${volumes[@]}"; do
    echo "-----> $pasta"
    if ! sudo test -d "$pasta"; then echo 'PENDENTE: localize a montagem correta.'; continue; fi
    sudo findmnt -T "$pasta" -o TARGET,SOURCE,FSTYPE
    sudo df -h "$pasta"
done
sudo lsblk -o NAME,TYPE,FSTYPE,SIZE,MOUNTPOINTS
# Confira separadamente discos e backups que estejam em outros servidores.
```

Para cada destino, associe a montagem a uma camada `crypt`/LUKS ativa ou à evidência de criptografia do provedor. Se o volume for gerenciado, confira no painel a identificação do disco, a proteção e a chave usada, sem exportar a chave. Não conclua que um disco está protegido só porque há outro volume `crypt` na máquina. Confira também os diretórios de dados do Docker, temporários do _worker_, WAL, AOF/RDB, réplicas, instantâneos e cópias externas. O Redis de _cache_ pode ter persistência desativada; confirme a configuração efetiva de cada instância.

O formato `pg_dump -Fc` usado em `scripts/db-dump.sh` não cifra a cópia. Confirme a proteção no destino e a separação das chaves. Faça uma restauração em ambiente isolado, com envios desligados e acesso restrito. Confira a recuperação do banco e de um arquivo sintético, reaplique as [exclusões posteriores à cópia](audio.md#exclusão-integral-dos-dados-do-falaê) e verifique a ausência dos objetos excluídos antes de liberar o ambiente. Registre data, responsável e resultado por serviço, não valores de chaves ou dados pessoais.

## 3. IP registrado no aceite

```bash
echo "-----> Conferindo os intermediários configurados"
sudo nginx -t
sudo nginx -T 2>&1 | grep -E '^[[:space:]]*(server_name |real_ip_header |real_ip_recursive |set_real_ip_from |proxy_set_header (X-Forwarded-For|CF-Connecting-IP) )'
rodar shell -c 'from django.conf import settings; print("Redes confiáveis configuradas:", len(settings.FALAE_PROXIES_CONFIAVEIS))'
# Não compartilhe o resultado bruto da configuração.
```

A aplicação espera que o último intermediário forneça um único `X-Forwarded-For` verificado. O modelo do Nginx usa `$remote_addr`; sem a restauração correta do endereço do cliente na borda, esse valor pode pertencer à Cloudflare. Não habilite uma rede inteira por conveniência. Em homologação com a mesma cadeia, siga [os testes do aceite](participacao.md#conferir-a-origem-do-aceite), com uma conta convidada nova por caso. Compare no Admin o IP salvo com a saída conhecida do navegador, em IPv4 e IPv6 quando disponíveis. Verifique também a recusa de dados inválidos ou forjados e a restrição de acesso direto à origem. Uma recusa para o visitante legítimo ou o registro de um intermediário impede a abertura.

## 4. Sigilo do _webhook_

Use uma instalação **isolada**, com segredo fictício, antes de registrar o endereço real. O [roteiro de sigilo](telegram.md#conferência-em-ambiente-isolado) inclui o bloco de requisições e a verificação dos registros. Não passe o segredo real na linha de comando, no histórico do terminal ou em mensagens de suporte.

Espere os quatro códigos 200, 400, 404 e 200, nessa ordem. Confira o caminho fixo no registro de acesso e zero ocorrências do marcador no Nginx, Gunicorn, fila de bloqueios, Sentry, registros da Cloudflare e demais coletores. Ausência de tráfego não conta como aprovação. Teste também uma falha do serviço intermediário na bancada. Depois de registrar o robô de teste, use `rodar configurar_robo_falae --conferir` e envie `/start` pelo Telegram. O comando consulta a configuração, mas só uma entrega real confirma a passagem pelo controle de tráfego.

## 5. RQ e agendador

Na [primeira publicação do Falaê](../../docs/deploy.md#primeira-publicação-do-falaê-em-um-brasilio-existente), com o robô sem credenciais, o roteiro de publicação espera cinco minutos após a subida dos novos processos. Depois consulta o diagnóstico a cada 30 segundos, por até mais cinco minutos, com limite de 30 segundos por consulta. Exige um agendador, dois executores na `default`, um na `telegram` e um na `falae`, além de dois ciclos novos nessa última fila, separados por 50 a 70 segundos. Ambos precisam confirmar o sucesso de `audio.recuperar` e `robo.recuperar`. Uma falha não desfaz a escala. Confira o estado efetivo no Dokku antes de intervir.

Execute após dois despachos automáticos da versão publicada. A primeira instalação agenda o início para cinco minutos depois, mas a migração de uma agenda existente preserva o horário. O comando só lê o Redis. Um ciclo manual de `agendar_falae --executar` não substitui um resultado do RQ.

```bash
echo "-----> Conferindo a escala dos processos do Dokku"
timeout 15 dokku ps:report "$APP_NAME"
echo "-----> Conferindo o agendador, as três filas e os dois últimos ciclos"
rodar verificar_falae rq
# Repita após dois minutos para conferir se houve novos despachos e consumo das filas.
```

- Exija `agendadores: 1`, `agendador: true` e `despacho_na_falae: true`. `proximo_despacho_s` deve estar entre -120 e 120. Se vier `null`, confira `bin/release.sh` e a [instalação da recorrência](../../docs/agendamento-rq.md#falaê). Se o horário avançar sem resultados novos, confira o `falae-worker`.
- Em `filas`, compare `workers` com a escala: `default` 2, `telegram` 1, `falae` 1. O comando falha com zero em qualquer fila, mas aceita um único executor na `default`. Ele conta registros com validade no Redis e sem marca de encerramento. Um registro pode sobreviver por algum tempo à queda do processo. Confira também a fila passada a `bin/worker.sh` e se `pendentes` diminui depois do teste. Essa contagem não inclui tarefas em execução.
- Em `ciclos`, confira os dois resultados mais recentes, do mais novo para o mais antigo. O primeiro deve ter entre -5 e 180 segundos em `ha_s`, o anterior no máximo 300. Compare `intervalo_s` com os 60 segundos previstos e os horários com o momento da publicação. O comando não exige um intervalo exato. Os resultados anteriores à mudança de formato não valem como ciclos saudáveis.
- Exija `ok: true` no diagnóstico, nos dois ciclos e nas operações habilitadas. `rq_ok: true` sozinho só confirma que a função terminou. `audio.recuperar` e `robo.recuperar` rodam sempre. Sem configuração do Telegram, `robo.recuperar` só limpa dados temporários vencidos e `lembrete.despachar` não roda. Se uma operação falhar, confira os alertas e `enfileiradas`: parte do lote pode já estar na fila. Não repita o lote inteiro.

Confirme o consumo da `default` pelas execuções do controle de tráfego. Em instalação isolada com conta de teste, envie uma voz e um comando durante a análise. O comando deve ser atendido pela `telegram`, sem aguardar o FFmpeg na `falae`. Confira a resposta à voz na `telegram` e a entrega de um [lembrete de teste](lembretes.md#despacho-e-recuperação). A aprovação do diagnóstico não comprova essas entregas.

## 6. CPU, memória, conexões e armazenamento

Compare [as medições de consumo e filas](../../docs/deploy.md#consumo-e-filas) antes e depois da troca, em repouso e com tarefas em execução. Confira a margem de conexões do PostgreSQL e do Redis de tarefas e o consumo de cada réplica, não só do processo Web.

```bash
echo "-----> Medindo a análise de áudio na VM"
rodar verificar_falae audio
echo "-----> Conferindo limites e consumo dos processos"
timeout 15 sudo docker stats --no-stream --format '{{.Name}} {{.CPUPerc}} {{.MemUsage}}'
free -h
df -h "$BACKUP_DIR"
# Compare o consumo em repouso com o consumo durante as contribuições de teste.
```

`audio` gera um minuto de sinal sintético em Ogg/Opus a 32 kbit/s, analisa com `ffprobe` e `volumedetect` e remove o temporário. `cpu_ms` mede o tempo de CPU dos subprocessos; `analise_ms`, o tempo decorrido, sem geração, transferência ou fila. `temporario_livre_bytes` é do container de execução, não do MinIO. `dokku run` usa a imagem da aplicação, mas pode ter limites diferentes dos _workers_. Confira a VM e o container `falae-worker` e repita a medição em condições normais de carga.

`bytes_10h` é uma projeção para o sinal sintético, não uma previsão do tamanho dos áudios enviados pelo Telegram. Para calibrar com contribuições autorizadas, use os dados agregados, sem nomes ou arquivos:

```bash
echo "-----> Projetando o espaço para dez horas com os arquivos disponíveis"
rodar shell -c 'from django.db.models import Sum; from falae.models import Audio; dados=Audio.objects.disponiveis().aggregate(ms=Sum("duracao_ms"), tamanho=Sum("tamanho_bytes")); print("Bytes para 10h:", round(dados["tamanho"]*36000000/dados["ms"]) if dados["ms"] else "sem amostras")'
# A projeção cobre uma cópia dos arquivos originais.
```

Some o espaço de versões, réplicas, cópias de segurança, dados do PostgreSQL e arquivos em processamento. Meça o pico de memória durante o teste com contribuições simultâneas. Confira que cada fila volta ao tamanho anterior, sem encerramentos por falta de memória. Use o [ensaio com gravações autorizadas](analise-audio.md#validação-pendente-com-vozes-autorizadas) para verificar fala baixa e silêncio com a versão instalada do FFmpeg.

## Uso dos índices após algumas semanas de coleta

Registre o início e o fim do período observado, o volume de contribuições e a última reinicialização das estatísticas. Compare a leitura de índices com o custo das escritas e o tamanho de cada tabela. No PostgreSQL da aplicação, execute em uma sessão sem transação aberta:

```sql
BEGIN READ ONLY;
SET LOCAL statement_timeout = '5s';
SELECT now() AS medido_em, stats_reset
FROM pg_stat_database WHERE datname = current_database();
SELECT t.relname, i.indexrelname, i.idx_scan, i.idx_tup_read, t.seq_scan,
       t.n_live_tup, t.n_tup_ins, t.n_tup_upd, t.n_tup_del,
       pg_size_pretty(pg_relation_size(i.indexrelid)) AS tamanho_indice,
       pg_size_pretty(pg_table_size(t.relid)) AS tamanho_tabela
FROM pg_stat_user_tables AS t
JOIN pg_stat_user_indexes AS i USING (relid)
WHERE starts_with(t.relname, 'falae_')
ORDER BY t.relname, i.indexrelname;
COMMIT;
```

Compare duas medições sem zerar contadores. Poucas leituras não justificam remover índices de unicidade ou os usados para recuperar tarefas raras. Confira os planos das consultas de leitura com `EXPLAIN (ANALYZE, BUFFERS)` em ambiente representativo, inclusive com filas vazias. Não execute operações de alteração ou exclusão com `ANALYZE` em produção.

## Registro da liberação

Para cada item acima, anote ambiente, data, responsável, resultado e evidência resumida. Marque como pendente toda etapa sem comprovação. Mantenha a coleta pausada até verificar os seis itens. Não inclua credenciais, IPs, nomes, conversas ou chaves de objetos no registro.
