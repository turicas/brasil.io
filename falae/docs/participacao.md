# Participação no Falaê

## Abrir o piloto

Uma conta no Brasil.IO não dá acesso ao piloto. A migração cria o grupo "Falaê" sem permissões administrativas. Nem o superusuário entra automaticamente. Para conferir o grupo depois das migrações, execute no container da aplicação:

```sh
python manage.py shell <<'PY'
from django.contrib.auth.models import Group
from falae.models import Piloto

grupo = Group.objects.get(name="Falaê")
print("Permissões do grupo:", grupo.permissions.count())
print("Contas convidadas:", grupo.user_set.count())
print("Coleta pausada:", Piloto.atual().pausado)
PY
```

Em uma instalação nova, espere zero permissões, zero contas e coleta pausada. Numa atualização, não apague associações existentes. Confira as permissões antes de convidar alguém. Sem registro de controle, o site considera a coleta pausada e não cria nada ao abrir uma página.

No Django Admin, como superusuário:

1. Em "Falaê" > "Combinados", adicione uma versão. O formulário abre com o texto inicial ou a última publicação. Revise o conteúdo e salve sem publicar para manter um rascunho. Para obter uma lista, inicie cada item com `- `.
2. Na primeira versão, escolha "Sim, mudaram as condições", marque "Publicar esta versão ao salvar" e salve. O texto publicado não pode ser editado. A primeira publicação cria o controle do piloto, ainda pausado.
3. Confira os serviços do piloto, a privacidade do armazenamento e o IP de origem antes de ativar a coleta real. Em "Controle do piloto", abra o registro, desmarque "Coleta pausada" e salve. Para suspender, marque a opção e salve novamente. A pausa não apaga arquivos nem revoga convites.
4. Em "Usuários", procure a conta ativa pelo nome de usuário, inclua o grupo "Falaê" e salve. Envie pessoalmente o endereço `/falae/`. Não há e-mail automático nem código de convite.

Para testar, use outra sessão com a conta convidada. Entre em `/falae/`, declare que já completou 18 anos e clique em "Ler os combinados". Leia a versão vigente, marque o aceite e confirme a participação. Preencha os cinco campos e salve. O ano de nascimento deve estar entre o ano atual menos 110 e o ano atual menos 18, inclusive. O ano sozinho não substitui a declaração de maioridade. O próximo passo é vincular o Telegram. Só o titular da conta pode alterar o perfil. Cada alteração cria uma versão que só vale para envios futuros. Se o Telegram e a edição indicarem o mesmo segundo, vale o perfil existente no início daquele segundo.

Antes de tocar um trecho em uma reunião fechada do piloto, confira se a versão aceita na Web para aquela gravação abrange esse uso. Se não abranger ou houver dúvida, não toque o trecho. Para incluir essa finalidade, publique uma nova versão e exija novo aceite, sem alterar as versões anteriores. Não há pedido de autorização à parte no Telegram. Só podem ouvir os responsáveis que já têm acesso às gravações. O aceite não autoriza publicar os áudios nem usá-los para treinar modelos.

Mudanças nas condições de participação exigem novo aceite. Até a confirmação, ficam suspensos os lembretes e os novos áudios, mas continuam disponíveis a consulta e a exclusão. Uma correção editorial não dispensa uma renovação pendente. Para suspender uma conta, retire-a do grupo. A alteração vale na próxima requisição: as tabelas do Falaê e a relação `auth_user_groups` ficam fora do Cachalot. Consultas só a `auth_user` continuam elegíveis para _cache_. A página inicial ainda oferece o caminho de exclusão a quem participou. A conta do Brasil.IO não deve ser removida para atender a um pedido de exclusão do Falaê.

## Conferir a origem do aceite

O aceite identifica a versão dos combinados em `Aceite.condicoes` e guarda um único IPv4 ou IPv6 em `Aceite.ip_origem`, nunca a sequência de cabeçalhos nem o navegador. A identificação é exclusiva do aceite e não muda os limites de requisições do Brasil.IO.

