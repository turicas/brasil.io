from itertools import groupby

TEXTO_INICIAL = """O Falaê reúne gravações de conversas do dia a dia para estudar como falamos Português. Nesta fase, queremos testar a coleta e saber o que você achou da experiência.

- Você precisa ter 18 anos completos. A participação é voluntária.
- Grave sua própria voz no Telegram, de 30 segundos a 3 minutos por áudio. Fale como se estivesse mandando uma mensagem para um(a) amigo(a). Não precisa seguir a norma culta nem procurar um lugar perfeitamente silencioso.
- Não conte nada que você não publicaria em uma mídia social com seu perfil aberto. Evite nomes e informações que possam expor você, outra pessoa ou uma empresa.
- Nesta fase, não vamos publicar suas gravações nem usá-las para treinar modelos. Você e os administradores responsáveis pelo piloto podem ouvir os áudios.
- No futuro, queremos publicar uma base aberta para pesquisa e desenvolvimento de tecnologias de fala, inclusive com uso comercial. Você não precisa autorizar essa publicação para participar agora. Se quisermos incluir seus áudios, explicaremos a licença e pediremos uma nova autorização.
- Guardamos a versão destas condições que você aceitou, a data, a hora e o IP do aceite. Cada gravação fica associada ao perfil que você tinha quando enviou a mensagem. Desde a primeira mensagem, guardamos o histórico da conversa com o robô para acompanhar o uso do serviço e prestar suporte. Consulte o aviso de privacidade do robô para ver os detalhes.
- Depois que você vincular sua conta, o robô vai enviar lembretes pelo Telegram para você gravar novos áudios. Por padrão, eles chegam de segunda a sexta, às 9h e às 20h. Você pode mudar os dias e horários ou desativar os lembretes a qualquer momento no painel do Falaê.
- Você pode excluir seus áudios no painel. Removemos os arquivos do Brasil.IO e mantemos armazenados apenas os metadados da contribuição, como duração e data. Excluir o áudio não apaga o histórico da conversa com o robô nem as mensagens no Telegram.
- Se quiser parar de colaborar com o projeto ou excluir todos os seus dados do Falaê, escreva para contato@brasil.io com o assunto "Falaê". Você também pode usar esse endereço para tirar dúvidas ou enviar sugestões."""


def blocos(texto: str) -> list[tuple[bool, list[str]]]:
    """Linhas que começam com "- " formam listas. O restante é texto, nunca HTML."""
    resultado = []
    for lista, linhas in groupby(texto.splitlines(), key=lambda linha: linha.startswith("- ")):
        resultado.append((lista, [linha.removeprefix("- ") for linha in linhas if linha.strip()]))
    return resultado
