# Telegram do Falaê

## Sigilo do webhook do Falaê

Não registre a URL no Telegram antes de conferir o caminho completo, inclusive Cloudflare, Dokku e os coletores de logs. Use uma instalação isolada com credenciais fictícias. Se uma credencial real já apareceu em algum registro, restrinja o acesso às cópias e substitua a credencial; mudar o formato não apaga o histórico.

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

Para o teste, use o marcador público abaixo como `FALAE_TELEGRAM_WEBHOOK_TOKEN` **somente na instalação isolada**. Configure também um nome e uma credencial fictícia da Bot API, distintos do marcador. O exemplo simula uma mensagem de grupo, que o robô ignora. Defina `ORIGEM` com a origem HTTPS de teste sem barra final, `ACESSOS` e `ERROS` com os arquivos efetivos. Rode no host de teste, com acesso aos logs:

```bash
set -euo pipefail
: "${ORIGEM:?}" "${ACESSOS:?}" "${ERROS:?}" "${APP_NAME:?}"
marcador=credencial-ficticia-para-teste-de-sigilo
mensagem='{"update_id":1,"message":{"chat":{"type":"group"}}}'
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
