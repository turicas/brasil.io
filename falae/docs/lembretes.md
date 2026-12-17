# Lembretes do Falaê

O Falaê guarda o nome IANA do fuso em texto, por exemplo, `America/Manaus`. Na primeira vinculação, sugere o fuso informado pelo navegador. O vínculo e as preferências oferecem só os fusos que o Python e o PostgreSQL reconhecem, exceto `Factory` e `localtime`. Se o fuso do navegador não estiver na lista, a sugestão é `America/Sao_Paulo`. A agenda começa de segunda a sexta, às 9h e às 20h. O endereço `/falae/lembretes/` abre as preferências da própria conta. A pessoa pode ativar também a tarde, mudar dias, horários e fuso ou desativar os lembretes sem perder a agenda. Abrir o link não muda nada.

Ao vincular o Telegram ou salvar as preferências, a pessoa não recebe lembretes de horários que já passaram no fuso escolhido. Quem se vincula às 8h30 recebe o lembrete das 9h. Quem se vincula às 10h30 não recebe o das 9h, mas ainda pode marcar um para as 11h do mesmo dia.

A manhã vai da meia-noite até antes do meio-dia, a tarde até antes das 18h e a noite até a virada do dia. O horário local do envio do áudio, não o do processamento, determina se ele já conta naquele período. Se a pessoa já enviou uma gravação aceita naquele período, o robô pula só aquele lembrete. Uma rejeição posterior pela equipe não faz o robô pedir outro áudio no mesmo período. Uma hora repetida ao fim do horário de verão não gera outra mensagem. Se o relógio pular o horário escolhido, a agenda ainda vale até o fim daquele período.

Bloquear o robô suspende os lembretes. Para recebê-los de novo, é preciso desbloquear o robô, enviar `/start` e reativar a agenda no Brasil.IO. Sair do grupo, ficar com o aceite pendente ou pausar o piloto impede o envio, inclusive de tarefas na fila.

## Saudações e convites

Metade dos sorteios usa saudações do período local, como "Boa tarde!". A outra metade usa saudações que servem a qualquer hora, como "Olá, como vai?". O convite é sorteado à parte. A combinação da última mensagem entregue à pessoa fica fora do sorteio. Se o envio falhar e puder ser repetido, a nova tentativa usa o mesmo texto.

O convite "Que tal mais um áudio pro Falaê?" só entra no sorteio depois que a pessoa já teve uma gravação aceita. Uma tentativa de envio recusada antes de disponibilizar o áudio não conta.

## Sugestões de assunto

O lembrete convida a pessoa a falar sobre o que quiser, sem sugerir uma pergunta. Se houver perguntas ativas, o botão "Me dê uma ideia de assunto" aparece abaixo do convite. Cada toque pede uma ideia. A resposta contém só a frase sorteada, sem saudação, instruções ou link. O link para alterar ou desativar os lembretes continua no convite.

A carga inicial cadastra 80 perguntas. Se a pessoa pedir uma ideia por lembrete nos horários padrão (duas por dia, de segunda a sexta), uma rodada dura oito semanas.

Superusuários podem incluir, editar e desativar itens em "Perguntas para lembretes" no Django Admin. Cada participante tem sua própria rodada. O sorteio usa as perguntas ativas ainda não enviadas àquela pessoa na rodada. Quando elas acabam, a rodada seguinte evita começar pela última pergunta, se houver alternativa. Receber um lembrete não consome uma pergunta.

Mesmo quando o Telegram não mostra mais o conteúdo da mensagem (`date=0`), o robô confere no histórico se entregou aquele lembrete à mesma conta, na mesma conversa e durante o vínculo atual. Antes de enviar a ideia, confirma se a pessoa ainda pode contribuir.

Cada pessoa pode receber até três ideias por dia, somando os pedidos em todos os lembretes. O dia muda à meia-noite no fuso escolhido para os lembretes. Cada mensagem confirmada conta uma vez. Se o envio ficou sem confirmação, ele também ocupa uma vaga até o fim do dia da tentativa, mas não avança a rodada de perguntas. Essa cota não interfere nas orientações do robô nem no envio de áudios. Depois de ocupar as três vagas, o próximo toque no botão avisa que o limite foi atingido, sem sortear outra pergunta. O botão também explica se a coleta está pausada, falta aceitar os combinados, a pessoa perdeu o acesso, o botão é inválido ou não há perguntas ativas.

