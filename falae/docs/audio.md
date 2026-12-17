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

## Retirar uma gravação da coleta

A validação técnica já torna a gravação disponível. Se a equipe identificar um problema depois, por exemplo dados pessoais no relato, um superusuário pode abrir "Falaê" > "Áudios", selecionar o registro e clicar em "Rejeitar gravação". Informe o motivo sem transcrever o conteúdo sensível. Confira o titular, a data e a duração antes de confirmar. O Admin registra o motivo, o responsável e o horário. Uma segunda submissão não substitui a primeira decisão.

A rejeição não apaga o arquivo do MinIO. Ela impede novas reproduções pelo site, inclusive no Admin, e retira a gravação das estatísticas individuais, coletivas e administrativas. A pessoa vê "Fora da coleta" no painel, sem o motivo interno. Pode excluir esse arquivo individualmente ou junto com os demais. A rejeição não desfaz mensagens de reconhecimento já enviadas nem libera o reenvio de um arquivo idêntico enquanto o original estiver armazenado.

Use o filtro "Situação" do Admin para localizar gravações rejeitadas. Não há aprovação prévia, restauração pelo Admin ou exclusão automática da gravação rejeitada. Para apagar todos os dados do participante, siga o [procedimento de exclusão integral](#exclusão-integral-dos-dados-do-falaê).

## Consultar e excluir

Só `Audio.objects.disponiveis()` entra nos totais e na reprodução. A duração é guardada em milissegundos. Os
marcos usam o total sem arredondamento. Na interface, `00:30:05` significa 30 minutos e 5 segundos. As horas
podem exceder 24. A confirmação fica na própria gravação, na mesma transação que altera o estado para
disponível. A resposta ao evento pode ser retomada sem importar o arquivo novamente.

No painel, use "Excluir esta gravação" ou "Excluir todas as gravações". Na exclusão em lote, confira a
nova seleção se a lista mudar durante a confirmação. Uma gravação ainda em análise não faz parte da lista. O
titular ativo que saiu do grupo pode excluir as contribuições em `/falae/audios/excluir/`, sem voltar a ter
acesso à reprodução. A remoção do arquivo não apaga mensagens no Telegram. O Admin distingue exclusões
pendentes e concluídas.

Não apague registros de áudio diretamente para resolver uma falha na fila: são eles que identificam os
objetos ainda pendentes de exclusão.

## Recuperação

Uma transferência interrompida deixa uma reserva com chave aleatória. A repetição usa a mesma chave e exige o
mesmo SHA-256. Após 30 minutos, o despacho periódico inclui a reserva para remoção somente se não houver mais uma referência válida para retomada automática ou manual. O
_worker_ verifica o estado novamente e não remove o objeto enquanto houver transferência em curso. Na exclusão
de uma gravação, primeiro se revoga o acesso no banco. Só depois o RQ remove o objeto e suas versões. Se a
fila cair, a próxima execução do despacho reenfileira as pendências. Cada ciclo envia até 50 tarefas,
respeitando o limite de 500 na fila.

Para disparar um ciclo no ambiente da aplicação com o _worker_ ativo:

```bash
python manage.py shell -c 'from falae.audio.exclusao import recuperar; print(recuperar())'
```

Em caso de falha na remoção, a espera inicial é de um minuto e dobra até o limite de uma hora. Na oitava
falha, a equipe recebe um alerta com o ID interno. Confira no MinIO o acesso ao _bucket_ e as permissões para
listar e remover versões. Depois de resolver a causa, informe o ID do alerta e reabra apenas a exclusão
pendente:

```bash
read -r -p 'ID interno da gravação: ' AUDIO_ID
export AUDIO_ID
python manage.py shell <<'PY'
import os
from django.utils import timezone
from falae.audio.exclusao import recuperar
from falae.models import Audio

pendente = Audio.objects.filter(
    pk=int(os.environ['AUDIO_ID']), estado=Audio.Estado.EXCLUSAO_PENDENTE, tentativas_exclusao__gte=8,
)
if pendente.update(tentativas_exclusao=0, proxima_tentativa_exclusao_em=timezone.now()):
    recuperar()
PY
```

## Reprocessamento manual

No Admin, filtre o histórico de conversas por "Aguardando reprocessamento manual". O campo `evento` do alerta é o ID interno da mensagem de entrada, não o ID do áudio nem o da mensagem no Telegram. Para falhas do MinIO, verifique [a operação e o código S3](armazenamento.md#falhas-do-serviço-s3). Corrija a causa antes de reenfileirar.

Erros transitórios continuam com até oito tentativas automáticas por execução. Um erro interno não transitório, uma execução interrompida no limite de tentativas ou o esgotamento das tentativas com referência disponível exigem intervenção da equipe. Não há nova tentativa automática só porque um processo reiniciou. A referência fica cifrada até sete dias depois do recebimento original. O comando não renova esse prazo, não lê o JSONL de homologação e não recupera referências descartadas por versões anteriores.

No servidor Dokku, simule a operação sem enviar mensagens nem alterar a fila:

```bash
set -euo pipefail
export APP_NAME=brasil-io-prd
echo "-----> Conferindo quais mensagens de voz podem ser recuperadas"
dokku run "$APP_NAME" python manage.py reprocessar_audios_falae --dry-run
# Confira os IDs e a causa das falhas antes de executar a recuperação.
```

Para retomar apenas a mensagem indicada no alerta:

```bash
set -euo pipefail
: "${APP_NAME:?Defina a aplicação do Dokku}"
read -r -p 'ID interno do evento de entrada: ' EVENTO
echo "-----> Reenfileirando a gravação na fila falae"
dokku run "$APP_NAME" python manage.py reprocessar_audios_falae --evento "$EVENTO"
# Acompanhe a confirmação no histórico do Telegram e a gravação no Admin.
```

Sem `--evento`, a execução seleciona até 50 entradas elegíveis. O comando verifica a capacidade da fila, o robô, o prazo de espera do Telegram, o vínculo, o convite, o aceite, o perfil e a situação da gravação. Uma entrada em uso por outro processo pode ficar para a próxima execução. O número enfileirado não é uma contagem de áudios recuperados. Se o Redis falhar depois da reserva no banco, o despacho pode retomar a entrada pendente. Confira o histórico e simule novamente em vez de alterar os registros diretamente.

O processamento usa o mesmo evento, a chave do objeto já reservado e o horário de envio original. Um arquivo diferente do original é recusado. Um novo erro não gera avisos repetidos para a mesma gravação. Se a recuperação funcionar, o histórico preserva o aviso anterior e a confirmação. A retomada não se aplica a áudios recusados, removidos, a referências expiradas ou ilegíveis nem a uma recusa definitiva de download pela API do Telegram. A exclusão integral cancela as retomadas do titular.

A migração `0007_reprocessar_audios` não recria referências perdidas. Aguarde a atualização dos processos Web e RQ antes de executar o comando. Não reverta o esquema para `0006` se houver mensagens com o novo estado ou entradas com mais de uma resposta: a versão anterior não admite esses dados. Preserve o histórico e prepare uma migração de compatibilidade caso seja necessário voltar.

## Restauração de cópia de segurança

Mantenha fora da cópia a restaurar um registro atualizado e protegido dos pedidos de remoção, inclusive
integrais, com os identificadores internos necessários à reconciliação. Não reabra o serviço sem esse
registro.

- Isole o banco, o MinIO e as filas restauradas. Mantenha a coleta pausada, sem acesso à Web, ao robô ou aos _workers_
  antigos. Não reproduza tarefas ou respostas antigas.
- Reaplique os pedidos posteriores à cópia. Para cada gravação abrangida, marque a exclusão usando o ID interno
  restaurado. Para pedidos integrais, refaça o procedimento completo. Não exclua uma nova gravação só porque tem o
  mesmo SHA-256 de uma antiga.
- Processe as pendências em uma fila limpa e isolada. Compare a lista de objetos, inclusive versões, com as chaves
  ainda autorizadas no banco reconciliado. Verifique e remova versões órfãs, inclusive as que já tinham perdido a
  referência no banco. Confirme a ausência dos objetos excluídos no MinIO e das referências no histórico.
- Confira as permissões do _bucket_, os totais e a negativa de acesso às gravações excluídas. Só então libere a
  consulta e avalie a retomada da coleta. Se houver dúvida sobre um pedido ou objeto, mantenha o serviço isolado.

## Exclusão integral dos dados do Falaê

O painel remove arquivos e preserva metadados. Para excluir os dados do piloto, inclusive o histórico de conversa, a equipe precisa verificar a titularidade pelo canal de origem, conferir eventuais obrigações de retenção e registrar o atendimento em local restrito. Não use nomes ou endereços públicos como prova de titularidade. Não solicite senhas, códigos de vinculação ou gravações por e-mail. Caso exista obrigação de preservar algum registro, resolva o escopo antes de executar: o comando não oferece retenção parcial.

No container da aplicação, informe o ID da conta do Brasil.IO. Use `telegram` no lugar de `usuario` somente para um histórico sem vínculo, com o ID numérico do Telegram. Primeiro confira as quantidades:

```bash
TIPO=usuario
read -r -p 'ID confirmado: ' ID
python manage.py excluir_dados_falae "$TIPO" "$ID"
```

Após conferir o alvo e autorizar a operação irreversível, na mesma sessão:

```bash
python manage.py excluir_dados_falae "$TIPO" "$ID" --confirmar "EXCLUIR:$TIPO:$ID"
```

O comando interrompe o acesso e os envios e invalida solicitações. Se houver participante, chama `falae.audio.exclusao.excluir_tudo(participante)` para incluir as reservas em andamento na remoção dos objetos. Se ainda houver tarefas em curso ou arquivos, retorna erro de pendência sem descartar as referências necessárias à remoção. Confira o RQ, o agendador e o MinIO.

Espere todas as gravações ficarem em `Audio.Estado.EXCLUIDO`, sem chave. Após a conclusão das tarefas, repita a simulação e a confirmação. Só então o comando apaga os registros `Audio` e `Marco` da pessoa antes de remover os registros relacionados. Em caso de disputa de escrita, aguarde o fim da operação concorrente antes de repetir. Não apague linhas por SQL.

A confirmação trava a conta, o participante e os registros envolvidos no pedido, não as tabelas inteiras. Outras pessoas continuam contribuindo. Se houver uma entrega ou uma gravação em disputa, o comando pode falhar antes de suspender o acesso. Nesse caso, confira a titularidade e repita a simulação. Isso é diferente de "Exclusão pendente": nesse estado, a suspensão já foi confirmada, mas ainda há arquivos ou tarefas em andamento.

A operação concluída preserva a conta do Brasil.IO e remove os dados do Falaê. Não apaga mensagens no aplicativo Telegram. Um novo contato com o robô pode iniciar outro histórico. Registre a conclusão com o mínimo de informação necessário para reaplicar o pedido se houver uma restauração. Confira os IDs na cópia e siga as orientações para [restauração de cópia de segurança](#restauração-de-cópia-de-segurança).
