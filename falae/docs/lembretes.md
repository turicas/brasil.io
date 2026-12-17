# Lembretes do Falaê

O Falaê guarda o nome IANA do fuso em texto, por exemplo, `America/Manaus`. Na primeira vinculação, sugere o fuso informado pelo navegador. O vínculo e as preferências oferecem só os fusos que o Python e o PostgreSQL reconhecem, exceto `Factory` e `localtime`. Se o fuso do navegador não estiver na lista, a sugestão é `America/Sao_Paulo`. A agenda começa de segunda a sexta, às 9h e às 20h. O endereço `/falae/lembretes/` abre as preferências da própria conta. A pessoa pode ativar também a tarde, mudar dias, horários e fuso ou desativar os lembretes sem perder a agenda. Abrir o link não muda nada.

Ao vincular o Telegram ou salvar as preferências, a pessoa não recebe lembretes de horários que já passaram no fuso escolhido. Quem se vincula às 8h30 recebe o lembrete das 9h. Quem se vincula às 10h30 não recebe o das 9h, mas ainda pode marcar um para as 11h do mesmo dia.

A manhã vai da meia-noite até antes do meio-dia, a tarde até antes das 18h e a noite até a virada do dia. O horário local do envio do áudio, não o do processamento, determina se ele já conta naquele período. Se a pessoa já enviou uma gravação aceita naquele período, o robô pula só aquele lembrete. Uma rejeição posterior pela equipe não faz o robô pedir outro áudio no mesmo período. Uma hora repetida ao fim do horário de verão não gera outra mensagem. Se o relógio pular o horário escolhido, a agenda ainda vale até o fim daquele período.

Bloquear o robô suspende os lembretes. Para recebê-los de novo, é preciso desbloquear o robô, enviar `/start` e reativar a agenda no Brasil.IO. Sair do grupo, ficar com o aceite pendente ou pausar o piloto impede o envio, inclusive de tarefas na fila.
