# Telegram do Falaê

## Sigilo do webhook do Falaê

Não registre a URL no Telegram antes de conferir o caminho completo, inclusive Cloudflare, Dokku e os coletores de logs. Use uma instalação isolada com credenciais fictícias. Se uma credencial real já apareceu em algum registro, restrinja o acesso às cópias e substitua a credencial; mudar o formato não apaga o histórico.

### O que fica cifrado

O painel precisa mostrar o mesmo link e o mesmo QR Code se a pessoa recarregar a página. A solicitação guarda a chave aleatória do link em `token_cifrado` usando Fernet, não a URL completa. O robô localiza a solicitação pelo HMAC-SHA-256 da chave, sem decifrar todas as solicitações. Ao usar o link, o sistema apaga a cópia cifrada. Um novo link invalida o anterior. O prazo é de dez minutos, verificado pela aplicação. A rotina de recuperação limpa os pedidos vencidos em lotes.

O código de seis dígitos tem um verificador HMAC próprio de cada solicitação. Enquanto o envio está pendente, a mensagem que contém o código fica cifrada. O histórico mascara o código. O código vence com a solicitação. As demais mensagens de saída valem por 24 horas a partir do registro da saída. A referência cifrada para baixar uma voz vale por sete dias. A limpeza não interrompe transferências em curso nem apaga áudios já recebidos.

O histórico do toque guarda o perfil filtrado de quem clicou e a referência à conversa e à mensagem, sem copiar o texto do lembrete nem a ação do botão. O ID do toque fica cifrado, fora do JSON. Vale por um minuto desde a entrada do pedido, mesmo depois de transferido para a saída da sugestão. Ao decidir o pedido, o robô tenta confirmar o clique uma vez. Se não houver cota, se o Telegram recusar a confirmação ou se o prazo tiver passado, a pessoa pode não ver a notificação. O robô não agenda outro recibo. A sugestão é uma mensagem separada: se o Telegram informar `retry_after`, o envio respeita a pausa compartilhada. Se já houver uma sugestão em andamento, o próximo pedido aguarda a confirmação anterior para não sortear duas vezes a mesma pergunta.

A conclusão do evento limpa os dados temporários. A limpeza do identificador de um botão vencido não cancela o envio da sugestão. O executor verifica a validade mesmo sem varredura. A remoção física dos dados vencidos no banco depende das rodadas de recuperação, em lotes de até 50 solicitações e 50 eventos. Se o agendador parar, rode `python manage.py agendar_falae --executar` até limpar as pendências. Com o robô configurado, o comando também enfileira envios reais.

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
