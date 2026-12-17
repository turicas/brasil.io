# Agendamentos com RQ

Um único `scheduler` executa `python manage.py rqscheduler --interval 1`. A consulta por segundo permite retomar rapidamente os pedidos de ideia que disputaram a mesma vaga e os avisos adiados por limite do Telegram. O despacho geral continua a cada minuto. A cada consulta, o `rq-scheduler` procura tarefas vencidas na agenda compartilhada de `REDIS_TASKS_URL` e usa `job.origin` para escolher a fila. O nome `default` usado para abrir a agenda não restringe a leitura a essa fila. Os _workers_ consomem apenas a fila passada a `bin/worker.sh` (sem argumento, `default`). Não inicie um agendador por fila.

## Controle de tráfego

`bin/release.sh` executa `python manage.py schedule_traffic_control_jobs`. A cada execução, o comando reinstala três tarefas de `traffic_control.tasks` na fila `default`:

- `persist_blocked_requests_task`: a cada 5 minutos.
- `update_blocked_ips_task` e `deactivate_abusive_users_task`: a cada hora.

A primeira execução fica marcada para 5 minutos após a instalação, para dar tempo de reiniciar os processos com o código novo. Repetir o comando reinicia esse prazo e troca os IDs dos três agendamentos.

## Falaê

No fim de `bin/release.sh`, `python manage.py agendar_falae` instala uma única recorrência de `falae.despacho.executar`, com ID `falae-despacho`, intervalo de 60 segundos e destino `falae`. Na primeira instalação, o início fica para cinco minutos depois. Uma nova chamada preserva o horário e o ID. Se encontrar a mesma função agendada na `default`, o instalador troca só a origem para `falae`. Se encontrar outra função ou uma origem inesperada com esse ID, termina com erro.

A troca não move tarefas que já entraram na fila. Para atualizar uma instalação de fila única, siga a [ordem de publicação e reversão](deploy.md#publicação-das-filas-rq). Não cancele a agenda para mudar a escala. `agendar_falae --executar` roda [um ciclo imediato](../falae/docs/lembretes.md#despacho-periódico-do-falaê) no próprio comando, sem alterar a agenda nem gerar resultado periódico no RQ.

## Como registrar tarefas de outra aplicação

No `rq-scheduler` 0.14.0, `django_rq.get_scheduler("default").get_jobs()` lista agendamentos de todas as filas do mesmo banco Redis. Nunca cancele a lista inteira. Para instalar uma nova rotina:

- Use uma função do módulo da própria aplicação. Ao reinstalar, filtre por `job.origin` e pelo caminho completo em `job.func_name`, não só pelo nome da função ou pelo prefixo do módulo.
- Restrinja a limpeza à recorrência que a aplicação administra. O controle de tráfego reserva as repetições sem limite das três funções acima na fila `default`: `schedule(interval=..., repeat=None)` grava `interval` em `job.meta` e omite `repeat`. Execuções avulsas, repetições finitas e outras filas ficam intactas.
- Se outra aplicação precisar chamar uma dessas funções periodicamente, agende uma função própria que a invoque. Mudar só o intervalo não distingue o dono do agendamento.
- Execute o instalador duas vezes e confira se há uma única instância de cada tarefa e se os IDs e horários das outras aplicações continuam iguais. Evite instalações simultâneas: cancelar e recriar não é uma operação atômica.

## Desenvolvimento

O Compose inicia o serviço `scheduler` com `make start`. O processo lê a agenda do Redis e enfileira as tarefas vencidas. Os _workers_ executam as tarefas. O agendador atende todas as aplicações naquele Redis, inclusive o controle de tráfego. Use credenciais de desenvolvimento e evite iniciar outro `rqscheduler` manualmente.

Se `web`, `worker`, `telegram-worker`, `falae-worker`, `db` e `messaging` já estiverem em execução e a imagem estiver atualizada, inicie só o agendador no host, na raiz do projeto. Se estiver rodando `bin/scheduler.sh` em primeiro plano, encerre essa execução com Ctrl+C antes.

```bash
set -euo pipefail
echo "-----> Iniciando o agendador com a imagem local"
docker compose up -d --no-build --pull never --no-deps scheduler
echo "-----> Conferindo o agendador e os executores"
docker compose ps scheduler worker telegram-worker falae-worker
docker compose logs --tail=20 scheduler
# O serviço segue em segundo plano.
```

Iniciar o serviço não reinstala a agenda. O `web` faz isso ao rodar `bin/release.sh` no Compose. Aguarde dois despachos automáticos. Em uma instalação nova, conte pelo menos seis minutos a partir da instalação da agenda e considere o intervalo de consulta do agendador.

```bash
set -euo pipefail
echo "-----> Conferindo processos e consumo local"
docker compose ps scheduler worker telegram-worker falae-worker
docker compose stats --no-stream worker telegram-worker falae-worker scheduler
echo "-----> Conferindo as três filas e os dois últimos despachos"
docker compose exec -T web python manage.py verificar_falae rq
# Repita após dois minutos para conferir se os horários avançaram.
```

Espere um agendador, dois `worker`, um `telegram-worker` e um `falae-worker`. Compare as réplicas com `filas` no JSON. Um serviço ativo não garante que ele consuma a fila certa. Se `ok` for falso, confira [os resultados por operação e por fila](../falae/docs/verificacao.md#5-rq-e-agendador).
