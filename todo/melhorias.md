# Melhorias futuras

## `brasilio_auth`

### Retorno à página de origem com `next`

- [ ] Generalizar o retorno após o _login_, o cadastro, a ativação da conta e a recuperação de senha. A pessoa deve poder começar em uma página restrita, decidir criar uma conta na tela de _login_, abrir o e-mail em outro dispositivo e chegar autenticada à página que queria acessar.

  O `@login_required` do Django já envia a pessoa ao _login_ com `next`. Aplicações que oferecem cadastro direto também podem passar `?next=...`. Não exigir registro de rotas nem outro decorador. Concentrar o tratamento em `brasilio_auth`, sem referências a aplicações específicas no código, nos _templates_ ou nos e-mails. Cada página continua responsável pelas permissões de acesso.

  Preservar o destino ao alternar entre entrar e criar conta, corrigir erros de formulário e seguir pelo fluxo "Esqueci minha senha" até o próximo _login_. Transportá-lo nos links, nos campos ocultos e no link enviado por e-mail, sem depender de uma única variável de sessão. Assim, duas abas podem ter destinos diferentes. Codificar a URL inteira como valor de `next`, inclusive em redirecionamentos manuais como o de `core.views.dataset_detail`, para não perder filtros após o primeiro `&`.

  Na tela de _login_, oferecer "Cadastre-se gratuitamente para continuar" com o mesmo destino e, no cadastro, um link para quem já tem conta. Assim, uma aplicação pode mostrar a mesma ação a todos os visitantes, como "Sugerir uma publicação", e deixar a autenticação para quando a pessoa clicar.

  Validar o destino na entrada e antes de redirecionar. Aceitar apenas caminhos internos de navegação, usar `url_has_allowed_host_and_scheme`, limitar o tamanho e evitar ciclos entre páginas de autenticação. Se `next` estiver ausente ou for inválido, concluir o fluxo pelo destino padrão. Nunca reproduzir um POST. Antes de ampliar o retorno, corrigir operações que alteram dados por GET, como a exclusão de chaves da API.

  Avaliar `django.core.signing` com expiração para os destinos enviados por e-mail. A assinatura não oculta a URL: não incluir segredos ou filtros sensíveis nos links. Definir se o reenvio administrativo de ativação precisa recuperar a origem, já que ele ocorre fora da requisição de cadastro.

  Testar com duas aplicações, duas abas simultâneas, ativação sem os _cookies_ do cadastro, recuperação de senha, parâmetros repetidos, acentos, destinos externos e retornos circulares.

### Exclusão de chaves da API

- [ ] Substituir o link "Deletar chave" por um formulário POST com `{% csrf_token %}` e exigir `@require_POST` em `delete_api_token`. Acessar um endereço, inclusive ao voltar do _login_, não pode revogar uma chave. Retirar a chave secreta da URL para que não apareça no histórico, nos registros de acesso nem em `next`. Manter a consulta restrita a `request.user.auth_tokens`.

  Atualizar `DeleteApiTokenViewsTests`: GET e HEAD não devem excluir nada (405 para usuário autenticado), POST sem CSRF deve retornar 403 com a verificação habilitada e uma chave inexistente ou de outra conta deve resultar em 404. O POST válido deve remover só a chave escolhida e voltar à listagem.

## `core`

- [ ] Normalizar a _query string_ ao gerar a chave do _cache_ de páginas públicas. Hoje, `/datasets/` e `/datasets/?utm_source=newsletter` exibem a mesma lista, mas ocupam entradas diferentes no Redis. No _middleware_, ignorar apenas parâmetros de rastreamento conhecidos, como `utm_source`, `utm_medium` e `utm_campaign`, e ordenar os demais pelo nome, preservando a ordem dos valores de cada parâmetro repetido. Aplicar a mesma regra na leitura e na gravação do _cache_, sem alterar a URL nem exigir que cada _view_ declare seus filtros.
- [ ] Permitir `@disable_non_logged_user_cache(when=ignorar_cache)` para decidir por requisição se a página deve usar o _cache_. Preservar o uso sem condição e garantir que o _middleware_ encontre a regra na função resolvida pelo Django, inclusive quando `enable_ratelimit` envolver a _view_.
