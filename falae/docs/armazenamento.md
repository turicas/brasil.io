# Gravações privadas do Falaê

Mantenha a coleta pausada até verificar o MinIO, o endereço externo e a criptografia em repouso. Repita as verificações depois de mudanças de permissões, de rede ou de restauração de dados.

## Instalação e atualização

Em todos os ambientes, inclusive no local, `bin/release.sh` chama `create_buckets` antes de subir a aplicação. O comando lista os _buckets_ e tenta criar os que faltam para o Falaê, os conjuntos de dados e os arquivos do site. Se um falhar, tenta os demais. Se a listagem falhar, não tenta recriar _buckets_ que podem já existir. A consulta da política de `falae` vale também para instalações existentes.

Em caso de falha, `create_buckets` alerta a equipe pelo `report_error` e termina com erro. O _release_ avisa na saída de erro e segue para `agendar_falae`. Falhas nas migrações ou em qualquer agendamento ainda interrompem o _release_. **Um _release_ concluído não confirma a privacidade das gravações.** Corrija a falha no MinIO e confira a reexecução no ambiente da aplicação:

```bash
python manage.py create_buckets && python manage.py create_buckets
```

O endereço e as credenciais são os de `AWS_S3_ENDPOINT_URL`, `AWS_S3_ACCESS_KEY_ID` e `AWS_S3_SECRET_ACCESS_KEY`. `falae` não pode ser o destino de arquivos do site nem dos conjuntos de dados. Não há destino alternativo, variável nova nem mudança automática de política.

A verificação aceita somente `NoSuchBucketPolicy` com HTTP 404, que indica o padrão privado do MinIO. Um 404 genérico, falta de permissão ou **qualquer política explícita**, inclusive uma restritiva, bloqueia a operação. Não remova uma política para fazer o comando passar. Peça à equipe responsável pelo MinIO que revise o caso. Não faça testes de acesso público mudando as permissões de um _bucket_ compartilhado.

Confira quem pode usar as credenciais e revise permissões de usuários, grupos, contas de serviço, réplicas e intermediários HTTP. O comando precisa listar os _buckets_, criar os ausentes e consultar a política de `falae`. A aplicação também precisa ler e gravar objetos, listar versões e excluir versões, inclusive a versão `null`. O teste operacional abaixo consulta a configuração de criptografia e de versionamento. Uma consulta de política não detecta, por exemplo, um _proxy_ que autentica requisições anônimas. Restrinja quem pode alterar a política: a consulta e o envio não são atômicos.

## Prova com dados sintéticos

Execute onde a aplicação alcançar o MinIO e o endereço externo da API S3. Ajuste `externo` uma vez para o endereço real, sem credenciais nem nome do _bucket_. Não use a URL do console. Verifique também outros endereços que sirvam os objetos, inclusive _proxy_ ou CDN. Em produção, use HTTPS e confira o caminho a partir de uma rede externa, sem autenticação implícita.

```bash
python manage.py shell <<'PY'
import secrets
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import requests
from botocore.exceptions import ClientError
from django.conf import settings

from falae.audio import armazenamento as arquivos

externo = "https://minio.example.org"
if externo == "https://minio.example.org":
    raise ValueError("Informe o endereço externo da API S3 antes de testar.")

arquivos.verificar_privacidade()
cliente = arquivos._cliente()
print("Versionamento:", cliente.get_bucket_versioning(Bucket="falae").get("Status", "inativo"))
try:
    regras = cliente.get_bucket_encryption(Bucket="falae")["ServerSideEncryptionConfiguration"]["Rules"]
except ClientError as erro:
    print("Não foi possível confirmar a criptografia do bucket:", erro.response["Error"]["Code"])
else:
    print("Criptografia padrão:", [regra["ApplyServerSideEncryptionByDefault"]["SSEAlgorithm"] for regra in regras])

chave = secrets.token_hex(32)
if arquivos._versoes(cliente, chave):
    raise RuntimeError("Chave já utilizada. Interrompendo antes da gravação.")
print("Chave sintética:", chave, flush=True)
objeto = {"Bucket": "falae", "Key": chave}
with TemporaryDirectory() as pasta, requests.Session() as anonimo:
    anonimo.trust_env = False
    caminho = Path(pasta) / "amostra"
    dados = secrets.token_bytes(64)
    caminho.write_bytes(dados)
    try:
        arquivos.armazenar(chave, caminho)
        resposta = arquivos.abrir(chave)
        with closing(resposta["Body"]) as corpo:
            if corpo.read() != dados:
                raise RuntimeError("A leitura autenticada não devolveu os bytes originais.")
        print("Criptografia do objeto:", resposta.get("ServerSideEncryption", "não informada"))
        for endereco in (settings.AWS_S3_ENDPOINT_URL, externo):
            base = endereco.rstrip("/") + "/falae"
            for operacao, url in [("GET", f"{base}/{chave}"), ("lista", f"{base}?list-type=2&max-keys=1")]:
                anonimo.cookies.clear()
                with anonimo.get(url, stream=True, timeout=(3, 10), allow_redirects=False) as acesso:
                    print(operacao, acesso.status_code)
                    if acesso.status_code != 403:
                        raise RuntimeError("A negativa de acesso anônimo não foi confirmada.")
    finally:
        arquivos.remover(chave)

try:
    cliente.head_object(**objeto)
except ClientError as erro:
    if erro.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
        raise
else:
    raise RuntimeError("O objeto ainda está disponível.")
if arquivos._versoes(cliente, chave):
    raise RuntimeError("Restaram versões ou marcadores.")
print("Exclusão confirmada.")
PY
```

