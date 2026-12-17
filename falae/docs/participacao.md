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
