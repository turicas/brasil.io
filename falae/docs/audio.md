# Gravações do Falaê

## Antes da primeira contribuição

Verifique a privacidade, a criptografia e o versionamento do _bucket_ `falae`. Confira que o _worker_ tem
`ffmpeg` e `ffprobe` no `PATH`. Veja os [testes de duração e silêncio](analise-audio.md). O _worker_
precisa de uma conexão PostgreSQL de sessão: o bloqueio consultivo por evento cobre a transferência inteira,
inclusive os trechos fora de transação. Não use um _pool_ em modo de transação nessa conexão.

O robô faz a triagem das mensagens diretas de voz. O _worker_ chama `falae.audio.recepcao.receber(evento, vinculo,
arquivo_id)` fora de transação. Só uma recusa gera `ValueError` com orientação para a pessoa. Erros de rede,
do MinIO e de execução são falhas de processamento. A retomada usa o mesmo evento. Não crie outro evento para
repetir uma transferência.

O [cliente do Telegram](../../docs/cliente-telegram.md) limita o tamanho e o tempo da transferência. O diretório temporário é privado e dura
apenas o processamento da gravação. Reserve espaço por _worker_ e use armazenamento temporário protegido. Em
caso de término forçado do processo, verifique também a limpeza dos temporários no ambiente do _worker_. Não
envie arquivos ou identificadores do Telegram para o serviço de erros.
