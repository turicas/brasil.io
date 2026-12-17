# Cliente da Bot API do Telegram

`project.contrib.telegram.TelegramBot` é um cliente síncrono da Bot API do Telegram. Usa `requests`, sem Django, banco ou fila. Instanciar o cliente não faz chamadas à API. Cada operação de rede tem um tempo limite e não segue redirecionamentos.

```python
import os

from project.contrib.telegram import TelegramBot

bot = TelegramBot(os.environ["FALAE_TELEGRAM_BOT_TOKEN"], timeout=5)
username = bot.me["username"]
```

Consulte `me` no comando de configuração, não ao renderizar uma página. Cada acesso chama `getMe`. O valor de `username` vem sem `@`.

## Operações

| Chamada | Resultado |
| --- | --- |
| `TelegramBot(token: str, timeout: float = 5)` | Cliente com tempo limite em segundos para conexão e inatividade na leitura. |
| `bot.me` | `dict` com os dados do robô. |
| `bot.send_message(chat_id, text, reply_to=None, reply_markup=None)` | `dict` da mensagem enviada, incluindo `message_id`. Envia o texto sem `parse_mode` e sem escapar caracteres. |
| `bot.download_file(file_id: str, destination: Path)` | O próprio `destination`, após concluir e conferir a transferência. |
| `bot.setup_webhook(url: str, secret_token: str)` | `True` após `setWebhook` com URL HTTPS, sem descartar eventos pendentes. |
| `bot.webhook_info()` | `dict` devolvido por `getWebhookInfo`, com a URL e o número de eventos pendentes. |
| `bot.commands()` | `list[dict]` devolvida por `getMyCommands`. Pode ser vazia. |
| `bot.set_commands(commands: list[dict])` | `True` após `setMyCommands`. Exemplo: `[{"command": "ajuda", "description": "Como usar o robô"}]`. |
| `bot.answer_callback_query(callback_query_id: str)` | `True` após confirmar o clique no botão com `answerCallbackQuery`. |

Passe a URL pública do _webhook_ sem o segredo. O cliente envia `secret_token` no corpo JSON de [`setWebhook`](https://core.telegram.org/bots/api#setwebhook). Use de 1 a 256 caracteres entre `A-Z`, `a-z`, `0-9`, `_` e `-`. O Telegram envia esse valor no cabeçalho `X-Telegram-Bot-Api-Secret-Token` de cada requisição ao _webhook_. A aplicação precisa conferir o cabeçalho. `webhook_info()` não devolve o segredo.

Cada chamada a `setup_webhook` redefine `allowed_updates` com os tipos de `ALLOWED_UPDATES`: `message`, `edited_message`, `callback_query` e `my_chat_member`. A seleção vale para eventos novos, não para os que já estavam na fila.

Em `send_message`, `chat_id` pode ser um identificador numérico ou um nome aceito pela API. `reply_to` recebe o `message_id` inteiro da mensagem original na mesma conversa. O cliente envia `reply_parameters` com `allow_sending_without_reply=False`. `reply_markup` recebe um dicionário, não uma string JSON. Exemplo de botão:

```python
botoes = {"inline_keyboard": [[{"text": "Confirmar", "callback_data": "confirmar"}]]}
```

## Como tratar falhas

O cliente não espera nem repete chamadas. As exceções abaixo herdam de `TelegramAPIError` (`RuntimeError`). `path` identifica a operação, sem URL. `error_code` contém o código da API ou o status HTTP disponível, ou `None` quando não há código. Não use `args` para procurar o corpo da resposta: o cliente descarta a descrição, o conteúdo bruto e as exceções de rede originais.

| Exceção | Tratamento pelo chamador |
| --- | --- |
| `TelegramRateLimited` | Reagendar para depois de `retry_after` segundos. Usa `parameters.retry_after`, depois `Retry-After` em segundos e, na ausência de valor válido, 5 segundos. |
| `TelegramDeliveryUncertain` | Registrar envio incerto. Não repetir automaticamente. Faltou confirmação válida de `sendMessage`, por exemplo por queda de conexão, tempo esgotado na leitura ou um 5xx sem recusa explícita da API. |
| `TelegramReplyNotFound` | Encerrar a resposta. Não enviar uma mensagem avulsa nem interpretar a ausência da mensagem original como pedido de exclusão. |
| `TelegramBotBlocked` | Suspender envios para a conversa. Só um 403 que informa bloqueio pelo usuário recebe essa classificação. |
| `TelegramFileTooLarge` | Não repetir a transferência. O arquivo excede o limite da API hospedada. |
| `TelegramFileTruncated` | Transferência interrompida, vazia ou menor que o tamanho declarado. É subclasse de `TelegramTransientError`. |
| `TelegramTransientError` | Reagendar com espera exponencial e limite de tentativas. Vale para falhas ao estabelecer a conexão (DNS, recusa ou tempo esgotado) e para recusas explícitas da API com código 5xx. |
| `TelegramInvalidResponse` | Verificar a resposta inesperada ou o tamanho inconsistente. Não considerar a operação concluída. |
| `TelegramAPIError` | Demais recusas, como conversa inexistente ou credenciais inválidas. Capturar por último. |

Para `sendMessage`, um erro de transporte só permite nova tentativa quando a biblioteca identifica que a conexão não chegou a ser estabelecida. Um `ConnectionError` genérico não basta: o Telegram pode ter aceitado a mensagem antes da queda.

Não registre URLs, corpos, cabeçalhos, variáveis locais de exceções nem o tráfego de depuração de `requests` ou `urllib3`. O token do robô faz parte da URL da API. Para diagnosticar uma falha, bastam a classe, a operação, o código e um identificador interno.

## Transferência no _worker_

Passe um `pathlib.Path` em um diretório existente e privado. O cliente consulta [`getFile`](https://core.telegram.org/bots/api#getfile) a cada tentativa. A API hospedada informa o limite de 20 MB; [a implementação do Telegram](https://github.com/tdlib/telegram-bot-api/blob/master/telegram-bot-api/Client.h) define `MAX_DOWNLOAD_FILE_SIZE` como `20 << 20` (20.971.520 bytes).

O cliente verifica `file_size` e `Content-Length` quando presentes e conta os bytes em blocos de 64 KiB mesmo sem esses campos. O temporário ocupa no máximo 20 MiB no mesmo sistema de arquivos do destino. Só depois das verificações o cliente substitui o destino de forma atômica. Uma falha de disco propaga `OSError`, não uma recusa do Telegram. A validação do conteúdo do arquivo cabe ao chamador.

O prazo de 60 segundos inclui a consulta a `getFile` e é conferido antes da transferência, entre blocos e ao final. Essa verificação não interrompe uma leitura em curso. Para impor um limite rígido de duração, configure também o tempo máximo da tarefa no _worker_.

## Testes sem banco

A partir da raiz do projeto, com `pytest` e `requests` instalados, sem carregar as configurações do Django:

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -c /dev/null --noconftest -q tests/test_telegram_contrib.py
```