- Em acesso direto, sem cabeçalhos de encaminhamento, usa-se `REMOTE_ADDR`. O padrão `FALAE_PROXIES_CONFIAVEIS=` não confia em nenhum intermediário.
- A presença de `Forwarded`, `X-Real-IP`, `X-Forwarded-For` ou `CF-Connecting-IP` num acesso direto impede o aceite. Não use o valor desses cabeçalhos para identificar um cliente que pode defini-los livremente.
- Se o último salto estiver em `FALAE_PROXIES_CONFIAVEIS`, o Django exige um único IP em `X-Forwarded-For`, fora das redes de intermediários. Listas, endereços inválidos ou cabeçalho ausente impedem o aceite. `CF-Connecting-IP` nunca é usado diretamente. A variável aceita IPs ou redes CIDR separados por vírgulas. Prefira os endereços exatos dos proxies, não toda a rede dos containers. Em desenvolvimento, configure `docker/env/web.local` e recrie o serviço apenas se houver um proxy validado.

Em `srv/nginx.conf.sigil`, os dois blocos substituem `X-Forwarded-For` por `$remote_addr`. Isso não demonstra de quem é o endereço em produção. Antes de configurar a variável, confira no host do Dokku:

```sh
set -o pipefail
sudo nginx -T 2>&1 | grep -E 'server_name|real_ip_header|real_ip_recursive|set_real_ip_from|proxy_set_header (X-Forwarded-For|CF-Connecting-IP)'
```

Confira localmente a origem das conexões ao Nginx e ao container, os intervalos efetivamente autorizados da Cloudflare e se a origem pode receber tráfego direto. Não copie a saída para relatórios. A borda precisa descartar cabeçalhos enviados pelo cliente e substituir `X-Forwarded-For` pelo endereço verificado. Se um intermediário puder chegar sem cabeçalhos, se o endereço ainda for de um proxy ou se houver dúvida, mantenha o piloto pausado. Ter uma lista vazia não basta para identificar um intermediário invisível.

Em ambiente controlado, com a mesma cadeia de encaminhamento, use contas de teste distintas para cada caso. Compare o endereço de saída conhecido de cada conexão com o mostrado no detalhe do aceite no Admin. Não compartilhe endereços, cookies, capturas de tela ou conteúdo de requisições.

1. Repita o fluxo de ingresso por IPv4 e IPv6, pela entrada pública e pela origem direta, se acessível. Acesso direto à origem pode estar bloqueado; registre esse resultado separadamente.
2. Em outra conta, nas ferramentas do navegador, edite e reenvie o POST de aceite antes de concluir o ingresso, acrescentando `X-Forwarded-For: 192.0.2.1` e `CF-Connecting-IP: 2001:db8::1`. Use uma conexão de teste que não tenha esses endereços. O único resultado aceitável é recusa ou gravação do endereço verificado, nunca um valor injetado. Um aceite anterior da mesma versão torna o reenvio inconclusivo; use sempre um aceite ainda pendente.
3. Em réplica descartável, simule o último salto sem `X-Forwarded-For`, com um valor inválido e com dois endereços separados por vírgula. Os três casos devem falhar sem criar aceite. Para repetir os testes automatizados no container:

```sh
pytest -q falae/tests/test_aceite.py -k 'ip_'
```

Registre apenas totais por caminho: coincidências, recusas esperadas, bloqueios de acesso direto e divergências. Resolva toda divergência antes de abrir o piloto. Não use IPs reais em evidências ou arquivos de teste.

## Privacidade da conversa

