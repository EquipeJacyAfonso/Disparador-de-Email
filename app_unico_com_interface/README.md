# Disparador de E-mail

Aplicação de arquivo único com interface web completa.

## Como rodar

```bash
pip install flask --break-system-packages
python email_dispatcher_app.py
```

Depois abra: http://localhost:5000

Cria sozinho na pasta: `config.json` (configurações), `sent_log.sqlite`
(contatos, histórico de envio e rastreio de abertura) e `imagens/`
(imagens enviadas pela tela).

## Recursos

1. **Múltiplas contas de envio** — cadastre vários Gmail/Outlook, o programa
   alterna entre eles e respeita um limite diário por conta.
2. **Contatos editáveis na tela** — adicione manualmente ou suba um CSV
   (colunas: `email`, `nome`, `segmento`, `autorizado`). Também dá pra
   remover contatos direto na tabela.
3. **Segmentação** — marque um "segmento" (ex: `vip`, `promo`, `newsletter`)
   por contato e dispare só para um segmento específico.
4. **Editor visual (WYSIWYG)** — escreva o e-mail vendo negrito, cores,
   listas e imagens formatados de verdade (não HTML cru). O que você vê
   é o que a pessoa recebe. Arraste uma imagem para a área de upload (ou
   use o botão de imagem da barra de ferramentas) para inseri-la direto
   no texto.
5. **Rastreio de abertura** — mostra quantos e-mails foram abertos.
6. **Validação automática de CSV** — ao subir um CSV, o programa avisa
   quantos e-mails eram inválidos (formato errado) e quantas linhas
   duplicadas foram mescladas automaticamente.
7. **Exportar relatório em CSV** — botão "Exportar relatório" baixa uma
   planilha com todos os contatos, status de envio, se abriram e quando.
8. **Descadastro automático** — todo e-mail enviado inclui um link de
   "Cancelar inscrição" no rodapé. Quem clicar é automaticamente marcado
   como não-autorizado e não recebe mais nada (sem você precisar fazer
   nada manualmente).

## Importante sobre imagens e rastreio de abertura

Essas duas funções só funcionam de verdade para quem RECEBE o e-mail se o
campo **"URL pública"** (seção 2 da tela) estiver preenchido com um
endereço acessível pela internet (ex: `https://seudominio.com.br` ou o IP
público do seu servidor). Rodando só em `localhost` na sua máquina, a
imagem e o pixel de rastreio não chegam até quem recebeu — isso é uma
limitação de como e-mail HTML funciona (o conteúdo é carregado por link,
não embutido), não um bug do programa.

Se você for rodar isso numa VPS (veja a pasta
`app_unico_com_interface_docker`), preencha esse campo com o IP público
ou domínio da VPS.

O **link de descadastro** no rodapé de cada e-mail tem a mesma limitação:
sem "URL pública" configurada, o link gerado não vai funcionar para quem
recebe o e-mail (mesmo assim, o rodapé é sempre incluído).

## Se for usar Gmail

1. Ative a verificação em duas etapas: https://myaccount.google.com/security
2. Gere uma "senha de app": https://myaccount.google.com/apppasswords
3. Cadastre na seção 1: e-mail completo + senha de app (não é a senha normal)
4. Limite diário sugerido: 400 (o Gmail bloqueia acima de ~500/dia)

⚠️ Envie apenas para contatos que autorizaram o recebimento.

## Nota técnica sobre o editor visual

O editor de texto (negrito, cores, etc.) é carregado de um serviço
externo (CDN) pelo seu navegador na hora de abrir a página — ou seja,
seu computador precisa ter internet para essa parte carregar (mesmo que
o envio de e-mail em si não dependa disso). Se sua rede bloquear
`cdn.jsdelivr.net`, o editor não aparece; nesse caso, me avise que eu
adapto para servir a biblioteca localmente.
