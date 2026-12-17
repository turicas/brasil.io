# Telegram do Falaê

O piloto usa um único robô. A entrega é deduplicada pelo identificador do robô e pelo `update_id`. Não compartilhe o banco entre robôs: os vínculos e as conversas pertencem ao piloto. Uma rotação do token não muda o robô nem reinicia o histórico.

## Antes de ligar a entrega

**Pendência de privacidade:** antes de habilitar o registro de conversas reais, avalie e documente a necessidade e a base legal para guardar o conteúdo e o perfil desde o primeiro contato. Inclua quem nunca acessou o site, não recebeu convite ou não vinculou a conta. O aceite do piloto na Web não cobre quem só conversou com o robô. Verifique a compatibilidade com os [termos para desenvolvedores do Telegram](https://telegram.org/tos/bot-developers#4-privacy), inclusive quanto ao aviso prévio, aos dados necessários, ao prazo de retenção e à exclusão. Defina como tratar registros anteriores e revisar as cópias de segurança. Se houver dúvidas, resolva-as antes de receber mensagens reais.

Pausar a coleta de voz não interrompe o registro de mensagens. Se o robô já estiver configurado, considere também as entregas pendentes antes de atualizar a aplicação.

1. Instale as dependências da aplicação, inclusive `qrcode` (o gerador de SVG não usa Pillow). Aplique as migrações. Mantenha a coleta em pausa.
2. No BotFather, defina a política de privacidade. Em produção, use `https://brasil.io/falae/privacidade-do-robo/`. Confira o texto sem iniciar sessão. A participação na pesquisa exige convite e aceite explícito dos combinados na Web.
3. Em `docker/env/web.local` ou no gerenciador de segredos, use `FALAE_TELEGRAM_BOT_USERNAME` para substituir o padrão `brasil_io_bot` (sem `@`). Defina `FALAE_TELEGRAM_BOT_TOKEN` fornecido pelo BotFather, `FALAE_URL` com a URL completa (por exemplo, `https://brasil.io/falae/`) e `FALAE_TELEGRAM_WEBHOOK_TOKEN`. Gere este último separadamente, com pelo menos 32 bytes aleatórios codificados em Base64 para URL, sem `=`. A rota aceita de 32 a 256 caracteres entre letras ASCII, números, `_` e `-`. Não use a senha da Bot API. Compartilhe as configurações com os processos Web e RQ, sem passar credenciais pela linha de comando.
4. Antes de registrar o endereço, [teste com um segredo fictício](#conferência-em-ambiente-isolado) se o cabeçalho de autenticação está ausente dos registros do _proxy_, Gunicorn, Django, controle de tráfego e serviço de erros. Confira requisições aceitas, recusadas e sem `User-Agent`. Confira HTTPS, o recebimento de `message`, `edited_message`, `callback_query` e `my_chat_member`, e a criptografia de banco, filas e cópias de segurança com chaves separadas. A cifra dos campos temporários não protege o histórico inteiro.
5. Inicie os _workers_ das filas `telegram`, `falae` e `default` e o único agendador compartilhado. O Redis precisa estar acessível também pelo processo Web. O processamento do Falaê é assíncrono mesmo se outro uso do RQ estiver configurado em modo síncrono.

Execute no ambiente da aplicação, somente com o robô do ambiente escolhido:

```sh
python manage.py configurar_robo_falae
python manage.py configurar_robo_falae --conferir
```

O primeiro comando verifica `getMe` antes de alterar o menu, registra apenas `/start` e `/ajuda`, registra `/falae/webhook/telegram/` com `secret_token` e informa explicitamente os quatro tipos de evento, sem descartar entregas pendentes. O segredo vai no cabeçalho `X-Telegram-Bot-Api-Secret-Token`, não na URL. Execute novamente o comando sem `--conferir` após trocar o segredo, mudar de rota ou atualizar o menu. `--conferir` só consulta o nome, a URL, os eventos e o menu: a API não devolve o segredo. Se houver divergência, corrija a configuração antes de retomar a coleta. O comando não valida a entrega de ponta a ponta.

## Homologação local com mensagens reais

Consultar `getMe` e `getWebhookInfo` não importa mensagens. Já o recebimento por `getUpdates` inicia o registro de dados reais **mesmo com a coleta de voz pausada**. Antes do teste, confira as condições de privacidade, use um ambiente de acesso restrito e confirme que não há outro consumidor nem _webhook_ ativo. Não descarte as atualizações pendentes.

A ponte local grava o lote bruto em JSONL e encaminha cada atualização ao PostgreSQL com os filtros do histórico. O modo `identificar` já grava dados de terceiros, mas não confirma o lote na API. O modo `receber` limita as respostas à conta de teste, não o armazenamento. Ao buscar o lote seguinte, confirma também os eventos sem resposta. Uma falha antes da confirmação pode gerar linhas repetidas no JSONL; o banco deduplica por robô e `update_id`.

O arquivo `docker/data/web/falae-local/telegram/updates.jsonl` pode conter mensagens, identificadores de arquivos e códigos de vinculação. Não é cifrado nem participa da exclusão integral no Django. Restrinja o acesso, não compartilhe o arquivo e defina quando eliminá-lo. Essa ponte testa a aplicação local, não o caminho HTTPS pela Cloudflare.

## Teste de ponta a ponta

Com uma conta convidada e a coleta aberta, aceite os combinados, preencha o perfil e abra `/falae/telegram/`. Clique em "Vincular Telegram". O link, o QR Code local e o comando para copiar são a mesma solicitação. O primeiro Telegram a usar o link recebe o código. O prazo de dez minutos começa na geração, não no envio do código. Se outra pessoa abriu o link, gere outro. A quinta tentativa incorreta encerra a solicitação. Não peça o código nem o link para prestar suporte.

Confirme na mesma conta do Brasil.IO, confira o fuso e verifique o recebimento das boas-vindas. Os lembretes começam às 9h e às 20h de segunda a sexta no fuso escolhido. Bloquear o robô suspende os lembretes. Depois de desbloquear, envie `/start` e reative os lembretes no painel se quiser recebê-los de novo.

Com pelo menos uma pergunta ativa, confira se o lembrete chega sem pergunta e com o botão "Me dê uma ideia de assunto". Envie uma gravação antes de tocar no botão e outra depois de receber a frase. No Admin, confira que "Pergunta original" está vazia na primeira gravação e tem a frase entregue na segunda. Peça outra ideia pelo botão de um lembrete anterior e confira se a sugestão se aplica ao contexto atual. Se a mensagem estiver inacessível, confira o vínculo e o identificador do lembrete no histórico. Confira o limite de três ideias por dia: o quarto toque deve exibir um aviso no botão sem enviar outra frase. Verifique também [o início de uma nova rodada](lembretes.md#sugestões-de-assunto).

O teste assíncrono automatizado exige `redis-server` ou `valkey-server` no `PATH`. Ele cria um servidor sem porta TCP em um diretório temporário, sem usar a fila da aplicação:

```sh
pytest falae/tests/test_conversa.py -k rq_assincrono
```

## Recuperação

Ao disponibilizar uma gravação, `falae.audio.recepcao.receber` deve chamar `falae.robo.confirmar_audio(evento, texto)` dentro da transação final e devolver o mesmo texto. A função reserva a intenção de resposta e limpa o identificador do arquivo. Não chama serviços externos. Se a tarefa cair após o _commit_, a rodada de recuperação encontra a confirmação pendente sem reimportar o áudio.

O POST autenticado grava a entrada antes de enfileirar só o ID interno. A aplicação responde 200 sem esperar o processamento. Tipos não suportados também ficam no banco. O aviso de formato inesperado contém apenas o ID, nunca o conteúdo da atualização. Para [pedidos de ideia](lembretes.md), o robô aceita mensagens inacessíveis (`date=0`) e verifica a entrega do lembrete no histórico antes de enviar a pergunta. JSON ilegível recebe 400, credencial ausente ou incorreta recebe 404, falha de infraestrutura ao persistir ou enfileirar recebe 503 e erro inesperado na interpretação recebe 500. Uma resposta 503 pode significar que o banco já gravou a mensagem. Não crie outra entrada manualmente. Para executar uma rodada do despachante de conversas sem esperar pelo agendamento:

```sh
python manage.py shell -c 'from falae.robo import recuperar; print(recuperar())'
```

Antes de enfileirar, a recuperação limpa dados temporários vencidos no banco, mesmo sem configuração do Telegram ou sem vagas nas filas. Sem configuração, termina aí. Com o robô configurado, seleciona até 50 tarefas por fila, respeitando a capacidade de 500 em cada uma. Retoma entradas sem confirmação da fila há um minuto, execuções interrompidas há 12 minutos e falhas temporárias na hora prevista. Respeita `retry_after` e usa espera exponencial de 30 segundos até 15 minutos nas outras falhas transitórias. Uma falha comprovada de DNS ou de conexão antes do envio permite nova tentativa. Se as oito tentativas se esgotarem, a equipe recebe um aviso pelo ID interno. Erros inesperados interrompem o processamento e geram alerta já na primeira ocorrência, com a operação, o ID interno e a classe da exceção.

Os _workers_ compartilham pelo Redis um limite de 25 chamadas por segundo por robô, somando `sendMessage` e `answerCallbackQuery`. Se o Telegram informar `retry_after`, a pausa vale para ambos. Sem vaga, o executor adia a mensagem sem gastar uma tentativa nem ficar esperando. As cotas individuais são independentes desse limite e das três ideias por dia.

Em qualquer intervalo de 60 minutos, cada pessoa pode receber até dez avisos sobre mensagens de voz e três orientações gerais. Áudios curtos, longos, mudos, corrompidos ou encaminhados entram na primeira conta. Textos e comandos desconhecidos, fotos, GIFs, figurinhas e arquivos anexados entram na segunda. O robô usa o tipo da mensagem original, não o texto da resposta. `/ajuda`, `/start` válido e confirmações de gravação não consomem essas cotas.

Contam os envios confirmados, em andamento ou incertos. Ao esgotar uma cota, o robô registra o motivo da supressão e não reenvia o aviso depois. Por exemplo, mesmo após três orientações por fotos, quem enviar uma gravação de 20 segundos ainda poderá receber a explicação sobre a duração mínima.

Se uma falha interna interromper o processamento de voz ou as oito tentativas se esgotarem, o robô avisa que a equipe pode [reprocessar o áudio](audio.md#reprocessamento-manual) por até sete dias a partir do recebimento. Se não houver referência utilizável, orienta a pessoa a tentar mais tarde. Só avisa se a participação continuar ativa e a gravação não tiver sido confirmada ou excluída. O aviso conta na cota de mensagens de voz e não gera outro aviso se o próprio envio falhar. Se o problema for um arquivo inválido ou corrompido, o robô pede uma nova gravação, sem atribuir a recusa a uma falha do sistema. O despachante de lembretes decide quando ainda cabe repetir um lembrete.

Uma entrega incerta não é repetida automaticamente. Se a mensagem original desapareceu, não envie outra resposta fora de contexto e não apague o áudio. Em caso de código ausente ou incerto, oriente a pessoa a gerar novo link. A troca de `SECRET_KEY` invalida os verificadores das solicitações. Também invalida os dados temporários se `FALAE_FERNET_KEY` não estiver definida. Antes da rotação planejada, pause a coleta e conclua as pendências.

## Registro de todas as entregas

Toda atualização autenticada com `update_id` válido gera um `EventoTelegram`, mesmo que a aplicação não reconheça o tipo ou não deva interagir. A combinação do robô com `update_id` identifica a entrega. Mensagens de canais, eventos de outros robôs e tipos desconhecidos ficam no histórico com os mesmos filtros de sigilo das conversas. A ausência de remetente ou de conversa deixa o respectivo campo nulo. Esses eventos não geram tarefas nem respostas. Durante uma exclusão integral, novas mensagens do titular ficam sem processamento e são removidas ao concluir a exclusão.

A exclusão integral e o recebimento usam o ID do remetente para coordenar as transações no PostgreSQL. Uma atualização de grupo pode ser a primeira interação, sem linha de conversa privada para travar. Por isso, cada entrega identificada reserva uma trava transacional compartilhada e a confirmação da exclusão tenta obter a trava exclusiva do mesmo ID. Eventos sem autor não pertencem ao titular. A trava não dura durante o processamento externo nem durante a espera pela remoção dos arquivos.

Se a confirmação já detiver a trava, o _webhook_ devolve HTTP 503 sem confirmar a entrega. O Telegram ou a ponte pode reapresentá-la. Enquanto `expurgo_pendente` estiver ativo, as entregas privadas registradas não disparam ações e o comando as remove ao concluir a exclusão. Após o expurgo, uma nova entrega pode iniciar outro histórico. Sem guardar identificadores excluídos, não há como distinguir uma reentrega externa tardia de um primeiro contato. Uma tarefa interna atrasada não pode recriar a conversa removida.

No ambiente de desenvolvimento, o cabeçalho `X-Falae-Homologacao` permite arquivar as mensagens sem interagir. O valor `registrar` encerra o evento sem resposta. O valor `identificar` deixa as mensagens privadas que ainda podem ser processadas como prévias. Na entrega seguinte, o mesmo registro passa a definitivo, com processamento apenas para a conta de teste. O cabeçalho não substitui o segredo do robô e é ignorado fora de desenvolvimento.

## Grupos e supergrupos

O Falaê responde apenas em conversas privadas. Em grupos e supergrupos, o robô registra as atualizações recebidas, inclusive mudanças da própria participação (`my_chat_member`), mensagens, edições e toques em botões. No Admin, procure pelo ID da conversa em "Histórico de conversas". O resultado é "Resposta suprimida" e o JSON segue os filtros de privacidade do histórico. Só ficam registrados os eventos que o Telegram entrega ao robô. Não é uma cópia de todas as mensagens do grupo.

O registro não cria conversa privada, não usa códigos de vínculo nem aciona a fila. Não há respostas, confirmação de botões, download de mídias ou alteração dos lembretes da pessoa. Remover o robô de um grupo não bloqueia o contato privado. A exclusão integral por titular remove os eventos daquele remetente, não os demais registros do grupo. Antes de adicionar o robô, informe o grupo sobre a finalidade e o alcance do registro.

## Suporte e remoção

No Admin, procure "Histórico de conversas" e informe o ID numérico do Telegram. Só superusuários têm acesso e a consulta não permite edição. Quando a API informa `date`, o registro de envio usa esse horário, inclusive para associar a pergunta ao áudio. Se não houver data válida, usa a hora da confirmação local. Diferencie a direção, o momento do registro e o da entrega: uma tentativa com falha, suprimida ou incerta não é confirmação. Uma edição tem `update_id` próprio e preserva o `message_id`. O histórico não acompanha exclusões feitas no aplicativo.

O histórico serve para acompanhar o uso do robô e prestar suporte. Desde a primeira interação privada, mesmo sem convite ou vínculo, registramos mensagens recebidas e enviadas, edições, legendas, identificadores, horários e resultados. O Telegram pode informar nome, sobrenome, nome de usuário, idioma e indicação de assinatura Premium. A primeira resposta inclui o aviso de privacidade. O robô não pede autorização para guardar a conversa. Botões antigos de suporte não produzem eventos nem valem como aceite.

Para monitorar o uso, filtre por tipo e resultado. Por exemplo, compare as orientações por mídia recusada com as respostas a `/ajuda`. Consulte o conteúdo individual só quando necessário. Não use o histórico como fonte de gravações para a pesquisa. O vínculo e as condições de participação são verificados à parte.

O histórico oculta códigos e chaves de vinculação. Nas citações, preserva apenas o ID da mensagem. Das mídias recusadas, ficam só metadados, como duração, dimensões e tamanho. O arquivo de voz não é duplicado na conversa e os identificadores de download ficam fora do JSON. A exclusão de um áudio remove também referências recuperáveis do histórico da conversa.

Receba pedidos por `contato@brasil.io`, assunto "Falaê", inclusive sem conta no Brasil.IO. Verifique a titularidade por um canal já associado à conversa, sem solicitar documento, áudio, link ou código. Confirme se o pedido é para apagar só o histórico ou todos os dados do piloto. Interrompa os envios e aguarde as tarefas em curso antes da remoção. Localize as duas direções por `id_usuario_telegram`, inclusive solicitações de vínculo e registros sem conta. Remova dados identificáveis e transitórios de suporte; quando uma gravação deva permanecer, preserve somente a referência técnica necessária ao áudio. Na [exclusão integral](audio.md#exclusão-integral-dos-dados-do-falaê), conclua também o procedimento de exclusão dos arquivos antes de apagar as referências e o vínculo. Não exclua a conta do Brasil.IO.

Registre as remoções para reaplicá-las antes de liberar qualquer restauração de cópia de segurança. Restrinja o acesso às cópias e confira sua expiração. Revise a necessidade do histórico ao encerrar o piloto ou antes, se já não for necessário para monitoramento e suporte. Não há expiração automática em 24 horas.

## Sigilo do webhook do Falaê

Não registre a URL no Telegram antes de conferir o caminho completo, inclusive Cloudflare, Dokku e os coletores de logs. Use uma instalação isolada com credenciais fictícias. Se uma credencial real já apareceu em algum registro, restrinja o acesso às cópias e substitua a credencial; mudar o formato não apaga o histórico.

### O que fica cifrado

O painel precisa mostrar o mesmo link e o mesmo QR Code se a pessoa recarregar a página. A solicitação guarda a chave aleatória do link em `token_cifrado` usando Fernet, não a URL completa. O robô localiza a solicitação pelo HMAC-SHA-256 da chave, sem decifrar todas as solicitações. Ao usar o link, o sistema apaga a cópia cifrada. Um novo link invalida o anterior. O prazo é de dez minutos, verificado pela aplicação. A rotina de recuperação limpa os pedidos vencidos em lotes.

O código de seis dígitos tem um verificador HMAC próprio de cada solicitação. Enquanto o envio está pendente, a mensagem que contém o código fica cifrada. O histórico mascara o código. O código vence com a solicitação. As demais mensagens de saída valem por 24 horas a partir do registro da saída. A referência cifrada para baixar uma voz vale por sete dias. A limpeza não interrompe transferências em curso nem apaga áudios já recebidos.

O histórico do toque guarda o perfil filtrado de quem clicou e a referência à conversa e à mensagem, sem copiar o texto do lembrete nem a ação do botão. O ID do toque fica cifrado, fora do JSON. Vale por um minuto desde a entrada do pedido, mesmo depois de transferido para a saída da sugestão. Ao decidir o pedido, o robô tenta confirmar o clique uma vez. Se não houver cota, se o Telegram recusar a confirmação ou se o prazo tiver passado, a pessoa pode não ver a notificação. O robô não agenda outro recibo. A sugestão é uma mensagem separada: se o Telegram informar `retry_after`, o envio respeita a pausa compartilhada. Se já houver uma sugestão em andamento, o próximo pedido aguarda a confirmação anterior para não sortear duas vezes a mesma pergunta.

A conclusão do evento limpa os dados temporários. O estado "Aguardando reprocessamento manual" mantém apenas a referência cifrada necessária ao novo download até o prazo original. A limpeza do identificador de um botão vencido não cancela o envio da sugestão. O executor verifica a validade mesmo sem varredura. A remoção física dos dados vencidos no banco depende das rodadas de recuperação, em lotes de até 50 solicitações e 50 eventos. Se o agendador parar, rode `python manage.py agendar_falae --executar` até limpar as pendências. Com o robô configurado, o comando também enfileira envios reais.

A chave Fernet deriva de `FALAE_FERNET_KEY` por HMAC-SHA-256 com a finalidade `falae:temporario:v1`. Se a variável estiver ausente, a aplicação usa `SECRET_KEY`, preservando a leitura dos valores anteriores. Não é a variável `FERNET_KEY` do projeto. Guarde a chave separada do banco e de suas cópias de segurança. A rotação da chave exige concluir as operações pendentes antes da troca. A aplicação não cifra o histórico, o perfil, o IP do aceite nem o arquivo no MinIO. Verifique a proteção do armazenamento e das cópias de segurança separadamente.

### Onde os registros são escritos

O Telegram envia o [segredo do _webhook_](https://core.telegram.org/bots/api#setwebhook) no cabeçalho `X-Telegram-Bot-Api-Secret-Token`. A URL é fixa: `/falae/webhook/telegram/`. O Nginx e o Gunicorn podem registrar o caminho e o estado da resposta normalmente. Preserve o formato `timed` e os registros de erro descritos em [Publicação](../../docs/deploy.md). Não inclua o valor do cabeçalho nem o corpo da requisição no formato de registro, nos coletores de erros ou no rastreamento distribuído.

O Django mascara credenciais nos registros e reduz os eventos do Sentry referentes ao _webhook_ aos dados de diagnóstico. O controle de tráfego não inclui essa rota na fila de bloqueios por IP. Só o POST da rota exata dispensa `User-Agent`; agentes explicitamente bloqueados continuam bloqueados. Mantenha `DEBUG=False` e `DEBUG_SQL=False` em produção. Não inclua conteúdo de mensagens nem credenciais ao chamar `report_error`.

### Conferência em ambiente isolado

No host da instalação de teste, confira os destinos efetivos dos registros e os cabeçalhos encaminhados. Verifique também se a Cloudflare exige um desafio interativo para o POST dessa rota. Se necessário, ajuste apenas essa regra para o método e o caminho exatos. Não desative a validação de credenciais.

```bash
set -euo pipefail
sudo nginx -t
sudo nginx -T 2>&1 | grep -E '^[[:space:]]*(log_format |access_log |error_log |proxy_pass_request_headers )'
```

Para o teste, use o marcador público abaixo como `FALAE_TELEGRAM_WEBHOOK_TOKEN` **somente na instalação isolada**. Configure também um nome e uma credencial fictícia da Bot API, distintos do marcador. O exemplo registra uma mensagem fictícia de grupo sem acionar o robô. Defina `ORIGEM` com a origem HTTPS de teste sem barra final, `ACESSOS` e `ERROS` com os arquivos efetivos. Rode no host de teste, com acesso aos logs:

```bash
set -euo pipefail
: "${ORIGEM:?}" "${ACESSOS:?}" "${ERROS:?}" "${APP_NAME:?}"
marcador=credencial-ficticia-para-teste-de-sigilo
mensagem='{"update_id":1,"message":{"chat":{"type":"group","id":-1001},"date":1700000000,"message_id":5,"from":{"id":7,"is_bot":false},"text":"teste"}}'
post() {
  printf 'X-Telegram-Bot-Api-Secret-Token: %s\n' "$marcador$3" | \
    curl -sS --max-time 10 -o /dev/null -w '%{http_code}\n' -A "$1" \
      -H @- -H 'Content-Type: application/json' --data "$2" "$ORIGEM/falae/webhook/telegram/"
}
post teste "$mensagem" ''
post teste '{' ''
post teste "$mensagem" invalido
post '' "$mensagem" ''
sudo awk -v marca="$marcador" 'index($0,marca) {n++} END {print "Ocorrências no Nginx:", n+0; exit(n>0)}' "$ACESSOS" "$ERROS"
dokku logs "$APP_NAME" -n 500 2>&1 | awk -v marca="$marcador" 'index($0,marca) {n++} END {print "Ocorrências nos processos:", n+0; exit(n>0)}'
```

Espere 200, 400, 404 e 200, nessa ordem, e zero ocorrências do marcador. A última entrega, autenticada e sem `User-Agent`, também precisa chegar ao Django. Confira a presença dos acessos com a URL fixa: ausência de registros não comprova sigilo. Repita durante uma falha simulada de upstream apenas em bancada isolada. Nos coletores externos e no Sentry, pesquise pelo marcador fictício depois da ingestão, sem exportar eventos. Confira também uma rota comum para distinguir o filtro de uma falha de coleta.