Divulgue `/falae/privacidade-do-robo/` no BotFather. A página é pública e separada de `/falae/participacao/`, que exige convite inclusive depois do aceite. Para exclusão do histórico de suporte, siga as [orientações de suporte e remoção](telegram.md#suporte-e-remoção) e confirme o atendimento.

## Painéis do Falaê

### Minhas gravações

Depois de vincular o Telegram, abra `/falae/` com a conta convidada. A página mostra o tempo total, o número de áudios disponíveis e em quantos dias houve envios. Os dias seguem o fuso indicado na tela, não o dos lembretes. O painel mostra o próximo marco de 30 minutos, 1 hora ou 10 horas. Não há limite de gravações.

As gravações aparecem da mais recente para a mais antiga, 20 por página. Uma gravação marcada como "Fora da coleta" permanece na lista para exclusão, mas não pode ser ouvida e não conta nos totais ou na classificação. Para ouvir ou excluir uma delas, use os controles da gravação. Para excluir todas, use o link no fim da lista. Ao confirmar a exclusão, os áudios deixam de contar nos painéis, mesmo que a remoção dos arquivos ainda esteja na fila. A pausa na coleta ou a necessidade de renovar o aceite não impede ouvir e excluir gravações.

### Painel geral

Em `/falae/geral/`, a meta é coletiva: 10 horas. A barra para de crescer em 100%, mas o tempo e o percentual continuam aumentando. Entram na conta os áudios disponíveis. Uma pessoa que gravou com mais de uma UF de referência conta uma única vez no total de pessoas.

O perfil guarda o país pelo código ISO 3166-1 alfa-2 e a UF pela sigla. Os painéis mostram o nome completo do estado ou "Fora do Brasil" quando a UF está vazia. A distribuição usa a referência de sotaque do perfil no momento do envio. Uma edição no perfil não muda a UF de gravações anteriores. O painel não exibe municípios, nomes de participantes nem classificações individuais.

- Só aparecem localidades com pelo menos cinco pessoas distintas. Os envios com referência fora do país formam um grupo único, "Fora do Brasil".
- Duas ou mais localidades pequenas podem aparecer juntas em "Outras localidades" se somarem ao menos cinco pessoas distintas. Quem aparece em duas dessas localidades conta uma vez para esse mínimo.
- Se o agrupamento não for seguro, o painel também omite a linha visível com menor duração. Assim, subtrair as linhas do total não revela o valor omitido. Se não sobrar nenhuma linha, só aparecem os totais gerais.

### Consultas no Admin

Só superusuários podem consultar os dados do Falaê. Em "Áudios", pesquise pelo nome de usuário no Brasil.IO ou pelo ID do participante ou do Telegram. Os filtros de sexo, ano de nascimento, país e UF usam o perfil da época do envio. Para comparar versões, abra "Perfis de fala" e pesquise pelo nome de usuário.

Em "Vínculos", localize a conta pelo nome de usuário ou pelo ID da conversa ou do usuário no Telegram. Em "Histórico de conversas", esses dois IDs também funcionam. Para localizar uma mensagem específica, informe o ID da conversa e o da mensagem separados por espaço. O ID da mensagem só é único dentro da conversa. Para distinguir edições, pesquise pelo ID da atualização. Não cole códigos nem links de vinculação na busca.

### Estatísticas no Admin

Como superusuário, abra a listagem de participantes e clique em "Estatísticas do Falaê". Por padrão, a página considera todo o período. Os atalhos de 7, 30 e 90 dias consideram os envios a partir do mesmo horário de hoje no início do intervalo, no fuso indicado na página.

- A classificação considera somente quem tem áudio disponível no período. Durações iguais em milissegundos recebem a mesma posição. O nome de usuário abre o cadastro do participante e o link de gravações abre a lista de áudios dessa pessoa, sem o filtro de período.
- A adesão usa como denominador as contas ativas do grupo Falaê, inclusive as que nunca abriram a página. Expanda "Ver contas" para identificar quem ainda não chegou a cada etapa. "Com aceite" inclui quem já aceitou alguma versão, mesmo com renovação pendente.
- Nas tabelas de distribuição, "Pessoas" considera o perfil atual de cada convidado ativo. Áudios e duração seguem o perfil associado a cada envio. Uma pessoa que mudou a referência de PE para BA aparece em BA, mas o tempo que gravou antes da mudança continua em PE.

O período não altera a adesão nem a coluna "Pessoas". "UFs representadas" considera somente UFs brasileiras com gravações disponíveis no período.