Exija leitura autenticada idêntica, 403 para **cada** GET anônimo e listagem, e ausência do objeto e de todas as versões ao final. Um redirecionamento, falha de conexão ou 404 na leitura anônima não comprova privacidade. Se o processo for interrompido sem confirmar a remoção, reconcilie somente a chave sintética impressa, nunca um prefixo inteiro.

## Criptografia em repouso

Não confunda HTTPS com criptografia em disco. Confirme a configuração padrão do MinIO e o algoritmo indicado no próprio objeto de teste. Para SSE-KMS, confira o acesso ao serviço de chaves, a separação de permissões e a recuperação das chaves. Se a proteção estiver no volume, valide a configuração dos discos com a equipe de infraestrutura: a API S3 não a comprova. Confira também réplicas, cópias de segurança e arquivos anteriores à configuração. Registre a evidência de proteção sem expor chaves. **Sem confirmação, não inicie a coleta.** O módulo não ativa criptografia nem verifica automaticamente a infraestrutura.

## Uso, exclusão e recuperação

Reserve uma chave aleatória sem dados pessoais antes da transferência. `armazenar(chave, caminho)` envia o original e não retorna URL. O processamento deve remover seu arquivo temporário mesmo em caso de falha. `abrir(chave, intervalo)` recebe, por exemplo, `bytes=0-4095` e devolve a resposta de `get_object`. Autorize o titular antes da chamada, transmita `Body` em blocos e feche o fluxo mesmo em desconexões. Não permita _cache_ compartilhado. Cada processo reutiliza o cliente S3 enquanto o endereço e as credenciais não mudarem. O resultado da consulta de privacidade não fica em _cache_: as duas funções revalidam a política a cada chamada, inclusive para cada intervalo de áudio.

Revogue o acesso no banco e impeça novas gravações nessa chave antes de chamar `remover(chave)`. A remoção funciona mesmo se a política bloquear leituras. Ela lista as versões antes de excluí-las, inclui marcadores de exclusão e verifica o resultado. Uma chave ausente é sucesso. Em caso de erro, preserve a chave e a pendência para nova tentativa. Verifique retenção, bloqueios e replicação separadamente. Antes de liberar uma restauração, reaplique as exclusões registradas desde a cópia, confira a ausência das versões e reconcilie os registros com o armazenamento.

Para reverter a implantação, pause a coleta e interrompa novos envios. Preserve as chaves, os objetos, as pendências e os registros de exclusão. Reverta somente o código, sem apagar o _bucket_, reverter migrações destrutivamente ou redirecionar gravações. Se houver suspeita de exposição, restrinja o acesso na infraestrutura e avise a equipe imediatamente. Reconcilie as operações em curso e repita as verificações antes de retomar.

## Falhas do serviço S3

Nos alertas de processamento e de falha final da exclusão, procure o campo `s3`. Quando o serviço devolve um erro de cliente, ele pode incluir `operacao`, `http` e `codigo`, sem a mensagem bruta, o nome do arquivo ou os cabeçalhos. Um erro de `GetBucketPolicy` impede o envio antes da escrita. Um erro de `PutObject` pode ocorrer mesmo com o _bucket_ privado e acessível.
