# Falaê

O piloto do Falaê reúne gravações de fala espontânea em Português. A participação é por convite. Nesta fase, a equipe testa a coleta com uma meta coletiva de dez horas. O Brasil.IO não publica as gravações nem as usa para treinar modelos.

## Participação

No menu principal do Brasil.IO, escolha [Falaê](https://brasil.io/falae/) para conhecer o projeto. Se você recebeu um convite, entre com a conta convidada e escolha "Participar do piloto". Confirme que você tem 18 anos completos, leia [Como participar do Falaê](https://brasil.io/falae/participacao/) e, se concordar, preencha o perfil. Informe a localidade que você associa ao seu sotaque, mesmo que não seja onde você nasceu ou mora.

No painel, abra o link de vinculação ou leia o QR Code. No Telegram, toque em "Iniciar". Informe no site o código recebido pelo robô. Não compartilhe o link nem o código. Grave mensagens de voz de 30 segundos a 3 minutos pelo microfone da conversa, sem anexar arquivos ou encaminhar mensagens. Você pode falar do que quiser. Se quiser uma sugestão, toque em "Me dê uma ideia de assunto" no lembrete. Você pode receber até três ideias por dia, sem limite de gravações. Use `/ajuda` para rever as orientações.

Depois de vincular o Telegram, selecione [Meu painel](https://brasil.io/falae/painel/). No menu do Falaê, você pode ouvir e excluir gravações, alterar o perfil, consultar o progresso coletivo e mudar ou desativar os lembretes. As mudanças de perfil valem para as próximas contribuições. Se uma gravação aparecer como "Fora da coleta", ela não conta nos totais, mas você ainda pode excluí-la. Para retirar seu consentimento ou solicitar a exclusão integral dos dados do piloto, escreva para contato@brasil.io com o assunto "Falaê".

## Instalação e operação

Antes de abrir o piloto, siga o [roteiro de verificação da infraestrutura](docs/verificacao.md).

A imagem da aplicação inclui FFmpeg. O serviço Web executa as migrações, registra as tarefas recorrentes e prepara o armazenamento no processo de publicação. O piloto começa pausado. O nome padrão do robô é `brasil_io_bot`. Se usar outro, defina `FALAE_TELEGRAM_BOT_USERNAME` sem `@` e confira o nome com `python manage.py configurar_robo_falae --conferir` (`getMe`). Sem o _token_ da Bot API e o segredo do _webhook_, o robô não está configurado. Não aponte o ambiente de desenvolvimento para um robô de produção: cada robô tem um único endereço de entrega.

1. Prepare os [serviços locais](../docs/dev-setup.md). Confira o plano com `python manage.py migrate --plan` antes de atualizar uma instalação existente. Em instalação nova, confira as migrações com `python manage.py showmigrations falae`, o grupo sem membros e as 80 perguntas no Admin. Se a carga já foi aplicada em desenvolvimento, [complete o catálogo](docs/verificacao.md#depois-de-reconstruir-a-imagem-local) sem reverter migrações.
2. Confira o [armazenamento privado](docs/armazenamento.md), o [IP do aceite](docs/participacao.md#conferir-a-origem-do-aceite) e o [sigilo nos registros](docs/telegram.md#sigilo-do-webhook-do-falaê). Verifique a criptografia em repouso no banco, MinIO, Redis e cópias de segurança e mantenha as chaves separadas. A ausência de política pública no MinIO não comprova criptografia.
3. Configure o [robô](docs/telegram.md) e o endereço público `/falae/privacidade-do-robo/` no BotFather. Confira o [despacho periódico](docs/lembretes.md#despacho-periódico-do-falaê), os processos de fila e a recuperação de falhas. Não registre a rota real antes de testar o sigilo.
4. [Publique as condições e convide uma conta](docs/participacao.md#abrir-o-piloto). Valide uma contribuição de teste autorizada, reprodução e exclusão antes de ampliar os convites. Confira a [análise de áudio](docs/analise-audio.md), o [ciclo das gravações](docs/audio.md), os [lembretes](docs/lembretes.md) e os [painéis](docs/participacao.md#painéis-do-falaê).
5. Para interromper o piloto, marque "Coleta pausada" no controle do Admin, sem reverter migrações nem remover arquivos. Avise as pessoas convidadas. Preserve a consulta e a exclusão, revise a necessidade dos registros de suporte e trate os [pedidos de exclusão integral](docs/audio.md#exclusão-integral-dos-dados-do-falaê). Não transfira áudios para outras fases sem autorização específica.

Antes de qualquer mudança na finalidade da coleta, reveja os [termos da plataforma para robôs](https://telegram.org/tos/bot-developers#4-3-data-scraping) e o [licenciamento de conteúdo](https://telegram.org/tos/content-licensing). Há restrições à coleta para grandes conjuntos de dados e ao uso em IA. Após a fase beta, solicitar esclarecimento formal ao Telegram sobre as condições aplicáveis às contribuições voluntárias e à distribuição futura. A participação no piloto não autoriza publicação.