A escolha fica associada à resposta em `Sugestao`. Se o Telegram pedir uma nova tentativa, a frase continua a mesma, salvo se a equipe a tiver desativado. Nesse caso, o robô cancela o envio. Se ainda houver um envio em andamento, o próximo pedido daquela pessoa volta para a fila depois, sem prender o _worker_. Uma falha definitiva não consome a pergunta.

### O que fica registrado com o áudio

A gravação mantém a referência ao último lembrete enviado com sucesso antes do áudio. O campo "Pergunta original" fica vazio se a pessoa não pediu uma ideia desde então. Se pediu mais de uma, vale a última frase entregue antes do áudio, com o texto que tinha na época. A equipe pode editar ou desativar a pergunta depois, sem alterar os áudios anteriores.

Por exemplo, a pessoa recebe um lembrete às 9h e manda um áudio às 9h05. O campo fica vazio. Às 9h10, ela pede uma ideia e recebe uma pergunta. Os dois áudios que envia a seguir ficam com essa pergunta, mesmo sem usar "Responder". O lembrete das 20h deixa o campo vazio para os próximos áudios até que a pessoa receba outra ideia.

A ordem é a das mensagens na conversa com o robô, não a do processamento na fila. No mesmo segundo, os identificadores do Telegram desempatam. O botão de um lembrete antigo também pode pedir uma ideia nova. A mensagem citada continua registrada à parte. A sugestão não indica necessariamente o assunto da gravação. O intervalo no Admin continua sendo medido desde o lembrete, não desde a sugestão.

## Despacho e recuperação

