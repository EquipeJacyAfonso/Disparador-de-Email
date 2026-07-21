# Disparador de E-mail — versão Docker

Mesmo app da versão local (contas múltiplas, contatos com segmentação,
editor visual (WYSIWYG) com imagens, rastreio de abertura, validação
automática de CSV, exportação de relatório e descadastro automático),
rodando num container Docker.

## Como rodar

```bash
docker compose up -d --build
```

Abra: http://localhost:5000

## Persistência

O volume `dados_disparador` guarda `config.json`, `sent_log.sqlite`
(contatos, histórico e rastreio) e a pasta `imagens/`. Sobrevive a
`docker compose down` / `up` sem perder nada.

Para apagar tudo e recomeçar:
```bash
docker compose down -v
```

## Rastreio de abertura, imagens e descadastro — funcionam de verdade aqui

Essa é a maior vantagem de rodar em Docker numa VPS: se a VPS tiver IP
público (ou domínio), preencha o campo **"URL pública"** da tela (seção 2)
com esse endereço (ex: `http://SEU_IP_PUBLICO:5000` ou
`https://seudominio.com.br`). Isso faz três coisas passarem a funcionar
de verdade para quem recebe o e-mail:

- Imagens no corpo do e-mail
- Rastreamento de abertura
- O link de "Cancelar inscrição" no rodapé de cada e-mail

Nenhuma das três funciona corretamente rodando só em `localhost`.

## Comandos úteis

```bash
docker compose logs -f       # ver logs em tempo real
docker compose restart       # reiniciar
docker compose down          # parar
docker compose up -d --build # reconstruir depois de editar o .py
```
