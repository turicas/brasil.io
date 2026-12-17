# Deploy do projeto

O deployment do projeto é realizado utilizando o [Dokku](https://dokku.com/), que facilita a gestão de containers
Docker e outros serviços, como bancos de dados, servidores de cache etc. (é um *platform-as-a-service* software livre).


## Configurações iniciais do servidor

Para a segurança do servidor, é importante que você:

- Utilize apenas chaves SSH para login (copie suas chaves usando o comando `ssh-copy-id` ou coloque-as em
  `/root/.ssh/authorized_keys`)
- Remova a opção de login via SSH usando senha (altere a configuração editando o arquivo `/etc/ssh/ssh_config` e depois
  execude `service ssh restart`)
- Se possível, crie um outro usuário que possua acesso via `sudo` e desabilite o login do usuário root via SSH (edite o
  arquivo `/etc/ssh/ssh_config`)


## Instalação de pacotes básicos de sistema

```shell
apt update && apt upgrade -y && apt install -y wget
apt install -y $(wget -O - https://raw.githubusercontent.com/turicas/dotfiles/main/server-apt-packages.txt)
apt clean
```


## Instalação do Docker

Caso a versão do Debian seja mais nova que bookworm, verifique mudanças nos comandos abaixo [na documentação do
Docker](https://docs.docker.com/engine/install/debian/).

```shell
for pkg in docker.io docker-doc docker-compose podman-docker containerd runc; do apt remove $pkg; done
apt update
apt install -y ca-certificates curl
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
echo \
  "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian \
  $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | \
  tee /etc/apt/sources.list.d/docker.list > /dev/null
apt update
apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

# Para testar:
docker run --rm hello-world
```

## Instalação e configuração do Dokku

Caso a versão do Debian seja mais nova que bookworm, verifique mudanças nos comandos abaixo [na documentação do
Dokku](https://dokku.com/docs/getting-started/install/debian/).

```shell
wget -qO- https://packagecloud.io/dokku/dokku/gpgkey | tee /etc/apt/trusted.gpg.d/dokku.asc
# programmatically determine distro and codename
DISTRO="$(awk -F= '$1=="ID" { print tolower($2) ;}' /etc/os-release)"
OS_ID="$(awk -F= '$1=="VERSION_CODENAME" { print tolower($2) ;}' /etc/os-release)"
echo "deb https://packagecloud.io/dokku/dokku/${DISTRO}/ ${OS_ID} main" | tee /etc/apt/sources.list.d/dokku.list
apt update
apt install -y dokku
# Responda nas perguntas que quer habilitar vhost
apt clean
dokku plugin:install-dependencies --core

# Dokku plugins
dokku plugin:install https://github.com/dokku/dokku-letsencrypt.git
dokku plugin:install https://github.com/dokku/dokku-maintenance.git
dokku plugin:install https://github.com/dokku/dokku-postgres.git

dokku plugin:install https://github.com/dokku/dokku-redis.git

# Dokku configs
dokku config:set --global DOKKU_RM_CONTAINER=1  # don't keep `run` containers around
dokku letsencrypt:cron-job --add
```

Caso você não tenha colocado sua chave SSH do Dokku durante a execução do comando `apt install dokku`, você precisa
adicioná-la com o seguinte comando:

```shell
dokku ssh-keys:add admin path/to/pub_key
```

> Nota: o arquivo deve ter apenas uma chave SSH (caso o arquivo fornecido na interface de configuração tenha mais de
> uma chave, a configuração precisará ser feita manualmente, com o comando acima).

Dessa forma, o usuário que possuir essa chave poderá fazer deployments via git nesse servidor.

> **Importante:** após a instalação do Dokku, caso não tenha respondido às perguntas durante a instalação, será
> necessário acessar a interface Web temporária para finalizar configuração (entre em `http://ip-do-servidor/` em seu
> navegador).

Ao finalizar a instalação do Dokku e acessar `http://ip-do-servidor/` você deverá ver a mensagem "Welcome to nginx!".


## Instalação da aplicação

Antes de criar a aplicação no Dokku será necessário configurar algumas variáveis no shell, para que elas sejam
adicionadas às variáveis de ambiente do app (assim, o Dokku irá sempre carregá-las toda vez que o app for iniciado e
não precisaremos armazenar senhas em arquivos no repositório).

> Nota: recomenda-se o uso do `byobu`, que permite abrir vários terminais dentro do servidor e persiste os shells
> abertos mesmo que sua conexão SSH com o servidor caia.


```shell
# Provavelmente você precisará trocar apenas essas primeiras:
export APP_NAME="brasil-io-prd"
export APP_DOMAINS="brasil.io,www.brasil.io,api.brasil.io"
export AWS_S3_DATASETS_BUCKET_NAME="dataset"
export AWS_STORAGE_BUCKET_NAME="main"
export BRASILIO_API_HOST="api.brasil.io"
export SESSION_COOKIE_DOMAIN=".brasil.io"
export SENTRY_DSN="..."  # URL de acesso ao Sentry, para reporte de erros
export ADMINS="App Admin|admin@myapp.example.com"
export DEFAULT_FROM_EMAIL="noreply@myapp.example.com"
export EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend"
export DEFAULT_FROM_EMAIL="noreply@myapp.example.com"
export EMAIL_HOST="..."
export EMAIL_HOST_PASSWORD="..."
export EMAIL_HOST_USER="..."
export EMAIL_PORT="..."
export EMAIL_USE_SSL="..."
export EMAIL_USE_TLS="..."
export EMAIL_TIMEOUT="15"
export ENV_TYPE="production" # Or 'staging'
export LETSENCRYPT_EMAIL="$(echo $ADMINS | sed 's/^[^|]*|\([^,]*\).*$/\1/')"
export ALLOWED_HOSTS="$APP_DOMAINS"
export CSRF_TRUSTED_ORIGINS="$(echo https://$APP_DOMAINS | sed 's/,/,https:\/\//g')"
export DATA_DIR="/data"
export DEBUG="false"
export DB_NAME="pg_${APP_NAME}"
export REDIS_CACHE_NAME="redis_cache_${APP_NAME}"
export REDIS_TASKS_NAME="redis_tasks_${APP_NAME}"
export SECRET_KEY=$(openssl rand -base64 64 | tr -d ' \n')
export STORAGE_PATH="/var/lib/dokku/data/storage/$APP_NAME"
```

Depois que as variáveis foram definidas, podemos criar o app, os serviços de banco de dados e fazer as configurações
iniciais:

```shell
dokku apps:create $APP_NAME
dokku domains:set $APP_NAME $(echo $APP_DOMAINS | tr ',' ' ')
dokku nginx:set $APP_NAME client-max-body-size 50m

# Provisionando um volume (será útil para transportar dados do container para a
# máquina host, em tarefas de manutenção)
mkdir -p "$STORAGE_PATH"
chown -R 1000:1000 "$STORAGE_PATH"  # `django` user inside container have UID=GID=1000
dokku storage:mount $APP_NAME "$STORAGE_PATH:$DATA_DIR"

# Provisionando serviços de banco de dados
dokku postgres:create $DB_NAME -i postgres -I 17.6-trixie --shm-size 8g
dokku postgres:stop $DB_NAME
# Cópia de arquivo local para o servidor remoto:
scp docker/conf/db/postgresql.prd.conf root@<servidor>:/var/lib/dokku/services/postgres/$DB_NAME/data/postgresql.conf
dokku postgres:start $DB_NAME
dokku postgres:link $DB_NAME $APP_NAME

# Redis em duas instâncias com políticas opostas (a aplicação lê `REDIS_CACHE_URL` e `REDIS_TASKS_URL`;
# `REDIS_URL` não é usada):
# - cache (cachalot, cache de página anônima, ratelimit): descartável. Teto de memória com despejo LRU e sem
#   persistência em disco. Ajuste `maxmemory` à RAM do servidor (atualmente em 8GB).
# - tarefas (fila RQ, agenda do scheduler, lista de requisições bloqueadas): nunca pode perder dado. Sem
#   despejo e com AOF (perda máxima de 1s). O volume de escrita é baixo, então o custo de disco é irrisório.
dokku redis:create $REDIS_CACHE_NAME -i redis -I 6.2-alpine
cat >> "/var/lib/dokku/services/redis/${REDIS_CACHE_NAME}/config/redis.conf" << 'EOF'
maxmemory 8gb
maxmemory-policy allkeys-lru
save ""
appendonly no
EOF
dokku redis:restart $REDIS_CACHE_NAME
dokku redis:link $REDIS_CACHE_NAME $APP_NAME --alias REDIS_CACHE

dokku redis:create $REDIS_TASKS_NAME -i redis -I 6.2-alpine
cat >> "/var/lib/dokku/services/redis/${REDIS_TASKS_NAME}/config/redis.conf" << 'EOF'
maxmemory 0
maxmemory-policy noeviction
appendonly yes
EOF
dokku redis:restart $REDIS_TASKS_NAME
dokku redis:link $REDIS_TASKS_NAME $APP_NAME --alias REDIS_TASKS

dokku config:set --no-restart $APP_NAME ADMINS="$ADMINS"
dokku config:set --no-restart $APP_NAME ALLOWED_HOSTS="$ALLOWED_HOSTS"
dokku config:set --no-restart $APP_NAME CSRF_TRUSTED_ORIGINS="$CSRF_TRUSTED_ORIGINS"
dokku config:set --no-restart $APP_NAME DATA_DIR="$DATA_DIR"
dokku config:set --no-restart $APP_NAME DEBUG="$DEBUG"
dokku config:set --no-restart $APP_NAME DEFAULT_FROM_EMAIL="$DEFAULT_FROM_EMAIL"
dokku config:set --no-restart $APP_NAME EMAIL_BACKEND="$EMAIL_BACKEND"
dokku config:set --no-restart $APP_NAME EMAIL_HOST="$EMAIL_HOST"
dokku config:set --no-restart $APP_NAME EMAIL_HOST_PASSWORD="$EMAIL_HOST_PASSWORD"
dokku config:set --no-restart $APP_NAME EMAIL_HOST_USER="$EMAIL_HOST_USER"
dokku config:set --no-restart $APP_NAME EMAIL_PORT="$EMAIL_PORT"
dokku config:set --no-restart $APP_NAME EMAIL_USE_SSL="$EMAIL_USE_SSL"
dokku config:set --no-restart $APP_NAME EMAIL_USE_TLS="$EMAIL_USE_TLS"
dokku config:set --no-restart $APP_NAME EMAIL_TIMEOUT="$EMAIL_TIMEOUT"
dokku config:set --no-restart $APP_NAME ENV_TYPE="$ENV_TYPE"
dokku config:set --no-restart $APP_NAME SECRET_KEY="$SECRET_KEY"
dokku config:set --no-restart $APP_NAME SENTRY_DSN="$SENTRY_DSN"
dokku checks:disable $APP_NAME
```

Algumas outras variáveis de ambiente podem ser necessárias para o funcionamento correto da aplicação:

```shell
dokku config:set --no-restart $APP_NAME ACCOUNT_ACTIVATION_DAYS="7"
dokku config:set --no-restart $APP_NAME API_ABUSIVE_USER_THRESHOLD="50"
dokku config:set --no-restart $APP_NAME API_ABUSIVE_USER_WINDOW_HOURS="24"
dokku config:set --no-restart $APP_NAME API_KEYS_BLOGPOST_URL="https://blog.brasil.io/2020/10/31/nossa-api-sera-obrigatoriamente-autenticada/"
dokku config:set --no-restart $APP_NAME API_MAX_PAGINATION_RECORDS="1000000"
dokku config:set --no-restart $APP_NAME APP_HOST="brasil.io"
dokku config:set --no-restart $APP_NAME AWS_AUTO_CREATE_BUCKET="False"
dokku config:set --no-restart $APP_NAME AWS_BUCKET_ACL="private"
dokku config:set --no-restart $APP_NAME AWS_DEFAULT_ACL="private"
dokku config:set --no-restart $APP_NAME AWS_IS_GZIPPED="False"
dokku config:set --no-restart $APP_NAME AWS_S3_ACCESS_KEY_ID="..."
dokku config:set --no-restart $APP_NAME AWS_S3_CUSTOM_DOMAIN="data.brasil.io/${AWS_STORAGE_BUCKET_NAME}"
dokku config:set --no-restart $APP_NAME AWS_S3_DATASETS_BUCKET_NAME="$AWS_S3_DATASETS_BUCKET_NAME"
dokku config:set --no-restart $APP_NAME AWS_S3_DATASET_DOWNLOAD_CHUNK_SIZE="8388608"
dokku config:set --no-restart $APP_NAME AWS_S3_DATASET_SHA512SUMS_FILENAME="SHA512SUMS"
dokku config:set --no-restart $APP_NAME AWS_S3_DATASET_TABLES_FILES_LIST_FILENAME="_meta/list.html"
dokku config:set --no-restart $APP_NAME AWS_S3_ENDPOINT_URL="https://data.brasil.io/"
dokku config:set --no-restart $APP_NAME AWS_S3_SECRET_ACCESS_KEY="..."
dokku config:set --no-restart $APP_NAME AWS_S3_URL_PROTOCOL="https:"
dokku config:set --no-restart $APP_NAME AWS_STORAGE_BUCKET_NAME="$AWS_STORAGE_BUCKET_NAME"
dokku config:set --no-restart $APP_NAME BLOCKED_AGENTS="Wget,curl,python-requests,Python-urllib"
dokku config:set --no-restart $APP_NAME BRASILIO_API_HOST="$BRASILIO_API_HOST"
dokku config:set --no-restart $APP_NAME CACHE_BACKEND="django_redis.cache.RedisCache"
dokku config:set --no-restart $APP_NAME CACHE_CLIENT_CLASS="django_redis.client.DefaultClient"
dokku config:set --no-restart $APP_NAME CACHE_ENABLED="True"
dokku config:set --no-restart $APP_NAME CACHE_KEY_PREFIX="datacache"
dokku config:set --no-restart $APP_NAME CLOUDFLARE_ACCOUNT_NAME="account name"
dokku config:set --no-restart $APP_NAME CLOUDFLARE_AUTH_EMAIL="..."
dokku config:set --no-restart $APP_NAME CLOUDFLARE_AUTH_KEY="..."
dokku config:set --no-restart $APP_NAME CLOUDFLARE_BLOCKED_IPS_RULE="blocked_ips_rule"
dokku config:set --no-restart $APP_NAME CSV_EXPORT_MAX_ROWS="10000"
dokku config:set --no-restart $APP_NAME DATABASE_CONN_MAX_AGE="3600"
dokku config:set --no-restart $APP_NAME DATABASE_STATEMENT_TIMEOUT="25000"
dokku config:set --no-restart $APP_NAME DATA_URL="$DATA_URL"
dokku config:set --no-restart $APP_NAME DEFAULT_FILE_STORAGE="storages.backends.s3boto3.S3Boto3Storage"
dokku config:set --no-restart $APP_NAME DISABLE_RECAPTCHA="False"
dokku config:set --no-restart $APP_NAME DJANGO_SETTINGS_MODULE="project.settings"
dokku config:set --no-restart $APP_NAME ENABLE_API_AUTH="True"
dokku config:set --no-restart $APP_NAME FERNET_KEY="$FERNET_KEY"
dokku config:set --no-restart $APP_NAME GUNICORN_WORKERS="20"
dokku config:set --no-restart $APP_NAME GZIP_CONTENT_TYPES="application/javascript,application/x-javascript,image/svg+xml,text/css,text/csv,text/javascript"
dokku config:set --no-restart $APP_NAME RATELIMIT_ENABLE="True"
dokku config:set --no-restart $APP_NAME RATELIMIT_RATE="30/m"
dokku config:set --no-restart $APP_NAME RECAPTCHA_PRIVATE_KEY="..."
dokku config:set --no-restart $APP_NAME RECAPTCHA_PUBLIC_KEY="..."
dokku config:set --no-restart $APP_NAME REGISTRATION_OPEN="True"
dokku config:set --no-restart $APP_NAME ROCKETCHAT_BASE_URL="..."
dokku config:set --no-restart $APP_NAME ROCKETCHAT_PASSWORD="..."
dokku config:set --no-restart $APP_NAME ROCKETCHAT_USERNAME="..."
dokku config:set --no-restart $APP_NAME RQ_BLOCKED_REQUESTS_LIST="blocked_reqs"
dokku config:set --no-restart $APP_NAME SESSION_COOKIE_DOMAIN="$SESSION_COOKIE_DOMAIN"
dokku config:set --no-restart $APP_NAME STATICFILES_STORAGE="whitenoise.storage.CompressedManifestStaticFilesStorage"
dokku config:set --no-restart $APP_NAME THROTTLING_RATE="30/m"
```

> Nota: configurar a variável `ALLOWED_HOSTS` com os Dokku checks habilitados poderá gerar um erro no deployment (dado
> que os checks são feitos usando um IP interno e o Dokku não envia o cabeçalho `Host`). Para resolver isso existem
> duas soluções possíveis:
> - (preferível) Configurar o Django para aceitar todos os hostnames com
>   `dokku config:set --no-restart $APP_NAME 'ALLOWED_HOSTS=*'`; ou
> - Desabilitar os checks com `dokku checks:disable $APP_NAME`

Caso queira alterar a versão do postgres, atualize o arquivo de configuração da versão correspondente executando:

```shell
docker run --rm -v "$(pwd)/docker/conf/db/:/data" postgres:17.4-bookworm cp ./usr/share/postgresql/postgresql.conf.sample /data/postgresql.prd.conf
```

Com o app criado e configurado, agora precisamos fazer o primeiro deployment, para então finalizar a configuração com a
criação do certificado SSL via Let's Encrypt (precisa ser feito nessa ordem).

Em sua **máquina local**, vá até a pasta do repositório e execute:

```shell
# Troque <server-ip> pelo IP do servidor e <app-name> pelo valor colocado na
# variável $APP_NAME definida no servidor
# ATENÇÃO: execute esses comandos fora do servidor (em sua máquina local)
git remote add dokku dokku@<server-ip>:<app-name>
git checkout main
git push dokku main
```

Para finalizar as configurações iniciais, conecte novamente no servidor e execute:

```bash
set -euo pipefail
echo "-----> Habilitando HTTPS"
dokku letsencrypt:set "$APP_NAME" email "$LETSENCRYPT_EMAIL"
dokku letsencrypt:enable "$APP_NAME"
echo "-----> Iniciando os processos da aplicação"
dokku ps:scale "$APP_NAME" web=1 scheduler=1 mail-worker=1 worker=2 telegram-worker=1 falae-worker=1
# Confira as três filas depois de dois ciclos do despacho.
```

Aplicação instalada e rodando! Para criar um superusuário no Django:

```shell
dokku run $APP_NAME python manage.py createsuperuser
```


## Falaê

Antes de abrir a coleta, confira a [instalação do Falaê](../falae/README.md#instalação-e-operação), incluindo o armazenamento privado, o agendador RQ, a origem do IP e a proteção do segredo do Telegram nos registros.

### Publicação das filas RQ

As três filas usam o mesmo banco de `REDIS_TASKS_URL`. Não troque de Redis nem copie tarefas para o Redis de _cache_. Há um único `scheduler` para todas as filas. `web` atende HTTP e `mail-worker` roda `runmailer_pg`; nenhum deles substitui um executor RQ.

| Fila | Processo e réplicas | O que conferir |
| --- | --- | --- |
| `default` | `worker` (2) | Tarefas anteriores do Brasil.IO, inclusive as três rotinas do controle de tráfego. |
| `telegram` | `telegram-worker` (1) | Mensagens, comandos, botões, vínculo, respostas e envio de lembretes. |
| `falae` | `falae-worker` (1) | Despacho, recuperação, seleção de lembretes, transferência, análise com FFmpeg, armazenamento e exclusão de áudios. |

Em uma instalação do Brasil.IO do zero, use a escala completa do bloco de configuração inicial. Deixe os dois segredos do robô sem configuração até concluir a [verificação de privacidade e sigilo](../falae/docs/telegram.md#antes-de-ligar-a-entrega). O nome padrão `brasil_io_bot` não ativa a integração. Defina `FALAE_FERNET_KEY` por um canal de segredos nos processos Web e RQ se quiser uma chave própria para os valores temporários. Na ausência dessa variável, a aplicação deriva a chave de `SECRET_KEY`. Não informe segredos na linha de comando.

#### Primeira publicação do Falaê em um Brasil.IO existente

O procedimento abaixo pressupõe que o Brasil.IO já tem `worker=2`, `scheduler=1` e pelo menos uma instância de `web` e `mail-worker`. Confirme a escala com `dokku ps:scale "$APP_NAME"` e a execução com `dokku ps:report "$APP_NAME"`. Não deve haver instalação anterior do Falaê, despacho registrado, tarefas nas filas novas nem credenciais do robô. Se já existir uma agenda do Falaê, use o procedimento de [migração da fila única](#migração-da-fila-única).

Publique o código com a coleta pausada. Antes de iniciar os novos executores, confirme que todas as migrações do Falaê foram aplicadas, que as 80 perguntas estão cadastradas e que a coleta está pausada e o robô sem credenciais. No servidor, acrescente **somente** os dois processos novos para não reduzir as réplicas já configuradas:

```bash
set -euo pipefail
echo "-----> Iniciando os executores das duas novas filas"
dokku ps:scale "$APP_NAME" telegram-worker=1 falae-worker=1
echo "-----> Conferindo as réplicas e os processos em execução"
timeout 20 dokku ps:scale "$APP_NAME"
timeout 20 dokku ps:report "$APP_NAME"
# Aguarde os dois primeiros despachos antes de conferir o RQ.
```

Se a escala já foi aplicada pelo roteiro de primeira publicação, não repita o comando de alteração. Compare os demais processos com a escala inicial e [confira os dois ciclos do RQ](../falae/docs/verificacao.md#5-rq-e-agendador). Em caso de falha após o envio da versão ou durante a alteração da escala, verifique o que já foi aplicado antes de continuar. Não repita a primeira publicação nem abra a coleta para testar o agendador.

#### Migração da fila única

As migrações desta primeira publicação não atualizam bancos de ensaio com os mesmos números de migração e nomes de tabelas diferentes. Não faça a troca de filas sobre um esquema antigo do Falaê sem uma transição de dados validada. O procedimento abaixo trata das filas, não da conversão do banco.
Para **migrar da fila única**, reserve uma janela curta. Guarde a versão anterior, confira a compatibilidade das migrações e tenha cópias recuperáveis do PostgreSQL e do Redis de tarefas. Não execute duas publicações ao mesmo tempo.

1. **Meça antes da troca.** No servidor Dokku, defina `APP_NAME` como na instalação e execute o bloco de [consumo e filas](#consumo-e-filas). Guarde as contagens, não o conteúdo das tarefas. Mantenha esse terminal aberto.
2. **Suspenda os produtores.** Pause o piloto e interrompa temporariamente a entrada de eventos na borda, sem confirmar entregas não processadas. Pausar a coleta não bloqueia comandos nem exclusões. Suspenda também os disparos manuais. Execute `dokku ps:scale "$APP_NAME" scheduler=0` e confirme a parada. Isso também atrasa o controle de tráfego. Deixe os dois `worker` terminarem o trabalho; repita `medir_rq` até não haver tarefas aguardando, em trânsito ou em execução na `default`. Investigue falhas antes de prosseguir.
3. **Publique a nova versão com o agendador parado.** `bin/release.sh` aplica as migrações, reinstala as três recorrências de tráfego em `default`, tenta criar os _buckets_ e roda `agendar_falae`. Uma falha em `create_buckets` não interrompe a publicação: confira o MinIO separadamente. Não inicie outro `rqscheduler`.
4. **Confira a transição e aplique a escala.** A agenda é compartilhada. Para `falae-despacho` já agendado como `falae.despacho.executar` na `default`, o instalador muda apenas `origin` para `falae`, mantendo ID e horário. A próxima execução pode estar vencida. Uma instalação nova marca a primeira para cinco minutos depois. As recorrências do controle de tráfego ganham novos IDs e recomeçam em cinco minutos. Confira [o que cada instalador administra](agendamento-rq.md).

Alterar `origin` não transfere IDs que já estão na lista da fila. Não replique tarefas avulsas manualmente. Confira também os envios avulsos agendados para mais tarde. A versão que consumirá cada tarefa precisa reconhecer a função e seus argumentos. Se o próprio despacho ainda estiver na fila ou em execução, aguarde a conclusão antes da troca: o agendador reutiliza o ID e pode sobrescrever a origem. Não limpe o Redis nem cancele a agenda inteira.

```bash
set -euo pipefail
echo "-----> Iniciando os dois novos executores e retomando o agendador"
dokku ps:scale "$APP_NAME" telegram-worker=1 falae-worker=1 scheduler=1
echo "-----> Conferindo a escala e os processos em execução"
timeout 20 dokku ps:report "$APP_NAME"
# Aguarde dois despachos da nova versão antes de avaliar a saúde.
```

### Consumo e filas

No servidor, use Bash. A consulta também serve antes da migração: lê as três filas pelo nome, mesmo se a versão anterior conhecer apenas a `default`. Os registros do RQ podem incluir tarefas expiradas ainda sem limpeza. O bloco não executa essa limpeza.

```bash
set -euo pipefail
: "${APP_NAME:?Defina o nome da aplicação Dokku}"
medir_rq() {
    echo "-----> CPU e memória por container e memória disponível no servidor"
    timeout 20 sudo docker stats --no-stream --format '{{.Name}} {{.CPUPerc}} {{.MemUsage}}'
    free -h
    echo "-----> Filas, destino do despacho e conexões nos serviços compartilhados"
    timeout 120 dokku run "$APP_NAME" python manage.py shell -c '
from django.conf import settings
from django.db import connection
from redis import Redis
from rq import Queue
from rq.job import Job
from rq_scheduler import Scheduler
with Redis.from_url(settings.REDIS_TASKS_URL, socket_timeout=3, socket_connect_timeout=3) as cliente:
    for nome in ("default", "telegram", "falae"):
        fila = Queue(nome, connection=cliente)
        print(nome, "aguardando", fila.count, "em trânsito", cliente.llen(fila.intermediate_queue.key),
              "em execução", cliente.zcard(fila.started_job_registry.key),
              "falhas", cliente.zcard(fila.failed_job_registry.key))
    codigo = "falae-despacho"
    print(codigo, "origem", cliente.hget(Job.key_for(codigo), "origin"),
          "próximo (Unix)", cliente.zscore(Scheduler.scheduled_jobs_key, codigo))
    info = cliente.info("clients")
    print("Redis: clientes e limite", info["connected_clients"], info.get("maxclients", "não informado"))
with connection.cursor() as cursor:
    cursor.execute("SELECT count(*), current_setting(%s) FROM pg_stat_activity WHERE backend_type = %s",
                   ["max_connections", "client backend"])
    print("PostgreSQL: conexões e limite", *cursor.fetchone())'
}
medir_rq
# Repita medir_rq no mesmo terminal em repouso, sob carga e depois do teste.
```

Compare as amostras com as anteriores à publicação, inclusive durante o processamento de voz. As conexões são totais por servidor, incluem a própria medição e não medem apenas os _workers_. Reserve margem para o tráfego Web, conexões reservadas e reinícios. Se a memória disponível cair continuamente, houver encerramento por falta de memória, conexões perto do limite, novas falhas ou filas que não voltam ao nível anterior, mantenha a coleta pausada. Não aumente a escala sem medir novamente.

```bash
echo "-----> Conferindo consumo, três filas e os dois últimos despachos"
medir_rq
timeout 120 dokku run "$APP_NAME" python manage.py verificar_falae rq
# Repita após dois minutos e compare os horários e as pendências.
```

Exija `agendadores: 1`, `despacho_na_falae: true`, `ok: true` e dois itens em `ciclos` com sucesso em todas as operações habilitadas **depois** da troca. Confira `filas.<nome>.workers` na proporção 2/1/1 da tabela e acompanhe `pendentes`. O comando falha se qualquer fila estiver sem executor, mas não exige duas réplicas da `default` nem comprova entrega. Confira uma execução do controle de tráfego e, em ambiente isolado, uma resposta a comando durante a análise de uma voz e a resposta posterior ao áudio. Siga o [roteiro de verificação](../falae/docs/verificacao.md#5-rq-e-agendador) antes de reabrir a coleta.

### Reversão para a fila única

Suspenda as entradas como na publicação. Com a **versão nova** ainda instalada, pare somente o `scheduler`. Mantenha os quatro executores até esvaziar as três filas, inclusive as respostas geradas pelo processamento de voz. Use `medir_rq` novamente; se houver tarefas em trânsito, em execução ou falhas novas, interrompa a reversão e investigue. Não reenvie mensagens com entrega incerta. Confirme que a versão de destino pode ler o esquema e os dados atuais; não reverta migrações automaticamente.

**Republicar a versão anterior não basta.** O instalador antigo não altera a origem de um ID já agendado. Com produtores e agendador parados e filas drenadas, faça a troca abaixo no mesmo terminal. Ela verifica o ID, a função e a recorrência antes de devolver somente o despacho à `default`, sem mudar o horário.

```bash
set -euo pipefail
echo "-----> Desligando os executores das filas já drenadas"
dokku ps:scale "$APP_NAME" scheduler=0 telegram-worker=0 falae-worker=0
echo "-----> Devolvendo a recorrência do Falaê à fila default"
timeout 120 dokku run "$APP_NAME" python manage.py shell -c '
import django_rq
from rq.job import Job
agenda = django_rq.get_scheduler("default")
codigo = "falae-despacho"
tarefa = Job.fetch(codigo, connection=agenda.connection)
if (codigo not in agenda or tarefa.func_name != "falae.despacho.executar" or
        tarefa.origin not in ("falae", "default") or tarefa.meta.get("interval") != 60 or "repeat" in tarefa.meta):
    raise RuntimeError("Recorrência inesperada. Confira a agenda antes de prosseguir.")
agenda.connection.hset(tarefa.key, "origin", "default")'
medir_rq
# Confirme a origem default e o mesmo horário antes de publicar a versão anterior.
```

Se a troca falhar, não religue o agendador sem corrigir o destino. Para permanecer na versão nova, execute `dokku run "$APP_NAME" python manage.py agendar_falae` e reaplique a escala nova. Para concluir a reversão, publique a versão anterior com o agendador ainda parado. Só depois execute:

```bash
echo "-----> Retomando a escala da versão de fila única"
dokku ps:scale "$APP_NAME" web=1 scheduler=1 mail-worker=1 worker=2
timeout 20 dokku ps:report "$APP_NAME"
medir_rq
# Verifique duas execuções novas na default antes de reabrir a entrada de eventos.
```

Confira os horários e os resultados de `falae.despacho.executar` na `default` e o retorno do controle de tráfego. Use o diagnóstico da versão restaurada: a versão de três filas rejeita o destino `default`. Acompanhe também as pendências no banco; zerar uma fila não comprova entrega nem exclusão de arquivos.

## MinIO

O sistema necessita de uma instância do MinIO rodando. Para fazer o _deployment_ do MinIO em um servidor Dokku, siga as
instruções do repositório [PythonicCafe/dokku-minio](https://github.com/PythonicCafe/dokku-minio/).


## Adicionando datasets

```shell
# Importe os metadados do dataset:
dokku run $APP_NAME python manage.py update_data

# Rode o script de coleta do dataset e baixe o arquivo `.csv.xz`
# correspondente.
# Envie o arquivo `.csv.gz` para o servidor e coloque-o em
# `/var/lib/dokku/data/storage/$APP_NAME`

# Execute o comando de importação dos dados:
dokku run $APP_NAME python manage.py import_data <dataset-slug> <tablename> /data/<filename.csv.xz>
```


## Atualizando lista de contribuidores

A lista de contribuidores que aparece no site é lida de um JSON que fica hospedado em
<https://data.brasil.io/meta/contribuidores.json> - esse arquivo deve ser gerado e atualizado de tempos em tempos por
meio dos comandos:

```shell
python manage.py collect_contributors /data/contribuidores.json
s3cmd put /data/contribuidores.json s3://meta/contribuidores.json
```

O *management command* `collect_contributors` acessará a API pública do GitHub para criar o JSON e então o s3cmd irá
enviá-lo para nosso servidor de arquivos estáticos.

> **ATENÇÃO**: não atualize o arquivo (`s3cmd put`) caso o primeiro comando imprima erros.

## Logs com tempo

Os comandos abaixo criam um formato de log no nginx chamado "timed", que guarda o tempo de resposta de cada requisição,
e configuram a aplicação para usá-lo e compartilham a pasta de logs do nginx (read-only) com a própria aplicação. Dessa
forma, a aplicação consegue ler seus próprios logs e poderá importar os dados em uma tabela do banco de dados.

```shell
sudo tee /etc/nginx/conf.d/00-log-formats.conf > /dev/null << 'EOF'
log_format timed '$remote_addr - $remote_user [$time_local] "$request" $status $body_bytes_sent "$http_referer" "$http_user_agent" $request_time $upstream_response_time';
EOF
dokku nginx:set $APP_NAME access-log-format timed
dokku proxy:build-config $APP_NAME
dokku storage:mount $APP_NAME /var/log/nginx:/var/log/nginx:ro
```