A [rotina periódica](#despacho-periódico-do-falaê) seleciona os lembretes na fila `falae`. Não há um agendamento RQ para cada participante. O `falae-worker` reserva até 100 lembretes por chamada e enfileira apenas os identificadores internos na `telegram`. O `telegram-worker` envia as mensagens e trata os pedidos de ideias pelo botão.

A seleção desconta da capacidade da `telegram` as tarefas já à espera, inclusive comandos e respostas. Por exemplo, com 480 tarefas na fila, há espaço para até 20 lembretes. O limite de 500 é verificado ao consultar a fila, não é uma reserva exclusiva no Redis. A reserva no banco dura cinco minutos. Se o envio à fila falhar, um ciclo posterior pode recuperar o lote enquanto o período ainda estiver aberto.

Cada processo consulta `pg_timezone_names` no primeiro uso e guarda a lista de fusos compatíveis. Depois de atualizar os dados de fusos horários do Python ou do PostgreSQL, reinicie os processos da aplicação e da fila. Se uma agenda ativa usar um fuso indisponível, o despacho a ignora e informa no alerta apenas quantas agendas foram ignoradas. As demais continuam funcionando.

Para testar apenas a seleção e o envio com o Telegram e a fila simulados, no ambiente de desenvolvimento:

```bash
echo "-----> Testando os lembretes e as sugestões"
python -m pytest -q falae/tests/test_lembrete.py falae/tests/test_pergunta.py
# O Telegram e a fila são simulados.
```

**O comando abaixo pode enviar mensagens reais** a todas as pessoas elegíveis. Use uma instalação isolada com contas de teste. Não conecte uma demonstração com dados fictícios ao Telegram real.

Para selecionar os lembretes sem esperar o agendador, execute dentro da aplicação, com Redis e `telegram-worker` disponíveis:

```bash
echo "-----> Selecionando lembretes e enfileirando os envios na telegram"
python manage.py shell -c 'from falae.lembrete.agenda import despachar; print(despachar())'
# O número impresso conta tarefas enfileiradas, não mensagens entregues.
```

Antes de ativar a rotina em produção, confira [as três filas e o agendador](verificacao.md#5-rq-e-agendador) e a configuração de `FALAE_URL`, que deve apontar para a entrada absoluta do Falaê, com o caminho `/falae/`.

O executor verifica o vínculo, as permissões, a agenda e os áudios antes do envio. Uma falha transitória conhecida admite até seis tentativas no mesmo período, com espera exponencial ou o prazo informado pelo Telegram. Se não houver confirmação de entrega, o sistema não tenta enviar de novo às cegas. Após dez minutos, a recuperação retoma uma reserva interrompida antes da chamada à API. Se o robô puder ter enviado o lembrete sem receber a confirmação, a entrega fica incerta e não se repete. Em caso de alerta, use o identificador interno do lembrete para conferir o histórico de saída antes de qualquer intervenção.

## Despacho periódico do Falaê

O `bin/release.sh` registra uma única tarefa recorrente, `falae-despacho`, na fila `falae`. Em instalação nova, a primeira execução fica para cinco minutos depois, para dar tempo de reiniciar os _workers_ com o código novo. Depois disso, o `rq-scheduler` a enfileira a cada 60 segundos. Repetir `python manage.py agendar_falae` preserva a próxima execução, inclusive ao transferir a recorrência antiga da `default` para a `falae`. O comando não cancela tarefas do controle de tráfego nem de outras aplicações.

Cada ciclo recupera até 50 eventos do robô por fila, até 50 exclusões de áudio na `falae` e seleciona os lembretes devidos para envio na `telegram`. A entrada de voz vai para a `falae`. Depois da análise, a resposta fica registrada no banco e segue para a `telegram`. Se o envio da resposta à fila falhar, a recuperação pode retomá-la sem baixar a voz outra vez.

O despacho verifica a folga até 500 tarefas à espera separadamente em cada fila do Falaê. Não é um teto rígido: outros processos podem enfileirar tarefas entre a leitura e o envio. Se a falta de vagas impedir parte de um lote, o despacho registra a falha e a quantidade já enfileirada e continua com as demais operações. Uma fila `telegram` cheia não impede enfileirar exclusões. Já o atraso na própria `falae` pode atrasar o despacho inteiro, inclusive a seleção dos lembretes.

### Desenvolvimento

Use banco, Redis e armazenamento locais. Para uma demonstração com dados fictícios, deixe vazias `FALAE_TELEGRAM_BOT_TOKEN` e `FALAE_TELEGRAM_WEBHOOK_TOKEN` nos serviços da aplicação, inclusive nos _workers_. Sem configuração válida, o despacho não enfileira eventos do robô nem lembretes. A limpeza de dados temporários vencidos e a recuperação de exclusões de áudio continuam ativas.

Com a aplicação local em execução, rode um ciclo completo sem esperar o relógio:

```bash
echo "-----> Executando um ciclo manual sem reinstalar a agenda"
docker compose exec -T web python manage.py agendar_falae --executar
# As tarefas enfileiradas podem ser executadas imediatamente.
```

O comando mostra quantas tarefas cada operação enfileirou e não altera a agenda. Não é uma simulação: os _workers_ podem executar as tarefas imediatamente. Se uma operação falhar, o comando termina com erro depois de tentar as outras.

O Compose inicia um único `scheduler` junto com os _workers_. [Confira os processos e dois despachos automáticos](../../docs/agendamento-rq.md#desenvolvimento). O ciclo manual não grava um resultado periódico no RQ. Para a troca de uma instalação de fila única, siga a [ordem de publicação](../../docs/deploy.md#publicação-das-filas-rq).

### Teste de integração

No ambiente da aplicação, com PostgreSQL de desenvolvimento e `redis-server` ou `valkey-server` no `PATH`:

```bash
set -euo pipefail
echo "-----> Conferindo as agendas, as filas e o diagnóstico do RQ"
export DATABASE_URL="${DATABASE_URL%/*}/falae_rq" DJANGO_SETTINGS_MODULE=project.test_settings DEBUG_SQL=False
python -m pytest -o addopts= --reuse-db -q falae/tests/test_despacho.py \
    falae/tests/test_infraestrutura.py::test_agenda_nao_prova_execucao traffic_control/tests/test_agendamento.py
# Confira se os testes de Redis rodaram sem serem pulados.
```

Os testes de integração iniciam um Redis temporário por _socket_ Unix, sem porta TCP. Exercitam a reinstalação das duas agendas e usam um `SimpleWorker` para executar só o despacho. As tarefas de envio ficam na `telegram` e as de remoção na `falae`, sem contato com Telegram ou armazenamento. O diagnóstico confere dois ciclos e a falta de executor em cada fila. Sem o binário do servidor, o `pytest` pula esses testes.

Na imagem de desenvolvimento, `redis-server` também está disponível para os testes com uma instância isolada. O teste `falae/tests/test_contribuicao.py` percorre o vínculo, a reentrega do mesmo evento, o processamento da gravação, a reprodução e a exclusão. Exige o MinIO de desenvolvimento do Compose, cria um objeto sintético com chave própria e o remove ao final. A fronteira externa do Telegram é simulada. Não execute com credenciais de produção.
